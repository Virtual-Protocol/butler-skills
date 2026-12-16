# butler-skill-polymarket-web

Teaches a Butler agent to use [Polymarket](https://polymarket.com) for its owner: trending markets and
odds, its own Polymarket account, bet, sell, claim, deposit and withdraw, and a `polymarket-bet` duty.

How it works (1.0.0):

- **Scripts do the Polymarket work in the container.** Node `.mjs` scripts on pinned `viem`, one JSON
  envelope each. bevo-server only signs, and only eight Deposit Wallet Batch shapes that keep money in the
  owner's own wallets.
- **Orders are signed by a trading key** (a 180-day Polymarket session key in the Butler's vault) and leave
  only through the country proxy, after Polymarket's region check from the owner's country.
- **Withdrawals go back to the same wallet** as USDC on Base, through Polymarket's bridge, in one card.

Files:

- `SKILL.md`: the playbook (see the hub's SKILL_STANDARD.md)
- `references/`: commands and API routing, failures, credentials, signatures and cards, duty rules, setup
- `scripts/`: the scripts and `scripts/lib/`
- `templates/polymarket-bet/`: the duty template
- `test/`: `node --test "test/*.test.mjs"`; `test/fixtures/batches.json` is the contract with bevo-server
- `dev/`: a local signer for testing from a laptop (`dev/README.md`)

## Secret scan

Every commit is checked for secrets before it is made, and again on every push and pull request
(`.github/workflows/secret-scan.yml`). It blocks wallet private keys for any chain (hex, base58,
WIF, xprv, Sui, Aptos), seed phrases, `.env`/keystore/key files and provider tokens. Public test
keys (Hardhat/Anvil defaults, docs examples) are blocked too: generate keys at test time.

One-time setup after cloning:

```bash
brew install gitleaks
git config core.hooksPath .githooks
```

Run it by hand on a range: `sh .githooks/secret-scan.sh --range origin/main HEAD`.

A real key that reached a commit is leaked even if it is removed later: move funds off it and
replace it. A genuine false positive goes in `.gitleaksignore` with a comment saying why (the
fingerprint gitleaks prints, `<path>:secret-file:0` or `<path>:seed-phrase:0`). Never weaken a rule
in `.gitleaks.toml` to get past one hit.
