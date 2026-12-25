"""Durable, verified machine translations for operators (Stage 22c).

Two parts, so that nothing operators press ever waits for a model:
- ``TranslationStore`` (database only, used while rendering a card and before an approval):
  requests a translation of an exact source text (idempotent: one row per text, target language,
  prompt versions and model) and reads its current state;
- ``TranslationWorker`` (the separate ``operator-translate-tick``, its own process): runs each
  translation as two durable steps, each claimed (IMMEDIATE transaction, CAS on the version, a
  lease) before its single model call and settled with its own claim token only:
  1. translate, then the deterministic fidelity checks (``app.translation.fidelity``); a pass is
     stored as an unshown candidate (VERIFYING);
  2. verify: an independent model call with its own prompt compares the original with the
     candidate (meaning, facts, negations, omissions, additions, prices and conditions). Only a
     FAITHFUL verdict with every point confirmed and no problem reported is accepted; NOT_FAITHFUL,
     UNCERTAIN or an inconsistent answer rejects the translation for good.
  The source is re-read from its own record and its SHA-256 checked before each step. Transient
  provider failures retry the failed step only, with bounded backoff; anything else is final.
  Nothing is ever invented: an unavailable translation is shown as unavailable, never replaced.

A translation is display-only: drafting and dispatch never read it, and it never changes a draft,
its hash or its version. In Ukrainian mode the Telegram approval requires it to be verified.
"""

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.core.models.base import CoreModel
from app.inbound.models import stable_id
from app.llm import SenderIdentity
from app.llm.errors import LLMError
from app.llm.models import SectionKind
from app.llm.prompts import OPERATOR_TRANSLATION_VERIFIER_PROMPT_V1, OPERATOR_TRANSLATOR_PROMPT_V1, build_request, section
from app.llm.validation import StructuredLLM
from app.persistence import Clock, ConcurrencyError, Database, OperatorTranslation, TranslationStatus
from app.persistence.records import FindingResolution, TranslationFinding, TranslationVerification
from app.translation.fidelity import CHECKS, assess, clean_candidate
from app.translation.templates import approved_template

S = TranslationStatus
PROMPT = OPERATOR_TRANSLATOR_PROMPT_V1
VERIFIER = OPERATOR_TRANSLATION_VERIFIER_PROMPT_V1
PROMPT_VERSION = f"{PROMPT.version}+{VERIFIER.version}"
EMAIL_MESSAGE, OUTBOUND_MESSAGE = "EMAIL_MESSAGE", "OUTBOUND_MESSAGE"
# Transient provider conditions (stable LLM error codes): worth a later attempt of the same step.
RETRYABLE = frozenset({"RATE_LIMITED", "TEMPORARY_PROVIDER_ERROR", "TIMEOUT", "NETWORK_ERROR"})
# The points the verifier must confirm, and the code each one reports when it is not confirmed.
POINTS = (("meaning_preserved", "MEANING"), ("facts_preserved", "FACTS"), ("negations_preserved", "NEGATIONS"),
          ("nothing_omitted", "OMISSIONS"), ("nothing_added", "ADDITIONS"),
          ("prices_and_conditions_preserved", "PRICES_AND_CONDITIONS"))


@dataclass(frozen=True)
class TranslationConfig:
    target_locale: str  # the operators' language, e.g. "uk"
    model: str  # "<provider>:<model>" as configured: part of every translation's identity
    max_attempts: int = 5  # per step
    # Wait after the 1st, 2nd, ... failed attempt of a step (the last one is reused).
    backoff: tuple[timedelta, ...] = field(default_factory=lambda: (
        timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2), timedelta(hours=6)))
    lease: timedelta = timedelta(minutes=10)  # one model call per claim (timeout <= 300 s)
    max_source_chars: int = 8000  # longer texts are not translated (shown as unavailable)


