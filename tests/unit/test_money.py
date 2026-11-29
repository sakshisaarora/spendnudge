import pytest

from spendnudge.domain.money import to_paise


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
