"""Stage 22c (hardened): the Ukrainian operator console, end to end in PRODUCTION mode over fakes (PrimeClean content).

Cards are rendered at once with the authoritative original and a clear Ukrainian status. Translations are made only by
the separate ``operator-translate-tick`` in two durable steps: translate (then deterministic fidelity checks), then an
independent semantic verification; only a FAITHFUL verdict with every point confirmed is accepted and shown, labelled,
before the original. Until then the approval is refused by the action handler (whatever asked) while rejecting and the
originals stay available. Drafts, hashes, versions and the dispatched bytes never change; a decided card is never
reopened; a slow model never delays Telegram polling."""

import json
import sqlite3
import threading
from datetime import timedelta
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

import pytest

from app.core.enums import OutboundStatus, RefKind
from app.inbound.records import ref
from app.integrations.telegram.callbacks import Action, decode, encode
from app.llm.claim_check import draft_hash
from app.llm.errors import LLMError, LLMErrorCode
from app.persistence import Database, OperatorTranslation, TranslationStatus
from app.translation import TranslationState, TranslationWorker
from app.translation.fidelity import fidelity_problems
from app.translation.service import TranslationVerdict, verdict_problem
from tests.primeclean.builders import PC_NOW, SENDER, TOPICS, PrimeClean, asked, deployment, drafting_model, message_of, restate
from tests.telegram.fakes import ALICE_CHAT, BOB_CHAT, unavailable
from tests.translation.fakes import TRANSLATE, VERIFY, StubLLM, faithful_pairs, oracle, verdict

DA_SUBJECT = "Pris på kontorrengøring"
GROUP = -1001234567890
OBSERVER = 3003


def signed(text: str, closing: str) -> str:
    return f"{text}\n\n{closing}\n{SENDER.sender_name}\n{SENDER.company_name}"


DA_DRAFT = signed(TOPICS["price"]["reply"]["da"], "Med venlig hilsen,")
UK_DRAFT = signed(TOPICS["price"]["reply"]["uk"], "З повагою,")
FAITHFUL = faithful_pairs() | {DA_DRAFT: UK_DRAFT}


def uk(tmp_path: Path, *, group: bool = False, **extra: str) -> PrimeClean:
    if group:
        extra |= {"TELEGRAM_OPERATOR_GROUP_ID": str(GROUP),
                  "TELEGRAM_OPERATOR_CHAT_IDS": f"{ALICE_CHAT}=op-alice,{BOB_CHAT}=op-bob,{OBSERVER}=op-carol",
                  "OPERATOR_VIEW_ONLY_IDS": "op-carol"}
    return deployment(tmp_path, OPERATOR_LOCALE="uk", **extra)


def stub(pc: PrimeClean, translate: Any = None, verify: Any = None) -> StubLLM:
    """Replace the worker's model with a stand-in (the faithful translator and a verifier that knows the answer)."""
    llm = StubLLM(translate or (lambda text: FAITHFUL[text]), verify or oracle(FAITHFUL))
    worker = pc.c.app.services.translation_worker
    assert worker is not None
    worker._llm = llm  # noqa: SLF001
    return llm


def drafted(pc: PrimeClean, chat: int = ALICE_CHAT) -> tuple[dict[str, Any], Any]:
    result = pc.ask("price", "da", subject=DA_SUBJECT)
    assert result["final"]["reply_decision"] == "DRAFT_FOR_REVIEW", result["final"]
    pc.c.sync()
    [card] = [s for s in pc.c.telegram.sent if s.chat_id == chat and s.text.startswith("Чернетка відповіді")]
    return result, card


def rows(pc: PrimeClean) -> list[OperatorTranslation]:
    with sqlite3.connect(pc.c.db.path) as raw:
        found = raw.execute("SELECT data FROM operator_translations ORDER BY translation_id").fetchall()
    return [OperatorTranslation.model_validate_json(r[0]) for r in found]


def labels(buttons: Any) -> list[str]:
    return [text for row in buttons for text, _ in row]


def data_of(buttons: Any, label: str) -> str:
    [found] = [data for row in buttons for text, data in row if text == label]
    return found


def outbound_state(pc: PrimeClean, outbound_id: str) -> tuple[Any, ...]:
    with pc.c.db.transaction() as uow:
        o = uow.outbound.get(outbound_id)
    assert o is not None
    return o.subject, o.body_final, o.content_hash, o.version, o.status


def approvals(pc: PrimeClean, outbound_id: str) -> int:
    with pc.c.db.transaction() as uow:
        return sum(1 for e in uow.audit.list_for_subject(ref(RefKind.OUTBOUND_MESSAGE, outbound_id))
                   if e.event_type == "OPERATOR_APPROVE_DRAFT")


def verified(pc: PrimeClean) -> StubLLM:
    llm = stub(pc)
    run = pc.c.app.operator_translate_tick()
    assert run.completed == 2, run
    pc.c.sync()
    return llm


# ---- Cards at once; approval blocked until verified ----------------------------------------------------------------


