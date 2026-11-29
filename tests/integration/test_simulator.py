import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from spendnudge.main import create_app
from spendnudge.storage.db import connect

_spec = importlib.util.spec_from_file_location(
    "simulate_sms", Path(__file__).resolve().parents[2] / "scripts" / "simulate_sms.py"
)
simulate_sms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(simulate_sms)


def test_simulator_cases_meet_expectations_end_to_end(settings, capsys):
    with TestClient(create_app(settings)) as client:

        def send(body: bytes, secret: str):
            response = client.post(
                "/sms", content=body, headers={"Content-Type": "text/plain", "X-Webhook-Secret": secret}
            )
            return response.status_code, response.json()

        secret = settings.webhook_secret.get_secret_value()
        cases = simulate_sms.payment_cases() + simulate_sms.failure_cases()
        assert simulate_sms.run(cases, send, secret)
        assert simulate_sms.run(simulate_sms.payment_cases(), send, secret)

    conn = connect(settings.db_path)
    statuses = dict(conn.execute("SELECT status, COUNT(*) FROM messages GROUP BY status").fetchall())
    transactions = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    conn.close()
    assert statuses == {"processed": 8, "filtered": 1}
    assert transactions == 8
    assert "FAIL" not in capsys.readouterr().out