class TranslationState(StrEnum):
    NOT_NEEDED = "NOT_NEEDED"  # the text already is in the operators' language
    PENDING = "PENDING"  # requested, being translated or verified, or waiting to retry: not shown
    READY = "READY"  # translated, checked and verified
    FAILED = "FAILED"  # final: shown as unavailable, with its code


@dataclass(frozen=True)
class TranslationView:
    state: TranslationState
    text: str | None = None  # READY only
    code: str | None = None  # FAILED (and a PENDING one waiting to retry): the stable reason
    translation_id: str | None = None

    @property
    def verified(self) -> bool:
        """Nothing needs translating, or the translation is verified."""
        return self.state in (TranslationState.NOT_NEEDED, TranslationState.READY)


class TranslationOutput(CoreModel):
    translation: Annotated[str, StringConstraints(max_length=24_000)]


class FindingAnswer(CoreModel):
    finding_id: Annotated[str, StringConstraints(max_length=8)]
    preserved: bool
    explanation: Annotated[str, StringConstraints(max_length=300)] = ""


class TranslationVerdict(CoreModel):
    """The verifier's answer (model output about untrusted text: only the deterministic acceptance rule
    below decides)."""

    verdict: Literal["FAITHFUL", "NOT_FAITHFUL", "UNCERTAIN"]
    meaning_preserved: bool
    facts_preserved: bool
    negations_preserved: bool
    nothing_omitted: bool
    nothing_added: bool
    prices_and_conditions_preserved: bool
    problems: Annotated[list[Annotated[str, StringConstraints(max_length=300)]], Field(max_length=10)] = []
    finding_resolutions: Annotated[list[FindingAnswer], Field(max_length=10)] = []


def verdict_problem(verdict: TranslationVerdict, findings: tuple[TranslationFinding, ...] = ()) -> str | None:
    """None when the verification accepts the translation, else the stable rejection code. Every advisory finding
    must be resolved explicitly, exactly once, as preserved; anything else rejects."""
    unconfirmed = [code for name, code in POINTS if not getattr(verdict, name)]
    if verdict.verdict != "FAITHFUL":
        return f"SEMANTIC:{verdict.verdict}" + (f":{','.join(unconfirmed)}" if unconfirmed else "")
    if unconfirmed:
        return "SEMANTIC:INCONSISTENT:" + ",".join(unconfirmed)  # "faithful", yet a point is not confirmed
    if any(p.strip() for p in verdict.problems):
        return "SEMANTIC:PROBLEMS_REPORTED"
    expected = {f.finding_id: f.code for f in findings}
    answered = [r.finding_id for r in verdict.finding_resolutions]
    if sorted(answered) != sorted(expected):  # a finding left unresolved, resolved twice, or one that was never raised
        missing = sorted(set(expected) - set(answered)) or sorted(set(answered) ^ set(expected)) or ["DUPLICATE"]
        return "SEMANTIC:UNRESOLVED_FINDING:" + ",".join(missing)
    refused = sorted(f"{r.finding_id}({expected[r.finding_id]})" for r in verdict.finding_resolutions if not r.preserved)
    if refused:
        return "SEMANTIC:FINDING_NOT_PRESERVED:" + ",".join(refused)
    return None


class TranslationRunResult(CoreModel):
    """One bounded worker pass: counts and codes only."""

    status: str  # OK, SKIPPED
    reason: str | None = None
    due: int = 0
    completed: int = 0
    retry_scheduled: int = 0
    failed_final: int = 0
    not_claimed: int = 0  # another worker holds it, or it changed meanwhile


def source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _primary(tag: str) -> str:
    return tag.split("-")[0].casefold()


