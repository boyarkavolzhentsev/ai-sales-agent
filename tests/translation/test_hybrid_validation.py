"""Stage 22d: hybrid translation validation. Objective, unambiguous factual mismatches stay hard rejections, after
normalizing equivalent formats; lexical differences in negations and commercial conditions become numbered findings that
the independent verifier must explicitly resolve, each exactly once, as preserved, before a translation is accepted."""

import pytest

from app.persistence.records import TranslationFinding
from app.translation.fidelity import assess, fidelity_problems
from app.translation.service import TranslationVerdict, verdict_problem
from tests.translation.fakes import verdict

# ---- Normalized equivalents: neither a problem nor a finding -------------------------------------------------------


@pytest.mark.parametrize(("source", "translation"), [
    ("The price is 2 400 DKK.", "Ціна — 2400 DKK."),
    ("The price is 2400 DKK.", "Ціна — 2 400 DKK."),
    ("Prisen er 1.200 kr.", "Ціна — 1 200 kr."),
    ("We start at 07:30.", "Ми починаємо о 7.30."),
    ("Vi kommer kl. 7.30.", "Ми прийдемо о 07:30."),
    ("We come at 18:00.", "Ми прийдемо о 18."),
    ("Office of 80 m² at 45 kr. per m².", "Офіс 80 м² за 45 кр. за квадратний метр."),
    ("Офис 150 м2.", "Офіс площею 150 м²."),
    ("It costs 45 DKK.", "Це коштує 45 крон."),
    ("We start on 14 May.", "Ми починаємо 14 травня."),
    ("We start on May 14.", "Ми починаємо 14 травня."),
    ("Vi kommer den 3. maj.", "Ми прийдемо 3 травня."),
    ("Мы убираем по понедельникам.", "Ми прибираємо щопонеділка."),
    ("We do not work at weekends.", "Ми не працюємо по суботах і неділях."),
    ("De arbejder ikke i weekender.", "Вони не працюють у вихідні."),
])
def test_equivalent_formats_units_dates_and_currencies_are_equal(source: str, translation: str) -> None:
    assert assess(source, translation, "uk") == ((), ())


def test_the_english_verb_may_is_not_a_month() -> None:
    assert assess("You may call us at any time.", "Ви можете телефонувати нам будь-коли.", "uk") == ((), ())


# ---- Objective mismatches stay hard --------------------------------------------------------------------------------


@pytest.mark.parametrize(("source", "translation", "problem"), [
    ("The price is 2 400 DKK.", "Ціна — 2 500 DKK.", "NUMBERS"),
    ("We start at 07:30.", "Ми починаємо о 8.30.", "NUMBERS"),
    ("Office of 80 m².", "Офіс площею 90 м².", "NUMBERS"),
    ("It costs 45 DKK.", "Це коштує 45 євро.", "CURRENCIES"),
    ("We start on 14 May.", "Ми починаємо 14 червня.", "MONTHS"),
    ("We come on Thursday.", "Ми прийдемо в п'ятницю.", "WEEKDAYS"),
    ("We do not work at weekends.", "Ми не працюємо по понеділках.", "WEEKDAYS"),
    ("Mail us at info@primeclean.example.", "Пишіть на sales@primeclean.example.", "EMAILS"),
    ("The price is 900 DKK excluding VAT.", "Ціна — 900 DKK з ПДВ.", "VAT_CONTRADICTION"),
    ("Discount 10 %.", "Знижка 10 DKK.", "PERCENT"),
])
def test_objective_mismatches_reject_outright(source: str, translation: str, problem: str) -> None:
    assert problem in fidelity_problems(source, translation, "uk")


# ---- Lexical differences become findings, never rejections by themselves ------------------------------------------


def test_a_negation_difference_is_a_finding_not_a_rejection() -> None:
    problems, findings = assess("We clean again at no extra cost.", "Ми приберемо повторно без додаткової оплати.", "uk")
    assert problems == ()
    assert [f.code for f in findings] == ["NEGATIONS", "CONDITIONS"]
    assert "1 negation(s) and the translation 0" in findings[0].detail
    assert 'the translation mentions "without", the original does not' in findings[1].detail


def test_a_dropped_negation_is_still_found() -> None:
    problems, findings = assess("We do not clean ovens.", "Ми миємо духовки.", "uk")
    assert problems == () and [f.code for f in findings] == ["NEGATIONS"]


def test_a_condition_difference_names_both_sides() -> None:
    _, [finding] = assess("Cleaning costs 900 DKK per month.", "Прибирання коштує 900 DKK на тиждень.", "uk")
    assert finding.code == "CONDITIONS"
    assert "the original mentions monthly / per month, the translation does not" in finding.detail
    assert "the translation mentions weekly / per week, the original does not" in finding.detail


# ---- Every finding must be resolved explicitly ---------------------------------------------------------------------


FINDINGS = (TranslationFinding(finding_id="F1", code="NEGATIONS", detail="n"),
            TranslationFinding(finding_id="F2", code="CONDITIONS", detail="c"))


def resolved(*items: tuple[str, bool]) -> list[dict[str, object]]:
    return [{"finding_id": fid, "preserved": ok, "explanation": "x"} for fid, ok in items]


@pytest.mark.parametrize(("answer", "code"), [
    (verdict(resolutions=resolved(("F1", True), ("F2", True))), None),
    (verdict(resolutions=[]), "SEMANTIC:UNRESOLVED_FINDING:F1,F2"),
    (verdict(resolutions=resolved(("F1", True))), "SEMANTIC:UNRESOLVED_FINDING:F2"),
    (verdict(resolutions=resolved(("F1", True), ("F1", True), ("F2", True))), "SEMANTIC:UNRESOLVED_FINDING:DUPLICATE"),
    (verdict(resolutions=resolved(("F1", True), ("F2", True), ("F3", True))), "SEMANTIC:UNRESOLVED_FINDING:F3"),
    (verdict(resolutions=resolved(("F1", True), ("F2", False))), "SEMANTIC:FINDING_NOT_PRESERVED:F2(CONDITIONS)"),
    (verdict(resolutions=resolved(("F1", False), ("F2", False))),
     "SEMANTIC:FINDING_NOT_PRESERVED:F1(NEGATIONS),F2(CONDITIONS)"),
    (verdict("UNCERTAIN", resolutions=resolved(("F1", True), ("F2", True))), "SEMANTIC:UNCERTAIN"),
])
def test_acceptance_needs_every_finding_resolved_once_as_preserved(answer: dict[str, object], code: str | None) -> None:
    assert verdict_problem(TranslationVerdict.model_validate(answer), FINDINGS) == code


def test_without_findings_no_resolution_is_needed_and_an_invented_one_rejects() -> None:
    assert verdict_problem(TranslationVerdict.model_validate(verdict(resolutions=[])), ()) is None
    assert verdict_problem(TranslationVerdict.model_validate(verdict(resolutions=resolved(("F1", True)))), ()) == \
        "SEMANTIC:UNRESOLVED_FINDING:F1"
