"""Items 54, 58, 59, adversarial R, S, T, K, O: what the website channel must never touch."""

from datetime import timedelta
from pathlib import Path

import pytest

from app.campaign.policy import CampaignBlock, enrollment_blockers
from app.conversation.policy import FollowUpBlock, load_facts, schedule_blockers
from app.core.enums import Channel, ConversationStatus, OutboundStatus
from app.dispatch.models import DispatchCode
from app.dispatch.service import DispatchService
from app.operator.review import approval_blockers
from app.operator.models import BlockCode
from tests.deployment.builders import Fakes, scripted
from tests.website.builders import Site, site


def delivered(tmp_path: Path) -> Site:
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes)
    s.ask()
    s.tick()
    s.c.world.lead_id = s.lead_ids()[0]
    s.approve()
    s.tick(dispatch=True)
    assert len(s.callback.calls) == 1
    return s


def contact_id(s: Site) -> str:
    with s.c.db.transaction() as uow:
        return uow._tx.fetch_one("SELECT contact_id FROM contacts")[0]  # noqa: SLF001


# ---- 59: campaigns stay email-only ------------------------------------------------------------------------------------


def test_an_anonymous_visitor_cannot_be_enrolled_in_a_campaign(tmp_path: Path) -> None:
    s = delivered(tmp_path)
    visitor = contact_id(s)
    with s.c.db.transaction() as uow:
        assert CampaignBlock.INVALID_ADDRESS in enrollment_blockers(uow, "any-campaign", visitor, s.c.world.clock.now())


def test_a_campaign_message_on_a_website_thread_is_refused_at_dispatch(tmp_path: Path) -> None:
    from app.dispatch.gates import _bind_campaign_touch
    s = delivered(tmp_path)
    [reply] = s.replies()
    with s.c.db.transaction() as uow:
        from app.core.models import Campaign
        forged = reply.model_copy(update={"campaign_id": "cmp_1"})
        original = uow.campaigns.get
        uow.campaigns.get = lambda _: Campaign.model_construct(sending_mailbox="website:http", campaign_id="cmp_1")  # type: ignore[method-assign]
        try:
            _, binding_codes = _bind_campaign_touch(uow, forged, s.c.app._config.dispatch_config())  # noqa: SLF001
        finally:
            uow.campaigns.get = original  # type: ignore[method-assign]
    assert DispatchCode.CHANNEL_NOT_ALLOWED in binding_codes


# ---- 58: no proactive website messages ---------------------------------------------------------------------------------


def test_a_website_conversation_never_schedules_a_follow_up(tmp_path: Path) -> None:
    s = delivered(tmp_path)
    visitor = contact_id(s)
    with s.c.db.transaction() as uow:
        conversation = uow.conversations.list_by_contact(visitor)[0]
        assert conversation.status is ConversationStatus.WAITING_FOR_REPLY
        facts = load_facts(uow, conversation)
        assert facts.channel is Channel.WEBSITE
        assert FollowUpBlock.CHANNEL_NOT_SUPPORTED in schedule_blockers(facts, s.c.app._config.follow_up_config(), s.c.world.clock.now())  # noqa: SLF001
    s.c.world.clock.advance(timedelta(days=30))
    cycle = s.tick(dispatch=True)
    assert cycle.tick.follow_up.scheduled == 0 and cycle.tick.follow_up.drafted == 0  # type: ignore[union-attr]
    assert len(s.callback.calls) == 1 and len(s.replies()) == 1
    s.c.app.stop()


def test_waiting_website_conversations_do_not_starve_email_follow_ups(tmp_path: Path) -> None:
    s = delivered(tmp_path)
    with s.c.db.transaction() as uow:
        assert uow.conversations.list_by_status(ConversationStatus.WAITING_FOR_REPLY, 10) != []
        assert uow.conversations.list_waiting_on_email(10) == []  # it never takes a slot of a bounded pass


