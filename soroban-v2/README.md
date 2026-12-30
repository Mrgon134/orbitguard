# OrbitGuard policy contract v2 (Soroban)

Blue-green successor to `../soroban/` (v1, untouched). v2 closes the two
rules that were off-chain only in v1: **daily cap** and **invoice expiry**,
enforced on-chain with custody of the payment token (native XLM SAC).

Rules on every `pay`: allowlist, per-tx cap, exact invoice binding
(SHA-256 invoice hash + payee + amount registered by admin), expiry
(ledger timestamp <= registered `expires_at`), replay burn, daily cap
(total per UTC day `timestamp/86400` <= daily cap, `checked_add`,
zero/negative amounts rejected). Anyone may call `pay`; the worst a
caller can do is trigger the exact registered payment to the exact
allowlisted vendor, once, before expiry, inside both caps. No withdrawal.

Known boundary: calendar-day cap can burst across midnight (cap at 23:59
+ cap at 00:01). Rolling window is roadmap. Persistent entries have
Soroban TTL/archival; production must extend TTLs.

## Live on Stellar testnet (2026-12-30)

| | |
|---|---|
| Contract ID | `CDDXPXU3FITE56PKOBAXOCYE7QMUEJEYA533REG6FLF5B6367IKLK4QQ` |
| Explorer | https://stellar.expert/explorer/testnet/contract/CDDXPXU3FITE56PKOBAXOCYE7QMUEJEYA533REG6FLF5B6367IKLK4QQ |
| Wasm hash | `505bf3695f8b989d9be1c8c676ae9eee9fb6675e53a6ae6642fa5c76fd2bd084` (5,991 bytes) |
| Policy | 10 XLM per-tx cap, 3 XLM daily cap, native XLM SAC `CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC` |
| Admin / vendor | `GBTKZJCKQ35AGVR44UBXFAV2EUW7UNBFV3FYS2XKZ3UA5GQKUO3J7IIS` / `GDD44Y763YAFLCFIB5FLJC2I7B5EGO6CCU643W32Q5BCVOHYB3IL3AEY` |

Transactions (all testnet, successful): upload
`6ff41ed39462ca7464a951e9e3565e233a173cd0259ef72debe1ddb5eb030a41`,
create `ecc33d54b6836094a062d97f3c03c7ecff7fa51153b598906f2b825251749a88`,
init `b0b0d284a6bbfeb15d5d3b0ce94be167e60658018ff6b54b814883e4ad268b61`,
allowlist `30016b883eb0f6a3a40cfacd9b6511e981eca8c276ade58454afae51e3cb5af9`,
register invoices `dc1791d2…4900`, `bb15b4eb…5606`, `27367e6b…dda4`,
fund custody 5 XLM
`0c0dd6754833b4bb2ccf5c687f5ca5e3820a746e6570aba07c46115977c5249f`,
**legit pay 2.5 XLM
`ee06eef4c89b79c2410db763cbbe032866d78f76881a6aca3e6151bbf472639d`**
(ledger 6519710; vendor balance 10,002.5 -> 10,005.0 XLM, Horizon-verified).

Blocked live in simulation with named contract errors: payee-swap
`NotAllowlisted` (#3), 50 XLM inflation `OverCap` (#4), expired invoice
`InvoiceExpired` (#10), replay `AlreadyPaid` (#7), second invoice
breaching daily cap 2.5 + 1.0 > 3.0 `OverDailyCap` (#9).
`spent_on(today)` = 25,000,000 stroops, `daily_cap()` = 30,000,000.

## Build / test

Requires Rust + `wasm32v1-none` + stellar-cli 30.x; soroban-sdk 30.1.0.

```bash
cargo test            # 6 tests incl. daily-cap + expiry
stellar contract build
```

Honest scope: testnet only; single throwaway admin key (production:
multisig/smart-account); invoice issuer signatures roadmap.
