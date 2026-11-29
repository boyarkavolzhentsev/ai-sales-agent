"""Group mode: two operators review in ONE shared Telegram group. One card per plan version,
posted to the group; only presses in that group by a configured user count; the first valid
decision wins and the card shows who decided; everyone else only sees popups. Private mode
(no group configured) is unchanged. Fake Bot API and fake email transport: no network."""

from pathlib import Path

import pytest

from app.core.enums import OutboundStatus
from app.integrations.telegram.auth import SchemeAuthenticator, TelegramOperatorAuthenticator, credential_for
from app.orchestration import ExecutionAction as A
from app.persistence import Database
from app.runtime import Adapters, ConfigError, SalesAgentRuntime, load_config
from tests.inbound.builders import NOW
from tests.operator.builders import FakeAuthenticator
from tests.runtime.builders import env
from tests.telegram.builders import Console, console, fake_connectors, telegram_values
from tests.telegram.fakes import ALICE_CHAT, BOB_CHAT, MALLORY_CHAT, FakeTelegramApi, Sent
from tests.telegram.test_races_and_cards import in_parallel
from tests.telegram.test_review import drafted, status, telegram_events

ALICE, BOB, MALLORY = ALICE_CHAT, BOB_CHAT, MALLORY_CHAT  # in group mode these are user ids only
GROUP = -1001234567890
OTHER_GROUP = -1009876543210
GROUP_MODE = {"TELEGRAM_OPERATOR_GROUP_ID": str(GROUP)}


def group_console(tmp_path: Path, **overrides: str | None) -> Console:
    return console(tmp_path, **(GROUP_MODE | overrides))


def card_in_group(c: Console) -> tuple[str, Sent]:
    """A pending draft and its one card in the group."""
    outbound_id = drafted(c)
    result = c.sync()
    assert (result.notifications_sent, result.notifications_failed) == (1, 0)
    [card] = c.telegram.sent
    assert card.chat_id == GROUP
    return outbound_id, card


def button(card: Sent | tuple, label: str) -> str:
    rows = card.buttons if isinstance(card, Sent) else card
    [data] = [data for row in rows for text, data in row if text == label]
    return data


def press(c: Console, card: Sent, label: str, user: int, *, chat: int = GROUP, chat_type: str = "supergroup"):  # noqa: ANN201
    return c.telegram.press(chat, button(card, label), user_id=user, chat_type=chat_type, message_id=card.message_id)


def decisions(c: Console) -> list[tuple[str, str]]:
    """(event type, operator id) of every draft decision in the audit trail."""
    with c.db.transaction() as uow:
        rows = uow._tx.fetch_all(  # noqa: SLF001
            "SELECT event_type, data FROM audit_events WHERE event_type IN ('OPERATOR_APPROVE_DRAFT', 'OPERATOR_REJECT_DRAFT')")
    import json
    return [(row[0], json.loads(row[1])["actor"]["id"]) for row in rows]


def popup(c: Console, update) -> str:  # noqa: ANN001
    [text] = [text for callback_id, text in c.telegram.answers if callback_id == update.callback_id]
    return text


# ---- I. One card -------------------------------------------------------------------------------------------------

