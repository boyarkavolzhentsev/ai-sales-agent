# Architecture

AI Sales Agent is a human-in-the-loop sales automation system built around deterministic business rules, approved company knowledge, durable state and replaceable provider adapters.

## System flow

```mermaid
flowchart TB
    GmailIn[Gmail inbound] --> Sync[Mailbox sync]
    Sync --> Inbound[Inbound service]
    WebIn[Website API] --> WebBox[Durable website inbox]
    WebBox --> Inbound
    Inbound --> Knowledge[Knowledge / semantic RAG]
    Knowledge --> LLM[LLM contracts]
    LLM --> Validate[Deterministic validation]
    Validate --> Pipeline[Pipeline + commercial state]
    Pipeline --> Orch[Orchestration]
    Orch --> Telegram[Telegram operator review]
    Telegram --> Decision[Operator decision]
    Decision --> Dispatch[Dispatch policy + reconciliation]
    Dispatch --> GmailOut[Gmail outbound]
    Dispatch --> WebOut[Website callback / polling]

    Recovery[Durable recovery jobs] --> LLM
    Follow[Conversation / follow-up] --> Orch
    Campaign[Campaign] --> Orch

    DB[(SQLite)] --- Sync
    DB --- Inbound
    DB --- Knowledge
    DB --- Pipeline
    DB --- Telegram
    DB --- Dispatch
    DB --- Recovery
```

## Layering

### Provider integrations

External systems are isolated under `app/integrations/`.

Implemented adapters:

- Gmail
- Telegram
- OpenAI LLM
- Anthropic LLM
- Gemini LLM
- OpenAI embeddings
- Gemini embeddings
- Website (signed HTTP API plus callback or polling)

Provider-specific HTTP/API details do not leak into business packages.

### Provider-neutral contracts

The domain consumes narrow interfaces for outbound transport, reconciliation, mailbox reading, LLM generation and embeddings.

A conversation has a channel, `EMAIL` or `WEBSITE`, on its thread. Both enter Stage 6 as the same provider-neutral envelope, and Stage 8 picks the transport by the thread's channel. There is one sales pipeline. Campaigns and follow-ups are proactive and stay email-only.

A contact has exactly one identity: an email address or, for an anonymous website visitor, a visitor identity. The latter is not an address and contains no `@`, so no mail path accepts it. No address is ever invented. DNC is one registry with a visitor scope.

This keeps provider selection independent from sales logic.

### Knowledge and RAG

The authoritative knowledge source is LOCAL approved knowledge.

Production semantic retrieval:

1. loads only approved/current/external-use knowledge;
2. embeds chunks incrementally;
3. stores normalized vectors durably in SQLite;
4. embeds a bounded customer query;
5. ranks with cosine similarity;
6. applies an explicit relevance threshold;
7. preserves evidence IDs through generation and claim checking.

Similarity alone never makes an answer safe. Existing deterministic knowledge sufficiency rules still decide whether the model may draft.

### Multilingual conversations

One canonical fact set serves several conversation languages. A source lists the languages it may ground
(`supported_locales`, explicit, no wildcard); approval, external use, effective dates and conflict rules are
unchanged. For a configured language other than the knowledge language:

1. the classifier detects the customer's language and extracts the questions;
2. a separate, bounded LLM call restates them in the knowledge language (untrusted output: it may find and gate
   evidence, never be evidence; a wrong count, a duplicate or an added number is refused and escalates);
3. retrieval and the deterministic word-overlap gate run on the restatement;
4. the draft is written in the customer's language from approved evidence, then the claim check (numbers,
   money, links and commitment phrases in English, Ukrainian, Russian and Danish) and a bounded language check
   (wrong script, Russian for Ukrainian, English for Danish) run before operator review.

### Known limitation: internal sales guidance

Inbound replies (Stage 6) retrieve only the PRICING_COMMERCIAL, PRODUCTS_SERVICES, FAQ, COMPANY, MEETING_GUIDANCE and
OBJECTIONS domains. SALES_PLAYBOOKS and ICP documents are never retrieved for a reply, whatever their `external_use`, and
no other mechanism passes them to the drafting model. Internal sales guidance (tone, preferred phrases, discovery
questions, targeting) therefore does not yet directly influence drafting; it is kept INTERNAL_ONLY so it can never
become customer-facing evidence (campaigns retrieve the domains each campaign lists). Feeding approved internal
guidance to the drafter as instructions, never as quotable evidence, is a separate future design.

### LLM boundary

LLM output is always proposal data.

The model cannot directly:

- approve a reply;
- send email;
- change dispatch policy;
- mark a lead won/lost;
- approve commercial terms;
- create DNC state;
- bypass quotas, send windows or the kill switch.

Structured output is validated locally before business services consume it.

### Operator boundary

Telegram is the operator interface.

Only configured private-chat identities may act as operators. Operator decisions are persisted before execution and survive restarts.

### Dispatch boundary

Stage 8 owns outbound safety, on every channel.

Before send it re-checks policy and durable state. A provider result may be `ACCEPTED`, `NOT_ACCEPTED` or `UNKNOWN`.

`UNKNOWN` is reconciled later and is never treated as permission to blindly resend. The website contract has no reconciliation endpoint, so a website `UNKNOWN` stays unresolved for a person.

## Persistence

SQLite is the V1 persistence layer.

It stores:

- message/thread state;
- pipeline and commercial state;
- campaign/follow-up state;
- operator commands and notifications;
- quota reservations;
- dispatch attempts and reconciliation state;
- mailbox sync cursors/failures;
- AI enrichment recovery jobs;
- knowledge metadata/facts/chunks;
- embeddings and indexing claims;
- website conversations and the durable website inbox.

Migrations currently reach schema v14.

## Durability model

Important workflows use durable state rather than process-local memory.

Examples:

- Gmail cursor advances only after handling work safely;
- dispatch attempts survive restart;
- operator approvals survive restart;
- AI enrichment jobs use claims, leases and bounded retry;
- semantic indexing uses durable claims;
- stale claims can be reclaimed after lease expiry.

## Runtime model

V1 intentionally uses one-shot commands instead of an always-running daemon for all business work.

The one long-running process is the optional website API (`python -m app.runtime web`). It authenticates, validates, stores durably and answers `202`, and runs no business logic and no background loop. It builds no runtime, so it starts without contacting any provider.

A scheduler can invoke:

```text
email-sync
ai-recovery-tick
operator-sync
tick
```

or the bounded composite:

```bash
python -m app.runtime service-tick --dispatch-approved
```

The service tick runs:

```text
email-sync
→ website-sync
→ ai-recovery
→ operator-sync
→ tick
```

This keeps failure/restart semantics observable and testable.

## Production assumptions

- one deployment per company, optionally several websites of that company;
- one Gmail mailbox environment;
- one Telegram operator set;
- one SQLite database on persistent storage;
- semantic embeddings required in production;
- no horizontal scaling of multiple hosts against one local SQLite file;
- one web worker;
- no autonomous web research, crawling or browsing: the agent never fetches a URL a visitor supplied;
- no auto-send without operator approval.

## Recovery scenarios validated by tests

- process restart after inbound handling;
- restart after Telegram approval but before send;
- ambiguous Gmail submission followed by reconciliation;
- transient AI failure followed by recovery;
- interrupted semantic indexing;
- overlapping scheduler passes.

See [deployment.md](deployment.md) for the operational runbook and [website-integration.md](website-integration.md) for the website channel.
