import pytest

from spendnudge.domain.money import format_rupees, to_paise


@pytest.mark.parametrize(
    ("text", "paise"),
    [
        ("412.00", 41200),
        ("128.25", 12825),
        ("59", 5900),
        ("0.5", 50),
        ("1,02,345.67", 10234567),
        ("85,000.00", 8500000),
    ],
)
def test_to_paise(text, paise):
    assert to_paise(text) == paise


@pytest.mark.parametrize("text", ["0", "0.00", "1.005", "", "abc", "-5", "1.2.3"])
def test_to_paise_rejects_bad_amounts(text):
    with pytest.raises(ValueError):
        to_paise(text)


@pytest.mark.parametrize(
    ("paise", "text"),
    [
        (41200, "Rs 412"),
        (41250, "Rs 412.50"),
        (12825, "Rs 128.25"),
        (50, "Rs 0.50"),
        (300000, "Rs 3,000"),
        (8500000, "Rs 85,000"),
        (10234567, "Rs 1,02,345.67"),
        (1000000000, "Rs 1,00,00,000"),
        (-20000, "-Rs 200"),
    ],
)
def test_format_rupees_uses_indian_grouping(paise, text):
    assert format_rupees(paise) == text
