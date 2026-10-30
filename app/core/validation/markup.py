"""What a reply delivered to a website must not contain. Pure.

Website replies are plain text. Text that a browser could interpret as markup or as an
executable link is refused, never rewritten: the operator approved exact content, so
"cleaning" it would deliver something nobody approved.
"""

import re

_MARKUP = re.compile(
    r"<\s*(?:[/?]\s*)?[a-z]|<\s*!"  # a tag, closing tag, processing instruction, comment or doctype
    r"|&#|&[a-z]+;"  # character references that could smuggle one
    r"|(?:javascript|vbscript)\s*:"
    r"|data\s*:\s*text/html",
    re.IGNORECASE,
)


def has_unsafe_markup(text: str) -> bool:
    return _MARKUP.search(text) is not None
