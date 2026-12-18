# Changelog

## 0.1.0

The first release of `aave`, which replaces `stable-earn` 0.4.0. Everything
`stable-earn` did stays, with these changes:

- **One venue, Aave.** `stable-earn` was written for several lending venues and only had
  Aave. The `<venue>` steps, the venue table and the "every venue's script" fields are
  gone: the skill runs `scripts/aave.py` on chain 8453. `status` no longer answers
  `venue`.
- **What they put in and what they earned.** `aave.py status` answers `put_in_usdc` and
  `earned_usdc` for what is lent now, from AaveKit's history of supplies and withdrawals
  since the last time nothing was lent, so interest from a position closed before is not
  counted. Both are `null`, with the reason in `split_detail`, when the history cannot
  explain the balance; Butler never works one out.
- **The Platforms row comes from a portfolio script**, as every other venue skill's
  does. `scripts/portfolio.py` reports one position, USDC lent, with
  put in, earned, the APY and about a week (labelled in English, Korean and Chinese), on
  the same `app.aave.com` row. The Butler syncs it hourly and after any chat command that
  runs the skill. Balance and APY are read on-chain, as the duty did. A lend or withdrawal
  card the owner approves later refreshes the row once it goes through (`scripts/refresh.py`).
- **Chat only, from the main wallet**, as `stable-earn` was; Limits says a duty must not run
  the scripts.
- **No duty.** The `earn-account` template is gone, with `aave.py`'s duty restart (`row`)
  and step 9. `status` deletes an owner's old `earn-account` duty (it only read), so it
  stops overwriting the synced row, and says so in `old_duty`.
- Paths are `${BEVO_SKILLS_DIR:-$HOME/skills}/aave/scripts/`, and the idempotency
  key starts `aave-`.
- `aave.py` writes no `__pycache__` beside the scripts, which would make the Platforms
  sync treat the install as modified.
- `aave.py supply` and `withdraw` take the idempotency key and file the transaction
  themselves. The model no longer copies calldata.
