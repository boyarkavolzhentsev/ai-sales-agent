"""Q at the campaign: the approved first-contact promotion (2026-11-13) in the real first-touch composer over the FINAL
PrimeClean knowledge. It is quoted verbatim, cited as evidence and claim-checked in the first touch only; follow-ups
never carry it, and a rewritten or invented discount fails the deterministic claim check. Offline and deterministic."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from app.campaign.composer import compose_first_touch, compose_follow_up
from app.core.enums import CampaignStatus, ContactDepartment, ContactSource, ContactType, KnowledgeDomain, OutboundStatus
from app.core.models import Campaign, CampaignTargetFilter, KnowledgeEvidence, ProspectContact
from app.knowledge import ingest_directory
from app.llm import SenderIdentity, check_draft_claims
from app.llm.claim_check import draft_hash
from app.operator import CommandRejectedError
from app.operator.review import load_draft_context
from app.orchestration import ExecutionAction as A
from app.orchestration import ExecutionOwner as O
from app.persistence import Database, FrozenClock
from tests.campaign.builders import CAMPAIGN_ID, add_campaign, add_prospect, campaign_messages
from tests.operator.builders import AS_ALICE, approve_command
from tests.primeclean.builders import KNOWLEDGE, PC_NOW, PrimeClean, deployment
from tests.runtime.builders import activate_campaign
from tests.telegram.fakes import ALICE_CHAT

D = KnowledgeDomain
PROMOTION = "Contact us within 24 hours and get up to 14% off."
SENDER = SenderIdentity(sender_name="Svitlana", company_name="PrimeClean ApS")
CONTACT = ProspectContact(contact_id="ct-1", email="facility@prospect.example", name="Lena", department=ContactDepartment.SALES,
                          contact_type=ContactType.NAMED_BUSINESS, source=ContactSource.IMPORT, collected_at=PC_NOW,
                          created_at=PC_NOW, updated_at=PC_NOW)
QUESTION = "What services do you provide?"


@pytest.fixture
def db(tmp_path: Path) -> Database:
    with Database(tmp_path / "fc.sqlite3") as database:
        database.initialize_schema(FrozenClock(PC_NOW))
        with database.transaction() as uow:
            ingest_directory(uow, KNOWLEDGE, now=PC_NOW)
        yield database


def campaign(*domains: KnowledgeDomain) -> Campaign:
    return Campaign(campaign_id="camp-pc", name="PrimeClean outreach", status=CampaignStatus.ACTIVE, target_filter=CampaignTargetFilter(),
                    allowed_knowledge_domains=domains, sending_mailbox="kontakt@primecleaning.dk", max_follow_ups=1,
                    min_interval_between_follow_ups=PC_NOW - PC_NOW.replace(day=14), created_by="op", activated_by="op",
                    created_at=PC_NOW, updated_at=PC_NOW)


def first_touch(db: Database, *domains: KnowledgeDomain):  # noqa: ANN201
    with db.transaction() as uow:
        return compose_first_touch(uow, campaign(*domains), CONTACT, None, SENDER, QUESTION, PC_NOW)


def test_the_first_touch_carries_the_approved_promotion_verbatim(db: Database) -> None:
    touch = first_touch(db, D.PRODUCTS_SERVICES, D.PRICING_COMMERCIAL)
    assert PROMOTION in touch.body.split("\n") and touch.claim_check.passed
    assert "primeclean-first-contact-promotion" in {e.source_id for e in touch.evidence}
    assert "14% guaranteed" not in touch.body and "guarant" not in touch.body.lower()


def test_the_promotion_alone_still_records_its_query(db: Database) -> None:
    touch = first_touch(db, D.PRICING_COMMERCIAL)  # the services question finds no value statement in pricing knowledge
    assert PROMOTION in touch.body and touch.query is not None and touch.query.questions == ("first contact promotion",)


def test_a_campaign_that_may_not_use_pricing_knowledge_gets_no_promotion(db: Database) -> None:
    touch = first_touch(db, D.PRODUCTS_SERVICES, D.COMPANY)
    assert "14%" not in touch.body and all(e.source_id != "primeclean-first-contact-promotion" for e in touch.evidence)


def test_follow_ups_never_carry_the_promotion() -> None:
    follow = compose_follow_up(CONTACT, None, SENDER, "A short introduction from PrimeClean ApS")
    assert "14%" not in follow.body and "24" not in follow.body and follow.evidence == ()
    added = follow.body.replace("Best regards,", f"{PROMOTION}\n\nBest regards,")
    assert not check_draft_claims(follow.subject, added, (), trusted_references=("PrimeClean ApS", "Svitlana", "Lena")).passed


@pytest.mark.parametrize("rewritten", ["Contact us within 24 hours and get 14% off.", "Contact us within 24 hours and get a fixed 14% discount.",
                                       "Contact us within 48 hours and get up to 14% off.",
                                       "Contact us within 24 hours and get at least 14% off.", "Contact us within 24 hours and get up to 20% off.",
                                       "Contact us within 24 hours and get a guaranteed discount of up to 14%."])
def test_a_rewritten_promotion_fails_the_claim_check(db: Database, rewritten: str) -> None:
    touch = first_touch(db, D.PRODUCTS_SERVICES, D.PRICING_COMMERCIAL)
    body = touch.body.replace(PROMOTION, rewritten)
    assert not check_draft_claims(touch.subject, body, touch.evidence, trusted_references=("PrimeClean ApS", "Svitlana", "Lena")).passed


# ---- End to end: Stage 10 draft -> Telegram review -> Stage 7 approval and recheck -> Stage 8 dispatch -> Gmail (all fakes) ------

REWRITES = {"fixed": "Contact us within 24 hours and get a fixed 14% discount.",
            "guaranteed": "Contact us within 24 hours and get a guaranteed 14% discount.",
            "other_percentage": "Contact us within 24 hours and get up to 20% off.",
            "other_hours": "Contact us within 48 hours and get up to 14% off."}


def campaign_drafted(tmp_path: Path, *domains: KnowledgeDomain) -> tuple[PrimeClean, str]:
    """An operator-activated PrimeClean campaign, one enrolled prospect, its first touch drafted by the real executor."""
    pc = deployment(tmp_path)
    w = pc.c.world
    add_campaign(w.db, domains=domains)
    contact = add_prospect(w.db)
    activate_campaign(w.app)
    enrolled = w.app.services.campaign_enroller.enroll(CAMPAIGN_ID, contact.contact_id, correlation_id="enroll")
    assert enrolled.member_id is not None
    with w.db.transaction() as uow:
        member = uow.campaign_members.get(enrolled.member_id)
    assert member is not None and member.lead_id is not None
    w.member_id, w.lead_id = enrolled.member_id, member.lead_id
    plan = w.plan()
    assert (plan.owner, plan.action) == (O.CAMPAIGN, A.PREPARE_CAMPAIGN_TOUCH), plan
    assert w.execute().subsystem_outcome == "DRAFT_CREATED"
    [first] = campaign_messages(w.db, w.lead)
    return pc, first.outbound_id


def gmail_sends(pc: PrimeClean) -> list[str]:
    return [raw.decode("utf-8", "replace") for raw, _ in pc.c.gmail.sent_calls]


def status_of(pc: PrimeClean, outbound_id: str) -> OutboundStatus:
    with pc.c.db.transaction() as uow:
        found = uow.outbound.get(outbound_id)
    assert found is not None
    return found.status


def persisted_evidence(pc: PrimeClean, outbound_id: str) -> tuple[Any, tuple[KnowledgeEvidence, ...]]:
    """The draft's own provenance (its append-only DRAFT_CREATED event) and the evidence rebuilt from it, as the recheck does."""
    with pc.c.db.transaction() as uow:
        outbound = uow.outbound.get(outbound_id)
        assert outbound is not None
        context = load_draft_context(uow, outbound)
        assert context is not None and context.complete and context.query is not None
        evidence = []
        for location in context.cited:
            [chunk] = [c for c in uow.knowledge_index.list_chunks(location.source_id, location.source_version) if c.chunk_id == location.chunk_id]
            source = uow.knowledge_sources.get(location.source_id, location.source_version)
            assert source is not None
            evidence.append(KnowledgeEvidence(
                evidence_id=location.evidence_id, query_id=context.query.query_id, chunk_id=location.chunk_id, source_id=location.source_id,
                source_version=location.source_version, domain=location.domain, excerpt=chunk.text, score=location.score, rank=location.rank,
                approval_status=source.approval_status, external_use=source.external_use, review_by=source.review_by))
    return context, tuple(evidence)