def test_the_card_comes_at_once_with_the_original_and_no_approve_button(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    llm = stub(pc)
    _, card = drafted(pc)
    assert llm.calls == []  # operator-sync never calls a model
    assert "Переклад готується… Нижче — оригінал." in card.text
    assert message_of("price", "da") in card.text and TOPICS["price"]["reply"]["da"] in card.text
    assert "Схвалення заблоковано, доки переклад не перевірено: Переклад ще готується або перевіряється (TRANSLATION_PENDING)." \
        in card.text
    assert labels(card.buttons)[0] == "Відхилити" and "Схвалити оригінал" not in labels(card.buttons)


def test_translate_then_verify_then_the_card_shows_the_translation_first_and_allows_approval(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    result, card = drafted(pc)
    before = outbound_state(pc, result["draft"].outbound_id)
    llm = stub(pc)
    run = pc.c.app.operator_translate_tick()
    assert (run.completed, run.failed_final) == (2, 0) and (llm.count(TRANSLATE), llm.count(VERIFY)) == (2, 2)
    for row in rows(pc):
        assert row.status is TranslationStatus.COMPLETED and len(row.checks) == 11 and row.prompt_version == "1+2"
        assert row.verification is not None and row.verification.accepted and row.verification.verdict == "FAITHFUL"
        assert (row.translator_provider, row.verification.provider_name) == ("stub", "stub") and row.translator_output_hash
    synced = pc.c.sync()
    assert synced.cards_refreshed == 2 and len(llm.calls) == 4  # a refresh is a Telegram edit, never a model call
    [(_, message_id, text)] = [e for e in pc.c.telegram.edited if e[0] == ALICE_CHAT]
    assert message_id == card.message_id
    heading = "Клієнт написав — машинний переклад (перевірено автоматично; рішення ухвалюйте за оригіналом):"
    assert text.index(heading) < text.index(message_of("price", "uk")) < text.index("Оригінал клієнта") \
        < text.index(message_of("price", "da"))
    assert text.index("Машинний переклад чернетки") < text.index(TOPICS["price"]["reply"]["uk"]) \
        < text.index("Оригінал чернетки") < text.index(TOPICS["price"]["reply"]["da"])
    assert "Схвалення заблоковано" not in text
    assert labels(pc.c.telegram.edited_buttons[-1])[:2] == ["Схвалити оригінал", "Відхилити"]
    assert outbound_state(pc, result["draft"].outbound_id) == before


def test_the_real_provider_path_translates_and_verifies(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    translate = lambda data: {"translation": FAITHFUL[data["text"]]}  # noqa: E731
    pc.brain.script("TranslationOutput", translate, translate)
    pc.brain.script("TranslationVerdict", verdict(), verdict())
    assert pc.c.app.operator_translate_tick().completed == 2
    assert pc.brain.calls.count("TranslationOutput") == pc.brain.calls.count("TranslationVerdict") == 2


def test_approval_and_dispatch_carry_the_original_never_the_translation(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    result, _ = drafted(pc)
    verified(pc)
    pc.c.telegram.press(ALICE_CHAT, data_of(pc.c.telegram.edited_buttons[-1], "Схвалити оригінал"))
    assert pc.c.sync().outcomes == {"ACTION": 1}
    stored = result["draft"]
    assert pc.c.app.dispatch_tick().accepted == 1
    raw, _ = pc.c.gmail.sent_calls[-1]
    sent = message_from_bytes(raw, policy=policy.default)
    body = sent.get_content().replace("\r\n", "\n").removesuffix("\n")
    assert (str(sent["Subject"]), body) == (stored.subject, DA_DRAFT) and draft_hash(str(sent["Subject"]), body) == stored.content_hash
    after = outbound_state(pc, stored.outbound_id)
    assert after[2] == stored.content_hash and after[4] is OutboundStatus.SENT


@pytest.mark.parametrize("when", ["pending", "failed"])
def test_the_action_handler_refuses_approval_while_unverified_and_rejecting_still_works(tmp_path: Path, when: str) -> None:
    pc = uk(tmp_path)
    result, card = drafted(pc)
    outbound_id = result["draft"].outbound_id
    if when == "failed":
        stub(pc, verify=lambda original, translation: verdict("UNCERTAIN"))
        pc.c.app.operator_translate_tick()
    before = outbound_state(pc, outbound_id)
    # An approve press the card does not even offer (an old card, a forged callback) is refused by the handler.
    pc.c.telegram.press(ALICE_CHAT, encode(Action.APPROVE_DRAFT, outbound_id, before[3]), message_id=card.message_id)
    assert pc.c.sync().outcomes == {"TRANSLATION_UNVERIFIED": 1}
    code = "TRANSLATION_PENDING" if when == "pending" else "TRANSLATION_FAILED"
    assert pc.c.telegram.answers[-1][1] == "Переклад не перевірено"
    assert f"({code})" in pc.c.telegram.sent[-1].text and "відхилити можна вже зараз" in pc.c.telegram.sent[-1].text
    assert outbound_state(pc, outbound_id) == before and approvals(pc, outbound_id) == 0
    pc.c.telegram.press(ALICE_CHAT, data_of(card.buttons, "Відхилити"), message_id=card.message_id)
    assert pc.c.sync().outcomes == {"ACTION": 1}  # the reason picker: rejecting is never blocked
    pc.c.telegram.press(ALICE_CHAT, data_of(pc.c.telegram.sent[-1].buttons, "Неточна"))
    assert pc.c.sync().outcomes == {"ACTION": 1}
    assert outbound_state(pc, outbound_id)[4] is OutboundStatus.CANCELLED


def test_a_stale_approve_callback_stays_stale_after_the_translation_is_verified(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    result, card = drafted(pc)
    outbound_id = result["draft"].outbound_id
    verified(pc)
    pc.c.telegram.press(ALICE_CHAT, encode(Action.APPROVE_DRAFT, outbound_id, 99), message_id=card.message_id)
    assert pc.c.sync().outcomes == {"STALE": 1} and approvals(pc, outbound_id) == 0


def test_in_the_group_a_blocked_approval_is_a_popup_and_the_observer_still_decides_nothing(tmp_path: Path) -> None:
    pc = uk(tmp_path, group=True)
    result, card = drafted(pc, GROUP)
    outbound_id = result["draft"].outbound_id
    approve = encode(Action.APPROVE_DRAFT, outbound_id, 1)
    pc.c.telegram.press(GROUP, approve, user_id=ALICE_CHAT, chat_type="supergroup", message_id=card.message_id)
    pc.c.telegram.press(GROUP, approve, user_id=OBSERVER, chat_type="supergroup", message_id=card.message_id)
    edits = len(pc.c.telegram.edited)
    assert pc.c.sync().outcomes == {"TRANSLATION_UNVERIFIED": 1, "VIEW_ONLY": 1}
    assert pc.c.telegram.answers[-2][1].startswith("Схвалення заблоковано, доки переклад не перевірено")
    assert len(pc.c.telegram.edited) == edits and approvals(pc, outbound_id) == 0  # the shared card is left as it is


# ---- The independent semantic verification -------------------------------------------------------------------------


def wrong_but_plausible() -> list[tuple[str, str]]:
    """Translations of the wrong text that every deterministic check accepted before this hardening."""
    replies = [v["reply"] for v in TOPICS.values() if "reply" in v and "uk" in v["reply"]]
    pairs = []
    for language in ("en", "da", "ru"):
        group = [r for r in replies if language in r]
        pairs += [(a[language], b["uk"]) for a, b in zip(group, group[1:] + group[:1], strict=True)
                  if not fidelity_problems(a[language], b["uk"], "uk")]
    return pairs


def test_every_previously_accepted_wrong_translation_is_rejected_and_every_faithful_one_accepted() -> None:
    judge = oracle(FAITHFUL)
    wrong = wrong_but_plausible()
    assert len(wrong) >= 30  # the gap the deterministic checks left
    assert all(verdict_problem(TranslationVerdict.model_validate(judge(o, t))) == "SEMANTIC:NOT_FAITHFUL:MEANING" for o, t in wrong)
    faithful = faithful_pairs()
    assert len(faithful) >= 150
    assert all(verdict_problem(TranslationVerdict.model_validate(judge(o, t))) is None for o, t in faithful.items())


def test_a_wrong_but_plausible_translation_is_rejected_end_to_end_and_never_shown(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    wrong_reply = signed(TOPICS["services"]["reply"]["uk"], "З повагою,")
    assert not fidelity_problems(DA_DRAFT, wrong_reply, "uk")  # the deterministic checks alone would show it
    llm = stub(pc, translate=lambda text: wrong_reply if text == DA_DRAFT else FAITHFUL[text])
    run = pc.c.app.operator_translate_tick()
    assert (run.completed, run.failed_final) == (1, 1) and llm.count(VERIFY) == 2
    [failed] = [r for r in rows(pc) if r.status is TranslationStatus.FAILED_FINAL]
    assert failed.failure_code == "SEMANTIC:NOT_FAITHFUL:MEANING" and failed.translated_text is None
    assert failed.candidate_text == wrong_reply and failed.verification is not None and not failed.verification.accepted
    pc.c.sync()
    text = pc.c.telegram.edited[-1][2]
    assert TOPICS["services"]["reply"]["uk"] not in text and TOPICS["price"]["reply"]["da"] in text
    assert "Незалежна перевірка змісту не підтвердила переклад: переклад неточний, зміст (SEMANTIC:NOT_FAITHFUL:MEANING)" in text
    assert "Схвалити оригінал" not in labels(pc.c.telegram.edited_buttons[-1])


@pytest.mark.parametrize(("answer", "code"), [
    (verdict("UNCERTAIN"), "SEMANTIC:UNCERTAIN"),
    (verdict("NOT_FAITHFUL", unconfirmed=("negations_preserved",)), "SEMANTIC:NOT_FAITHFUL:NEGATIONS"),
    (verdict("FAITHFUL", unconfirmed=("nothing_omitted", "nothing_added")), "SEMANTIC:INCONSISTENT:OMISSIONS,ADDITIONS"),
    (verdict("FAITHFUL", unconfirmed=("prices_and_conditions_preserved",)), "SEMANTIC:INCONSISTENT:PRICES_AND_CONDITIONS"),
    (verdict("FAITHFUL", unconfirmed=("facts_preserved",)), "SEMANTIC:INCONSISTENT:FACTS"),
    (verdict("FAITHFUL", problems=("The VAT note is softened.",)), "SEMANTIC:PROBLEMS_REPORTED"),
])
def test_only_a_certain_faithful_verdict_with_every_point_confirmed_is_accepted(tmp_path: Path, answer: dict[str, Any],
                                                                                 code: str) -> None:
    assert verdict_problem(TranslationVerdict.model_validate(answer)) == code
    pc = uk(tmp_path)
    drafted(pc)
    stub(pc, verify=lambda original, translation: answer)
    assert pc.c.app.operator_translate_tick().failed_final == 2
    assert {r.failure_code for r in rows(pc)} == {code}
    assert all(r.verification is not None and r.verification.verdict == answer["verdict"] for r in rows(pc))


def test_the_verifier_compares_the_original_with_the_candidate_and_never_sees_the_translator_prompt(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    seen: list[tuple[str, str]] = []
    stub(pc, verify=lambda original, translation: (seen.append((original, translation)), verdict())[1])
    pc.c.app.operator_translate_tick()
    assert sorted(seen) == sorted([(message_of("price", "da"), message_of("price", "uk")), (DA_DRAFT, UK_DRAFT)])
    from app.llm.prompts import OPERATOR_TRANSLATION_VERIFIER_PROMPT_V1 as V, OPERATOR_TRANSLATOR_PROMPT_V1 as T
    assert V.prompt_id != T.prompt_id and V.task != T.task and "translate faithfully" not in V.instructions.casefold()
    assert "UNCERTAIN" in V.instructions and "omits nothing and adds nothing" in V.instructions


def test_a_fidelity_failure_never_reaches_the_verifier(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc, translate=lambda text: FAITHFUL[text] + " Знижка 50%.")
    assert pc.c.app.operator_translate_tick().failed_final == 2
    assert llm.count(VERIFY) == 0 and all(r.failure_code.startswith("FIDELITY:") for r in rows(pc))  # type: ignore[union-attr]


# ---- Provider failures, attempts, restart recovery, concurrency ------------------------------------------------------


def test_a_transient_translator_failure_retries_the_translation_later_never_in_a_loop(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    llm.errors[TRANSLATE].extend([LLMError(code=LLMErrorCode.TEMPORARY_PROVIDER_ERROR)] * 2)
    assert pc.c.app.operator_translate_tick().retry_scheduled == 2
    assert pc.c.app.operator_translate_tick().due == 0  # not due yet: no busy loop
    pc.c.world.clock.set(PC_NOW + timedelta(minutes=6))
    assert pc.c.app.operator_translate_tick().completed == 2 and llm.count(TRANSLATE) == 4


def test_a_transient_verifier_failure_retries_only_the_verification(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    llm.errors[VERIFY].extend([LLMError(code=LLMErrorCode.RATE_LIMITED)] * 2)
    assert pc.c.app.operator_translate_tick().retry_scheduled == 2
    assert all(r.status is TranslationStatus.RETRY_WAIT and r.candidate_text and r.failure_code == "VERIFIER:RATE_LIMITED"
               for r in rows(pc))
    pc.c.world.clock.set(PC_NOW + timedelta(minutes=6))
    assert pc.c.app.operator_translate_tick().completed == 2
    assert (llm.count(TRANSLATE), llm.count(VERIFY)) == (2, 4)  # the translation was not made again


def test_an_invalid_verifier_answer_rejects_the_translation(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    llm.errors[VERIFY].extend([LLMError(code=LLMErrorCode.SCHEMA_VALIDATION_FAILED)] * 2)
    assert pc.c.app.operator_translate_tick().failed_final == 2
    assert {r.failure_code for r in rows(pc)} == {"VERIFIER:SCHEMA_VALIDATION_FAILED"}


@pytest.mark.parametrize("step", [TRANSLATE, VERIFY])
def test_attempts_are_bounded_per_step_and_end_final(tmp_path: Path, step: str) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    llm.errors[step].extend([LLMError(code=LLMErrorCode.TIMEOUT)] * 20)
    at = PC_NOW
    for _ in range(6):
        pc.c.app.operator_translate_tick()
        at += timedelta(hours=7)
        pc.c.world.clock.set(at)
    assert all(r.status is TranslationStatus.FAILED_FINAL for r in rows(pc))
    assert llm.count(step) == 10 and pc.c.app.operator_translate_tick().due == 0  # 5 per translation, then never again


def test_a_crash_after_the_translation_resumes_with_the_verification_only(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    worker = pc.c.app.services.translation_worker
    assert worker is not None
    for row in rows(pc):
        assert worker._attempt(row.translation_id) == "verifying"  # noqa: SLF001 - then the process stopped
    assert all(r.status is TranslationStatus.VERIFYING and r.translated_text is None for r in rows(pc))
    assert pc.c.app.operator_translate_tick().completed == 2
    assert (llm.count(TRANSLATE), llm.count(VERIFY)) == (2, 2)


def test_an_interrupted_verification_is_claimed_again_after_its_lease(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    worker = pc.c.app.services.translation_worker
    assert worker is not None
    row = rows(pc)[0]
    assert worker._attempt(row.translation_id) == "verifying"  # noqa: SLF001
    assert worker._claim(row.translation_id) is not None  # noqa: SLF001 - claimed for verification, then a crash
    assert worker._claim(row.translation_id) is None  # noqa: SLF001 - leased: nobody else runs it
    pc.c.world.clock.set(PC_NOW + timedelta(minutes=11))
    assert pc.c.app.operator_translate_tick().completed == 2
    assert (llm.count(TRANSLATE), llm.count(VERIFY)) == (2, 2)
    assert [r.verify_attempts for r in rows(pc) if r.translation_id == row.translation_id] == [2]


def test_a_stale_claim_never_settles(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    stub(pc)
    worker = pc.c.app.services.translation_worker
    assert worker is not None
    row = rows(pc)[0]
    token, claimed = worker._claim(row.translation_id)  # noqa: SLF001
    pc.c.world.clock.set(PC_NOW + timedelta(minutes=11))
    assert worker._claim(row.translation_id) is not None  # noqa: SLF001 - another worker after the lease expired
    assert worker._settle(claimed, token, TranslationStatus.FAILED_FINAL, failure_code="X") == "not_claimed"  # noqa: SLF001


def test_two_workers_racing_make_one_translation_and_one_verification_per_text(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    base = pc.c.app.services.translation_worker
    assert base is not None
    barrier, results = threading.Barrier(2), []

    def one(worker_id: str) -> None:
        with Database(pc.c.db.path) as db:
            worker = TranslationWorker(db, pc.c.world.clock, llm, base._config, worker_id=worker_id)  # noqa: SLF001
            barrier.wait(timeout=30)
            results.append(worker.run(limit=10))
    threads = [threading.Thread(target=one, args=(f"w{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sum(r.completed for r in results) == 2 and (llm.count(TRANSLATE), llm.count(VERIFY)) == (2, 2)


def test_a_slow_model_call_never_delays_telegram_polling(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    _, card = drafted(pc)
    llm = stub(pc)
    llm.block[TRANSLATE] = release = threading.Event()
    base = pc.c.app.services.translation_worker
    assert base is not None
    done: list[Any] = []

    def translate_tick() -> None:  # the separate operator-translate-tick process
        with Database(pc.c.db.path) as db:
            done.append(TranslationWorker(db, pc.c.world.clock, llm, base._config, worker_id="tr").run(limit=10))  # noqa: SLF001
    worker = threading.Thread(target=translate_tick)
    worker.start()
    try:
        assert llm.entered.wait(timeout=30)  # the model call is in flight (and would take long)
        pc.c.telegram.press(ALICE_CHAT, data_of(card.buttons, "Відхилити"), message_id=card.message_id)
        pc.c.telegram.text(ALICE_CHAT, "/queue")
        synced = pc.c.sync()  # polling, presses and commands meanwhile: none of them waits
        assert synced.outcomes == {"ACTION": 1, "COMMAND": 1} and not done
    finally:
        release.set()
        worker.join(timeout=60)
    assert done and done[0].completed == 2


def test_service_tick_never_runs_translations(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    pc.c.app.service_tick()
    assert llm.calls == [] and all(r.status is TranslationStatus.PENDING for r in rows(pc))


# ---- Cache and sources ----------------------------------------------------------------------------------------------


def test_a_verified_translation_is_reused_without_another_model_call(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = verified(pc)
    store = pc.c.app.services.translation_store
    assert store is not None
    view = store.request("EMAIL_MESSAGE", "another-message", message_of("price", "da"), "da")
    assert view.state is TranslationState.READY and view.text == message_of("price", "uk")
    assert len(rows(pc)) == 2 and len(llm.calls) == 4
    assert pc.c.app.operator_translate_tick().due == 0
    assert store.request("EMAIL_MESSAGE", "x", "Hvad koster det?", "uk").state is TranslationState.NOT_NEEDED


def test_a_changed_or_missing_source_is_never_translated(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    result, _ = drafted(pc)
    store = pc.c.app.services.translation_store
    assert store is not None
    store.request("OUTBOUND_MESSAGE", result["draft"].outbound_id, "Noget helt andet end udkastet.", "da")
    store.request("EMAIL_MESSAGE", "no-such-message", "Hvad koster det?", "da")
    llm = stub(pc)
    pc.c.app.operator_translate_tick()
    codes = {r.failure_code for r in rows(pc) if r.status is TranslationStatus.FAILED_FINAL}
    assert codes == {"SOURCE_CHANGED", "SOURCE_UNAVAILABLE"} and llm.count(TRANSLATE) == 2  # none for either


# ---- Decided cards are never reopened -------------------------------------------------------------------------------


def test_a_decided_card_is_never_refreshed(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    _, card = drafted(pc)
    pc.c.telegram.press(ALICE_CHAT, data_of(card.buttons, "Відхилити"), message_id=card.message_id)
    pc.c.sync()
    pc.c.telegram.press(ALICE_CHAT, data_of(pc.c.telegram.sent[-1].buttons, "Неточна"), message_id=card.message_id)
    assert pc.c.sync().outcomes == {"ACTION": 1}
    edits = len([e for e in pc.c.telegram.edited if e[0] == ALICE_CHAT])
    stub(pc)
    pc.c.app.operator_translate_tick()
    pc.c.sync()
    assert len([e for e in pc.c.telegram.edited if e[0] == ALICE_CHAT]) == edits


def test_a_refresh_that_races_a_decision_writes_the_decided_text_back(tmp_path: Path) -> None:
    pc = uk(tmp_path, group=True)
    _, card = drafted(pc, GROUP)
    stub(pc)
    pc.c.app.operator_translate_tick()
    console = pc.c.app.services.operator_channel.console
    api = pc.c.telegram
    original_edit = api.edit_message_text
    decided = "ВІДХИЛЕНО — оператор op-alice\nЧернетку відхилено."

    def racing_edit(chat_id: int, message_id: int, text: str, *, buttons: Any = ()) -> None:
        original_edit(chat_id, message_id, text, buttons=buttons)
        if buttons:  # the refresh's edit landed; a decision closes the card right after it
            console._mark_closed(chat_id, message_id, decided)  # noqa: SLF001
    api.edit_message_text = racing_edit  # type: ignore[method-assign]
    assert console.refresh(10) == 1
    assert api.edited[-1] == (GROUP, card.message_id, decided) and api.edited_buttons[-1] == ()


def test_a_failed_card_edit_is_repeated_on_the_next_pass(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    stub(pc)
    pc.c.app.operator_translate_tick()
    pc.c.telegram.fail_once["edit_message_text"] = [unavailable(), unavailable()]
    assert pc.c.sync().cards_refreshed == 0
    assert pc.c.sync().cards_refreshed == 2
    assert pc.c.sync().cards_refreshed == 0


def test_a_picker_on_the_card_is_never_replaced_by_a_refresh_and_back_shows_the_fresh_card(tmp_path: Path) -> None:
    pc = uk(tmp_path, group=True)
    _, card = drafted(pc, GROUP)
    pc.c.telegram.press(GROUP, data_of(card.buttons, "Відхилити"), user_id=ALICE_CHAT, chat_type="supergroup",
                        message_id=card.message_id)
    pc.c.sync()
    assert pc.c.telegram.edited[-1][2] == "Чому чернетку відхилено?"
    stub(pc)
    pc.c.app.operator_translate_tick()
    edits = len(pc.c.telegram.edited)
    assert pc.c.sync().cards_refreshed == 0 and len(pc.c.telegram.edited) == edits
    pc.c.telegram.press(GROUP, data_of(pc.c.telegram.edited_buttons[-1], "Назад"), user_id=ALICE_CHAT, chat_type="supergroup",
                        message_id=card.message_id)
    pc.c.sync()
    assert message_of("price", "uk") in pc.c.telegram.edited[-1][2]
    assert "Схвалити оригінал" in labels(pc.c.telegram.edited_buttons[-1]) and pc.c.sync().cards_refreshed == 0


def test_a_card_whose_item_changed_elsewhere_is_never_refreshed(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    [bob_card] = [s for s in pc.c.telegram.sent if s.chat_id == BOB_CHAT and s.text.startswith("Чернетка відповіді")]
    pc.c.telegram.press(BOB_CHAT, data_of(bob_card.buttons, "Відхилити"), message_id=bob_card.message_id)
    pc.c.sync()
    pc.c.telegram.press(BOB_CHAT, data_of(pc.c.telegram.sent[-1].buttons, "Неточна"))
    first = pc.c.sync()
    assert first.outcomes == {"ACTION": 1} and first.cards_refreshed == 0
    stub(pc)
    pc.c.app.operator_translate_tick()
    assert pc.c.sync().cards_refreshed == 0
    assert [e for e in pc.c.telegram.edited if e[0] == ALICE_CHAT] == []


# ---- Full texts: only in the configured group --------------------------------------------------------------------


def long_customer_text() -> str:
    return message_of("price", "da") + "\n" + " ".join(["Vi har mange spørgsmål om rengøringen af vores kontor."] * 40)


def deliver_long(pc: PrimeClean) -> None:
    from tests.gmail.fakes import customer_email
    pc.brain.script("IntentClassificationProposal", asked("price", "da"))
    pc.brain.script("KnowledgeQuestions", restate)
    pc.brain.script("ReplyDraftProposal", drafting_model("price"))
    pc.c.gmail.deliver(customer_email(sender="long@prospect.example", body=long_customer_text(), message_id="<long@prospect.example>",
                                      subject=DA_SUBJECT))
    pc.c.app.email_sync()
    pc.c.sync()


def test_in_private_mode_no_full_text_is_ever_sent(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    deliver_long(pc)
    card = pc.c.telegram.sent[-1]
    assert "[…truncated]" in card.text and not [label for label in labels(card.buttons) if label.startswith("Повн")]
    sent = len(pc.c.telegram.sent)
    outbound_id = decode(data_of(card.buttons, "Відхилити")).target  # type: ignore[union-attr]
    pc.c.telegram.press(ALICE_CHAT, encode(Action.SHOW_FULL, outbound_id, 0, 0))  # a forged press
    assert pc.c.sync().outcomes == {"FULL_TEXT_NOT_PERMITTED": 1} and len(pc.c.telegram.sent) == sent
    assert pc.c.telegram.answers[-1][1] == "Тут це не дозволено."


def test_in_the_group_operators_and_the_observer_may_read_the_full_original(tmp_path: Path) -> None:
    pc = uk(tmp_path, group=True)
    deliver_long(pc)
    card = pc.c.telegram.sent[-1]
    assert card.chat_id == GROUP and len(card.text) <= 4096
    full = data_of(card.buttons, "Повний оригінал листа")
    assert decode(full).action is Action.SHOW_FULL and len(full.encode()) <= 64  # type: ignore[union-attr]
    pc.c.telegram.press(GROUP, full, user_id=OBSERVER, chat_type="supergroup", message_id=card.message_id)
    assert pc.c.sync().outcomes == {"FULL_TEXT": 1}
    parts = [s for s in pc.c.telegram.sent if s.text.startswith("Повний оригінал листа клієнта")]
    assert [p.chat_id for p in parts] == [GROUP] and long_customer_text().strip() in parts[0].text
    pc.c.telegram.press(GROUP, full, user_id=9999, chat_type="supergroup", message_id=card.message_id)
    assert pc.c.sync().outcomes == {"UNAUTHORIZED": 1}


def test_a_full_translation_is_offered_only_when_verified(tmp_path: Path) -> None:
    pc = uk(tmp_path, group=True)
    result, _ = drafted(pc, GROUP)
    target = result["draft"].outbound_id
    pc.c.telegram.press(GROUP, encode(Action.SHOW_FULL, target, 1, 1), user_id=ALICE_CHAT, chat_type="supergroup")
    assert pc.c.sync().outcomes == {"FULL_TEXT_UNAVAILABLE": 1} and pc.c.telegram.answers[-1][1] == "Переклад недоступний"
    stub(pc)
    pc.c.app.operator_translate_tick()
    pc.c.telegram.press(GROUP, encode(Action.SHOW_FULL, target, 1, 1), user_id=ALICE_CHAT, chat_type="supergroup")
    assert pc.c.sync().outcomes == {"FULL_TEXT": 1}
    assert UK_DRAFT in pc.c.telegram.sent[-1].text and pc.c.telegram.sent[-1].chat_id == GROUP


# ---- Follow-ups, escalations, commands --------------------------------------------------------------------------


def test_a_follow_up_shows_the_approved_ukrainian_template_and_may_be_approved_without_a_draft_translation(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = verified(pc)
    pc.c.telegram.press(ALICE_CHAT, data_of(pc.c.telegram.edited_buttons[-1], "Схвалити оригінал"))
    pc.c.sync()
    assert pc.c.app.dispatch_tick().accepted == 1
    pc.c.world.clock.set(PC_NOW + timedelta(days=3, hours=1))
    assert pc.c.app.follow_up_tick().drafted == 1
    pc.c.sync()
    follow = pc.c.telegram.sent[-1]
    from app.conversation.drafts import FOLLOW_UP_BODIES
    assert "Затверджений український шаблон (не машинний переклад):" in follow.text
    assert FOLLOW_UP_BODIES["uk"] in follow.text and FOLLOW_UP_BODIES["da"] in follow.text
    assert labels(follow.buttons)[0] == "Схвалити оригінал" and len(llm.calls) == 4  # the customer's message is verified
    pc.c.telegram.press(ALICE_CHAT, data_of(follow.buttons, "Схвалити оригінал"))
    assert pc.c.sync().outcomes == {"ACTION": 1}


def test_an_escalation_card_names_its_reasons_and_detail_in_ukrainian_with_codes(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    from tests.inbound.builders import classification
    from app.core.enums import LeadIntent
    from tests.gmail.fakes import customer_email
    pc.brain.script("IntentClassificationProposal",
                    json.loads(classification(LeadIntent.PRICING_REQUEST, "Ok").text) | {"detected_language": "en"})
    pc.c.gmail.deliver(customer_email(sender="short@prospect.example", body="Ok", message_id="<short@prospect.example>"))
    pc.c.app.email_sync()
    pc.c.sync()
    card = pc.c.telegram.sent[-1]
    assert card.text.startswith("Ескалація на перевірку")
    assert "Причини: Мову клієнта не визначено (LANGUAGE_UNCERTAIN)" in card.text
    assert "Деталі: Текст клієнта не підтверджує мову — Мову не вдалося визначити (CUSTOMER_TEXT:LANGUAGE_UNDETERMINED)" in card.text
    assert labels(card.buttons)[:3] == ["Закрити: без дій", "Закрити: я відповів", "Взяти ліда на себе"]


@pytest.mark.parametrize("command", ["/help", "/queue", "/status", "/start"])
def test_commands_answer_in_ukrainian(tmp_path: Path, command: str) -> None:
    pc = uk(tmp_path)
    pc.c.telegram.text(ALICE_CHAT, command)
    pc.c.sync()
    text = pc.c.telegram.sent[-1].text
    expected = {"/help": "Команди:", "/queue": "Зараз нічого не потребує вашої уваги.", "/status": "Система: ",
                "/start": "Ви маєте доступ як оператор."}[command]
    assert text.startswith(expected)


def test_an_abandoned_last_verification_attempt_ends_final_and_is_never_run_again(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc)
    worker = pc.c.app.services.translation_worker
    assert worker is not None
    row = rows(pc)[0]
    assert worker._attempt(row.translation_id) == "verifying"  # noqa: SLF001
    at = PC_NOW
    for _ in range(5):  # every verification attempt is claimed and then abandoned (a crash mid-call)
        assert worker._claim(row.translation_id) is not None  # noqa: SLF001
        at += timedelta(minutes=11)
        pc.c.world.clock.set(at)
    assert worker._claim(row.translation_id) is None  # noqa: SLF001
    [final] = [r for r in rows(pc) if r.translation_id == row.translation_id]
    assert final.status is TranslationStatus.FAILED_FINAL and final.failure_code == "VERIFIER:LEASE_EXPIRED"
    assert llm.count(VERIFY) == 0 and final.translated_text is None


def test_a_source_that_changed_before_the_verification_is_never_verified(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    result, _ = drafted(pc)
    llm = stub(pc)
    worker = pc.c.app.services.translation_worker
    assert worker is not None
    [row] = [r for r in rows(pc) if r.source_kind == "EMAIL_MESSAGE"]
    assert worker._attempt(row.translation_id) == "verifying"  # noqa: SLF001
    with sqlite3.connect(pc.c.db.path) as raw:  # the stored text no longer is what was translated
        raw.execute("UPDATE email_messages SET data = json_set(data, '$.body_text', 'Noget andet.') WHERE message_id = ?",
                    (row.source_id,))
    assert worker._attempt(row.translation_id) == "failed_final"  # noqa: SLF001
    [final] = [r for r in rows(pc) if r.translation_id == row.translation_id]
    assert final.failure_code == "SOURCE_CHANGED" and final.translated_text is None and llm.count(VERIFY) == 0
    del result


# ---- Hybrid validation (Stage 22d): findings go to the verifier, which must resolve each one ----------------------


def reworded(text: str) -> str:
    """The faithful translation, with the closing sentence of the draft reworded so that a condition marker differs
    (the meaning is the same: an advisory finding, not a hard problem)."""
    return FAITHFUL[text].replace("Ми із задоволенням", "Ми без жодних проблем і із задоволенням") if text == DA_DRAFT \
        else FAITHFUL[text]


def test_an_advisory_finding_reaches_the_verifier_and_a_resolved_one_is_accepted(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc, translate=reworded, verify=lambda original, translation: verdict())
    run = pc.c.app.operator_translate_tick()
    assert run.completed == 2 and llm.count(VERIFY) == 2
    [with_findings] = [r for r in rows(pc) if r.findings]
    assert [f.code for f in with_findings.findings] == ["NEGATIONS", "CONDITIONS"]
    given = [points for points in llm.points if points]  # only the reworded draft had something to check
    assert len(given) == 1 and [(x["id"], x["check"]) for x in given[0]] == [("F1", "NEGATIONS"), ("F2", "CONDITIONS")]
    assert with_findings.verification is not None and [r.finding_id for r in with_findings.verification.finding_resolutions] \
        == ["F1", "F2"]


@pytest.mark.parametrize(("resolutions", "code"), [
    ([], "SEMANTIC:UNRESOLVED_FINDING:F1,F2"),
    ([{"finding_id": "F1", "preserved": True}, {"finding_id": "F2", "preserved": False}],
     "SEMANTIC:FINDING_NOT_PRESERVED:F2(CONDITIONS)"),
])
def test_an_unresolved_or_refused_finding_rejects_and_approval_stays_blocked(tmp_path: Path, resolutions: list[Any],
                                                                             code: str) -> None:
    pc = uk(tmp_path)
    result, card = drafted(pc)
    stub(pc, translate=reworded,
         verify=lambda original, translation: verdict(resolutions=resolutions) if original == DA_DRAFT else verdict())
    pc.c.app.operator_translate_tick()
    [failed] = [r for r in rows(pc) if r.status is TranslationStatus.FAILED_FINAL]
    assert failed.failure_code == code and failed.translated_text is None
    outbound_id = result["draft"].outbound_id
    pc.c.telegram.press(ALICE_CHAT, encode(Action.APPROVE_DRAFT, outbound_id, 1), message_id=card.message_id)
    assert pc.c.sync().outcomes == {"TRANSLATION_UNVERIFIED": 1} and approvals(pc, outbound_id) == 0


def test_a_hard_problem_never_reaches_the_verifier_even_with_findings(tmp_path: Path) -> None:
    pc = uk(tmp_path)
    drafted(pc)
    llm = stub(pc, translate=lambda text: reworded(text).replace("З повагою", "З повагою, 15 DKK") if text == DA_DRAFT
               else FAITHFUL[text])
    pc.c.app.operator_translate_tick()
    [failed] = [r for r in rows(pc) if r.status is TranslationStatus.FAILED_FINAL]
    assert failed.failure_code.startswith("FIDELITY:NUMBERS") and llm.count(VERIFY) == 1  # type: ignore[union-attr]
