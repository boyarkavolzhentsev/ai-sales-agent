"""Stage 22b: customer-language replies in Ukrainian, Russian, Danish and English, end to end in PRODUCTION mode over
fakes. The reply is drafted in the customer's language and signed by the application with the closing line of that
language, followed by the configured sender and company names unchanged; the subject stays "Re: " plus the customer's
own subject; the claim check, the language check (on the final signed text), the operator card, the approval re-check
and the Gmail send all carry exactly the stored text. A language that is not configured, or a detected language the
customer's own text contradicts, goes to an operator (LANGUAGE_UNCERTAIN) before any restatement, retrieval or drafting."""

import json
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

import pytest

from app.core.enums import LeadIntent, OutboundStatus, RefKind
from app.inbound.records import ref
from app.llm import customer_language_problem, reply_language_problem
from app.llm.claim_check import draft_hash
from app.llm.composer import CLOSING_LINES, closing_line, sign_off, sign_reply
from app.llm.language import own_text
from app.llm.prompts import REPLY_COMPOSER_PROMPT_V1
from app.orchestration import ExecutionAction as A
from tests.gmail.fakes import customer_email
from tests.inbound.builders import classification
from tests.llm_providers.fakes import prompts, sections
from tests.primeclean.builders import LANGUAGES, SENDER, TOPICS, PrimeClean, asked, deployment, drafting_model, message_of, restate
from tests.telegram.fakes import ALICE_CHAT

SUBJECTS = {"en": "Office cleaning price", "uk": "Ціна прибирання офісу", "ru": "Цена уборки офиса", "da": "Pris på kontorrengøring"}
APPROVED_CLOSINGS = {"en": "Best regards,", "da": "Med venlig hilsen,", "uk": "З повагою,", "ru": "С уважением,"}
# Customer texts written for the contradiction checks (each clearly in its own language).
TEXTS = {
    "en": "Hello, how much does the cleaning of our office cost? We would like to get a quote, please.",
    "uk": "Добрий день! Скільки коштує прибирання нашого офісу? Ми хотіли б отримати пропозицію.",
    "ru": "Здравствуйте! Сколько стоит уборка нашего офиса? Мы хотели бы получить предложение.",
    "da": "Hej, hvad koster rengøring af vores kontor? Vi vil gerne have et tilbud, tak.",
}


@pytest.fixture
def pc(tmp_path: Path) -> PrimeClean:
    return deployment(tmp_path)


def posts_for(pc: PrimeClean, schema: str) -> list[Any]:
    return [p for p in pc.brain.session.posts if schema in prompts(p)[0]]


def escalation(pc: PrimeClean, result: dict[str, Any]) -> dict[str, Any]:
    assert result["final"]["reply_decision"] == "ESCALATE" and result["draft"] is None, result["final"]
    with pc.c.db.transaction() as uow:
        [event] = [e.after for e in uow.audit.list_for_subject(ref(RefKind.EMAIL_MESSAGE, result["message_id"]))
                   if e.event_type == "ESCALATION_CREATED"]
    assert event is not None
    return event


# ---- The sign-off ------------------------------------------------------------------------------------------------


def test_the_closing_lines_are_exactly_the_approved_ones() -> None:
    assert CLOSING_LINES == APPROVED_CLOSINGS


@pytest.mark.parametrize(("locale", "expected"), [("uk-UA", "З повагою,"), ("DA", "Med venlig hilsen,"), ("ru-RU", "С уважением,"),
                                                  ("en-GB", "Best regards,"), ("de", "Best regards,"), ("pl", "Best regards,")])
def test_a_region_tag_uses_its_language_and_any_other_language_gets_english(locale: str, expected: str) -> None:
    assert closing_line(locale) == expected


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_sign_off_keeps_the_configured_sender_and_company_and_is_added_once(language: str) -> None:
    footer = sign_off(SENDER, language)
    assert footer == f"{APPROVED_CLOSINGS[language]}\n{SENDER.sender_name}\n{SENDER.company_name}"
    once = sign_reply("Text.", SENDER, language)
    assert once == f"Text.\n\n{footer}" and sign_reply(once, SENDER, language) == once


