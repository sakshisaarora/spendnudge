import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "demo_failures", Path(__file__).resolve().parents[2] / "scripts" / "demo_failures.py"
)
demo_failures = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo_failures)


def test_every_failure_mode_is_handled(capsys):
    assert demo_failures.main() == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out
    assert f"{len(demo_failures.SCENARIOS)}/{len(demo_failures.SCENARIOS)} failure modes handled" in out
