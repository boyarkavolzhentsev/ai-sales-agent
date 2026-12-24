"""Review cards are tracked per bot: a card's buttons reach only the bot that sent it, so a
replacement bot delivers its own card once, and switching back never repeats one. Records
written before delivery was bot-specific are never resent by guess: an operator attributes
them explicitly (validated, all or nothing), and until then no bot sends those cards.
Drafts, hashes, versions, permissions and first-decision-wins are bot-independent.
Fake Bot API and fake email transport: no network."""

import io
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core.enums import OutboundStatus
from app.inbound.models import stable_id
from app.integrations.telegram.attribution import attribute_legacy_cards
from app.integrations.telegram.client import BotIdentity
from app.persistence import Database, FrozenClock, NotificationStatus
from app.persistence.migrations import latest_version
from app.runtime import cli
from app.runtime.deployment import check_deployment
from tests.inbound.builders import NOW
from tests.runtime.builders import env
from tests.telegram.builders import Console, console, telegram_values
from tests.telegram.fakes import ALICE_CHAT, BOB_CHAT, BOT, FakeTelegramApi, Sent
from tests.telegram.test_group_mode import GROUP, GROUP_MODE, button, decisions, popup, press
from tests.telegram.test_races_and_cards import in_parallel, second_runtime
from tests.telegram.test_review import drafted, status

BOT_A = BOT  # 424242
BOT_B = BotIdentity(bot_id=515151, username="replacement_test_bot")
A, B = str(BOT_A.bot_id), str(BOT_B.bot_id)
HOUR = timedelta(hours=1)


def switch(c: Console, bot: BotIdentity, at: datetime, **overrides: str) -> Console:
    """Stop the runtime and start it again on the same database as another bot."""
    c.app.stop()
    c.telegram.bot = bot
    c.telegram.pending.clear()  # every bot has its own update stream: the next bot never sees these
    return console(Path(c.db.path).parent, at=at, telegram=c.telegram, **overrides)


def group(tmp_path: Path, at: datetime = NOW) -> Console:
    return console(tmp_path, at=at, **GROUP_MODE)


def cards(c: Console) -> list[Sent]:
    return [s for s in c.telegram.sent if s.text.startswith("Campaign draft to review")]


def records(c: Console) -> list[tuple[str | None, int, str, int]]:
    """(bot_id, chat, status, claim_count) of every delivery record, history included."""
    with c.db.transaction() as uow:
        rows = uow._tx.fetch_all("SELECT data FROM operator_notifications")  # noqa: SLF001
    out = [json.loads(r[0]) for r in rows]
    return sorted(((d.get("bot_id"), d["chat_id"], d["status"], d["claim_count"]) for d in out), key=str)


def draft_state(c: Console, outbound_id: str) -> tuple[str, int, str, str]:
    with c.db.transaction() as uow:
        o = uow.outbound.get(outbound_id)
    assert o is not None
    return o.status.value, o.version, o.content_hash or "", o.body_final or ""


def make_legacy(c: Console) -> None:
    """Rewrite every record into the form written before delivery was bot-specific: the old
    key (chat, lead, action, plan version) and no bot_id. History in tests only."""
    with c.db.transaction() as uow:
        rows = uow._tx.fetch_all("SELECT notification_id, data FROM operator_notifications")  # noqa: SLF001
        for notification_id, data in rows:
            d = json.loads(data)
            d.pop("bot_id", None)
            legacy = stable_id("tn", "telegram", str(d["chat_id"]), d["subject_id"], d["action"], d["plan_fingerprint"])
            d["notification_id"] = legacy
            uow._tx.execute("UPDATE operator_notifications SET notification_id = ?, data = ? WHERE notification_id = ?",  # noqa: SLF001
                            (legacy, json.dumps(d), notification_id))


def attribute(c: Console, bot: str, *, apply: bool = True, at: datetime | None = None):  # noqa: ANN201
    return attribute_legacy_cards(c.db, FrozenClock(at or NOW + 10 * HOUR), bot_id=bot, apply=apply)


def a_card_from_bot_a(tmp_path: Path) -> tuple[Console, str, Sent]:
    c = group(tmp_path)
    outbound_id = drafted(c)
    assert c.sync().notifications_sent == 1
    [card] = cards(c)
    return c, outbound_id, card


# ---- Switching bots ---------------------------------------------------------------------------------------------


