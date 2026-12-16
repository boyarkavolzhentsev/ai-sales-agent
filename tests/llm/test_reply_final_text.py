"""The final text of an inbound email reply: the subject is the customer's own as a reply, the
application appends the sign-off, and the claim check and content hash cover exactly that text.
Website replies keep the model's text."""

import pytest

from app.core.enums import Channel
from app.llm import FakeLLMTransport, FakeResponse, ReplyCompositionInput, SenderIdentity, compose_reply
from app.llm.claim_check import check_draft_claims, draft_hash
from app.llm.composer import is_reply_echo, reply_subject, sign_off, sign_reply
from tests.llm.builders import composition_input, llm
from tests.llm.test_composer_and_summarizer import TASK, draft

SENDER = SenderIdentity(sender_name="Alex Seller", company_name="Samplewidget Co")
PRIMECLEAN = SenderIdentity(sender_name="PrimeClean", company_name="PrimeClean ApS")
FOOTER = "Best regards,\nAlex Seller\nSamplewidget Co"


def compose(response: dict[str, object], **update: object):  # noqa: ANN201
    data: ReplyCompositionInput = composition_input().model_copy(update=update)
    structured, _ = llm(FakeLLMTransport().script(TASK, FakeResponse.of(response)))
    return compose_reply(structured, data, correlation_id="corr-1")


# ---- Subject ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("original", "expected"), [
    ("Test cleaning inquiry", "Re: Test cleaning inquiry"),
    ("Re: Test cleaning inquiry", "Re: Test cleaning inquiry"),
    ("re: Test cleaning inquiry", "re: Test cleaning inquiry"),  # kept as written, never "Re: re: ..."
    ("RE:Test cleaning inquiry", "RE:Test cleaning inquiry"),
    ("Test cleaning inquiry 3", "Re: Test cleaning inquiry 3"),
    ("Rengøring af KØLESKAB", "Re: Rengøring af KØLESKAB"),  # casing and letters after the prefix are preserved
    ("Rerun the quote", "Re: Rerun the quote"),  # "Re" inside a word is not a reply prefix
    ("  Test\r\n  cleaning\tinquiry ", "Re: Test cleaning inquiry"),  # always one header line
])
def test_the_reply_subject_is_the_customers_own(original: str, expected: str) -> None:
    assert reply_subject(original, "LLM subject") == expected
    assert is_reply_echo(expected, original)


@pytest.mark.parametrize("original", ["", "   ", "\r\n"])
def test_an_empty_original_subject_falls_back_to_the_model_subject(original: str) -> None:
    assert reply_subject(original, "Re: Your cleaning question") == "Re: Your cleaning question"
    assert not is_reply_echo("Re: Your cleaning question", original)


def test_a_subject_other_than_the_deterministic_one_is_not_an_echo() -> None:
    assert not is_reply_echo("Re: Your cleaning question", "Test cleaning inquiry 3")
    assert not is_reply_echo("Re: Test cleaning inquiry 4", "Test cleaning inquiry 3")


# ---- Sign-off ---------------------------------------------------------------------------------------------------------


def test_the_sign_off_is_appended_exactly_once_with_the_configured_names() -> None:
    signed = sign_reply("Hello,\n\nThe outside is included.", SENDER)
    assert signed == f"Hello,\n\nThe outside is included.\n\n{FOOTER}"
    assert signed.count("Best regards,") == 1 and sign_off(SENDER) == FOOTER
    assert sign_reply("Hello,\n\nThe outside is included.", PRIMECLEAN).endswith("\n\nBest regards,\nPrimeClean\nPrimeClean ApS")


def test_the_sign_off_is_never_doubled() -> None:
    once = sign_reply("Hello.", SENDER)
    assert sign_reply(once, SENDER) == once  # idempotent
    assert sign_reply(f"Hello.\n\n{FOOTER}\n  \n", SENDER) == once  # the model already wrote the exact footer
    assert sign_reply("Hello.  \n\n", SENDER) == once  # trailing whitespace does not survive before the footer


# ---- Composition: the final text is what the claim check and the hash cover --------------------------------------------


def test_an_email_reply_gets_the_customers_subject_and_the_sign_off() -> None:
    outcome = compose(draft(subject="Re: Your cleaning question"), reply_to_subject="Basic plan price")
    assert outcome.subject == "Re: Basic plan price"
    assert outcome.body == f"{draft()['body']}\n\n{FOOTER}"
    assert outcome.proposal.subject == "Re: Your cleaning question" and outcome.proposal.body == draft()["body"]  # model output kept as is
    assert outcome.claim_check.passed
    assert outcome.claim_check.draft_hash == draft_hash(outcome.subject, outcome.body)


def test_the_claim_check_runs_on_the_signed_body() -> None:
    outcome = compose(draft(body="The Basic plan costs 90 EUR."), reply_to_subject="Basic plan price")
    assert not outcome.claim_check.passed and [f.normalized for f in outcome.claim_check.unsupported] == ["EUR 90"]
    primeclean = compose(draft(evidence_ids_used=[]) | {"body": "Thank you for your question."}, sender=PRIMECLEAN,
                         reply_to_subject="Question")
    assert primeclean.body.endswith("PrimeClean ApS") and primeclean.claim_check.passed  # the trusted company name


def test_a_number_in_the_customers_subject_is_not_a_claim_but_never_trusted_for_the_body() -> None:
    echoed = compose(draft(), reply_to_subject="Test cleaning inquiry 3")
    assert echoed.subject == "Re: Test cleaning inquiry 3" and echoed.claim_check.passed
    assert echoed.claim_check.draft_hash == draft_hash(echoed.subject, echoed.body)  # the hash still covers the subject
    claimed = compose(draft(body="We clean 3 offices every week."), reply_to_subject="Test cleaning inquiry 3")
    assert not claimed.claim_check.passed and [f.normalized for f in claimed.claim_check.unsupported] == ["3"]


def test_without_a_customer_subject_the_model_subject_is_used_and_checked() -> None:
    outcome = compose(draft(subject="Special price: 50 EUR"), reply_to_subject="")
    assert outcome.subject == "Special price: 50 EUR" and outcome.body.endswith(FOOTER)
    assert not outcome.claim_check.passed  # a generated subject is still the model's claim


def test_a_website_reply_keeps_the_models_text() -> None:
    outcome = compose(draft(), channel=Channel.WEBSITE, reply_to_subject="Anything")
    assert (outcome.subject, outcome.body) == (draft()["subject"], draft()["body"])
    assert outcome.claim_check.draft_hash == draft_hash(outcome.subject, outcome.body)


# ---- check_draft_claims(subject_is_reply_echo=...) --------------------------------------------------------------------


def test_only_an_echoed_subject_is_left_out_of_the_check() -> None:
    body = f"Thank you for your question.\n\n{FOOTER}"
    trusted = (SENDER.company_name, SENDER.sender_name)
    assert not check_draft_claims("Re: 3 rooms for 500 EUR", body, (), trusted_references=trusted).passed
    echoed = check_draft_claims("Re: 3 rooms for 500 EUR", body, (), trusted_references=trusted, subject_is_reply_echo=True)
    assert echoed.passed and not any(f.normalized in ("3", "EUR 500") for f in echoed.findings)
    assert echoed.draft_hash == draft_hash("Re: 3 rooms for 500 EUR", body)
    # Positions stay relative to subject + body.
    found = check_draft_claims("Re: 3", "It costs 90 EUR.", (), subject_is_reply_echo=True).unsupported
    assert [(f.normalized, f.start) for f in found] == [("EUR 90", len("Re: 3\n\nIt costs "))]
