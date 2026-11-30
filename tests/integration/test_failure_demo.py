import importlib.util
from datetime import UTC, datetime, time
from pathlib import Path

import pytest

from spendnudge import main, pipeline
from spendnudge.domain.ist import IST
from spendnudge.storage.db import format_utc

_spec = importlib.util.spec_from_file_location(
    "demo_failures", Path(__file__).resolve().parents[2] / "scripts" / "demo_failures.py"
)
demo_failures = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo_failures)


def today_ist_at(hour: int, minute: int) -> str:
    """Today's IST date, so pinned parts agree on the day and month with parts that read the real clock."""
    local = datetime.combine(datetime.now(IST).date(), time(hour, minute), tzinfo=IST)
    return format_utc(local.astimezone(UTC))


# The demo is run by hand at any hour, so it must pass inside the 23:00-04:00 IST late-night window too.
@pytest.mark.parametrize("hour, minute", [(12, 0), (23, 30)], ids=["12:00 IST", "23:30 IST"])
def test_every_failure_mode_is_handled(capsys, monkeypatch, hour, minute):
    now = today_ist_at(hour, minute)
    monkeypatch.setattr(main, "utc_now", lambda: now)
    monkeypatch.setattr(pipeline, "utc_now", lambda: now)
    assert demo_failures.main() == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out
    assert f"{len(demo_failures.SCENARIOS)}/{len(demo_failures.SCENARIOS)} failure modes handled" in out
