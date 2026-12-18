# The Papertrade helper

`scripts/papertrade.py`, run as
`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" <command>`. Stdlib
only; never read, retype or edit it. `--owner` is optional everywhere: left out, the helper reads
the wallet in play from `bevo-wallet signer` (the owner's main wallet in a chat, a duty's own wallet
in a duty). A duty never passes it.

It prints one JSON object on stdout, `"ok": true` first. Exit `1`: refused or unreachable, with
`{"ok": false, "error": {...}}` on stdout and one line `error: ...` on stderr, written for the
owner. Exit `2`: the command line was wrong.

## Commands

| Command | Does |
| --- | --- |
| `markets` | the markets Papertrade lists: `openable`, `maxLeverage`, `maxPositionUsd`, `markPrice` (Hyperliquid's mid), the minimums `minMarginUsd` / `minPositionUsd`, `winFeeRate` (the share of a winning close's gain Papertrade keeps), and `longRoomUsd` / `shortRoomUsd`, the room left under each side's open-interest cap |
| `account` | the balance, open positions, deposit address, withdrawal limits, PAPER and the session key's state (`references/account.md`) |
| `status` | the session key's state alone |
| `setup --key K` | the card that registers Butler's session key, or registers it again to renew (`references/session-key.md`) |
| `deposit-plan [--amount N] [--target N]` | the least to send so a deposit is credited (`sendAtLeastUsd`), counting USDC already waiting at the deposit address and the one-time 1 USDC fee to open it, with `why` to say. `--target`: the least so that much is available once it lands. `--amount`: refuses an amount that would sit uncredited or land short |
| `deposit --amount N [--target N] --key K` | the same checks, then the `card` line, `scripts/deposit.py`: it runs one `acp trade` from Base to the deposit address on Hyperliquid (1337), prints what `acp` printed, and on a Butler with live activities adds one line, `liveActivity` and `next` |
| `deposit-check` | internal: run only by the deposit's live card watcher, never by hand. Reads Papertrade's cashflows and the USDC at the deposit address, never signs, files or writes anything, and prints `{"updates", "final"}` |
| `quote --market M --side S --margin N --leverage N` | every check an open makes, signing nothing: `positionUsd`, `wipedOutAtMovePct`, `wipedOutNearPrice` (about), `markPrice`, `badCase` (the sentence to say), `warnings` |
| `open ... --key K` | the same checks, then the card for the open |
| `open-pair --market M --margin N --leverage N [--first long|short] --key K` | a farm cycle: one card for a long and a short of the same size, which `confirm` sends back to back so both take the same price. The first leg refused opens nothing; the second refused leaves the first open and says so (`refused`) |
| `close (--ids A,B | --market M | --all) --key K` | the card to close up to 12 positions |
| `withdraw (--amount N | --all) --key K [--another]` | the card for a withdrawal to the wallet's own Hyperliquid account. `--all`: everything free, to USDC's last unit, less any activation fee. Refused while another withdrawal card waits under a different key, or Papertrade lists a withdrawal neither settled nor failed; `--another` sends it anyway, only once the owner has heard that |
| `staking` | PAPER in the wallet and staked, rewards to claim, the minimum stake, and `stakeNote` / `unstakeNote` / `claimNote` (`references/staking.md`) |
| `stake` / `unstake (--amount N | --all) --key K`, `claim --key K` | the card for each |
| `confirm --key K --signature S` | carries out what the card under `K` showed, only with that wallet's signature over it, and sends it to Papertrade once |
| `intent --key K` | what became of the action confirmed under `K`: its `intentId` and `stillQueued` |
| `intents [--intent ID]` | Papertrade's queue for the wallet |
| `history [--limit N]` | closed positions, newest first, with Papertrade's own `pnlUsd` and a `summary` (`references/account.md`) |
| `cashflows [--limit N]` | deposits and withdrawals with their `status`; a withdrawal is done at `settled` |
| `farm-quote --market M --margin N --leverage N --move PCT --budget N` | the farm ticket (`references/farm.md`), signing nothing: a cycle's cost, the PAPER it mints by Papertrade's own curve on today's supply, and `farmWallet`, where the farm should run |
| `ready --need N [--deposit N] --key K` | a duty's setup, one step a run (`references/duty.md`) |
| `config [--refresh]` | Papertrade's contract addresses, checked on-chain |

## Cards

Every action answers `needsApproval: true` with a `card` line, a `check` line and a `confirm` line.
Two kinds:

- **Papertrade's own signature** (`setup`, `withdraw`, `stake`, `unstake`, `claim`): the wallet
  signs Papertrade's typed data on chain 999; the reading is computed from the signed fields.
- **The skill's own card** (`open`, `close`): the wallet signs a `papertrade.xyz` approval on
  chain 8453 that no contract ever executes, titled "papertrade.xyz asks: <summary>" in the owner's
  language. `confirm` rebuilds every field it showed and refuses on any difference; only then does
  the session key sign the open or close.

In a duty whose wallet signs by itself, the helper signs and confirms at once, with no card.

## Its files

| File | Is |
| --- | --- |
| `scripts/papertrade.py` | the helper: every command above |
| `scripts/papertrade_sign.py` | keccak, secp256k1 and EIP-712, imported by the helper |
| `scripts/deposit.py` | a chat deposit's `card` line: checks the deposit address is the one Papertrade gave the wallet, runs the `acp trade`, then starts the live card |
| `scripts/vault.mjs` | asks Butler's vault to make the session key, sign with it and drop it, and reads and writes the session's address; run by the helper only, it prints nothing |
| `scripts/portfolio.py` | Butler's Platforms sync, read-only (`SKILL.md`, Portfolio) |
| `scripts/venue.py` | Butler's teardown of a duty wallet's Papertrade account (`references/duty.md`) |

## What it keeps, and where

| File | Holds |
| --- | --- |
| the vault, `papertrade.<wallet>` | the session key, which never leaves the vault, and its address (`references/session-key.md`) |
| `~/.papertrade/transit.json` | money moving into or out of each wallet's account, so a deposit keeps one id until credited and a finished move stays listed 30 minutes |
| `~/.papertrade/config-v2.json` | Papertrade's contract addresses, checked on-chain, for a day |
| `~/.papertrade/pending-*.json` | an action waiting for its card's signature, and once sent, the exact signed request |
| `~/.papertrade/intents.json` | what each key sent, for `intent --key` and a `confirm` run again |
| `~/.papertrade/withdraw-keys.json` | for each `venue.py withdraw --idempotency-key`, the closes and withdrawals sent under it, so a run again never sends them twice; entries unused for 90 days are dropped |
| `~/.papertrade/nonce.json`, `paper-nonce.json` | the last nonces handed out, so two cards never share one |
| `~/.papertrade/ready.json`, `flows.json` | a duty's setup steps, and which deposits and withdrawals have refreshed the Platforms tab; entries unused for 90 days are dropped |
| `/tmp/pt-<id>-typed.json`, `/tmp/pt-<id>-reading.json` | one card's typed data and reading, for its `card` line; never edit them |

`config` checks the Exchange on-chain (its session-key manager must point back to it, and the
signing domain must match) and PAPER staking the same way. A failure there means Papertrade changed
its contracts; stop. A PAPER failure is kept as `paperProblem` and refuses only staking.

After anything that changes the balance at Papertrade (an open or close that landed, a claim, a
withdrawal sent, and the first read that sees a deposit credited or a withdrawal settled), the
helper refreshes the owner's Platforms tab in the background (`bevo-platforms sync --venue
papertrade-xyz --wallet <wallet>`). Best effort: the hourly sync covers a miss.