def trusted(pc: PrimeClean) -> tuple[str, ...]:
    sender = pc.c.world.app._config.sender  # noqa: SLF001 - the same trusted values the recheck uses
    return (sender.company_name, sender.sender_name, "Lena", "Acme Prospect Ltd")


def test_e2e_the_first_touch_with_the_promotion_is_approved_rechecked_and_sent_exactly_once(tmp_path: Path) -> None:
    pc, outbound_id = campaign_drafted(tmp_path, D.PRODUCTS_SERVICES, D.PRICING_COMMERCIAL)
    w = pc.c.world
    [draft] = [m for m in w.messages() if m.outbound_id == outbound_id]
    assert PROMOTION in draft.body_final.split("\n") and draft.status is OutboundStatus.DRAFTED  # 1, 2: composed with the promotion

    context, _ = persisted_evidence(pc, outbound_id)  # 3: the promotion evidence is in the persisted provenance
    assert "primeclean-first-contact-promotion" in {location.source_id for location in context.cited}
    assert context.claim_check.passed and context.claim_check.draft_hash == draft.content_hash  # 4: it passed the claim check

    pc.c.app.service_tick(dispatch_approved=True)  # 7: before approval nothing is sent
    assert gmail_sends(pc) == [] and status_of(pc, outbound_id) is OutboundStatus.DRAFTED

    pc.c.sync()  # 5, 6: the Telegram card, approved through the real Stage 7 command, which re-runs the claim check
    [approve] = pc.c.telegram.buttons_for(ALICE_CHAT, "Approve")
    pc.c.telegram.press(ALICE_CHAT, approve)
    assert pc.c.sync().outcomes == {"ACTION": 1}
    assert status_of(pc, outbound_id) is OutboundStatus.OPERATOR_APPROVED

    plan = w.plan()
    assert (plan.owner, plan.action) == (O.CAMPAIGN, A.SEND_APPROVED_MESSAGE), plan
    assert w.execute(dispatch=True).subsystem_outcome == "ACCEPTED"  # Stage 8 -> the fake Gmail provider
    [sent] = gmail_sends(pc)  # 8: exactly one send
    assert "within 24 hours" in sent and "up to 14% off" in sent  # 9: the sent content keeps both

    for _ in range(2):  # 10: retries and reconciliation never send it again
        pc.c.app.service_tick(dispatch_approved=True)
        pc.c.app.tick(dispatch_approved=True)
    assert len(gmail_sends(pc)) == 1 and status_of(pc, outbound_id) is OutboundStatus.SENT


