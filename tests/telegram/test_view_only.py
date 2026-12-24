"""A view-only operator (observer) in the shared group: two decision operators (op-alice,
op-bob in OPERATOR_IDS) and one observer (op-carol in OPERATOR_VIEW_ONLY_IDS). The observer
sees every card and may use the read-only commands; any button they press is refused with a
popup only they see, and the operator service refuses them every command for any channel.
Fake Bot API and fake email transport: no network."""

from pathlib import Path

import pytest

from app.core.enums import OutboundStatus
from app.integrations.telegram.auth import credential_for
from app.integrations.telegram.callbacks import Action, encode
from app.operator import (
    OperatorConfig,
    OperatorUnauthorizedError,
    OperatorViewOnlyError,
    TakeOwnership,
    authorize,
    authorize_read,
)
from app.runtime import ConfigError, load_config
from tests.inbound.builders import NOW
from tests.operator.builders import AS_ALICE, AS_MALLORY, FakeAuthenticator, approve_command, reject_command
from tests.operator.builders import config as operator_config
from tests.runtime.builders import env
from tests.telegram.builders import Console, console, telegram_values
from tests.telegram.fakes import ALICE_CHAT, BOB_CHAT, MALLORY_CHAT, Sent
from tests.telegram.test_group_mode import GROUP, OTHER_GROUP, button, decisions, popup, press
from tests.telegram.test_review import drafted, status, telegram_events

ALICE, BOB, MALLORY = ALICE_CHAT, BOB_CHAT, MALLORY_CHAT
CAROL = 3003  # the observer's Telegram user id
VIEW_ONLY = "View-only operator: action not permitted."
THREE = {"TELEGRAM_OPERATOR_CHAT_IDS": f"{ALICE}=op-alice,{BOB}=op-bob,{CAROL}=op-carol",
         "OPERATOR_VIEW_ONLY_IDS": "op-carol"}  # OPERATOR_IDS stays op-alice,op-bob


def three(tmp_path: Path, *, group: bool = True) -> Console:
    return console(tmp_path, **(THREE | ({"TELEGRAM_OPERATOR_GROUP_ID": str(GROUP)} if group else {})))


def card_ready(c: Console) -> tuple[str, Sent]:
    outbound_id = drafted(c)
    assert c.sync().notifications_sent == 1
    [card] = c.telegram.sent
    assert card.chat_id == GROUP
    return outbound_id, card


def version(c: Console, outbound_id: str) -> int:
    with c.db.transaction() as uow:
        return uow.outbound.get(outbound_id).version  # type: ignore[union-attr]


def confirmations(c: Console) -> int:
    with c.db.transaction() as uow:
        return uow._tx.fetch_all("SELECT COUNT(*) FROM operator_confirmations")[0][0]  # noqa: SLF001


def untouched(c: Console, outbound_id: str, *, sent: int, edits: int, audited: int, seen_version: int) -> None:
    """Nothing the observer did changed anything anywhere."""
    assert status(c, outbound_id) is OutboundStatus.DRAFTED and version(c, outbound_id) == seen_version
    assert (len(c.telegram.sent), len(c.telegram.edited), telegram_events(c)) == (sent, edits, audited)
    assert decisions(c) == [] and confirmations(c) == 0


# ---- A, B. Both decision operators can decide ------------------------------------------------------------------

@pytest.mark.parametrize(("user", "operator_id"), [(ALICE, "op-alice"), (BOB, "op-bob")])
def test_a_decision_operator_approves(tmp_path: Path, user: int, operator_id: str) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    approve = press(c, card, "Approve", user)
    assert c.sync().outcomes == {"ACTION": 1}
    assert popup(c, approve) == "Approved" and status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED
    assert c.telegram.edited[-1][2].startswith(f"APPROVED — by {operator_id}")
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", operator_id)]


# ---- C, D, E, F, J. The observer's presses: popup only, nothing changes ----------------------------------------

