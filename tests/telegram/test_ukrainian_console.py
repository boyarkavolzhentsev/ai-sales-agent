"""Stage 22c: the operator language. English stays the default and unchanged; Ukrainian covers every operator-facing
text, keeps technical codes in brackets, keeps callback data compatible, and keeps every permission, first-decision-wins
and idempotency rule. The schema moves to v15 without touching existing rows."""

import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.enums import Channel, EscalationReason, EscalationResolution, LeadStage, LeadStatus, LostReason, OutboundKind
from app.integrations.telegram.callbacks import Action, decode, encode
from app.integrations.telegram.i18n import EN, EN_ACTIONS, UK, UK_ACTIONS, UK_CODES, Texts
from app.llm.errors import LLMErrorCode
from app.operator import RejectReason
from app.operator.models import BlockCode
from app.orchestration import ExecutionAction
from app.orchestration.models import ExecutionBlocker
from app.persistence import Database, FrozenClock, OperatorNotification
from app.persistence.migrations import MIGRATIONS, apply_migrations, current_version
from app.runtime import ConfigError, load_config
from app.translation.fidelity import CHECKS
from tests.runtime.builders import env
from tests.telegram.builders import console, telegram_values
from tests.telegram.test_group_mode import GROUP, GROUP_MODE, button, card_in_group, popup, press
from tests.telegram.fakes import ALICE_CHAT, BOB_CHAT
from tests.telegram.test_view_only import CAROL, three

APP = Path(__file__).resolve().parents[2] / "app"


# ---- The catalog -------------------------------------------------------------------------------------------------


def test_both_languages_have_exactly_the_same_messages_and_placeholders() -> None:
    assert EN.keys() == UK.keys()
    for key in EN:
        assert set(re.findall(r"{(\w+)}", EN[key])) == set(re.findall(r"{(\w+)}", UK[key])), key


@pytest.mark.parametrize("enum", [LeadStage, LeadStatus, EscalationReason, EscalationResolution, OutboundKind, Channel,
                                  LostReason, RejectReason, ExecutionBlocker, BlockCode, LLMErrorCode])
def test_every_code_an_operator_can_see_has_a_ukrainian_name(enum: type) -> None:
    assert [m.value for m in enum if m.value not in UK_CODES] == []


def test_every_card_title_and_every_plan_reason_has_a_ukrainian_name() -> None:
    assert [a.value for a in ExecutionAction if a.value not in UK_ACTIONS] == []
    planner = (APP / "orchestration" / "planner.py").read_text(encoding="utf-8")
    heads = set(re.findall(r'reasons=\((?:f?)"([A-Z_]+)[:"]', planner))
    assert heads and sorted(h for h in heads if h not in UK_CODES) == []
    assert [c for c in CHECKS if c not in UK_CODES] == []


def test_ukrainian_codes_keep_the_technical_code_in_brackets() -> None:
    t = Texts("uk")
    assert t.code("LANGUAGE_UNCERTAIN") == "Мову клієнта не визначено (LANGUAGE_UNCERTAIN)"
    assert t.code("DRAFT_PENDING_REVIEW:REPLY") == "Чернетка очікує перевірки (DRAFT_PENDING_REVIEW:REPLY)"
    assert t.code("SOMETHING_NEW") == "SOMETHING_NEW"  # an unknown code is shown as it is, never guessed
    assert t.translation_failure("FIDELITY:NUMBERS,NEGATIONS") == \
        "Перевірку точності перекладу не пройдено: числа, заперечення (FIDELITY:NUMBERS,NEGATIONS)"
    assert t.detail("classifier proposed X from Y") == "classifier proposed X from Y"  # free text stays as it is


def test_english_is_exactly_as_before() -> None:
    t = Texts()
    assert t.code("LANGUAGE_UNCERTAIN") == "LANGUAGE_UNCERTAIN" and t.choice("WRONG_TONE") == "Wrong Tone"
    assert t.action("REVIEW_REPLY_DRAFT") == "Reply draft to review" and t.action("NO_ACTION") == "No Action"
    assert EN_ACTIONS["MARK_WON"] == "Accepted proposal: mark the lead WON?" and not t.translating