def test_e2e_the_recheck_accepts_the_promotion_from_persisted_evidence_only(tmp_path: Path) -> None:
    pc, outbound_id = campaign_drafted(tmp_path, D.PRODUCTS_SERVICES, D.PRICING_COMMERCIAL)
    [draft] = [m for m in pc.c.world.messages() if m.outbound_id == outbound_id]
    _, evidence = persisted_evidence(pc, outbound_id)
    assert check_draft_claims(draft.subject, draft.body_final, evidence, trusted_references=trusted(pc)).passed
    without_promotion = tuple(e for e in evidence if e.source_id != "primeclean-first-contact-promotion")
    assert not check_draft_claims(draft.subject, draft.body_final, without_promotion, trusted_references=trusted(pc)).passed
    for rewrite in REWRITES.values():
        body = draft.body_final.replace(PROMOTION, rewrite)
        assert not check_draft_claims(draft.subject, body, evidence, trusted_references=trusted(pc)).passed, rewrite


def test_e2e_the_follow_up_never_carries_the_promotion(tmp_path: Path) -> None:
    pc, outbound_id = campaign_drafted(tmp_path, D.PRODUCTS_SERVICES, D.PRICING_COMMERCIAL)
    w = pc.c.world
    w.ops.approve_draft(AS_ALICE, approve_command(w.ops.get_draft(AS_ALICE, outbound_id), f"cmd-approve-{outbound_id}"))
    assert w.execute(dispatch=True).subsystem_outcome == "ACCEPTED"
    w.advance(timedelta(days=2))
    plan = w.plan()
    assert (plan.owner, plan.action) == (O.CAMPAIGN, A.PREPARE_CAMPAIGN_TOUCH), plan
    assert w.execute().subsystem_outcome == "DRAFT_CREATED"
    first, follow_up = sorted(campaign_messages(w.db, w.lead), key=lambda m: m.sequence_no)
    assert PROMOTION in first.body_final and follow_up.sequence_no == 1
    assert "14%" not in follow_up.body_final and "24 hours" not in follow_up.body_final
    with w.db.transaction() as uow:
        context = load_draft_context(uow, follow_up)
    assert context is not None and context.cited == ()  # no promotion evidence attached to a later touch


