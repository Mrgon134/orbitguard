"""Evaluate-only web UI (stdlib http.server, no framework).

Deliberately cannot sign or submit payments: the browser surface can only
ask "would policy approve this?" and read the audit log. Signing stays in
the local CLI process that holds the key. That separation is the product.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .audit import AuditLog
from .policy import Invoice, PaymentRequest, Policy, evaluate

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OrbitGuard - AI-agent payment firewall for Stellar</title>
<style>
body{font-family:system-ui,sans-serif;max-width:880px;margin:2rem auto;padding:0 1rem;background:#0b1020;color:#e8ecf8}
.card{background:#141b33;border:1px solid #2a3560;border-radius:12px;padding:1rem 1.25rem;margin:1rem 0}
input{width:100%;padding:.5rem;margin:.25rem 0 .75rem;border-radius:8px;border:1px solid #2a3560;background:#0b1020;color:#e8ecf8;box-sizing:border-box}
button{background:#5b8cff;color:#fff;border:0;padding:.6rem 1.2rem;border-radius:8px;cursor:pointer;font-weight:600}
.ok{color:#4ade80}.bad{color:#f87171}code{word-break:break-all}table{width:100%;border-collapse:collapse;font-size:.85rem}
td,th{border-bottom:1px solid #2a3560;padding:.4rem;text-align:left;vertical-align:top}
</style></head><body>
<h1>🛰️ OrbitGuard</h1>
<p>Policy firewall between an AI agent and a Stellar wallet. The agent
proposes; OrbitGuard checks allowlist, caps, invoice-hash binding and
replay — then, and only then, the local signer pays on testnet.
This page can evaluate and audit. It <b>cannot sign</b>.</p>
<div class="card"><h2>Evaluate a proposed payment (dry run)</h2>
<label>Destination (G...)</label><input id="dest">
<label>Amount (XLM)</label><input id="amount" value="2.5">
<label>Invoice payee (G...)</label><input id="payee">
<label>Invoice amount (XLM)</label><input id="invamount" value="2.5">
<button onclick="run()">Evaluate against policy</button>
<pre id="out"></pre></div>
<div class="card"><h2>Audit log (hash-chained)</h2><div id="audit">loading…</div></div>
<script>
async function run(){
  const body={destination:dest.value,amount_xlm:amount.value,
    invoice:{invoice_id:"INV-WEB-1",payee:payee.value,amount_xlm:invamount.value,
      description:"web demo invoice",expires_at:"2099-01-01T00:00:00Z",asset:"native"}};
  const r=await fetch("/api/evaluate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const d=await r.json();
  out.innerHTML=(d.approved?'<span class="ok">APPROVED</span>':'<span class="bad">BLOCKED</span>')+"\\n"+JSON.stringify(d,null,2);
  loadAudit();
}
async function loadAudit(){
  const d=await (await fetch("/api/audit")).json();
  audit.innerHTML="<p>chain: "+d.verify+"</p><table><tr><th>#</th><th>label</th><th>decision</th><th>amount</th><th>tx</th></tr>"+
    d.entries.map(e=>"<tr><td>"+e.seq+"</td><td>"+(e.label||"")+"</td><td class='"+(e.approved?"ok":"bad")+"'>"+
    (e.approved?"APPROVED":"BLOCKED")+"</td><td>"+e.amount_xlm+" XLM</td><td><code>"+(e.tx_hash||"-")+"</code></td></tr>").join("")+"</table>";
}
loadAudit();
// Demo links: ?dest=G...&payee=G...&amount=2.5&invamount=2.5&run=1
// prefills the form (and evaluates immediately with run=1), so a judge
// can open a pre-baked BLOCKED or APPROVED scenario in one click.
const q=new URLSearchParams(location.search);
if(q.get("dest"))dest.value=q.get("dest");
if(q.get("payee"))payee.value=q.get("payee");
if(q.get("amount"))amount.value=q.get("amount");
if(q.get("invamount"))invamount.value=q.get("invamount");
if(q.get("run")==="1")run();
</script></body></html>"""


def make_handler(audit_path: str, policy_path: str):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            route = self.path.split("?", 1)[0]
            if route == "/":
                self._send(200, PAGE, "text/html; charset=utf-8")
            elif route == "/api/audit":
                audit = AuditLog(audit_path)
                ok, msg = audit.verify()
                self._send(200, json.dumps(
                    {"verify": msg, "ok": ok, "entries": audit.entries()}))
            elif route == "/api/policy":
                p = Path(policy_path)
                self._send(200, p.read_text() if p.exists() else "{}")
            else:
                self._send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            if self.path != "/api/evaluate":
                return self._send(404, json.dumps({"error": "not found"}))
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                policy = Policy.from_dict(json.loads(Path(policy_path).read_text()))
                invoice = Invoice(**data["invoice"])
                req = PaymentRequest(
                    destination=data["destination"],
                    amount_xlm=str(data["amount_xlm"]), invoice=invoice,
                    memo_hash_hex=data.get("memo_hash_hex", invoice.hash_hex()),
                )
                audit = AuditLog(audit_path)
                decision = evaluate(
                    policy, req, spent_today_xlm=audit.spent_today_xlm(),
                    tx_count_today=audit.tx_count_today(),
                    paid_invoice_hashes=audit.paid_invoice_hashes(),
                )
                self._send(200, json.dumps(decision.to_dict()))
            except Exception as exc:  # surface, never crash the demo
                self._send(400, json.dumps({"error": str(exc)}))

        def log_message(self, *a):  # quiet
            pass

    return Handler


def serve(port: int = 8765, audit_path: str = "orbitguard-audit.jsonl",
          policy_path: str = "policy.example.json") -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(audit_path, policy_path))
    print(f"OrbitGuard UI: http://127.0.0.1:{port}  (evaluate-only, never signs)")
    server.serve_forever()
