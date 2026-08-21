"""
`validation_service.redact_pii` — the function `conversation_manager.save_message()` now runs
every message's content through before persisting it, since `messages.content` has no PHI
protection of its own (chatbot_platform's chat pipeline never goes through the orchestrator's
PhiRedactingConnector). Pure function, no DB needed.
"""

from app.services.validation_service import redact_pii


def test_email_is_redacted():
    result = redact_pii("Contact me at amina.bello@example.com please")
    assert "amina.bello@example.com" not in result
    assert "[REDACTED_EMAIL]" in result


def test_nigerian_phone_is_redacted():
    result = redact_pii("Call me on 08031234567 tomorrow")
    assert "08031234567" not in result
    assert "[REDACTED_PHONE]" in result


def test_eleven_digit_nin_or_bvn_is_redacted():
    result = redact_pii("My NIN is 12345678901")
    assert "12345678901" not in result
    assert "[REDACTED_NIN]" in result


def test_credit_card_is_redacted():
    result = redact_pii("Card: 4111 1111 1111 1111")
    assert "4111 1111 1111 1111" not in result
    assert "[REDACTED_CREDIT_CARD]" in result


def test_multiple_patterns_in_one_message_are_all_redacted():
    result = redact_pii("Reach me at amina.bello@example.com or 08031234567, NIN 12345678901")
    assert "amina.bello@example.com" not in result
    assert "08031234567" not in result
    assert "12345678901" not in result


def test_plain_text_with_no_pii_is_unchanged():
    assert redact_pii("How many claims were denied last month?") == "How many claims were denied last month?"


def test_none_becomes_empty_string_not_a_crash():
    assert redact_pii(None) == ""


def test_empty_string_stays_empty():
    assert redact_pii("") == ""


def test_a_bare_claim_reference_number_is_not_touched():
    """Regression guard: this redaction targets classic PHI-shaped identifiers (email/phone/NIN/
    BVN/credit-card/IP), not general business reference numbers like a claim ID — over-redacting
    those would break legitimate multi-turn conversation continuity (a user asking about "that
    claim" a few turns later) for no real privacy benefit, since a bare claim number isn't one of
    HIPAA's identifiers on its own."""
    result = redact_pii("Your claim CLM0657298413 is being processed")
    assert "CLM0657298413" in result
