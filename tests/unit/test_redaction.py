import re

import pytest

from spendnudge.domain.redaction import find_account_label, redact
from tests.conftest import load_sms

LABELS = {"1234": "hdfc_savings", "567": "icici_savings", "9876": "hdfc_card"}
MASKED_ACCOUNT = re.compile(r"[Xx*]{2,}\d")


@pytest.mark.parametrize(
    ("name", "secret_values"),
    [
        ("icici_upi_debit", []),
        ("hdfc_upi_debit", []),
        ("hdfc_card_spend", ["45,210.50"]),
        ("hdfc_card_bill", []),
        ("salary_credit", ["1,02,345.67"]),
        ("pns_debit", ["1,234.50"]),
    ],
)
def test_account_numbers_and_balances_are_removed(name, secret_values):
    redacted = redact(load_sms(name))
    assert not MASKED_ACCOUNT.search(redacted)
    assert "[ACCT]" in redacted
    assert not re.search(r"\[ACCT\]\s*\d", redacted)
    for value in secret_values:
        assert value not in redacted
    if secret_values:
        assert "[BAL]" in redacted


@pytest.mark.parametrize(
    ("name", "must_survive"),
    [
        ("icici_upi_debit", ["Rs 412.00", "UPI:533412345678", "ZOMATO"]),
        ("hdfc_upi_debit", ["Rs.236.00", "533411112222", "blinkit.payu@axisbank"]),
        ("hdfc_card_spend", ["INR 899.00", "SWIGGY", "23:58"]),
        ("hdfc_refund", ["Rs 299.00", "533455556666", "refund"]),
        ("salary_credit", ["Rs 85,000.00"]),
        ("pns_debit", ["Rs 59-UPI/DR/533477778888/G"]),
    ],
)
def test_amounts_references_and_merchants_survive(name, must_survive):
    redacted = redact(load_sms(name))
    for text in must_survive:
        assert text in redacted


def test_otp_codes_are_masked_only_when_asked():
    sms = load_sms("otp_transaction")
    assert "482913" in redact(sms)
    masked = redact(sms, otp=True)
    assert "482913" not in masked
    assert "[CODE]" in masked
    assert "Rs 899.00" in masked


def test_short_otp_code_is_masked():
    assert "7391" not in redact(load_sms("otp_login"), otp=True)


def test_chat_text_with_bare_numbers_is_untouched():
    assert redact("paid 4521 to Ravi for rent") == "paid 4521 to Ravi for rent"


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("icici_upi_debit", "icici_savings"),
        ("hdfc_upi_debit", "hdfc_savings"),
        ("hdfc_card_spend", "hdfc_card"),
        ("hdfc_card_bill", "hdfc_savings"),
        ("pns_debit", None),
        ("promo_cashback", None),
    ],
)
def test_account_label_from_masked_digits(name, label):
    assert find_account_label(load_sms(name), LABELS) == label


def test_three_digit_mask_matches_four_digit_key():
    assert find_account_label("Acct XX567 debited", {"4567": "icici_savings"}) == "icici_savings"