def test_a_footer_in_another_language_does_not_stand_in_for_the_right_one() -> None:
    english = sign_reply("Текст.", SENDER, "en")
    assert sign_reply(english, SENDER, "uk").endswith(f"\n\n{sign_off(SENDER, 'uk')}")


def test_the_composer_is_told_to_greet_and_write_in_the_reply_language_and_never_to_sign() -> None:
    text = REPLY_COMPOSER_PROMPT_V1.instructions
    assert REPLY_COMPOSER_PROMPT_V1.version == "4"
    assert "greeting in" in text and "reply_language" in text and "Do not write a closing line, signature" in text
    assert "Best regards" not in text  # the closing line is the application's, in the reply language


# ---- Every language end to end -----------------------------------------------------------------------------------


def ask(pc: PrimeClean, language: str) -> dict[str, Any]:
    result = pc.ask("price", language, subject=SUBJECTS[language])
    assert result["final"]["reply_decision"] == "DRAFT_FOR_REVIEW", result["final"]
    return result


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_reply_is_in_the_customers_language_with_its_own_closing_line(pc: PrimeClean, language: str) -> None:
    draft = ask(pc, language)["draft"]
    assert draft.subject == f"Re: {SUBJECTS[language]}"  # the customer's own subject, in their language
    assert draft.body_final == f"{TOPICS['price']['reply'][language]}\n\n{APPROVED_CLOSINGS[language]}\n{SENDER.sender_name}\n{SENDER.company_name}"
    others = [line for lang, line in APPROVED_CLOSINGS.items() if lang != language]
    assert draft.body_final.count(APPROVED_CLOSINGS[language]) == 1 and not any(line in draft.body_final for line in others)
    assert reply_language_problem(draft.body_final, language) is None
    assert draft.content_hash == draft_hash(draft.subject, draft.body_final)
    [composer] = posts_for(pc, "ReplyDraftProposal")
    assert sections(prompts(composer)[1])["context"]["reply_language"] == language


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_claim_check_ran_on_the_signed_text_with_its_grounding(pc: PrimeClean, language: str) -> None:
    result = ask(pc, language)
    draft = result["draft"]
    with pc.c.db.transaction() as uow:
        [created] = [e for e in uow.audit.list_for_subject(ref(RefKind.OUTBOUND_MESSAGE, draft.outbound_id)) if e.event_type == "DRAFT_CREATED"]
    assert created.after["claim_check"]["passed"] and created.after["claim_check"]["draft_hash"] == draft.content_hash
    cited = {e["source_id"] for e in result["assessed"]["evidence"] if e["evidence_id"] in result["final"]["evidence_ids"]}
    assert "primeclean-pricing" in cited and result["assessed"]["query"]["locale"] == language


