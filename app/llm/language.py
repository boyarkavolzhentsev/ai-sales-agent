"""Bounded language checks. Pure.

``customer_language_problem`` requires positive evidence that the customer wrote in the detected
language (see there). ``reply_language_problem`` checks that a draft is in the language it was asked for.

The reply check catches obvious mistakes (an English reply to a Ukrainian customer, Russian instead of
Ukrainian, English instead of Danish) and nothing subtler. It is deliberately not an authority:
short texts, unknown languages and mixed text with company names or terms always pass, and a
mismatch escalates to an operator rather than discarding anything.
"""

import re

CHECKED_LANGUAGES = frozenset({"en", "da", "uk", "ru"})
# The version of the customer-text evidence check, recorded with every customer-language assessment.
CUSTOMER_LANGUAGE_CHECK = "customer-language-evidence-v1"
MIN_LETTERS = 24  # below this, there is too little text to judge
_WORDS = re.compile(r"[^\W\d_]+")
_UKRAINIAN_ONLY = frozenset("іїєґ")
_RUSSIAN_ONLY = frozenset("ыэъё")
# Frequent function words that are not also frequent in the other language of the pair.
_ENGLISH = frozenset("the and is are we you your our to of with will this that have please thank would can".split())
_DANISH = frozenset("og er det vi jer jeres til med på af ikke kan har et som gerne hvis eller vores også hej tak "
                    "venlig hilsen rengøring kontor".split())


def _primary(tag: str) -> str:
    return tag.split("-")[0].casefold()


def _judged_text(text: str, *, cyrillic_expected: bool) -> str:
    """The words that say which language a text is in. Links, addresses, codes and numbers say nothing,
    and in a Cyrillic reply neither do Latin names (PrimeClean ApS, CVR): they are left out."""
    kept = []
    for token in text.split():
        if any(mark in token for mark in "@/.:") or any(c.isdigit() for c in token):
            continue
        if cyrillic_expected and token[:1].isascii() and token[:1].isupper():
            continue
        kept.append(token)
    return " ".join(kept).casefold()


# Where quoted earlier mail starts in a customer's message: a quote marker or a reply/forward header
# in one of the conversation languages. Text from there on is not the customer's own writing.
_QUOTE_START = re.compile(
    r"^\s*(>|on\b.*\bwrote:|den\b.*\bskrev\b|.*\b(написав|написала|пише|написал|пишет)\b.*:\s*$"
    r"|-{2,}\s*(original message|oprindelig meddelelse|forwarded message|videresendt)"
    r"|(from|fra|від|от|sent|sendt):\s)",
    re.IGNORECASE,
)


def own_text(body: str) -> str:
    """The customer's own writing: the message body up to the first quoted part."""
    kept = []
    for line in body.splitlines():
        if _QUOTE_START.match(line):
            break
        kept.append(line)
    return "\n".join(kept)


# Evidence for one language of a pair: words frequent in it and not words of the other one. A Danish
# or Ukrainian/Russian word also counts when it contains a letter only that language has.
_EVIDENCE = {
    "en": frozenset("the and is are we you your our of with will this that please thank thanks would can hi hello dear "
                    "how much what when where which price cost costs need my me do does could quote office cleaning "
                    "regards in on a an it be".split()),
    "da": frozenset("og er det vi jer jeres til med på af ikke kan har et som gerne hvis eller vores også hej tak venlig "
                    "hilsen rengøring kontor hvad hvor hvordan hvornår meget koster pris priser tilbud jeg mig mvh ja nej "
                    "om den de en vil skal hvilke hvilken tilbyder tilbyde giver gør laver kommer kunne bliver også mere "
                    "mange alle nogen noget dag timer timers uge vasker op ud hos fra efter før du dig din".split()),
    "uk": frozenset("що це як або дякую ласка будь потрібно добрий коштує коли де ми ви яка яке який чому таке "
                    "також дуже треба можна щодо".split()),
    "ru": frozenset("что это как или если когда где сколько стоит стоимость цена уборка уборку уборки здравствуйте "
                    "спасибо пожалуйста нужно нужна можно добрый есть привет хотели офис офиса к какой какая какие срок "
                    "несколько прислать очень нужен почему также только сейчас пришлите мне".split()),
}
_OWN_LETTERS = {"en": frozenset(), "da": frozenset("æøå"), "uk": _UKRAINIAN_ONLY, "ru": _RUSSIAN_ONLY}
_PAIR = {"en": "da", "da": "en", "uk": "ru", "ru": "uk"}
_NAMES = {"en": "ENGLISH", "da": "DANISH", "uk": "UKRAINIAN", "ru": "RUSSIAN"}


def _is_cyrillic(char: str) -> bool:
    return "Ѐ" <= char <= "ӿ"


# Word endings only one of Ukrainian and Russian has (прибирання; расторжения, презентацию, какая,
# дорогое, какой, прислать, месяцев). Two-letter words are left to the word lists.
_ENDINGS = {"uk": ("ння",), "ru": ("ия", "ие", "ию", "ая", "ое", "ее", "ой", "ать", "ев")}
_NOT_RUSSIAN_ENDING = frozenset({"той"})  # Ukrainian words with a Russian-looking ending