def test_a_new_bot_delivers_each_open_card_once_with_the_same_draft(tmp_path: Path) -> None:
    c, outbound_id, card_a = a_card_from_bot_a(tmp_path)
    before = draft_state(c, outbound_id)
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    assert c.sync().notifications_sent == 1
    for _ in range(3):
        assert c.sync().notifications_sent == 0  # never twice for the same bot and plan version
    card_a2, card_b = cards(c)
    assert card_a2 == card_a and card_b.chat_id == GROUP
    assert card_b.text == card_a.text and card_b.buttons == card_a.buttons  # the same draft, version and buttons
    assert draft_state(c, outbound_id) == before  # status, version, hash and text untouched
    assert records(c) == [(A, GROUP, "SENT", 1), (B, GROUP, "SENT", 1)]  # both kept: history is never overwritten


def test_switching_back_to_the_first_bot_repeats_nothing(tmp_path: Path) -> None:
    c, outbound_id, _ = a_card_from_bot_a(tmp_path)
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    assert c.sync().notifications_sent == 1
    c = switch(c, BOT_A, NOW + 2 * HOUR, **GROUP_MODE)
    assert c.sync().notifications_sent == 0  # bot A already delivered this card
    c = switch(c, BOT_B, NOW + 3 * HOUR, **GROUP_MODE)
    assert c.sync().notifications_sent == 0
    assert len(cards(c)) == 2
    assert records(c) == [(A, GROUP, "SENT", 1), (B, GROUP, "SENT", 1)]


def test_a_new_plan_version_is_delivered_once_by_the_bot_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _, _ = a_card_from_bot_a(tmp_path)
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    channel = c.app.services.operator_channel.console
    [plan] = channel.operator_plans(10)
    monkeypatch.setattr(channel, "operator_plans", lambda limit: [plan.model_copy(update={"fingerprint": "f" * len(plan.fingerprint)})])
    assert c.sync().notifications_sent == 1  # only bot B's card for the new version
    assert c.sync().notifications_sent == 0
    assert [r[0] for r in records(c)] == [A, B]


def test_permissions_and_first_decision_wins_hold_across_bots(tmp_path: Path) -> None:
    c, outbound_id, card_a = a_card_from_bot_a(tmp_path)
    hash_before = draft_state(c, outbound_id)[2]
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    c.sync()
    card_b = cards(c)[-1]
    mallory = press(c, card_b, "Approve", 999_000_111)  # not a configured operator: refused under any bot
    assert c.sync().outcomes == {"UNAUTHORIZED": 1} and popup(c, mallory) == "Not authorized."
    approve = press(c, card_b, "Approve", BOB_CHAT)
    assert c.sync().outcomes == {"ACTION": 1} and popup(c, approve) == "Approved"
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED
    c = switch(c, BOT_A, NOW + 2 * HOUR, **GROUP_MODE)
    late = press(c, card_a, "Reject", ALICE_CHAT)  # bot A's old card, still open on Alice's screen
    assert c.sync().outcomes == {"ALREADY_DECIDED": 1}
    assert popup(c, late) == "Already approved by op-bob."
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", "op-bob")]  # one decision across both bots
    assert draft_state(c, outbound_id)[2] == hash_before


def test_the_reject_picker_on_the_new_bots_card_decides_nothing_and_back_restores_it(tmp_path: Path) -> None:
    c, outbound_id, _ = a_card_from_bot_a(tmp_path)
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    c.sync()
    card_b = cards(c)[-1]
    press(c, card_b, "Reject", ALICE_CHAT)
    assert c.sync().outcomes == {"ACTION": 1}
    assert c.telegram.edited[-1] == (GROUP, card_b.message_id, "Why is the draft rejected?")
    assert status(c, outbound_id) is OutboundStatus.DRAFTED and decisions(c) == []
    picker = c.telegram.edited_buttons[-1]
    c.telegram.press(GROUP, button(picker, "Back"), user_id=ALICE_CHAT, chat_type="supergroup", message_id=card_b.message_id)
    assert c.sync().outcomes == {"ACTION": 1}
    assert c.telegram.edited_buttons[-1] == card_b.buttons


@pytest.mark.parametrize("attempt", range(8))
def test_two_concurrent_syncs_of_the_new_bot_send_each_card_once(tmp_path: Path, attempt: int) -> None:
    c = console(tmp_path)  # private mode: one card per operator chat
    drafted(c)
    c.sync()
    c.app.stop()
    c.telegram.bot = BOT_B
    c.telegram.updates_barrier = threading.Barrier(2)
    c.telegram.send_delay = 0.05

    def one_process():  # noqa: ANN202
        app = second_runtime(tmp_path, c.telegram)
        try:
            return app.operator_sync()
        finally:
            app.stop()

    results = in_parallel(one_process, one_process)
    assert not any(isinstance(r, BaseException) for r in results), results
    assert sum(r.notifications_sent for r in results) == 2  # type: ignore[union-attr]  # one per chat, by bot B
    with Database(tmp_path / "agent.sqlite3") as db:
        with db.transaction() as uow:
            rows = uow._tx.fetch_all(  # noqa: SLF001
                "SELECT json_extract(data, '$.bot_id'), chat_id, status FROM operator_notifications ORDER BY 1, 2")
    assert [tuple(r) for r in rows] == [(A, ALICE_CHAT, "SENT"), (A, BOB_CHAT, "SENT"), (B, ALICE_CHAT, "SENT"), (B, BOB_CHAT, "SENT")]


