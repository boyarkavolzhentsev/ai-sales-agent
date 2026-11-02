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
    "primeclean-services": (D.PRODUCTS_SERVICES, "EXTERNAL_OK", 5),
    "primeclean-pricing": (D.PRICING_COMMERCIAL, "EXTERNAL_OK", 4),
    "primeclean-faq": (D.FAQ, "EXTERNAL_OK", 15),
    "primeclean-objections": (D.OBJECTIONS, "EXTERNAL_OK", 14),
    "primeclean-case-office-denmark": (D.CASE_STUDIES, "EXTERNAL_OK", 15),
    "primeclean-approved-communication": (D.LEGAL_COMPLIANCE, "EXTERNAL_OK", 5),
    "primeclean-next-step-guidance": (D.MEETING_GUIDANCE, "EXTERNAL_OK", 6),
    "primeclean-sales-playbook": (D.SALES_PLAYBOOKS, "INTERNAL_ONLY", 18),
    "primeclean-icp": (D.ICP, "INTERNAL_ONLY", 2),
    "primeclean-claims-under-review": (D.LEGAL_COMPLIANCE, "INTERNAL_ONLY", 3),
}
INTERNAL = {source_id for source_id, (_, use, _) in SOURCES.items() if use == "INTERNAL_ONLY"}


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


def test_exactly_the_eleven_sources_in_their_domains(loaded: list) -> None:
    assert {item.source.source_id: (item.source.domain, item.source.external_use.value) for item in loaded} == {
        source_id: (domain, use) for source_id, (domain, use, _) in SOURCES.items()}
    assert sum(1 for item in loaded if item.source.external_use is KnowledgeExternalUse.EXTERNAL_OK) == 8
    assert sum(1 for item in loaded if item.source.external_use is KnowledgeExternalUse.INTERNAL_ONLY) == 3


def test_one_canonical_language_and_exactly_four_conversation_languages(loaded: list) -> None:
    assert {(item.source.locale, item.source.supported_locales) for item in loaded} == {("en", LANGUAGES)}


def test_approval_and_dates(loaded: list) -> None:
    for item in loaded:
        source = item.source
        assert (source.version, source.approval_status, source.approved_by) == (1, KnowledgeApprovalStatus.APPROVED, "PrimeClean ApS")
        assert source.approved_at == source.effective_from and source.effective_from.isoformat() == "2026-10-22T18:17:00+02:00"
        assert source.review_by.isoformat() == "2027-04-22T18:17:00+02:00" and source.effective_from <= PC_NOW <= source.review_by


def test_no_duplicate_identity_and_the_folder_is_the_domain(loaded: list) -> None:
    keys = [(item.source.source_id, item.source.version) for item in loaded]
    assert len(keys) == len(set(keys)) == 11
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
    assert [r.status.value for r in first] == ["INGESTED"] * 11
    assert [r.status.value for r in again] == ["UNCHANGED"] * 11
    assert facts == 0  # narrative documents: no structured value that could conflict


def test_chunks_per_source_and_in_total(db: Database) -> None:
    with db.transaction() as uow:
        per = {row[0]: row[1] for row in uow._tx.fetch_all("SELECT source_id, COUNT(*) FROM knowledge_chunks GROUP BY source_id")}  # noqa: SLF001
    assert per == {source_id: chunks for source_id, (_, _, chunks) in SOURCES.items()}
    assert sum(per.values()) == 91


def test_only_the_eight_external_sources_are_indexable(db: Database) -> None:
    with db.transaction() as uow:
        sources = indexable_sources(all_versions(uow), PC_NOW)
        chunks = uow.knowledge_index.list_chunks_for_sources({(s.source_id, s.version) for s in sources})
    assert {s.source_id for s in sources} == set(SOURCES) - INTERNAL and len(chunks) == 68


def test_offline_indexing_embeds_all_68_once(db: Database) -> None:
    first = indexer(db, cleaning_vendor(), clock=FrozenClock(PC_NOW)).run()
    again = indexer(db, cleaning_vendor(), clock=FrozenClock(PC_NOW)).run()
    assert (first.status.value, first.embedded, first.failed) == ("OK", 68, 0)
    assert (again.status.value, again.embedded) == ("OK", 0)


def test_no_source_is_stale_now_and_all_are_stale_after_review(db: Database) -> None:
    with db.transaction() as uow:
        versions = all_versions(uow)
    assert all(reason is not SourceUsability.STALE for _, reason in select_sources(versions, PC_NOW, "uk").excluded)
    assert select_sources(versions, PC_NOW.replace(year=2027, month=5), "uk").usable == ()


# ---- Internal-only: never customer-facing evidence ------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_three_internal_sources_are_excluded_in_every_language(db: Database, language: str) -> None:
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
                  "meeting_guidance/primeclean-next-step-guidance.md"]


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