class TranslationStore:
    def __init__(self, db: Database, clock: Clock, config: TranslationConfig, *, sender: SenderIdentity | None = None) -> None:
        self._db = db
        self._clock = clock
        self._config = config
        self._sender = sender

    @property
    def target_locale(self) -> str:
        return self._config.target_locale

    def approved_template(self, body: str) -> str | None:
        """The approved follow-up template in the operators' language when ``body`` exactly is one."""
        if self._sender is None:
            return None
        return approved_template(body, self._sender, _primary(self._config.target_locale))

    def translation_id(self, text: str) -> str:
        c = self._config
        return stable_id("tr", source_hash(text), _primary(c.target_locale), PROMPT.prompt_id, VERIFIER.prompt_id,
                         PROMPT_VERSION, c.model)

    def request(self, source_kind: str, source_id: str, text: str, source_locale: str | None) -> TranslationView:
        """The current state of ``text``'s translation, requesting it first when needed (idempotent)."""
        if source_locale is not None and _primary(source_locale) == _primary(self._config.target_locale):
            return TranslationView(TranslationState.NOT_NEEDED)
        if not text.strip():
            return TranslationView(TranslationState.NOT_NEEDED)
        translation_id = self.translation_id(text)
        now = self._clock.now()
        try:
            with self._db.transaction() as uow:
                current = uow.translations.get(translation_id)
                if current is None:
                    too_long = len(text) > self._config.max_source_chars
                    current = OperatorTranslation(
                        translation_id=translation_id, source_sha256=source_hash(text), source_kind=source_kind,
                        source_id=source_id, source_locale=source_locale, target_locale=self._config.target_locale,
                        prompt_id=PROMPT.prompt_id, prompt_version=PROMPT_VERSION, verifier_prompt_id=VERIFIER.prompt_id,
                        model=self._config.model, status=S.FAILED_FINAL if too_long else S.PENDING,
                        failure_code="SOURCE_TOO_LONG" if too_long else None, due_at=now, created_at=now, updated_at=now,
                        finished_at=now if too_long else None)
                    uow.translations.add(current)
        except ConcurrencyError:
            return self.view(text)
        return _view(current)

    def view(self, text: str) -> TranslationView:
        """The current state without requesting anything (a missing row reads as PENDING)."""
        with self._db.transaction() as uow:
            current = uow.translations.get(self.translation_id(text))
        if current is None:
            return TranslationView(TranslationState.PENDING)
        return _view(current)

    def counts(self) -> dict[str, int]:
        with self._db.transaction() as uow:
            return uow.translations.counts()


def _view(row: OperatorTranslation) -> TranslationView:
    if row.status is S.COMPLETED and row.translated_text is not None:
        return TranslationView(TranslationState.READY, text=row.translated_text, translation_id=row.translation_id)
    if row.status is S.FAILED_FINAL:
        return TranslationView(TranslationState.FAILED, code=row.failure_code or "FAILED", translation_id=row.translation_id)
    return TranslationView(TranslationState.PENDING, code=row.failure_code, translation_id=row.translation_id)