def test_the_console_has_no_operator_facing_literal_left() -> None:
    """Every Reply, popup, button and message text comes from the catalog (customer text excepted)."""
    source = (APP / "integrations" / "telegram" / "console.py").read_text(encoding="utf-8")
    literals = re.findall(r'(?:Reply|_ack|_send|_edit|_close)\(\s*(?:[\w.]+,\s*)*f?"([A-Z][a-z][^"]+)"', source)
    assert literals == []


# ---- Configuration -----------------------------------------------------------------------------------------------


def test_the_operator_language_defaults_to_english_and_accepts_ukrainian(tmp_path: Path) -> None:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    assert load_config(env(tmp_path / "a.sqlite3"), now=now).languages.operator_locale == "en"
    assert load_config(env(tmp_path / "a.sqlite3", OPERATOR_LOCALE="UK"), now=now).languages.operator_locale == "uk"
    with pytest.raises(ConfigError) as caught:
        load_config(env(tmp_path / "a.sqlite3", OPERATOR_LOCALE="de"), now=now)
    assert any("SALES_AGENT_OPERATOR_LOCALE" in problem for problem in caught.value.problems)


def test_an_english_deployment_requests_no_translation_and_shows_no_new_buttons(tmp_path: Path) -> None:
    c, (outbound_id, card) = None, (None, None)
    c = console(tmp_path, **GROUP_MODE)
    outbound_id, card = card_in_group(c)
    assert c.app.services.translation_store is None and c.app.services.translation_worker is None
    assert [label for row in card.buttons for label, _ in row] == ["Approve", "Reject", "Lost…", "Do not contact…"]
    with sqlite3.connect(c.db.path) as raw:
        assert raw.execute("SELECT COUNT(*) FROM operator_translations").fetchone() == (0,)
    assert c.app.operator_translate_tick().reason == "OPERATOR_LANGUAGE_ENGLISH"


# ---- Callbacks, permissions and first decision wins ----------------------------------------------------------------


def test_the_new_button_fits_telegram_and_every_old_callback_still_decodes() -> None:
    data = encode(Action.SHOW_FULL, "ob_" + "f" * 40, 2, 1)
    assert len(data.encode()) <= 64 and decode(data) == decode(data) and decode(data).argument == 1  # type: ignore[union-attr]
    for old in ("a|ob_1|3", "rr|ob_1|3|2", "cf|0123456789abcdef", "bk|ld_1|0", "lr|ld_1|2|0"):
        assert decode(old) is not None


