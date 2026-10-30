"""Pure, reusable validation and normalization helpers for core contracts."""

from app.core.validation.collections import unique_items
from app.core.validation.markup import has_unsafe_markup
from app.core.validation.normalization import (
    WEBSITE_ENDPOINT_PREFIX,
    WEBSITE_VISITOR_PREFIX,
    is_email_identity,
    is_website_visitor,
    normalize_domain,
    normalize_email,
    normalize_participant,
    normalize_website_visitor,
    require_non_blank,
)
from app.core.validation.time import ensure_after, ensure_not_before

__all__ = [
    "WEBSITE_ENDPOINT_PREFIX",
    "WEBSITE_VISITOR_PREFIX",
    "ensure_after",
    "ensure_not_before",
    "has_unsafe_markup",
    "is_email_identity",
    "is_website_visitor",
    "normalize_domain",
    "normalize_email",
    "normalize_participant",
    "normalize_website_visitor",
    "require_non_blank",
    "unique_items",
]