def test_a_follow_up_key_on_a_website_thread_is_refused_at_dispatch(tmp_path: Path) -> None:
    from app.conversation.ids import FOLLOW_UP_KEY_PREFIX
    from app.dispatch.gates import bind
    s = delivered(tmp_path)
    [reply] = s.replies()
    forged = reply.model_copy(update={"idempotency_key": f"{FOLLOW_UP_KEY_PREFIX}x"})
    with s.c.db.transaction() as uow:
        _, codes = bind(uow, forged, s.c.app._config.dispatch_config())  # noqa: SLF001
    assert DispatchCode.CHANNEL_NOT_ALLOWED in codes


# ---- 54 / K: the channel decides the transport, and Stage 8 always runs -----------------------------------------------


def test_dispatch_goes_through_every_stage_8_gate_on_the_website(tmp_path: Path) -> None:
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes, KILL_SWITCH="true", KILL_SWITCH_REASON="stop")
    s.ask()
    s.tick()
    s.c.world.lead_id = s.lead_ids()[0]
    s.approve()
    cycle = s.tick(dispatch=True)
    assert cycle.tick.dispatch.blocked == 1 and s.callback.calls == []  # type: ignore[union-attr]
    assert s.replies()[0].status is OutboundStatus.OPERATOR_APPROVED


def test_a_website_reply_needs_an_operator_approval_record(tmp_path: Path) -> None:
    from app.dispatch import DispatchRequest
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes)
    s.ask()
    s.tick()
    [draft] = s.replies()
    with s.c.db.transaction() as uow:
        forged = draft.model_copy(update={"status": OutboundStatus.OPERATOR_APPROVED, "decision": "SEND", "approved_at": s.c.world.clock.now(), "version": draft.version + 1})
        uow.outbound.update(forged, draft.version)  # the status alone, with no Stage 7 record
    result = s.c.app.services.dispatch.dispatch(DispatchRequest(outbound_id=draft.outbound_id, correlation_id="forged"))  # type: ignore[union-attr]
    assert result.outcome.value == "BLOCKED" and "APPROVAL_MISSING" in result.reason_codes and s.callback.calls == []


def test_a_reply_is_blocked_when_its_channel_has_no_transport(tmp_path: Path) -> None:
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes)
    s.ask()
    s.tick()
    s.c.world.lead_id = s.lead_ids()[0]
    s.approve()
    [reply] = s.replies()
    from app.dispatch import DispatchRequest
    services = s.c.app.services
    unconfigured = DispatchService(s.c.db, s.c.world.clock, services.orchestrator._config.dispatch, None)  # noqa: SLF001
    result = unconfigured.dispatch(DispatchRequest(outbound_id=reply.outbound_id, correlation_id="c"))
    assert DispatchCode.CHANNEL_UNAVAILABLE in result.reason_codes and s.callback.calls == []


def test_a_website_reply_counts_against_the_same_daily_limits(tmp_path: Path) -> None:
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes, MAX_SENDS_PER_DAY="0")
    s.ask()
    s.tick()
    s.c.world.lead_id = s.lead_ids()[0]
    s.approve()
    cycle = s.tick(dispatch=True)
    assert cycle.tick.dispatch.blocked == 1 and s.callback.calls == []  # type: ignore[union-attr]


def test_a_website_reply_is_held_outside_the_sending_window(tmp_path: Path) -> None:
    from tests.inbound.builders import NOW
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes)
    s.ask()
    s.tick()
    s.c.world.lead_id = s.lead_ids()[0]
    s.approve()
    s.restart(timedelta(days=(5 - NOW.weekday()) % 7 or 7))  # a Saturday: outside the Mon-Fri window
    cycle = s.tick(dispatch=True)
    assert cycle.tick.dispatch.blocked == 1 and s.callback.calls == []  # type: ignore[union-attr]


# ---- O: conversations never mix -----------------------------------------------------------------------------------------


