import pytest

from spendnudge.domain.models import Direction
from spendnudge.parsers.chat import parse_chat


@pytest.mark.parametrize(
    ("text", "paise", "merchant"),
    [
        ("spent 3000 on Zomato", 300000, "Zomato"),
        ("Spent Rs 250 on chai", 25000, "chai"),
        ("paid 1,200.50 to Ramesh Kumar", 120050, "Ramesh Kumar"),
        ("paid 450 for auto", 45000, "auto"),
        ("spent ₹80 at Third Wave Coffee", 8000, "Third Wave Coffee"),
        ("PAID INR 99 AT DMART", 9900, "DMART"),
        ("250 chai", 25000, "chai"),
        ("120 tea stall", 12000, "tea stall"),
        ("  spent   99\n on   chai  ", 9900, "chai"),
    ],
)
def test_parses_amount_and_merchant(text, paise, merchant):
    parsed = parse_chat(text)
    assert (parsed.amount_paise, parsed.merchant) == (paise, merchant)
    assert (parsed.direction, parsed.parser) == (Direction.DEBIT, "chat")
    assert (parsed.vpa, parsed.reference_no) == (None, None)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello",
        "spent on chai",
        "250",
        "spent 250 on",
        "spent 0 on chai",
        "spent 1.005 on chai",
        "spent 3k on zomato",
        "spent 250 on 300",
        "zomato 412",
        "refund 200 from zomato",
        "spent 250 on " + "x" * 65,
    ],
)
def test_rejects_anything_else(text):
    assert parse_chat(text) is None