@pytest.mark.parametrize("language", LANGUAGES)
def test_card_approval_and_gmail_carry_the_localized_text_unchanged(pc: PrimeClean, language: str) -> None:
    stored = ask(pc, language)["draft"]
    pc.c.sync()
    [card] = [s for s in pc.c.telegram.sent if s.chat_id == ALICE_CHAT and s.text.startswith("Reply draft to review")]
    assert f"subject: {stored.subject}\n{stored.body_final}" in card.text
    [approve] = pc.c.telegram.buttons_for(ALICE_CHAT, "Approve")
    pc.c.telegram.press(ALICE_CHAT, approve)
    assert pc.c.sync().outcomes == {"ACTION": 1}  # the approval re-check accepts the localized signed text
    assert pc.c.world.plan(stored.lead_id).action is A.SEND_APPROVED_MESSAGE
    assert pc.c.world.execute(dispatch=True, lead_id=stored.lead_id).subsystem_outcome == "ACCEPTED"
    [(raw, gmail_thread)] = pc.c.gmail.sent_calls
    sent = message_from_bytes(raw, policy=policy.default)
    assert str(sent["Subject"]) == stored.subject
    assert sent.get_content().replace("\r\n", "\n") == stored.body_final + "\n"
    trigger = next(m for m in pc.c.gmail.messages.values() if "INBOX" in m.labels)
    assert gmail_thread == trigger.thread_id
    sent_body = sent.get_content().replace("\r\n", "\n").removesuffix("\n")
    assert draft_hash(str(sent["Subject"]), sent_body) == stored.content_hash  # the dispatched text hashes to the stored hash
    with pc.c.db.transaction() as uow:
        after = uow.outbound.get(stored.outbound_id)
        [attempt] = uow.dispatch_attempts.list_for_outbound(stored.outbound_id)
        approvals = [e for e in uow.audit.list_for_subject(ref(RefKind.OUTBOUND_MESSAGE, stored.outbound_id))
                     if (e.before or {}).get("content_hash") is not None]
    assert after is not None and after.status is OutboundStatus.SENT
    assert (after.subject, after.body_final, after.content_hash) == (stored.subject, stored.body_final, stored.content_hash)
    # The operator approved exactly this hash, and the send permit and the attempt carried exactly it.
    assert [e.before["content_hash"] for e in approvals] == [stored.content_hash]
    assert attempt.content_hash == attempt.permit.content_hash == stored.content_hash


@pytest.mark.parametrize("language", ["uk", "ru", "da"])
def test_the_language_check_judges_the_signed_body(pc: PrimeClean, language: str) -> None:
    """The check runs on the final signed body: a reply in the wrong language still goes to an operator even though
    the application's closing line in it is in the right language."""
    wrong = TOPICS["price"]["reply"]["en"] + " We will get back to you with the details, thank you for your interest."
    event = escalation(pc, pc.ask("price", language, draft=drafting_model("price", override=wrong)))
    assert event["reasons"] == ["REPLY_LANGUAGE_MISMATCH"]


# ---- LANGUAGE_UNCERTAIN --------------------------------------------------------------------------------------------


def deliver(pc: PrimeClean, text: str, detected: str, rfc: str) -> dict[str, Any]:
    payload = json.loads(classification(LeadIntent.PRICING_REQUEST, text).text) | {"detected_language": detected}
    pc.brain.script("IntentClassificationProposal", payload)
    pc.c.gmail.deliver(customer_email(sender=f"{rfc.strip('<>').split('@')[0]}@prospect.example", body=text, message_id=rfc))
    assert pc.c.app.email_sync().processed == 1
    return pc.result(rfc)


@pytest.mark.parametrize(("written", "detected", "problem"), [
    ("ru", "uk", "RUSSIAN_INSTEAD_OF_UKRAINIAN"),
    ("uk", "ru", "UKRAINIAN_INSTEAD_OF_RUSSIAN"),
    ("da", "en", "DANISH_INSTEAD_OF_ENGLISH"),
    ("en", "da", "ENGLISH_INSTEAD_OF_DANISH"),
    ("en", "uk", "EXPECTED_CYRILLIC_SCRIPT"),
    ("ru", "da", "EXPECTED_LATIN_SCRIPT"),
])
def test_a_detected_language_the_customers_text_contradicts_goes_to_an_operator(
        pc: PrimeClean, written: str, detected: str, problem: str) -> None:
    event = escalation(pc, deliver(pc, TEXTS[written], detected, f"<{written}-as-{detected}@prospect.example>"))
    assert (event["reasons"], event["detail"]) == (["LANGUAGE_UNCERTAIN"], f"CUSTOMER_TEXT:{problem}")
    assert pc.normalizer_inputs() == [] and posts_for(pc, "ReplyDraftProposal") == []  # nothing restated, nothing drafted


