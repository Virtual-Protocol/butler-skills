# Setup

`setup.mjs` does it all by API. Each run checks what is done and does the next step, so the same command
is safe on every run.

1. **Sign-in and relayer key.** Polymarket's own sign-in message (polymarket.com, "Welcome to Polymarket!
   Sign to connect.", six fields, about 15 minutes) is signed by the wallet. The script checks the message
   line for line before it asks. Then it reuses this wallet's relayer key, or makes one (Polymarket allows
   100 per wallet and deletes none). The key is saved in the vault.
2. **Account.** When the Deposit Wallet does not exist yet, the relayer creates it (no signature).
3. **Setup.** Missing approvals are read on chain. One `setup` Batch adds only those, and the auto-claim
   approval (the auto-redeemer as operator on the conditional tokens) as its LAST call. `--auto-claim off`
   leaves that call out and the Batch is plain approvals. When the approvals are done and only auto-claim
   is missing, a duty's own wallet (no card) files the three auto-claim approvals; the main wallet files
   nothing and `ready` carries `notes`: `claim.mjs --auto-claim on` turns it on (one card). A Batch of an
   earlier run that is still open (approvals or auto-claim on its own) is finished first, as its own
   kind. If bevo-server does not know the `setup` kind yet (`SIGN_TYPE_REFUSED`, before any card), that
   Batch is ended and the old split is used from then on: approvals, then auto-claim.
4. **Trading key.** A new session key is saved in the vault BEFORE the grant is asked. The grant is its
   own request (`authorizeSession`, never a Batch). It lasts 180 days. The trading key then makes its own
   trading login.

A new account on the main wallet is 3 cards: sign-in, setup, trading key. A renewal is 1: the trading
key. An existing account (made on polymarket.com with this wallet) usually needs only steps 1 and 4.

## Fallback: relayer key from the site

Only when the sign-in by API keeps failing, and only for the owner's main wallet, with the owner's yes:

1. On polymarket.com, signed in with this Butler wallet: Settings → API Keys → Relayer API Keys → Create.
2. Pipe the key's JSON into `scripts/save_relayer_key.mjs` on stdin (never as an argument). It checks the
   key with Polymarket and that it belongs to this wallet, then saves it.
3. Run `setup.mjs` again for the remaining steps.

The relayer key cannot move money on its own: every Batch also needs the wallet's signature.
