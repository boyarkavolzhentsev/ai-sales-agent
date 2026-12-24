from datetime import datetime

from app.persistence.records import OperatorTranslation, TranslationStatus
from app.persistence.repositories.sqlite._rows import ensure_updated, load, load_all, require_next_version
from app.persistence.serialization import model_to_json, to_utc_text
from app.persistence.transaction import Transaction

CLAIMABLE = (TranslationStatus.PENDING, TranslationStatus.VERIFYING, TranslationStatus.RETRY_WAIT, TranslationStatus.CLAIMED)


class SqliteOperatorTranslationRepository:
    """Operator translations (Stage 22c). Persistence only; the lifecycle lives in app.translation."""

    def __init__(self, tx: Transaction) -> None:
        self._tx = tx

    def get(self, translation_id: str) -> OperatorTranslation | None:
        return load(OperatorTranslation, self._tx.fetch_one(
            "SELECT data FROM operator_translations WHERE translation_id = ?", (translation_id,)))

    def add(self, translation: OperatorTranslation) -> None:
        t = translation
        self._tx.execute(
            "INSERT INTO operator_translations (translation_id, source_sha256, target_locale, prompt_version, model, status, "
            "due_at, updated_at, version, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (t.translation_id, t.source_sha256, t.target_locale, t.prompt_version, t.model, t.status.value,
             to_utc_text(t.due_at), to_utc_text(t.updated_at), t.version, model_to_json(t)),
        )

    def update(self, translation: OperatorTranslation, expected_version: int) -> None:
        require_next_version(translation.version, expected_version)
        t = translation
        cursor = self._tx.execute(
            "UPDATE operator_translations SET status = ?, due_at = ?, updated_at = ?, version = ?, data = ? "
            "WHERE translation_id = ? AND version = ?",
            (t.status.value, to_utc_text(t.due_at), to_utc_text(t.updated_at), t.version, model_to_json(t),
             t.translation_id, expected_version),
        )
        ensure_updated(cursor, self._tx, "SELECT 1 FROM operator_translations WHERE translation_id = ?",
                       (t.translation_id,), f"operator translation {t.translation_id}")

    def list_due(self, now: datetime, limit: int) -> list[OperatorTranslation]:
        """PENDING / RETRY_WAIT translations that are due and CLAIMED ones whose lease expired."""
        marks = ", ".join("?" for _ in CLAIMABLE)
        rows = self._tx.fetch_all(
            f"SELECT data FROM operator_translations WHERE status IN ({marks}) AND due_at <= ? "
            "ORDER BY due_at, translation_id LIMIT ?",
            (*(s.value for s in CLAIMABLE), to_utc_text(now), limit),
        )
        return load_all(OperatorTranslation, rows)

    def counts(self) -> dict[str, int]:
        rows = self._tx.fetch_all("SELECT status, COUNT(*) FROM operator_translations GROUP BY status")
        return {str(row[0]): int(row[1]) for row in rows}