@pytest.mark.parametrize("label", ["Approve", "Reject", "Lost…", "Do not contact…"])
def test_the_observer_pressing_any_card_button_changes_nothing(tmp_path: Path, label: str) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    seen = version(c, outbound_id)
    attempt = press(c, card, label, CAROL)
    assert c.sync().outcomes == {"VIEW_ONLY": 1}
    assert popup(c, attempt) == VIEW_ONLY
    # J: no transition, no version bump, no audit, no card edit (no picker/confirmation), no message.
    untouched(c, outbound_id, sent=1, edits=0, audited=0, seen_version=seen)


def test_the_observer_cannot_choose_a_reject_reason_on_a_picker_a_decision_operator_opened(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    press(c, card, "Reject", BOB)  # Bob opens the reason picker on the shared card
    c.sync()
    picker = c.telegram.edited_buttons[-1]
    seen, edits = version(c, outbound_id), len(c.telegram.edited)
    for data in (picker[0][0][1], button(picker, "Back")):  # E: a reason; and Back
        attempt = c.telegram.press(GROUP, data, user_id=CAROL, chat_type="supergroup", message_id=card.message_id)
        assert c.sync().outcomes == {"VIEW_ONLY": 1} and popup(c, attempt) == VIEW_ONLY
    untouched(c, outbound_id, sent=1, edits=edits, audited=0, seen_version=seen)


def test_the_observer_cannot_confirm_or_run_any_other_mutating_action(tmp_path: Path) -> None:
    # F: WON/LOST/DNC confirmations, escalations, ownership, qualification, proposals, terms,
    # objections, signals: every action code, even forged against real or made-up targets.
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    lead = c.world.lead
    seen = version(c, outbound_id)
    forged = [encode(action, "0123456789abcdef") if action in (Action.CONFIRM, Action.CANCEL)
              else encode(action, lead if action in (Action.WON, Action.LOST, Action.DNC, Action.TAKE_OWNERSHIP,
                                                     Action.CREATE_OPPORTUNITY, Action.APPROVE_QUALIFICATION,
                                                     Action.BACK) else outbound_id, 1,
                          0 if action in (Action.REJECT_DRAFT_REASON, Action.LOST_REASON) else None)
              for action in Action if action is not Action.SHOW_FULL]  # SHOW_FULL is read-only by design (Stage 22c)
    for data in forged:
        c.telegram.press(GROUP, data, user_id=CAROL, chat_type="supergroup", message_id=card.message_id)
    assert c.sync().outcomes == {"VIEW_ONLY": len(forged)}
    assert all(text == VIEW_ONLY for _, text in c.telegram.answers)
    untouched(c, outbound_id, sent=1, edits=0, audited=0, seen_version=seen)


# ---- G, H, I. Read-only commands work for the observer ---------------------------------------------------------

def test_the_observer_may_use_the_read_only_commands(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id = drafted(c)
    for text in ("/queue", "/status", "/help", "/start"):
        c.telegram.text(GROUP, text, user_id=CAROL, chat_type="supergroup")
    assert c.sync().outcomes == {"COMMAND": 4}
    queue, status_text, help_, start = c.telegram.texts(GROUP)[:4]  # the answers; the pass then posts the card
    assert queue.startswith("1 item(s) need you") and "Campaign draft to review" in queue  # G
    assert "OPERATOR_CHANNEL: TELEGRAM CONFIGURED" in status_text  # H
    assert "/queue" in help_  # I
    assert start.startswith("You are authorized as a view-only operator")
    assert status(c, outbound_id) is OutboundStatus.DRAFTED and telegram_events(c) == 0
    c.telegram.text(GROUP, "/start", user_id=ALICE, chat_type="supergroup")
    c.sync()
    assert c.telegram.texts(GROUP)[-1].startswith("You are authorized as an operator.")


# ---- K, L. Decisions by the decision operators are unaffected --------------------------------------------------

def test_an_observer_press_after_an_approval_changes_nothing_and_dispatch_runs_once(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    press(c, card, "Approve", ALICE)
    c.sync()
    approved_version, edits, audited = version(c, outbound_id), len(c.telegram.edited), telegram_events(c)
    for label in ("Approve", "Reject"):
        attempt = press(c, card, label, CAROL)
        assert c.sync().outcomes == {"VIEW_ONLY": 1} and popup(c, attempt) == VIEW_ONLY
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED and version(c, outbound_id) == approved_version
    assert (len(c.telegram.edited), telegram_events(c)) == (edits, audited)
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", "op-alice")]
    c.world.execute(dispatch=True)
    c.world.execute(dispatch=True)
    assert status(c, outbound_id) is OutboundStatus.SENT and len(c.world.transport.calls) == 1


def test_the_decision_operators_still_race_safely_with_the_observer_pressing_too(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    press(c, card, "Approve", CAROL)
    press(c, card, "Approve", BOB)
    press(c, card, "Reject", ALICE)
    assert c.sync().outcomes == {"VIEW_ONLY": 1, "ACTION": 1, "ALREADY_DECIDED": 1}
    assert decisions(c) == [("OPERATOR_APPROVE_DRAFT", "op-bob")]  # exactly one transition
    c.world.execute(dispatch=True)
    assert status(c, outbound_id) is OutboundStatus.SENT and len(c.world.transport.calls) == 1


# ---- M, N, O. Identity checks are unchanged --------------------------------------------------------------------

def test_an_unmapped_fourth_user_stays_unauthorized(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    attempt = press(c, card, "Approve", MALLORY)
    c.telegram.text(GROUP, "/queue", user_id=MALLORY, chat_type="supergroup")
    assert c.sync().outcomes == {"UNAUTHORIZED": 2}
    assert popup(c, attempt) == "Not authorized." and len(c.telegram.sent) == 1  # no answer to the command either
    assert status(c, outbound_id) is OutboundStatus.DRAFTED


@pytest.mark.parametrize(("user", "chat", "chat_type"), [
    (CAROL, OTHER_GROUP, "supergroup"), (ALICE, OTHER_GROUP, "supergroup"),  # N
    (CAROL, CAROL, "private"), (ALICE, ALICE, "private"),  # O
])
def test_presses_outside_the_group_stay_refused(tmp_path: Path, user: int, chat: int, chat_type: str) -> None:
    c = three(tmp_path)
    outbound_id, card = card_ready(c)
    attempt = press(c, card, "Approve", user, chat=chat, chat_type=chat_type)
    assert c.sync().outcomes == {"IGNORED_NOT_REVIEW_GROUP": 1}
    assert popup(c, attempt) == "Not permitted here." and status(c, outbound_id) is OutboundStatus.DRAFTED


# ---- P. Private mode ------------------------------------------------------------------------------------------

def test_private_mode_with_an_observer(tmp_path: Path) -> None:
    c = three(tmp_path, group=False)
    outbound_id = drafted(c)
    assert c.sync().notifications_sent == 3  # every operator, the observer included, gets the card privately
    [carol_approve] = c.telegram.buttons_for(CAROL, "Approve")
    attempt = c.telegram.press(CAROL, carol_approve)
    assert c.sync().outcomes == {"VIEW_ONLY": 1}
    assert popup(c, attempt) == VIEW_ONLY and c.telegram.edited == [] and len(c.telegram.sent) == 3
    assert status(c, outbound_id) is OutboundStatus.DRAFTED
    [alice_approve] = c.telegram.buttons_for(ALICE, "Approve")
    c.telegram.press(ALICE, alice_approve)
    assert c.sync().outcomes == {"ACTION": 1} and status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED


# ---- The operator service refuses the observer below Telegram -----------------------------------------------------

def test_the_operator_service_lets_the_observer_read_but_refuses_every_command(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id = drafted(c)
    ops, observer = c.world.ops, credential_for(CAROL, GROUP)
    detail = ops.get_draft(observer, outbound_id)  # reads are allowed
    assert ops.get_lead(observer, c.world.lead).lead_id == c.world.lead and ops.list_pending_drafts(observer) is not None
    lead_version = ops.get_lead(observer, c.world.lead).version
    for command, call in [(approve_command(detail, "cmd-carol-approves"), ops.approve_draft),
                          (reject_command(detail, "cmd-carol-rejects"), ops.reject_draft),
                          (TakeOwnership(command_id="cmd-carol-owns", correlation_id="corr-carol", lead_id=c.world.lead,
                                         expected_lead_version=lead_version), ops.take_ownership)]:
        with pytest.raises(OperatorViewOnlyError):
            call(observer, command)
    assert status(c, outbound_id) is OutboundStatus.DRAFTED and decisions(c) == []
    with c.db.transaction() as uow:
        assert uow._tx.fetch_all(  # noqa: SLF001 - not even the command id was reserved
            "SELECT COUNT(*) FROM idempotency_keys WHERE key LIKE 'operator:command:cmd-carol%'")[0][0] == 0
    ops.approve_draft(credential_for(ALICE, GROUP), approve_command(detail, "cmd-alice-approves"))  # decision operators still can
    assert status(c, outbound_id) is OutboundStatus.OPERATOR_APPROVED


def test_authorize_and_authorize_read_by_role() -> None:
    base = operator_config()
    roles = OperatorConfig.model_validate(base.model_dump() | {"view_only_operator_ids": ("op-mallory",)})
    authenticator = FakeAuthenticator()  # tok-mallory authenticates as op-mallory
    assert authorize(authenticator, roles, AS_ALICE) == "op-alice" == authorize_read(authenticator, roles, AS_ALICE)
    assert authorize_read(authenticator, roles, AS_MALLORY) == "op-mallory"
    with pytest.raises(OperatorViewOnlyError):
        authorize(authenticator, roles, AS_MALLORY)
    assert issubclass(OperatorViewOnlyError, OperatorUnauthorizedError)  # unaware callers still fail closed
    # Not listed in either role (e.g. the view-only variable was forgotten): no access at all.
    for check in (authorize, authorize_read):
        with pytest.raises(OperatorUnauthorizedError) as error:
            check(authenticator, base, AS_MALLORY)
        assert not isinstance(error.value, OperatorViewOnlyError)
    with pytest.raises(ValueError):
        OperatorConfig.model_validate(base.model_dump() | {"view_only_operator_ids": ("op-alice",)})


# ---- Configuration -------------------------------------------------------------------------------------------------

def test_the_observer_configuration(tmp_path: Path) -> None:
    config = load_config(env(tmp_path / "x.sqlite3", **telegram_values(**THREE)), now=NOW)
    assert (config.operator_ids, config.view_only_operator_ids) == (("op-alice", "op-bob"), ("op-carol",))
    assert config.operator_config().view_only_operator_ids == ("op-carol",)
    assert load_config(env(tmp_path / "x.sqlite3"), now=NOW).view_only_operator_ids == ()  # optional
    for overrides, problem in [
        ({"OPERATOR_VIEW_ONLY_IDS": "op-bob"}, "SALES_AGENT_OPERATOR_VIEW_ONLY_IDS: must not repeat"),
        ({"OPERATOR_VIEW_ONLY_IDS": "op-carol,op-carol"}, "SALES_AGENT_OPERATOR_VIEW_ONLY_IDS: duplicate ids"),
        # A mapped user whose operator id is in neither list (e.g. the variable was forgotten): refused.
        ({"OPERATOR_VIEW_ONLY_IDS": None}, "SALES_AGENT_TELEGRAM_OPERATOR_CHAT_IDS: INVALID_PROVIDER_CONFIG"),
        ({"OPERATOR_VIEW_ONLY_IDS": "op-carlo"}, "SALES_AGENT_TELEGRAM_OPERATOR_CHAT_IDS: INVALID_PROVIDER_CONFIG"),
    ]:
        with pytest.raises(ConfigError) as error:
            load_config(env(tmp_path / "x.sqlite3", **telegram_values(**(THREE | overrides))), now=NOW)
        assert problem in str(error.value), (overrides, str(error.value))
