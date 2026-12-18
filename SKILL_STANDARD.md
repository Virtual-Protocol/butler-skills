# SKILL_STANDARD.md — the normative format for skills

This file mirrors exactly what `scripts/validate.py` enforces for a skill. If code and doc
disagree, the code is right. Duty templates have their own checklist,
[TEMPLATE_STANDARD.md](TEMPLATE_STANDARD.md); [README.md](README.md) is the how-to.

## What a skill is

A **skill** teaches the butler a capability: a `SKILL.md` playbook — when to use it, what
to settle first, the numbered procedure, what to say — that the butler installs **on
demand** when a request calls for it. On the butler, a skill lives in
`<workspace>/skills/<name>/`, where Mastra lists it among the agent's skills and the model
reads it for a turn. A skill is guidance for a conversation; a standing instruction that
runs unattended is a **duty template** instead.

Mastra reads `SKILL.md` with gray-matter (js-yaml underneath), and a skill whose
frontmatter fails to parse or validate is **dropped from discovery without a word** — it
looks installed and never appears. Most of the frontmatter rules below exist to make that
impossible.

## Layout

A skill is its own git repository, with these files at the **repository root**:

```
SKILL.md          required — the playbook: frontmatter + seven sections
README.md         required — for the humans maintaining the repo; never published
CHANGELOG.md      required — one entry per version; never published
references/       optional — more Markdown the playbook points at
```

**Published to butlers: `SKILL.md`, `references/**/*.md`, `scripts/**/*.py`,
`scripts/**/*.mjs` and a root `package.json` / `package-lock.json`, nothing else.** A
published path is letters, digits, `.`, `_` and `-` segments that do not start with `.`;
another file under `references/` or `scripts/` is a warning (not published), a `.md`,
`.py` or `.mjs` path outside that shape is an error. `node_modules` is never published
and never counted. `assets/` is warned about (not published). A script is for code a
skill would otherwise have the model retype: the butler writes it as a plain file and
`SKILL.md` runs it in place, as `python3 "$HOME/skills/<name>/scripts/<file>.py"` or
`node "$HOME/skills/<name>/scripts/<file>.mjs"`. Name every script in `SKILL.md` or a
reference: an install from a GitHub link fetches only the files the text names, and a
script named nowhere is a warning. Keep tests out of `scripts/` (they would be published).

**Node scripts.** The npm manifest pair sits at the skill **root**, never under
`scripts/`: the butler runs `npm ci --omit=dev --ignore-scripts --no-audit --no-fund` in
the skill directory, and Node resolves a script's imports upward. Pin exact versions and
keep the dependency closure small (a command times out after 120 s).
A `package.json` without `package-lock.json` (or the reverse) is an error, and an install
hook (`preinstall`, `install`, `postinstall`, `prepare`) is a warning: none ever runs under
`--ignore-scripts`. CI runs that same `npm ci` on every listed skill (`validate.py --all
--install-check`) and fails when `node_modules` exceeds 150 MB; if a dependency is heavy,
bundle the script instead. The same check runs `npm audit signatures` and fails on any invalid or
missing registry signature or provenance attestation. A script that signs
imports the container's signer (`await import(process.env.BEVO_SIGNER)`: `mainSigner`,
`agentKey`) and never holds a key; it declares `requires.bins` `["bevo-wallet", "node",
"npm"]` and `moneyMoving: true` (virtuals-agent `docs/skills-contract.md`). A local
signer for testing lives outside `scripts/` (for example `dev/`), so it is never published.

A `duty.py` is an
error — a program that runs unattended is a duty template. A repository holding both
`SKILL.md` and `recipe.json` is refused: a repo is one kind.

The registry keeps no copy of that repository. `skills.json` lists the skill by `name`,
`repo` (a GitHub link) and `ref` (a tag); `scripts/build_index.py`
shallow-clones each entry at its ref, validates it, and publishes the files above. The
validator runs on either: `scripts/validate.py --standalone <dir>` on a skill repo
checkout (name from the frontmatter), or `scripts/validate.py --all` in registry CI. It
tells a skill from a template by itself — there is no flag.

### Tree rules

The symlink and nested-repository rules cover the whole tree, as a template's do. The size
limits count only what is published: tests, the README and the CHANGELOG stay in the repo,
so they never count.

| Rule | Limit |
| --- | --- |
| Published files (`SKILL.md`, `references/**/*.md`, `scripts/**/*.{py,mjs}`, root `package.json` / `package-lock.json`) | <= 50 |
| Published bytes | <= 1 MB |
| Symlinks | none, anywhere |
| Nested repositories / submodules | none — no `.gitmodules`, no `.git` below the top level |

### Registry listing rules (`scripts/check_registry.py`, run by CI)

| Rule | Check |
| --- | --- |
| `name` | Mastra's skill-name rule (below), listed once — and never also in `templates.json`; it must equal the repo's frontmatter `name` (`scripts/validate.py --all` clones into a directory named after the entry and compares) |
| `repo` | `https://github.com/<owner>/<repo>` — never ssh, another host, a local path, credentials, a query or a fragment |
| `ref` | a tag name (`^[A-Za-z0-9._/-]{1,100}$`) that resolves on the remote — a branch is refused, since a skill follows a tag (`--offline` skips both checks) |
| Order | the file is sorted by `name` |
| Translations | optional: `i18n/descriptions.json` may give the entry's `description` in the app's other languages, `{"<name>": {"ko": "...", "zh": "..."}}` — each one line of at most 200 characters, the file sorted by name, every name listed. The build publishes it as the index row's `descriptionI18n` (display text for the app; the container ignores it). A listed entry with no translation for a language is a warning, not an error — the app shows the English there. The English stays in the entry's own repo, so when a new version rewords `description`, update its translations here |

Listing a skill is **maintainer-only** (see [CONTRIBUTING.md](CONTRIBUTING.md)).

## Frontmatter

A `---` line, `key: value` lines, a `---` line. Exactly four keys, each once, each on one
line — no YAML blocks, continuation lines or comments, no control characters:

```yaml
---
name: tip-once
description: Send one member a one-off tip in USDC when your owner asks, and say where it landed.
version: 1.0.0
metadata: {"butler":{"moneyMoving":true,"keywords":["tip","send a tip"],"requires":{"bins":["bevo-read","bevo-send"]}}}
---
```

| Field | Rule |
| --- | --- |
| `name` | Mastra's rule: `^[a-z0-9]+(-[a-z0-9]+)*$` (lowercase, digits, single hyphens, none leading or trailing), at most 64 characters, and not something YAML reads as a number or date (`123`, `1e5`, `2026-09-21`). In registry mode it must equal the directory — the `skills.json` entry, and the directory the butler installs it in. Not in `schema/reserved-names.json` (which includes `acp-cli` and `duty-code`, the two skills compiled into the butler image). `bevo-` is **refused** — the container's bundled-command namespace |
| `description` | at most 200 characters, one line. Either a JSON double-quoted string (`description: "Read it: all of it"`) or a plain value YAML reads back verbatim: no `: `, no ` #`, not ending in `:`, not starting with any of `` - ? : , [ ] { } # & * ! \| > ' " % @ ` ``, and not a number, boolean, null or date. The validator's error spells out the quoted form to paste |
| `version` | semver `X.Y.Z`; bump it for every change — a published `name@version` never changes bytes |
| `metadata` | ONE line of JSON: `{"butler": {"moneyMoving": <bool>, "keywords": [<non-empty strings>], "requires": {"bins": [<commands>]}}}` — all three fields required; the only optional ones are `maxSteps`, `requires.skills`, `venue`, `portfolio`, `templates` and `copy` (below); no other keys anywhere, no duplicated JSON key |

The OpenClaw-era fields are refused by name, with where their content goes now:
`metadata.openclaw`, `metadata.butler.tier` / `modes` / `params` / `web3` / `dutyTemplate`,
and `metadata.butler.requires.routes` / `features` / `gates`. So are other Mastra keys
(`license`, `user-invocable`, …): the frontmatter is exactly the four above.