def _evidence(words: list[tuple[str, bool]], language: str) -> int:
    """How many words are evidence for ``language``. A capitalized word inside a sentence is taken to be
    a name (Søren, Київ): its letters and ending say nothing, only the word lists count it."""
    letters = _OWN_LETTERS[language]
    endings = _ENDINGS.get(language, ())

    def counts(word: str, name: bool) -> bool:
        if word in _EVIDENCE[language]:
            return True
        if name:
            return False
        if any(c in letters for c in word):
            return True
        return len(word) > 2 and word.endswith(endings) and not (language == "ru" and word in _NOT_RUSSIAN_ENDING)
    return sum(1 for word, name in words if counts(word, name))


def customer_language_problem(body: str, detected: str) -> str | None:
    """A stable problem code unless the customer's own text positively supports ``detected``.

    Stricter than the reply check: the detected language needs evidence of its own (a word or letter of
    that language), so a short, undetermined or mixed message is never silently taken to be in it.
    Links, addresses and numbers say nothing and are left out; so are names in the other script."""
    language = _primary(detected)
    if language not in CHECKED_LANGUAGES:
        return None
    cyrillic_expected = language in ("uk", "ru")
    tokens: list[tuple[str, bool]] = []  # (token, a name: capitalized inside a sentence)
    sentence_start = True
    for token in own_text(body).split():
        starts, sentence_start = sentence_start, token.endswith((".", "!", "?"))
        if any(mark in token for mark in "@/:") or any(c.isdigit() for c in token) or "." in token.rstrip(".!?,;"):
            continue
        tokens.append((token, token[:1].isupper() and not starts))
    # A name in the other script (PrimeClean ApS in a Ukrainian message) says nothing, unless the
    # message has nothing else: then it is judged as written.
    def other_script_name(token: str) -> bool:
        return token[:1].isupper() and _is_cyrillic(token[0]) != cyrillic_expected
    kept = [t for t in tokens if not other_script_name(t[0])]
    tokens = kept if any(c.isalpha() for t, _ in kept for c in t) else tokens
    letters = [c for t, _ in tokens for c in t.casefold() if c.isalpha()]
    if not letters:
        return "NO_CUSTOMER_TEXT"
    share = sum(1 for c in letters if _is_cyrillic(c)) / len(letters)
    expected_share = share if cyrillic_expected else 1 - share
    if expected_share < 1 / 3:
        return "EXPECTED_CYRILLIC_SCRIPT" if cyrillic_expected else "EXPECTED_LATIN_SCRIPT"
    if expected_share < 2 / 3:
        return "MIXED_SCRIPT"
    words = [(w, name) for t, name in tokens for w in _WORDS.findall(t.casefold())]
    other = _PAIR[language]
    own, theirs = _evidence(words, language), _evidence(words, other)
    if own == 0 and theirs == 0:
        return "LANGUAGE_UNDETERMINED"
    if theirs > 2 * own:
        return f"{_NAMES[other]}_INSTEAD_OF_{_NAMES[language]}"
    if theirs >= 2 and 2 * theirs >= own:
        return "MIXED_LANGUAGE"
    return None


def reply_language_problem(text: str, expected: str) -> str | None:
    """A stable problem code, or None when the text plausibly is in ``expected``."""
    language = _primary(expected)
    if language not in CHECKED_LANGUAGES:
        return None
    letters = [c for c in _judged_text(text, cyrillic_expected=language in ("uk", "ru")) if c.isalpha()]
    if len(letters) < MIN_LETTERS:
        return None
    cyrillic = sum(1 for c in letters if "\u0400" <= c <= "\u04ff")
    if language in ("uk", "ru"):
        if cyrillic * 2 < len(letters):
            return "EXPECTED_CYRILLIC_SCRIPT"
        ukrainian = sum(1 for c in letters if c in _UKRAINIAN_ONLY)
        russian = sum(1 for c in letters if c in _RUSSIAN_ONLY)
        if language == "uk" and russian >= 2 and ukrainian == 0:
            return "RUSSIAN_INSTEAD_OF_UKRAINIAN"
        if language == "ru" and ukrainian >= 2 and russian == 0:
            return "UKRAINIAN_INSTEAD_OF_RUSSIAN"
        return None
    if cyrillic * 2 >= len(letters):
        return "EXPECTED_LATIN_SCRIPT"
    words = _WORDS.findall(text.casefold())
    english = sum(1 for w in words if w in _ENGLISH)
    danish = sum(1 for w in words if w in _DANISH) + sum(1 for c in letters if c in "æøå")
    if language == "da" and english >= 3 and english > 2 * danish:
        return "ENGLISH_INSTEAD_OF_DANISH"
    if language == "en" and danish >= 3 and danish > 2 * english:
        return "DANISH_INSTEAD_OF_ENGLISH"
    return None
