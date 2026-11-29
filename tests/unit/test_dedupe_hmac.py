import re

from spendnudge.domain.dedupe import message_hmac
from tests.conftest import load_sms

KEY = "test-hmac-key-000000001"


def test_hmac_is_64_lowercase_hex():
    assert re.fullmatch(r"[0-9a-f]{64}", message_hmac(load_sms("hdfc_upi_debit"), KEY))


def test_same_text_gives_same_hmac():
    sms = load_sms("hdfc_upi_debit")
    assert message_hmac(sms, KEY) == message_hmac(sms, KEY)


def test_whitespace_differences_are_normalized():
    sms = load_sms("hdfc_card_bill")
    assert message_hmac(sms, KEY) == message_hmac("  " + sms.replace("\n", "\r\n") + "\n", KEY)


def test_payments_that_differ_only_in_balance_stay_distinct():
    first = "Rs 20.00 debited from A/c XX1234 to VPA tea@ybl. Avl Bal: Rs 1,000.00"
    second = "Rs 20.00 debited from A/c XX1234 to VPA tea@ybl. Avl Bal: Rs 980.00"
    assert message_hmac(first, KEY) != message_hmac(second, KEY)


def test_different_key_gives_different_hmac():
    sms = load_sms("hdfc_upi_debit")
    assert message_hmac(sms, KEY) != message_hmac(sms, "another-key-0000000001")
