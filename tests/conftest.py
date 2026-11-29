from pathlib import Path

import pytest

from spendnudge.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        webhook_secret="test-webhook-secret-0001",
        dedupe_hmac_key="test-hmac-key-000000001",
        db_path=tmp_path / "app.db",
        own_names=["PRIYA SHARMA"],
        own_vpas=["priya@okicici"],
        account_labels={"1234": "hdfc_savings", "567": "icici_savings"},
    )
