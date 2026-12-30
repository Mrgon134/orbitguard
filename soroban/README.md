# OrbitGuard policy contract (Soroban)

On-chain mirror of the off-chain OrbitGuard policy engine, with custody:
the contract holds the payment token (native XLM SAC), so a payment that
violates policy cannot execute at all. Anyone (e.g. the AI agent) may
call `pay`; the worst a caller can do is trigger the exact registered
payment to the exact allowlisted vendor, once. No withdrawal path.

Rules on every `pay`: allowlist, per-tx cap, exact invoice binding
(SHA-256 invoice hash + payee + amount registered by admin beforehand),
replay protection (paid hash is burned before transfer).

## Live on Stellar testnet (2026-12-27)

| | |
|---|---|
| Contract ID | `CDHW6RNU5WFJSWF6KCWXIOU4KI7EWRBQFHRRZSR4X76FD3KUQ235YIQN` |
| Explorer | https://stellar.expert/explorer/testnet/contract/CDHW6RNU5WFJSWF6KCWXIOU4KI7EWRBQFHRRZSR4X76FD3KUQ235YIQN |
| Wasm hash | `2e095d1702667918fe390fc178ad207d767b18541f2a4ac8df46455db72a37ea` (4,694 bytes) |
| Admin (throwaway testnet) | `GBTKZJCKQ35AGVR44UBXFAV2EUW7UNBFV3FYS2XKZ3UA5GQKUO3J7IIS` |
| Vendor (allowlisted) | `GDD44Y763YAFLCFIB5FLJC2I7B5EGO6CCU643W32Q5BCVOHYB3IL3AEY` |
| Policy | 10 XLM per-tx cap, native XLM SAC `CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC` |
| Invoice | `INV-20261227-SOROBAN-1`, 2.5 XLM, hash `b4767a4bcd39c26e040e8142e9bf261a54c1cb77b03484246f77932d7541eb13` |

Transactions (all testnet, successful):

| Step | Tx |
|---|---|
| Upload wasm | `a7c45a5b9dfcec19a594b73f8305091e541bb904ae2853d15d91850501f402ed` |
| Create contract | `8bbfdfacb437805c20453abd941c76eb412d2cee4b2fc5228eaf66453d93cee0` |
| init (cap 10 XLM) | `9df9c2003666bd4d8d4d4dc779792903489d0eea79e45f90da385d91b6b9d562` |
| set_allowlist(vendor) | `44bdeede2b8eddbc3fd5d520fe97fcafcfbbaae499d15eda45270c5b8ef6856b` |
| register_invoice | `6b12b1af0080937e97f8f4ea9ba7096998f141364f73c8880b615c30ceb6a718` |
| Fund custody 5 XLM | `03a7423b3a2216ec4049d99bd8699e87a36fd2cf5c8fdf007e8c2b6b86a6531c` |
| **pay legit 2.5 XLM** | `cbd9688c7372869d96a9b12b59913d7f5f925f0088527b5d93e59412cbbd8aef` (ledger 6472549) |

Blocked live (simulation reverted, never submitted): payee-swap to a
non-allowlisted address (`NotAllowlisted`), 50 XLM amount inflation
(`OverCap`), and replay of the paid invoice (`AlreadyPaid`). Vendor
balance after: 10,002.5 XLM (friendbot 10,000 + exactly one 2.5 payment),
verified on Horizon.

## Build / test

Requires Rust + `wasm32v1-none` target; soroban-sdk 30.1.0.

```bash
cargo test            # 4 tests: legit-once, payee-swap, inflation, unknown invoice
stellar contract build
```

Honest scope: testnet only; admin is a single throwaway key (production
would be multisig/smart-account); daily cap + expiry stay in the
off-chain engine for now.
