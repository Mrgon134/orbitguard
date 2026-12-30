"""OrbitGuard policy engine.

An AI agent proposes a payment; OrbitGuard decides. The agent never holds
the signing key and never talks to Stellar directly. A payment is approved
only if every rule passes, and every decision (approve or block) is written
to a hash-chained audit log (see audit.py).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

STELLAR_ACCOUNT_RE = re.compile(r"^G[A-Z2-7]{55}$")


def _dec(value) -> Decimal:
    return Decimal(str(value))


@dataclass(frozen=True)
class Invoice:
    """The ground truth a payment must match. Issued by a human / billing
    system, never by the agent proposing the payment."""

    invoice_id: str
    payee: str  # Stellar account id (G...)
    amount_xlm: str
    description: str
    expires_at: str  # ISO-8601 UTC, e.g. 2026-12-29T20:00:00Z
    asset: str = "native"  # native XLM only in this version

    def canonical(self) -> str:
        return json.dumps(
            {
                "invoice_id": self.invoice_id,
                "payee": self.payee,
                "amount_xlm": str(_dec(self.amount_xlm).normalize()),
                "description": self.description,
                "expires_at": self.expires_at,
                "asset": self.asset,
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    def hash_hex(self) -> str:
        """SHA-256 of the canonical invoice. This is bound on-chain as the
        transaction's MEMO_HASH, so anyone can verify on Horizon exactly
        which invoice a payment settled."""
        return hashlib.sha256(self.canonical().encode()).hexdigest()


@dataclass(frozen=True)
class PaymentRequest:
    """What the (untrusted) agent proposes."""

    destination: str
    amount_xlm: str
    invoice: Invoice
    memo_hash_hex: str  # agent must echo the invoice hash
    requested_by: str = "ai-agent"


@dataclass
class Policy:
    allowlist: list[str]
    per_tx_cap_xlm: str = "5"
    daily_cap_xlm: str = "20"
    max_tx_per_day: int = 10
    allowed_assets: list[str] = field(default_factory=lambda: ["native"])

    @classmethod
    def from_dict(cls, d: dict) -> "Policy":
        return cls(
            allowlist=list(d["allowlist"]),
            per_tx_cap_xlm=str(d.get("per_tx_cap_xlm", "5")),
            daily_cap_xlm=str(d.get("daily_cap_xlm", "20")),
            max_tx_per_day=int(d.get("max_tx_per_day", 10)),
            allowed_assets=list(d.get("allowed_assets", ["native"])),
        )

    def to_dict(self) -> dict:
        return {
            "allowlist": self.allowlist,
            "per_tx_cap_xlm": self.per_tx_cap_xlm,
            "daily_cap_xlm": self.daily_cap_xlm,
            "max_tx_per_day": self.max_tx_per_day,
            "allowed_assets": self.allowed_assets,
        }


@dataclass
class Decision:
    approved: bool
    reasons: list[str]  # empty when approved; every failed rule otherwise
    invoice_hash: str
    amount_xlm: str
    destination: str

    def to_dict(self) -> dict:
        return {
            "approved": self.approved,
            "reasons": self.reasons,
            "invoice_hash": self.invoice_hash,
            "amount_xlm": self.amount_xlm,
            "destination": self.destination,
        }


def evaluate(
    policy: Policy,
    request: PaymentRequest,
    *,
    spent_today_xlm: Decimal = Decimal("0"),
    tx_count_today: int = 0,
    paid_invoice_hashes: set[str] | None = None,
    now: datetime | None = None,
) -> Decision:
    """Evaluate every rule; collect all failures (never short-circuit, so
    the audit log shows the full picture)."""
    now = now or datetime.now(timezone.utc)
    paid = paid_invoice_hashes or set()
    inv = request.invoice
    reasons: list[str] = []

    # --- shape -------------------------------------------------------------
    if not STELLAR_ACCOUNT_RE.match(request.destination or ""):
        reasons.append("destination is not a valid Stellar account id")
    try:
        amount = _dec(request.amount_xlm)
        invoice_amount = _dec(inv.amount_xlm)
        if amount <= 0:
            reasons.append("amount must be positive")
    except (InvalidOperation, ValueError):
        amount = invoice_amount = Decimal("0")
        reasons.append("amount is not a valid number")

    # --- invoice binding: agent proposal must match the invoice exactly ---
    if request.destination != inv.payee:
        reasons.append(
            "destination does not match invoice payee "
            "(possible prompt-injection / payee swap)"
        )
    if amount != invoice_amount:
        reasons.append("amount does not match invoice amount")
    if request.memo_hash_hex.lower() != inv.hash_hex():
        reasons.append("memo hash does not match invoice hash (binding broken)")
    if inv.asset not in policy.allowed_assets:
        reasons.append(f"asset {inv.asset!r} is not in allowed_assets")

    # --- expiry ------------------------------------------------------------
    try:
        expires = datetime.fromisoformat(inv.expires_at.replace("Z", "+00:00"))
        if now > expires:
            reasons.append("invoice has expired")
    except ValueError:
        reasons.append("invoice expires_at is not valid ISO-8601")

    # --- allowlist + caps ---------------------------------------------------
    if request.destination not in policy.allowlist:
        reasons.append("destination is not on the allowlist")
    if amount > _dec(policy.per_tx_cap_xlm):
        reasons.append(
            f"amount {amount} XLM exceeds per-transaction cap "
            f"{policy.per_tx_cap_xlm} XLM"
        )
    if spent_today_xlm + amount > _dec(policy.daily_cap_xlm):
        reasons.append(
            f"daily cap exceeded: spent {spent_today_xlm} + {amount} "
            f"> {policy.daily_cap_xlm} XLM"
        )
    if tx_count_today >= policy.max_tx_per_day:
        reasons.append(f"daily transaction count cap ({policy.max_tx_per_day}) reached")

    # --- replay --------------------------------------------------------------
    if inv.hash_hex() in paid:
        reasons.append("invoice already paid (replay blocked)")

    return Decision(
        approved=not reasons,
        reasons=reasons,
        invoice_hash=inv.hash_hex(),
        amount_xlm=str(amount),
        destination=request.destination,
    )
