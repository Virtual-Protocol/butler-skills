# options-trading

The `options-trading` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills).
Since 2.19.0 it trades nothing itself: options trade on Derive, Paradex and Rysk, each
through its own skill (`derive-xyz`, `paradex-trade`, `rysk-finance`), and this skill is
the hand-off for an options ask that names no venue. This README is for the people
maintaining the skill. A butler receives `SKILL.md` and `references/**/*.md`; the registry
also serves the two retired duty templates under `templates/`.

- **Version:** 2.19.0 (`SKILL.md`), with `options-account` 8 and `options-lifecycle` 13,
  both retired. What changed in each release: `CHANGELOG.md`.
- **Registry name:** `options-trading`, listed in the hub's `skills.json` from
  `skills/options-trading`. The skill was `yield-notes` before 2.0.0. 2.19.0 is its last release: it is de-listed once the three venue skills are
  released, and the skills it requires stay installed.

## What it does

- **A venue named** (now or in the owner's answer): opens that venue's skill and follows it.
- **"My options"** with no venue: runs each venue skill's `account` read in place and
  answers per venue.
- **Anything else with no venue:** says what each venue does for that ask
  (`references/venues.md`), never ranked, and asks which.
- **Old duties** (`references/old-duties.md`): the read-only `options-account` and
  `options-lifecycle` are deleted without asking; `options-put-delivery`,
  `options-order-manager` and duties built with the old `make_duty.py` move money, so the
  owner is told and offered the venue skill's own duty.

`requires.skills` makes the hub install the three venue skills with this one, and its
sweep installs them on every Butler that already has it (not one whose owner edited it).

## Templates

| Template | Version | State |
| --- | --- | --- |
| `options-account` | 8 | Retired. Reads nothing, says once that the venue skills keep the Platforms rows now, and finishes. Listed with `forceUpdate`. |
| `options-lifecycle` | 13 | Retired. Reads nothing, says once that the venue skills send the expiry notices now, and finishes. Listed with `forceUpdate`. |
| `options-order-manager` | 2 | Left this skill in 2.19.0; served unchanged from the registry's `templates/options-order-manager` until options-trading is de-listed, so a running one can still be stopped with `STOP`. Moves money, so it is never force-updated. |
| `options-put-delivery` | 1 | Left this skill in 2.19.0; served unchanged from the registry's `templates/options-put-delivery` until options-trading is de-listed. Moves money, so it is never force-updated. |

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The registry's validator, from the repository root:

```sh
python3 scripts/validate.py --all
```
