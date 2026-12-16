# butler-skill-outcome-xyz

Butler skill for Outcome.xyz prediction markets (Hyperliquid HIP-4). This repository is the
**only** place Butler learns Outcome.xyz and Hyperliquid: bevo-server and the container hold
no venue knowledge. They provide a generic signer (`BEVO_SIGNER`, backed by `bevo-wallet`)
for the owner's or a duty's wallet; the agent (trading) key is the Butler's own, kept in its
private vault (`references/credentials.md`).

## Layout

| Path | What |
| --- | --- |
| `SKILL.md` | The playbook the model follows (hub standard: seven sections, 12,000-char body) |
| `references/commands.md` | Every script's flags, statuses, output fields and error codes |
| `references/outcome-sdk.md` | HIP-4 / Outcome.xyz concepts and which SDK call each script makes |
| `references/hyperliquid-sdk.md` | Deposit, withdraw, perps vs spot, agent keys, nonces |
| `references/credentials.md` | The trading key: vault item, bootstrap order, renewal, revoke, recovery |
| `references/deposit.md` | Moving USDC into Hyperliquid (acp's move first, `deposit.mjs` fallback) and out |
| `references/duty.md` | Funding a duty wallet, wallet scope, ticks, the close sweep |
| `references/steps.md` | Status routing, trading-key and retire detail, portfolio commands |
| `references/failures.md` | What to do for every `error.code` |
| `references/actions.md` | What each script signs, cards, revoke placeholder |
| `scripts/*.mjs`, `scripts/lib/common.mjs`, `scripts/lib/closeout.mjs` | The only code that touches the venues; one JSON envelope per run |
| `package.json`, `package-lock.json` | Pinned `@outcome.xyz/hip4` 1.3.0, `@nktkas/hyperliquid` 0.33.3, `viem`; at the skill root, never under `scripts/` |
| `dev/` | Local signer for mainnet tests from a Mac (`dev/README.md`); not published |

Flow: `status` → `deposit` → `setup_agent [--rotate]` → `ensure_spot` → `place_bet` /
`cancel`; exit: `withdraw` (to the same wallet; `ensure_perps` first when the money sits
in spot), then `revoke_agent`; reads `markets`, `account`, `portfolio`. Duty-wallet teardown: `venue`
(`precheck` / `withdraw [--idempotency-key <key>]`), run by the Butler; withdraw answers `empty`,
`withdrawalSent: 0` (it never transfers) and `holdUntil` (unix seconds, the latest future expiry of
a kept bet that has not expired). Needs a container whose signer
exports `AGENT_KEY_STORE = 'vault'` (else `SIGNER_OUTDATED`). Unit tests (no network): `npm test`.

## Notices

`portfolio.mjs` tells the owner only what happens later and settles their money (butler-skills
`SKILL_STANDARD.md` "What deserves a notice"). Fills, partial fills, cancels and expiries of orders
are never notices: they are the chat reply or need nothing from the owner.

| Event | Why it is told | Key |
| --- | --- | --- |
| A bet settled (won, lost or split payout) | Every settlement is told: it is the final result of money the owner put in | `settled:<market id>` (`preview:settled:<market id>` in preview) |

`awakeUntil` keeps the Butler up while a bet is held, until its market's expiry plus 6 hours (at most 30 days). With
`BEVO_NOTICE_PREVIEW=1` the recent real settlements are told again under `preview:` keys. A notice carries
`placedFrom` (the duty or chat that placed the bet) when `bet.mjs` / `place_bet.mjs` recorded it under
`$BEVO_SKILL_DATA_DIR/outcome-xyz/placed-from/`.

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit by `acp` (USDC from any chain of the wallet to Hyperliquid) | `acp trade ... --chain-out 1337` in `bet.mjs`, run by a chat bet and by the outcome-bet duty's own run (`duty.py` calls `bet.mjs`); the same command is only suggested by `status.mjs` for the owner | 1-2 minutes; acp credits about the amount minus 0.2 USDC | It does not track the transfer: `bet.mjs` returns `depositing` and each rerun reads `status.mjs` until Hyperliquid shows the cash. In flight it is counted nowhere: this skill reports `inTransitUsd: 0` and bevo-server's Hyperliquid read shows only balances already credited |
| Deposit by `deposit.mjs` (Arbitrum USDC to Hyperliquid Bridge2) | `deposit.mjs`, signed by the owner's main wallet (a card); never run by a duty | About 1 minute | `deposit.mjs` polls Hyperliquid's ledger and balance for 40 s, else returns `deposit_pending`; `--resume <key>` re-checks and never sends twice. In flight it is counted only by that status, not by `inTransitUsd` or bevo-server |
| Withdrawal (Hyperliquid to the wallet's own Arbitrum address) | `withdraw.mjs` (`withdraw3`), signed by the owner's main wallet (a card); never run by a duty | About 5 minutes; a 1 USDC fee is taken | `withdraw.mjs` waits 15 s for Hyperliquid's ledger entry and returns `withdraw_pending` with `hlConfirmed`; `--resume <key>` re-checks. A new key is refused while another saved withdrawal of the wallet has not finished (`--another` overrides). Arrival on Arbitrum is not checked; the amount is counted nowhere in flight |
| Spot and perps move inside the account | `ensure_spot.mjs` (run by `bet.mjs`, so by a duty's own run) and `ensure_perps.mjs` (chat, before a withdrawal), agent-key `agentSendAsset` | Instant, one account | The call returns after Hyperliquid accepts it and `ensure_perps.mjs` re-reads the balances; nothing leaves the account, so no in-flight amount |
| Teardown withdraw (`venue.mjs withdraw`) | none: it only cancels open orders and sells shares, and never transfers; the cash stays in the account | none | Not applicable |

Outcome lives inside the wallet's Hyperliquid account, so a bet buy or sell settles in the same call and
orders only reserve cash inside that account. Deposits and withdrawals move Hyperliquid's cash, which
bevo-server reads as Hyperliquid's own row, so `closeOut` (and precheck) report `moves: []`,
`inTransitUsd: 0` and `freeUsd: 0`; the skill never counts a deposit or withdrawal in flight.

`closeOut.steps` lists what `venue.mjs withdraw --all` still has to do: `cancel_orders`, then
`close_positions` (no `withdraw` row: the teardown never transfers). A market that has ended pays out at
settlement; its shares stay in `closeOut.positions` with their `expiresAt`, `closable: false`, until
Hyperliquid credits the payout, and the teardown keeps them as `position_kept`. `holdUntil` is the latest
expiry among bets the close rule cannot sell yet that have not expired. `portfolio.mjs` shows the
settlement as a notice.

## Publishing notes

- The hub publishes `SKILL.md`, `references/**/*.md`, `scripts/**/*.mjs` and the root
  `package.json` / `package-lock.json` (butler-skills `SKILL_STANDARD.md`); `README.md`,
  `CHANGELOG.md`, `test/` and `dev/` stay in the repo.
- Validate with `python3 <butler-skills>/scripts/validate.py --standalone <a copy without node_modules>`.
- Bump `version` and add a `CHANGELOG.md` entry for every change, and bump the `ref` in
  `butler-skills/skills.json` in the same change-set.

## Related skills

| Package | What it covers |
| --- | --- |
| `butler-skill-polymarket-web` | Polymarket via browser automation |
| `butler-skill-variational` | Variational Omni perps |

## Secret scan

Every commit runs `.githooks/secret-scan.sh` (enable it once with `git config core.hooksPath .githooks`, which `npm install` does for you; needs `brew install gitleaks`), and CI runs the same check on every push and PR. It blocks credential files, provider tokens, wallet private keys for any chain and seed phrases. What it checks and how to add an exception: bevo-server `docs/secret-scan.md`.
