"""A bounded check that a draft is in the language it was asked for. Pure.

It catches obvious mistakes (an English reply to a Ukrainian customer, Russian instead of
Ukrainian, English instead of Danish) and nothing subtler. It is deliberately not an authority:
short texts, unknown languages and mixed text with company names or terms always pass, and a
mismatch escalates to an operator rather than discarding anything.
"""

import re

CHECKED_LANGUAGES = frozenset({"en", "da", "uk", "ru"})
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