# ---- Records from before delivery was bot-specific ------------------------------------------------------------------


def test_an_unattributed_record_is_never_resent_by_any_bot(tmp_path: Path) -> None:
    c, outbound_id, _ = a_card_from_bot_a(tmp_path)
    make_legacy(c)
    assert c.sync().notifications_sent == 0  # the same bot after the upgrade: no duplicate
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    assert c.sync().notifications_sent == 0  # the owner is unknown: nothing by guess
    assert records(c) == [(None, GROUP, "SENT", 1)] and len(cards(c)) == 1
    assert status(c, outbound_id) is OutboundStatus.DRAFTED


def test_attributed_to_the_previous_bot_the_new_bot_sends_its_own_card_once(tmp_path: Path) -> None:
    c, _, card_a = a_card_from_bot_a(tmp_path)
    make_legacy(c)
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    c.sync()  # bot B's first sync: its cursor exists from here on
    dry = attribute(c, A, apply=False)
    assert (dry.status, dry.candidates, dry.attributed, dry.statuses) == ("DRY_RUN", 1, 0, {"SENT": 1})
    assert records(c) == [(None, GROUP, "SENT", 1)]  # a dry run writes nothing
    done = attribute(c, A)
    assert (done.status, done.attributed) == ("APPLIED", 1)
    assert records(c) == [(A, GROUP, "SENT", 1)]  # same record, same key: only the owner was added
    assert c.sync().notifications_sent == 1 and c.sync().notifications_sent == 0
    assert cards(c)[-1].text == card_a.text
    c = switch(c, BOT_A, NOW + 2 * HOUR, **GROUP_MODE)
    assert c.sync().notifications_sent == 0  # bot A owns the attributed record: nothing repeated
    assert records(c) == [(A, GROUP, "SENT", 1), (B, GROUP, "SENT", 1)]
    again = attribute(c, A)
    assert again.status == "NOTHING_TO_ATTRIBUTE"  # never attributed twice


def test_an_unknown_delivery_is_never_retried_by_its_owner(tmp_path: Path) -> None:
    from app.integrations.telegram.errors import TelegramCode, TelegramError
    c = group(tmp_path)
    drafted(c)
    c.telegram.fail_once["send_message"] = [TelegramError(TelegramCode.NETWORK_ERROR, uncertain=True)]
    c.sync()
    make_legacy(c)
    assert records(c) == [(None, GROUP, "UNKNOWN", 1)]
    c.sync()
    assert c.telegram.calls.count("send_message") == 1  # unattributed UNKNOWN: never retried
    assert attribute(c, A).status == "APPLIED"
    c.sync()
    assert c.telegram.calls.count("send_message") == 1  # attributed to this bot: still never retried
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    c.sync()  # another bot's card: bot B delivers its own (its buttons are the only ones that reach it)
    assert records(c) == [(A, GROUP, "UNKNOWN", 1), (B, GROUP, "SENT", 1)]


def test_a_failed_delivery_attributed_to_this_bot_is_retried_on_its_own_record(tmp_path: Path) -> None:
    from app.integrations.telegram.errors import TelegramCode, TelegramError
    c = group(tmp_path)
    drafted(c)
    c.telegram.fail_once["send_message"] = [TelegramError(TelegramCode.FORBIDDEN, status=403)]
    c.sync()
    make_legacy(c)
    assert attribute(c, A).status == "APPLIED"
    assert c.sync().notifications_sent == 1
    assert records(c) == [(A, GROUP, "SENT", 2)]  # the legacy record itself was retried: no second record


# ---- Attribution is explicit and validated -------------------------------------------------------------------------


def test_attribution_refuses_an_invalid_or_unknown_bot(tmp_path: Path) -> None:
    c, _, _ = a_card_from_bot_a(tmp_path)
    make_legacy(c)
    assert attribute(c, "abc").refusals == {"BOT_ID_INVALID": 1}
    assert attribute(c, "999").refusals == {"BOT_NEVER_SYNCHRONIZED": 1}
    assert records(c) == [(None, GROUP, "SENT", 1)]


def test_attribution_refuses_a_bot_that_started_after_the_records(tmp_path: Path) -> None:
    c, _, _ = a_card_from_bot_a(tmp_path)
    make_legacy(c)
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    c.sync()
    refused = attribute(c, B)
    assert (refused.status, refused.refusals) == ("REFUSED", {"BEFORE_BOT": 1})
    assert records(c) == [(None, GROUP, "SENT", 1)]


