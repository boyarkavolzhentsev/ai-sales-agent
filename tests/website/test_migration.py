"""Items 44-45, 93: schema v14. A pure v13 database, seeded with raw SQL (no current repository), keeps
every row; Stage 18 jobs and Stage 19 embeddings survive; initializing again changes nothing."""

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from app.core.models import ProspectContact
from app.persistence import Database, FrozenClock
from app.persistence.migrations import MIGRATIONS, apply_migrations, latest_version
from tests.inbound.builders import NOW
from tests.rag.builders import indexer, ingest, knowledge_dir
from tests.rag.fakes import Vendor

TEXT = "2026-01-01T00:00:00.000000Z"


def contact_json(contact_id: str, email: str) -> str:
    return json.dumps({"contact_id": contact_id, "company_id": None, "email": email, "name": None, "role_title": None,
                       "department": "GENERAL", "contact_type": "NAMED_BUSINESS", "source": "INBOUND", "source_ref": None,
                       "collected_at": NOW.isoformat(), "email_validity": "UNKNOWN", "timezone": None, "locale": None,
                       "created_at": NOW.isoformat(), "updated_at": NOW.isoformat(), "version": 1})


def v13_database(path: Path) -> None:
    raw = sqlite3.connect(path, isolation_level=None)
    raw.execute("PRAGMA foreign_keys = ON")
    assert apply_migrations(raw, FrozenClock(NOW), MIGRATIONS[:13]) == 13
    raw.execute("INSERT INTO contacts (contact_id, company_id, email, created_at, updated_at, version, data) VALUES (?, NULL, ?, ?, ?, 1, ?)",
                ("ct_1", "buyer@prospect.example", TEXT, TEXT, contact_json("ct_1", "buyer@prospect.example")))
    lead = json.dumps({"lead_id": "ld_1", "version": 2})
    raw.execute("INSERT INTO leads (lead_id, contact_id, company_id, campaign_id, stage, status, created_at, updated_at, version, data) "
                "VALUES ('ld_1', 'ct_1', NULL, NULL, 'ENGAGED', 'AUTOMATED', ?, ?, 2, ?)", (TEXT, TEXT, lead))
    raw.execute("INSERT INTO email_threads (thread_id, mailbox, lead_id, version, data) VALUES ('th_1', 'sales@example.com', 'ld_1', 1, ?)",
                (json.dumps({"version": 1}),))
    raw.execute("INSERT INTO email_messages (message_id, rfc_message_id, thread_id, direction, occurred_at, data) "
                "VALUES ('em_1', '<a@b>', 'th_1', 'INBOUND', ?, '{}')", (TEXT,))
    raw.execute("INSERT INTO ai_enrichment_jobs (job_id, kind, message_id, lead_id, status, due_at, updated_at, version, data) "
                "VALUES ('job_1', 'QUALIFICATION_EXTRACTION', 'em_1', 'ld_1', 'RETRY_WAIT', ?, ?, 1, ?)",
                (TEXT, TEXT, json.dumps({"version": 1})))
    raw.close()
    with Database(path) as db:  # Stage 19 data, by the real indexer: it touches no contact
        ingest(db, knowledge_dir(path.parent))
        assert indexer(db, Vendor()).run().embedded > 0


def rows(path: Path, sql: str) -> list[tuple[object, ...]]:
    raw = sqlite3.connect(path)
    try:
        return [tuple(r) for r in raw.execute(sql)]
    finally:
        raw.close()


def test_a_fresh_database_reaches_v14(tmp_path: Path) -> None:
    with Database(tmp_path / "fresh.sqlite3") as db:
        assert db.initialize_schema(FrozenClock(NOW)) == latest_version() == 15
    assert MIGRATIONS[13].name == "website_channel"  # v14 (v15 follows: operator translations)
    tables = {r[0] for r in rows(tmp_path / "fresh.sqlite3", "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"website_conversations", "website_messages"} <= tables
    assert not any("_v14" in name for name in tables)


def test_v13_upgrades_with_every_row_intact(tmp_path: Path) -> None:
    path = tmp_path / "v13.sqlite3"
    v13_database(path)
    before = {table: rows(path, f"SELECT * FROM {table}") for table in ("leads", "email_threads", "email_messages", "ai_enrichment_jobs",
                                                                     "knowledge_embeddings", "knowledge_chunks")}
    assert before["knowledge_embeddings"] and before["ai_enrichment_jobs"]
    with Database(path) as db:
        assert db.initialize_schema(FrozenClock(NOW + timedelta(days=1))) == 15
        assert db.initialize_schema(FrozenClock(NOW + timedelta(days=2))) == 15  # repeatable
        with db.transaction() as uow:
            contact = uow.contacts.get("ct_1")
            assert isinstance(contact, ProspectContact) and contact.email == "buyer@prospect.example" and contact.website_identity is None
            assert uow.contacts.get_by_email("buyer@prospect.example") == contact
            assert contact.identity == "buyer@prospect.example"
    for table, content in before.items():
        assert rows(path, f"SELECT * FROM {table}") == content, table
    assert rows(path, "SELECT contact_id, email, website_identity FROM contacts") == [("ct_1", "buyer@prospect.example", None)]
    assert rows(path, "PRAGMA foreign_key_check") == []
    assert [r[0] for r in rows(path, "SELECT version FROM schema_version ORDER BY version")] == list(range(1, 16))


def test_foreign_keys_still_point_at_contacts_after_the_rebuild(tmp_path: Path) -> None:
    path = tmp_path / "v13.sqlite3"
    v13_database(path)
    with Database(path) as db:
        db.initialize_schema(FrozenClock(NOW))
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA foreign_keys = ON")
    try:
        references = {r[2] for r in raw.execute("PRAGMA foreign_key_list(leads)")}
        assert "contacts" in references and "contacts_v14" not in references
        try:
            raw.execute("DELETE FROM contacts WHERE contact_id = 'ct_1'")
        except sqlite3.IntegrityError:
            return
        raise AssertionError("the foreign key is no longer enforced")
    finally:
        raw.close()


def test_email_stays_unique_and_many_anonymous_contacts_can_coexist(tmp_path: Path) -> None:
    from app.core.enums import ContactDepartment, ContactSource, ContactType
    from app.persistence.errors import PersistenceError
    with Database(tmp_path / "fresh.sqlite3") as db:
        db.initialize_schema(FrozenClock(NOW))

        def contact(contact_id: str, **fields: str) -> ProspectContact:
            return ProspectContact(contact_id=contact_id, department=ContactDepartment.GENERAL, contact_type=ContactType.WEBSITE_VISITOR,
                                   source=ContactSource.INBOUND, collected_at=NOW, created_at=NOW, updated_at=NOW, **fields)
        with db.transaction() as uow:
            uow.contacts.add(contact("a", website_identity="website-visitor:vis_a"))
            uow.contacts.add(contact("b", website_identity="website-visitor:vis_b"))
            uow.contacts.add(contact("c", email="x@example.com"))
            assert uow.contacts.get_by_website_identity("website-visitor:vis_b").contact_id == "b"
        for duplicate in (contact("d", email="x@example.com"), contact("e", website_identity="website-visitor:vis_a")):
            try:
                with db.transaction() as uow:
                    uow.contacts.add(duplicate)
            except PersistenceError:
                continue
            raise AssertionError("a duplicate identity was stored")
