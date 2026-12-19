# Retrying a step

Read this before running any card, `confirm` or `intent` a second time.

One key per errand, such as `pt:btc:long:1`, with each step's suffix as shown. On an error, a
timeout or an unclear answer, **do not re-run** a card or an `acp trade`: a second deposit spends
twice. Look it up as in step 9. `confirm` may run again **only with the same `--key` and
signature**: it sends the same signed request, never a second one. Never change the key to "try
again"; ask Papertrade first:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" intent --key <KEY>:open
```

`found: false` - nothing was sent under it. `stillQueued: true` - still waiting; read `account`
later. Neither queued nor in `account` - it did not go through, and nothing moved. A new attempt
the owner asks for is a new quote, a new yes and a new key.