def test_attribution_refuses_records_from_a_time_two_bots_were_in_use(tmp_path: Path) -> None:
    c = group(tmp_path)
    c.sync()  # bot A synchronizes (nothing to deliver yet): its cursor exists
    c = switch(c, BOT_B, NOW + HOUR, **GROUP_MODE)
    drafted(c)
    c.sync()  # bot B delivers the card while bot A had also been in use
    make_legacy(c)  # pretend this happened before the upgrade
    c = switch(c, BOT_A, NOW + 2 * HOUR, **GROUP_MODE)
    for bot in (A, B):
        refused = attribute(c, bot)
        assert refused.status == "REFUSED" and set(refused.refusals) <= {"ANOTHER_BOT_ACTIVE", "BEFORE_BOT"}
    assert all(r[0] is None for r in records(c))


def test_attribution_is_all_or_nothing_and_refuses_a_delivery_in_progress(tmp_path: Path) -> None:
    c = console(tmp_path)  # two operator chats: two records
    drafted(c)
    c.sync()
    make_legacy(c)
    with c.db.transaction() as uow:  # one record is mid-delivery (an unexpired claim)
        [row] = uow._tx.fetch_all("SELECT notification_id, data FROM operator_notifications WHERE chat_id = ?", (ALICE_CHAT,))  # noqa: SLF001
        d = json.loads(row[1]) | {"status": "CLAIMED", "lease_expires_at": (NOW + 20 * HOUR).isoformat(), "provider_message_id": None}
        uow._tx.execute("UPDATE operator_notifications SET status = 'CLAIMED', data = ? WHERE notification_id = ?",  # noqa: SLF001
                        (json.dumps(d), row[0]))
    refused = attribute(c, A)
    assert (refused.status, refused.refusals) == ("REFUSED", {"DELIVERY_IN_PROGRESS": 1})
    assert [r[0] for r in records(c)] == [None, None]  # the valid record was not written either


# ---- Backward compatibility, schema and operations ---------------------------------------------------------------------


def test_a_record_without_bot_id_loads_and_new_records_keep_their_bot(tmp_path: Path) -> None:
    c, _, _ = a_card_from_bot_a(tmp_path)
    with c.db.transaction() as uow:
        [notification_id] = [r[0] for r in uow._tx.fetch_all("SELECT notification_id FROM operator_notifications")]  # noqa: SLF001
        assert uow.operator_channel.get_notification(notification_id).bot_id == A  # type: ignore[union-attr]
    make_legacy(c)
    with c.db.transaction() as uow:
        [legacy] = uow.operator_channel.list_unattributed_notifications("telegram")
    assert legacy.bot_id is None and legacy.status is NotificationStatus.SENT
    assert c.db.schema_version() == latest_version() == 15  # the owner lives in the record's data (no migration of its own)


def test_deployment_check_reports_unattributed_records(tmp_path: Path) -> None:
    c, _, _ = a_card_from_bot_a(tmp_path)
    make_legacy(c)
    c.app.stop()
    report = check_deployment(env(tmp_path / "agent.sqlite3", **telegram_values(**GROUP_MODE)), now=NOW)
    assert report.operations["operator_notifications_unattributed"] == 1
    assert "OPERATOR_NOTIFICATIONS_UNATTRIBUTED:1" in report.warnings


def test_the_cli_attributes_without_starting_the_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _, _ = a_card_from_bot_a(tmp_path)
    make_legacy(c)
    c.app.stop()
    environ = env(tmp_path / "agent.sqlite3", **telegram_values(**GROUP_MODE))

    def no_runtime(*args: object, **kwargs: object) -> None:
        raise AssertionError("the runtime must not start")

    monkeypatch.setattr(cli.SalesAgentRuntime, "start", no_runtime)

    def run(*argv: str) -> tuple[int, dict]:  # type: ignore[type-arg]
        out = io.StringIO()
        code = cli.main(["operator-cards-attribute", *argv], environ, out)
        return code, json.loads(out.getvalue())

    assert run() == (cli.INVALID_CONFIG, {"error": "BOT_ID_REQUIRED"})
    code, dry = run("--bot-id", A)
    assert (code, dry["status"], dry["candidates"]) == (cli.OK, "DRY_RUN", 1)
    code, refused = run("--bot-id", "777", "--apply")
    assert (code, refused["status"]) == (cli.INVALID_CONFIG, "REFUSED")
    code, applied = run("--bot-id", A, "--apply")
    assert (code, applied["status"], applied["attributed"]) == (cli.OK, "APPLIED", 1)
    assert A in json.dumps(applied) and "token" not in json.dumps(applied).lower()
