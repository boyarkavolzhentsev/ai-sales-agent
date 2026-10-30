from enum import StrEnum


class DNCScope(StrEnum):
    EMAIL = "EMAIL"
    DOMAIN = "DOMAIN"
    # An anonymous website visitor (no email): the visitor identity itself.
    WEBSITE_VISITOR = "WEBSITE_VISITOR"


class DNCReason(StrEnum):
    UNSUBSCRIBE_REQUEST = "UNSUBSCRIBE_REQUEST"
    COMPLAINT = "COMPLAINT"
    HARD_BOUNCE = "HARD_BOUNCE"
    OPERATOR = "OPERATOR"
    LEGAL = "LEGAL"