def test_the_observer_may_read_the_full_original_but_still_decides_nothing(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id = __import__("tests.telegram.test_review", fromlist=["drafted"]).drafted(c)
    c.sync()
    [card] = c.telegram.sent
    c.telegram.press(GROUP, encode(Action.SHOW_FULL, outbound_id, 1, 0), user_id=CAROL, chat_type="supergroup",
                     message_id=card.message_id)
    c.telegram.press(GROUP, encode(Action.APPROVE_DRAFT, outbound_id, 1), user_id=CAROL, chat_type="supergroup",
                     message_id=card.message_id)
    assert c.sync().outcomes == {"FULL_TEXT": 1, "VIEW_ONLY": 1}
    assert c.telegram.sent[-1].text.startswith("Full draft (exactly this text is sent)")
    with c.db.transaction() as uow:
        assert uow.outbound.get(outbound_id).version == 1  # type: ignore[union-attr]


def test_an_unauthorized_member_cannot_read_the_full_text(tmp_path: Path) -> None:
    c = three(tmp_path)
    outbound_id = __import__("tests.telegram.test_review", fromlist=["drafted"]).drafted(c)
    c.sync()
    sent = len(c.telegram.sent)
    c.telegram.press(GROUP, encode(Action.SHOW_FULL, outbound_id, 1, 0), user_id=9999, chat_type="supergroup")
    assert c.sync().outcomes == {"UNAUTHORIZED": 1} and len(c.telegram.sent) == sent


def test_in_ukrainian_the_first_decision_wins_and_the_second_operator_is_told_who_decided(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.translation.service as service
    from tests.translation.fakes import StubLLM
    c = console(tmp_path, OPERATOR_LOCALE="uk", **GROUP_MODE)
    _, card = card_in_group(c)
    assert card.text.startswith("Чернетка кампанії на перевірку") and "Схвалити оригінал" not in str(card.buttons)
    # The campaign touch's translation becomes verified (the deterministic checks are not what this test is about).
    c.app.services.translation_worker._llm = StubLLM(translate=lambda text: "Добрий день! Ми пропонуємо прибирання офісів.")  # noqa: SLF001
    monkeypatch.setattr(service, "fidelity_problems", lambda *_: ())
    assert c.app.operator_translate_tick().completed == 1
    c.sync()
    approve = button(c.telegram.edited_buttons[-1], "Схвалити оригінал")
    c.telegram.press(GROUP, approve, user_id=ALICE_CHAT, chat_type="supergroup", message_id=card.message_id)
    second = c.telegram.press(GROUP, approve, user_id=BOB_CHAT, chat_type="supergroup", message_id=card.message_id)
    outcomes = c.sync().outcomes
    assert outcomes == {"ACTION": 1, "ALREADY_DECIDED": 1}
    assert popup(c, second) == "Уже схвалено: op-alice."
    chat, message_id, text = c.telegram.edited[-1]
    assert (chat, message_id) == (GROUP, card.message_id) and text.startswith("СХВАЛЕНО — оператор op-alice")
    with c.db.transaction() as uow:
        stored = uow.operator_channel.find_card("telegram", GROUP, card.message_id)
    assert stored is not None and stored.closed_at is not None and stored.closed_text == text


# ---- Schema v15 ------------------------------------------------------------------------------------------------------


def test_a_v14_database_upgrades_to_v15_keeping_every_card_record(tmp_path: Path) -> None:
    path = tmp_path / "v14.sqlite3"
    now = datetime(2026, 12, 24, tzinfo=UTC)
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA foreign_keys = ON")
    assert apply_migrations(connection, FrozenClock(now), MIGRATIONS[:14]) == 14
    card = OperatorNotification(notification_id="tn_1", provider="telegram", bot_id="1", chat_id=5, subject_id="ld_1",
                                action="REVIEW_REPLY_DRAFT", plan_fingerprint="fp", status="SENT", claim_token="nc_1",
                                claimed_by="w", provider_message_id=7, created_at=now, updated_at=now)
    legacy = card.model_dump_json(exclude={"rendered_hash", "closed_at", "closed_text"})
    connection.execute("INSERT INTO operator_notifications (notification_id, provider, chat_id, status, updated_at, version, data) "
                       "VALUES ('tn_1', 'telegram', 5, 'SENT', ?, 1, ?)", (now.isoformat(), legacy))
    connection.close()
    with Database(path) as db:
        assert db.initialize_schema(FrozenClock(now)) == 15 == db.initialize_schema(FrozenClock(now))  # repeatable
        with db.transaction() as uow:
            found = uow.operator_channel.find_card("telegram", 5, 7)
            assert found is not None and found.closed_at is None and found.rendered_hash is None
            assert uow.translations.counts() == {}
    assert current_version(sqlite3.connect(path)) == 15


def test_a_service_tick_never_runs_the_translation_worker(tmp_path: Path) -> None:
    c = console(tmp_path, OPERATOR_LOCALE="uk", **GROUP_MODE)
    called: list[str] = []
    c.app.operator_translate_tick = lambda *a, **k: called.append("translate")  # type: ignore[method-assign]
    c.app.service_tick()
    assert called == []  # its own process: a slow model never delays polling
