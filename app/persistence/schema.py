"""Schema DDL, one tuple of statements per migration.

Storage pattern: each aggregate row stores the canonical JSON of its core model in
``data`` (the source for reconstruction). Identity, foreign-key, uniqueness and query
fields are projected into real columns from the same model on every write, so SQL
constraints and indexes apply to them. Projected timestamps are fixed-width UTC text.

Mutable aggregates have an INTEGER ``version`` column for optimistic concurrency,
constrained to equal the version inside ``data``.

Append-only tables (audit, provenance, do-not-contact) are guarded by triggers that
abort any UPDATE or DELETE.
"""

_JSON_DATA = "data TEXT NOT NULL CHECK (json_valid(data))"
# Mutable aggregates carry an optimistic-concurrency version. The projected column must
# always equal the version inside the stored model JSON.
_VERSIONED_DATA = (
    "version INTEGER NOT NULL CHECK (version >= 1),\n"
    f"        {_JSON_DATA},\n"
    "        CHECK (version = json_extract(data, '$.version'))"
)


def _append_only(table: str) -> tuple[str, str]:
    # ``table`` is always a literal from this module, never external input.
    return (
        f"CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} "
        f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END",
        f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} "
        f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END",
    )


V1_INITIAL_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE companies (
        company_id TEXT PRIMARY KEY,
        domain TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    f"""CREATE TABLE contacts (
        contact_id TEXT PRIMARY KEY,
        company_id TEXT NOT NULL REFERENCES companies (company_id),
        email TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX contacts_company_idx ON contacts (company_id)",
    f"""CREATE TABLE campaigns (
        campaign_id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        config_version INTEGER NOT NULL CHECK (config_version >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX campaigns_status_idx ON campaigns (status)",
    f"""CREATE TABLE leads (
        lead_id TEXT PRIMARY KEY,
        contact_id TEXT NOT NULL REFERENCES contacts (contact_id),
        company_id TEXT NOT NULL REFERENCES companies (company_id),
        campaign_id TEXT REFERENCES campaigns (campaign_id),
        stage TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX leads_contact_idx ON leads (contact_id)",
    "CREATE INDEX leads_campaign_idx ON leads (campaign_id)",
    f"""CREATE TABLE email_threads (
        thread_id TEXT PRIMARY KEY,
        mailbox TEXT NOT NULL,
        lead_id TEXT REFERENCES leads (lead_id),
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX email_threads_lead_idx ON email_threads (lead_id)",
    f"""CREATE TABLE email_messages (
        message_id TEXT PRIMARY KEY,
        rfc_message_id TEXT NOT NULL UNIQUE,
        thread_id TEXT NOT NULL REFERENCES email_threads (thread_id),
        direction TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        {_JSON_DATA}
    ) STRICT""",
    "CREATE INDEX email_messages_thread_idx ON email_messages (thread_id, occurred_at)",
    f"""CREATE TABLE outbound_messages (
        outbound_id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        lead_id TEXT NOT NULL REFERENCES leads (lead_id),
        contact_id TEXT NOT NULL REFERENCES contacts (contact_id),
        campaign_id TEXT REFERENCES campaigns (campaign_id),
        thread_id TEXT REFERENCES email_threads (thread_id),
        created_at TEXT NOT NULL,
        sent_at TEXT,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX outbound_messages_lead_idx ON outbound_messages (lead_id)",
    # Status and sent_at back the later send-ledger counts for limits and statistics.
    "CREATE INDEX outbound_messages_status_idx ON outbound_messages (status)",
    "CREATE INDEX outbound_messages_sent_at_idx ON outbound_messages (sent_at)",
    f"""CREATE TABLE follow_up_plans (
        plan_id TEXT PRIMARY KEY,
        lead_id TEXT NOT NULL REFERENCES leads (lead_id),
        campaign_id TEXT NOT NULL REFERENCES campaigns (campaign_id),
        anchor_outbound_id TEXT NOT NULL REFERENCES outbound_messages (outbound_id),
        status TEXT NOT NULL,
        next_due_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    # Stage 0 invariant: at most one open (ACTIVE or PAUSED) plan per lead.
    """CREATE UNIQUE INDEX follow_up_plans_one_open_per_lead
        ON follow_up_plans (lead_id) WHERE status IN ('ACTIVE', 'PAUSED')""",
    "CREATE INDEX follow_up_plans_due_idx ON follow_up_plans (status, next_due_at)",
    f"""CREATE TABLE do_not_contact (
        entry_id TEXT PRIMARY KEY,
        scope TEXT NOT NULL,
        value TEXT NOT NULL CHECK (value <> ''),
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT,
        {_JSON_DATA}
    ) STRICT""",
    "CREATE INDEX do_not_contact_value_idx ON do_not_contact (scope, value)",
    *_append_only("do_not_contact"),
    f"""CREATE TABLE escalations (
        escalation_id TEXT PRIMARY KEY,
        lead_id TEXT NOT NULL REFERENCES leads (lead_id),
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX escalations_lead_idx ON escalations (lead_id)",
    "CREATE INDEX escalations_status_idx ON escalations (status)",
    f"""CREATE TABLE operator_commands (
        command_id TEXT PRIMARY KEY,
        telegram_update_id INTEGER NOT NULL UNIQUE,
        operator_user_id INTEGER NOT NULL,
        received_at TEXT NOT NULL,
        {_JSON_DATA}
    ) STRICT""",
    f"""CREATE TABLE operator_responses (
        response_id INTEGER PRIMARY KEY,
        command_id TEXT NOT NULL REFERENCES operator_commands (command_id),
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        {_JSON_DATA}
    ) STRICT""",
    "CREATE INDEX operator_responses_command_idx ON operator_responses (command_id)",
    f"""CREATE TABLE audit_events (
        event_id TEXT PRIMARY KEY,
        occurred_at TEXT NOT NULL,
        event_type TEXT NOT NULL,
        correlation_id TEXT NOT NULL,
        actor_type TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        {_JSON_DATA}
    ) STRICT""",
    "CREATE INDEX audit_events_correlation_idx ON audit_events (correlation_id)",
    """CREATE TABLE audit_event_subjects (
        event_id TEXT NOT NULL REFERENCES audit_events (event_id),
        subject_kind TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        PRIMARY KEY (event_id, subject_kind, subject_id)
    ) STRICT""",
    "CREATE INDEX audit_event_subjects_subject_idx ON audit_event_subjects (subject_kind, subject_id)",
    *_append_only("audit_events"),
    *_append_only("audit_event_subjects"),
    f"""CREATE TABLE provenance_records (
        record_id INTEGER PRIMARY KEY,
        artifact_kind TEXT NOT NULL,
        artifact_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        {_JSON_DATA}
    ) STRICT""",
    "CREATE INDEX provenance_records_artifact_idx ON provenance_records (artifact_kind, artifact_id)",
    *_append_only("provenance_records"),
    f"""CREATE TABLE knowledge_sources_meta (
        source_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK (version >= 1),
        domain TEXT NOT NULL,
        approval_status TEXT NOT NULL,
        external_use TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        {_JSON_DATA},
        PRIMARY KEY (source_id, version)
    ) STRICT""",
    "CREATE INDEX knowledge_sources_meta_domain_idx ON knowledge_sources_meta (domain)",
    """CREATE TABLE idempotency_keys (
        key TEXT PRIMARY KEY CHECK (key <> ''),
        operation TEXT NOT NULL,
        created_at TEXT NOT NULL
    ) STRICT""",
)

# v2: quota reservations and the ledger timestamp used for quota counting.
# ``outbound_messages.sending_at`` is added and backfilled by the v2 migration function,
# because existing rows need their timestamp projected from the stored model JSON.
V2_ADD_OUTBOUND_SENDING_AT = "ALTER TABLE outbound_messages ADD COLUMN sending_at TEXT"

V2_QUOTA_SCHEMA: tuple[str, ...] = (
    # Daily quota counts filter the ledger by dispatch time; follow-up caps by contact.
    "CREATE INDEX outbound_messages_sending_at_idx ON outbound_messages (sending_at)",
    "CREATE INDEX outbound_messages_contact_idx ON outbound_messages (contact_id)",
    f"""CREATE TABLE quota_reservations (
        reservation_id TEXT PRIMARY KEY,
        outbound_id TEXT NOT NULL REFERENCES outbound_messages (outbound_id),
        kind TEXT NOT NULL,
        policy_date TEXT NOT NULL,
        mailbox TEXT NOT NULL,
        campaign_id TEXT REFERENCES campaigns (campaign_id),
        contact_id TEXT NOT NULL REFERENCES contacts (contact_id),
        state TEXT NOT NULL CHECK (state IN ('ACTIVE', 'CONSUMED', 'RELEASED')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    # One live (ACTIVE or CONSUMED) reservation per outbound message; released slots
    # may be reserved again.
    """CREATE UNIQUE INDEX quota_reservations_one_live_per_outbound
        ON quota_reservations (outbound_id) WHERE state IN ('ACTIVE', 'CONSUMED')""",
    "CREATE INDEX quota_reservations_date_idx ON quota_reservations (policy_date, state)",
    "CREATE INDEX quota_reservations_contact_idx ON quota_reservations (contact_id, state)",
)

# v3: knowledge index. Knowledge tables never reference operational tables. Chunks and
# facts are derived from approved source files and can be rebuilt into a fresh database;
# the FTS table is a derived search index over knowledge_chunks and may be rebuilt at any
# time. Ingested knowledge versions are immutable: triggers reject UPDATE and DELETE on
# source metadata, chunks and facts.
V3_KNOWLEDGE_INDEX_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE knowledge_chunks (
        chunk_id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL,
        source_version INTEGER NOT NULL,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
        content_hash TEXT NOT NULL,
        {_JSON_DATA},
        UNIQUE (source_id, source_version, ordinal),
        FOREIGN KEY (source_id, source_version)
            REFERENCES knowledge_sources_meta (source_id, version)
    ) STRICT""",
    """CREATE TABLE knowledge_facts (
        source_id TEXT NOT NULL,
        source_version INTEGER NOT NULL,
        fact_key TEXT NOT NULL,
        value TEXT NOT NULL,
        unit TEXT,
        chunk_id TEXT NOT NULL REFERENCES knowledge_chunks (chunk_id),
        PRIMARY KEY (source_id, source_version, fact_key),
        FOREIGN KEY (source_id, source_version)
            REFERENCES knowledge_sources_meta (source_id, version)
    ) STRICT""",
    "CREATE INDEX knowledge_facts_key_idx ON knowledge_facts (fact_key)",
    """CREATE VIRTUAL TABLE knowledge_chunks_fts USING fts5(
        chunk_id UNINDEXED,
        text,
        tokenize = 'unicode61 remove_diacritics 2'
    )""",
    *_append_only("knowledge_sources_meta"),
    *_append_only("knowledge_chunks"),
    *_append_only("knowledge_facts"),
)

# v4: company is optional for contacts and leads. An inbound sender whose company cannot be
# resolved deterministically (e.g. a freemail address) must not get an invented company.
# SQLite cannot relax NOT NULL in place, so both tables are rebuilt (the documented
# create-copy-drop-rename procedure) with identical columns, constraints and indexes except
# that company_id is nullable. The runner applies this with foreign-key enforcement off and
# verifies PRAGMA foreign_key_check before committing.
V4_OPTIONAL_COMPANY_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE contacts_v4 (
        contact_id TEXT PRIMARY KEY,
        company_id TEXT REFERENCES companies (company_id),
        email TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    """INSERT INTO contacts_v4 (contact_id, company_id, email, created_at, updated_at, version, data)
        SELECT contact_id, company_id, email, created_at, updated_at, version, data FROM contacts""",
    "DROP TABLE contacts",
    "ALTER TABLE contacts_v4 RENAME TO contacts",
    "CREATE INDEX contacts_company_idx ON contacts (company_id)",
    f"""CREATE TABLE leads_v4 (
        lead_id TEXT PRIMARY KEY,
        contact_id TEXT NOT NULL REFERENCES contacts (contact_id),
        company_id TEXT REFERENCES companies (company_id),
        campaign_id TEXT REFERENCES campaigns (campaign_id),
        stage TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    """INSERT INTO leads_v4 (lead_id, contact_id, company_id, campaign_id, stage, status, created_at,
        updated_at, version, data)
        SELECT lead_id, contact_id, company_id, campaign_id, stage, status, created_at, updated_at,
        version, data FROM leads""",
    "DROP TABLE leads",
    "ALTER TABLE leads_v4 RENAME TO leads",
    "CREATE INDEX leads_contact_idx ON leads (contact_id)",
    "CREATE INDEX leads_campaign_idx ON leads (campaign_id)",
)

# v5: durable dispatch attempts. Each row is one claimed hand-off of one outbound message
# to the email transport, with its embedded single-use send permit. SQL enforces at most
# one unresolved (CLAIMED or UNKNOWN) attempt and at most one ACCEPTED attempt per message,
# so no restart or concurrent worker can start a second submission while one is unresolved.
V5_DISPATCH_ATTEMPTS_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE dispatch_attempts (
        attempt_id TEXT PRIMARY KEY,
        outbound_id TEXT NOT NULL REFERENCES outbound_messages (outbound_id),
        attempt_no INTEGER NOT NULL CHECK (attempt_no >= 1),
        permit_id TEXT NOT NULL UNIQUE,
        reservation_id TEXT NOT NULL REFERENCES quota_reservations (reservation_id),
        state TEXT NOT NULL CHECK (state IN ('CLAIMED', 'ACCEPTED', 'NOT_ACCEPTED', 'UNKNOWN')),
        claimed_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (outbound_id, attempt_no)
    ) STRICT""",
    """CREATE UNIQUE INDEX dispatch_attempts_one_unresolved_per_outbound
        ON dispatch_attempts (outbound_id) WHERE state IN ('CLAIMED', 'UNKNOWN')""",
    """CREATE UNIQUE INDEX dispatch_attempts_one_accepted_per_outbound
        ON dispatch_attempts (outbound_id) WHERE state = 'ACCEPTED'""",
    "CREATE INDEX dispatch_attempts_state_idx ON dispatch_attempts (state, claimed_at)",
)

# v6: conversation state and durable follow-up jobs. One conversation per email thread.
# Each follow-up job is one logical follow-up ("number N after outbound message X"), unique
# by that identity; SQL also allows at most one open (SCHEDULED or CLAIMED) job per
# conversation and at most one job per produced follow-up draft.
V6_CONVERSATIONS_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE conversations (
        conversation_id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL UNIQUE REFERENCES email_threads (thread_id),
        lead_id TEXT NOT NULL REFERENCES leads (lead_id),
        contact_id TEXT NOT NULL REFERENCES contacts (contact_id),
        status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'WAITING_FOR_REPLY', 'FOLLOW_UP_DUE',
            'OPERATOR_REVIEW', 'PAUSED', 'CONVERTED', 'CLOSED', 'DO_NOT_CONTACT')),
        next_follow_up_at TEXT,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX conversations_lead_idx ON conversations (lead_id)",
    "CREATE INDEX conversations_contact_idx ON conversations (contact_id)",
    "CREATE INDEX conversations_status_idx ON conversations (status, next_follow_up_at)",
    f"""CREATE TABLE follow_up_jobs (
        follow_up_id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations (conversation_id),
        anchor_outbound_id TEXT NOT NULL REFERENCES outbound_messages (outbound_id),
        sequence_no INTEGER NOT NULL CHECK (sequence_no >= 1),
        status TEXT NOT NULL CHECK (status IN ('SCHEDULED', 'CLAIMED', 'COMPLETED', 'CANCELLED',
            'BLOCKED', 'SUPERSEDED')),
        due_at TEXT NOT NULL,
        lease_expires_at TEXT,
        outbound_id TEXT UNIQUE REFERENCES outbound_messages (outbound_id),
        created_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (conversation_id, anchor_outbound_id, sequence_no)
    ) STRICT""",
    """CREATE UNIQUE INDEX follow_up_jobs_one_open_per_conversation
        ON follow_up_jobs (conversation_id) WHERE status IN ('SCHEDULED', 'CLAIMED')""",
    "CREATE INDEX follow_up_jobs_due_idx ON follow_up_jobs (status, due_at)",
    "CREATE INDEX follow_up_jobs_lease_idx ON follow_up_jobs (status, lease_expires_at)",
)

# v7: campaign execution. One membership per (campaign, contact); one job per logical touch
# of a membership; at most one open (SCHEDULED or CLAIMED) job per membership; at most one
# job per produced draft.
V7_CAMPAIGN_EXECUTION_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE campaign_members (
        member_id TEXT PRIMARY KEY,
        campaign_id TEXT NOT NULL REFERENCES campaigns (campaign_id),
        contact_id TEXT NOT NULL REFERENCES contacts (contact_id),
        lead_id TEXT REFERENCES leads (lead_id),
        status TEXT NOT NULL CHECK (status IN ('ENROLLED', 'DRAFTED', 'APPROVED', 'DISPATCHING', 'WAITING',
            'REPLIED', 'CONVERTED', 'COMPLETED', 'SKIPPED', 'SUPPRESSED', 'FAILED', 'CANCELLED')),
        next_action_at TEXT,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (campaign_id, contact_id)
    ) STRICT""",
    "CREATE INDEX campaign_members_status_idx ON campaign_members (campaign_id, status)",
    "CREATE INDEX campaign_members_contact_idx ON campaign_members (contact_id)",
    "CREATE INDEX campaign_members_lead_idx ON campaign_members (lead_id)",
    f"""CREATE TABLE campaign_jobs (
        job_id TEXT PRIMARY KEY,
        member_id TEXT NOT NULL REFERENCES campaign_members (member_id),
        campaign_id TEXT NOT NULL REFERENCES campaigns (campaign_id),
        touch_no INTEGER NOT NULL CHECK (touch_no >= 1),
        status TEXT NOT NULL CHECK (status IN ('SCHEDULED', 'CLAIMED', 'COMPLETED', 'CANCELLED', 'BLOCKED',
            'SUPERSEDED')),
        due_at TEXT NOT NULL,
        lease_expires_at TEXT,
        outbound_id TEXT UNIQUE REFERENCES outbound_messages (outbound_id),
        created_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (member_id, touch_no)
    ) STRICT""",
    """CREATE UNIQUE INDEX campaign_jobs_one_open_per_member
        ON campaign_jobs (member_id) WHERE status IN ('SCHEDULED', 'CLAIMED')""",
    "CREATE INDEX campaign_jobs_due_idx ON campaign_jobs (status, due_at)",
    "CREATE INDEX campaign_jobs_lease_idx ON campaign_jobs (status, lease_expires_at)",
    "CREATE INDEX campaign_jobs_campaign_idx ON campaign_jobs (campaign_id, status)",
)

# v8: sales pipeline. At most one qualification per lead (absent = NOT_STARTED; nothing is
# backfilled for existing leads). Opportunities: SQL allows at most one active (OPEN or
# NEGOTIATING) opportunity per lead; closed ones stay as history.
V8_SALES_PIPELINE_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE lead_qualifications (
        lead_id TEXT PRIMARY KEY REFERENCES leads (lead_id),
        status TEXT NOT NULL CHECK (status IN ('IN_PROGRESS', 'READY_FOR_REVIEW', 'QUALIFIED', 'DISQUALIFIED')),
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX lead_qualifications_status_idx ON lead_qualifications (status, updated_at)",
    f"""CREATE TABLE opportunities (
        opportunity_id TEXT PRIMARY KEY,
        lead_id TEXT NOT NULL REFERENCES leads (lead_id),
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'NEGOTIATING', 'WON', 'LOST', 'CANCELLED')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    """CREATE UNIQUE INDEX opportunities_one_active_per_lead
        ON opportunities (lead_id) WHERE status IN ('OPEN', 'NEGOTIATING')""",
    "CREATE INDEX opportunities_status_idx ON opportunities (status, updated_at)",
    "CREATE INDEX leads_stage_idx ON leads (stage, updated_at)",
    "CREATE INDEX audit_events_type_idx ON audit_events (event_type, occurred_at)",
)

# v9: commercial decisioning. Proposal revisions (one proposal per opportunity; at most one
# open revision per proposal; revision numbers unique and positive; frozen totals never
# negative), approved opportunity-specific terms (one per opportunity/type/key), customer
# term requests, objections and acceptance/decline signals. No message bodies.
V9_COMMERCIAL_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE proposal_revisions (
        revision_id TEXT PRIMARY KEY,
        proposal_id TEXT NOT NULL,
        opportunity_id TEXT NOT NULL REFERENCES opportunities (opportunity_id),
        lead_id TEXT NOT NULL REFERENCES leads (lead_id),
        revision INTEGER NOT NULL CHECK (revision > 0),
        status TEXT NOT NULL CHECK (status IN ('DRAFT', 'APPROVED', 'PRESENTED', 'ACCEPTED', 'DECLINED',
            'WITHDRAWN', 'SUPERSEDED', 'CLOSED')),
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        CHECK (json_extract(data, '$.totals') IS NULL
               OR CAST(json_extract(data, '$.totals.total.amount') AS REAL) >= 0),
        UNIQUE (proposal_id, revision)
    ) STRICT""",
    """CREATE UNIQUE INDEX proposal_revisions_one_open_per_proposal
        ON proposal_revisions (proposal_id) WHERE status IN ('DRAFT', 'APPROVED', 'PRESENTED')""",
    "CREATE INDEX proposal_revisions_opportunity_idx ON proposal_revisions (opportunity_id, revision)",
    "CREATE INDEX proposal_revisions_status_idx ON proposal_revisions (status, updated_at)",
    f"""CREATE TABLE commercial_terms (
        term_row_id TEXT PRIMARY KEY,
        opportunity_id TEXT NOT NULL REFERENCES opportunities (opportunity_id),
        term_type TEXT NOT NULL,
        term_key TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (opportunity_id, term_type, term_key)
    ) STRICT""",
    f"""CREATE TABLE commercial_term_requests (
        request_id TEXT PRIMARY KEY,
        opportunity_id TEXT NOT NULL REFERENCES opportunities (opportunity_id),
        term_type TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('REQUESTED', 'UNDER_REVIEW', 'APPROVED', 'REJECTED', 'SUPERSEDED',
            'CANCELLED')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX commercial_term_requests_opportunity_idx ON commercial_term_requests (opportunity_id, status)",
    "CREATE INDEX commercial_term_requests_status_idx ON commercial_term_requests (status, created_at)",
    f"""CREATE TABLE objections (
        objection_id TEXT PRIMARY KEY,
        opportunity_id TEXT NOT NULL REFERENCES opportunities (opportunity_id),
        category TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'WITHDRAWN')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX objections_opportunity_idx ON objections (opportunity_id, status)",
    "CREATE INDEX objections_status_idx ON objections (status, created_at)",
    f"""CREATE TABLE commercial_signals (
        signal_id TEXT PRIMARY KEY,
        opportunity_id TEXT NOT NULL REFERENCES opportunities (opportunity_id),
        kind TEXT NOT NULL CHECK (kind IN ('ACCEPTANCE', 'DECLINE')),
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'CONFIRMED', 'DISMISSED', 'SUPERSEDED', 'CANCELLED')),
        message_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX commercial_signals_opportunity_idx ON commercial_signals (opportunity_id, status)",
    "CREATE INDEX commercial_signals_status_idx ON commercial_signals (status, message_at)",
)

# v10: provider-neutral inbound mailbox synchronization. Only a cursor (an opaque provider
# position such as a Gmail historyId) and per-message processing failures: never a token,
# credential, message body or subject.
V10_EMAIL_PROVIDER_SYNC_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE mailbox_sync_states (
        state_id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        mailbox TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'RECOVERY_REQUIRED')),
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (provider, mailbox)
    ) STRICT""",
    f"""CREATE TABLE mailbox_sync_failures (
        failure_id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        mailbox TEXT NOT NULL,
        provider_message_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'RESOLVED')),
        first_failed_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (provider, mailbox, provider_message_id)
    ) STRICT""",
    "CREATE INDEX mailbox_sync_failures_open_idx ON mailbox_sync_failures (provider, mailbox, status, first_failed_at)",
)

# v11: operator channel (Telegram) synchronization. Only the update cursor, safe failure
# records for unprocessable updates, notification identities (chat id, provider message
# id) and pending confirmations: never a bot token, raw update or customer text.
V11_OPERATOR_CHANNEL_SYNC_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE operator_channel_states (
        state_id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        account TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (provider, account)
    ) STRICT""",
    f"""CREATE TABLE operator_channel_failures (
        failure_id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        account TEXT NOT NULL,
        update_id INTEGER NOT NULL,
        failed_at TEXT NOT NULL,
        {_JSON_DATA},
        UNIQUE (provider, account, update_id)
    ) STRICT""",
    f"""CREATE TABLE operator_notifications (
        notification_id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        chat_id INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('CLAIMED', 'SUBMITTING', 'SENT', 'FAILED', 'UNKNOWN')),
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
    "CREATE INDEX operator_notifications_chat_idx ON operator_notifications (provider, chat_id, status)",
    f"""CREATE TABLE operator_confirmations (
        confirmation_id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        operator_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('PENDING', 'USED', 'CANCELLED')),
        expires_at TEXT NOT NULL,
        {_VERSIONED_DATA}
    ) STRICT""",
)


# ---- v12: durable AI enrichment jobs (Stage 18 recovery) ----------------------------------
# One job per (task, inbound message): the qualification and commercial extraction of a
# stored customer message, claimed (CAS + lease) before any model call and retried with
# bounded backoff on transient provider failures. ``due_at`` is when the job may be claimed
# next (a CLAIMED job: its lease expiry). Ids, codes and times only: never a prompt, a
# model answer, customer text or a key.
V12_AI_ENRICHMENT_JOBS_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE ai_enrichment_jobs (
        job_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('QUALIFICATION_EXTRACTION', 'COMMERCIAL_EXTRACTION')),
        message_id TEXT NOT NULL REFERENCES email_messages (message_id),
        lead_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('PENDING', 'CLAIMED', 'RETRY_WAIT', 'COMPLETED', 'FAILED_FINAL')),
        due_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (kind, message_id)
    ) STRICT""",
    "CREATE INDEX ai_enrichment_jobs_due_idx ON ai_enrichment_jobs (status, due_at)",
)


# ---- v13: knowledge embeddings (Stage 19 semantic retrieval) -------------------------------
# One stored vector per (chunk, embedding space, exact embedding input): the space is the
# provider, the exact configured model and the requested dimensionality (0 = the model's
# native size); ``input_hash`` is the SHA-256 of the exact text that was embedded. A changed
# chunk text, model, provider or dimensionality therefore never reuses a vector. Rows are
# derived and rebuildable: never updated in place, deleted when stale (source no longer
# usable, other space, other input). ``vector`` is little-endian float32, L2-normalized.
# Claims make concurrent indexers spend one provider call per chunk and space: a claim is
# held (lease) only while its batch is being embedded. Ids, hashes, counts and vectors only:
# never chunk text, an API key or provider output other than the validated vector.
V13_KNOWLEDGE_EMBEDDINGS_SCHEMA: tuple[str, ...] = (
    """CREATE TABLE knowledge_embeddings (
        chunk_id TEXT NOT NULL REFERENCES knowledge_chunks (chunk_id),
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        requested_dimensions INTEGER NOT NULL CHECK (requested_dimensions >= 0),
        input_hash TEXT NOT NULL CHECK (length(input_hash) = 64),
        dimensions INTEGER NOT NULL CHECK (dimensions >= 1),
        vector BLOB NOT NULL CHECK (length(vector) = 4 * dimensions),
        created_at TEXT NOT NULL,
        PRIMARY KEY (chunk_id, provider, model, requested_dimensions, input_hash),
        CHECK (requested_dimensions = 0 OR requested_dimensions = dimensions)
    ) STRICT""",
    "CREATE INDEX knowledge_embeddings_space_idx ON knowledge_embeddings (provider, model, requested_dimensions)",
    """CREATE TABLE knowledge_embedding_claims (
        chunk_id TEXT NOT NULL REFERENCES knowledge_chunks (chunk_id),
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        requested_dimensions INTEGER NOT NULL CHECK (requested_dimensions >= 0),
        input_hash TEXT NOT NULL CHECK (length(input_hash) = 64),
        claim_token TEXT NOT NULL,
        lease_until TEXT NOT NULL,
        PRIMARY KEY (chunk_id, provider, model, requested_dimensions, input_hash)
    ) STRICT""",
    "CREATE INDEX knowledge_embedding_claims_token_idx ON knowledge_embedding_claims (claim_token)",
)


# ---- v14: the website channel (Stage 21) -----------------------------------------------------
# An anonymous website visitor has no email, so ``contacts.email`` becomes optional and a contact
# has exactly one of email / website_identity (no fake address is ever stored). The rebuild keeps
# every row; other tables reference contacts by contact_id, which does not change.
# ``website_conversations`` binds the website's conversation id to one visitor and one participant
# identity. ``website_messages`` is the durable inbox the HTTP process writes and service-tick
# drains: UNIQUE (provider, external_message_id) is the business idempotency; a CLAIMED row's
# ``due_at`` is its lease expiry. Delivery has no table of its own: it is Stage 8's
# dispatch_attempts. Secrets, signatures and auth headers are never stored.
V14_WEBSITE_CHANNEL_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE contacts_v14 (
        contact_id TEXT PRIMARY KEY,
        company_id TEXT REFERENCES companies (company_id),
        email TEXT UNIQUE,
        website_identity TEXT UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        CHECK ((email IS NULL) <> (website_identity IS NULL))
    ) STRICT""",
    """INSERT INTO contacts_v14 (contact_id, company_id, email, website_identity, created_at, updated_at, version, data)
        SELECT contact_id, company_id, email, NULL, created_at, updated_at, version, data FROM contacts""",
    "DROP TABLE contacts",
    "ALTER TABLE contacts_v14 RENAME TO contacts",
    "CREATE INDEX contacts_company_idx ON contacts (company_id)",
    f"""CREATE TABLE website_conversations (
        conversation_key TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        external_conversation_id TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (provider, external_conversation_id)
    ) STRICT""",
    f"""CREATE TABLE website_messages (
        message_key TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        external_message_id TEXT NOT NULL,
        conversation_key TEXT NOT NULL REFERENCES website_conversations (conversation_key),
        status TEXT NOT NULL CHECK (status IN ('ACCEPTED', 'CLAIMED', 'RETRY_WAIT', 'PROCESSED', 'FAILED_FINAL')),
        due_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (provider, external_message_id)
    ) STRICT""",
    "CREATE INDEX website_messages_due_idx ON website_messages (status, due_at)",
    "CREATE INDEX website_messages_conversation_idx ON website_messages (conversation_key)",
)


# ---- v15: operator translations (Stage 22c) --------------------------------------------------
# One row per (exact source text, target language, prompt versions, model): the machine translation
# shown to operators next to the authoritative original, and the durable two-step job that produces
# it: translate (then deterministic checks), then an independent semantic verification; each step is
# claimed with a CAS and a lease before its one model call, retried with bounded backoff on transient
# provider failures, and final on a failed check or a rejected or uncertain verification. Rows hold
# the (candidate and verified) translation, its provenance (the source's SHA-256, a pointer to the
# source record, the prompts and model, the checks passed, the verification verdict) and codes:
# never the source text itself (it stays in its own record) or a key. A translation is never read by
# drafting or dispatch; in Ukrainian mode the Telegram approval requires it to be verified.
# ``operator_notifications`` gains an index on the delivered Telegram message id, so a decision on
# a card can find (and durably close) that card's record.
V15_OPERATOR_TRANSLATIONS_SCHEMA: tuple[str, ...] = (
    f"""CREATE TABLE operator_translations (
        translation_id TEXT PRIMARY KEY,
        source_sha256 TEXT NOT NULL CHECK (length(source_sha256) = 64),
        target_locale TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        model TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('PENDING', 'CLAIMED', 'VERIFYING', 'RETRY_WAIT', 'COMPLETED', 'FAILED_FINAL')),
        due_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        {_VERSIONED_DATA},
        UNIQUE (source_sha256, target_locale, prompt_version, model)
    ) STRICT""",
    "CREATE INDEX operator_translations_due_idx ON operator_translations (status, due_at)",
    "CREATE INDEX operator_notifications_message_idx ON operator_notifications "
    "(provider, chat_id, json_extract(data, '$.provider_message_id'))",
)
