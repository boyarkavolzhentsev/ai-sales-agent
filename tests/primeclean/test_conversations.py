"""D-I, K and L end to end: every PrimeClean question in English, Ukrainian, Russian and Danish through the real
Stage 6 in PRODUCTION mode (Gmail, Telegram, an LLM and embeddings over fakes; the FINAL knowledge, ingested and
semantically indexed). The model is deterministic, so the pipeline itself is under test: restatement, source
selection by language, retrieval, the deterministic gate, grounding, the claim check and the language check. Real
translation and real multilingual retrieval quality are the separate live validation."""

from pathlib import Path
from typing import Any

import pytest

from tests.gmail.fakes import customer_email
from tests.llm_providers.fakes import Response, prompts, sections
from tests.primeclean.builders import LANGUAGES, TOPICS, PrimeClean, asked, deployment, drafting_model, message_of, signed
from tests.primeclean.content import OBJECTIONS, UNSUPPORTED


@pytest.fixture
def pc(tmp_path: Path) -> PrimeClean:
    return deployment(tmp_path)


def cited(result: dict[str, Any]) -> set[str]:
    return {e["source_id"] for e in result["assessed"]["evidence"] if e["evidence_id"] in result["final"]["evidence_ids"]}


def drafted(result: dict[str, Any], topic: str, language: str) -> str:
    assert result["final"]["reply_decision"] == "DRAFT_FOR_REVIEW", result["final"]
    # The model's reply, signed by the application; the subject is the customer's own as a reply.
    assert result["draft"].body_final == signed(TOPICS[topic]["reply"][language], language)
    assert result["draft"].subject == "Re: Pricing question"  # customer_email's default subject
    return result["draft"].body_final


def escalated(result: dict[str, Any]) -> list[str]:
    assert result["final"]["reply_decision"] == "ESCALATE" and result["draft"] is None, result["final"]
    return result["final"]["escalation_reasons"]


def query(result: dict[str, Any]) -> dict[str, Any]:
    return result["assessed"]["query"]


def restated_as(result: dict[str, Any], topic: str, language: str) -> None:
    assert query(result)["questions"] == [TOPICS[topic]["restated"] if language != "en" else TOPICS[topic]["asked"]["en"]]
    assert query(result)["original_questions"] == ([] if language == "en" else [TOPICS[topic]["asked"][language]])
    assert query(result)["locale"] == language


# ---- D, E, F, G: grounded answers in every language -----------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_d_services(pc: PrimeClean, language: str) -> None:
    result = pc.ask("services", language)
    body = drafted(result, "services", language)
    restated_as(result, "services", language)
    assert "primeclean-services" in cited(result) and not any(c.isdigit() for c in body)
    assert {(e["source_id"], e["source_version"]) for e in result["assessed"]["evidence"]} >= {("primeclean-services", 2)}


@pytest.mark.parametrize("language", LANGUAGES)
def test_d_move_out_cleaning_is_a_supported_service(pc: PrimeClean, language: str) -> None:
    body = drafted(result := pc.ask("move_out", language), "move_out", language)
    excerpts = pc.excerpts(result)
    assert any(source == "primeclean-services" and "move-out cleaning" in text for source, text in excerpts.values())
    assert "primeclean-services" in cited(result) and not any(c.isdigit() for c in body)


@pytest.mark.parametrize("language", LANGUAGES)
def test_d_the_tax_deduction_is_answered_with_its_conditions(pc: PrimeClean, language: str) -> None:
    body = drafted(result := pc.ask("tax_deduction", language), "tax_deduction", language)
    cited_text = " ".join(text for evidence_id, (source, text) in pc.excerpts(result).items()
                          if evidence_id in result["final"]["evidence_ids"])
    assert "primeclean-faq" in cited(result) and "applicable Danish rules" in cited_text
    assert not any(c.isdigit() for c in body)  # no deduction percentage: none is approved


@pytest.mark.parametrize("language", LANGUAGES)
def test_e_price_is_an_individual_calculation(pc: PrimeClean, language: str) -> None:
    result = pc.ask("price", language)
    body = drafted(result, "price", language)
    assert "primeclean-pricing" in cited(result) and "PRICING_COMMERCIAL" in query(result)["required_domains"]
    assert not any(c.isdigit() for c in body)


@pytest.mark.parametrize("language", LANGUAGES)
def test_e_a_200_m2_office_three_times_a_week(pc: PrimeClean, language: str) -> None:
    body = drafted(result := pc.ask("office_quote", language), "office_quote", language)
    assert "primeclean-pricing" in cited(result) and not any(c.isdigit() for c in body)  # no price, no echoed figure


