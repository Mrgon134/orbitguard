"""Hash-chained append-only audit log (JSON Lines).

Each entry embeds the SHA-256 of the previous entry, so editing or
deleting history breaks the chain and `verify()` fails. The log is also
the source of truth for daily-cap accounting and replay protection.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

GENESIS = "0" * 64


def _entry_hash(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "entry_hash"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text().splitlines()
            if line.strip()
        ]

    def append(self, record: dict) -> dict:
        entries = self.entries()
        entry = {
            "seq": len(entries),
            "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "prev_hash": entries[-1]["entry_hash"] if entries else GENESIS,
            **record,
        }
        entry["entry_hash"] = _entry_hash(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return entry

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        for i, entry in enumerate(self.entries()):
            if entry.get("seq") != i:
                return False, f"seq gap at entry {i}"
            if entry.get("prev_hash") != prev:
                return False, f"prev_hash mismatch at entry {i}"
            if _entry_hash(entry) != entry.get("entry_hash"):
                return False, f"entry_hash mismatch at entry {i} (tampered?)"
            prev = entry["entry_hash"]
        return True, f"chain ok ({len(self.entries())} entries)"

    # -- accounting derived from the log ------------------------------------
    def _today_approved(self, now: datetime | None = None) -> list[dict]:
        today = (now or datetime.now(timezone.utc)).date().isoformat()
        return [
            e
            for e in self.entries()
            if e.get("approved") and str(e.get("ts", "")).startswith(today)
        ]

    def spent_today_xlm(self, now: datetime | None = None) -> Decimal:
        return sum(
            (Decimal(str(e["amount_xlm"])) for e in self._today_approved(now)),
            Decimal("0"),
        )

    def tx_count_today(self, now: datetime | None = None) -> int:
        return len(self._today_approved(now))

    def paid_invoice_hashes(self) -> set[str]:
        return {
            e["invoice_hash"]
            for e in self.entries()
            if e.get("approved") and e.get("tx_hash")
        }