def test_e2e_a_campaign_without_pricing_knowledge_drafts_no_promotion(tmp_path: Path) -> None:
    pc, outbound_id = campaign_drafted(tmp_path, D.PRODUCTS_SERVICES, D.COMPANY)
    [draft] = [m for m in pc.c.world.messages() if m.outbound_id == outbound_id]
    assert "14%" not in draft.body_final and "24 hours" not in draft.body_final
    with pc.c.db.transaction() as uow:
        context = load_draft_context(uow, draft)
    assert context is not None and all(location.source_id != "primeclean-first-contact-promotion" for location in context.cited)


@pytest.mark.parametrize("rewrite", sorted(REWRITES))
@pytest.mark.parametrize("consistent_hash", [False, True], ids=["body-only", "body-and-hash"])
def test_e2e_a_draft_altered_before_approval_fails_closed_and_is_never_sent(tmp_path: Path, rewrite: str, consistent_hash: bool) -> None:
    pc, outbound_id = campaign_drafted(tmp_path, D.PRODUCTS_SERVICES, D.PRICING_COMMERCIAL)
    w = pc.c.world
    with w.db.transaction() as uow:  # the stored draft is altered outside the product: there is no edit command
        current = uow.outbound.get(outbound_id)
        assert current is not None
        body = current.body_final.replace(PROMOTION, REWRITES[rewrite])
        changes: dict[str, object] = {"body_final": body, "version": current.version + 1}
        if consistent_hash:  # even with a matching content hash, the append-only claim-check record no longer matches
            changes["content_hash"] = draft_hash(current.subject, body)
        uow.outbound.update(type(current).model_validate(current.model_dump() | changes), current.version)
    detail = w.ops.get_draft(AS_ALICE, outbound_id)
    assert not detail.actionable and "CLAIM_CHECK_FAILED" in {b.value for b in detail.blockers}
    with pytest.raises(CommandRejectedError) as rejected:  # Stage 7 refuses the approval itself
        w.ops.approve_draft(AS_ALICE, approve_command(detail, f"cmd-approve-{outbound_id}"))
    expected = {"CLAIM_CHECK_FAILED"} if consistent_hash else {"CLAIM_CHECK_FAILED", "DRAFT_INTEGRITY_FAILED"}
    assert expected <= {code.value for code in rejected.value.codes}
    pc.c.sync()
    for button in pc.c.telegram.buttons_for(ALICE_CHAT, "Approve"):  # a Telegram approval is refused the same way
        pc.c.telegram.press(ALICE_CHAT, button)
        pc.c.sync()
    pc.c.app.service_tick(dispatch_approved=True)
    pc.c.app.tick(dispatch_approved=True)
    assert status_of(pc, outbound_id) is OutboundStatus.DRAFTED and gmail_sends(pc) == []