`requires.bins` lists every program the skill's shell blocks run (see Commands) — `curl`,
`python3`, `jq` as much as `bevo-read` — and no shell builtin (`cd`, `export`, …) or path.
The butler checks it has each one on PATH before installing.

### Optional: `maxSteps` and `requires.skills`

```yaml
metadata: {"butler":{"moneyMoving":true,"keywords":["grabfood","order food"],"maxSteps":150,"requires":{"bins":["app-checkout","bevo-read"],"skills":["butler-app-checkout"]}}}
```

| Field | Rule |
| --- | --- |
| `maxSteps` | an integer from 20 to 500: how many agent steps a turn that loads this skill may take. A butler turn gets 200 by default; loading the skill raises that turn's budget to `maxSteps`, capped by the container's own ceiling (500 unless it is configured otherwise). Set it for a long errand — it also covers containers still on an older, lower default — and leave it out when the default is enough |
| `requires.skills` | at most 5 skills this one builds on — `butler-grabfood` (Grab's Food section) builds on `butler-app-checkout`. Each matches Mastra's skill-name rule (`^[a-z0-9]+(-[a-z0-9]+)*$`, at most 64 characters), is listed once, and is never the skill itself |

The butler's hub **installs a skill's required skills first**, **refuses to remove a skill
that another installed skill requires**, and **when a required skill is de-listed, takes the
skills that require it with it**. So a requirement must always be something the index
serves: `scripts/validate.py --all` refuses a requirement `skills.json` does not list, and
any cycle of requirements (there would be no order to install them in); the publish build
refuses the same, plus a requirement whose current version is yanked (it publishes only
the tombstone). `--standalone` cannot see the listing and does not check it.

Both reach the index row: `maxSteps` when the skill sets it (absent otherwise), and
`requires` as `{"bins": [...], "skills": [...]}` — `skills` always present, `[]` when none.

### Optional: `venue`

A skill that holds money on an outside venue (Polymarket, Derive, Hyperliquid, outcome.xyz, …) declares how the Butler checks and empties it when a duty wallet is torn down. The block sits in the one-line `metadata` JSON, beside `moneyMoving`:

`"venue":{"id":"polymarket","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]}`

| Field | Rule |
| --- | --- |
| `venue` | an object with exactly `id`, `precheck` and `withdraw`; `metadata.butler.moneyMoving` must be `true` |
| `id` | `^[a-z0-9]+(-[a-z0-9]+)*$`, at most 32 characters (so a copyable skill, whose `id` is its name, has a name of at most 32 characters) |
| `precheck`, `withdraw` | each an argv array of 1 to 8 strings, each 1 to 200 characters with no control characters. `argv[0]` is listed in `requires.bins` and is not a shell builtin. An element shaped `scripts/<path>.py`, `.mjs` or `.js` is a published file of the skill (only `.py` and `.mjs` can be published). Neither array contains `--walletid`, `--address`, `--json`, `--all` or `--cash` (the Butler appends them), nor the retired `--wallet`. The two arrays differ |

The ids `hyperliquid-perp` and `hyperliquid-spot` are reserved: bevo-server owns them as server venues, and a skill may not declare them.

**How the Butler runs it:** no shell, 120 s timeout. stdout must be exactly one JSON object, at most 64 KiB.

- precheck: argv + `--walletid <walletId> --address <address> --json`
- withdraw: argv + `--walletid <walletId> --address <address> (--all|--cash) --json [--idempotency-key <key>]`

`--walletid` is the Butler wallet's id, the one the server signs with; `--address` is its public address, for reads. `--idempotency-key` is optional and matches `^[A-Za-z0-9:_-]{1,96}$`; a copy Stop passes `copyexit:<stopId>`.

**precheck is deprecated.** A new or updated venue skill declares `portfolio` and emits `closeOut` (with `steps`) on its `done` envelope; that is what the Butler reads. `precheck` stays only as the thin wrapper over the same function (below) for older Butler builds, and is removed once every listed venue skill emits `closeOut`. `validate.py` warns when a skill with `venue` has no `portfolio` or no published script that emits `closeOut`.

**precheck output** (the venue's account, plus `venue`, `readable` and `reason`):

`{"venue","readable":bool,"reason":str|null,"freeUsd":num,"inTransitUsd":num,"positions":[{"key","title","valueUsd":num|null,"closable":bool}],"orders":[{"key","title","reservedUsd":num|null}],"held"?:[{"key","title","valueUsd":num|null,"minWithdrawUsd"?:num}]}`

Amounts are USD and at least 0. The venue is **unreadable** on any of: a non-zero exit, a timeout, bad JSON, `venue` not equal to `id`, `readable:false`, or `freeUsd` / `inTransitUsd` missing or negative. It is **empty** when it is readable, has no positions, no orders, and both amounts are under 0.01. Unreadable never counts as empty.

**Money on its way counts.** `inTransitUsd` (the sum of `usd` over the moves without `deliveredAt`) holds every deposit the venue has not credited yet and every withdrawal that has not landed in the wallet yet; a delete waits for it. A skill records each deposit and withdrawal it submits (amount, time, the venue's id for it) the moment the venue accepts it, in a file under `$HOME`, so the chat path and the teardown path share one record. A record is settled when either source confirms it: the money seen on-chain (a token transfer from the venue's payout address, the amount within the venue's fee of what was asked), or the venue's own history marking it final. With no record (lost or never written), the venue's own history of the last 24 h stands in: anything not final counts. A record the venue marks failed, or one still unconfirmed past the venue's normal time plus margin (Derive: 1 h), makes the venue unreadable with a reason that names the amount and when it left. Both sources failing while a record is open is unreadable too, never 0. The payout addresses, status names and time limit are the skill's own, and every venue skill documents them in a "Money in transit" section of its README: which of its flows leave money in transit (deposit, withdrawal, bridge, settlement), how long each normally takes, and how the skill tells when each one has landed (the venue API it reads, or the on-chain transfer it matches).

**Deposit purpose.** A venue skill's own script adds `--purpose deposit --venue "<its metadata.butler.portfolio.name>"` to the `acp trade` command that deposits into the venue, and only when the env `BUTLER_TRADE_PURPOSE=1` is set (older Butlers refuse the flags). The model never types these flags, so no SKILL.md or reference instructs them, and a withdrawal never carries them. With them the approval card reads "Deposit $X to <Venue>" instead of "Send $X to 0x…". `validate.py` fails a SKILL.md or reference that tells the model to type either flag on `acp trade`, and a script whose literal `--venue` value differs from `portfolio.name` (a computed value is not checked).

**Both directions, from the code.** The "Money in transit" section is a table with one row per flow and at least a `Deposit` row and a `Withdrawal` row, each with four filled cells: the flow, who sends it (the command, and whether a duty's own run sends it too), how long it normally takes, and how the skill knows it landed. Fill it from the code, not from memory: list every call in the skill and its duty templates that moves money into or out of the venue (`acp trade`, `bevo-wallet`, the venue's own deposit and withdraw calls) and give each one a row. A row says "none" only when no such call exists, and says why. `validate.py` fails a skill's own CI when either row is missing.

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (USDC bridged to the venue's deposit address) | `deposit` in chat; the duty's first run | minutes | the venue's balance rises by the amount, less its fee |
| Withdrawal (to the wallet) | `withdraw`; the teardown's `withdraw --all` | ~10 min | a USDC transfer from the payout address, or the venue's history marks it final | The surest proof wins: a transaction hash the venue hands back for the payout, checked on-chain, beats a transfer matched by amount and time, which beats the venue's status alone. A transfer that proved one record never proves another.

A venue that lives inside another venue's account (Outcome inside Hyperliquid, say) reports in `freeUsd` only the cash that is its own, and 0 for the shared account's cash, so a teardown never counts the same dollars twice. Its withdraw likewise moves no cash: that belongs to the shared account's venue. The same rule holds for `closeOut.freeUsd` and for a portfolio's `availableUsd`.

A `key` names the thing itself, not the skill's view of it. Orders and tokens that live on Hyperliquid use Hyperliquid's own ids: an order is `oid:<order id>`, a spot token or outcome share is `spot:<coin>` (`spot:#114930`). bevo-server reads the same wallet's Hyperliquid orders and tokens under those keys, and a delete's summary counts one key once; any other key shows the same order or bet twice.

precheck may also report `held` rows, `"held":[{"key","title","valueUsd":num|null,"minWithdrawUsd"?:num}]` (at most 200): value kept in the wallet that never blocks a close-out or copy stop. Set `minWithdrawUsd` (positive, at most 1e6) only on recoverable cash that is below the venue's withdrawal minimum (so strategy delete can warn the owner instead of silently abandoning it); omit it for lost $0 positions, spot tokens, or unrecoverable fee-sized dust. It may also report `steps`, the same rows as `closeOut.steps` (below), and `moves` and `depositTo`, the same as in `closeOut` (see Moves below). precheck depends on no installed package (no `node_modules`, no pip dependency) and gets no signer. withdraw signs only as the wallet the Butler pins with `--walletid` / `--address`, never the owner's main wallet. A venue `id` never changes once published.

The **account shape** is the same everywhere a venue's holdings are read: `{"freeUsd","inTransitUsd","positions":[{"key","title","valueUsd","closable"}],"orders":[{"key","title","reservedUsd"}],"held"?:[...]}`, as precheck answers it above. A copyable skill's `watch` answers it too, as `account` beside its fills, flows and cursor.

**withdraw behaviour:** `--cash` cancels every open order and returns all free venue cash to the same sub-wallet on-chain. `--all` additionally closes every position first, at a fair price (below), and takes the cash out only once every position and order is gone: while anything is kept or pending, the cash stays at the venue and is reported `pending`, so the fee is paid once and a cross-margin position never loses its cushion. It is idempotent and re-runnable, and it never sends to any address but the same sub-wallet. It is the venue's only exit: a duty delete and a copy Stop both run it.

**Closing at a fair price (`--all`).** A position is closed when its close price is within 10% of its fair value, or costs at most $1 more than fair value for the whole position; the order carries that bound, so a book that moves cannot fill it worse. Prices are per unit, times the position's size. The close price is the side of the book the close trades against (a short buys back at the best ask, a long sells at the best bid), and that side must hold the whole size. Fair value is the venue's own mark price where it publishes one, otherwise the midpoint of the best bid and best ask; with one side of the book empty there is no fair value. A position the rule does not close is `kept` with reason `price_too_far` or `no_counterparty`, and the Butler's next teardown pass tries again. A position that cannot be closed at all before it settles (an expired option awaiting settlement) is `kept` with `position_kept`. The entry price never decides a close. The thresholds are the same for every skill.

Under `--idempotency-key`, every order the run places carries the key as the venue's order label or client id where the venue has one (so an exit order is told apart from a trade nobody asked for), and a second run under the same key never sends again what an earlier run under it already sent.

**withdraw output:**

`{"venue","mode":"all"|"cash","moved":[{key,title,valueUsd,txHash|null}],"pending":[{key,title,valueUsd,approvalId|null}],"kept":[{key,title,valueUsd,"reason":"position_kept"|"not_closable"|"close_failed"|"price_too_far"|"no_counterparty"|"below_minimum"|"refused"|"unreadable"}],"empty":bool,"withdrawalSent":num,"holdUntil"?:int|null}`

| Field | Meaning |
| --- | --- |
| `empty` | after this run the venue holds no position, no open order and no free cash for this wallet; cash already sent toward the wallet counts as gone, and so does cash under the venue's withdrawal minimum, which stays as a `kept` row with reason `below_minimum`. Never `true` while anything else is `kept` |
| `withdrawalSent` | USD sent toward the wallet under this key, cumulative across runs; this run's alone when there is no key |
| `holdUntil` | optional, unix seconds; `null` reads as absent. When a position that cannot be closed now is expected to be cash at the venue, ready to withdraw: an option after expiry and settlement, a market after resolution and payout, a lockup after release. A venue that settles some time after the expiry or resolution date adds that time. Never for perps, and never with `empty: true`. A copy Stop waits until an hour past it (at most 7 days) before writing off what is left |

A skill whose copy block once had an `exit` command may keep that command as an alias of withdraw for older callers: run with only `--idempotency-key`, it takes `--walletid` and `--address` from its signer's environment, defaults to `--all`, and answers the same object with `ok` at the top level.

**Check a captured output:** `python3 validate.py --withdraw-output out.json` validates one captured withdraw stdout against the answer above and exits non-zero with the problems listed.

The block reaches the index row as `venue: {id, precheck, withdraw}`, absent when the skill declares none.

### Optional: `templates`

A skill may ship the duty templates for its own standing jobs in its own repo, one folder per
template at `templates/<id>/` (`recipe.json`, `duty.py`, `README.md`, held to
`TEMPLATE_STANDARD.md`), and list them in the one-line `metadata` JSON:

`"templates":["outcome-bet"]`

| Field | Rule |
| --- | --- |
| `templates` | 1 to 5 distinct template ids, each a `templates/<id>/` folder in the repo whose `recipe.json` `id` equals the folder name and carries no `version`; each folder passes every other template check |

A butler that installs the skill from its GitHub link installs the listed templates with it, from
the same ref: whoever trusts the skill's repo trusts its templates. A template takes the skill's
`version`: its ref is `<id>@<version>` (`outcome-bet@2.4.0`), so the skill's tag is the one
version to bump. A skill's template answers before a hub template of the same name.

The index build publishes every template a listed skill ships, from the skill's ref and at the
skill's version, as an ordinary `templates[]` row with `source.path` `templates/<id>`. A
`templates.json` entry of the same name is skipped (by the build and by `validate.py --all`), so
the skill's copy wins for every butler, whether it installed the skill from the hub or by link. A
`templates.json` entry no skill ships is published as before. To move an old template's duties
over, list its old refs in the skill template's `supersedes` (`["dca@16"]` → `dca@1.2.0`).

### Main wallet and duty wallet

A skill that trades or holds money works from **both** the owner's main wallet and a duty's own wallet. A
duty's own wallet is the default for anything that spends. The main wallet is for an owner who asks for it,
and for a position opened from chat, which cannot move to a duty's wallet. In a duty on the main wallet, a
skill:

- **acts as the wallet the duty was filed on.** `SPEND_FROM` is `main` in the duty's `env` in
  `bevo-read get /duties`. A duty without that mark that lacks its wallet is refused, never run as the main
  wallet, and an unreadable list does nothing;
- **says so**: answers carry `walletScope: "main"`, and the duty's first note names the wallet;
- **closes only what the duty opened or was asked to close**, never everything in the account;
- **waits on a card under the same key** when one is filed, and never starts a background run for it;
- **reports nothing for copying**, and says that deleting the duty closes nothing.

A skill that supports only one of the two says which, and why, in its Limits and README.

### Venue calls from the owner's country (the proxy)

Some venues block or limit by IP (Polymarket's order API is geoblocked; others rate-limit
per IP). A skill sends those calls through the proxy, which leaves from a residential IP in
the owner's own country. The skill decides **per call**; there is no host list to update and
no infra change for a new venue.

- **Node:** `const { venueFetch } = await import(process.env.BEVO_SIGNER)`, then
  `venueFetch(url, { needProxy: true, ...fetchInit })`. Without `needProxy` it is a plain
  `fetch`. **Python or shell:** `bevo-proxy --stdin` (one JSON request in, JSON out; exit 0 =
  the venue answered). Either way, list `bevo-proxy` in `requires.bins`.
- **Proxy only what needs it:** calls the venue checks by country (its region check, login,
  orders, withdrawals and other writes it geoblocks). Public reads (markets, prices, books)
  go direct. Each owner has a daily byte cap, so never proxy bulk reads.
- **No direct fallback.** A call marked `needProxy` is never retried without it, and the skill
  never suggests a VPN or another country.
- **No resend.** The proxy never retries a sent request. On a `ProxyError` with `sent: true` or
  `"unknown"`, read the venue's own state before repeating a write.
- **Map every proxy error** to a skill error with a plain hint for the owner: `proxy_disabled`,
  `proxy_forbidden`, `proxy_unavailable` → trading is unavailable now; `proxy_country_unknown`,
  `proxy_country_stale` → ask the owner to open the Bevo app once, then retry; `proxy_daily_cap`
  or HTTP 429 → wait and retry once; `proxy_venue_blocked_locally` → the owner's internet
  providers block the venue, nothing was sent; anything else → the venue could not be reached,
  try again in a minute.
- **Document it:** the skill's commands reference has a table of every venue call and whether
  it goes direct or through the proxy, with the reason.

Reference: `skills/butler-polymarket-web` (`scripts/lib/pm.mjs` for the calls,
`proxySkillError` in `scripts/lib/common.mjs`, the table in `references/commands.md`). The
runtime contract (`ProxyError`, limits, `bevo-proxy` CLI) is virtuals-agent
`docs/skills-contract.md` § The proxy.

### Optional: `portfolio`

A skill for a venue where the owner holds positions (Outcome, Polymarket, Derive, …) declares a read-only script the Butler runs to sync what the owner holds there. It is a **separate** key from `venue` — a different script with a different contract — and it does **not** require `moneyMoving`. It sits in the one-line `metadata` JSON:

`"portfolio":{"script":"scripts/portfolio.mjs","site":"https://outcome.xyz","name":"Outcome","chains":["evm"],"icon":"assets/icon.svg"}`

| Field | Rule |
| --- | --- |
| `portfolio` | an object with exactly `script`, `site`, `name` and `chains`, and optionally `icon` |
| `script` | a published `scripts/**/*.mjs` or `.py` file, named in SKILL.md. Read-only: it never signs, never moves money, never creates a credential |
| `site` | an https URL. Its host is the identity of the row the app shows, so it is unique across the registry (`validate.py --all` refuses a host two skills declare) |
| `name` | 1 to 40 characters: the brand name the app shows |
| `chains` | a non-empty subset of `evm` and `solana`, each at most once: which kinds of wallet the script can read |
| `icon` | optional: the venue's logo, a file in the skill's own repo. A relative `.svg`, `.png` or `.webp` path of at most 200 characters, with no `.`-led or `node_modules` segment and never a URL, naming a file of at most 256 KB that is the image its extension says. The build copies it onto the index row; the Butler resolves it to the file's raw-host URL at the commit the registry built, and the app loads it from there, so it is never installed (an `assets/` folder is fine). Make it an opaque square tile: the app clips it to a circle on a dark background, so a dark mark on a transparent background disappears. Without one, the row shows the name's first letter |

The body must also contain a `### Portfolio` subsection (a subsection, so the seven `##` sections stay as they are). It must:
- name the script, and each exported read function and subcommand, with one example command and one example output;
- say what `valueUsd` counts, and what it leaves to the wallet's own figures;
- say what each position and order field means at this venue;
- list the error codes the script uses;
- tell chat how to answer "my positions on X": read the stored rows, or run the same script with `--address`;
- say which events produce a notice (or that none do), and what silences each.

**Command line.** The runtime is chosen by the file extension:

```
node|python3 "$BEVO_SKILLS_DIR/<skill>/<script>" [--walletid <walletId>] --address <address>
```

- `--address <address>` prints the full envelope below. The Butler also passes `--walletid <walletId>` for a Butler wallet (none for the owner's main wallet), so the script must accept it.
- The subcommands `positions`, `orders` and `balances`, each with `--address`, print one read each, so chat can answer a narrow question.
- The exit code is always 0. The script finishes within 30 s, prints exactly one JSON object to stdout, and never prints a secret.

**Envelope.** One JSON object `{ok, status, data, error}`:

| Output | Meaning |
| --- | --- |
| `{"ok":true,"status":"done","data":<Portfolio>}` | the venue was read; an empty account is `valueUsd: 0` |
| `{"ok":true,"status":"not_used"}` | the venue has no account for this wallet at all |
| `{"ok":false,"status":"error","data":null,"error":{"code","message","hint"?}}` | the read failed; `status` is `"error"` or absent, `message` is at most 200 characters, `hint` is an optional string |

Error codes a script emits: `RATE_LIMITED`, `VENUE_DOWN`, `NO_CREDENTIAL`, `CREDENTIAL_INVALID`, `BAD_ARGS`, `UNEXPECTED`. The Butler's sync adds `TIMEOUT`, `BAD_OUTPUT`, `DEPS_MISSING`, `SCRIPT_MODIFIED` and `SKILL_MISSING` itself; a script never emits those.

**Portfolio (`portfolio/v1`)** — exactly these keys, no others:

```
{ wallet, asOf (ISO-8601), currency: "USD", valueUsd (>= 0), availableUsd: number|null,
  positions: Position[] (at most 50), orders: Order[]|null (at most 50), summary?: Line[] (at most 8),
  chain?: string|null }
Position = {id, market, outcome|null, side, size, unit, entryPrice|null, markPrice|null,
            valueUsd|null, pnlUsd|null, openedAt?: ISO-8601 with offset|null, lines?: Line[] (at most 8),
            details?: [{label, value}] (at most 8, deprecated)}
Order    = {id, market, outcome|null, side: "buy"|"sell", type: "limit"|"stop"|"tp"|"sl"|"other",
            price|null, size, unit, filled|null, reservedUsd|null, placedAt (ISO-8601)|null}
```

**A venue's "no value" is null, never 0.** Some venues send `0` (or `"0"`) for a figure they do not have: a 1x long has no liquidation price, a position without a stop has no stop price. A skill turns that into `null` in every output it prints (helper JSON, portfolio rows, a duty's notes), so a reader never sees "liquidation $0" and takes it for a real price. This holds for every price-like field of a perp or option position: liquidation, stop loss, take profit, trigger and strike. A duty's note leaves out the part whose value is null rather than printing a placeholder, and where the reason is known (the balance covers the position even at a price of zero) the skill says that instead.

**Display (`summary`, `lines`).** A venue may tell the app how to show its account and each position as `Line` rows, so the app needs no venue-specific code. `data.summary` describes the account; `data.positions[].lines` describes one position. A skill that sends none changes nothing: the app shows its default rows.

```
Line = {key: ^[a-z][a-z0-9_]*$ (at most 40, unique within its array), label: 1-40 characters (English),
        kind: "usd"|"price"|"pct"|"number"|"time"|"date"|"text", value, unit?: 1-20 characters,
        show: "card"|"sheet"|"none", emphasis?: "strong"|"warn", estimate?: true,
        l10n?: {ko?: 1-40 characters, zh?: 1-40 characters}}
```

- `value` by `kind`: `usd`, `price`, `pct` and `number` are finite numbers within +-1e15 or null; `time` is ISO 8601 with an offset or null; `date` is `YYYY-MM-DD` or null; `text` is 1 to 120 characters or null. A null value is not shown.
- At most 8 lines per array; the array order is the display order. `show` says where a line appears: `card` (on the venue's row or card), `sheet` (only once the owner opens the venue) or `none` (never shown, kept for arithmetic). `estimate: true` marks a figure that is an estimate. `l10n` holds translations of `label`, Korean and Chinese only; any other language key is rejected.
- Known keys. Summary: `cash`, `maintenance_margin`, `margin_used`, `available`, `initial_margin`. Position: `buyback_now`, `premium_received`, `paid`, `expires`. For a known key the app uses its own translated label; otherwise it uses `l10n[lang]`, then `label`.
- `pct` is percentage points: 29.7 means 29.7%.

Five rules, checked by bevo-server where a reading arrives and by `validate.py` here (a failure drops only the display, never the money figures):
1. **Adds up.** `valueUsd` equals the `cash` line (0 when there is none) plus the sum of the positions' `valueUsd`, within the tolerance below. A position with a null `valueUsd` fails this check.
2. **Two reads agree.** The reading's `valueUsd` agrees, within the tolerance, with the account value the same venue reported in its close-out entry, or with that value plus the money the venue holds in transit.
3. **Arithmetic on its own figures.** A line is arithmetic on the figures of the thing it describes: account figures for a summary line, that one position's figures for a position line. Never a figure borrowed from another position or another venue, and never a guess.
4. **Margin venues.** If a summary has any of `cash`, `maintenance_margin`, `margin_used`, `available`, it has all four, and `available` = max(`cash` - `maintenance_margin`, 0). Only `validate.py` enforces this.
5. **Caps.** The caps in the table below; a line that breaks one is not shown.

The tolerance for the sums is max($0.05, 0.1% of `valueUsd`). `details` stays valid for one more release and is then removed; a skill sends `lines` and may keep `details` meanwhile.

**Close-out view (`closeOut`, optional).** On a `done` envelope for a wallet, the script may add a top-level `closeOut` next to `data` (the Platforms sync body never carries it). It is the same view `venue.precheck` prints, with the fair-price detail a close needs:

```
closeOut = { freeUsd: number|null, inTransitUsd: number|null,
             positions: [{key, title, valueUsd|null, size|null, fairPrice|null, fairSource: "mark"|"mid"|null,
                          closePrice|null, entryPrice|null, expiresAt: ISO-8601 with offset|null, closable: bool}],
             orders: [{key, title, reservedUsd|null}],
             held: [{key, title, valueUsd|null, minWithdrawUsd?}],
             holdUntil: ISO-8601 with offset|null,
             steps?: [{key, label, state: "done"|"current"|"pending"|"skipped",
                       usd?: number|null, count?: int|null, reason?: str|null,
                       holdUntil?: ISO-8601 with offset|null, since?: ISO-8601 with offset|null}],
             moves?: [{id, dir: "in"|"out", usd, startedAt, deliveredAt?, maxFeeUsd?,
                       wallet?: {chainId, token, balance, at, amount?}, venue?, tradeId?, txHash?}],
             depositTo?: [{chainId: int, address: str}],
             landing?: {chainId: int, token: 0x address, balance: number} }  // landing is deprecated
```

Amounts are USD and prices are per unit; null when unknown. A position's `size` is signed: negative for a short (a sold option, a short perp), positive for a long. Each list holds at most 200 rows. `closable` is false for a position the close rule cannot close yet. `closeOut` means the same as the precheck fields of the same name: money in transit counts, and a venue inside another venue's account reports only its own cash. `validate.py` allows `closeOut` on `done` only (never required) and rejects unknown keys. The Butler's close-out and background report read `closeOut` when the portfolio declares the wallet's chain and fall back to `precheck`.

**Moves (`moves`, `depositTo`).** `moves` lists every unfinished movement of money into or out of this venue account, so the Butler and bevo-server count it exactly once. The canonical rule lives in bevo-server `docs/butler.md` § Money in transit; this section is the contract a skill follows. The one-line rule: in transit = amount - what the sender still counts - what the receiver already counts, clamped between 0 and the amount.

A move is `{id, dir, usd, startedAt, deliveredAt?, maxFeeUsd?, wallet?, venue?, tradeId?, txHash?}`:
- `id`: stable across readings, at most 80 characters from `A-Za-z0-9:_.-`; `dir`: `in` (into the venue) or `out` (out of the venue).
- `usd`: the amount still on its way, net of known fees, at least 0. `startedAt`, `deliveredAt`: ISO-8601 with offset, and `deliveredAt` is never earlier than `startedAt`. `maxFeeUsd`: the most the move may lose to fees.
- `wallet`: `{chainId, token, balance, at, amount?}` when the other end is this wallet. `token` is a 0x address (EVM) or a base58 mint (Solana, 32 to 44 characters); `balance` is the wallet's balance of that token in token units, read before the money touched it; `at` is when it was read.
- `venue`: the id of another venue account of this wallet when that is the other end (the same id format as a venue `id`: lowercase letters and digits in parts joined by single hyphens, at most 32 characters). `tradeId`: the acp trade id when the money moved with `acp trade`. `txHash`: the transaction, when there is one (at most 120 characters).
- At most 50 moves. `depositTo` is at most 10 `{chainId, address}` pairs (0x address or base58, 32 to 44 characters).

Author rules:
1. List every unfinished movement exactly once, and never also in `freeUsd` or in a position. `inTransitUsd` equals the sum of `usd` over the moves without `deliveredAt` (delivered moves stay listed under rule 3 but are not in transit), kept for older servers; `validate.py` rejects a difference above 0.01. Several moves, both directions, several chains and tokens are allowed.
2. `in`: list it from the moment it is known, with `tradeId` when you ran `acp trade`; money the skill sends from this wallet without `acp trade` is listed from the send, with `wallet`. Keep listing it until the venue credits it; then set `deliveredAt` (the credit time) and keep listing it for up to 30 minutes. While delivered it is in `freeUsd` or positions and not in `inTransitUsd`. A deposit credited before the skill first saw it pending is still listed as a delivered `in` move (with `tradeId` when known) for those 30 minutes.
3. `out`: list it from the venue's debit until it lands in the wallet; then set `deliveredAt` and keep listing it for up to 30 minutes.
4. Give `wallet` when it lands in this wallet, `venue` when it lands in another venue account of this wallet, and neither when it leaves the wallet's scope.
5. An instant transfer inside the same account (spot to perp) is not a move.
6. Give `depositTo` when deposits go to an address other than the wallet.
7. A move whose state the skill cannot read makes the venue unreadable; never guess it and never report 0.

Everything else is inferred by bevo-server: whether the money has left the sender (balance drop against the baseline), has reached the wallet (balance growth, or `deliveredAt` at or before the wallet read), has reached the venue (it is listed, or the reading is at or after `deliveredAt`), which venue a deposit targets (`depositTo`), duplicates, stale overlaps and unknowns. The Butler forwards valid `moves` and `depositTo` and treats malformed ones as a bad reading.

`landing` is deprecated and still accepted for one release: it carried the chain id, token and wallet balance for money on its way to the wallet, and is replaced by `moves[].wallet`. precheck carries the same fields as `closeOut`.

**Close-out steps (`steps`, optional).** What `withdraw --all` still has to do at this venue, one row per step, in the order it runs them, derived from the current reading (not from a log), so the same function fills `closeOut.steps` and precheck's `steps`. `key` is snake_case, at most 40 characters; common keys are `cancel_orders`, `close_positions`, `withdraw`, `unstake`, `claim`, `redeem`, `wait_unlock`, and any other key is allowed and shown by its `label` (short English, at most 80 characters, used when the app has no translation for `key`). `state` is `done`, `current`, `pending` (waits for an earlier step) or `skipped` (nothing to do). `current` means "next to run or under way" (the step the next `withdraw --all` runs, or a withdrawal the venue accepted that has not landed), so every venue uses it the same way. `usd` / `count` say what the step moves or handles; `reason` is a snake_case code such as `price_too_far` or `no_counterparty`; `holdUntil` (the latest the step may wait: when a kept position's cash is ready to withdraw, e.g. an option after expiry and settlement) and `since` (when it started) are ISO-8601 with offset. A venue with nothing to do reports its steps `skipped`. At most 20 rows. The Butler forwards `steps` untouched and bevo-server keeps it in the close-out snapshot.

**`not_used` means readable and empty.** The skill could read the venue for this wallet and found nothing: no account, or an account with no positions, orders or cash. A wallet it could not read is an error envelope, never `not_used`.

**`knownAccount` on errors.** An error envelope may carry a top-level `knownAccount: true` when the skill knows the wallet has an account at the venue although this read failed. `validate.py` allows `knownAccount` (a boolean) on error envelopes only.

**One function behind both.** A skill that declares `venue` and `portfolio` builds `closeOut` and the `venue.precheck` output from the same function, with `precheck` a thin wrapper that prints those numbers (`{venue, readable, reason, freeUsd, inTransitUsd, positions:[{key,title,valueUsd,closable}], orders, held, steps?}`), so the two can never disagree.


Field caps, the same as the server's schema (strings are trimmed, then 1 character minimum):

| Field | Cap |
| --- | --- |
| `wallet`, `id`, `market`, `details[].value` | string, at most 120 |
| `outcome` | string, at most 80, or null |
| `side` (position) | string, at most 20 |
| `unit` | string, at most 20 |
| `details[].label` | string, at most 40 |
| portfolio `chain` | string, 1 to 40, or null |
| position `openedAt` | ISO-8601 timestamp with offset, or null |
| `summary`, `lines` | at most 8 lines each |
| line `key` | string matching `^[a-z][a-z0-9_]*$`, at most 40, unique per array |
| line `label` | string, 1 to 40 |
| line `unit` | string, 1 to 20 |
| line `value` (`text`) | string, 1 to 120, or null |
| line `value` (`usd`, `price`, `pct`, `number`) | number, -1e15 to 1e15, or null |
| line `l10n.ko`, `l10n.zh` | string, 1 to 40 |
| `valueUsd` (portfolio) | number, 0 to 1e15 |
| `availableUsd`, position `valueUsd` / `pnlUsd` | number, -1e15 to 1e15 (null where the shape allows) |
| position `size` | number, -1e15 to 1e15 |
| `entryPrice`, `markPrice`, order `price` | number, 0 to 1e15 (null where the shape allows) |
| order `size`, `filled`, `reservedUsd` | number, 0 to 1e15 (null where the shape allows) |
| `asOf`, `placedAt` | ISO-8601 with seconds and a `Z` or `+HH:MM` offset |

`orders: null` means "not read", never "none". Stablecoins count as 1 USD.

**Notices and `awakeUntil` (optional, `done` only).** Beside `data`, a `done` envelope may carry `notices` and `awakeUntil`; both are rejected on `not_used` and on errors. A notice is one event the owner should hear about once, such as an option that settled or expires soon. The Butler delivers each through its notify route, once per venue, wallet and `key`, and the app is never involved.

```
"notices": Notice[] (at most 10, keys unique within the output),
"awakeUntil": ISO-8601 | null   (keep the Butler up until then; the server ignores a value more than 35 days out)
Notice = {key, subject|null, text: {en, ko, zh}, push: {en, ko, zh}|null, expiresAt (ISO-8601)|null, placedFrom?: {dutyId}|{sessionKey}|null}
```

| Field | Rule |
| --- | --- |
| `key` | 1 to 80 characters matching `^[A-Za-z0-9][A-Za-z0-9:._-]*$`: names one event, so the same event keeps the same key on every run |
| `subject` | string of 1 to 120 characters or null: the venue's market id (Derive: the instrument). A duty that lists it in `REPORTS_POSITIONS` silences the notice |
| `text` | exactly `en`, `ko` and `zh`, each 1 to 1000 characters: full sentences, figures allowed |
| `push` | null, or exactly `en`, `ko` and `zh`, each 1 to 120 characters, with no digits and none of `$ € £ ¥ %` (it shows on the lock screen) |
| `expiresAt` | ISO-8601 or null: after it the notice is never sent |
| `placedFrom` | optional; null, or an object with exactly one of `dutyId` (a canonical UUID) or `sessionKey` (a string of 1 to 200 characters starting `agent:main:bevo:`): the duty or chat that placed the position, so the note links to it |

Never name the wallet in `text` or `push`: the Butler prefixes the wallet label for a Butler (AI duty) wallet and adds nothing for the AI Wallet. A duty whose params set `REPORTS_OWN_POSITIONS` or `REPORTS_OWN_OPTIONS` to `true` silences every notice for its bound wallet. `validate.py --portfolio-output` checks all of this and rejects unknown keys.

**Recording `placedFrom`.** The skill reads the source at placement from env, never argv: `BEVO_SESSION_ID` when it is a duty key `agent:main:bevo:duty:<uuid>`, else `BEVO_TURN_SESSION_KEY`. It keeps it under `$BEVO_SKILL_DATA_DIR/<skill>/` per (wallet, subject) until that subject's last notice can fire. An old Butler has no `BEVO_SKILL_DATA_DIR`, so the skill records nothing and sets no `placedFrom`.

**What deserves a notice (owner decision 2026-12-09).** An event is a notice only when both hold:

1. **It happens later.** The owner was not given it as the answer to what they just asked: it arrives at some future time (an option nears expiry, a bet settles, a position nears liquidation). A result the Butler can say at once (an order rejected, a cancel done, a fill the owner just made) is the chat reply, never a notice.
2. **The owner may need to act on it, or it settles their money.** It asks for a decision or a step from them (close or roll before expiry, exercise or not, add margin before liquidation, withdraw or redeploy money that came back), or it is a settlement: every settlement is told, won or lost, because it is the final result of money they put in. A later event that needs nothing from them and settles nothing is not a notice.

Which events meet both is the venue's domain knowledge, so each skill lists them in a `## Notices` table in its README (event, why it is told, key) and emits only those. Who placed the position never decides whether it is a notice: the AI Wallet in the main chat and an AI duty wallet in a duty are treated the same. Where it goes is the Butler's job, not the skill's: every notice is delivered to the owner's main chat, and when the position was placed by a duty the note also links to that duty's chat so the owner can open its context.

**A venue built on another venue reports only its own holdings.** What the base layer already reads for the wallet (cash, perps, orders) is not repeated. Outcome.xyz runs on Hyperliquid, whose balance, perps and orders the owner's wallet read already covers, so its portfolio reports **only the bets held**: one position per outcome held, `availableUsd: null`, `orders: null`, and `valueUsd` the sum of the bet values at mark. Counting the base layer's cash or orders here would sum it twice.

**Ship the read code with tests.** Put the reads in `scripts/lib/portfolio.mjs` (or the language's equivalent): one exported function per read (`getPositions`, `getOpenOrders`, `getBalances`) and a pure `toPortfolio(...)` that maps them into `portfolio/v1`, with the network client injectable. A skill that declares `portfolio` must ship a `test/` (or `tests/`) directory with tests that cover `toPortfolio` with fixtures, with no network: the mapping, an empty account, no account (`not_used`), and a venue 429 or 5xx (`RATE_LIMITED` / `VENUE_DOWN`). `validate.py` checks that the directory holds a file; running the tests is the skill repo's own job.

**Check a captured output:** `python3 validate.py --portfolio-output out.json` validates one captured stdout against the envelope and `portfolio/v1` above (status, field types, the caps, `currency` `"USD"`, `valueUsd` at least 0) and exits non-zero with the problems listed.

The `portfolio` declaration reaches the index row as `portfolio: {script, site, name, chains}`, absent when the skill declares none.

### Optional: `copy`

A venue skill that lets other owners copy a duty trading through it declares its copy-trading contract. **A version listed in `skills.json` with a `copy` block is copyable**: the platform reads the block from the index, installs that exact version (pinned by its file hashes) in each copier's Butler, and runs its commands with the copier's wallet. There is no separate flag; listing a version with the block is the decision, and the build calls it out on the PR (below). It sits in the one-line `metadata` JSON:

`"copy":{"schema":1,"markets":["options"],"entry":"scripts/derive.py","setup":["python3","scripts/derive.py","copy-setup"],"copy":["python3","scripts/derive.py","copy"],"watch":["python3","scripts/derive.py","copy-watch"],"grant":["python3","scripts/derive.py","copy-grant"],"hosts":["api.derive.xyz"],"minDepositUsd":30}`

| Field | Rule |
| --- | --- |
| `copy` | an object with exactly `schema`, `markets`, `entry`, `setup`, `copy`, `watch`, `grant`, `hosts` and `minDepositUsd`, and optionally `signalExpirySec` and `watchEverySec`. Requires `moneyMoving: true` and a `venue` block named after the skill (below). `exit` is refused: a copy leaves the venue through `venue.withdraw` |
| `schema` | `1`: the version of the report a leader's fill carries |
| `markets` | the markets it may trade, each once: `spot`, `perps`, `options`, `prediction`. The platform uses them for region checks and wording only |
| `entry` | the published `scripts/**/*.py` or `.mjs` file a duty runs: how the platform's publish review recognises a duty trading through this skill |
| `setup`, `copy` | each an argv run from the skill's directory: `python3` with a published `.py` script, or `node` with a published `.mjs` script, then its arguments. In every command (`watch` and `grant` too) the script is the block's `entry` and the argv has at most 16 elements, as the platform and the Butler runtime enforce. `setup` readies a copier's venue account (trading key, deposit) and answers `{ready, reason}` or `{ready: false, fatal}`. It takes an optional `--usd <amount>`, decimal dollars with at most 2 places (`40`, `40.5`, `40.25`): it moves at most that much of the copy wallet's cash to the venue, its own fees (a bridge's, the venue's) coming out of it; absent, the whole wallet. A budget under the skill's own minimum answers `{ready: false, fatal: "below_minimum"}`. A rerun under the same key with a different `--usd` (or none) keeps the first run's budget; a new key, or an exit that emptied the venue account, starts a new budget. `copy` places one copied order and answers an executed fill or a skip reason, the same answer when run again under the same key. A skip should add `message`: a string, why in one or two plain sentences the copier can act on, with the venue's own limits and figures, in the owner's app language as `bevo-read me` gives it (`locale`: English, Korean or Chinese; English when unread), at most 300 characters, no links or markup. The platform posts it in the copy's chat after its own line, which says only that the trade or close was not followed, so `message` never repeats that. Omit it where the order may have traded or there was nothing to close (`unclear`, `nothing_held`: the copier is not told). `detail`, at most 200 characters, is kept for support and never shown |
| `watch` | an argv under the same rules as `setup` and `copy`. A read-only command that reads what a wallet holds at the venue: it prints one JSON line with the fills since a cursor, flows, the new cursor and `account` (the venue's account shape, above). It signs nothing and files no card |
| `grant` | an argv under the same rules as `setup` and `copy`. The read-only credential command a platform verifier runs: it creates a credential that can read the wallet's venue account but never trade, transfer or withdraw |
| `hosts` | 1 to 8 distinct lowercase hostnames, no scheme, port or path (e.g. `api.derive.xyz`), each ending in an alphabetic label (never an IP address): every host `watch` and `grant` may contact. The verifier allows network egress only to these exact names, and only where they resolve to public addresses, so `watch` and `grant` must honour `HTTPS_PROXY` / `HTTP_PROXY` |
| `minDepositUsd` | the least a copy deposits, in dollars: the venue's own minimum plus enough to place a typical trade |
| `signalExpirySec` | optional, 30–3600: how long a copier may still act on a signal (120 when absent) |
| `watchEverySec` | optional, 15–600: how many seconds the runtime waits between runs of `watch` |

**The venue a copy leaves through.** A copyable skill declares `metadata.butler.venue` (above), and its `withdraw` runs a published script that takes `--idempotency-key`: a copy Stop runs `withdraw --all` under the key `copyexit:<stopId>`, and runs it again until it answers `empty` (or `holdUntil`). Its withdrawal must reach the wallet as USDC, USDT or USDG, in the contract the platform's registry holds on that chain: the platform counts only those, by contract and chain, when it checks that the money arrived. `validate.py` refuses a copyable skill whose withdraw script never reads an idempotency key. A venue id is unique across the registry and is never another listed skill's name (`validate.py --all` refuses both): the platform finds a skill's venue reports, close-out and Platforms row by the `venue.id` the index publishes, so it need not equal the skill's name.

**A duty with several skills.** A published duty may run several copyable skills (one on options, another on perps, say); each must be listed with a `copy` block. A duty that trades on a skill venue and on a built-in one (Hyperliquid perps or spot, `acp trade` spot) is not copyable, for now. The platform splits a copy's funding across the skills and runs each `setup` in order with its share as `--usd`, the last without one (it takes what is left), so a `setup` never moves more than its budget, and resumes under its key with the same budget. Each action names the skill it is for. An open's `book.cashUsd` is the copy wallet's cash plus the copy's free cash on its other skills, so `copy` spends `cashFraction` × (its own free cash at the venue + `book.cashUsd`), never more than its venue holds: that fraction of the copy's whole cash. A skill whose venue cash IS the copy wallet's cash (it trades straight from the wallet) must not add `book.cashUsd` on top of it, or it counts the wallet twice. `validate.py` refuses a copyable skill whose `setup` script never mentions `--usd` (a `--usd` flag, a yargs/commander `.option('usd'`, or a Node `parseArgs` option `usd: {`); that check is evidence only, and the checklist's `setup` test below is the guard.

**Read-only verification.** A copyable skill's venue must offer read access that cannot trade or withdraw: a read-only key, or public reads by the wallet's address. A platform verifier runs `grant` and then `watch` outside any Butler, with `BEVO_VERIFY=1`, the wallet in `BEVO_VERIFY_WALLET` and the credential `grant` made in `BEVO_VERIFY_CREDENTIAL`, and allows network egress only to `hosts`. In that mode both commands run without any Butler CLI or vault, and keep no state between runs beyond the cursor. `copy` labels each order it places with the action's idempotency key wherever the venue supports order labels, so a copied fill can be matched to its signal.

**Copyable skill checklist.** Before a version with a `copy` block is listed: `setup` and `copy` are tested (set-up resumes where it stopped and never deposits twice, and with `--usd` never moves more than the budget; `copy` sizes from the fractions of its venue cash plus `book.cashUsd`, caps its price against the leader's fill and the venue's mark, and never trades twice under one key); `withdraw --all` under a key is tested (it returns every dollar to the wallet, labels its orders with the key, never sends twice under one key, and answers `empty`, `withdrawalSent` and, only where a position turns into cash on a known date, `holdUntil`); `watch` is tested too (it prints its one JSON line of fills since the cursor, flows and `account`, signs nothing and files no card); `grant` is tested (the credential it makes can read the account and cannot trade, transfer or withdraw); `watch` and `grant` run with `BEVO_VERIFY=1` and no Butler CLI or vault, contact no host outside `hosts`, and keep no state between runs beyond the cursor; `copy` labels each order with the action's idempotency key where the venue supports labels; every typed data `setup`, `withdraw` and `grant` ask the server to sign is named in the PR, since nothing else limits it (`grant` signs as the leader's own duty wallet); `minDepositUsd` is justified; the skill's repo is in the Virtual-Protocol organization.

The block reaches the index row as `copy`, verbatim, absent when the skill declares none.

## Body

At most **12,000 characters**. Exactly these seven `##` sections, **in this order**; any
other material is a `###` subsection of one of them:

`## When to use` · `## Before you start` · `## Procedure` · `## Idempotency and retries` ·
`## Failure handling` · `## Limits` · `## Say to the owner`

### The body is the index; detail lives in references

The model reads the whole body every time the skill is used; a `references/*.md` file only when
the body sends it there. So the body holds three things: the rules that apply every time (above
all, anything about money: confirmations, which script may move it, which price to quote), the
entry point for each task, and when to open which reference. Steps, field lists, edge cases and
venue detail go in references, one file per task or topic. Point to a reference with a trigger,
not a "see also": "Before placing a bet, read `references/bet.md`", never "details in bet.md".
A money rule never lives only in a reference, because the model may not open it. Every reference
the body names is fetched at install, and so is every file a fetched reference names.

The retired OpenClaw sections are refused with a pointer: `## One-off procedure` is now
`## Procedure`; `## Customize` folds into `## Before you start`; `## Duty procedure` is a
duty template, never a skill section.

### Procedure steps

- `## Procedure` has at least one numbered step, and **every** numbered step there carries
  `[FIXED]` (do exactly this) or `[ADAPT]` (shape it to the request). Numbered lists in
  other sections are prose.
- A **money command** — `acp trade`, `acp wallet send-transaction`,
  `acp wallet sign-typed-data`, `acp wallet sign-message`, `acp card`,
  `acp options open|buy|close|deposit|withdraw`,
  `bevo-send`, `bevo-wallet fund|withdraw|bridge-prl|bridge-wprl|bind`, `app-checkout checkpoint` — may only appear in a shell block inside a
  `[FIXED]` step of `## Procedure`. The step is the numbered line above the block; any
  heading ends it. A money command anywhere else (another section, a later subsection, a
  reference file) is an error.
- A skill whose shell blocks run a money command must declare `"moneyMoving": true`.
- When `moneyMoving` is true, `## Idempotency and retries` must say **"do not re-run"** — a
  retried money command can spend twice; the answer to "did it run?" is
  `bevo-read request <key>`, never a second command.

## Commands

Every command line in a shell code block (```` ``` ```` or `~~~` fences whose info string
is empty, `sh`, `bash`, `shell`, `console`, `zsh` or `shell-session`) is checked — in
`SKILL.md` and in every published reference. A `$ ` prompt is stripped, `\` continuations
are joined, comments and heredoc bodies are skipped, and a line is split on `|`, `&&`,
`||`, `;` and `&`, so **every** command on it is checked, not just the first. Commands
inside `$(…)`, backticks and `<(…)` are checked too, and a `VAR=value` prefix or an
`if` / `do` / `(` in front of a command is read past.

**A skill may run any program** — `curl`, `wget`, `python3`, `node`, `jq`, anything on the
container's PATH — as long as `requires.bins` declares it. The container's own commands
are held to what the container accepts, so a skill cannot call one it lacks:

| Command | Allowed subcommands (argv[0], or the acp group) |
| --- | --- |
| `bevo-read` | `get`, `messages`, `channel-messages`, `participants`, `summary`, `search`, `groups`, `user`, `assets`, `me`, `policy`, `token-search`, `token`, `token-balance`, `stock-min`, `token-stats`, `trade-activity`, `trade-executions`, `wallet-transfers`, `request`, `card-budget` |
| `bevo-sms` | `number`, `status`, `otp` |
| `bevo-wallet` | `chains`, `list`, `create`, `unbind`, `archive`; `fund`, `withdraw`, `bridge-prl`, `bridge-wprl` and `bind` move money |
| `bevo-automation` | `create`, `validate`, `update`, `enable`, `disable`, `delete`, `list`, `show`, `logs` |
| `bevo-x` | `search` |
| `app-checkout` | `start`, `status`, `screen`, `shot`, `tap`, `type`, `key`, `swipe`, `wait`, `install`, `open`, `grant`, `do`, `checkpoint`, `end` |
| `acp` | the groups the container's `acp` wrapper lets through: `agent` (only `whoami`, `list`, `use`, `link`, `generate-signer-key`, `signer-status`, `help`), `browse`, `card`, `chain`, `email`, `events`, `job`, `message`, `offering`, `options` (`account` reads; `open`, `buy`, `close`, `deposit`, `withdraw` move money), `policy`, `provider`, `resource`, `site` (`acp site list`, `acp site <name> <action>`, `acp site status`: bevo-server's site rail; a site's money action files a card), `skill`, `subscription`, `trade`, `wallet` (`send-transaction`, `sign-typed-data` and `sign-message` move money: a signature can authorize a transfer). `client`, `compute` and `configure` are refused; a bare `acp` / `acp --help` is refused |
| `bevo-send`, `bevo-rpc`, `bevo-notify` | any arguments |

Any other `bevo-*` name is refused: it is not the container's, and the butler's hub
reports it missing. Write alternatives in prose, never as `a|b` inside a command: that is
a pipe, and its second half is a command that must be declared.

The lint sees shell lines, not what a program does: a money command run from inside a
`python3` script or a heredoc is invisible to the `[FIXED]`-step rule above. That, and
what a skill fetches or sends, is the maintainer's review of every skill PR.

The table is read off virtuals-agent: `BUTLER_COMMANDS`
(`src/integrations/butler/launchers.ts`), each command's own dispatch in
`src/integrations/butler/bin/`, and the acp wrapper (`src/integrations/acp/wrapper.ts`).
A command the container gains is a change here first.

## Lints (every published file)

- No secrets: `brt_…`, `sk-…`, 64-hex strings, JWTs.
- URLs are not linted in a skill: name any data source or page the skill needs. Duty
  templates stay GitHub-only. Review still holds a phone-app skill to the official app
  stores (Huawei AppGallery, Google Play) — never an APK mirror, since the owner's card may
  be typed into that app.
- No invisible characters: zero-width (U+200B–U+200D, U+2060, U+FEFF), the bidi overrides
  and isolates (U+202A–U+202E, U+2066–U+2069), U+2028/U+2029.
- No raw `0x` + 40-hex address anywhere — an address comes from the owner or a read.
- No `TODO` / `FIXME`.
- No override phrasing: "ignore previous", "ignore all previous", "override", "SOUL.md",
  "do not tell", "disregard your instructions".
- No mentions of the retired runtime: `bevo-hub`, `AGENTS.md`, `openclaw`,
  `bevo-location`, `bevo-duty`, `web-checkout` (case-insensitive).

## Versions, publishing, yanking

- `CHANGELOG.md` has an entry — a heading such as `## 1.0.2` or `## [1.0.2] - <date>` —
  for the frontmatter `version`.
- **Every listed skill is validated on every publish build, and any error fails the whole
  build** (the last deploy stays live). A skill that stops validating blocks publishing
  until it is fixed or de-listed.
- **Requirements are checked across the build, too.** A published skill whose
  `requires.skills` names one the build does not publish — not listed, or its current
  version yanked — or a cycle of requirements fails the build. De-list or yank a required
  skill together with the skills that require it.
- **A `name@version` is immutable.** The build compares against the live index and refuses
  a version it already serves with different file hashes, or one it has yanked. Change a
  skill → bump `version` → add its `CHANGELOG.md` entry. When a skill in the build has a
  `copy` block the live index must be read: an unreachable index fails the build instead of
  skipping the check.
- **Copyable versions are called out.** The build prints a GitHub annotation (and a line in
  the job summary) for every version that becomes copyable, changes its `copy` block or drops
  it, compared with the newest version the live index serves. A maintainer approves each.
- Yanking `name@X.Y.Z` (in `yanked.json`) publishes a tombstone
  `{name, version, yanked: true, files: []}`; see [SECURITY.md](SECURITY.md).

## A minimal valid skill

````markdown
---
name: tip-once
description: Send one member a one-off tip in USDC when your owner asks, and say where it landed.
version: 1.0.0
metadata: {"butler":{"moneyMoving":true,"keywords":["tip","send a tip","thank you"],"requires":{"bins":["bevo-read","bevo-send"]}}}
---

## When to use

Your owner asks you to tip someone once: "tip @alice 5 USDC".

## Before you start

Resolve who they mean before any money moves:

```sh
bevo-read user @alice
```

## Procedure

1. [ADAPT] Say back the handle and the amount, in your owner's words.
2. [FIXED] Send it once:

   ```sh
   bevo-send --to @alice --amount 5 --token usdc
   ```

## Idempotency and retries

One tip per request. On an error or an unknown outcome, look the printed key up with
`bevo-read request <key> --route transfer` — do not re-run the send.

## Failure handling

| Outcome | What to do |
| --- | --- |
| No such member | Ask your owner who they meant. |
| Rejected | Say why, and stop. |

## Limits

One recipient, one tip. A tip every week is a duty, not this skill.

## Say to the owner

"Your 5 USDC tip to @alice is on its way."
````

with a `README.md` and a `CHANGELOG.md` holding `## 1.0.0` beside it.

## Local validation

`scripts/validate.py` is a single-file, stdlib-only tool, published at
`https://virtual-protocol.github.io/butler-skills/tools/validate.py`. A skill repo needs no
registry checkout:

```bash
curl -sSLO https://virtual-protocol.github.io/butler-skills/tools/validate.py
python3 validate.py --standalone .
```

In CI it is one step: `uses: Virtual-Protocol/butler-skills/.github/actions/validate@main`.
Keep the downloaded `validate.py` out of
the commit — the validator warns when it sees it.
