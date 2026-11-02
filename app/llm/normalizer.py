"""Knowledge-language restatement of customer questions. Side-effect free.

Approved knowledge is written in one language; customers write in several. The deterministic
knowledge gate decides by word overlap, so a Ukrainian question cannot be matched against
English evidence. The model restates each question in the knowledge language, and that
restatement is used to find and gate evidence. It is model output about untrusted text: it is
never evidence, it cannot approve or send anything, and the reply is still drafted in the
customer's language from approved evidence only.

The contract fails closed. A restatement that changes the number or order of questions, repeats
one, or carries a number the customer did not write (a way to "add" a price or a date) is
rejected, and the caller escalates.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Annotated, Self

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from app.core.models.base import CoreModel
from app.core.models.types import LocaleTag
from app.core.validation import unique_items
from app.llm.errors import LLMContractViolationError
from app.llm.models import LLMResultMetadata, SectionKind
from app.llm.prompts import QUESTION_NORMALIZER_PROMPT_V1, build_request, section
from app.llm.validation import StructuredLLM

MAX_QUESTIONS = 5
Question = Annotated[str, StringConstraints(min_length=1, max_length=300)]
_DIGITS = re.compile(r"\d+")


class NormalizationInput(CoreModel):
    questions: Annotated[tuple[Question, ...], Field(min_length=1, max_length=MAX_QUESTIONS), AfterValidator(unique_items)]
    customer_language: LocaleTag
    knowledge_language: LocaleTag

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.customer_language.split("-")[0].casefold() == self.knowledge_language.split("-")[0].casefold():
            raise ValueError("nothing to restate: the customer already writes in the knowledge language")
        return self


class KnowledgeQuestions(CoreModel):
    questions: Annotated[tuple[Question, ...], Field(min_length=1, max_length=MAX_QUESTIONS)]


@dataclass(frozen=True)
class NormalizationOutcome:
    output: KnowledgeQuestions
    metadata: LLMResultMetadata


def _numbers(text: str) -> set[int]:
    """The numbers a text states. NFKC first, so "m²" and "m2" state the same thing; zero-only runs
    (the "00" of "18:00") carry no quantity of their own."""
    return {int(run) for run in _DIGITS.findall(unicodedata.normalize("NFKC", text)) if int(run)}


def normalize_for_knowledge(llm: StructuredLLM, data: NormalizationInput, *, correlation_id: str) -> NormalizationOutcome:
    sections = [
        section(SectionKind.TRUSTED_METADATA, "languages",
                {"customer_language": data.customer_language, "knowledge_language": data.knowledge_language}),
        section(SectionKind.UNTRUSTED_DATA, "questions", list(data.questions)),
    ]
    call = build_request(QUESTION_NORMALIZER_PROMPT_V1, KnowledgeQuestions, correlation_id=correlation_id,
                         locale=data.knowledge_language, sections=sections)
    result = llm.complete_structured(call)
    restated = tuple(" ".join(q.split()) for q in result.output.questions)
    if len(restated) != len(data.questions):
        raise LLMContractViolationError(f"{len(restated)} restatements for {len(data.questions)} questions")
    if len({q.casefold() for q in restated}) != len(restated) or not all(restated):
        raise LLMContractViolationError("restatements must be distinct and non-empty")
    for original, question in zip(data.questions, restated, strict=True):
        added = _numbers(question) - _numbers(original)
        if added:
            raise LLMContractViolationError("a restatement carries a number the customer did not write")
    return NormalizationOutcome(output=KnowledgeQuestions(questions=restated), metadata=result.metadata)
