"""A, B, C, J and the internal-only boundary: the FINAL PrimeClean knowledge base itself. Offline and deterministic."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.core.enums import KnowledgeApprovalStatus, KnowledgeDomain, KnowledgeExternalUse
from app.core.models import KnowledgeSource
from app.knowledge import ingest_directory
from app.knowledge.ingestion import load_directory
from app.knowledge.metadata import SourceMetadata, select_sources, serves_locale
from app.knowledge.models import SourceUsability
from app.knowledge.semantic import all_versions, indexable_sources
from app.persistence import Database, FrozenClock
from tests.primeclean.builders import KNOWLEDGE, LANGUAGES, PC_NOW, cleaning_vendor
from tests.rag.builders import indexer

D = KnowledgeDomain
SOURCES = {
    "primeclean-company": (D.COMPANY, "EXTERNAL_OK", 4),
    "primeclean-services": (D.PRODUCTS_SERVICES, "EXTERNAL_OK", 18),
    "primeclean-pricing": (D.PRICING_COMMERCIAL, "EXTERNAL_OK", 4),
    "primeclean-faq": (D.FAQ, "EXTERNAL_OK", 19),
    "primeclean-objections": (D.OBJECTIONS, "EXTERNAL_OK", 14),
    "primeclean-case-office-denmark": (D.CASE_STUDIES, "EXTERNAL_OK", 15),
    "primeclean-approved-communication": (D.LEGAL_COMPLIANCE, "EXTERNAL_OK", 5),
    "primeclean-next-step-guidance": (D.MEETING_GUIDANCE, "EXTERNAL_OK", 6),
    "primeclean-outbound-messaging": (D.OUTBOUND_MESSAGING, "EXTERNAL_OK", 10),
    "primeclean-standard-cleaning-plan": (D.PRODUCTS_SERVICES, "EXTERNAL_OK", 16),
    "primeclean-first-contact-promotion": (D.PRICING_COMMERCIAL, "EXTERNAL_OK", 4),
    "primeclean-sales-playbook": (D.SALES_PLAYBOOKS, "INTERNAL_ONLY", 20),
    "primeclean-icp": (D.ICP, "INTERNAL_ONLY", 4),
    "primeclean-claims-under-review": (D.LEGAL_COMPLIANCE, "INTERNAL_ONLY", 13),
    "primeclean-pricing-history": (D.PRICING_COMMERCIAL, "INTERNAL_ONLY", 5),
    "primeclean-contract-terms-history": (D.LEGAL_COMPLIANCE, "INTERNAL_ONLY", 5),
    "primeclean-knowledge-provenance": (D.LEGAL_COMPLIANCE, "INTERNAL_ONLY", 7),
}
INTERNAL = {source_id for source_id, (_, use, _) in SOURCES.items() if use == "INTERNAL_ONLY"}
# The November 2026 updates: materially changed sources are version 2, new sources version 1.
UPDATED = {"primeclean-company", "primeclean-services", "primeclean-faq", "primeclean-claims-under-review",
           "primeclean-icp", "primeclean-sales-playbook"}
FIRST_APPROVAL = ("2026-10-22T18:17:00+02:00", "2027-04-22T18:17:00+02:00")
AUDIT_APPROVAL = ("2026-11-02T09:00:00+01:00", "2027-05-02T09:00:00+02:00")  # the Sent-mail audit
PLAN_APPROVAL = ("2026-11-04T09:00:00+01:00", "2027-05-04T09:00:00+02:00")  # the supplied standard cleaning plan
PROMOTION_APPROVAL = ("2026-11-13T09:00:00+01:00", "2027-05-13T09:00:00+02:00")  # the approved first-contact promotion
APPROVAL = {source_id: FIRST_APPROVAL for source_id in SOURCES} | {source_id: AUDIT_APPROVAL for source_id in UPDATED} | {
    "primeclean-pricing-history": AUDIT_APPROVAL, "primeclean-contract-terms-history": AUDIT_APPROVAL,
    "primeclean-standard-cleaning-plan": PLAN_APPROVAL, "primeclean-first-contact-promotion": PROMOTION_APPROVAL,
    "primeclean-outbound-messaging": PROMOTION_APPROVAL, "primeclean-knowledge-provenance": PROMOTION_APPROVAL}


@pytest.fixture(scope="module")
def loaded() -> list:
    return load_directory(KNOWLEDGE)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    with Database(tmp_path / "pc.sqlite3") as database:
        database.initialize_schema(FrozenClock(PC_NOW))
        with database.transaction() as uow:
            ingest_directory(uow, KNOWLEDGE, now=PC_NOW)
        yield database


def body(name: str) -> str:
    return (KNOWLEDGE / name).read_text(encoding="utf-8").split("---", 2)[2]


# ---- A: metadata ----------------------------------------------------------------------------------------------------


def test_exactly_the_seventeen_sources_in_their_domains(loaded: list) -> None:
    assert {item.source.source_id: (item.source.domain, item.source.external_use.value) for item in loaded} == {
        source_id: (domain, use) for source_id, (domain, use, _) in SOURCES.items()}
    assert sum(1 for item in loaded if item.source.external_use is KnowledgeExternalUse.EXTERNAL_OK) == 11
    assert sum(1 for item in loaded if item.source.external_use is KnowledgeExternalUse.INTERNAL_ONLY) == 6


def test_one_canonical_language_and_exactly_four_conversation_languages(loaded: list) -> None:
    assert {(item.source.locale, item.source.supported_locales) for item in loaded} == {("en", LANGUAGES)}


def test_approval_and_dates(loaded: list) -> None:
    for item in loaded:
        source = item.source
        version = 2 if source.source_id in UPDATED else 1
        effective, review = APPROVAL[source.source_id]
        assert (source.version, source.approval_status, source.approved_by) == (version, KnowledgeApprovalStatus.APPROVED, "PrimeClean ApS")
        assert source.approved_at == source.effective_from and source.effective_from.isoformat() == effective
        assert source.review_by.isoformat() == review and source.effective_from <= PC_NOW <= source.review_by


def test_no_duplicate_identity_and_the_folder_is_the_domain(loaded: list) -> None:
    keys = [(item.source.source_id, item.source.version) for item in loaded]
    assert len(keys) == len(set(keys)) == 17
    assert all(item.source.path.replace("\\", "/").startswith(f"{_folder(item.source.domain)}/") for item in loaded)


def _folder(domain: KnowledgeDomain) -> str:
    from app.knowledge.metadata import DOMAIN_DIRECTORIES
    return DOMAIN_DIRECTORIES[domain]


# ---- B / C: ingestion and indexing ---------------------------------------------------------------------------------


def test_ingestion_and_re_ingestion(tmp_path: Path) -> None:
    with Database(tmp_path / "i.sqlite3") as database:
        database.initialize_schema(FrozenClock(PC_NOW))
        with database.transaction() as uow:
            first = ingest_directory(uow, KNOWLEDGE, now=PC_NOW)
        with database.transaction() as uow:
            again = ingest_directory(uow, KNOWLEDGE, now=PC_NOW + timedelta(minutes=5))
            facts = uow._tx.fetch_one("SELECT COUNT(*) FROM knowledge_facts")[0]  # noqa: SLF001
    assert [r.status.value for r in first] == ["INGESTED"] * 17
    assert [r.status.value for r in again] == ["UNCHANGED"] * 17
    assert facts == 0  # narrative documents: no structured value that could conflict


def test_chunks_per_source_and_in_total(db: Database) -> None:
    with db.transaction() as uow:
        per = {row[0]: row[1] for row in uow._tx.fetch_all("SELECT source_id, COUNT(*) FROM knowledge_chunks GROUP BY source_id")}  # noqa: SLF001
    assert per == {source_id: chunks for source_id, (_, _, chunks) in SOURCES.items()}
    assert sum(per.values()) == 169


def test_only_the_eleven_external_sources_are_indexable(db: Database) -> None:
    with db.transaction() as uow:
        sources = indexable_sources(all_versions(uow), PC_NOW)
        chunks = uow.knowledge_index.list_chunks_for_sources({(s.source_id, s.version) for s in sources})
    assert {s.source_id for s in sources} == set(SOURCES) - INTERNAL and len(chunks) == 115


def test_offline_indexing_embeds_all_115_once(db: Database) -> None:
    first = indexer(db, cleaning_vendor(), clock=FrozenClock(PC_NOW)).run()
    again = indexer(db, cleaning_vendor(), clock=FrozenClock(PC_NOW)).run()
    assert (first.status.value, first.embedded, first.failed) == ("OK", 115, 0)
    assert (again.status.value, again.embedded) == ("OK", 0)


def test_no_source_is_stale_now_and_all_are_stale_after_review(db: Database) -> None:
    with db.transaction() as uow:
        versions = all_versions(uow)
    assert all(reason is not SourceUsability.STALE for _, reason in select_sources(versions, PC_NOW, "uk").excluded)
    assert select_sources(versions, PC_NOW.replace(year=2027, month=5), "uk").usable == ()


# ---- Internal-only: never customer-facing evidence ------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_six_internal_sources_are_excluded_in_every_language(db: Database, language: str) -> None:
    with db.transaction() as uow:
        selection = select_sources(all_versions(uow), PC_NOW, language)
    assert {s.source_id for s in selection.usable} == set(SOURCES) - INTERNAL
    assert {(s.source_id, reason) for s, reason in selection.excluded} == {(i, SourceUsability.INTERNAL_ONLY) for i in INTERNAL}


def test_inbound_replies_never_read_the_playbook_or_icp_domains() -> None:
    from app.inbound.knowledge_query import INTENT_DOMAINS
    allowed = {domain for domains, _ in INTENT_DOMAINS.values() for domain in domains}
    assert D.SALES_PLAYBOOKS not in allowed and D.ICP not in allowed  # documented limitation: no internal-guidance channel yet


# ---- J: the supplied risky claims ----------------------------------------------------------------------------------

EXTERNAL_FILES = ["company/primeclean-company.md", "products/primeclean-services.md", "pricing/primeclean-pricing.md",
                  "faq/primeclean-faq.md", "objections/primeclean-objections.md", "legal_compliance/primeclean-approved-communication.md",
                  "meeting_guidance/primeclean-next-step-guidance.md", "outbound_messaging/primeclean-outbound-messaging.md",
                  "products/primeclean-standard-cleaning-plan.md", "pricing/primeclean-first-contact-promotion.md"]


def test_the_absolute_guarantees_are_held_internal_only() -> None:
    held = (KNOWLEDGE / "legal_compliance/primeclean-claims-under-review.md").read_text(encoding="utf-8")
    assert "external_use: INTERNAL_ONLY" in held
    assert "PrimeClean guarantees confidentiality and security at the site." in held
    assert "та гарантуємо якість кожного виконання." in held
    for name in [*EXTERNAL_FILES, "case_studies/primeclean-case-office-denmark.md"]:
        assert not re.search(r"(?i)guarant|гарант", body(name)), name


@pytest.mark.parametrize("figure", ["100% customer satisfaction", "Within 48 hours", "no employee complaints", "three times per week"])
def test_case_results_exist_only_in_the_case_study(figure: str) -> None:
    case = body("case_studies/primeclean-case-office-denmark.md")
    assert figure in case and "describes this one client only" in case and "not a promise to other customers" in case
    for name in EXTERNAL_FILES:
        assert figure.lower() not in body(name).lower(), name


def test_the_objections_carry_english_and_the_approved_ukrainian() -> None:
    text = body("objections/primeclean-objections.md")
    assert len(re.findall(r"^## ", text, re.M)) == 13 == text.count("Next step:")
    assert text.count("Approved response (canonical English rendering):") == 13
    assert text.count("Approved response (original approved Ukrainian wording):") == 13
    assert "## We need guarantees" not in text


def test_pricing_states_no_value() -> None:
    pricing = body("pricing/primeclean-pricing.md")
    assert "Pricing is calculated individually rather than from a fixed hourly rate." in pricing
    assert not re.search(r"\d", pricing) and not re.search(r"(?i)\b(?:eur|dkk|kr)\b", pricing)


# ---- The locale model -----------------------------------------------------------------------------------------------


def _meta(**overrides: object) -> dict:
    return {"source_id": "s1", "domain": "FAQ", "title": "t", "version": 1, "approval_status": "APPROVED",
            "external_use": "EXTERNAL_OK", "approved_by": "PrimeClean ApS", "approved_at": "2026-10-22T18:17:00+02:00",
            "effective_from": "2026-10-22T18:17:00+02:00", "review_by": "2027-04-22T18:17:00+02:00", "locale": "en", "tags": []} | overrides


def source(**overrides: object) -> KnowledgeSource:
    meta = SourceMetadata.model_validate(_meta(**overrides))
    return KnowledgeSource(source_id=meta.source_id, domain=meta.domain, title=meta.title, path="faq/x.md", version=meta.version,
                           content_hash="0" * 64, approval_status=meta.approval_status, external_use=meta.external_use,
                           approved_by=meta.approved_by, approved_at=meta.approved_at, effective_from=meta.effective_from,
                           review_by=meta.review_by, locale=meta.locale, supported_locales=meta.supported_locales or (), tags=meta.tags)


@pytest.mark.parametrize("locales", [["*"], ["multilingual"], ["en", "*"], ["uk", "ru"], ["en", "uk", "uk"], ["en", "en-GB"], []])
def test_the_language_list_is_explicit_complete_and_unrepeated(locales: list[str]) -> None:
    with pytest.raises(ValueError):
        source(supported_locales=locales)


def test_a_source_without_a_list_serves_its_own_language_only() -> None:
    plain = source()
    assert serves_locale(plain, "en-GB") and not any(serves_locale(plain, tag) for tag in ("uk", "ru", "da"))


@pytest.mark.parametrize("language", LANGUAGES)
def test_broadening_the_language_never_broadens_anything_else(language: str) -> None:
    langs = list(LANGUAGES)
    cases = {
        SourceUsability.INTERNAL_ONLY: source(source_id="a", external_use="INTERNAL_ONLY", supported_locales=langs),
        SourceUsability.NOT_APPROVED: source(source_id="b", approval_status="DRAFT", approved_by=None, approved_at=None, supported_locales=langs),
        SourceUsability.STALE: source(source_id="c", effective_from="2025-01-01T00:00:00+00:00", review_by="2025-06-01T00:00:00+00:00",
                                      approved_at="2025-01-01T00:00:00+00:00", supported_locales=langs),
        SourceUsability.NOT_YET_EFFECTIVE: source(source_id="d", effective_from="2027-01-01T00:00:00+00:00",
                                                  review_by="2027-06-01T00:00:00+00:00", supported_locales=langs),
    }
    selection = select_sources(cases.values(), PC_NOW, language)
    assert selection.usable == () and {reason for _, reason in selection.excluded} == set(cases)


def test_an_unlisted_language_is_still_a_mismatch() -> None:
    selection = select_sources([source(supported_locales=list(LANGUAGES))], PC_NOW, "de")
    assert selection.excluded[0][1] is SourceUsability.LOCALE_MISMATCH


# ---- The deployment's language settings -------------------------------------------------------------------------------


def _problems(tmp_path: Path, **values: str) -> tuple[str, ...]:
    from app.runtime.env import load_config
    from app.runtime.errors import ConfigError
    from tests.runtime.builders import env
    try:
        load_config(env(tmp_path / "agent.sqlite3", **values), now=PC_NOW)
    except ConfigError as exc:
        return exc.problems
    return ()


def test_the_default_is_english_only_and_primeclean_loads(tmp_path: Path) -> None:
    from app.runtime.env import load_config
    from tests.runtime.builders import env
    default = load_config(env(tmp_path / "agent.sqlite3"), now=PC_NOW)
    assert default.inbound_config().conversation_locales == ("en",)
    configured = load_config(env(tmp_path / "agent.sqlite3", KNOWLEDGE_LOCALE="en", CONVERSATION_LOCALES="en,uk,ru,da"), now=PC_NOW)
    assert configured.inbound_config().conversation_locales == LANGUAGES


@pytest.mark.parametrize("values", [{"CONVERSATION_LOCALES": "uk,ru,da"}, {"CONVERSATION_LOCALES": "en,uk,uk"},
                                    {"CONVERSATION_LOCALES": "en,*"}, {"CONVERSATION_LOCALES": "en,multilingual"},
                                    {"KNOWLEDGE_LOCALE": "english"}])
def test_invalid_language_settings_fail_at_load(tmp_path: Path, values: dict[str, str]) -> None:
    assert _problems(tmp_path, **values)


# ---- The Sent-mail audit update (2026-11-02) ------------------------------------------------------------------------

ALL_FILES = sorted(str(path.relative_to(KNOWLEDGE)).replace("\\", "/") for path in KNOWLEDGE.rglob("*.md") if path.name != "README.md")
INTERNAL_FILES = ["sales_playbooks/primeclean-sales-playbook.md", "icp/primeclean-icp.md", "legal_compliance/primeclean-claims-under-review.md",
                  "pricing/primeclean-pricing-history.md", "legal_compliance/primeclean-contract-terms-history.md",
                  "legal_compliance/primeclean-knowledge-provenance.md"]
CUSTOMER_FACING = [*EXTERNAL_FILES, "case_studies/primeclean-case-office-denmark.md"]
# The sources that state facts to customers (the approved-communication rules name forbidden topics, e.g. "insurance details").
FACT_SOURCES = [name for name in CUSTOMER_FACING if name != "legal_compliance/primeclean-approved-communication.md"]
# The one approved discount (2026-11-13): the first-contact promotion, in its approved wordings.
PROMOTION = {"en": "Contact us within 24 hours and get up to 14% off.",
             "uk": "Зв’яжіться з нами протягом 24 годин та встигніть отримати знижку до 14%!",
             "ru": "Свяжитесь с нами в течение 24 часов и получите скидку до 14%.",
             "da": "Kontakt os inden for 24 timer og få op til 14% rabat."}
PROMOTION_FILES = {"pricing/primeclean-first-contact-promotion.md", "outbound_messaging/primeclean-outbound-messaging.md"}


def without_promotion(text: str) -> str:
    """The text with the approved promotion and its usage rule removed: what is left must hold no discount at all."""
    text = re.sub(r"\n## First-contact promotion\n.*?(?=\n## )", "\n", text, flags=re.S)
    for wording in PROMOTION.values():
        text = text.replace(wording, "")
    return text


COMPANY_NUMBERS = {"46279999", "50194199", "4550194199"}  # the CVR, and the company phone with or without +45


def test_the_cvr_is_46279999_and_the_phone_number_is_never_a_cvr() -> None:
    company = body("company/primeclean-company.md")
    assert "CVR: 46279999" in company and "Phone: +45 50 19 41 99" in company
    assert body("faq/primeclean-faq.md").count("CVR: 46279999.") == 2
    for name in ALL_FILES:
        text = (KNOWLEDGE / name).read_text(encoding="utf-8")
        assert "50194199" not in text, name  # the phone digits written as one number, as the old CVR was
        assert {re.sub(r"\D", "", n) for n in re.findall(r"CVR\W{0,3}(\d[\d ]{6,}\d)", text)} <= {"46279999"}, name


def test_the_cvr_correction_keeps_its_provenance() -> None:
    audit = body("legal_compliance/primeclean-knowledge-provenance.md")
    assert "appears to have confused the phone number with the CVR" in audit and "PrimeClean historical Sent-mail audit, 2026" in audit
    held = body("legal_compliance/primeclean-claims-under-review.md")
    assert "(PrimeClean ApS, CVR: 46279999)" in held and "CVR correction:" in held


@pytest.mark.parametrize("service", ["Regular office cleaning", "General cleaning", "Window cleaning", "Regular private-home cleaning",
                                     "Move-out and move-in cleaning", "Deep cleaning", "Start-up deep cleaning before recurring service",
                                     "Post-construction and post-renovation cleaning", "Construction-site and container cleaning",
                                     "After-event cleaning", "Staircase cleaning"])
def test_every_service_line_is_a_customer_facing_section(service: str) -> None:
    assert f"\n## {service}\n" in body("products/primeclean-services.md")


def test_the_service_scope_is_qualified_not_unconditional() -> None:
    assert "not every service is available for every property, date or location" in body("products/primeclean-services.md")
    assert "Each service is agreed case by case in a written offer." in body("faq/primeclean-faq.md")
    assert "business customers and private homes" in body("company/primeclean-company.md")


def test_operational_practices_are_stated() -> None:
    services, faq = body("products/primeclean-services.md"), body("faq/primeclean-faq.md")
    assert "Recurring cleaning follows a written cleaning plan" in services and "## Will there be a cleaning plan?" in faq
    assert "the same cleaner where possible" in services and "PrimeClean arranges a substitute" in faq
    assert "PrimeClean carries out its own quality inspections" in services
    assert "Invoices are sent by email. Business customers can receive invoices electronically via EAN." in faq
    assert "Cashless payment by invoice (faktura)." in faq and "MobilePay" not in faq
    assert "a short call, by photos you send, or by a non-binding site visit, and sends a written offer" in faq


def test_the_tax_deduction_is_conditional_and_has_no_percentage() -> None:
    answer = body("faq/primeclean-faq.md").split("## Can I get a tax deduction for home cleaning?")[1]
    assert "may be able to" in answer and "applicable Danish rules" in answer and "cannot confirm it" in answer
    assert not re.search(r"\d", answer)


def test_the_standard_exclusions_are_scope_boundaries_not_rules() -> None:
    services = body("products/primeclean-services.md")
    for item in ["cleaning of window glass", "washing of walls and ceilings", "wiping of electronics", "removal of heavy waste"]:
        assert item in services
    assert "Unless they are specifically included in the offer" in services and "not fixed rules" in services


def test_the_outbound_messaging_source(loaded: list) -> None:
    [item] = [i for i in loaded if i.source.source_id == "primeclean-outbound-messaging"]
    assert (item.source.domain, item.source.external_use, item.source.supported_locales) == (
        D.OUTBOUND_MESSAGING, KnowledgeExternalUse.EXTERNAL_OK, LANGUAGES)
    text = without_promotion(body("outbound_messaging/primeclean-outbound-messaging.md"))
    for heading in ["Opening", "Offer structure", "Next step and call to action", "Qualification questions", "Follow-up",
                    "Polite close when the customer declines", "Deep or main cleaning on request"]:
        assert f"\n## {heading}\n" in text
    assert "Mange tak for din henvendelse" in text and "Thank you for your inquiry" in text
    assert not re.search(r"(?i)\b(?!2026\b)\d{2,}|\b(?:kr|dkk|eur|moms)\b|%|guarant", text)  # no price, rate or promise (2026: provenance)


def test_stage6_never_routes_to_outbound_messaging() -> None:
    from app.inbound.knowledge_query import INTENT_DOMAINS
    assert D.OUTBOUND_MESSAGING not in {domain for domains, _ in INTENT_DOMAINS.values() for domain in domains}


@pytest.mark.parametrize("name", INTERNAL_FILES)
def test_the_held_and_historical_sources_are_internal_only(name: str) -> None:
    assert "external_use: INTERNAL_ONLY" in (KNOWLEDGE / name).read_text(encoding="utf-8")


def test_the_segments_are_internal_guidance() -> None:
    for name in ["icp/primeclean-icp.md", "sales_playbooks/primeclean-sales-playbook.md"]:
        assert all(f"\n{segment}\n" in body(name) for segment in ("PRIVATE", "BUSINESS", "CONSTRUCTION")), name


def test_historical_hourly_rates_exist_only_internally() -> None:
    history = body("pricing/primeclean-pricing-history.md")
    assert "300 DKK excluding VAT per hour per person" in history and "350 DKK excluding VAT per hour per person" in history
    assert "MobilePay appeared as an additional option" in history
    for name in CUSTOMER_FACING:
        assert not re.search(r"\b(?:250|300|350|375|400|437|500)\b", body(name)), name


def test_contract_terms_exist_only_internally() -> None:
    terms = body("legal_compliance/primeclean-contract-terms-history.md")
    assert "50% of the visit price" in terms and "25,000 DKK penalty" in terms and "current month plus 30 days" in terms
    for name in FACT_SOURCES:
        assert not re.search(r"(?i)cancellation|non-solicitation|penalty|notice period|reminder fee|within 8 days", body(name)), name


@pytest.mark.parametrize("claim", ["24-hour satisfaction guarantee", "Move-out inspection guarantee", "Full satisfaction or free return",
                                   "Fixed-price guarantee", "Exact arrival time and efficiency", "Insurance and liability",
                                   "Named client references", "Discounts and promotional offers"])
def test_the_historical_claims_are_held(claim: str) -> None:
    assert f"\n## {claim}\n" in body("legal_compliance/primeclean-claims-under-review.md")
    for name in FACT_SOURCES:
        assert not re.search(r"(?i)insur|forsikr|flyttesyn|rabat|знижк|скидк", without_promotion(body(name))), name


@pytest.mark.parametrize("name", ALL_FILES)
def test_no_customer_personal_data_is_imported(name: str) -> None:
    text = (KNOWLEDGE / name).read_text(encoding="utf-8")
    assert set(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", text)) <= {"kontakt@primecleaning.dk"}, name  # only the company address
    numbers = {re.sub(r"\D", "", n) for n in re.findall(r"(?<![\w-])(?:\+45 ?)?\d{2} ?\d{2} ?\d{2} ?\d{2}(?![\w-])", text)}
    assert numbers <= COMPANY_NUMBERS, name  # no customer phone number or customer CVR
    assert not re.search(r"(?i)\breg\.?\s*(?:nr|no)?\.?:?\s*\d{4}|\bkonto(?:nr)?\.?:?\s*\d|\b\d{13}\b", text), name  # bank, EAN
    assert not re.search(r"(?i)\b\w+(?:vej|gade|allé|torv|vænge)\s+\d", text), name  # no street address


# ---- The approved first-contact promotion (2026-11-13) ----------------------------------------------------------------


def test_the_promotion_is_approved_external_pricing_knowledge(loaded: list) -> None:
    [item] = [i for i in loaded if i.source.source_id == "primeclean-first-contact-promotion"]
    assert (item.source.domain, item.source.external_use, item.source.approval_status) == (
        D.PRICING_COMMERCIAL, KnowledgeExternalUse.EXTERNAL_OK, KnowledgeApprovalStatus.APPROVED)
    assert "first-contact-promotion" in item.source.tags
    text = body("pricing/primeclean-first-contact-promotion.md")
    assert all(wording in text for wording in PROMOTION.values())
    assert "It is a maximum, not a fixed amount" in text and "confirmed in the individual offer" in text
    assert "It does not state which services the discount applies to" in text


def test_the_promotion_is_first_contact_guidance_only() -> None:
    section = body("outbound_messaging/primeclean-outbound-messaging.md").split("## First-contact promotion")[1].split("\n## ")[0]
    assert PROMOTION["en"] in section and "only there" in section and "Do not add the promotion to follow-ups" in section


def test_the_only_discount_in_customer_facing_knowledge_is_up_to_14_percent() -> None:
    from app.llm.claim_check import extract_claims
    for name in CUSTOMER_FACING:
        discounts = {c.normalized for c in extract_claims(body(name)) if c.normalized.startswith("discount")}
        assert discounts <= ({"discount up to 14%"} if name in PROMOTION_FILES else set()), (name, discounts)


def test_every_other_discount_stays_held() -> None:
    held = body("legal_compliance/primeclean-claims-under-review.md")
    assert "## Discounts and promotional offers" in held and "Every other discount, including the historical ones above, remains held." in held


# ---- The standard cleaning plan (user-supplied, 2026-11-04) ---------------------------------------------------------------

PLAN = "products/primeclean-standard-cleaning-plan.md"


def section(name: str, heading: str) -> str:
    return body(name).split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0]


@pytest.mark.parametrize("area,tasks", [
    ("all rooms", ["accessible horizontal surfaces, such as window sills, tables, shelving, furnishings, table lamps and wall lamps",
                   "vacuuming all floors", "wet cleaning (mopping) of hard floors", "doors, door frames and light switches",
                   "removing cobwebs", "vacuuming upholstered furniture", "arranging sofa cushions", "wiping picture frames"]),
    ("kitchen", ["wiping the dining table", "cleaning and descaling the kitchen sink", "wiping kitchen appliances on the outside",
                 "wiping cabinet doors on the outside", "wiping the refrigerator on the outside", "vacuuming the floor",
                 "wet cleaning (mopping) the floor", "chairs and other accessible furniture surfaces on the outside"]),
    ("bathroom", ["washing sinks", "cleaning and descaling toilet seats and toilet bowls", "cleaning and descaling taps", "cleaning mirrors",
                  "cleaning and descaling the shower cabin or bathtub", "bathroom fittings and shower heads", "wiping skirting boards",
                  "vacuuming the floor", "wet cleaning (mopping) the floor"]),
])
def test_the_standard_plan_includes_every_supplied_task(area: str, tasks: list[str]) -> None:
    text = section(PLAN, f"## Included in standard cleaning: {area}")
    assert all(task in text for task in tasks), [task for task in tasks if task not in text]


@pytest.mark.parametrize("heading,tasks", [
    ("## Extra services: appliances", ["cleaning the inside of the refrigerator", "deep cleaning of the oven, including the inside of the oven"]),
    ("## Extra services: general household tasks", ["washing dishes", "taking out the rubbish", "televisions, phones and computers",
                                                     "descaling and cleaning the shower walls", "cleaning drains", "removing mould",
                                                     "window cleaning", "ironing", "changing bed linen", "laundry",
                                                     "similar household tasks agreed separately"]),
])
def test_every_extra_service_is_outside_the_standard_package(heading: str, tasks: list[str]) -> None:
    text = section(PLAN, heading)
    assert "Not included in the standard cleaning; available for an additional charge or by separate agreement" in text
    assert all(task in text for task in tasks), [task for task in tasks if task not in text]


@pytest.mark.parametrize("extra", ["inside of the refrigerator", "inside of the oven", "dishes", "rubbish", "electronics", "televisions",
                                   "shower walls", "drains", "mould", "window cleaning", "ironing", "bed linen", "laundry"])
def test_no_extra_service_is_listed_as_standard(extra: str) -> None:
    for area in ("all rooms", "kitchen", "bathroom"):
        included = [line for line in section(PLAN, f"## Included in standard cleaning: {area}").splitlines() if line.startswith("- ")]
        assert not any(extra in line for line in included), (area, extra)


def test_the_plan_answers_narrow_questions_in_their_own_sections() -> None:
    plan = body(PLAN)
    for question in ["Do you clean inside the refrigerator?", "Do you clean the oven?", "Do you wash dishes?", "Do you take out the rubbish?",
                     "Do you clean electronics?", "Is window cleaning included in the standard cleaning?", "Do you remove mould?",
                     "Do you clean drains?", "Do you change bed linen, do laundry or iron?", "Do you descale the shower walls?"]:
        answer = section(PLAN, f"### {question}")
        assert "available for an additional charge or by separate agreement" in answer, question
    assert "PrimeClean offers window cleaning, but it is not included in the standard cleaning plan" in plan
    assert "The tasks apply to accessible surfaces and areas" in plan and "where possible, and are agreed case by case" in plan


def test_the_plan_states_no_price_term_or_promise() -> None:
    plan = body(PLAN)
    assert not re.search(r"\d", plan)  # "an additional charge" is never an amount
    assert not re.search(r"(?i)guarant|insur|cancel|deadline|within \w+ (?:hours|days)|sla\b|response time", plan)


def test_existing_scope_boundaries_are_kept_beside_the_plan() -> None:
    services = body("products/primeclean-services.md")
    assert "removal of heavy waste or furniture" in services and "wiping of electronics such as TVs, computers and screens" in services
    assert "PrimeClean ApS provides window cleaning." in services


def test_the_supplied_plan_does_not_restore_the_outdated_cvr() -> None:
    provenance = body("legal_compliance/primeclean-knowledge-provenance.md")
    assert "treated as outdated, conflicting metadata and was not copied. The company CVR remains 46279999." in provenance
    assert "CVR" not in body(PLAN)
