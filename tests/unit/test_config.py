import pytest
from pydantic import ValidationError

from spendnudge.config import Settings

VALID = {"webhook_secret": "test-webhook-secret-0001", "dedupe_hmac_key": "test-hmac-key-000000001"}


def make(**overrides) -> Settings:
    return Settings(_env_file=None, **{**VALID, **overrides})


def test_secrets_are_not_shown_in_repr():
    assert "test-webhook-secret-0001" not in repr(make())


@pytest.mark.parametrize("field", ["webhook_secret", "dedupe_hmac_key"])
@pytest.mark.parametrize("value", ["change-me", "short"])
def test_weak_secrets_are_rejected(field, value):
    with pytest.raises(ValidationError):
        make(**{field: value})


def test_validation_error_does_not_echo_the_secret():
    with pytest.raises(ValidationError) as excinfo:
        make(webhook_secret="short-real-key")
    assert "short-real-key" not in str(excinfo.value)


@pytest.mark.parametrize("labels", [{"12": "x"}, {"12345": "x"}, {"1234": "hdfc2"}, {"1234": ""}])
def test_bad_account_labels_are_rejected(labels):
    with pytest.raises(ValidationError):
        make(account_labels=labels)


def test_account_labels_parse_from_json_env(monkeypatch):
    monkeypatch.setenv("ACCOUNT_LABELS", '{"567": "icici_savings"}')
    assert make().account_labels == {"567": "icici_savings"}
