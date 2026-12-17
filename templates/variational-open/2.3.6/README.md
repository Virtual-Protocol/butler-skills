Opens one Variational position from the duty's own wallet and holds it. It is the only way a
duty signs up, deposits or opens on Variational: hand-written duty code that calls `signup`,
`deposit`, `open` or `tpsl` is refused at filing. It needs the `variational` skill installed:
deleting the duty runs that skill's teardown, which closes the position and brings the money home.

```text
read → sign up (only if the read says "Account: none yet") → read → Base USDC to Arbitrum
→ deposit once → read the balance → open → done
```

## Filing

```json
{"recipe": "variational-open@2.3.4", "params": {"MARKET": "ETH", "SIDE": "long", "LEVERAGE": 1},
 "wallet": "new", "fundUsdc": 5, "autoExecute": true,
 "triggers": [{"kind": "timer", "intervalSeconds": 60}]}
```

- `recipe` is the ref `recipe_search "variational"` returns. No `code` and no `brief`: a brief
  rewrites the template, and the rewrite is refused.
- `"wallet": "new"`, `fundUsdc` (USDC on Base) and `"autoExecute": true`, every time. No
  `spendBasis`, no start card. Variational refuses a duty on the main wallet.
- `fundUsdc` is exactly the money the owner named. "$5 on ETH" is `fundUsdc: 5` with no
  `SIZE_USD`: the position is 90% of what lands on Variational, times `LEVERAGE` (if $4.87
  lands after the move and the fee, it opens $4.38 at 1x).
- `SIZE_USD` only when the owner names a position size ("a $15 position with $10 at 2x"),
  at most about 90% of `fundUsdc` × `LEVERAGE`.
- `LEVERAGE` 1 unless the owner names one, at most 5.
- A 1-minute timer. A quiet tick opens no browser session.
- Before filing, the owner hears three things: the duty's own wallet signs by itself; it signs
  that wallet up on Variational, which accepts Variational's Terms; the wallet's balance is the
  most it can lose.
- Title: `Variational: {MARKET} {SIDE}, $<fund>, {LEVERAGE}x`, fund (`fundUsdc`) as a number.
  No `{SIZE_USD}` unless in params. Never name the check interval: it opens once.

## What it does

- **One step a tick.** Each tick sends at most one thing: an account read, a sign-up, the move
  to Arbitrum, the deposit or the open. Opening takes about 10 minutes from approval.
- **Sign-up.** Only when the read says `Account: none yet`. After it, a new read checks it.
  Still no account after 3 tries: it stops with a note.
- **Checks before money moves.** The `Market` line must be open, and the size must be at least
  its smallest order and fit the funds at `LEVERAGE`. A market that is not listed, or a size
  that cannot fit, stops it while the money is still in the duty wallet. A closed market waits
  an hour.
- **Deposit.** The wallet's Arbitrum USDC, rounded down to the cent, with the read's
  `Transfer fee`. Once.
- **Open.** At the market, at most 90% of the balance read after the deposit × `LEVERAGE`.
  Then it stops and says the side, size, entry and leverage. Unclear twice with no position:
  it stops. A read that shows a balance goes to the open, with no second deposit.
- **Already holding that market.** It counts the position as opened and opens nothing more.

| Setting | Meaning |
| --- | --- |
| `MARKET` | Variational symbol the owner named |
| `SIDE` | `long` or `short` |
| `LEVERAGE` | 1 to 5, default 1 |
| `SIZE_USD` | optional; the position in dollars |

## What it will not do

- **Open or deposit twice.** Every step has its own key, saved before it is sent. An unclear
  answer is asked by that key, or checked with one account read, before a new key is used.
  An unclear deposit is never sent again.
- **Sign up without a read** that says the wallet has no account, or move money before the
  account exists.
- **Set a take profit or stop loss, close, or withdraw.** The position stays open with no stop
  until the duty is deleted. Deleting the duty closes it and moves the money home.
- **Give up on one unclear answer.** It reads again next tick and reports a failure only after
  6 unclear answers in a row.
- **Run from the main wallet, or without auto-execute.** Each ends the duty with a note.
