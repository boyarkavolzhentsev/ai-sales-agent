"""Stage 22c: the deterministic fidelity checks a machine translation must pass before an operator sees it.

Every faithful pair of the PrimeClean texts (English, Danish, Russian against the approved Ukrainian) passes; each kind of
change that would alter a decision (a number, a currency, a percentage, an address, a link, a month, a weekday, a negation,
a service condition, the language, the length) fails exactly its check."""

import pytest

from app.translation.fidelity import CHECKS, ADVISORY_CHECKS, assess, fidelity_problems
from tests.primeclean.content import TOPICS


def detected(source: str, translation: str, target: str) -> tuple[str, ...]:
    """Every difference the deterministic layer reports: hard problems and advisory finding codes (Stage 22d)."""
    problems, findings = assess(source, translation, target)
    return problems + tuple(f.code for f in findings)

SOURCE = ("Hello, the weekly office cleaning costs 1 200 DKK per month, VAT not included. We can start on Monday 5 January; "
          "write to sales@primeclean.example or see https://primeclean.example/prices. Window cleaning is an extra service.")
FAITHFUL = ("Добрий день, щотижневе прибирання офісу коштує 1 200 DKK на місяць, ПДВ не входить. Ми можемо почати в понеділок "
            "5 січня; пишіть на sales@primeclean.example або дивіться https://primeclean.example/prices. Миття вікон — "
            "додаткова послуга.")


def test_a_faithful_translation_passes_every_check() -> None:
    assert detected(SOURCE, FAITHFUL, "uk") == ()


@pytest.mark.parametrize(("change", "check"), [
    (("1 200", "1 000"), "NUMBERS"),
    (("5 січня", "6 січня"), "NUMBERS"),
    (("DKK", "EUR"), "CURRENCIES"),
    (("sales@primeclean.example", "info@primeclean.example"), "EMAILS"),
    (("https://primeclean.example/prices", "https://primeclean.example/offer"), "URLS"),
    (("січня", "лютого"), "MONTHS"),
    (("понеділок", "вівторок"), "WEEKDAYS"),
    (("ПДВ не входить", "ПДВ входить"), "CONDITIONS"),  # VAT excluded became an unqualified mention: a finding
    (("щотижневе прибирання", "щоденне прибирання"), "CONDITIONS"),
    (("додаткова послуга", "послуга"), "CONDITIONS"),
    (("ПДВ не входить", "не входить"), "CONDITIONS"),
])
def test_each_change_that_alters_a_decision_fails_its_check(change: tuple[str, str], check: str) -> None:
    assert check in detected(SOURCE, FAITHFUL.replace(*change), "uk")


def test_an_added_percentage_an_empty_text_a_wrong_language_and_a_summary_fail() -> None:
    assert "PERCENT" in detected(SOURCE, FAITHFUL + " Знижка 10%.", "uk")
    assert detected(SOURCE, "   ", "uk") == ("NOT_EMPTY",)
    russian = ("Здравствуйте, еженедельная уборка офиса стоит 1 200 DKK в месяц, НДС не входит. Мы можем начать в понедельник "
               "5 января; пишите на sales@primeclean.example или смотрите https://primeclean.example/prices. Мытьё окон — "
               "дополнительная услуга.")
    assert "TARGET_LANGUAGE" in detected(SOURCE, russian, "uk")
    assert "LENGTH" in detected(SOURCE, "Прибирання коштує 1 200 DKK.", "uk")


def test_zero_only_runs_carry_no_quantity_and_links_carry_no_numbers() -> None:
    assert detected("Kan I gøre rent efter kl. 18?", "Чи можете ви прибирати після 18:00?", "uk") == ()


@pytest.mark.parametrize("language", ["en", "da", "ru"])
def test_every_faithful_primeclean_pair_passes(language: str) -> None:
    failed = []
    for topic, texts in TOPICS.items():
        for key in ("reply", "asked", "message"):
            pair = texts.get(key) or {}
            if language in pair and "uk" in pair and detected(pair[language], pair["uk"], "uk"):  # type: ignore[index,operator]
                failed.append((topic, key))
    assert failed == []


def test_the_recorded_checks_are_the_ones_that_run() -> None:
    assert CHECKS == ("NOT_EMPTY", "LENGTH", "TARGET_LANGUAGE", "NUMBERS", "CURRENCIES", "PERCENT", "EMAILS", "URLS",
                      "MONTHS", "WEEKDAYS", "VAT_CONTRADICTION")
    assert ADVISORY_CHECKS == ("NEGATIONS", "CONDITIONS", "WEEKDAYS")  # WEEKDAYS: an ambiguous Wednesday only


def test_russian_yo_and_ye_are_the_same_marker() -> None:
    """Stage 22d G2 preflight: "не включён" (with ё) is the same condition as "не включен"."""
    source = "Уборка стоит 3 100 DKK в месяц, НДС не включён."
    assert detected(source, "Прибирання коштує 3 100 DKK на місяць, ПДВ не включено.", "uk") == ()
    assert "CONDITIONS" in detected(source, "Прибирання коштує 3 100 DKK на місяць, ПДВ не сплачується.", "uk")


def test_the_ukrainian_adverb_every_month_is_monthly() -> None:
    """Stage 22d G2 preflight: "щомісяця" (every month) is the same condition as "на місяць"."""
    assert detected("It costs 900 DKK per month.", "Це коштує 900 DKK щомісяця.", "uk") == ()
