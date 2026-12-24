"""Deterministic fidelity checks for a machine translation shown to operators (Stage 22c). Pure.

A translation is shown only when it keeps, exactly or by meaning-preserving markers, everything an
operator decides on: numbers (prices, quantities, dates, times, percentages), currencies, email
addresses and URLs, month and weekday names, negations, and service conditions (included /
excluded / without, minimum / maximum, per hour / day / week / month, free of charge, discount,
VAT, cancellation, guarantee). Any difference fails the translation, and the operator sees the
authoritative original only, with a status saying why.

These checks catch the mistakes that change a decision (a dropped "not", a changed price, a lost
"VAT excluded"); they cannot prove that two texts mean the same. They are deliberately strict:
an awkward but faithful translation may fail, a failed translation is never shown, and the
original always is. The marker lists cover the conversation languages (English, Danish,
Ukrainian, Russian); text in another language may fail the checks, which is the safe outcome.
"""

import re
import unicodedata
from collections import Counter

from app.llm.language import reply_language_problem

# The checks, in the order they run; their names are recorded with a translation that passed.
CHECKS = ("NOT_EMPTY", "LENGTH", "TARGET_LANGUAGE", "NUMBERS", "CURRENCIES", "PERCENT", "EMAILS", "URLS",
          "MONTHS", "WEEKDAYS", "NEGATIONS", "CONDITIONS")

