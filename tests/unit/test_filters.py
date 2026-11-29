import pytest

from spendnudge.domain.filters import FilterReason, classify_sms
from tests.conftest import load_sms

TRANSACTIONS = [
    "icici_upi_debit",
    "icici_p2p_debit",
    "hdfc_upi_debit",
    "hdfc_card_spend",
    "hdfc_card_bill",
    "hdfc_refund",
    "salary_credit",
    "pns_debit",
]


@pytest.mark.parametrize("name", TRANSACTIONS)
def test_transactions_are_kept(name):
    assert classify_sms(load_sms(name)) is None


@pytest.mark.parametrize("name", ["otp_transaction", "otp_login"])
def test_otp_is_filtered_even_when_it_mentions_an_amount(name):
    assert classify_sms(load_sms(name)) is FilterReason.OTP


@pytest.mark.parametrize("name", ["promo_loan", "promo_cashback", "balance_notice", "autopay_reminder"])
def test_non_transactions_are_filtered_as_promo(name):
    assert classify_sms(load_sms(name)) is FilterReason.PROMO


def test_card_payment_received_is_kept():
    sms = "Payment of Rs 2,500.00 received on your HDFC Bank Credit Card XX9876 on 28-11-26."
    assert classify_sms(sms) is None


def test_future_debit_reminder_is_not_a_transaction():
    assert classify_sms("Rs 499 is due on your Credit Card XX9876 by 05-12-26.") is FilterReason.PROMO


def test_amount_without_account_or_upi_is_not_a_transaction():
    assert classify_sms("Rs 100 debited? Not you? Click bank.example to win Rs 5000") is FilterReason.PROMO
