"""Post synthetic payment SMS and deliberate failure cases to the /sms webhook.

Usage:
    python scripts/simulate_sms.py                 # payments, then failure cases
    python scripts/simulate_sms.py --only failures
    python scripts/simulate_sms.py --text "Rs 20.00 debited from A/c XX1234 to VPA tea@ybl"

The secret comes from --secret or WEBHOOK_SECRET in the environment / .env.
Exit code is 1 if any response differs from what the case expects.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "sms"
PAYMENTS = [
    "icici_upi_debit",
    "icici_p2p_debit",
    "hdfc_upi_debit",
    "hdfc_card_spend",
    "hdfc_card_bill",
    "hdfc_refund",
    "salary_credit",
    "pns_debit",
]

# send(body, secret) -> (status code, parsed JSON body)
Sender = Callable[[bytes, str], tuple[int, dict]]


@dataclass(frozen=True)
class Case:
    name: str
    body: bytes
    expected: frozenset[int]
    wrong_secret: bool = False


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.txt").read_bytes()


def payment_cases() -> list[Case]:
    # 200 is also fine: re-running the simulator resends the same SMS, which must be a duplicate.
    return [Case(name, fixture(name), frozenset({200, 202})) for name in PAYMENTS]


def failure_cases() -> list[Case]:
    return [
        Case("wrong secret", fixture("hdfc_upi_debit"), frozenset({401}), wrong_secret=True),
        Case("empty body", b"   ", frozenset({400})),
        Case("oversized body", b"Rs 1 debited " + b"x" * 3000, frozenset({413})),
        Case("otp", fixture("otp_transaction"), frozenset({200, 202})),
        Case("duplicate (1st)", fixture("hdfc_card_spend"), frozenset({200, 202})),
        Case("duplicate (2nd)", fixture("hdfc_card_spend"), frozenset({200})),
    ]


def run(cases: list[Case], send: Sender, secret: str) -> bool:
    all_ok = True
    for case in cases:
        status, body = send(case.body, "wrong-secret" if case.wrong_secret else secret)
        ok = status in case.expected
        all_ok &= ok
        print(f"{'ok  ' if ok else 'FAIL'} {case.name:18} {status} {json.dumps(body)}")
    return all_ok


def http_sender(url: str) -> Sender:
    def send(body: bytes, secret: str) -> tuple[int, dict]:
        request = urllib.request.Request(
            url, data=body, method="POST", headers={"Content-Type": "text/plain", "X-Webhook-Secret": secret}
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    return send


def read_secret() -> str:
    if secret := os.environ.get("WEBHOOK_SECRET"):
        return secret
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("WEBHOOK_SECRET="):
                return line.split("=", 1)[1].strip()
    sys.exit("WEBHOOK_SECRET not set: pass --secret or set it in the environment or .env")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--url", default="http://127.0.0.1:8000/sms")
    parser.add_argument("--secret")
    parser.add_argument("--only", choices=["payments", "failures"])
    parser.add_argument("--text", help="send one custom SMS instead of the built-in cases")
    args = parser.parse_args()

    secret = args.secret or read_secret()
    if args.text:
        cases = [Case("custom", args.text.encode("utf-8"), frozenset({200, 202}))]
    else:
        cases = []
        if args.only != "failures":
            cases += payment_cases()
        if args.only != "payments":
            cases += failure_cases()
    return 0 if run(cases, http_sender(args.url), secret) else 1


if __name__ == "__main__":
    sys.exit(main())
