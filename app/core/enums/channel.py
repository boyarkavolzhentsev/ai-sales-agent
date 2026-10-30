from enum import StrEnum


class Channel(StrEnum):
    """The communication channel a conversation lives on. Every channel enters the same
    Stage 6 workflow and leaves through Stage 8; only the adapters differ."""

    EMAIL = "EMAIL"
    WEBSITE = "WEBSITE"
