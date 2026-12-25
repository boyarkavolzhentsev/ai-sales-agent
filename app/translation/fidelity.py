"""Deterministic fidelity checks for a machine translation shown to operators (Stage 22c). Pure.

Two kinds of result (Stage 22d, hybrid validation):
- hard problems: objective, unambiguous factual mismatches that reject the translation outright, after
  normalizing equivalent formats: numbers (prices, quantities, dates, times; "2 400" = "2400",
  "07:30" = "7.30", "18:00" = "kl. 18", "m²" is a unit, never a number), currencies ("DKK" = "kr." =
  "крон"), percentages, email addresses, URLs, month and weekday names ("weekend" = Saturday and
  Sunday), the target language, the length, and an explicit VAT contradiction (excluded vs included);
- advisory findings: lexical differences in negations and in commercial or service conditions
  (included / extra / without, minimum / maximum, frequencies, free of charge, discount, VAT,
  cancellation, guarantee). Wording legitimately varies here, so a difference is not a rejection: it
  is a numbered finding the independent semantic verifier must explicitly resolve before the
  translation can be accepted (``app.translation.service``).

Neither kind proves that two texts mean the same; the verifier judges meaning, and the original is
always shown. The marker lists cover the conversation languages (English, Danish, Ukrainian,
Russian); text in another language may produce findings, which the verifier then has to resolve.
"""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from app.llm.language import reply_language_problem

# The hard checks, in the order they run; their names are recorded with a translation that passed them.
CHECKS = ("NOT_EMPTY", "LENGTH", "TARGET_LANGUAGE", "NUMBERS", "CURRENCIES", "PERCENT", "EMAILS", "URLS",
          "MONTHS", "WEEKDAYS", "VAT_CONTRADICTION")
# The advisory checks: a difference becomes a finding for the verifier, never a rejection by itself.
ADVISORY_CHECKS = ("NEGATIONS", "CONDITIONS", "WEEKDAYS")


@dataclass(frozen=True)
class Finding:
    """One advisory difference the verifier must resolve: a stable code and a plain description."""

    code: str
    detail: str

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
    "KR": r"(?:dkk\b|sek\b|nok\b|kr\b\.?|kroner|krone|крон|кр\b\.?)",  # Danish (and Nordic) kroner
    "UAH": r"(?:₴|uah\b|грн|гривн|гривен)",
    "RUB": r"(?:₽|rub\b|руб)",
    "PLN": r"(?:pln\b|zł|злот)",
})
_PERCENT = _lexicon({"PERCENT": r"(?:%|percent|procent|процент|відсот)"})
_MONTHS = _lexicon({
    "01": r"(?:january|januar\b|январ|січ)", "02": r"(?:february|februar\b|феврал|лют)",
    "03": r"(?:march\b|marts\b|марта?\b|марте\b|берез)", "04": r"(?:april\b|апрел|квітень|квітня|квітні)",
    # English "May" only next to a day or a year ("14 May", "May 14", "May 2027"): alone it is also a verb.
    "05": r"(?:maj\b|мая\b|май\b|мае\b|травень|травня|травні|(?<=\d )may\b|(?<=\d(?:st|nd|rd|th) )may\b|may\b(?= \d))", "06": r"(?:june\b|juni\b|июн|червень|червня|червні)",
    "07": r"(?:july\b|juli\b|июл|липень|липня|липні)", "08": r"(?:august\b|август|серпень|серпня|серпні)",
    "09": r"(?:september\b|сентябр|вересень|вересня|вересні)", "10": r"(?:october\b|oktober\b|октябр|жовтень|жовтня|жовтні)",
    "11": r"(?:november\b|ноябр|листопад)", "12": r"(?:december\b|декабр|грудень|грудня|грудні)",
})
_WEEKDAYS = _lexicon({
    # Ukrainian "що-" means "every" (щопонеділка = every Monday).
    "MON": r"(?:monday|mandag|понедельник|(?:що)?понеділ)", "TUE": r"(?:tuesday|tirsdag|вторник|(?:що)?вівтор)",
    # Wednesday, in the forms that cannot mean anything else; the forms that can also mean "environment" (среда, среды,
    # середа, середи, ...) are _AMBIGUOUS_WEDNESDAY below and never decide a hard problem on their own.
    "WED": r"(?:wednesday|onsdag|среду\b|средам\b|средах\b|середу\b|середам\b|середах\b|щосереди\b)",
    "THU": r"(?:thursday|torsdag|четверг|(?:що)?четвер)",
    "FRI": r"(?:friday|fredag|пятниц|(?:що)?п['’ʼ]ятниц)", "SAT": r"(?:saturday|lørdag|суббот|(?:що)?субот)",
    "SUN": r"(?:sunday|søndag|воскресень|(?:що)?неділ)",
    "WEEKEND": r"(?:weekend|выходн|вихідн)",  # compared as Saturday and Sunday
})


