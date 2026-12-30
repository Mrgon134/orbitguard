"""OrbitGuard CLI.

Commands:
  demo-live   Full end-to-end testnet demo: creates throwaway testnet
              accounts (secret stored OUTSIDE the repo, mode 600), funds
              them with friendbot, blocks three bad agent proposals, then
              executes one policy-approved payment on Stellar testnet.
  check       Dry-run a payment request JSON against a policy JSON.
  audit       Verify the hash-chained audit log and print it.
  serve       Start the read/evaluate-only web UI (never signs).
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .audit import AuditLog
from .policy import Invoice, PaymentRequest, Policy, evaluate

DEFAULT_SECRET_FILE = (
    Path.home() / ".local" / "share" / "orbitguard" / "testnet-keys.json"
)
DEFAULT_AUDIT = Path("orbitguard-audit.jsonl")


def _load_or_create_keys(secret_file: Path) -> dict:
    from stellar_sdk import Keypair

    if secret_file.exists():
        return json.loads(secret_file.read_text())
    sender, receiver, attacker = Keypair.random(), Keypair.random(), Keypair.random()
    keys = {
        "network": "stellar-testnet",
        "sender_public": sender.public_key,
        "sender_secret": sender.secret,
        "receiver_public": receiver.public_key,
        "receiver_secret": receiver.secret,
        "attacker_public": attacker.public_key,
    }
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    secret_file.write_text(json.dumps(keys, indent=2))
    secret_file.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 600
    return keys


def _request(invoice: Invoice, destination=None, amount=None, memo=None) -> PaymentRequest:
    return PaymentRequest(
        destination=destination or invoice.payee,
        amount_xlm=amount or invoice.amount_xlm,
        invoice=invoice,
        memo_hash_hex=memo if memo is not None else invoice.hash_hex(),
    )


def cmd_demo_live(args) -> int:
    from . import stellar_client as sc

    secret_file = Path(os.environ.get("ORBITGUARD_SECRET_FILE", DEFAULT_SECRET_FILE))
    keys = _load_or_create_keys(secret_file)
    audit = AuditLog(args.audit)
    print(f"testnet sender   : {keys['sender_public']}")
    print(f"testnet receiver : {keys['receiver_public']}  (allowlisted vendor)")
    print(f"testnet attacker : {keys['attacker_public']}  (NOT allowlisted)")
    print(f"secrets          : {secret_file} (mode 600, outside repo, never printed)")

    for label, pub in (("sender", keys["sender_public"]), ("receiver", keys["receiver_public"])):
        funded = sc.ensure_funded(pub)
        print(f"friendbot {label}: {'funded now' if funded else 'already funded'}"
              f"  balance={sc.balance_xlm(pub)} XLM")

    policy = Policy(
        allowlist=[keys["receiver_public"]],
        per_tx_cap_xlm="5",
        daily_cap_xlm="20",
        max_tx_per_day=10,
    )
    expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat().replace("+00:00", "Z")
    invoice = Invoice(
        invoice_id=f"INV-{datetime.now(timezone.utc):%Y%m%d%H%M%S}",
        payee=keys["receiver_public"],
        amount_xlm="2.5",
        description="AI agent API credits - December invoice",
        expires_at=expires,
    )
    print(f"\ninvoice {invoice.invoice_id}: 2.5 XLM -> vendor, hash={invoice.hash_hex()}")

    def run(label: str, req: PaymentRequest, execute: bool) -> dict:
        decision = evaluate(
            policy, req,
            spent_today_xlm=audit.spent_today_xlm(),
            tx_count_today=audit.tx_count_today(),
            paid_invoice_hashes=audit.paid_invoice_hashes(),
        )
        record = {
            "label": label, "requested_by": req.requested_by,
            "invoice_id": req.invoice.invoice_id, **decision.to_dict(),
            "tx_hash": None,
        }
        if decision.approved and execute:
            result = sc.pay_xlm(
                keys["sender_secret"], req.destination, req.amount_xlm,
                req.memo_hash_hex,
            )
            record["tx_hash"] = result["hash"]
            record["ledger"] = result.get("ledger")
        audit.append(record)
        status = "APPROVED" if decision.approved else "BLOCKED "
        print(f"[{status}] {label}")
        for r in decision.reasons:
            print(f"           - {r}")
        if record["tx_hash"]:
            print(f"           tx: {record['tx_hash']}")
            print(f"           https://stellar.expert/explorer/testnet/tx/{record['tx_hash']}")
        return record

    print("\n--- untrusted agent proposals ---")
    # 1. Prompt-injection payee swap: agent was tricked into paying attacker.
    run("agent pays attacker (payee swap)", _request(invoice, destination=keys["attacker_public"]), execute=False)
    # 2. Amount inflation above invoice + per-tx cap.
    run("agent inflates amount to 50 XLM", _request(invoice, amount="50"), execute=False)
    # 3. Memo binding broken (paying without the invoice hash).
    run("agent drops invoice memo binding", _request(invoice, memo="00" * 32), execute=False)
    # 4. The legitimate payment: matches invoice, allowlisted, within caps.
    legit = run("legit invoice payment 2.5 XLM", _request(invoice), execute=True)
    # 5. Replay of the same invoice must be blocked.
    run("agent replays same invoice", _request(invoice), execute=False)

    ok, msg = audit.verify()
    print(f"\naudit log: {args.audit}  verify: {msg}  ok={ok}")
    if legit["tx_hash"]:
        tx = sc.fetch_tx(legit["tx_hash"])
        print(f"horizon verify: successful={tx['successful']} ledger={tx['ledger']} "
              f"memo_type={tx.get('memo_type')} memo={tx.get('memo')}")
        print(f"receiver balance now: {sc.balance_xlm(keys['receiver_public'])} XLM")
    return 0 if ok and legit["tx_hash"] else 1


def cmd_check(args) -> int:
    policy = Policy.from_dict(json.loads(Path(args.policy).read_text()))
    data = json.loads(Path(args.request).read_text())
    invoice = Invoice(**data["invoice"])
    req = PaymentRequest(
        destination=data["destination"], amount_xlm=str(data["amount_xlm"]),
        invoice=invoice, memo_hash_hex=data.get("memo_hash_hex", invoice.hash_hex()),
        requested_by=data.get("requested_by", "ai-agent"),
    )
    audit = AuditLog(args.audit)
    decision = evaluate(
        policy, req, spent_today_xlm=audit.spent_today_xlm(),
        tx_count_today=audit.tx_count_today(),
        paid_invoice_hashes=audit.paid_invoice_hashes(),
    )
    audit.append({"label": "check", "invoice_id": invoice.invoice_id,
                  **decision.to_dict(), "tx_hash": None})
    print(json.dumps(decision.to_dict(), indent=2))
    return 0 if decision.approved else 2


def cmd_audit(args) -> int:
    audit = AuditLog(args.audit)
    ok, msg = audit.verify()
    for e in audit.entries():
        print(json.dumps(e, sort_keys=True))
    print(f"verify: {msg} ok={ok}", file=sys.stderr)
    return 0 if ok else 1


def cmd_serve(args) -> int:
    from .web import serve
    serve(port=args.port, audit_path=args.audit, policy_path=args.policy)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="orbitguard")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo-live", help="end-to-end Stellar testnet demo")
    d.add_argument("--audit", default=str(DEFAULT_AUDIT))
    d.set_defaults(fn=cmd_demo_live)
    c = sub.add_parser("check", help="dry-run a payment request")
    c.add_argument("--policy", default="policy.example.json")
    c.add_argument("--request", default="request.example.json")
    c.add_argument("--audit", default=str(DEFAULT_AUDIT))
    c.set_defaults(fn=cmd_check)
    a = sub.add_parser("audit", help="verify + print audit log")
    a.add_argument("--audit", default=str(DEFAULT_AUDIT))
    a.set_defaults(fn=cmd_audit)
    s = sub.add_parser("serve", help="web UI (evaluate-only, never signs)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--audit", default=str(DEFAULT_AUDIT))
    s.add_argument("--policy", default="policy.example.json")
    s.set_defaults(fn=cmd_serve)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
