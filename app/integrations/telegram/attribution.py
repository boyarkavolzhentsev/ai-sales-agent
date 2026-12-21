"""Explicit attribution of review-card delivery records written before delivery was
bot-specific (records without ``bot_id``) to the bot that sent them.

Until attributed, such a record keeps every bot from sending that card (its owner is
unknown, so a duplicate or a retried UNKNOWN delivery is never risked). The operator names
the bot; the records are attributed only if every one of them passes these checks:

- the bot id is a Telegram bot id (digits) and that bot has synchronized with this
  database (it has a cursor), so it is a bot this deployment actually used;
- the record was created at or after that bot's first synchronization (``BEFORE_BOT``
  otherwise: that bot cannot have sent it);
- no other bot had synchronized by the time the record was created
  (``ANOTHER_BOT_ACTIVE`` otherwise: the sender is ambiguous);
- the record is not being delivered right now (``DELIVERY_IN_PROGRESS``: a CLAIMED
  record whose lease has not expired).

All or nothing, in one transaction: one failing record refuses the whole attribution and
nothing is written. Records are never deleted or re-keyed: only ``bot_id`` (and the
record's version) changes, and an attributed record is never attributed again. Without
``apply`` it is a dry run that writes nothing. Reports counts and codes only."""

from datetime import datetime

from pydantic import BaseModel

from app.persistence import Clock, Database, NotificationStatus, OperatorNotification

PROVIDER = "telegram"


class AttributionReport(BaseModel):
    status: str  # DRY_RUN | APPLIED | REFUSED | NOTHING_TO_ATTRIBUTE
    bot_id: str
    candidates: int = 0  # records without an owning bot
    attributed: int = 0  # records written (APPLIED only)
    statuses: dict[str, int] = {}  # the candidates' delivery statuses
    refusals: dict[str, int] = {}  # code -> number of records (or 1 for a bot-level refusal)


def attribute_legacy_cards(db: Database, clock: Clock, *, bot_id: str, apply: bool) -> AttributionReport:
    if not bot_id.isdigit():
        return AttributionReport(status="REFUSED", bot_id=bot_id, refusals={"BOT_ID_INVALID": 1})
    now = clock.now()
    with db.transaction() as uow:  # IMMEDIATE: validation and writes see the same rows
        states = {s.account: s for s in uow.operator_channel.list_states(PROVIDER)}
        rows = uow.operator_channel.list_unattributed_notifications(PROVIDER)
        statuses: dict[str, int] = {}
        for row in rows:
            statuses[row.status.value] = statuses.get(row.status.value, 0) + 1
        base = {"bot_id": bot_id, "candidates": len(rows), "statuses": statuses}
        bot = states.get(bot_id)
        if bot is None:
            return AttributionReport(status="REFUSED", refusals={"BOT_NEVER_SYNCHRONIZED": 1}, **base)
        if not rows:
            return AttributionReport(status="NOTHING_TO_ATTRIBUTE", **base)
        others = [s.created_at for account, s in states.items() if account != bot_id]
        refusals: dict[str, int] = {}
        for row in rows:
            code = _refusal(row, bot.created_at, others, now)
            if code is not None:
                refusals[code] = refusals.get(code, 0) + 1
        if refusals:
            return AttributionReport(status="REFUSED", refusals=refusals, **base)
        if not apply:
            return AttributionReport(status="DRY_RUN", **base)
        for row in rows:
            uow.operator_channel.update_notification(OperatorNotification.model_validate(row.model_dump() | {
                "bot_id": bot_id, "updated_at": max(now, row.updated_at), "version": row.version + 1}), row.version)
    return AttributionReport(status="APPLIED", attributed=len(rows), **base)


def _refusal(row: OperatorNotification, bot_since: datetime, others: list[datetime], now: datetime) -> str | None:
    if row.created_at < bot_since:
        return "BEFORE_BOT"
    if any(since <= row.created_at for since in others):
        return "ANOTHER_BOT_ACTIVE"
    if row.status is NotificationStatus.CLAIMED and row.lease_expires_at is not None and row.lease_expires_at > now:
        return "DELIVERY_IN_PROGRESS"
    return None
