"""A structured-LLM stand-in for operator translations (Stage 22c): it plays the translator and the independent
verifier, records every call, and can inject provider errors per step or block a call (to prove that a slow model
never holds anything else up). No network; nothing billable."""

import json
import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.llm.errors import LLMError
from app.llm.models import LLMResultMetadata, SectionKind, StructuredLLMResult, sha256_hex
from tests.primeclean.content import TOPICS

TRANSLATE, VERIFY = "TranslationOutput", "TranslationVerdict"


def faithful_pairs() -> dict[str, str]:
    """Every approved PrimeClean text in English, Danish and Russian -> its approved Ukrainian version."""
    pairs: dict[str, str] = {}
    for texts in TOPICS.values():
        for key in ("reply", "asked", "message"):
            group = texts.get(key) or {}
            if "uk" in group:  # type: ignore[operator]
                for language in ("en", "da", "ru"):
                    if language in group:  # type: ignore[operator]
                        pairs[group[language]] = group["uk"]  # type: ignore[index]
    return pairs


def verdict(kind: str = "FAITHFUL", *, unconfirmed: tuple[str, ...] = (), problems: tuple[str, ...] = (),
            resolutions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A verifier answer. ``resolutions`` None: the stand-in resolves every point it was given as preserved
    (filled in by StubLLM); a list: exactly these resolutions."""
    points = ("meaning_preserved", "facts_preserved", "negations_preserved", "nothing_omitted", "nothing_added",
              "prices_and_conditions_preserved")
    answer: dict[str, Any] = {"verdict": kind, **{p: p not in unconfirmed for p in points}, "problems": list(problems)}
    if resolutions is not None:
        answer["finding_resolutions"] = resolutions
    return answer


def oracle(faithful: dict[str, str]) -> Callable[[str, str], dict[str, Any]]:
    """A verifier that knows the right answer: FAITHFUL only for the approved translation of the original."""
    def judge(original: str, translation: str) -> dict[str, Any]:
        return verdict() if faithful.get(original) == translation else verdict("NOT_FAITHFUL", unconfirmed=("meaning_preserved",),
                                                                                problems=("Different content.",))
    return judge


class StubLLM:
    def __init__(self, translate: Callable[[str], str] | None = None,
                 verify: Callable[[str, str], dict[str, Any]] | None = None) -> None:
        self.translate = translate or (lambda text: text)
        self.verify = verify or (lambda original, translation: verdict())
        self.calls: list[str] = []
        self.points: list[list[dict[str, Any]]] = []  # the points_to_check each verification was given
        self.errors: dict[str, deque[LLMError]] = {TRANSLATE: deque(), VERIFY: deque()}
        self.block: dict[str, threading.Event] = {}  # schema -> released when set
        self.entered = threading.Event()  # a blocked call started
        self._lock = threading.Lock()

    def count(self, schema: str) -> int:
        return self.calls.count(schema)

    def complete_structured(self, call: Any) -> StructuredLLMResult[Any]:
        schema = call.output_type.__name__
        with self._lock:
            self.calls.append(schema)
        if schema in self.block:
            self.entered.set()
            self.block[schema].wait(timeout=30)
        with self._lock:
            if self.errors[schema]:
                raise self.errors[schema].popleft()
        data = {s.label: json.loads(s.content) for s in call.request.sections if s.kind is not SectionKind.INSTRUCTIONS}
        if schema == TRANSLATE:
            answer = {"translation": self.translate(data["text"])}
        else:
            self.points.append(list(data.get("points_to_check") or []))
            answer = dict(self.verify(data["original"], data["translation"]))
            if "finding_resolutions" not in answer:  # resolve every point as preserved unless the verdict says otherwise
                keep = answer["verdict"] == "FAITHFUL"
                answer["finding_resolutions"] = [{"finding_id": p["id"], "preserved": keep, "explanation": "stand-in"}
                                                 for p in self.points[-1]]
        output = call.output_type.model_validate(answer)
        request = call.request
        metadata = LLMResultMetadata(task=request.task, prompt_id=request.prompt_id, prompt_version=request.prompt_version,
                                     model_name="stub-model-1", provider_name="stub", input_hash=request.input_hash,
                                     output_hash=sha256_hex(json.dumps(answer, sort_keys=True)), attempt=1,
                                     created_at=datetime(2026, 12, 24, tzinfo=UTC))
        return StructuredLLMResult(output=output, metadata=metadata)
