#!/usr/bin/env python3
"""new_skill.py <name> — print the exact commands to add a new duty template or skill
to this monorepo.

Usage:
    scripts/new_skill.py my-dca            # a duty template under templates/my-dca/
    scripts/new_skill.py my-skill --skill  # a skill under skills/my-skill/

Checks the name (pattern, reserved list; bevo- is the container's bundled-command
namespace and is refused outright) and prints the directory layout, local validation
commands, and listing entry for templates.json or skills.json.

Python 3.11 stdlib only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESERVED_PATH = REPO_ROOT / "schema" / "reserved-names.json"

REGISTRY_REPO = "Virtual-Protocol/butler-skills"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
# Mastra's skill-name rule; a skill that breaks it is silently dropped.
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
TEAM_PREFIX = "butler-"
CONTAINER_PREFIX = "bevo-"


def repo_name_for(name: str) -> str:
    """Legacy helper: template `copytrade` -> `butler-skill-copytrade`."""
    base = name[len(TEAM_PREFIX):] if name.startswith(TEAM_PREFIX) else name
    return f"butler-skill-{base}"


def render(name: str, _owner: str) -> str:
    return f"""\
# {name} — a duty template lives in templates/{name}/ inside {REGISTRY_REPO}:
# recipe.json, duty.py and README.md. Three steps:

# 1. Create the template directory on a new branch:
git checkout -b templates/{name} origin/main
mkdir -p templates/{name}
#    Write templates/{name}/recipe.json (id "{name}", an integer version, a
#    description, the trigger kinds it accepts, a params JSON-Schema, and a
#    `status` that words each state duty.py reports — at least a "starting" line;
#    see TEMPLATE_STANDARD.md § Status line), templates/{name}/duty.py (the whole
#    program — waiters, `bevo.*` reads, `bevo.status("<state>", value=...)`, and
#    money through `acp trade ... --idempotency-key ...`) and templates/{name}/README.md.

# 2. Add one entry to templates.json (keep sorted by name):
#      {{"name": "{name}", "path": "templates/{name}"}}
#    Optionally add Korean and Chinese descriptions in i18n/descriptions.json:
#      {{"{name}": {{"ko": "...", "zh": "..."}}}}

# 3. Validate locally and open a PR to {REGISTRY_REPO}:
python3 scripts/check_registry.py
python3 scripts/validate.py templates/{name}
python3 tests/replay.py --standalone templates/{name} --fixture trade-activity-page
python3 scripts/build_index.py --dry-run
git add templates/{name} templates.json i18n/descriptions.json
git commit -m "templates: add {name}"
gh pr create --repo {REGISTRY_REPO} --base main --title "templates: add {name}"
#    Merging to main validates every entry and publishes dist/index.json and the
#    immutable per-version files onto the `dist` branch.
"""


def render_skill(name: str, _owner: str) -> str:
    return f"""\
# {name} — a skill lives in skills/{name}/ inside {REGISTRY_REPO}:
# SKILL.md, README.md and CHANGELOG.md (SKILL_STANDARD.md is the checklist).
# Three steps:

# 1. Create the skill directory on a new branch:
git checkout -b skills/{name} origin/main
mkdir -p skills/{name}
#    Write skills/{name}/SKILL.md — frontmatter `name: {name}`, `version: 1.0.0`,
#    a one-line `description` and ONE line of JSON `metadata` ({{"butler":
#    {{"moneyMoving", "keywords", "requires": {{"bins"}}}}}}), then the required
#    sections — plus README.md and CHANGELOG.md with a "## 1.0.0" entry.

# 2. Add one entry to skills.json (keep sorted by name):
#      {{"name": "{name}", "path": "skills/{name}"}}
#    Optionally add Korean and Chinese descriptions in i18n/descriptions.json:
#      {{"{name}": {{"ko": "...", "zh": "..."}}}}

# 3. Validate locally and open a PR to {REGISTRY_REPO}:
python3 scripts/check_registry.py
python3 scripts/validate.py skills/{name}
python3 scripts/build_index.py --dry-run
git add skills/{name} skills.json i18n/descriptions.json
git commit -m "skills: add {name}"
gh pr create --repo {REGISTRY_REPO} --base main --title "skills: add {name}"
#    Listing a skill is maintainer-only, and a moneyMoving skill needs two maintainer
#    reviews. Publishing is immutable per name@version: bump `version` in SKILL.md
#    and add a CHANGELOG.md entry on every change.
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Print the commands to create, validate and register a new duty template or skill."
    )
    parser.add_argument("name", help="the registry name (recipe.json's `id`, or SKILL.md's `name`), e.g. my-dca")
    parser.add_argument("--skill", action="store_true", help="a skill (SKILL.md, listed in skills.json) instead of a duty template")
    parser.add_argument("--owner", default="<you>", help="unused in monorepo mode (kept for CLI compatibility)")
    args = parser.parse_args()

    name = args.name
    if args.skill:
        if not SKILL_NAME_RE.match(name) or len(name) > 64:
            parser.error(f"a skill name must match ^[a-z0-9]+(-[a-z0-9]+)*$ (at most 64 chars), got {name!r}")
    elif not NAME_RE.match(name):
        parser.error(f"id must match ^[a-z0-9][a-z0-9-]{{1,63}}$, got {name!r}")

    reserved = set(json.loads(RESERVED_PATH.read_text()).get("reserved", []))
    if name in reserved:
        parser.error(f"{name!r} is a reserved name (schema/reserved-names.json)")
    if name.startswith(CONTAINER_PREFIX):
        parser.error(
            f"{name!r} uses the '{CONTAINER_PREFIX}' prefix — that is the container's bundled-command "
            f"namespace; nothing in the hub may use it"
        )

    sys.stdout.write(render_skill(name, args.owner) if args.skill else render(name, args.owner))
    return 0


if __name__ == "__main__":
    sys.exit(main())
