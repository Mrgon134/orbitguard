import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orbitguard.audit import AuditLog
from orbitguard.policy import Invoice, PaymentRequest, Policy, evaluate

VENDOR = "G" + "A" * 55
ATTACKER = "G" + "B" * 55


def invoice(amount="2.5", payee=VENDOR, expires="2099-01-01T00:00:00Z"):
    return Invoice("INV-1", payee, amount, "api credits", expires)


def request(inv, destination=None, amount=None, memo=None):
    return PaymentRequest(
        destination=destination or inv.payee,
        amount_xlm=amount or inv.amount_xlm,
        invoice=inv,
        memo_hash_hex=memo if memo is not None else inv.hash_hex(),
    )


POLICY = Policy(allowlist=[VENDOR], per_tx_cap_xlm="5", daily_cap_xlm="20")


class PolicyTests(unittest.TestCase):
    def test_legit_payment_approved(self):
        d = evaluate(POLICY, request(invoice()))
        self.assertTrue(d.approved, d.reasons)

    def test_payee_swap_blocked(self):
        d = evaluate(POLICY, request(invoice(), destination=ATTACKER))
        self.assertFalse(d.approved)
        self.assertTrue(any("payee" in r for r in d.reasons))
        self.assertTrue(any("allowlist" in r for r in d.reasons))

    def test_amount_inflation_blocked(self):
        d = evaluate(POLICY, request(invoice(), amount="50"))
        self.assertFalse(d.approved)
        self.assertTrue(any("per-transaction cap" in r for r in d.reasons))

    def test_memo_binding_blocked(self):
        d = evaluate(POLICY, request(invoice(), memo="00" * 32))
        self.assertFalse(d.approved)
        self.assertTrue(any("memo hash" in r for r in d.reasons))

    def test_expired_invoice_blocked(self):
        d = evaluate(POLICY, request(invoice(expires="2020-01-01T00:00:00Z")))
        self.assertFalse(d.approved)
        self.assertTrue(any("expired" in r for r in d.reasons))

    def test_daily_cap_blocked(self):
        d = evaluate(POLICY, request(invoice()), spent_today_xlm=Decimal("19"))
        self.assertFalse(d.approved)
        self.assertTrue(any("daily cap" in r for r in d.reasons))

    def test_replay_blocked(self):
        inv = invoice()
        d = evaluate(POLICY, request(inv), paid_invoice_hashes={inv.hash_hex()})
        self.assertFalse(d.approved)
        self.assertTrue(any("replay" in r for r in d.reasons))

    def test_invoice_hash_is_stable_and_sensitive(self):
        self.assertEqual(invoice().hash_hex(), invoice().hash_hex())
        self.assertNotEqual(invoice().hash_hex(), invoice(amount="2.6").hash_hex())
        self.assertEqual(len(invoice().hash_hex()), 64)


class AuditTests(unittest.TestCase):
    def test_chain_verify_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as td:
            log = AuditLog(Path(td) / "audit.jsonl")
            log.append({"approved": True, "amount_xlm": "2.5",
                        "invoice_hash": "a" * 64, "tx_hash": "t1"})
            log.append({"approved": False, "amount_xlm": "50",
                        "invoice_hash": "b" * 64, "tx_hash": None})
            ok, _ = log.verify()
            self.assertTrue(ok)
            self.assertEqual(log.spent_today_xlm(), Decimal("2.5"))
            self.assertEqual(log.paid_invoice_hashes(), {"a" * 64})
            # tamper with history
            lines = (Path(td) / "audit.jsonl").read_text().splitlines()
            entry = json.loads(lines[0]); entry["amount_xlm"] = "999"
            lines[0] = json.dumps(entry)
            (Path(td) / "audit.jsonl").write_text("\n".join(lines) + "\n")
            ok, msg = log.verify()
            self.assertFalse(ok)
            self.assertIn("tampered", msg)


if __name__ == "__main__":
    unittest.main()