class TranslationWorker:
    def __init__(self, db: Database, clock: Clock, llm: StructuredLLM, config: TranslationConfig, *, worker_id: str) -> None:
        self._db = db
        self._clock = clock
        self._llm = llm
        self._config = config
        self._worker = worker_id

    def run(self, *, limit: int) -> TranslationRunResult:
        """Run at most ``limit`` due translations once each (a translation that passes its checks is
        verified right away), then return (never waits or loops)."""
        with self._db.transaction() as uow:
            due = uow.translations.list_due(self._clock.now(), limit)
        counts = {"completed": 0, "retry_scheduled": 0, "failed_final": 0, "not_claimed": 0}
        for row in due:
            outcome = self._attempt(row.translation_id)
            if outcome == "verifying":
                outcome = self._attempt(row.translation_id)
            counts["retry_scheduled" if outcome == "verifying" else outcome] += 1
        return TranslationRunResult(status="OK", due=len(due), **counts)

    def _attempt(self, translation_id: str) -> str:
        claimed = self._claim(translation_id)
        if claimed is None:
            return "not_claimed"
        token, row = claimed
        text = self._source(row)
        if text is None:
            return self._settle(row, token, S.FAILED_FINAL, failure_code="SOURCE_UNAVAILABLE")
        if source_hash(text) != row.source_sha256:
            return self._settle(row, token, S.FAILED_FINAL, failure_code="SOURCE_CHANGED")
        return self._verify(row, token, text) if row.verifying else self._translate(row, token, text)

    def _translate(self, row: OperatorTranslation, token: str, text: str) -> str:
        sections = [
            section(SectionKind.TRUSTED_METADATA, "languages",
                    {"source_language": row.source_locale or "unknown", "target_language": self._config.target_locale}),
            section(SectionKind.UNTRUSTED_DATA, "text", text),
        ]
        call = build_request(PROMPT, TranslationOutput, correlation_id=stable_id("trc", row.translation_id, str(row.attempts)),
                             locale=self._config.target_locale, sections=sections)
        try:
            result = self._llm.complete_structured(call)
        except LLMError as exc:
            return self._failed(row, token, exc.code.value, verifying=False)
        except Exception:  # noqa: BLE001 - an unexpected adapter failure: bounded retry, nothing invented
            return self._failed(row, token, "TEMPORARY_PROVIDER_ERROR", verifying=False)
        candidate = clean_candidate(text, result.output.translation)  # formatting artifacts only, never meaning
        provenance = {"translator_provider": result.metadata.provider_name, "translator_model": result.metadata.model_name,
                      "translator_output_hash": result.metadata.output_hash}
        problems, findings = assess(text, candidate, self._config.target_locale)
        if problems:
            return self._settle(row, token, S.FAILED_FINAL, failure_code="FIDELITY:" + ",".join(problems),
                                candidate_text=candidate or None, **provenance)
        numbered = tuple(TranslationFinding(finding_id=f"F{n}", code=f.code, detail=f.detail)
                         for n, f in enumerate(findings, start=1))
        outcome = self._settle(row, token, S.VERIFYING, candidate_text=candidate, checks=CHECKS, findings=numbered,
                               failure_code=None, **provenance)
        return "verifying" if outcome == "settled" else outcome

    def _verify(self, row: OperatorTranslation, token: str, text: str) -> str:
        assert row.candidate_text is not None
        sections = [
            section(SectionKind.TRUSTED_METADATA, "languages",
                    {"source_language": row.source_locale or "unknown", "target_language": self._config.target_locale}),
            section(SectionKind.TRUSTED_METADATA, "points_to_check",
                    [{"id": f.finding_id, "check": f.code, "description": f.detail} for f in row.findings]),
            section(SectionKind.UNTRUSTED_DATA, "original", text),
            section(SectionKind.UNTRUSTED_DATA, "translation", row.candidate_text),
        ]
        call = build_request(VERIFIER, TranslationVerdict,
                             correlation_id=stable_id("trv", row.translation_id, str(row.verify_attempts)),
                             locale=self._config.target_locale, sections=sections)
        try:
            result = self._llm.complete_structured(call)
        except LLMError as exc:
            return self._failed(row, token, exc.code.value, verifying=True)
        except Exception:  # noqa: BLE001
            return self._failed(row, token, "TEMPORARY_PROVIDER_ERROR", verifying=True)
        verdict, meta = result.output, result.metadata
        problem = verdict_problem(verdict, row.findings)
        resolutions = tuple(FindingResolution(finding_id=r.finding_id, preserved=r.preserved, explanation=r.explanation.strip())
                            for r in verdict.finding_resolutions if r.finding_id in {f.finding_id for f in row.findings})
        verification = TranslationVerification(
            verdict=verdict.verdict, **{name: getattr(verdict, name) for name, _ in POINTS},
            problems=tuple(p.strip() for p in verdict.problems if p.strip()), finding_resolutions=resolutions,
            accepted=problem is None,
            prompt_id=VERIFIER.prompt_id, prompt_version=VERIFIER.version, provider_name=meta.provider_name,
            model_name=meta.model_name, output_hash=meta.output_hash, verified_at=self._clock.now())
        if problem is not None:
            return self._settle(row, token, S.FAILED_FINAL, failure_code=problem, verification=verification)
        return self._settle(row, token, S.COMPLETED, translated_text=row.candidate_text, verification=verification,
                            failure_code=None)

    def _source(self, row: OperatorTranslation) -> str | None:
        with self._db.transaction() as uow:
            if row.source_kind == EMAIL_MESSAGE:
                message = uow.messages.get(row.source_id)
                return message.body_text if message is not None else None
            if row.source_kind == OUTBOUND_MESSAGE:
                outbound = uow.outbound.get(row.source_id)
                return outbound.body_final if outbound is not None else None
        return None

    def _failed(self, row: OperatorTranslation, token: str, code: str, *, verifying: bool) -> str:
        attempts = row.verify_attempts if verifying else row.attempts
        prefix = "VERIFIER:" if verifying else ""
        if code not in RETRYABLE or attempts >= self._config.max_attempts:
            return self._settle(row, token, S.FAILED_FINAL, failure_code=prefix + code)
        wait = self._config.backoff[min(attempts, len(self._config.backoff)) - 1]
        return self._settle(row, token, S.RETRY_WAIT, failure_code=prefix + code, due_at=self._clock.now() + wait)

    def _claim(self, translation_id: str) -> tuple[str, OperatorTranslation] | None:
        now = self._clock.now()
        try:
            with self._db.transaction() as uow:
                row = uow.translations.get(translation_id)
                if row is None or row.status in (S.COMPLETED, S.FAILED_FINAL) or row.due_at > now:
                    return None  # done, waiting for its retry time, or leased by another worker
                verifying = row.verifying
                attempts = row.verify_attempts if verifying else row.attempts
                if attempts >= self._config.max_attempts:  # an abandoned last attempt of this step: never more
                    code = "VERIFIER:LEASE_EXPIRED" if verifying else "LEASE_EXPIRED"
                    uow.translations.update(_next(row, now, status=S.FAILED_FINAL, claim_token=None, claimed_by=None,
                                                  failure_code=code, finished_at=now), row.version)
                    return None
                token = stable_id("trk", row.translation_id, "v" if verifying else "t", str(attempts + 1))
                counter = {"verify_attempts": attempts + 1} if verifying else {"attempts": attempts + 1}
                claimed = _next(row, now, status=S.CLAIMED, claim_token=token, claimed_by=self._worker,
                                due_at=now + self._config.lease, **counter)
                uow.translations.update(claimed, row.version)
        except ConcurrencyError:
            return None
        return token, claimed

    def _settle(self, row: OperatorTranslation, token: str, status: TranslationStatus, **changes: object) -> str:
        now = self._clock.now()
        final = status in (S.COMPLETED, S.FAILED_FINAL)
        changes = {"due_at": now} | changes | {"status": status, "claim_token": None, "claimed_by": None,
                                               "finished_at": now if final else None}
        try:
            with self._db.transaction() as uow:
                current = uow.translations.get(row.translation_id)
                if current is None or current.status is not S.CLAIMED or current.claim_token != token:
                    return "not_claimed"  # the lease was lost to another worker: it owns the translation now
                uow.translations.update(_next(current, now, **changes), current.version)
        except ConcurrencyError:
            return "not_claimed"
        return {S.COMPLETED: "completed", S.RETRY_WAIT: "retry_scheduled", S.FAILED_FINAL: "failed_final",
                S.VERIFYING: "settled"}[status]


def _next(row: OperatorTranslation, now: datetime, **changes: object) -> OperatorTranslation:
    return OperatorTranslation.model_validate(row.model_dump() | changes | {
        "updated_at": max(now, row.updated_at), "version": row.version + 1})