@pytest.mark.parametrize("detected", ["de", "pl", "sv"])
def test_an_unconfigured_language_goes_to_an_operator(pc: PrimeClean, detected: str) -> None:
    event = escalation(pc, deliver(pc, "Guten Tag, was kostet die Büroreinigung bei Ihnen?", detected, f"<x-{detected}@prospect.example>"))
    assert (event["reasons"], event["detail"]) == (["LANGUAGE_UNCERTAIN"], f"UNSUPPORTED_LANGUAGE:{detected}")
    assert pc.normalizer_inputs() == [] and posts_for(pc, "ReplyDraftProposal") == []


def quoted_english() -> str:
    return ("\n\nDen 1. dec. 2026 kl. 10.00 skrev PrimeClean <sales@example.com>:\n"
            "> Hello, thank you for your message. We will be happy to help you and your team with the cleaning of your office.\n"
            "> Please let us know if you have any questions and we will get back to you. Thank you and have a nice day.\n")


def test_quoted_earlier_mail_is_not_the_customers_own_language(pc: PrimeClean) -> None:
    body = message_of("price", "da") + quoted_english()
    assert customer_language_problem(body, "da") is None and reply_language_problem(body, "da") == "ENGLISH_INSTEAD_OF_DANISH"
    pc.brain.script("IntentClassificationProposal", asked("price", "da"))
    pc.brain.script("KnowledgeQuestions", restate)
    pc.brain.script("ReplyDraftProposal", drafting_model("price"))
    pc.c.gmail.deliver(customer_email(sender="quoted@prospect.example", body=body, message_id="<quoted@prospect.example>"))
    pc.c.app.email_sync()
    result = pc.result("<quoted@prospect.example>")
    assert result["final"]["reply_decision"] == "DRAFT_FOR_REVIEW", result["final"]
    assert result["draft"].body_final.endswith(f"Med venlig hilsen,\n{SENDER.sender_name}\n{SENDER.company_name}")


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_configured_language_whose_text_agrees_is_drafted(pc: PrimeClean, language: str) -> None:
    assert customer_language_problem(message_of("price", language), language) is None
    ask(pc, language)


@pytest.mark.parametrize(("body", "own"), [
    ("Hej.\n> quoted", "Hej."),
    ("Hi.\nOn Mon, 1 Dec 2026 at 10:00, PrimeClean <a@b.example> wrote:\nold", "Hi."),
    ("Привіт.\nПн, 1 груд. 2026 о 10:00 PrimeClean <a@b.example> пише:\nстаре", "Привіт."),
    ("Привет.\n1 дек. 2026 г., в 10:00, PrimeClean <a@b.example> написал:\nстарое", "Привет."),
    ("Hej.\n-----Oprindelig meddelelse-----\nFra: x", "Hej."),
    ("Hi.\nFrom: PrimeClean <a@b.example>\nSent: Monday", "Hi."),
    ("Line one.\nLine two.", "Line one.\nLine two."),
])
def test_own_text_stops_at_the_first_quoted_part(body: str, own: str) -> None:
    assert own_text(body) == own


# ---- Short, undetermined and mixed customer text --------------------------------------------------------------------


@pytest.mark.parametrize(("text", "detected"), [
    ("Hej, pris?", "da"), ("Price?", "en"), ("Ціна?", "uk"), ("Цена?", "ru"), ("Ja tak", "da"), ("Thanks!", "en"),
    ("Скільки?", "uk"), ("Сколько?", "ru"),
    ("Добрий день, PrimeClean ApS! Скільки коштує прибирання?", "uk"),  # a Latin name in a Ukrainian message
    ("Hello, how much is office cleaning for our team in Århus? Thanks, Søren Jørgensen", "en"),  # Danish names
    ("Hej, hvad koster rengøring af vores kontor? Mvh Oleksandr Volzhentsev", "da"),
    ("Hi, price for Søren Jørgensen in Århus?", "en"),  # names inside a sentence are not Danish evidence
    ("Прибирання складу?", "uk"), ("Возможно расторжение договора?", "ru"),  # only a word ending tells them apart
])
def test_short_text_with_evidence_of_the_detected_language_is_accepted(text: str, detected: str) -> None:
    assert customer_language_problem(text, detected) is None