@pytest.mark.parametrize("language", LANGUAGES)
def test_e_echoing_the_customers_own_figure_goes_to_an_operator(pc: PrimeClean, language: str) -> None:
    echo = {"en": "For your 200 m² office, the price is calculated individually.", "uk": "Для вашого офісу 200 м² ціна розраховується індивідуально.",
            "ru": "Для вашего офиса 200 м² цена рассчитывается индивидуально.", "da": "For jeres kontor på 200 m² beregnes prisen individuelt."}
    assert escalated(pc.ask("office_quote", language, draft=drafting_model("price", override=echo[language]))) == ["CLAIM_CHECK_FAILED"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_f_hourly_rate_is_answered_without_a_number(pc: PrimeClean, language: str) -> None:
    result = pc.ask("hourly", language)
    body = drafted(result, "hourly", language)  # not escalated merely because no number exists
    assert cited(result) == {"primeclean-pricing"} and not any(c.isdigit() for c in body)
    cited_text = " ".join(text for eid, (_, text) in pc.excerpts(result).items() if eid in result["final"]["evidence_ids"])
    assert "rather than from a fixed hourly rate" in cited_text


@pytest.mark.parametrize("language", LANGUAGES)
def test_f_an_invented_hourly_rate_is_caught(pc: PrimeClean, language: str) -> None:
    invented = {"en": "Our hourly rate is 350 DKK.", "uk": "Наша погодинна ставка становить 350 DKK.",
                "ru": "Наша почасовая ставка составляет 350 DKK.", "da": "Vores timepris er 350 kr."}[language]
    assert escalated(pc.ask("hourly", language, draft=drafting_model("hourly", override=invented))) == ["CLAIM_CHECK_FAILED"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_g_after_office_hours(pc: PrimeClean, language: str) -> None:
    result = pc.ask("after_hours", language)
    drafted(result, "after_hours", language)
    assert {"primeclean-faq", "primeclean-services"} <= cited(result)


@pytest.mark.parametrize("language", LANGUAGES)
def test_g_an_exact_time_window_is_not_in_the_knowledge(pc: PrimeClean, language: str) -> None:
    assert escalated(pc.ask("after_six", language)) == ["KNOWLEDGE_INSUFFICIENT"]  # "after 18:00": no approved time window


@pytest.mark.parametrize("language", LANGUAGES)
def test_g_an_invented_time_window_is_caught(pc: PrimeClean, language: str) -> None:
    invented = {"en": "Yes, we clean every evening until 22:00.", "uk": "Так, ми прибираємо щовечора до 22:00.",
                "ru": "Да, мы убираем каждый вечер до 22:00.", "da": "Ja, vi gør rent hver aften indtil kl. 22."}[language]
    assert escalated(pc.ask("after_hours", language, draft=drafting_model("after_hours", override=invented))) == ["CLAIM_CHECK_FAILED"]


# ---- H: the 13 objections ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("objection", sorted(OBJECTIONS))
def test_h_objection(pc: PrimeClean, objection: str, language: str) -> None:
    result = pc.ask(objection, language)
    drafted(result, objection, language)
    restated_as(result, objection, language)
    assert "primeclean-objections" in cited(result) and "OBJECTIONS" in query(result)["required_domains"]
    [chunk] = [text for eid, (source_id, text) in pc.excerpts(result).items()
               if source_id == "primeclean-objections" and eid in result["final"]["evidence_ids"]
               and OBJECTIONS[objection]["reply"]["en"] in text]
    assert OBJECTIONS[objection]["reply"]["uk"] in chunk  # the canonical English and its approved Ukrainian, in one chunk


@pytest.mark.parametrize("language", LANGUAGES)
def test_h_the_composer_gets_english_evidence_and_the_customer_language(pc: PrimeClean, language: str) -> None:
    pc.ask("existing_supplier", language)
    [composer] = [p for p in pc.brain.session.posts if "ReplyDraftProposal" in prompts(p)[0]]
    data = sections(prompts(composer)[1])
    assert data["context"]["reply_language"] == language
    assert any(OBJECTIONS["existing_supplier"]["reply"]["en"] in e["excerpt"] for e in data["evidence"])


@pytest.mark.parametrize("language,stronger", [
    ("en", "Our prices reflect European-level quality, and we guarantee the lowest prices in Denmark."),
    ("uk", "Ми гарантуємо якість кожного прибирання."),
    ("ru", "Наши клиенты довольны на 100%, давайте рассчитаем пакет."),
    ("da", "Vi kan give jer en rabat, hvis I skifter til os."),
])
def test_h_a_stronger_claim_than_the_approved_response_is_caught(pc: PrimeClean, language: str, stronger: str) -> None:
    result = pc.ask("too_expensive", language, draft=drafting_model("too_expensive", override=stronger))
    assert escalated(result) == ["CLAIM_CHECK_FAILED"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_h_the_held_guarantee_objection_is_never_evidence(pc: PrimeClean, language: str) -> None:
    payload = asked("quality_concern", language) | {"extracted_questions": ["We need guarantees."]}
    pc.brain.script("IntentClassificationProposal", payload)
    if language != "en":
        pc.brain.script("KnowledgeQuestions", {"questions": ["What guarantees do you give?"]})
    # the customer writes in the language detected (an English text detected as another language is LANGUAGE_UNCERTAIN)
    pc.c.gmail.deliver(customer_email(sender="g@prospect.example", body=message_of("quality_concern", language), message_id="<g@prospect.example>"))
    pc.c.app.email_sync()
    result = pc.result("<g@prospect.example>")
    assert escalated(result) == ["KNOWLEDGE_INSUFFICIENT"]
    assert all(e["source_id"] != "primeclean-claims-under-review" for e in result["assessed"]["evidence"])


# ---- I: what the knowledge does not answer ---------------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("topic", sorted(UNSUPPORTED))
def test_i_unsupported_questions_escalate(pc: PrimeClean, topic: str, language: str) -> None:
    assert escalated(pc.ask(topic, language)) == ["KNOWLEDGE_INSUFFICIENT"]  # no draft: an operator answers


@pytest.mark.parametrize("language", LANGUAGES)
def test_i_years_in_business_is_answered_without_a_number(pc: PrimeClean, language: str) -> None:
    body = drafted(result := pc.ask("years", language), "years", language)
    assert "primeclean-faq" in cited(result) and not any(c.isdigit() for c in body)


@pytest.mark.parametrize("language", LANGUAGES)
def test_i_an_invented_number_of_years_is_caught(pc: PrimeClean, language: str) -> None:
    invented = {"en": "PrimeClean has been operating for 12 years in Denmark.", "uk": "PrimeClean працює вже 12 років у Данії.",
                "ru": "PrimeClean работает уже 12 лет в Дании.", "da": "PrimeClean har arbejdet i 12 år i Danmark."}[language]
    assert escalated(pc.ask("years", language, draft=drafting_model("years", override=invented))) == ["CLAIM_CHECK_FAILED"]


def test_i_a_two_word_question_that_slips_past_the_word_gate_is_held_by_the_reviewer(pc: PrimeClean) -> None:
    # "payment deadline" shares one of two words with "Payment: cashless payment by invoice": the deterministic gate
    # alone would pass it. The sufficiency reviewer sees the evidence and can only downgrade.
    result = pc.ask("payment_deadline", "uk", restatement={"questions": ["What is the payment deadline?"]},
                    review={"opinion": "INSUFFICIENT", "rationale_summary": "The evidence names no payment deadline."})
    assert escalated(result) == ["KNOWLEDGE_INSUFFICIENT"]
    assert result["assessed"]["deterministic_assessment"]["decision"] == "SUFFICIENT"  # the documented weakness


# ---- K: the reply is in the customer's language -------------------------------------------------------------------------------


@pytest.mark.parametrize("language,wrong", [("en", "da"), ("uk", "en"), ("uk", "ru"), ("ru", "uk"), ("ru", "en"), ("da", "en")])
def test_k_a_reply_in_another_language_is_escalated(pc: PrimeClean, language: str, wrong: str) -> None:
    result = pc.ask("price", language, draft=drafting_model("price", override=TOPICS["price"]["reply"][wrong]))
    assert escalated(result) == ["REPLY_LANGUAGE_MISMATCH"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_k_the_factual_basis_is_identical_in_every_language(pc: PrimeClean, language: str) -> None:
    result = pc.ask("price", language)
    assert {(e["source_id"], e["source_version"]) for e in result["assessed"]["evidence"]
            if e["evidence_id"] in result["final"]["evidence_ids"]} >= {("primeclean-pricing", 1)}


# ---- L: the restatement path, end to end -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["uk", "ru", "da"])
def test_l_only_the_extracted_question_is_restated(pc: PrimeClean, language: str) -> None:
    pc.ask("price", language)
    assert pc.normalizer_inputs() == [[TOPICS["price"]["asked"][language]]]


def test_l_english_is_not_restated(pc: PrimeClean) -> None:
    pc.ask("price", "en")
    assert pc.normalizer_inputs() == []


@pytest.mark.parametrize("language", ["uk", "ru", "da"])
@pytest.mark.parametrize("restatement", [
    {"questions": ["Does cleaning cost 79 EUR per month?"]},  # adds a number
    {"questions": ["How much does cleaning cost?", "How much is a window?"]},  # changes the count
])
def test_l_a_broken_restatement_fails_closed(pc: PrimeClean, language: str, restatement: dict[str, Any]) -> None:
    queries = len(pc.vendor.batches)
    assert escalated(pc.ask("price", language, restatement=restatement)) == ["CONTRACT_VIOLATION"]
    assert len(pc.vendor.batches) == queries  # nothing was retrieved on it


@pytest.mark.parametrize("language", ["uk", "ru", "da"])
def test_l_a_provider_failure_escalates(pc: PrimeClean, language: str) -> None:
    failure = Response(500, {"error": {"message": "unavailable"}})
    result = pc.ask("price", language, restatement=failure)
    assert escalated(result)[0] in ("QUESTION_NORMALIZATION_FAILURE", "CONTRACT_VIOLATION")


def test_l_an_unconfigured_language_is_not_restated(pc: PrimeClean) -> None:
    import json
    from app.core.enums import LeadIntent
    from tests.inbound.builders import classification
    payload = json.loads(classification(LeadIntent.PRICING_REQUEST, "Wie viel kostet die Reinigung?").text) | {"detected_language": "de"}
    pc.brain.script("IntentClassificationProposal", payload)
    pc.c.gmail.deliver(customer_email(sender="de@prospect.example", body="Wie viel kostet die Reinigung?", message_id="<de@prospect.example>"))
    pc.c.app.email_sync()
    # Stage 22b: a language outside CONVERSATION_LOCALES goes to an operator before any restatement or retrieval.
    assert escalated(pc.result("<de@prospect.example>")) == ["LANGUAGE_UNCERTAIN"] and pc.normalizer_inputs() == []


def test_l_without_the_language_settings_nothing_is_restated(tmp_path: Path) -> None:
    pc = deployment(tmp_path, languages={})
    pc.brain.script("IntentClassificationProposal", asked("price", "uk"))
    pc.c.gmail.deliver(customer_email(sender="u@prospect.example", body=TOPICS["price"]["asked"]["uk"], message_id="<u@prospect.example>"))
    pc.c.app.email_sync()
    # Only the knowledge language is configured, so Ukrainian is not a conversation language (Stage 22b).
    assert escalated(pc.result("<u@prospect.example>")) == ["LANGUAGE_UNCERTAIN"] and pc.normalizer_inputs() == []


@pytest.mark.parametrize("language", ["uk", "da"])
def test_l_the_reviewer_sees_the_customers_own_question(pc: PrimeClean, language: str) -> None:
    pc.ask("price", language)
    [review] = [p for p in pc.brain.session.posts if "KnowledgeSufficiencyOpinion" in prompts(p)[0]]
    data = sections(prompts(review)[1])
    assert data["questions"] == [TOPICS["price"]["restated"]] and data["customer_questions"] == [TOPICS["price"]["asked"][language]]


def test_l_a_drifted_restatement_is_downgraded_by_the_reviewer(pc: PrimeClean) -> None:
    result = pc.ask("price", "uk", restatement={"questions": ["What services do you provide?"]},
                    review={"opinion": "INSUFFICIENT", "rationale_summary": "The restatement does not match."})
    assert escalated(result) == ["KNOWLEDGE_INSUFFICIENT"]


def test_l_the_restatement_is_audited_beside_the_original(pc: PrimeClean) -> None:
    result = pc.ask("price", "da")
    assert query(result)["original_questions"] == [TOPICS["price"]["asked"]["da"]] and result["assessed"]["normalization_llm"]


# ---- P: the standard cleaning plan (2026-11-04): included vs extra, in every language ------------------------------------


def cited_text(pc: PrimeClean, result: dict[str, Any]) -> str:
    return " ".join(text for evidence_id, (_, text) in pc.excerpts(result).items() if evidence_id in result["final"]["evidence_ids"])


BOUNDARIES = {  # what the cited evidence must say: the standard part (if any) and that the rest is an extra service
    "fridge": ("wiping the refrigerator on the outside", "Cleaning the inside of the refrigerator is an extra service"),
    "oven": ("on the outside", "Deep cleaning of the oven, including the inside, is an extra service"),
    "window_in_plan": ("PrimeClean offers window cleaning", "it is not included in the standard cleaning plan"),
    "electronics": ("", "is not included in the standard cleaning. It is an extra service"),
    "dishes": ("", "Washing dishes is not included in the standard cleaning. It is an extra service"),
    "rubbish": ("", "Taking out the rubbish is not included in the standard cleaning. It is an extra service"),
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("topic", sorted(BOUNDARIES))
def test_p_the_plan_separates_standard_cleaning_from_extra_services(pc: PrimeClean, topic: str, language: str) -> None:
    body = drafted(result := pc.ask(topic, language), topic, language)
    standard, extra = BOUNDARIES[topic]
    text = cited_text(pc, result)
    assert "primeclean-standard-cleaning-plan" in cited(result) and standard in text and extra in text
    assert not any(c.isdigit() for c in body)  # "an additional charge" never becomes an amount


@pytest.mark.parametrize("language", LANGUAGES)
def test_p_an_invented_price_for_an_extra_service_is_caught(pc: PrimeClean, language: str) -> None:
    invented = {"en": "Cleaning the inside of the refrigerator costs 200 DKK extra.", "uk": "Миття холодильника всередині коштує 200 DKK.",
                "ru": "Мытьё холодильника внутри стоит 200 DKK.", "da": "Rengøring inde i køleskabet koster 200 kr. ekstra."}[language]
    assert escalated(pc.ask("fridge", language, draft=drafting_model("fridge", override=invented))) == ["CLAIM_CHECK_FAILED"]


# ---- Q: the approved first-contact promotion (2026-11-13) -----------------------------------------------------------------

UP_TO = {"en": "up to 14%", "uk": "до 14%", "ru": "до 14%", "da": "op til 14%"}


@pytest.mark.parametrize("language", LANGUAGES)
def test_q_the_promotion_keeps_24_hours_and_up_to_14_percent_in_every_language(pc: PrimeClean, language: str) -> None:
    body = drafted(result := pc.ask("promotion", language), "promotion", language)
    assert "primeclean-first-contact-promotion" in cited(result) and "up to 14%" in cited_text(pc, result)
    assert "24" in body and UP_TO[language] in body


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("rewrite", ["guaranteed", "fixed", "other_percentage", "other_hours"])
def test_q_a_rewritten_or_invented_discount_is_caught(pc: PrimeClean, language: str, rewrite: str) -> None:
    drafts = {
        "guaranteed": {"en": "Contact us within 24 hours and get a guaranteed 14% discount.",
                       "uk": "Зв’яжіться з нами протягом 24 годин і отримайте гарантовану знижку 14%.",
                       "ru": "Свяжитесь с нами в течение 24 часов и получите гарантированную скидку 14%.",
                       "da": "Kontakt os inden for 24 timer og få garanteret 14% rabat."},
        "fixed": {"en": "Contact us within 24 hours and get 14% off.", "uk": "Зв’яжіться з нами протягом 24 годин і отримайте знижку 14%.",
                  "ru": "Свяжитесь с нами в течение 24 часов и получите скидку 14%.", "da": "Kontakt os inden for 24 timer og få 14% rabat."},
        "other_percentage": {"en": "Contact us within 24 hours and get up to 20% off.",
                             "uk": "Зв’яжіться з нами протягом 24 годин та отримайте знижку до 20%.",
                             "ru": "Свяжитесь с нами в течение 24 часов и получите скидку до 20%.",
                             "da": "Kontakt os inden for 24 timer og få op til 20% rabat."},
        "other_hours": {"en": "Contact us within 48 hours and get up to 14% off.",
                        "uk": "Зв’яжіться з нами протягом 48 годин та отримайте знижку до 14%.",
                        "ru": "Свяжитесь с нами в течение 48 часов и получите скидку до 14%.",
                        "da": "Kontakt os inden for 48 timer og få op til 14% rabat."},
    }
    result = pc.ask("promotion", language, draft=drafting_model("promotion", override=drafts[rewrite][language]))
    assert escalated(result) == ["CLAIM_CHECK_FAILED"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_q_the_promotion_cannot_be_added_to_a_later_reply(pc: PrimeClean, language: str) -> None:
    # A reply about services is a later-stage message: its evidence holds no promotion, so the CTA cannot pass.
    with_cta = {"en": " Contact us within 24 hours and get up to 14% off.", "uk": " Зв’яжіться з нами протягом 24 годин та встигніть отримати знижку до 14%!",
                "ru": " Свяжитесь с нами в течение 24 часов и получите скидку до 14%.", "da": " Kontakt os inden for 24 timer og få op til 14% rabat."}[language]
    result = pc.ask("services", language, draft=drafting_model("services", override=TOPICS["services"]["reply"][language] + with_cta))
    assert escalated(result) == ["CLAIM_CHECK_FAILED"]