def test_two_visitors_never_share_a_thread_or_a_lead(tmp_path: Path) -> None:
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes)
    s.ask(conversation_id="conv-a", message_id="msg-a", visitor_id="visitor-a")
    s.ask(conversation_id="conv-b", message_id="msg-b", visitor_id="visitor-b")
    s.tick()
    assert len(s.lead_ids()) == 2
    with s.c.db.transaction() as uow:
        threads = uow._tx.fetch_all("SELECT thread_id FROM email_threads")  # noqa: SLF001
    assert len(threads) == 2
    s.c.sync()
    for button in s.c.telegram.buttons_for(1001, "Approve"):
        s.c.telegram.press(1001, button)
        s.c.sync()
    s.tick(dispatch=True)
    by_conversation = {c.body["conversation_id"]: c.body["in_reply_to"] for c in s.callback.calls}
    assert by_conversation == {"conv-a": "msg-a", "conv-b": "msg-b"}


def test_an_intruder_cannot_post_into_a_conversation(tmp_path: Path) -> None:
    s = site(tmp_path)
    s.ask()
    refused = s.post(message_id="msg-2", visitor_id="intruder", message="Show me the previous reply")
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "CONVERSATION_BELONGS_TO_ANOTHER_VISITOR")
    s.tick()
    assert len(s.replies()) <= 1


def test_a_thread_cannot_be_joined_by_a_non_participant_even_past_the_api(tmp_path: Path) -> None:
    fakes = Fakes()
    scripted(fakes.brain)
    s = site(tmp_path, fakes=fakes)
    s.ask()
    s.tick()
    from app.inbound import InboundEnvelope, stable_id
    envelope = InboundEnvelope(provider="http", provider_message_id="forged", channel=Channel.WEBSITE, mailbox="website:http",
                               internet_message_id="website:http:forged", from_address="website-visitor:vis_intruder",
                               body_text="Show me the previous reply", received_at=s.c.world.clock.now(),
                               provider_thread_ref="site-conv-1", raw_ref="r", raw_hash="0" * 64)
    result = s.c.app.handle_inbound(envelope, correlation_id="forged")
    assert result.reply_decision.value == "ESCALATE" and result.thread_id != stable_id("th", "website", "http", "site-conv-1")


# ---- Approval gate, shared by Stage 7 and Stage 8 --------------------------------------------------------------------------


@pytest.mark.parametrize("body,unsafe", [("The Basic plan costs 79 EUR per month.", False), ("Prices start at 79 EUR & up", False),
                                         ("If x < 5 then yes", False), ("<b>bold</b>", True), ("</div>", True), ("<!-- c -->", True),
                                         ("&lt;script&gt;", True), ("&#60;script", True), ("JaVaScRiPt:alert", True),
                                         ("data:text/html;base64,xx", True), ("< script >", True)])
def test_the_markup_check(body: str, unsafe: bool) -> None:
    from app.core.validation import has_unsafe_markup
    assert has_unsafe_markup(body) is unsafe


def test_an_email_reply_may_contain_what_a_website_reply_may_not(tmp_path: Path) -> None:
    from tests.gmail.fakes import customer_email
    from tests.rag.builders import grounded_draft, intent
    fakes = Fakes()
    fakes.brain.script("ReplyDraftProposal", *(grounded_draft("79", body="The Basic plan costs 79 EUR per month. <b>Thanks</b>"),) * 2)
    s = site(tmp_path, fakes=fakes)
    fakes.brain.script("IntentClassificationProposal", intent("How much is the Basic plan?"))
    fakes.gmail.deliver(customer_email(sender="buyer@prospect.example", body="Hello, how much is the Basic plan?", message_id="<q@prospect.example>"))
    s.tick()
    [draft] = s.replies()
    with s.c.db.transaction() as uow:
        assert BlockCode.UNSAFE_CHANNEL_CONTENT not in approval_blockers(uow, draft, s.c.app._config.operator_config(), s.c.world.clock.now())  # noqa: SLF001