@pytest.mark.parametrize(("text", "detected", "problem"), [
    ("Ok", "en", "LANGUAGE_UNDETERMINED"),            # nothing says which of English and Danish
    ("Ok", "da", "LANGUAGE_UNDETERMINED"),
    ("Добре", "uk", "LANGUAGE_UNDETERMINED"),         # nothing says which of Ukrainian and Russian
    ("Добре", "ru", "LANGUAGE_UNDETERMINED"),
    ("", "en", "NO_CUSTOMER_TEXT"),
    ("12345 https://example.com", "da", "NO_CUSTOMER_TEXT"),
    ("> quoted only", "uk", "NO_CUSTOMER_TEXT"),
    ("Hej, pris?", "en", "DANISH_INSTEAD_OF_ENGLISH"),
    ("Price?", "da", "ENGLISH_INSTEAD_OF_DANISH"),
    ("Price?", "uk", "EXPECTED_CYRILLIC_SCRIPT"),
    ("Ціна?", "en", "EXPECTED_LATIN_SCRIPT"),
    ("Цена?", "uk", "RUSSIAN_INSTEAD_OF_UKRAINIAN"),
    ("Ціна?", "ru", "UKRAINIAN_INSTEAD_OF_RUSSIAN"),
    ("Прибирання складу?", "ru", "UKRAINIAN_INSTEAD_OF_RUSSIAN"),
    ("Возможно расторжение договора?", "uk", "RUSSIAN_INSTEAD_OF_UKRAINIAN"),
    ("price ціна cleaning прибирання", "uk", "MIXED_SCRIPT"),
    ("Hej, what is the price? Hvad koster det og hvornår?", "en", "MIXED_LANGUAGE"),
    ("Hello, how much is office cleaning? Med venlig hilsen, Søren", "en", "MIXED_LANGUAGE"),  # a Danish sign-off
    ("Скільки коштує? Сколько стоит уборка?", "uk", "MIXED_LANGUAGE"),
])
def test_short_undetermined_or_mixed_text_is_never_taken_to_be_in_the_detected_language(
        text: str, detected: str, problem: str) -> None:
    assert customer_language_problem(text, detected) == problem


@pytest.mark.parametrize(("text", "detected", "problem"), [
    ("Ok", "en", "LANGUAGE_UNDETERMINED"),
    ("Hej, pris?", "en", "DANISH_INSTEAD_OF_ENGLISH"),
    ("Цена?", "uk", "RUSSIAN_INSTEAD_OF_UKRAINIAN"),
    ("Hej, what is the price? Hvad koster det og hvornår?", "da", "MIXED_LANGUAGE"),
])
def test_a_short_or_mixed_message_goes_to_an_operator_before_anything_is_drafted(
        pc: PrimeClean, text: str, detected: str, problem: str) -> None:
    event = escalation(pc, deliver(pc, text, detected, f"<short-{abs(hash(text)) % 10**8}-{detected}@prospect.example>"))
    assert (event["reasons"], event["detail"]) == (["LANGUAGE_UNCERTAIN"], f"CUSTOMER_TEXT:{problem}")
    assert pc.normalizer_inputs() == [] and posts_for(pc, "ReplyDraftProposal") == []


def test_every_test_message_is_accepted_only_in_its_own_language() -> None:
    from tests.primeclean.content import TOPICS
    checked = 0
    for topic in TOPICS.values():
        for key in ("message", "asked"):
            for language, text in topic.get(key, {}).items():  # type: ignore[union-attr]
                accepted = [other for other in LANGUAGES if customer_language_problem(text, other) is None]
                assert accepted == [language], (text, accepted)
                checked += 1
    assert checked >= 100