_DIGITS = re.compile(r"\d+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE)
_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\"']+", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]+(?:['’ʼ][^\W\d_]+)*", re.UNICODE)


def _lexicon(table: dict[str, str]) -> list[tuple[str, re.Pattern[str]]]:
    """(canonical value, pattern) pairs; every pattern matches at a word start."""
    return [(canonical, re.compile(rf"(?<![^\W\d_]){pattern}", re.IGNORECASE)) for canonical, pattern in table.items()]


_CURRENCIES = _lexicon({
    "EUR": r"(?:€|eur\b|euro|евро|євро)",
    "USD": r"(?:\$|usd\b|dollar|доллар|долар)",
    "GBP": r"(?:£|gbp\b|pound sterling|фунт)",
    "KR": r"(?:dkk\b|sek\b|nok\b|kr\b\.?|kroner|krone|крон)",  # Danish (and Nordic) kroner
    "UAH": r"(?:₴|uah\b|грн|гривн|гривен)",
    "RUB": r"(?:₽|rub\b|руб)",
    "PLN": r"(?:pln\b|zł|злот)",
})
_PERCENT = _lexicon({"PERCENT": r"(?:%|percent|procent|процент|відсот)"})
_MONTHS = _lexicon({
    "01": r"(?:january|januar\b|январ|січ)", "02": r"(?:february|februar\b|феврал|лют)",
    "03": r"(?:march\b|marts\b|марта?\b|марте\b|берез)", "04": r"(?:april\b|апрел|квітень|квітня|квітні)",
    "05": r"(?:maj\b|мая\b|май\b|мае\b|травень|травня|травні)", "06": r"(?:june\b|juni\b|июн|червень|червня|червні)",
    "07": r"(?:july\b|juli\b|июл|липень|липня|липні)", "08": r"(?:august\b|август|серпень|серпня|серпні)",
    "09": r"(?:september\b|сентябр|вересень|вересня|вересні)", "10": r"(?:october\b|oktober\b|октябр|жовтень|жовтня|жовтні)",
    "11": r"(?:november\b|ноябр|листопад)", "12": r"(?:december\b|декабр|грудень|грудня|грудні)",
})
_WEEKDAYS = _lexicon({
    "MON": r"(?:monday|mandag|понедельник|понеділ)", "TUE": r"(?:tuesday|tirsdag|вторник|вівтор)",
    "WED": r"(?:wednesday|onsdag|среду\b|середу\b)",  # not среда / середа: also "environment" "THU": r"(?:thursday|torsdag|четверг|четвер)",
    "FRI": r"(?:friday|fredag|пятниц|п['’ʼ]ятниц)", "SAT": r"(?:saturday|lørdag|суббот|субот)",
    "SUN": r"(?:sunday|søndag|воскресень|неділ)",
})
_CONDITIONS = _lexicon({
    # "included" as a condition; never "including" / "включая" / "зокрема" (= among them)
    "INCLUDED": r"(?:includ(?:e|es|ed)\b|inkluder|inklusiv|inkl\b|omfatte|indgår|включ(?:ен|ает|ают|ає|ають)|входит|входят|входить|входять)",
    "EXTRA": r"(?:exclud|extra\b|additional|surcharge|ekskl|ekstra|tillæg|дополнительн|отдельн|исключ|додатков|окрем|виключ)",
    "WITHOUT": r"(?:without\b|uden\b(?! for\b)|без\b)",  # not "uden for" (= outside)
    "MINIMUM": r"(?:minimum|at least\b|mindst\b|mindste\b|миним|не менее|мінімум|мінімальн|щонайменше|не менше)",
    "MAXIMUM": r"(?:maximum|at most\b|maksimum|maksimal|højst\b|максим|не более|не більше)",
    "PER_HOUR": r"(?:per hour|an hour\b|hourly|i timen\b|pr\.? time\b|timepris|в час\b|за час\b|почасов|за годину|на годину|погодин)",
    "DAILY": r"(?:per day|a day\b|daily|om dagen|dagligt?\b|pr\.? dag\b|в день\b|ежедневн|за день\b|на день\b|щодня|щоденн)",
    "WEEKLY": r"(?:per week|a week\b|weekly|every week|om ugen|ugentlig|hver uge|pr\.? uge|в неделю|еженедел|каждую неделю|"
              r"на тиждень|щотижн|кожного тижня|кожен тиждень)",
    "MONTHLY": r"(?:per month|a month\b|monthly|every month|om måneden|månedlig|hver måned|pr\.? måned|в месяц|ежемесячн|"
               r"каждый месяц|на місяць|щомісяч|кожного місяця|кожен місяць)",
    "FREE": r"(?:free of charge|for free\b|at no cost|no charge\b|gratis|uden beregning|бесплатн|безкоштовн|безплатн)",
    "DISCOUNT": r"(?:discount|rabat|скидк|знижк)",
    "VAT": r"(?:vat\b|moms\b|ндс\b|пдв\b)",
    "CANCELLATION": r"(?:cancel|opsig|aflys|annuller|отмен|расторж|скасув|розірв|відмін)",
    "GUARANTEE": r"(?:guarant|\w*garanti|гарант)",  # \w*: Danish compounds (tilfredshedsgaranti)
})
_NEGATIONS = frozenset((
    "not no never none nothing nobody nowhere neither nor cannot "  # English (and n't below)
    "ikke ingen intet aldrig ingenting hverken ej "  # Danish
    "не нет ни никогда ничего никто нигде нельзя ничто "  # Russian
    "ні немає нема ніколи нічого ніхто ніде жоден жодна жодне жодних жодного жодної жодну неможливо"  # Ukrainian
).split())


def _text(value: str) -> str:
    return unicodedata.normalize("NFKC", value)


def _found(lexicon: list[tuple[str, re.Pattern[str]]], text: str) -> frozenset[str]:
    return frozenset(canonical for canonical, pattern in lexicon if pattern.search(text))


# Contrasts that one language writes with a negation word and another without one ("rather than"
# is "а не" in Ukrainian): each counts as one negation.
_CONTRASTS = re.compile(r"(?<![^\W\d_])(?:rather than|instead of|i stedet for|frem for|вместо|замість)\b", re.IGNORECASE)


def _negations(text: str) -> int:
    words = [w.casefold() for w in _WORD.findall(text)]
    return (sum(1 for w in words if w in _NEGATIONS) + len(re.findall(r"n['’]t\b", text, re.IGNORECASE))
            + len(_CONTRASTS.findall(text)))


def _numbers(text: str) -> Counter[int]:
    """The numbers a text states (outside addresses and links). Zero-only runs (the "00" of
    "18:00") carry no quantity of their own, as in the Stage 6 restatement check."""
    return Counter(int(run) for run in _DIGITS.findall(_without_links(text)) if int(run))


def _without_links(text: str) -> str:
    return _URL.sub(" ", _EMAIL.sub(" ", text))


def fidelity_problems(source: str, translation: str, target: str) -> tuple[str, ...]:
    """The checks ``translation`` of ``source`` into ``target`` fails (empty: every check passed)."""
    src, out = _text(source).strip(), _text(translation).strip()
    if not out:
        return ("NOT_EMPTY",)
    problems: list[str] = []
    if len(src) >= 20 and not 0.3 * len(src) <= len(out) <= 3 * len(src) + 40:
        problems.append("LENGTH")
    if reply_language_problem(out, target) is not None:
        problems.append("TARGET_LANGUAGE")
    if _numbers(src) != _numbers(out):
        problems.append("NUMBERS")
    if _found(_CURRENCIES, src) != _found(_CURRENCIES, out):
        problems.append("CURRENCIES")
    if _found(_PERCENT, src) != _found(_PERCENT, out):
        problems.append("PERCENT")
    if Counter(e.casefold() for e in _EMAIL.findall(src)) != Counter(e.casefold() for e in _EMAIL.findall(out)):
        problems.append("EMAILS")
    if Counter(_URL.findall(src)) != Counter(_URL.findall(out)):
        problems.append("URLS")
    plain_src, plain_out = _without_links(src), _without_links(out)
    if _found(_MONTHS, plain_src) != _found(_MONTHS, plain_out):
        problems.append("MONTHS")
    if _found(_WEEKDAYS, plain_src) != _found(_WEEKDAYS, plain_out):
        problems.append("WEEKDAYS")
    negated_src, negated_out = _negations(plain_src), _negations(plain_out)
    if (negated_src == 0) != (negated_out == 0) or negated_out < negated_src:
        problems.append("NEGATIONS")
    if _found(_CONDITIONS, plain_src) != _found(_CONDITIONS, plain_out):
        problems.append("CONDITIONS")
    return tuple(problems)