def test_two_operators_and_one_group_get_exactly_one_card_in_the_group(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    assert card.text.startswith("Campaign draft to review") and "Draft first touch" in card.text
    assert [label for row in card.buttons for label, _ in row][:2] == ["Approve", "Reject"]
    assert outbound_id in button(card, "Approve")
    assert c.telegram.texts(ALICE) == c.telegram.texts(BOB) == []  # never a private copy
    assert c.sync().notifications_sent == 0  # the same plan version is never sent twice
    with c.db.transaction() as uow:
        chats = uow._tx.fetch_all("SELECT DISTINCT chat_id FROM operator_notifications")  # noqa: SLF001
    assert [row[0] for row in chats] == [GROUP]  # the delivery key is the group's


# ---- A, B, C, J. First valid decision wins; the card shows who decided ------------------------------------------

@pytest.mark.parametrize(("first", "second", "first_id"), [(ALICE, BOB, "op-alice"), (BOB, ALICE, "op-bob")])
def test_one_approval_is_enough_and_the_other_operators_reject_is_refused(tmp_path: Path, first: int, second: int,
                                                                          first_id: str) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    approve = press(c, card, "Approve", first)
    assert c.sync().outcomes == {"ACTION": 1}
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED  # no quorum: one approval unlocks it
    assert popup(c, approve) == "Approved"
    # J: the original card is edited in place, shows who decided, and has no buttons left.
    assert c.telegram.edited[-1][:2] == (GROUP, card.message_id)
    assert c.telegram.edited[-1][2].startswith(f"APPROVED — by {first_id}")
    assert c.telegram.edited_buttons[-1] == ()
    sent_before, edits_before, audited = len(c.telegram.sent), len(c.telegram.edited), telegram_events(c)
    late = press(c, card, "Reject", second)  # the other operator still had the card open
    assert c.sync().outcomes == {"ALREADY_DECIDED": 1}
    assert popup(c, late) == f"Already approved by {first_id}."
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED
    assert (len(c.telegram.sent), len(c.telegram.edited), telegram_events(c)) == (sent_before, edits_before, audited)
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", first_id)]


def test_after_a_rejection_the_other_operator_cannot_approve(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    press(c, card, "Reject", ALICE)
    c.sync()
    picker = c.telegram.edited_buttons[-1]
    c.telegram.press(GROUP, picker[0][0][1], user_id=ALICE, chat_type="supergroup", message_id=card.message_id)
    assert c.sync().outcomes == {"ACTION": 1}
    assert status(c, outbound_id) is OutboundStatus.CANCELLED
    assert c.telegram.edited[-1][2].startswith("REJECTED — by op-alice") and c.telegram.edited_buttons[-1] == ()
    late = press(c, card, "Approve", BOB)  # Bob's view of the original card
    assert c.sync().outcomes == {"ALREADY_DECIDED": 1}
    assert popup(c, late) == "Already rejected by op-alice."
    assert status(c, outbound_id) is OutboundStatus.CANCELLED
    assert decisions(c) == [("OPERATOR_REJECT_DRAFT", "op-alice")]


# ---- K. The reject-reason picker replaces the card; Back restores it ---------------------------------------------

def test_the_reject_reason_picker_edits_the_card_and_back_restores_it(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    press(c, card, "Reject", BOB)
    assert c.sync().outcomes == {"ACTION": 1}
    assert len(c.telegram.sent) == 1  # no extra group message
    assert c.telegram.edited[-1] == (GROUP, card.message_id, "Why is the draft rejected?")
    picker = c.telegram.edited_buttons[-1]
    labels = [label for row in picker for label, _ in row]
    assert len(labels) >= 3 and labels[-1] == "Back"
    assert status(c, outbound_id) is OutboundStatus.DRAFTED  # choosing a reason is not a decision yet
    c.telegram.press(GROUP, button(picker, "Back"), user_id=ALICE, chat_type="supergroup", message_id=card.message_id)
    assert c.sync().outcomes == {"ACTION": 1}
    restored = c.telegram.edited_buttons[-1]
    assert c.telegram.edited[-1][2] == card.text and restored == card.buttons  # the current card, in place
    assert len(c.telegram.sent) == 1
    approve = c.telegram.press(GROUP, button(restored, "Approve"), user_id=ALICE, chat_type="supergroup",
                               message_id=card.message_id)
    c.sync()
    assert popup(c, approve) == "Approved" and status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED


def test_the_lost_picker_also_replaces_the_card_and_back_restores_it(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    _, card = card_in_group(c)
    press(c, card, "Lost…", ALICE)
    c.sync()
    assert c.telegram.edited[-1][2] == "Why is the lead lost?" and len(c.telegram.sent) == 1
    picker = c.telegram.edited_buttons[-1]
    c.telegram.press(GROUP, button(picker, "Back"), user_id=BOB, chat_type="supergroup", message_id=card.message_id)
    c.sync()
    assert c.telegram.edited_buttons[-1] == card.buttons


# ---- D. Near-simultaneous approvals: one transition, one dispatch ------------------------------------------------

def test_both_operators_approving_in_one_pass_transition_once_and_dispatch_once(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    press(c, card, "Approve", ALICE)
    late = press(c, card, "Approve", BOB)
    assert c.sync().outcomes == {"ACTION": 1, "ALREADY_DECIDED": 1}
    assert popup(c, late) == "Already approved by op-alice."
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", "op-alice")]
    assert c.world.plan().action is A.SEND_APPROVED_MESSAGE
    c.world.execute(dispatch=True)  # the normal dispatch step
    c.world.execute(dispatch=True)
    assert status(c, outbound_id) is OutboundStatus.SENT
    assert len(c.world.transport.calls) == 1  # exactly one outbound send


def group_runtime(tmp_path: Path, api: FakeTelegramApi) -> SalesAgentRuntime:
    config = load_config(env(tmp_path / "agent.sqlite3", **telegram_values(**GROUP_MODE)), now=NOW)
    app = SalesAgentRuntime(config, adapters=Adapters(authenticator=FakeAuthenticator()), connectors=fake_connectors(api))
    app.start()
    return app


@pytest.mark.parametrize("attempt", range(3))
def test_both_operators_approving_in_two_racing_processes_act_once(tmp_path: Path, attempt: int) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    press(c, card, "Approve", ALICE)
    press(c, card, "Approve", BOB)  # the same moment, picked up by two processes
    c.app.stop()

    def one_process():  # noqa: ANN202 - its own runtime and connection, in its own thread
        app = group_runtime(tmp_path, c.telegram)
        try:
            return app.operator_sync()
        finally:
            app.stop()

    results = in_parallel(one_process, one_process)
    assert not any(isinstance(r, Exception) for r in results), results
    outcomes: dict[str, int] = {}
    for result in results:
        for key, count in result.outcomes.items():  # type: ignore[union-attr]
            outcomes[key] = outcomes.get(key, 0) + count
    assert outcomes.get("ACTION", 0) == 1, outcomes  # exactly one approval, by whoever won the race
    assert set(outcomes) <= {"ACTION", "ALREADY_DECIDED", "ALREADY_HANDLED", "STALE", "DUPLICATE"}
    with Database(tmp_path / "agent.sqlite3") as db, db.transaction() as uow:
        assert uow.outbound.get(outbound_id).status is OutboundStatus.OPERATOR_APPROVED  # type: ignore[union-attr]
        count = uow._tx.fetch_all(  # noqa: SLF001
            "SELECT COUNT(*) FROM audit_events WHERE event_type = 'OPERATOR_APPROVE_DRAFT'")[0][0]
    assert count == 1


# ---- H. The same operator repeating the same press ---------------------------------------------------------------

def test_a_repeated_or_replayed_press_by_the_same_operator_changes_nothing_twice(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    first = press(c, card, "Approve", ALICE)
    c.sync()
    c.telegram.redeliver.append(first)  # Telegram delivers the same update again
    assert c.sync().outcomes == {"DUPLICATE": 1}
    assert c.app.services.operator_channel.console.handle(first) == "ALREADY_DECIDED"  # a crash before the cursor moved
    again = press(c, card, "Approve", ALICE)  # a double tap: a new update on the same card
    assert c.sync().outcomes == {"ALREADY_DECIDED": 1}
    assert popup(c, again) == "Already approved by op-alice."
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", "op-alice")]
    c.world.execute(dispatch=True)
    c.world.execute(dispatch=True)
    assert status(c, outbound_id) is OutboundStatus.SENT and len(c.world.transport.calls) == 1


# ---- E, F, G, N. Who and where: refused with a popup, never a group message -------------------------------------

def test_an_unauthorized_group_member_gets_a_popup_only_and_nothing_changes(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    attempt = press(c, card, "Approve", MALLORY)
    assert c.sync().outcomes == {"UNAUTHORIZED": 1}
    assert popup(c, attempt) == "Not authorized."
    assert status(c, outbound_id) is OutboundStatus.DRAFTED
    assert len(c.telegram.sent) == 1 and c.telegram.edited == []  # no group message, the card untouched
    assert decisions(c) == []


@pytest.mark.parametrize(("chat", "chat_type"), [
    (OTHER_GROUP, "supergroup"),  # F: another group (N: e.g. this group after a migration gave it a new id)
    (OTHER_GROUP, "group"),
    (ALICE, "private"),  # G: an operator's private chat while group mode is on
    (GROUP, "channel"),  # the right id, but not a group
])
def test_a_press_outside_the_configured_group_is_refused(tmp_path: Path, chat: int, chat_type: str) -> None:
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    attempt = press(c, card, "Approve", ALICE, chat=chat, chat_type=chat_type)
    assert c.sync().outcomes == {"IGNORED_NOT_REVIEW_GROUP": 1}
    assert popup(c, attempt) == "Not permitted here."
    assert status(c, outbound_id) is OutboundStatus.DRAFTED
    assert len(c.telegram.sent) == 1 and c.telegram.edited == []
    assert decisions(c) == []


def test_a_migrated_group_fails_closed_until_the_configuration_names_it(tmp_path: Path) -> None:
    # N: configured group A; Telegram migrated it to a supergroup with id B. Nothing in B is trusted.
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    c.telegram.text(OTHER_GROUP, "/queue", user_id=ALICE, chat_type="supergroup")
    press(c, card, "Approve", ALICE, chat=OTHER_GROUP)
    assert c.sync().outcomes == {"IGNORED_NOT_REVIEW_GROUP": 2}
    assert status(c, outbound_id) is OutboundStatus.DRAFTED and len(c.telegram.sent) == 1
    # Once the configuration names B, presses there count (and A's are refused).
    c.app.stop()
    moved = console(tmp_path, telegram=c.telegram, TELEGRAM_OPERATOR_GROUP_ID=str(OTHER_GROUP))
    attempt = press(moved, card, "Approve", ALICE)  # in A
    assert moved.sync().outcomes.get("IGNORED_NOT_REVIEW_GROUP") == 1 and popup(moved, attempt) == "Not permitted here."
    assert status(moved, outbound_id) is OutboundStatus.DRAFTED


def test_group_messages_are_quiet_and_only_operator_commands_are_answered(tmp_path: Path) -> None:
    c = group_console(tmp_path)
    c.telegram.text(GROUP, "hello, did anyone check the new lead?", user_id=ALICE, chat_type="supergroup")
    c.telegram.text(GROUP, "/queue", user_id=MALLORY, chat_type="supergroup")
    c.telegram.text(ALICE, "/queue")  # private chats are not a review surface in group mode
    assert c.sync().outcomes == {"IGNORED_GROUP_MESSAGE": 1, "UNAUTHORIZED": 1, "IGNORED_NOT_REVIEW_GROUP": 1}
    assert c.telegram.sent == []  # nothing at all was written anywhere
    c.telegram.text(GROUP, "/queue@sales_agent_test_bot", user_id=BOB, chat_type="supergroup")
    assert c.sync().outcomes == {"COMMAND": 1}
    assert c.telegram.texts(GROUP) == ["Nothing needs you right now."]


# ---- Audit -------------------------------------------------------------------------------------------------------

def test_the_decision_audit_names_the_operator_and_the_telegram_user_only(tmp_path: Path) -> None:
    import json
    c = group_console(tmp_path)
    outbound_id, card = card_in_group(c)
    press(c, card, "Approve", BOB)
    c.sync()
    with c.db.transaction() as uow:
        [row] = uow._tx.fetch_all(  # noqa: SLF001
            "SELECT data FROM audit_events WHERE event_type = 'OPERATOR_APPROVE_DRAFT'")
        draft = uow.outbound.get(outbound_id)
    event = json.loads(row[0])
    assert event["actor"] == {"type": "OPERATOR", "id": "op-bob"}
    assert event["after"]["actor_ref"] == f"telegram-user:{BOB}"
    outcome = event["after"]["outcome"]
    assert outcome["operator_id"] == "op-bob" and outcome["command_id"].startswith("tg_") and outcome["completed_at"]
    assert event["before"]["content_hash"] == draft.content_hash  # type: ignore[union-attr]
    assert str(GROUP) not in row[0] and "sales_agent_test_bot" not in row[0]  # no chat or profile data


# ---- L. Private mode is unchanged ----------------------------------------------------------------------------------

def test_without_a_group_private_mode_is_unchanged(tmp_path: Path) -> None:
    c = console(tmp_path)
    outbound_id = drafted(c)
    assert c.sync().notifications_sent == 2  # one card per operator's private chat
    assert {s.chat_id for s in c.telegram.sent} == {ALICE, BOB}
    [approve] = c.telegram.buttons_for(ALICE, "Approve")
    c.telegram.press(GROUP, approve, user_id=ALICE, chat_type="supergroup")  # groups never count in private mode
    assert c.sync().outcomes == {"IGNORED_NOT_PRIVATE": 1}
    c.telegram.press(ALICE, approve)
    assert c.sync().outcomes == {"ACTION": 1}
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED
    assert c.telegram.edited[-1] == (ALICE, 1, "[Approved] This card is closed.")  # the private-mode card text


# ---- M. Configuration ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", [str(GROUP), "-123456789", "-1"])
def test_a_negative_group_id_is_accepted(tmp_path: Path, value: str) -> None:
    config = load_config(env(tmp_path / "x.sqlite3", **telegram_values(TELEGRAM_OPERATOR_GROUP_ID=value)), now=NOW)
    assert config.integrations.operator.group_id == int(value)


@pytest.mark.parametrize("value", ["abc", "0", "12345", "+12", "--5", "-1.5", "-١٢٣", "-12 34", "-99999999999999999999"])
def test_an_invalid_group_id_is_rejected(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(env(tmp_path / "x.sqlite3", **telegram_values(TELEGRAM_OPERATOR_GROUP_ID=value)), now=NOW)
    assert "SALES_AGENT_TELEGRAM_OPERATOR_GROUP_ID: INVALID_PROVIDER_CONFIG" in str(error.value)
    assert value not in str(error.value).replace("SALES_AGENT_TELEGRAM_OPERATOR_GROUP_ID", "")


def test_a_group_id_without_telegram_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(env(tmp_path / "x.sqlite3", TELEGRAM_OPERATOR_GROUP_ID=str(GROUP)), now=NOW)
    assert "SALES_AGENT_TELEGRAM_OPERATOR_GROUP_ID: PROVIDER_NOT_SELECTED" in str(error.value)


def test_the_private_mode_fingerprint_is_unchanged_and_the_group_changes_it(tmp_path: Path) -> None:
    import hashlib
    import json
    private = load_config(env(tmp_path / "x.sqlite3", **telegram_values()), now=NOW).integrations
    grouped = load_config(env(tmp_path / "x.sqlite3", **telegram_values(**GROUP_MODE)), now=NOW).integrations
    before = private.model_dump(mode="json")
    del before["operator"]["group_id"]  # the configuration model as it was before group mode existed
    text = json.dumps(before, sort_keys=True, separators=(",", ":"))
    assert private.fingerprint() == "cfg-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
    assert private.fingerprint() != grouped.fingerprint()


# ---- The authenticator --------------------------------------------------------------------------------------------

def test_the_group_authenticator_needs_the_configured_group_and_a_configured_user() -> None:
    from app.operator.models import OperatorCredential
    from pydantic import SecretStr
    auth = TelegramOperatorAuthenticator({ALICE: "op-alice", BOB: "op-bob"}, group_id=GROUP)
    assert auth.destinations() == (GROUP,)
    assert auth.operator_for(ALICE, GROUP, "supergroup") == "op-alice"
    assert auth.operator_for(BOB, GROUP, "group") == "op-bob"
    assert auth.authenticate(credential_for(ALICE, GROUP)) == "op-alice"
    assert auth.reference(credential_for(BOB, GROUP)) == f"telegram-user:{BOB}"
    for user, chat, kind in [(MALLORY, GROUP, "supergroup"), (ALICE, OTHER_GROUP, "supergroup"), (ALICE, ALICE, "private"),
                             (ALICE, GROUP, "private"), (ALICE, GROUP, "channel"), (None, GROUP, "supergroup")]:
        assert auth.operator_for(user, chat, kind) is None
    for forged in (credential_for(ALICE, ALICE), credential_for(ALICE, OTHER_GROUP), credential_for(MALLORY, GROUP),
                   OperatorCredential(scheme="telegram", token=SecretStr(f"-{ALICE}:{GROUP}")),
                   OperatorCredential(scheme="telegram", token=SecretStr(f"{ALICE}:{GROUP}:1"))):
        assert auth.authenticate(forged) is None and auth.reference(forged) is None
    private = TelegramOperatorAuthenticator({ALICE: "op-alice"})
    assert private.destinations() == (ALICE,) and private.authenticate(credential_for(ALICE, GROUP)) is None
    composite = SchemeAuthenticator(auth, FakeAuthenticator())
    assert composite.reference(credential_for(ALICE, GROUP)) == f"telegram-user:{ALICE}"
    with pytest.raises(ValueError):
        TelegramOperatorAuthenticator({ALICE: "op-alice"}, group_id=5)
