import pytest

from spendnudge.domain.classify import (
    Kind,
    ReviewReason,
    classify_kind,
    is_person_to_person,
    normalize_merchant,
    structural_review_reason,
)
from spendnudge.domain.redaction import redact
from spendnudge.parsers.registry import parse_sms
from tests.conftest import load_sms

OWN_NAMES = ["PRIYA SHARMA"]
OWN_VPAS = ["priya@okicici"]


def classify(text: str):
    redacted = redact(text)
    parsed = parse_sms(redacted)
    kind = classify_kind(parsed, redacted, own_names=OWN_NAMES, own_vpas=OWN_VPAS)
    p2p = is_person_to_person(parsed, kind)
    return kind, p2p, structural_review_reason(parsed, kind, p2p)


@pytest.mark.parametrize(
    ("name", "kind", "p2p", "reason"),
    [
        ("icici_upi_debit", Kind.SPEND, False, None),
        ("icici_p2p_debit", Kind.SPEND, True, ReviewReason.PERSON_TO_PERSON),
        ("hdfc_upi_debit", Kind.SPEND, False, None),
        ("hdfc_card_spend", Kind.SPEND, False, None),
        ("hdfc_card_bill", Kind.CARD_BILL_PAYMENT, False, None),
        ("hdfc_refund", Kind.REFUND, False, None),
        ("salary_credit", Kind.INCOME, False, None),
        ("pns_debit", Kind.SPEND, False, ReviewReason.GENERIC_PARSER),
    ],
)
def test_fixture_kinds(name, kind, p2p, reason):
    assert classify(load_sms(name)) == (kind, p2p, reason)


@pytest.mark.parametrize(
    "sms",
    [
        "ICICI Bank Acct XX567 debited for Rs 5000.00 on 01-Nov-26; PRIYA SHARMA credited. UPI:533400001111.",
        "ICICI Bank Acct XX567 debited for Rs 5000.00 on 01-Nov-26; PRIYA SHAR credited. UPI:533400001112.",
        "Rs.5000.00 debited from A/c XX1234 on 01-11-26 to VPA priya@okicici (UPI Ref 533400001113).",
        "Rs 5000.00 credited to A/c XX1234 on 01-11-26 from PRIYA SHARMA. UPI Ref 533400001114.",
    ],
)
def test_own_name_or_vpa_is_a_self_transfer_without_review(sms):
    assert classify(sms) == (Kind.SELF_TRANSFER, False, None)


def test_card_side_payment_credit_is_card_bill_payment():
    sms = "Payment of Rs 2,500.00 received on your HDFC Bank Credit Card XX9876 on 28-11-26."
    assert classify(sms) == (Kind.CARD_BILL_PAYMENT, False, None)


def test_reversal_is_a_refund_and_generic_goes_to_review():
    sms = "Rs 412.00 reversed to your A/c XX567 on 29-11-26 for failed UPI txn."
    assert classify(sms) == (Kind.REFUND, False, ReviewReason.GENERIC_PARSER)


def test_unknown_income_format_needs_no_review():
    sms = "Your A/c XX567 has been credited with INR 1,500.00 on 02-11-26 by IMPS."
    assert classify(sms) == (Kind.INCOME, False, None)


def test_personal_vpa_is_person_to_person():
    sms = "Rs.20.00 debited from A/c XX1234 on 29-11-26 to VPA ravi.k@okaxis (UPI Ref 533400002222)."
    assert classify(sms) == (Kind.SPEND, True, ReviewReason.PERSON_TO_PERSON)


def test_merchant_gateway_vpa_is_not_person_to_person():
    sms = "Rs.412.00 debited from A/c XX1234 on 29-11-26 to VPA zomato.payu@axisbank (UPI Ref 533400003333)."
    assert classify(sms) == (Kind.SPEND, False, None)


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("ZOMATO", "zomato"),
        ("ZOMATO LTD", "zomato"),
        ("blinkit.payu@axisbank", "blinkit"),
        ("BLINKIT COMMERCE PVT LTD", "blinkit"),
        ("Swiggy  ", "swiggy"),
        ("RAVI KUMAR SH", "ravi kumar sh"),
        ("ravi.k@okaxis", "ravi k"),
    ],
)
def test_normalize_merchant(raw, normalized):
    assert normalize_merchant(raw) == normalized