_AMBIGUOUS_WEDNESDAY = re.compile(r"(?<![^\W\d_])(?:среда|среды|среде|средой|середа|середи|середі|середою)(?![^\W\d_])",
                                  re.IGNORECASE)


def _weekdays(text: str) -> frozenset[str]:
    """The weekdays a text names (every case form; "що-" = every; "weekend" = Saturday and Sunday)."""
    days = set(_found(_WEEKDAYS, text))
    if "WEEKEND" in days:
        days = (days - {"WEEKEND"}) | {"SAT", "SUN"}
    return frozenset(days)


def _weekday_mismatch(source: str, translation: str) -> str | None:
    """"HARD" for an unambiguous weekday mismatch, "AMBIGUOUS" when the only difference is a Wednesday that the
    other side may express with a word that can also mean "environment" (a finding for the verifier), else None."""
    src, out = _weekdays(source), _weekdays(translation)
    if src == out:
        return None
    if src ^ out == {"WED"}:
        lacking = translation if "WED" in src else source
        if _AMBIGUOUS_WEDNESDAY.search(_yo(lacking)):
            return "AMBIGUOUS"
    return "HARD"
_CONDITIONS = _lexicon({
    # "included" as a condition; never "including" / "включая" / "зокрема" (= among them)
    "INCLUDED": r"(?:includ(?:e|es|ed)\b|inkluder|inklusiv|inkl\b|omfatte|indgår|включ(?:ен|ает|ают|ає|ають)|входит|входят|входить|входять)",
    "EXTRA": r"(?:exclud|extra\b|additional|surcharge|separate|ekskl|ekstra|tillæg|særskilt|separat|дополнительн|отдельн|исключ|"
             r"додатков|окрем|виключ)",
    "WITHOUT": r"(?:without\b|uden\b(?! for\b)|без\b)",  # not "uden for" (= outside)
    "MINIMUM": r"(?:minimum|at least\b|mindst\b|mindste\b|миним|не менее|мінімум|мінімальн|щонайменше|не менше)",
    "MAXIMUM": r"(?:maximum|at most\b|maksimum|maksimal|højst\b|максим|не более|не більше)",
    "PER_HOUR": r"(?:per hour|an hour\b|hourly|i timen\b|pr\.? time\b|timepris|в час\b|за час\b|почасов|за годину|на годину|погодин)",
    "DAILY": r"(?:per day|a day\b|daily|om dagen|dagligt?\b|pr\.? dag\b|в день\b|ежедневн|за день\b|на день\b|щодня|щоденн)",
    "WEEKLY": r"(?:per week|a week\b|weekly|every week|om ugen|ugentlig|hver uge|pr\.? uge|в неделю|еженедел|каждую неделю|"
              r"за неделю|на тиждень|щотижн|кожного тижня|кожен тиждень|за тиждень)",
    "MONTHLY": r"(?:per month|a month\b|monthly|every month|om måneden|månedlig|hver måned|pr\.? måned|в месяц|ежемесячн|"
               r"каждый месяц|за месяц|на місяць|щомісяч|щомісяц|кожного місяця|кожен місяць|за місяць)",
    # "free" of price only: never "feel free", "free time", "free to / from / up", "smoke-free" (those are no condition).
    "FREE": r"(?:free of charge|for free\b|at no cost|no charge\b|gratis|uden beregning|бесплатн|безкоштовн|безплатн|"
            r"(?<!-)(?<!feel )free\b(?!\s+(?:to|time|from|up|of)\b))",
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


def _yo(text: str) -> str:
    """Russian writes ё and е interchangeably ("включён" / "включен"): markers are matched on е."""
    return text.replace("ё", "е").replace("Ё", "Е")


def _found(lexicon: list[tuple[str, re.Pattern[str]]], text: str) -> frozenset[str]:
    text = _yo(text)
    return frozenset(canonical for canonical, pattern in lexicon if pattern.search(text))


def _phrases(patterns: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"(?<![^\W\d_])(?:" + "|".join(patterns) + r")(?![^\W\d_])", re.IGNORECASE)


# Whether VAT is excluded or included, however it is said ("excluding VAT", "plus moms", "без урахування ПДВ",
# "ПДВ не включено", "НДС не включён"; "incl. moms", "з ПДВ"). Each phrase becomes one canonical condition and is
# then removed, so its own words ("без", "не", "включено") are not judged again as a separate condition or negation.
_VAT_EXCLUDED = _phrases((
    r"(?:excluding|excl\.?|exclusive of|ex\.?|plus|\+|before|without)\s*vat",
    r"vat\s+(?:is\s+)?(?:not included|excluded|extra|charged separately|not inclusive)",
    r"(?:ekskl\.?|eksklusive|ex\.?|plus|\+|uden|før)\s*moms",
    r"moms\s+(?:er\s+)?(?:ikke inkluderet|ikke medregnet|ikke indregnet|tillægges)",
    r"без\s+(?:учета\s+)?ндс", r"(?:не включая|плюс|\+)\s*ндс",
    r"ндс\s+(?:в (?:эту )?сумму\s+)?(?:не включен[оа]?|не входит|оплачивается отдельно)",
    r"без\s+(?:урахування\s+)?пдв", r"(?:не включаючи|плюс|\+)\s*пдв",
    r"пдв\s+(?:у цю суму\s+|до цієї суми\s+|в цю суму\s+)?(?:не включено|не входить|сплачується окремо|оплачується окремо)",
    r"(?:до (?:цієї |неї )?суми\s+)?додається\s+пдв",
    # the verb, negated ("the prices do not include VAT", "ціни не включають ПДВ")
    r"(?:do(?:es)? not|don['’]t|doesn['’]t)\s+include\s+(?:[^\W\d_]+\s+){0,2}vat", r"inkluderer\s+ikke\s+(?:[^\W\d_]+\s+){0,2}moms",
    r"не\s+включа[^\W\d_]*\s+(?:[^\W\d_]+\s+){0,3}ндс", r"не\s+включа[^\W\d_]*\s+(?:[^\W\d_]+\s+){0,3}пдв",
))
_VAT_INCLUDED = _phrases((
    r"(?:including|incl\.?|inclusive of|with)\s*vat", r"vat\s+(?:is\s+)?included",
    r"(?:inkl\.?|inklusive|med)\s*moms", r"moms\s+(?:er\s+)?(?:inkluderet|medregnet|indregnet)",
    r"(?:включая|с учетом|с)\s+ндс", r"ндс\s+(?:уже\s+)?включен[оа]?",
    r"(?:включно з|з урахуванням|включаючи|з)\s+пдв", r"пдв\s+(?:уже\s+)?включено",
    # the verb ("do your prices include VAT?", "чи включають ваші ціни ПДВ?"); the negated verb is matched first above
    r"includ(?:e|es)\s+(?:[^\W\d_]+\s+){0,2}vat", r"inkluderer\s+(?:[^\W\d_]+\s+){0,2}moms",
    r"включа[^\W\d_]*\s+(?:[^\W\d_]+\s+){0,3}ндс", r"включа[^\W\d_]*\s+(?:[^\W\d_]+\s+){0,3}пдв",
))


def _vat(text: str) -> tuple[str, frozenset[str]]:
    """``text`` without its VAT phrases, and the VAT conditions they state."""
    text, found = _yo(text), set()
    for canonical, pattern in (("VAT_EXCLUDED", _VAT_EXCLUDED), ("VAT_INCLUDED", _VAT_INCLUDED)):
        if pattern.search(text):
            found.add(canonical)
            text = pattern.sub(" ", text)
    return text, frozenset(found)


# Contrasts that one language writes with a negation word and another without one ("rather than"
# is "а не" in Ukrainian): each counts as one negation.
_CONTRASTS = re.compile(r"(?<![^\W\d_])(?:rather than|instead of|i stedet for|frem for|вместо|замість)\b", re.IGNORECASE)
# Encouragements, not negations, in any of the languages ("feel free to call" is "не соромтеся телефонувати").
_ENCOURAGEMENTS = _phrases((r"feel free", r"don['’]t hesitate", r"do not hesitate", r"tøv ikke", r"du er velkommen til",
                            r"не стесняйтесь", r"не стесняйся", r"не соромтеся", r"не соромтесь", r"не вагайтеся",
                            r"не вагайтесь"))


def _negations(text: str) -> int:
    text = _ENCOURAGEMENTS.sub(" ", text)
    words = [w.casefold() for w in _WORD.findall(text)]
    return (sum(1 for w in words if w in _NEGATIONS) + len(re.findall(r"n['’]t\b", text, re.IGNORECASE))
            + len(_CONTRASTS.findall(text)))


# The escapes our prompt encoding writes for "<" and ">" (app.llm.prompts.section): a model may echo them.
_ECHOED_ESCAPES = ((re.compile(r"\\u003[cC]"), "<"), (re.compile(r"\\u003[eE]"), ">"))
_QUOTE_PAIRS = {'"': '"', "«": "»", "“": "”", "„": "“", "'": "'", "‘": "’"}


def clean_candidate(source: str, candidate: str) -> str:
    """A model's translation without two formatting artifacts that cannot change its meaning:
    - an echoed escape (``\\u003c`` / ``\\u003e``) becomes the character itself, only when the source has that
      character and does not itself contain the escape (otherwise the text is left as it is, and the checks judge it);
    - one pair of decorative quotation marks around the whole text is removed, only when the source is not itself
      quoted that way and the quote characters occur nowhere else in the translation (no inner quote can be split)."""
    text = candidate.strip()
    for escape, character in _ECHOED_ESCAPES:
        if escape.search(text) and character in source and not escape.search(source):
            text = escape.sub(character, text)
    if len(text) >= 3 and text[0] in _QUOTE_PAIRS and text[-1] == _QUOTE_PAIRS[text[0]]:
        inner, src = text[1:-1], source.strip()
        quoted_source = len(src) >= 2 and src[0] in _QUOTE_PAIRS and src[-1] == _QUOTE_PAIRS[src[0]]
        if not quoted_source and text[0] not in inner and text[-1] not in inner and inner.strip():
            text = inner.strip()
    return text


_UNIT_EXPONENT = re.compile(r"(?<=[mм])[23](?!\d)", re.IGNORECASE)  # m², м³ (after NFKC: m2, м3): a unit, not a number
_GROUPED = re.compile(r"(?<![\d.,:])\d{1,3}(?:[   .,]\d{3})+(?![\d.,]?\d)")  # 2 400, 1.200, 12,000
_CLOCK = re.compile(r"(?<![\d.,:])(\d{1,2})[:.,](\d{2})(?!\d)")  # 07:30, 7.30, 7,30 (also 9,50 kr.)


def _numbers(text: str) -> Counter[str]:
    """The numbers a text states (outside addresses and links), in one normal form: digit groups are one
    number ("2 400" = "2400" = "2.400"), "07:30" = "7.30" = "7,30" ("7:30"), a whole hour is the hour itself
    ("18:00" = "kl. 18"), leading zeros do not count, and the exponent of a unit (m², м³) is not a number."""
    found: list[str] = []
    text = _UNIT_EXPONENT.sub("", _without_links(text))

    def grouped(match: re.Match[str]) -> str:
        found.append(str(int(re.sub(r"\D", "", match.group()))))
        return " "

    def clock(match: re.Match[str]) -> str:
        hours, minutes = int(match.group(1)), match.group(2)
        found.append(str(hours) if minutes == "00" else f"{hours}:{minutes}")
        return " "

    text = _CLOCK.sub(clock, _GROUPED.sub(grouped, text))
    found += [str(int(run)) for run in _DIGITS.findall(text)]
    return Counter(found)


def _without_links(text: str) -> str:
    return _URL.sub(" ", _EMAIL.sub(" ", text))


# How a condition is named to the verifier.
_CONDITION_NAMES = {
    "INCLUDED": "something included", "EXTRA": "an extra charge, exclusion or separate charge", "WITHOUT": "\"without\"",
    "MINIMUM": "a minimum", "MAXIMUM": "a maximum", "PER_HOUR": "a price or rate per hour", "DAILY": "daily / per day",
    "WEEKLY": "weekly / per week", "MONTHLY": "monthly / per month", "FREE": "free of charge", "DISCOUNT": "a discount",
    "VAT": "VAT", "VAT_EXCLUDED": "VAT excluded", "VAT_INCLUDED": "VAT included", "CANCELLATION": "cancellation",
    "GUARANTEE": "a guarantee",
}


def _names(codes: frozenset[str]) -> str:
    return ", ".join(_CONDITION_NAMES.get(c, c) for c in sorted(codes))


def assess(source: str, translation: str, target: str) -> tuple[tuple[str, ...], tuple[Finding, ...]]:
    """(hard problems, advisory findings) of ``translation`` of ``source`` into ``target``. Hard problems reject
    the translation; each finding must be explicitly resolved by the verifier before it can be accepted."""
    src, out = _text(source).strip(), _text(translation).strip()
    if not out:
        return ("NOT_EMPTY",), ()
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
    weekday_mismatch = _weekday_mismatch(plain_src, plain_out)
    if weekday_mismatch == "HARD":
        problems.append("WEEKDAYS")
    (rest_src, vat_src), (rest_out, vat_out) = _vat(plain_src), _vat(plain_out)
    if {vat_src, vat_out} == {frozenset({"VAT_EXCLUDED"}), frozenset({"VAT_INCLUDED"})}:
        problems.append("VAT_CONTRADICTION")  # one side says excluded, the other included: never a matter of wording

    findings: list[Finding] = []
    if weekday_mismatch == "AMBIGUOUS":
        findings.append(Finding("WEEKDAYS", "One text names Wednesday and the other uses a word that can mean Wednesday or "
                                            "\"environment\" (среда / середа). Check that the same day is meant."))
    negated_src, negated_out = _negations(rest_src), _negations(rest_out)
    if (negated_src == 0) != (negated_out == 0) or negated_out < negated_src:
        findings.append(Finding("NEGATIONS", f"The original has {negated_src} negation(s) and the translation {negated_out}. "
                                             "Check that every negation of the original is kept and that none is added."))
    conditions_src = _found(_CONDITIONS, rest_src) | vat_src
    conditions_out = _found(_CONDITIONS, rest_out) | vat_out
    if conditions_src != conditions_out:
        parts = []
        if conditions_src - conditions_out:
            parts.append(f"the original mentions {_names(conditions_src - conditions_out)}, the translation does not")
        if conditions_out - conditions_src:
            parts.append(f"the translation mentions {_names(conditions_out - conditions_src)}, the original does not")
        findings.append(Finding("CONDITIONS", "A commercial or service condition is worded differently: " + "; ".join(parts)
                                + ". Check that every condition of the original is kept and that none is added or changed."))
    return tuple(problems), tuple(findings)


def fidelity_problems(source: str, translation: str, target: str) -> tuple[str, ...]:
    """The hard checks ``translation`` fails (empty: none). Advisory differences are in ``advisory_findings``."""
    return assess(source, translation, target)[0]


def advisory_findings(source: str, translation: str, target: str) -> tuple[Finding, ...]:
    """The advisory findings the verifier must resolve (empty: nothing to resolve)."""
    return assess(source, translation, target)[1]
