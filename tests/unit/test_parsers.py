import pytest

from spendnudge.domain.models import Direction, ParsedSms
from spendnudge.domain.redaction import redact
from spendnudge.parsers.registry import parse_sms
from tests.conftest import load_sms

DEBIT, CREDIT = Direction.DEBIT, Direction.CREDIT


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "icici_upi_debit",
            ParsedSms(41200, DEBIT, "ZOMATO", None, "533412345678", "icici"),
        ),
        (
            "icici_p2p_debit",
            ParsedSms(3000, DEBIT, "RAVI KUMAR SH", None, "533498765432", "icici"),
        ),
        (
            "hdfc_upi_debit",
            ParsedSms(23600, DEBIT, "blinkit.payu@axisbank", "blinkit.payu@axisbank", "533411112222", "hdfc"),
        ),
        (
            "hdfc_card_spend",
            ParsedSms(89900, DEBIT, "SWIGGY", None, None, "hdfc"),
        ),
        (
            "hdfc_card_bill",
            ParsedSms(250000, DEBIT, "HDFC Bank Credit Card Bil", None, None, "hdfc"),
        ),
        (
            "hdfc_refund",
            ParsedSms(29900, CREDIT, "ZOMATO LTD", None, "533455556666", "hdfc"),
        ),
        (
            "salary_credit",
            ParsedSms(8500000, CREDIT, "ACME TECH PVT LTD", None, None, "hdfc"),
        ),
        (
            "pns_debit",
            ParsedSms(5900, DEBIT, None, None, None, "generic"),
        ),
    ],
)
def test_parses_redacted_fixture(name, expected):
    assert parse_sms(redact(load_sms(name))) == expected


def test_windows_line_endings_parse_the_same():
    sms = redact(load_sms("hdfc_card_bill"))
    assert parse_sms(sms.replace("\n", "\r\n")) == parse_sms(sms)


def test_short_bank_reference_is_not_kept():
    assert parse_sms(redact(load_sms("hdfc_card_bill"))).reference_no is None


def test_generic_reads_credit_direction():
    parsed = parse_sms("Your A/c [ACCT] has been credited with INR 1,500.00 on 02-11-26.")
    assert (parsed.amount_paise, parsed.direction, parsed.parser) == (150000, CREDIT, "generic")


@pytest.mark.parametrize(
    "text",
    ["hello there", "Debited from A/c [ACCT]", "Rs 500 cashback on your next order", "Rs 0.00 debited"],
)
def test_unparseable_text_returns_none(text):
    assert parse_sms(text) is None
