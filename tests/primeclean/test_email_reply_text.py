"""Phase B's fridge question end to end in PRODUCTION mode over fakes: the stored reply is the customer's subject as a reply
and the model's answer signed by the application; that exact text is hashed, claim-checked, shown on the Telegram card,
re-checked at approval and sent through Gmail unchanged, in the customer's Gmail thread."""

from email import message_from_bytes, policy
from pathlib import Path

from app.core.enums import OutboundStatus, RefKind
from app.inbound.records import ref
from app.llm.claim_check import draft_hash
from app.orchestration import ExecutionAction as A
from tests.primeclean.builders import TOPICS, PrimeClean, deployment, signed
from tests.telegram.fakes import ALICE_CHAT

SUBJECT = "Test cleaning inquiry 3"


def ask(tmp_path: Path) -> tuple[PrimeClean, dict]:  # type: ignore[type-arg]
    pc = deployment(tmp_path)
    result = pc.ask("fridge", "en", subject=SUBJECT)
    assert result["final"]["reply_decision"] == "DRAFT_FOR_REVIEW", result["final"]
    return pc, result


def test_the_stored_reply_is_the_customers_subject_and_the_signed_answer(tmp_path: Path) -> None:
    pc, result = ask(tmp_path)
    draft = result["draft"]
    assert draft.subject == "Re: Test cleaning inquiry 3"
    assert draft.body_final == signed(TOPICS["fridge"]["reply"]["en"])
    assert draft.body_final.endswith("\n\nBest regards,\nAlex Seller\nSamplewidget Co") and draft.body_final.count("Best regards,") == 1
    assert draft.content_hash == draft_hash(draft.subject, draft.body_final)
    with pc.c.db.transaction() as uow:
        [created] = [e for e in uow.audit.list_for_subject(ref(RefKind.OUTBOUND_MESSAGE, draft.outbound_id)) if e.event_type == "DRAFT_CREATED"]
    check = created.after["claim_check"]
    assert check["passed"] and check["draft_hash"] == draft.content_hash  # the claim check ran on exactly the stored text
    assert draft.status is OutboundStatus.DRAFTED


def test_the_card_approval_and_gmail_carry_exactly_the_stored_text(tmp_path: Path) -> None:
    pc, result = ask(tmp_path)
    stored = result["draft"]
    w = pc.c.world

    pc.c.sync()
    [card] = [s for s in pc.c.telegram.sent if s.chat_id == ALICE_CHAT and s.text.startswith("Reply draft to review")]
    assert f"subject: {stored.subject}\n{stored.body_final}" in card.text  # the card shows the stored subject and body verbatim

    [approve] = pc.c.telegram.buttons_for(ALICE_CHAT, "Approve")
    pc.c.telegram.press(ALICE_CHAT, approve)
    assert pc.c.sync().outcomes == {"ACTION": 1}  # the approval re-check accepts the echoed "3" in the subject
    plan = w.plan(stored.lead_id)
    assert plan.action is A.SEND_APPROVED_MESSAGE, plan
    assert w.execute(dispatch=True, lead_id=stored.lead_id).subsystem_outcome == "ACCEPTED"

    [(raw, gmail_thread)] = pc.c.gmail.sent_calls
    sent = message_from_bytes(raw, policy=policy.default)
    assert sent["Subject"] == stored.subject
    # On the wire lines end in CRLF and the body ends with a line break (RFC 5322); nothing else differs.
    assert sent.get_content().replace("\r\n", "\n") == stored.body_final + "\n"
    assert str(sent["From"]) == "Alex Seller <" + sent["From"].addresses[0].addr_spec + ">"
    trigger = next(m for m in pc.c.gmail.messages.values() if b"Test cleaning inquiry 3" in m.raw)
    assert gmail_thread == trigger.thread_id  # sent into the customer's Gmail thread, under the customer's subject

    with pc.c.db.transaction() as uow:
        after = uow.outbound.get(stored.outbound_id)
    assert after is not None and after.status is OutboundStatus.SENT
    assert (after.subject, after.body_final, after.content_hash) == (stored.subject, stored.body_final, stored.content_hash)
