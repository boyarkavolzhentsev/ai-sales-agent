"""Stage 22d: Ukrainian and Russian weekday inflections, and context-dependent numeric normalization. Every case form of
a weekday is the same day; a form that can also mean "environment" (среда / середа) is never a hard problem on its own
but a finding for the verifier; equivalent number formats are equal, and different quantities never are."""

import pytest

from app.translation.fidelity import assess, fidelity_problems

DAYS_UK = {
    "MON": ["понеділок", "понеділка", "понеділку", "понеділком", "понеділках", "щопонеділка"],
    "TUE": ["вівторок", "вівторка", "вівторку", "вівторках", "щовівторка"],
    "WED": ["середу", "середах", "щосереди"],
    "THU": ["четвер", "четверга", "четвергу", "четвергах", "щочетверга"],
    "FRI": ["п'ятниця", "п'ятниці", "п'ятницю", "п’ятницею", "п'ятницях", "щоп'ятниці"],
    "SAT": ["субота", "суботи", "суботу", "суботою", "суботах", "щосуботи"],
    "SUN": ["неділя", "неділі", "неділю", "неділею", "неділях", "щонеділі"],
}
DAYS_RU = {
    "MON": ["понедельник", "понедельника", "понедельнику", "понедельникам"],
    "TUE": ["вторник", "вторника", "вторнику", "вторникам"],
    "WED": ["среду", "средам", "средах"],
    "THU": ["четверг", "четверга", "четвергу", "четвергам"],
    "FRI": ["пятница", "пятницы", "пятницу", "пятницам"],
    "SAT": ["суббота", "субботы", "субботу", "субботам"],
    "SUN": ["воскресенье", "воскресенья", "воскресеньям"],
}
ENGLISH = {"MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday", "FRI": "Friday", "SAT": "Saturday",
           "SUN": "Sunday"}


@pytest.mark.parametrize(("day", "form"), [(d, f) for d, forms in DAYS_UK.items() for f in forms])
def test_every_ukrainian_case_form_is_its_weekday(day: str, form: str) -> None:
    assert assess(f"We come on {ENGLISH[day]}.", f"Ми прийдемо: {form}.", "uk") == ((), ())
    other = "MON" if day != "MON" else "TUE"
    assert "WEEKDAYS" in fidelity_problems(f"We come on {ENGLISH[other]}.", f"Ми прийдемо: {form}.", "uk")


@pytest.mark.parametrize(("day", "form"), [(d, f) for d, forms in DAYS_RU.items() for f in forms])
def test_every_russian_case_form_is_its_weekday(day: str, form: str) -> None:
    ukrainian = DAYS_UK[day][0]
    assert assess(f"Мы придём: {form}.", f"Ми прийдемо: {ukrainian}.", "uk") == ((), ())


@pytest.mark.parametrize("ambiguous", ["середи", "середа", "середі", "середою"])
def test_an_ambiguous_wednesday_is_a_finding_never_a_hard_problem(ambiguous: str) -> None:
    problems, findings = assess("Please answer by Wednesday.", f"Будь ласка, дайте відповідь: {ambiguous}.", "uk")
    assert problems == () and [f.code for f in findings] == ["WEEKDAYS"]


@pytest.mark.parametrize("ambiguous", ["среды", "среда", "среде", "средой"])
def test_an_ambiguous_russian_wednesday_is_a_finding(ambiguous: str) -> None:
    problems, findings = assess(f"Ответьте до {ambiguous}.", "Дайте відповідь до четверга.", "uk")
    assert "WEEKDAYS" in problems  # Thursday vs no clear day: a real mismatch stays hard
    problems, findings = assess(f"Ответьте до {ambiguous}.", "Дайте відповідь у середу.", "uk")
    assert problems == () and [f.code for f in findings] == ["WEEKDAYS"]


def test_environment_is_not_a_day_and_a_clear_wrong_day_stays_hard() -> None:
    assert assess("A clean environment matters.", "Чисте середовище важливе.", "uk") == ((), ())
    assert "WEEKDAYS" in fidelity_problems("Please answer by Wednesday.", "Будь ласка, дайте відповідь до четверга.", "uk")
    assert "WEEKDAYS" in fidelity_problems("We come at weekends.", "Ми приходимо по середах.", "uk")


# ---- Context-dependent numeric normalization -----------------------------------------------------------------------


@pytest.mark.parametrize(("source", "translation"), [
    ("The fee is 4.50 DKK.", "Плата становить 4,50 DKK."),  # decimal comma vs point
    ("We arrive at 08.15.", "Ми прибудемо о 8:15."),  # time with a point, a colon and a leading zero
    ("We arrive at 14:00.", "Ми прибудемо о 14 годині."),  # a whole hour
    ("Prisen er 12.500 kr.", "Ціна — 12 500 kr."),  # Danish thousands point
    ("The price is 12,500 DKK.", "Ціна — 12500 DKK."),  # English thousands comma
    ("The price is 1 750 000 DKK.", "Ціна — 1750000 DKK."),  # several groups
    ("A room of 25 m².", "Кімната площею 25 квадратних метрів."),  # the unit exponent is no number
    ("Lageret er på 300 m2.", "Склад площею 300 м²."),  # m2 written plainly
    ("Vi gør rent på 4. sal.", "Ми прибираємо на 4-му поверсі."),  # an ordinal
    ("Invoices go out on the 3rd.", "Рахунки надсилаються 3-го числа."),
])
def test_equivalent_number_formats_are_equal(source: str, translation: str) -> None:
    assert "NUMBERS" not in fidelity_problems(source, translation, "uk")


@pytest.mark.parametrize(("source", "translation"), [
    ("The fee is 4.50 DKK.", "Плата становить 45 DKK."),  # a decimal is not its digits run together
    ("The fee is 4.50 DKK.", "Плата становить 4,05 DKK."),
    ("Prisen er 12.500 kr.", "Ціна — 1 250 kr."),  # a thousands group is not a decimal
    ("The price is 1.20 DKK.", "Ціна — 120 DKK."),  # two decimals are not a thousands group
    ("We arrive at 08.15.", "Ми прибудемо о 8:50."),
    ("We arrive at 14:00.", "Ми прибудемо о 15:00."),
    ("A room of 25 m².", "Кімната площею 52 м²."),
    ("Room 2 is free.", "Кімната вільна."),  # a number after a word other than m/м is a number
])
def test_different_quantities_are_never_equal(source: str, translation: str) -> None:
    assert "NUMBERS" in fidelity_problems(source, translation, "uk")
