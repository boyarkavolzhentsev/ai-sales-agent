from datetime import datetime

from app.persistence.records import WebsiteConversation, WebsiteMessage, WebsiteMessageStatus
from app.persistence.repositories.sqlite._rows import ensure_updated, load, load_all, require_next_version
from app.persistence.serialization import model_to_json, to_utc_text
from app.persistence.transaction import Transaction

CLAIMABLE = (WebsiteMessageStatus.ACCEPTED, WebsiteMessageStatus.RETRY_WAIT, WebsiteMessageStatus.CLAIMED)


class SqliteWebsiteRepository:
    """The durable website inbox. Persistence only; the rules live in app.integrations.website."""

    def __init__(self, tx: Transaction) -> None:
        self._tx = tx

    # ---- Conversations ---------------------------------------------------------------------------

    def get_conversation(self, provider: str, external_conversation_id: str) -> WebsiteConversation | None:
        return load(WebsiteConversation, self._tx.fetch_one(
            "SELECT data FROM website_conversations WHERE provider = ? AND external_conversation_id = ?",
            (provider, external_conversation_id)))

    def add_conversation(self, conversation: WebsiteConversation) -> None:
        self._tx.execute(
            "INSERT INTO website_conversations (conversation_key, provider, external_conversation_id, updated_at, version, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (conversation.conversation_key, conversation.provider, conversation.external_conversation_id,
             to_utc_text(conversation.updated_at), conversation.version, model_to_json(conversation)),
        )

    def update_conversation(self, conversation: WebsiteConversation, expected_version: int) -> None:
        require_next_version(conversation.version, expected_version)
        cursor = self._tx.execute(
            "UPDATE website_conversations SET updated_at = ?, version = ?, data = ? WHERE conversation_key = ? AND version = ?",
            (to_utc_text(conversation.updated_at), conversation.version, model_to_json(conversation),
             conversation.conversation_key, expected_version),
        )
        ensure_updated(cursor, self._tx, "SELECT 1 FROM website_conversations WHERE conversation_key = ?",
                       (conversation.conversation_key,), f"website conversation {conversation.conversation_key}")

    # ---- Messages --------------------------------------------------------------------------------

    def get_message(self, message_key: str) -> WebsiteMessage | None:
        return load(WebsiteMessage, self._tx.fetch_one("SELECT data FROM website_messages WHERE message_key = ?", (message_key,)))

    def add_message(self, message: WebsiteMessage) -> None:
        self._tx.execute(
            "INSERT INTO website_messages (message_key, provider, external_message_id, conversation_key, status, due_at, "
            "updated_at, version, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message.message_key, message.provider, message.external_message_id, message.conversation_key,
             message.status.value, to_utc_text(message.due_at), to_utc_text(message.updated_at), message.version,
             model_to_json(message)),
        )

    def update_message(self, message: WebsiteMessage, expected_version: int) -> None:
        require_next_version(message.version, expected_version)
        cursor = self._tx.execute(
            "UPDATE website_messages SET status = ?, due_at = ?, updated_at = ?, version = ?, data = ? "
            "WHERE message_key = ? AND version = ?",
            (message.status.value, to_utc_text(message.due_at), to_utc_text(message.updated_at), message.version,
             model_to_json(message), message.message_key, expected_version),
        )
        ensure_updated(cursor, self._tx, "SELECT 1 FROM website_messages WHERE message_key = ?", (message.message_key,),
                       f"website message {message.message_key}")

    def list_due(self, now: datetime, limit: int) -> list[WebsiteMessage]:
        """ACCEPTED / RETRY_WAIT messages that are due and CLAIMED ones whose lease expired."""
        marks = ", ".join("?" for _ in CLAIMABLE)
        rows = self._tx.fetch_all(
            f"SELECT data FROM website_messages WHERE status IN ({marks}) AND due_at <= ? ORDER BY due_at, message_key LIMIT ?",
            (*(s.value for s in CLAIMABLE), to_utc_text(now), limit),
        )
        return load_all(WebsiteMessage, rows)

    def counts(self) -> dict[str, int]:
        rows = self._tx.fetch_all("SELECT status, COUNT(*) FROM website_messages GROUP BY status")
        return {str(row[0]): int(row[1]) for row in rows}
