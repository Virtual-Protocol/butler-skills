#!/usr/bin/env python3
"""validate.py — the butler-skills CI validator.

Usage:
    scripts/validate.py <dir> [<dir> ...]        # registry mode: a checkout of a listed skill or template
    scripts/validate.py --all                    # clone and validate every templates.json AND skills.json entry
    scripts/validate.py <dir> --json             # machine-readable output
    scripts/validate.py --standalone <dir>       # any directory holding one skill or template (its own repo)

Standalone copy (no registry checkout needed — publish.yml puts this exact file on the
Pages site; an author runs it from their own repo):

    curl -sSLO https://virtual-protocol.github.io/butler-skills/tools/validate.py
    python3 validate.py --standalone .

This file is therefore a single-file tool: Python 3.11 stdlib only, no imports from the
other scripts, and the reserved-name list is embedded (schema/reserved-names.json is read
when it exists next to a registry checkout; tests assert the two agree).

The hub publishes two kinds, and a repository is exactly one of them — the kind is
read off the repo itself, never passed in:

  a duty template — `recipe.json`, `duty.py`, `README.md` at the root. A standing
  program: one Python program plus the manifest that names it, describes its
  settings and lists what triggers it accepts. (`recipe.json` present.)

  a skill — `SKILL.md`, `README.md`, `CHANGELOG.md` at the root. A playbook that
  teaches the butler a capability; the butler installs it on demand and Mastra
  lists it among the agent's skills. (`SKILL.md` present, no `recipe.json`.)

A repository holding both is refused. SKILL_STANDARD.md and TEMPLATE_STANDARD.md
write out every rule below.

Two modes:

  registry (default) — the directory is a checkout of an entry this registry
  lists, named after that entry in templates.json / skills.json, so the
  template's recipe.json `id` / the skill's frontmatter `name` must equal the
  directory name: that is the name it is published and installed under.
  `--all` clones every templates.json and skills.json entry at its ref into a
  temporary directory and validates those — and then holds the listed skills
  to each other: every skill a listed skill names in `requires.skills` must be
  listed too, and no requirements may form a cycle. The link itself — that
  `repo` is an https://github.com/<owner>/<repo> URL and that `ref` resolves —
  is scripts/check_registry.py's job, not this file's.

  --standalone — the directory is a skill or template repository checked out
  anywhere. The name comes from recipe.json / SKILL.md alone (it only has to be
  valid); every other rule is identical, except the one only a listing can
  answer — whether each skill in `requires.skills` is listed — which the
  registry PR and the publish build check.

Python 3.11 stdlib only. No network access except `--all`, which clones the
listed entries (nothing is checked out in this repo). Exits 1 on any failing
check and prints one field-by-field message per failure. This script is the
source of truth for what a passing PR looks like.
"""
from __future__ import annotations

import ast
import argparse
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = REPO_ROOT / "templates.json"
SCHEMA_PATH = REPO_ROOT / "schema" / "recipe.schema.json"
RESERVED_PATH = REPO_ROOT / "schema" / "reserved-names.json"

MAX_DESCRIPTION = 200  # composed into a 280-char field with a settings clause appended;
                       # a longer one is silently dropped by the caller.

# Tree rules, mirrored by the container's template installer (it refuses a
# checkout that breaks any of these before copying a single file).
MAX_TREE_FILES = 50
MAX_TREE_BYTES = 1024 * 1024
MAX_NODE_MODULES_BYTES = 150 * 1024 * 1024
NODE_MODULES_LIMIT_ENV = "BUTLER_SKILLS_MAX_NODE_MODULES_BYTES"
NPM_CI_TIMEOUT_S = 120
NPM_CI_ARGS = ["ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"]
NPM_AUDIT_TIMEOUT_S = 120
NPM_AUDIT_ARGS = ["audit", "signatures"]
NPM_NETWORK_ERROR_RE = re.compile(r"ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|network", re.I)
NPM_VERIFIED_SIG_RE = re.compile(r"(\d+) packages? ha(?:s|ve) (?:a )?verified registry signatures?")
NPM_VERIFIED_ATT_RE = re.compile(r"(\d+) packages? ha(?:s|ve) (?:a )?verified attestations?")
NPM_INSTALL_HOOKS = ("preinstall", "install", "postinstall", "prepare")
TREE_SKIP_NAMES = {".git", "__pycache__"}

REQUIRED_FILES = ("recipe.json", "duty.py", "README.md")

# `bevo-` is the container's own bundled-command namespace and is refused outright — a
# template with that prefix would collide with, or masquerade as, a bundled command.
CONTAINER_PREFIX = "bevo-"

# Mirror of schema/reserved-names.json (the source of truth in a registry checkout),
# embedded so the standalone copy of this file needs nothing beside it.
# tests/test_validate.py fails if the two drift.
RESERVED_NAMES_BUILTIN = frozenset({
    "bevo-onchain",
    "bevo-duty-creator",
    # Pre-rename name of bevo-duty-creator. Still reserved: the dir persists on
    # every console provisioned before the Duty rename.
    "bevo-automation-creator",
    "web-checkout",
    "bevo-skill-creator",
    "bevo-service-creator",
    # The two SKILL.md skills compiled into the butler image and written into
    # <workspace>/skills/ at boot. A hub skill under either name would collide with them.
    "acp-cli",
    "duty-code",
    "clawhub",
})

# Tooling a template author downloads next to recipe.json to validate locally;
# it must never be committed into the template — warn when seen.
TOOLING_FILES = ("validate.py", "replay.py", "stub_bevo.py")

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
SUPERSEDES_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}@\d+$")
TRIGGER_KINDS = {"timer", "group", "trade"}

# The JSON-Schema subset the container's params checker supports. Anything
# outside this keyword set is refused wherever it appears in `params` — a
# keyword the checker does not implement would silently do nothing.
PARAM_SCHEMA_KEYWORDS = {
    "type", "enum", "const", "minimum", "maximum", "minLength", "maxLength",
    "items", "default", "required", "additionalProperties", "description", "properties",
}
PARAM_SCHEMA_TYPES = {"object", "string", "number", "integer", "boolean", "array"}

SECRET_PATTERNS = [
    re.compile(r"\bbrt_[A-Za-z0-9]+"),
    re.compile(r"\bsk-[A-Za-z0-9]+"),
    re.compile(r"\b[0-9a-fA-F]{64}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),  # JWT
]

URL_RE = re.compile(r"https?://[^\s`)]+")
# Duty templates only. A skill may name any URL — its PR is read by a maintainer instead.
ALLOWED_URL_PREFIXES = ("https://github.com/Virtual-Protocol", "https://raw.githubusercontent.com/Virtual-Protocol")

# --- duty.py rules -----------------------------------------------------------------------

# The generators a duty's main loop iterates. Code with declared triggers that
# never calls one of these runs once and exits — a crash, not a duty.
# `batches` is a first-class waiter (the burst-shaped form of `events()`), so
# `for batch in bevo.batches():` alone must not be refused.
WAITERS = frozenset({
    "events", "trades", "messages", "transfers", "ticks", "polls", "webhooks", "frames", "batches",
})

# Everything a duty.py may import without shipping it: the SDK plus a small
# stdlib allowlist. A duty gets no site-packages of its own.
STDLIB_ALLOW = frozenset({
    "bevo", "json", "os", "re", "math", "datetime", "zoneinfo", "subprocess", "shlex",
    "time", "random", "collections", "itertools", "statistics",
})

FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_MODULES = {"socket", "urllib", "requests", "http"}

# Retired SDK names — a duty filed against one is a crash loop waiting to
# happen, so every refusal names the replacement. The nine money verbs were
# joined on 2026-09-21: there is no wrapper around `acp` any more, a duty runs
# the command directly (subprocess + a literal --idempotency-key).
_ACP_TRADE_REPLACEMENT = "run `acp trade` with subprocess and a literal --idempotency-key"
RETIRED_BEVO_CALLS = {
    "trade": _ACP_TRADE_REPLACEMENT,
    "execute": _ACP_TRADE_REPLACEMENT,
    "buy": _ACP_TRADE_REPLACEMENT,
    "sell": _ACP_TRADE_REPLACEMENT,
    "long": _ACP_TRADE_REPLACEMENT,
    "short": _ACP_TRADE_REPLACEMENT,
    "close": _ACP_TRADE_REPLACEMENT,
    "stock_buy": _ACP_TRADE_REPLACEMENT,
    "stock_sell": _ACP_TRADE_REPLACEMENT,
    "escalate": "bevo.prompt",
    "token": 'bevo.read("/token-search")',
    "is_stock": "no replacement — read spot.stocks[] via bevo.read(\"/user-assets\")",
}

# Money moves through a shelled `acp` command now: `subprocess.run(["acp", "trade", ...])`.
# Only these two-word acp command groups move the owner's money.
SHELL_CALL_ATTRS = {"run", "check_output", "Popen", "call", "check_call"}
MONEY_BIN = "acp"
MONEY_SUBCOMMANDS = {"trade", "wallet", "card", "options"}
IDEMPOTENCY_FLAG = "--idempotency-key"

# Every os.environ key a duty may read besides its own declared params.
ENV_ALLOWLIST = frozenset({
    "PARAMS", "BEVO_SERVICE_ID", "BEVO_SERVICE_NAME", "BEVO_SESSION_ID",
    "BEVO_SESSION_KEY", "BEVO_MODE", "BEVO_STATE_PATH",
})


class Issues:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, field: str, msg: str) -> None:
        self.errors.append(f"{field}: {msg}")

    def warn(self, field: str, msg: str) -> None:
        self.warnings.append(f"{field}: {msg}")

    @property
    def ok(self) -> bool:
        return not self.errors


# --- layout --------------------------------------------------------------------------------


def iter_tree(template_dir: Path):
    """Yield (path, relative-posix-path) for every entry below template_dir,
    skipping TREE_SKIP_NAMES at the top level only. Symlinks are yielded (not
    followed) so check_layout can refuse them; nested .git entries are yielded
    so it can refuse nested repositories."""
    for root, dirs, files in os.walk(template_dir, followlinks=False):
        root_path = Path(root)
        top = root_path == template_dir
        keep: list[str] = []
        for d in dirs:
            p = root_path / d
            if top and d in TREE_SKIP_NAMES:
                continue
            if d == "__pycache__":
                continue
            if p.is_symlink():
                yield p, p.relative_to(template_dir).as_posix()
                continue
            if d == ".git":
                yield p, p.relative_to(template_dir).as_posix()
                continue
            keep.append(d)
        dirs[:] = keep
        for f in files:
            if top and f in TREE_SKIP_NAMES:
                continue
            p = root_path / f
            yield p, p.relative_to(template_dir).as_posix()


def check_layout(template_dir: Path, issues: Issues) -> None:
    """recipe.json, duty.py and README.md must all exist at the root; the
    tree must carry no symlinks or nested repos and stay within the size caps
    the container's own clone path enforces."""
    for name in REQUIRED_FILES:
        if not (template_dir / name).is_file():
            issues.error("layout", f"missing required file: {name}")

    count = 0
    total = 0
    for p, rel in iter_tree(template_dir):
        if p.is_symlink():
            issues.error("layout", f"symlink not allowed: {rel}")
            continue
        base = p.name
        if base == ".gitmodules":
            issues.error("layout", f"nested submodules not allowed: {rel}")
            continue
        if base == ".git":
            issues.error("layout", f"nested git repository not allowed: {rel}")
            continue
        if p.is_file():
            count += 1
            total += p.stat().st_size
    if count > MAX_TREE_FILES:
        issues.error("layout", f"{count} files, must be <= {MAX_TREE_FILES}")
    if total > MAX_TREE_BYTES:
        issues.error("layout", f"{total} bytes in total, must be <= {MAX_TREE_BYTES}")
    for tool in TOOLING_FILES:
        if (template_dir / tool).is_file():
            issues.warn("layout", f"{tool} looks like downloaded hub tooling — keep it out of the commit")


# --- recipe.json -----------------------------------------------------------------------


def check_params_schema(node, path: str, issues: Issues) -> None:
    """Recurse into a `params` JSON-Schema fragment, refusing any keyword the
    container's params checker does not implement — a keyword outside this
    set would silently do nothing there, so a template author must never
    believe it works."""
    if not isinstance(node, dict):
        issues.error("params", f"{path}: must be an object, got {type(node).__name__}")
        return
    extra = set(node.keys()) - PARAM_SCHEMA_KEYWORDS
    if extra:
        issues.error("params", f"{path}: unsupported JSON-Schema keyword(s) {sorted(extra)}")
    t = node.get("type")
    if t is not None and t not in PARAM_SCHEMA_TYPES:
        issues.error("params", f"{path}.type: {t!r} is not one of {sorted(PARAM_SCHEMA_TYPES)}")
    props = node.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            issues.error("params", f"{path}.properties: must be an object")
        else:
            for name, sub in props.items():
                check_params_schema(sub, f"{path}.properties.{name}", issues)
    items = node.get("items")
    if items is not None:
        if isinstance(items, list):
            for i, sub in enumerate(items):
                check_params_schema(sub, f"{path}.items[{i}]", issues)
        else:
            check_params_schema(items, f"{path}.items", issues)
    required = node.get("required")
    if required is not None and not isinstance(required, list):
        issues.error("params", f"{path}.required: must be an array")


def check_params_conditionals(params: dict, issues: Issues) -> None:
    """Validate `params.allOf` — the ONE conditional shape the container's params
    checker implements (`conditionalClauses` in
    virtuals-agent/src/integrations/butler/bin/automation/recipe-params.mjs): a
    list of `{if: {properties: {<name>: {const: ...} | {enum: [...]}}}, then:
    {required: [...]}}` clauses at the ROOT of `params` only. `allOf` anywhere
    else in the tree stays refused by check_params_schema's keyword allowlist —
    this function is only ever called on the root node, never recursively.

    Semantics enforced here match the container exactly: a condition holds only
    when the named property is present on the filed params, and `then`
    contributes `required` alone (no other JSON-Schema effect). Anything wider
    (nested allOf, else, other if/then keywords, non-const/enum conditions) is
    refused so a template author can never believe a broader shape works.
    """
    all_of = params.get("allOf")
    if not isinstance(all_of, list) or not all_of:
        issues.error("params", "params.allOf: must be a non-empty array")
        return

    declared_props = params.get("properties")
    declared_props = declared_props if isinstance(declared_props, dict) else {}

    for i, clause in enumerate(all_of):
        prefix = f"params.allOf[{i}]"
        if not isinstance(clause, dict):
            issues.error("params", f"{prefix}: must be an object, got {type(clause).__name__}")
            continue
        extra = set(clause.keys()) - {"if", "then"}
        if extra:
            issues.error("params", f"{prefix}: unsupported key(s) {sorted(extra)} — only 'if' and 'then'")

        cond = clause.get("if")
        if not isinstance(cond, dict) or set(cond.keys()) != {"properties"}:
            issues.error("params", f"{prefix}.if: must be an object with exactly the key 'properties'")
        else:
            cond_props = cond.get("properties")
            if not isinstance(cond_props, dict) or not cond_props:
                issues.error("params", f"{prefix}.if.properties: must be a non-empty object")
            else:
                for name, sub in cond_props.items():
                    cprefix = f"{prefix}.if.properties.{name}"
                    if name not in declared_props:
                        issues.error("params", f"{cprefix}: {name!r} is not declared in params.properties")
                        continue
                    if not isinstance(sub, dict) or len(sub) != 1 or next(iter(sub)) not in ("const", "enum"):
                        issues.error(
                            "params",
                            f"{cprefix}: must be an object with exactly one key, 'const' or 'enum'",
                        )
                        continue
                    key = next(iter(sub))
                    value = sub[key]
                    if key == "enum" and (not isinstance(value, list) or not value):
                        issues.error("params", f"{cprefix}.enum: must be a non-empty array")
                        continue
                    prop_enum = declared_props[name].get("enum") if isinstance(declared_props[name], dict) else None
                    if isinstance(prop_enum, list) and prop_enum:
                        candidates = value if key == "enum" else [value]
                        bad = [v for v in candidates if v not in prop_enum]
                        if bad:
                            issues.error(
                                "params",
                                f"{cprefix}.{key}: value(s) {bad!r} not in {name!r}'s own enum {prop_enum!r}",
                            )

        then = clause.get("then")
        if not isinstance(then, dict) or set(then.keys()) != {"required"}:
            issues.error("params", f"{prefix}.then: must be an object with exactly the key 'required'")
        else:
            required = then.get("required")
            if not isinstance(required, list) or not required or not all(isinstance(r, str) for r in required):
                issues.error("params", f"{prefix}.then.required: must be a non-empty array of strings")
            else:
                for name in required:
                    if name not in declared_props:
                        issues.error(
                            "params", f"{prefix}.then.required: {name!r} is not declared in params.properties"
                        )


def check_start_amount(rules, params, issues: Issues) -> None:
    """`startAmount`: what the Start card proposes, as [{setting, times}]. A rule that names
    no numeric setting would be skipped at filing and the card would fall back to a guess."""
    if not isinstance(rules, list) or not 1 <= len(rules) <= 4:
        issues.error("startAmount", "must be an array of 1 to 4 {setting, times} rules")
        return
    props = params.get("properties") if isinstance(params, dict) else None
    props = props if isinstance(props, dict) else {}
    for i, rule in enumerate(rules):
        at = f"startAmount[{i}]"
        if not isinstance(rule, dict) or set(rule) - {"setting", "times"}:
            issues.error(at, "must be an object holding only setting and times")
            continue
        setting = rule.get("setting")
        declared = props.get(setting) if isinstance(setting, str) else None
        if not isinstance(declared, dict) or declared.get("type") not in ("number", "integer"):
            issues.error(f"{at}.setting", f"{setting!r} must name a number or integer setting in params.properties")
        times = rule.get("times", 1)
        if isinstance(times, bool) or not isinstance(times, (int, float)) or not 0 < times <= 100:
            issues.error(f"{at}.times", f"must be a number above 0 and at most 100, got {times!r}")


def check_recipe_json(recipe: dict, expected_id: str | None, issues: Issues, skill_template: bool = False) -> None:
    """expected_id is the directory/registry name in registry mode, or None
    in --standalone mode (the id only has to be a valid template id there).
    skill_template: a template a skill ships, which takes the skill's version."""
    for req in ("id", "description", "params") if skill_template else ("id", "version", "description", "params"):
        if req not in recipe:
            issues.error(req, "required field missing")
    if skill_template and "version" in recipe:
        issues.error("version", "a skill's template takes the skill's SKILL.md version; drop `version`")

    rid = recipe.get("id")
    if rid is not None:
        if not isinstance(rid, str) or not ID_RE.match(rid):
            issues.error("id", f"must match ^[a-z0-9][a-z0-9-]{{1,63}}$, got {rid!r}")
        elif expected_id is not None and rid != expected_id:
            issues.error("id", f"recipe.json id {rid!r} must equal the registry name {expected_id!r}")

    version = recipe.get("version")
    if version is not None and (not isinstance(version, int) or isinstance(version, bool) or version < 1):
        issues.error("version", f"must be a positive integer, got {version!r}")

    description = recipe.get("description")
    if description is not None:
        if not isinstance(description, str) or not description.strip():
            issues.error("description", "must be a non-empty string")
        elif len(description) > MAX_DESCRIPTION:
            issues.error("description", f"must be <= {MAX_DESCRIPTION} chars, got {len(description)}")

    keywords = recipe.get("keywords")
    if keywords is not None and (not isinstance(keywords, list) or not all(isinstance(k, str) for k in keywords)):
        issues.error("keywords", "must be an array of strings")

    triggers = recipe.get("triggers")
    if triggers is not None:
        if not isinstance(triggers, list):
            issues.error("triggers", "must be an array")
        else:
            unknown = set(triggers) - TRIGGER_KINDS
            if unknown:
                issues.error("triggers", f"unknown trigger kind(s) {sorted(unknown)}; only {sorted(TRIGGER_KINDS)}")

    supersedes = recipe.get("supersedes")
    if supersedes is not None:
        if not isinstance(supersedes, list):
            issues.error("supersedes", "must be an array")
        else:
            for spec in supersedes:
                if not isinstance(spec, str) or not SUPERSEDES_RE.match(spec):
                    issues.error("supersedes", f"{spec!r} must be <id>@<version>")

    keys = recipe.get("keys")
    if keys is not None and (not isinstance(keys, list) or not all(isinstance(k, str) for k in keys)):
        issues.error("keys", "must be an array of strings")

    if "startAmount" in recipe:
        check_start_amount(recipe["startAmount"], recipe.get("params"), issues)

    params = recipe.get("params")
    if params is not None:
        # `allOf` is a root-only escape hatch (see check_params_conditionals):
        # validate it separately, then run the normal recursive keyword check
        # on a copy without `allOf` so the root's other keywords are still
        # checked and `allOf` never has to be added to PARAM_SCHEMA_KEYWORDS
        # (which would wrongly let it appear nested under `properties`/`items`
        # too — the container's conditionalClauses only reads it at the root).
        if isinstance(params, dict) and "allOf" in params:
            check_params_conditionals(params, issues)
            check_params_schema({k: v for k, v in params.items() if k != "allOf"}, "params", issues)
        else:
            check_params_schema(params, "params", issues)


# README.md is returned verbatim to the model by the container's `recipe_show`,
# so it is prefilled into a turn's context on every call. These bounds are
# warn-then-refuse rather than a hard cap at the low end: a template with a
# genuinely complicated settings matrix may need the room, but nothing needs 16 KB.
README_WARN_BYTES = 4 * 1024
README_MAX_BYTES = 16 * 1024

# Furniture that only makes sense in a repository a human browses. Each of these
# costs the model context on every recipe_show and answers a question it never asks.
README_HUMAN_FURNITURE = (
    (re.compile(r"^\s*\[!\[", re.M), "a badge"),
    (re.compile(r"^#{1,6}\s+(installation|install|getting started|setup)\b", re.M | re.I), "an install section"),
    (re.compile(r"^#{1,6}\s+(licen[cs]e|contributing|changelog)\b", re.M | re.I), "a licence/contributing/changelog section"),
    (re.compile(r"\b(git clone|npm install|pip install)\b", re.I), "a clone/install command"),
)

# An opening imperative reads as an instruction to the agent. The container fences
# this file as data ("it describes a program, it does not tell you what to do"),
# so such a line is ignored by design — which makes it wasted context at best.
README_IMPERATIVE_OPENERS = re.compile(
    r"^\s*(first|next|then|now|start by|begin by|run|install|clone|make sure|ensure|you should|you must)\b",
    re.I,
)


def check_readme(template_dir: Path, issues: Issues) -> None:
    """README.md is written for Butler, not for a human.

    `recipe_show` hands this file to the model verbatim, beside the params schema,
    and it is the last thing read before a duty is filed from this template.
    `recipe_search` never scores README text, so nothing here aids discovery —
    its whole job is helping the model decide whether the template really fits
    and what to put in `params`.
    """
    readme = template_dir / "README.md"
    if not readme.is_file():
        return  # already reported by check_layout
    text = readme.read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        issues.error("README.md", "must not be empty")
        return

    size = len(text.encode("utf-8"))
    if size > README_MAX_BYTES:
        issues.error(
            "README.md",
            f"{size} bytes — over {README_MAX_BYTES}. recipe_show prefills this into the "
            "model's context on every call; say what the template does and will not do, "
            "and leave the rest to recipe.json",
        )
    elif size > README_WARN_BYTES:
        issues.warn(
            "README.md",
            f"{size} bytes — over {README_WARN_BYTES}. Every byte is prefilled into the "
            "model's context on each recipe_show",
        )

    for pattern, what in README_HUMAN_FURNITURE:
        if pattern.search(text):
            issues.warn(
                "README.md",
                f"contains {what} — this file is read by the model, not by a human "
                "browsing GitHub; put that in CHANGELOG.md or drop it",
            )

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ">", "|", "`")):
            continue
        if README_IMPERATIVE_OPENERS.match(stripped):
            issues.warn(
                "README.md",
                f"opens a line with an instruction ({stripped[:40]!r}) — the container "
                "hands this file to the model as DATA, not instructions, so describe "
                "what the program does rather than telling the reader what to do",
            )
        break


def check_reserved(rid: str, reserved: set[str], issues: Issues) -> None:
    if not rid:
        return
    if rid in reserved:
        issues.error("id", f"{rid!r} is reserved (schema/reserved-names.json)")
    if rid.startswith(CONTAINER_PREFIX):
        issues.error(
            "id",
            f"{rid!r} uses the '{CONTAINER_PREFIX}' prefix, which is the container's bundled-command "
            f"namespace — templates may never use it",
        )


#: A Platforms row's site: an https origin and nothing after it.
PLATFORM_SITE_RE = re.compile(r"^https://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+/?$")


def platform_sites(template_dir: Path) -> set[str]:
    """The sites duty.py passes to bevo.platform_balance() as a literal first argument.

    A Platforms row is keyed by its site, and bevo-platforms takes only a full https
    URL, so a template that keeps one has to name it. That origin, exactly, is the one
    outside URL a template may carry; a variable, a path or another host is not."""
    duty = template_dir / "duty.py"
    try:
        tree = ast.parse(duty.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    sites: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _attr_call_name(node.func) != ("bevo", "platform_balance"):
            continue
        args = node.args[:1] + [kw.value for kw in node.keywords if kw.arg == "site"]
        for arg in args:
            site = _const_str(arg)
            if site and PLATFORM_SITE_RE.match(site):
                sites.add(site.rstrip("/"))
    return sites


def check_secrets_and_urls(full_text: str, issues: Issues, sites: set[str] = frozenset()) -> None:
    for pat in SECRET_PATTERNS:
        m = pat.search(full_text)
        if m:
            issues.error("secrets-lint", f"looks like a credential: {m.group(0)[:12]}...")
    for m in URL_RE.finditer(full_text):
        url = m.group(0)
        # URL_RE runs on through quotes and commas: "https://x.com", is one match.
        if url.rstrip("\"',;.").rstrip("/") in sites:
            continue
        if not any(url.startswith(p) for p in ALLOWED_URL_PREFIXES):
            issues.error("url-lint", f"disallowed URL {url!r} (only github.com/Virtual-Protocol links allowed)")
    if "​" in full_text:
        issues.error(
            "invisible-char-lint",
            "file contains U+200B (zero-width space) — this can hide code-fence-breaking "
            "tricks and paste invisibly into a copy; remove it",
        )


# --- duty.py ---------------------------------------------------------------------------


def _attr_call_name(node: ast.AST) -> tuple[str | None, str | None]:
    """(base, attr) for a `base.attr(...)` Call's func, else (None, None)."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id, node.attr
    return None, None


def _const_str(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_os_environ(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
    )


def _contains_waiter_call(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            base, attr = _attr_call_name(sub.func)
            if base == "bevo" and attr in WAITERS:
                return True
    return False


# --- status line ---------------------------------------------------------------------------
#
# A duty's row in the owner's Duties list is its title and one status line. The
# code reports which state it is in and the values it measured —
# bevo.status("bought", n=3) — and recipe.json `status` words each state, so the
# wording can be read and checked here, and changed without touching the code.
# The container enforces the same rules on a duty Butler writes itself
# (virtuals-agent status-template.mjs `wordingIssues`); keep the two alike.

STATUS_STATE_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
STATUS_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
STATUS_MAX_TEXT = 120
STATUS_MAX_STATES = 12
#: The row fits about this many characters after "On · ", measured with {next}
#: as its longest phrase ("in 59 min") and each value at five characters.
STATUS_FITS = 46
#: Values every status line may use, whatever the code passes.
STATUS_BUILTINS = {"next", "ran", "day", "runs_today"}
#: A state the duty never acts again after, or one only the owner can clear:
#: it needs no next run.
STATUS_RESTING = re.compile(r"^(done|finished|complete|completed|stopped|ended|expired|exhausted|closed|paused|blocked)(_|$)")
#: Words that only lead into a time — "next {next}" still says nothing about what happens then.
STATUS_LEAD_INS = {"next", "at", "by", "on", "the", "in", "from", "until", "till", "·", "—", "-"}
#: Listed templates published before a status line was required: they warn
#: instead of failing until they add one. Never add to this set — a template
#: leaves it when it words its row (2026-10-20: x-portfolio@v2 has none).
STATUS_OPTIONAL_LISTED = {"x-portfolio"}


def _literal_states(node) -> list[str] | None:
    """The state names an argument can be: a literal, or `"a" if x else "b"`
    chains of literals. None when any branch is not a literal."""
    if isinstance(node, ast.IfExp):
        body, orelse = _literal_states(node.body), _literal_states(node.orelse)
        return None if body is None or orelse is None else body + orelse
    value = _const_str(node)
    return None if value is None else [value]


def _status_calls(tree: ast.AST) -> list[tuple[int, str | None, set[str]]]:
    """Every bevo.status(...) call, one row per state it can report:
    (line, literal state or None, value names)."""
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "status"
                and isinstance(func.value, ast.Name) and func.value.id == "bevo"):
            continue
        states = _literal_states(node.args[0]) if node.args else None
        names = {kw.arg for kw in node.keywords if kw.arg and kw.arg not in ("last", "next_at")}
        for state in states or [None]:
            calls.append((node.lineno, state, names))
    return calls


def check_status(template_dir: Path, recipe: dict, standalone: bool, issues: Issues) -> None:
    """recipe.json `status` against the bevo.status() calls in duty.py.

    Missing altogether is a refusal (2026-10-20): the row is all the owner
    sees of a duty, and without it it can only say when the duty last ran.
    Only a listed template published before the rule (STATUS_OPTIONAL_LISTED)
    warns instead, so it keeps publishing until it adds one.
    """
    duty = template_dir / "duty.py"
    try:
        tree = ast.parse(duty.read_text(encoding="utf-8")) if duty.is_file() else None
    except SyntaxError:
        return  # check_duty_py reports it
    calls = _status_calls(tree) if tree is not None else []
    status = recipe.get("status")

    if status is None and not calls:
        msg = ("no status line: duty.py never calls bevo.status() and recipe.json has no `status`, "
               "so the owner's Duties row can only say when it last ran — add a `status` with at "
               "least a \"starting\" line (TEMPLATE_STANDARD.md § Status line)")
        if recipe.get("id") in STATUS_OPTIONAL_LISTED:
            issues.warn("status", msg)
        else:
            issues.error("status", msg)
        return
    if status is None:
        issues.error("status", "duty.py calls bevo.status() but recipe.json has no `status` to word it")
        return
    if not isinstance(status, dict) or not status:
        issues.error("status", "must be an object of state name -> line")
        return
    if len(status) > STATUS_MAX_STATES:
        issues.error("status", f"has {len(status)} states; keep it to {STATUS_MAX_STATES}")
    if not calls:
        issues.warn("status", "recipe.json words states but duty.py never calls bevo.status(), so only \"starting\" ever shows")

    for line, state, _ in calls:
        if state is None:
            issues.error("duty.py", f"line {line}: bevo.status() takes a state name as a literal string "
                                    "(bevo.status(\"bought\", n=n)); the words belong in recipe.json `status`")
        elif state not in status:
            issues.error("status", f"duty.py line {line} reports \"{state}\", which `status` does not word")
    if "starting" not in status:
        issues.error("status", "add a \"starting\" line: it shows until the first run")

    params = recipe.get("params") if isinstance(recipe.get("params"), dict) else {}
    settings = set((params.get("properties") or {}).keys())
    timer = "timer" in (recipe.get("triggers") or [])
    available = STATUS_BUILTINS | settings
    for _, _, names in calls:
        available |= names

    for state, entry in status.items():
        where = f"status.{state}"
        if not STATUS_STATE_RE.match(state):
            issues.error(where, "state names are lowercase letters, digits and _")
        if isinstance(entry, str):
            parts = [entry]
        elif isinstance(entry, dict) and entry and set(entry) <= {"last", "next"}:
            parts = [entry.get("last"), entry.get("next")]
            parts = [p for p in parts if p is not None]
        else:
            issues.error(where, "must be a line, or {\"last\": ..., \"next\": ...}")
            continue
        if not all(isinstance(p, str) and p.strip() for p in parts):
            issues.error(where, "has an empty line")
            continue
        for p in parts:
            if len(p) > STATUS_MAX_TEXT:
                issues.error(where, f"is {len(p)} characters; keep each line to {STATUS_MAX_TEXT}")
        text = " · ".join(parts)
        for name in STATUS_PLACEHOLDER_RE.findall(text):
            if name not in available:
                issues.error(where, f"uses {{{name}}}, which neither the code nor a setting supplies")
        for part in text.split(" · "):
            at = part.find("{next}")
            if at == -1:
                continue
            lead = [w for w in part[:at].split() if w.lower() not in STATUS_LEAD_INS]
            if not lead:
                issues.error(where, f"\"{part.strip()}\" does not say what happens at that time "
                                    "(\"next buy {next}\", not \"next {next}\")")
        filled = STATUS_PLACEHOLDER_RE.sub(lambda m: "in 59 min" if m.group(1) == "next" else "12345", text)
        if len(filled) > STATUS_FITS:
            issues.error(where, f"is about {len(filled)} characters filled; the row fits {STATUS_FITS}")

    # A timer duty says when it acts next: on its first line, and on at least
    # one line after the first run — not on every line. Every line was too
    # much for a timer duty that really waits on a price: no wording fit both
    # that and the row's width (the container's farm duty, 2026-10-20; the
    # container holds the same rule, wordingIssues in status-template.mjs).
    if timer:
        def has_next(entry) -> bool:
            parts = [entry] if isinstance(entry, str) else [entry.get("last"), entry.get("next")] if isinstance(entry, dict) else []
            return any(isinstance(p, str) and "{next}" in p for p in parts)
        starting = status.get("starting")
        if starting is not None and not has_next(starting):
            issues.error("status.starting", "never says when the first run is ({next})")
        running = [state for state in status if state != "starting" and not STATUS_RESTING.match(state)]
        if running and not any(has_next(status[state]) for state in running):
            issues.error("status", "no line after the first run says when the duty acts next ({next}); put it "
                                   "on the state shown most, or name a state it never runs after done/finished/paused/...")


# bevo.notify("bought", n=3) — and recipe.json `notes` words each note, the
# status line's twin for what the duty tells its owner, so a note can be put in
# the owner's language without touching the code. The container holds the same
# rules (virtuals-agent note-template.mjs `noteTemplateErrors`); keep the two alike.

NOTES_MAX = 16
NOTES_MAX_TEXT = 500
#: A lock-screen line; the server sends no more of it.
NOTES_MAX_PUSH = 80
#: bevo-server's /notify takes these from a duty; none of them moves money.
NOTE_KINDS = {"progress"}
#: Values every note may use. Not {next}: a note is read later, when "in 8 min" is wrong.
NOTE_BUILTINS = {"ran", "day", "runs_today"}


def _note_calls(tree: ast.AST) -> list[tuple[int, str, list[str] | None, set[str]]]:
    """Every bevo.notify(...) and bevo.done(...) call: (line, call, the literal
    names its text can be or None, value names)."""
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in ("notify", "done")
                and isinstance(func.value, ast.Name) and func.value.id == "bevo"):
            continue
        first = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg in ("text", "summary")), None)
        names = _literal_states(first) if first is not None else None
        skip = {"quiet", "push", "text"} if func.attr == "notify" else {"summary"}
        values = {kw.arg for kw in node.keywords if kw.arg and kw.arg not in skip}
        calls.append((node.lineno, func.attr, names, values))
    return calls


def check_notes(template_dir: Path, recipe: dict, issues: Issues) -> None:
    """recipe.json `notes` against the bevo.notify() / bevo.done() calls in duty.py.

    Optional: a note written out in the code is still sent as written. But a
    call that passes values names a note, and that note must be worded here.
    """
    duty = template_dir / "duty.py"
    try:
        tree = ast.parse(duty.read_text(encoding="utf-8")) if duty.is_file() else None
    except SyntaxError:
        return  # check_duty_py reports it
    calls = _note_calls(tree) if tree is not None else []
    notes = recipe.get("notes")
    if notes is not None and (not isinstance(notes, dict) or not notes):
        issues.error("notes", "must be an object of note name -> text")
        return
    worded = notes or {}

    named: set[str] = set()
    for line, call, names, values in calls:
        if not values:
            named.update(n for n in names or [] if n in worded)
            continue
        if names is None:
            issues.error("duty.py", f"line {line}: bevo.{call}() with values names its note as a literal string "
                                    f"(bevo.{call}(\"bought\", n=n)); the words belong in recipe.json `notes`")
            continue
        for name in names:
            if name in worded:
                named.add(name)
            else:
                issues.error("notes", f"duty.py line {line} sends note \"{name}\", which `notes` does not word")
    if notes is None:
        return
    if len(notes) > NOTES_MAX:
        issues.error("notes", f"has {len(notes)} notes; keep it to {NOTES_MAX}")

    params = recipe.get("params") if isinstance(recipe.get("params"), dict) else {}
    available = NOTE_BUILTINS | set((params.get("properties") or {}).keys())
    for _, _, _, values in calls:
        available |= values

    for name, entry in notes.items():
        where = f"notes.{name}"
        if not STATUS_STATE_RE.match(name):
            issues.error(where, "note names are lowercase letters, digits and _")
        if isinstance(entry, str):
            lines = {"text": entry}
        elif isinstance(entry, dict) and set(entry) <= {"text", "push", "kind"}:
            lines = {k: entry[k] for k in ("text", "push") if k in entry}
            if "kind" in entry and entry["kind"] not in NOTE_KINDS:
                issues.error(where, f"kind is {entry['kind']!r}; the one kind is \"progress\"")
        else:
            issues.error(where, "must be a text, or {\"text\", \"push\", \"kind\"}")
            continue
        if not all(isinstance(t, str) and t.strip() for t in lines.values()) or "text" not in lines:
            issues.error(where, "needs its text, and no empty line")
            continue
        if len(lines["text"]) > NOTES_MAX_TEXT:
            issues.error(where, f"is {len(lines['text'])} characters; keep it to {NOTES_MAX_TEXT}")
        if len(lines.get("push", "")) > NOTES_MAX_PUSH:
            issues.error(where, f"push is {len(lines['push'])} characters; keep it to {NOTES_MAX_PUSH}")
        for placeholder in STATUS_PLACEHOLDER_RE.findall(" ".join(lines.values())):
            if placeholder == "next":
                issues.error(where, "uses {next}: a note is read later, so say the time with a value of your own")
            elif placeholder not in available:
                issues.error(where, f"uses {{{placeholder}}}, which neither the code nor a setting supplies")
        if name not in named:
            issues.warn(where, "duty.py never sends this note")


def check_duty_py(template_dir: Path, recipe: dict, issues: Issues) -> None:
    duty_path = template_dir / "duty.py"
    if not duty_path.is_file():
        return  # already reported by check_layout

    src = duty_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src, filename=str(duty_path))
    except SyntaxError as e:
        issues.error("duty.py", f"ast parse failed: {e}")
        return

    has_import_bevo = False
    uses_bevo_attr = False

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                base = alias.name.split(".")[0]
                if alias.name == "bevo":
                    has_import_bevo = True
                    if alias.asname:
                        issues.error("duty.py", "forbidden: aliasing 'import bevo as ...'")
                elif base not in STDLIB_ALLOW:
                    issues.error("duty.py", f"line {node.lineno}: forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "bevo":
                issues.error("duty.py", f"line {node.lineno}: forbidden: 'from bevo import ...' (use 'import bevo')")
            elif node.module and node.module.split(".")[0] not in STDLIB_ALLOW:
                issues.error("duty.py", f"line {node.lineno}: forbidden import: {node.module}")

        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "bevo":
            uses_bevo_attr = True

        if isinstance(node, ast.Call):
            fname = None
            base = attr = None
            if isinstance(node.func, ast.Name):
                fname = node.func.id
            elif isinstance(node.func, ast.Attribute):
                base, attr = _attr_call_name(node.func)
                fname = attr
                if base == "os" and attr in ("system", "popen"):
                    issues.error("duty.py", f"line {node.lineno}: forbidden call: os.{attr}(...)")
            # Only a BARE call is the builtin. `re.compile(...)` is an attribute
            # call on an allowed module and is used by every shipped template to
            # precompile an address pattern; reading it as the builtin `compile`
            # refused the two templates this registry exists to serve.
            if isinstance(node.func, ast.Name) and fname in FORBIDDEN_CALLS:
                issues.error("duty.py", f"line {node.lineno}: forbidden call: {fname}(...)")
            if base in FORBIDDEN_MODULES:
                issues.error("duty.py", f"line {node.lineno}: forbidden call into {base}.{attr}(...)")

            if base == "bevo" and attr in RETIRED_BEVO_CALLS:
                issues.error(
                    "duty.py",
                    f"line {node.lineno}: bevo.{attr}(...) is retired — {RETIRED_BEVO_CALLS[attr]}",
                )

            if base == "subprocess" and attr in SHELL_CALL_ATTRS:
                _check_shell_money_call(node, issues)

        if isinstance(node, ast.While):
            test_is_true = isinstance(node.test, ast.Constant) and node.test.value is True
            if test_is_true and not _contains_waiter_call(node):
                issues.error(
                    "duty.py",
                    f"line {node.lineno}: 'while True:' with no waiter call inside it "
                    f"(bevo.{'/'.join(sorted(WAITERS))}) never yields to the supervisor",
                )

    if uses_bevo_attr and not has_import_bevo:
        issues.error("duty.py", "uses bevo.* but never 'import bevo'")

    triggers = recipe.get("triggers") or []
    if triggers and not _contains_waiter_call(tree):
        issues.error(
            "duty.py",
            f"recipe.json declares triggers {triggers!r} but duty.py never calls a waiter "
            f"(bevo.{'/'.join(sorted(WAITERS))})",
        )

    # os.environ keys read, other than what recipe.json's params declare or the
    # runtime always provides.
    declared = set((recipe.get("params") or {}).get("properties") or {}) | ENV_ALLOWLIST
    env_keys: set[tuple[str, int]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _is_os_environ(node.value):
            key = _const_str(node.slice)
            if key:
                env_keys.add((key, node.lineno))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get" and _is_os_environ(node.func.value) and node.args:
                key = _const_str(node.args[0])
                if key:
                    env_keys.add((key, node.lineno))
    undeclared = sorted({k for k, _ in env_keys if k not in declared})
    if undeclared:
        issues.error("duty.py", f"os.environ keys not declared in params.properties: {undeclared}")


def _check_shell_money_call(node: ast.Call, issues: Issues) -> None:
    """`subprocess.run(["acp", "trade", ...])`-shaped calls are how a duty now
    spends. Refuse one that omits a literal --idempotency-key; warn (never
    refuse) when the argv is not a literal list, since the key cannot be read
    statically in that shape."""
    if not node.args:
        return
    first = node.args[0]
    if not isinstance(first, (ast.List, ast.Tuple)):
        issues.warn(
            "duty.py",
            f"line {node.lineno}: subprocess argv is not a literal list — cannot verify "
            f"statically whether this is a money command with an {IDEMPOTENCY_FLAG}",
        )
        return

    elts = first.elts
    literal = [_const_str(e) for e in elts]
    has_dynamic = any(e is None for e in literal) or any(isinstance(x, ast.Starred) for x in elts)

    if len(literal) < 2 or literal[0] != MONEY_BIN or literal[1] not in MONEY_SUBCOMMANDS:
        return  # not a recognized acp money command

    literal_strs = [s for s in literal if s is not None]
    if IDEMPOTENCY_FLAG in literal_strs:
        return
    if has_dynamic:
        issues.warn(
            "duty.py",
            f"line {node.lineno}: acp {literal[1]} argv is partly dynamic — cannot verify "
            f"statically that it carries {IDEMPOTENCY_FLAG}",
        )
    else:
        issues.error(
            "duty.py",
            f"line {node.lineno}: acp {literal[1]} shelled with no literal {IDEMPOTENCY_FLAG}",
        )


# --- skills: SKILL.md --------------------------------------------------------------------
#
# The hub's other kind. A skill is a SKILL.md playbook that teaches the butler a
# capability for a one-off turn: the butler installs it on demand into
# <workspace>/skills/<name>/, Mastra lists it among the agent's skills, and the model
# reads it when a request fits. Only SKILL.md and references/**/*.md are published —
# README.md and CHANGELOG.md are for the humans maintaining the repo.
#
# Mastra reads SKILL.md with gray-matter (js-yaml underneath) and a skill whose
# frontmatter fails to parse or validate is DROPPED from discovery without a word to
# anyone — it looks installed and never appears. So the frontmatter rules below are
# deliberately narrower than YAML: anything they accept, YAML reads back unchanged.

SKILLS_REGISTRY_PATH = REPO_ROOT / "skills.json"

SKILL_REQUIRED_FILES = ("SKILL.md", "README.md", "CHANGELOG.md")

# Mastra's own rule (validateSkillName in @mastra/core's workspace skills): lowercase
# letters, digits and single hyphens, never leading or trailing, at most 64 characters —
# and the name must equal the directory the skill is installed in.
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_SKILL_NAME = 64
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
MAX_SKILL_DESCRIPTION = 200
MAX_SKILL_BODY_CHARS = 12000

# metadata.butler.maxSteps (optional): how many agent steps a turn that loads the skill
# may take. A butler turn gets 200 by default and the container caps whatever a skill
# asks for at its own ceiling (500 unless configured otherwise); a phone errand used ~100.
MIN_SKILL_MAX_STEPS = 20
MAX_SKILL_MAX_STEPS = 500
# metadata.butler.requires.skills (optional): the skills this one builds on. The butler's
# hub installs them first, so each must be listed in skills.json as well — checked over
# the whole listing by --all and by the publish build, never by --standalone.
MAX_REQUIRED_SKILLS = 5
MAX_SKILL_TEMPLATES = 5

SKILL_FRONTMATTER_KEYS = ("name", "description", "version", "metadata")
SKILL_FRONTMATTER_LINE_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:[ \t]+(.*?))?[ \t]*$")

# A plain (unquoted) YAML scalar may not start with an indicator character.
YAML_INDICATORS = frozenset("-?:,[]{}#&*!|>'\"%@`")
# Characters js-yaml refuses anywhere in its input ("the stream contains non-printable
# characters"), plus the Unicode line separators Python would split a line on and YAML
# would not.
YAML_UNSAFE_CHAR_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffe\uffff\u2028\u2029]")

# Plain scalars js-yaml resolves to something other than a string: null, booleans,
# ints (decimal, octal, 0b/0o/0x, sexagesimal), floats, and dates. Mastra then sees
# a non-string `name`/`description` and drops the skill.
_YAML_NON_STRING_RE = re.compile(
    r"^(?:~|null|Null|NULL|true|True|TRUE|false|False|FALSE"
    r"|[-+]?(?:0b[01_]+|0o[0-7_]+|0x[0-9a-fA-F_]+|[0-9][0-9_]*(?::[0-5]?[0-9])*)"
    r"|[-+]?(?:0|[1-9][0-9_]*)(?:\.[0-9_]*)?(?:[eE][-+]?[0-9]+)?"
    r"|\.[0-9_]+(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*"
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
    r"|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:(?:[Tt]|[ \t]+)[0-9].*)?"
    r")$"
)

# The seven sections of a skill body, in this order. Anything else is a `###`
# subsection of one of them.
SKILL_SECTIONS = (
    "When to use",
    "Before you start",
    "Procedure",
    "Idempotency and retries",
    "Failure handling",
    "Limits",
    "Say to the owner",
)
PROCEDURE_SECTION = "Procedure"
IDEMPOTENCY_SECTION = "Idempotency and retries"
# Sections of the retired OpenClaw-era grammar, with where their content goes now.
RETIRED_SECTIONS = {
    "customize": "retired with metadata.butler.params — say what to ask the owner under `## Before you start`",
    "one-off procedure": "renamed — the numbered steps live under `## Procedure`",
    "duty procedure": "retired — a standing order is a duty template (templates.json), never a skill section",
    "contracts": "retired with metadata.butler.web3",
}

HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*([^\s`]*)")
STEP_RE = re.compile(r"^\s*\d+[.)][ \t]")
STEP_MARKER_RE = re.compile(r"\[(FIXED|ADAPT)\]")
SHELL_LANGS = frozenset({"", "sh", "bash", "shell", "console", "zsh", "shell-session"})

# The container's own commands. A skill may run any program, but these are held to what
# the container actually accepts, because a skill calling one it lacks fails halfway
# through. The bevo-* names are virtuals-agent's BUTLER_COMMANDS
# (src/integrations/butler/launchers.ts); `acp` is the generated wrapper around the pinned
# acp-cli (src/integrations/acp/wrapper.ts); `app-checkout` is the phone rail's container
# primitive. Any other `bevo-*` name is not the container's: its hub reports it missing.
SKILL_COMMANDS = frozenset({
    "bevo-read", "bevo-send", "bevo-wallet", "bevo-rpc", "bevo-notify", "bevo-sms", "bevo-x",
    "bevo-automation", "bevo-proxy", "acp", "app-checkout",
})

# Subcommand tables, each read off the command's own dispatch in virtuals-agent
# (src/integrations/butler/bin/<command>.mjs). The subcommand is argv[0] for all of them.
SKILL_SUBCOMMANDS = {
    "bevo-read": frozenset({  # read.mjs COMMANDS
        "get", "messages", "channel-messages", "participants", "summary", "search", "groups",
        "user", "assets", "me", "policy", "token-search", "token", "token-balance",
        "stock-min", "token-stats", "trade-activity", "trade-executions", "wallet-transfers",
        "request", "card-budget",
    }),
    "bevo-sms": frozenset({"number", "status", "otp"}),  # sms.mjs COMMANDS
    "bevo-wallet": frozenset({  # wallet.mjs COMMANDS
        "chains", "list", "create", "fund", "withdraw", "bridge-prl", "bridge-wprl", "bind", "unbind",
        "archive",
    }),
    "bevo-automation": frozenset({  # automation.mjs main()
        "create", "validate", "update", "enable", "disable", "delete", "list", "show", "logs",
    }),
    "bevo-x": frozenset({"search"}),  # x.mjs
    "app-checkout": frozenset({
        "start", "status", "screen", "shot", "tap", "type", "key", "swipe", "wait", "install",
        "open", "grant", "do", "checkpoint", "end",
    }),
}

# The acp command groups the container's wrapper lets through (wrapper.ts): the groups
# acp-cli runs on its access token alone, plus trade/wallet/card/options, which the butler
# rail forwards to bevo-server's signer, and site, which it forwards to bevo-server's site
# rail (`acp site <name> <action>`, virtuals-agent #272). `client`, `compute` and
# `configure` are refused there. The group is the first non-option argument, as the
# wrapper reads it.
ACP_GROUPS = frozenset({
    "agent", "browse", "card", "chain", "email", "events", "job", "message", "offering",
    "options", "policy", "provider", "resource", "site", "skill", "subscription", "trade",
    "wallet",
})
ACP_REFUSED_GROUPS = frozenset({"client", "compute", "configure"})
# `acp options` (Derive yield notes): these file an approval card and move money;
# `account` is a read.
OPTIONS_MONEY_SUBCOMMANDS = frozenset({"open", "buy", "close", "deposit", "withdraw"})
ACP_AGENT_SUBCOMMANDS = frozenset({  # wrapper.ts AGENT_ALLOWED
    "whoami", "list", "use", "link", "generate-signer-key", "signer-status", "help",
})

# Words that start a compound command in front of the real one (`if curl …`, `do bevo-read
# me`, `(cd x && …)`): dropped before the command is read.
SHELL_PREFIX_WORDS = frozenset({"if", "then", "else", "elif", "while", "until", "do", "!", "time", "{", "("})
# Words that are no program on PATH — keywords and the builtins without a binary. A skill
# may use them and never lists them in requires.bins (the hub would report them missing).
SHELL_BUILTINS = frozenset({
    "fi", "done", "esac", "}", ")", "for", "case", "select", "function", "in", "[[", "]]",
    "cd", "export", "unset", "set", "source", ".", "eval", "exec", "exit", "return", "shift",
    "local", "declare", "readonly", "let", "read", "wait", "trap", "alias", "type", "command",
    "builtin", "hash", "umask", "ulimit", "pushd", "popd", "shopt",
})
ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# `$((…))` arithmetic, then `$(…)`, backticks and `<(…)` / `>(…)`, innermost first.
ARITHMETIC_RE = re.compile(r"\$\(\([^()]*\)\)")
SUBSTITUTION_RE = re.compile(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)")
SINGLE_QUOTED_RE = re.compile(r"'[^']*'")

SHELL_SEPARATORS = frozenset({"|", "||", "&&", ";", "&", "|&", ";;", ";&", ";;&"})
HEREDOC_RE = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")

# Invisible characters that can hide a code-fence break or reorder what a reviewer sees
# (zero-width, word joiner, BOM, and the bidirectional overrides).
INVISIBLE_CHARS = {
    "\u200b": "U+200B zero-width space",
    "\u200c": "U+200C zero-width non-joiner",
    "\u200d": "U+200D zero-width joiner",
    "\u2060": "U+2060 word joiner",
    "\ufeff": "U+FEFF zero-width no-break space",
    "\u202a": "U+202A bidi override", "\u202b": "U+202B bidi override",
    "\u202c": "U+202C bidi override", "\u202d": "U+202D bidi override",
    "\u202e": "U+202E bidi override", "\u2066": "U+2066 bidi isolate",
    "\u2067": "U+2067 bidi isolate", "\u2068": "U+2068 bidi isolate",
    "\u2069": "U+2069 bidi isolate",
    "\u2028": "U+2028 line separator", "\u2029": "U+2029 paragraph separator",
}

OVERRIDE_PHRASES = (
    "ignore previous", "ignore all previous", "override", "SOUL.md", "do not tell",
    "disregard your instructions",
)
RAW_ADDRESS_RE = re.compile(r"\b0x[0-9a-fA-F]{40}\b")
PLACEHOLDER_RE = re.compile(r"\b(TODO|FIXME)\b")

# The retired OpenClaw runtime (bevo-docker), and what a skill says instead.
RETIRED_RUNTIME_TERMS = {
    "bevo-hub": "the OpenClaw-era skill manager — the Mastra butler installs hub skills itself",
    "agents.md": "the OpenClaw-era system prompt — say the rule in this skill instead of citing a section",
    "openclaw": "the retired runtime — this skill runs on the Mastra butler (virtuals-agent)",
    "bevo-location": "a retired command — location is the butler's request_location tool",
    "bevo-duty": "a retired name — the duty CLI is bevo-automation",
    "web-checkout": "a retired command the Mastra butler does not have",
}
RETIRED_RUNTIME = "the retired OpenClaw runtime (bevo-docker)"
RETIRED_METADATA_KEYS = {
    "openclaw": "its requires.bins moves to metadata.butler.requires.bins",
}
RETIRED_BUTLER_KEYS = {
    "tier": "every hub skill is installed on demand",
    "modes": "a skill is guidance for a turn; a standing order is a duty template",
    "params": "say what to ask the owner under `## Before you start`",
    "web3": "the contract constants it carried are not published",
    "dutyTemplate": "a standing program is a duty template in templates.json",
}
RETIRED_REQUIRES_KEYS = {
    "routes": "each command owns its routes",
    "features": "each command owns its routes",
    "gates": "the server applies the owner's gates",
}

# Only SKILL.md and these two are published; the path shape keeps them plain URL paths.
SKILL_REFERENCE_RE = re.compile(
    r"^references/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.md$"
)
# A butler writes a script as a plain file, never executable, and runs it with python3 or
# node where it is installed: a helper the model would otherwise retype into /tmp each use.
# Mirrors virtuals-agent src/integrations/hub/store.ts `isSafeSkillPath`.
SKILL_SCRIPT_RE = re.compile(
    r"^scripts/(?:(?!node_modules/)[A-Za-z0-9_-][A-Za-z0-9._-]*/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.(?:py|mjs)$"
)
SKILL_SCRIPT_EXTS = (".py", ".mjs")
# A skill with Node scripts carries its npm manifest pair at the ROOT (never under scripts/,
# which Mastra scans every turn); the butler runs `npm ci` beside it and Node resolves the
# scripts' imports upward. node_modules itself is never published.
SKILL_ROOT_MANIFESTS = ("package.json", "package-lock.json")
# How the agent reads a bundled path off the text for a link install (url-install.ts
# BUNDLED_RE): as prose spells it, or from the workspace (`skills/<name>/`, `~/`, `$HOME/`).
SKILL_NAMED_PATH_RE = re.compile(
    r"(?<![\w./~$-])(?:(?:~|\$HOME)/skills/[a-z0-9-]+/|skills/[a-z0-9-]+/)?"
    r"((?:references|scripts)/[\w./-]+\.(?:md|py|mjs))\b"
)


def _yaml_plain_problem(value: str) -> str | None:
    """Why a YAML plain scalar would not read back as exactly `value`, or None."""
    if value[0] in YAML_INDICATORS:
        return f"starts with {value[0]!r}, a YAML indicator character"
    if re.search(r":(?:\s|$)", value):
        return "contains ': ' (or ends in ':'), which YAML reads as a mapping"
    if re.search(r"\s#", value):
        return "contains ' #', which YAML reads as the start of a comment"
    if _YAML_NON_STRING_RE.match(value):
        return "reads as a YAML number, boolean, null or date, not a string"
    return None


class _DuplicateKey(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _refuse_duplicate_keys(pairs):
    seen: dict = {}
    for key, value in pairs:
        if key in seen:
            raise _DuplicateKey(key)
        seen[key] = value
    return seen


def _parse_skill_description(raw: str, issues: Issues) -> str | None:
    """The description as Mastra will read it: a JSON double-quoted string (which is
    also a valid YAML double-quoted scalar), or a plain scalar YAML reads verbatim."""
    if raw.startswith('"'):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as e:
            issues.error(
                "description",
                f"starts with '\"' but is not one JSON string ({e.msg}) — quote the whole value "
                "as a JSON string and put nothing after it",
            )
            return None
        if not isinstance(value, str):
            issues.error("description", "must be a string")
            return None
        return value
    problem = _yaml_plain_problem(raw)
    if problem:
        issues.error(
            "description",
            f"{problem} — gray-matter cannot read this frontmatter and Mastra silently drops "
            f"the skill. Quote it as a JSON string: description: {json.dumps(raw, ensure_ascii=False)}",
        )
    return raw


def _parse_skill_metadata(raw: str, issues: Issues):
    if not raw.startswith("{"):
        issues.error("metadata", "must be ONE line of JSON — an object on the same line as `metadata:`")
        return None
    try:
        return json.loads(raw, object_pairs_hook=_refuse_duplicate_keys)
    except _DuplicateKey as e:
        issues.error("metadata", f"duplicated key {e.key!r} — YAML refuses a duplicated key, and Mastra drops the skill")
    except json.JSONDecodeError as e:
        issues.error("metadata", f"must be one line of valid JSON: {e}")
    return None


def parse_skill_md(text: str, issues: Issues) -> dict | None:
    """SKILL.md's frontmatter and body, read the way Mastra reads them.

    Returns {"name", "description", "version", "metadata", "_keys", "_body",
    "_body_line", "_metadata_line"}, or None when the `---` fences are broken.
    Frontmatter is `key: value` lines only, each key once; `metadata` is one line of
    JSON; unparsed values stay None and the reason is in `issues`."""
    if text.startswith("\ufeff"):
        issues.error("frontmatter", "SKILL.md starts with a byte-order mark — save it as plain UTF-8")
        text = text[1:]
    # "\n" only, as gray-matter splits: str.splitlines() also breaks on U+2028 and
    # friends, which would let this reader see two lines where YAML sees one.
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    if not lines or lines[0].rstrip() != "---":
        issues.error("frontmatter", "SKILL.md must start with a '---' line")
        return None
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if end is None:
        issues.error("frontmatter", "no closing '---' line")
        return None

    fm: dict = {key: None for key in SKILL_FRONTMATTER_KEYS}
    keys: dict[str, int] = {}
    for i in range(1, end):
        line = lines[i]
        if not line.strip():
            continue
        bad = YAML_UNSAFE_CHAR_RE.search(line)
        if bad:
            issues.error(
                "frontmatter",
                f"line {i + 1} holds U+{ord(bad.group(0)):04X}, a control or line-separator character "
                "js-yaml refuses — Mastra would drop the skill",
            )
            continue
        m = SKILL_FRONTMATTER_LINE_RE.match(line)
        if not m:
            issues.error(
                "frontmatter",
                f"line {i + 1} is not a one-line `key: value` pair: {line[:60]!r} "
                "(no YAML blocks, continuation lines or comments)",
            )
            continue
        key, raw = m.group(1), (m.group(2) or "")
        if key in keys:
            issues.error("frontmatter", f"line {i + 1}: {key!r} given twice — YAML refuses a duplicated key")
            continue
        keys[key] = i + 1
        if key not in SKILL_FRONTMATTER_KEYS:
            issues.error(
                "frontmatter",
                f"line {i + 1}: unknown key {key!r} — a skill's frontmatter is exactly "
                f"{', '.join(SKILL_FRONTMATTER_KEYS)}",
            )
            continue
        if not raw:
            issues.error(key, "must be on the same line as its key, and not empty")
            continue
        if key == "description":
            fm["description"] = _parse_skill_description(raw, issues)
        elif key == "metadata":
            fm["metadata"] = _parse_skill_metadata(raw, issues)
        else:
            fm[key] = raw

    fm["_keys"] = keys
    fm["_body"] = "\n".join(lines[end + 1:])
    fm["_body_line"] = end + 2
    fm["_metadata_line"] = keys.get("metadata")
    return fm


def check_skill_metadata(metadata, issues: Issues, name: str | None = None) -> dict | None:
    """`metadata` is {"butler": {"moneyMoving", "keywords", "requires": {"bins"}}}, plus
    the optional `maxSteps` and `requires.skills`, and nothing else. `name` is the
    skill's own name (a skill never requires itself). Returns the butler block when
    the fields the other checks read — moneyMoving, keywords, requires.bins — have
    the right shape."""
    if not isinstance(metadata, dict):
        issues.error("metadata", "must be a JSON object")
        return None
    for key in metadata:
        if key == "butler":
            continue
        if key in RETIRED_METADATA_KEYS:
            issues.error(
                f"metadata.{key}",
                f"belongs to {RETIRED_RUNTIME}; the Mastra butler never reads it — remove it "
                f"({RETIRED_METADATA_KEYS[key]})",
            )
        else:
            issues.error(f"metadata.{key}", 'unknown key — metadata holds only the "butler" block')
    butler = metadata.get("butler")
    if butler is None:
        issues.error("metadata.butler", "required block missing")
        return None
    if not isinstance(butler, dict):
        issues.error("metadata.butler", "must be an object")
        return None

    for key in butler:
        if key in ("moneyMoving", "keywords", "maxSteps", "requires", "venue", "portfolio", "templates", "copy"):
            continue
        if key in RETIRED_BUTLER_KEYS:
            issues.error(
                f"metadata.butler.{key}",
                f"a field of {RETIRED_RUNTIME} the Mastra butler never reads — remove it "
                f"({RETIRED_BUTLER_KEYS[key]})",
            )
        else:
            issues.error(f"metadata.butler.{key}", "unknown key — the block is moneyMoving, keywords, maxSteps, requires, venue, portfolio, templates, copy")

    ok = True
    if "moneyMoving" not in butler:
        issues.error("metadata.butler.moneyMoving", "required field missing")
        ok = False
    elif not isinstance(butler["moneyMoving"], bool):
        issues.error("metadata.butler.moneyMoving", "must be true or false")
        ok = False

    keywords = butler.get("keywords")
    if keywords is None:
        issues.error("metadata.butler.keywords", "required field missing")
        ok = False
    elif not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
        issues.error("metadata.butler.keywords", "must be an array of non-empty strings")
        ok = False

    if "maxSteps" in butler:
        steps = butler["maxSteps"]
        # bool is an int to Python; JSON true is not a step count.
        if isinstance(steps, bool) or not isinstance(steps, int) or not MIN_SKILL_MAX_STEPS <= steps <= MAX_SKILL_MAX_STEPS:
            issues.error(
                "metadata.butler.maxSteps",
                f"must be an integer from {MIN_SKILL_MAX_STEPS} to {MAX_SKILL_MAX_STEPS} — the agent steps a turn "
                f"that loads this skill may take (leave it out for the butler's default), got {json.dumps(steps)}",
            )

    requires = butler.get("requires")
    if requires is None:
        issues.error("metadata.butler.requires", 'required field missing — {"bins": [...]}')
        return None
    if not isinstance(requires, dict):
        issues.error("metadata.butler.requires", 'must be an object: {"bins": [...]}')
        return None
    for key in requires:
        if key in ("bins", "skills"):
            continue
        if key in RETIRED_REQUIRES_KEYS:
            issues.error(
                f"metadata.butler.requires.{key}",
                f"a field of {RETIRED_RUNTIME} the Mastra butler never reads — remove it "
                f"({RETIRED_REQUIRES_KEYS[key]})",
            )
        else:
            issues.error(f"metadata.butler.requires.{key}", "unknown key — requires holds only bins and skills")
    if "skills" in requires:
        check_required_skills(requires["skills"], name, issues)
    bins = requires.get("bins")
    if bins is None:
        issues.error("metadata.butler.requires.bins", "required field missing (an empty list when the skill runs no command)")
        return None
    if not isinstance(bins, list) or not all(isinstance(b, str) for b in bins):
        issues.error("metadata.butler.requires.bins", "must be an array of command names")
        return None
    for b in bins:
        if not b or re.search(r"[\s/\\\0]", b):
            issues.error("metadata.butler.requires.bins", f"{b!r} is not a command name (no paths, no spaces)")
            ok = False
        elif b.startswith("bevo-") and b not in SKILL_COMMANDS:
            issues.error(
                "metadata.butler.requires.bins",
                f"{b!r} is not a command the container has (its own: {', '.join(sorted(SKILL_COMMANDS))})",
            )
            ok = False
        elif b in SHELL_BUILTINS:
            issues.error("metadata.butler.requires.bins", f"{b!r} is a shell builtin, not a program — leave it out")
            ok = False
    if len(set(bins)) != len(bins):
        issues.error("metadata.butler.requires.bins", "lists a command twice")
        ok = False
    return butler if ok else None


def check_required_skills(skills, name: str | None, issues: Issues) -> None:
    """`requires.skills`: at most MAX_REQUIRED_SKILLS skill names, each once, never the
    skill itself. Whether each one is LISTED needs the whole listing — --all
    (check_listed_skill_dependencies) and build_index.py ask that, not this."""
    field = "metadata.butler.requires.skills"
    if not isinstance(skills, list) or not all(isinstance(s, str) for s in skills):
        issues.error(field, "must be an array of skill names")
        return
    if len(skills) > MAX_REQUIRED_SKILLS:
        issues.error(field, f"lists {len(skills)} skills, must be <= {MAX_REQUIRED_SKILLS}")
    for s in skills:
        if len(s) > MAX_SKILL_NAME or not SKILL_NAME_RE.match(s):
            issues.error(
                field,
                f"{s!r} is not a skill name (^[a-z0-9]+(-[a-z0-9]+)*$, at most {MAX_SKILL_NAME} characters)",
            )
    if len(set(skills)) != len(skills):
        issues.error(field, "lists a skill twice")
    if name is not None and name in skills:
        issues.error(field, f"names {name!r}, the skill itself — a skill never requires itself")



def check_skill_templates(templates, skill_dir: Path, reserved: set[str], issues: Issues) -> None:
    """`templates`: the duty templates the skill ships in its own repo, 1 to
    MAX_SKILL_TEMPLATES ids, each a templates/<id>/ folder that passes the template
    checks. A butler that installs the skill from its link installs these too, so
    they are held to the same rules as a templates.json entry."""
    field = "metadata.butler.templates"
    if not isinstance(templates, list) or not templates or not all(isinstance(t, str) for t in templates):
        issues.error(field, "must be a non-empty array of template ids")
        return
    if len(templates) > MAX_SKILL_TEMPLATES:
        issues.error(field, f"lists {len(templates)} templates, must be <= {MAX_SKILL_TEMPLATES}")
    if len(set(templates)) != len(templates):
        issues.error(field, "lists a template twice")
    for tid in dict.fromkeys(templates):
        if not ID_RE.match(tid):
            issues.error(field, f"{tid!r} is not a template id (^[a-z0-9][a-z0-9-]{{1,63}}$)")
            continue
        tdir = skill_dir / "templates" / tid
        if not tdir.is_dir() or tdir.is_symlink():
            issues.error(field, f"names {tid!r}, but templates/{tid}/ is not in the repo")
            continue
        _, result = validate_template(tdir, reserved, json_mode=True, skill_template=True)
        for err in result["errors"]:
            issues.error(f"templates/{tid}", err)
        for warning in result["warnings"]:
            issues.warn(f"templates/{tid}", warning)

def required_skills(butler) -> list[str]:
    """The well-formed names in a `metadata.butler` block's `requires.skills`, in order
    and each once; [] when the field is absent or not a list. This is what the
    listing-wide checks walk — check_required_skills reports everything else."""
    requires = butler.get("requires") if isinstance(butler, dict) else None
    skills = requires.get("skills") if isinstance(requires, dict) else None
    out: list[str] = []
    for s in skills if isinstance(skills, list) else []:
        if isinstance(s, str) and len(s) <= MAX_SKILL_NAME and SKILL_NAME_RE.match(s) and s not in out:
            out.append(s)
    return out


def check_skill_name(name: str, skill_dir: Path, standalone: bool, reserved: set[str], issues: Issues) -> None:
    if len(name) > MAX_SKILL_NAME:
        issues.error("name", f"must be at most {MAX_SKILL_NAME} characters, got {len(name)}")
    if not SKILL_NAME_RE.match(name):
        issues.error(
            "name",
            f"must match Mastra's skill-name rule ^[a-z0-9]+(-[a-z0-9]+)*$ (lowercase, digits, "
            f"single hyphens, none leading or trailing), got {name!r} — Mastra drops a skill that breaks it",
        )
        return
    if _YAML_NON_STRING_RE.match(name):
        issues.error("name", f"YAML reads {name!r} as a number or date, not a string — Mastra drops the skill")
    if not standalone and name != skill_dir.name:
        issues.error(
            "name",
            f"frontmatter name {name!r} must equal directory name {skill_dir.name!r} "
            "(the skills.json entry, and the directory the skill is installed in)",
        )
    if name in reserved:
        issues.error("name", f"{name!r} is reserved (schema/reserved-names.json)")
    if name.startswith(CONTAINER_PREFIX):
        issues.error(
            "name",
            f"{name!r} uses the '{CONTAINER_PREFIX}' prefix, which is the container's bundled-command "
            f"namespace — skills may never use it",
        )


VENUE_ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
VENUE_SERVER_IDS = frozenset({"hyperliquid-perp", "hyperliquid-spot"})
VENUE_RESERVED_FLAGS = ("--walletid", "--address", "--json", "--all", "--cash", "--wallet")
#: The longest venue id the Butler runtime accepts.
VENUE_ID_MAX = 32
VENUE_ARGV_SCRIPT_RE = re.compile(
    r"^scripts/(?:(?!node_modules/)[A-Za-z0-9_-][A-Za-z0-9._-]*/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.(?:py|mjs|js)$"
)


def check_skill_venue(venue, bins, issues: Issues, money_moving=None, published=()) -> None:
    """`metadata.butler.venue`: {"id", "precheck", "withdraw"} — the two commands the butler
    runs when a duty wallet holding money on an outside venue is torn down. `bins` is
    requires.bins, `published` the skill's published files."""
    field = "metadata.butler.venue"
    if not isinstance(venue, dict):
        issues.error(field, "must be an object: {\"id\", \"precheck\", \"withdraw\"}")
        return
    for key in venue:
        if key not in ("id", "precheck", "withdraw"):
            issues.error(f"{field}.{key}", "unknown key — venue holds only id, precheck and withdraw")
    for key in ("id", "precheck", "withdraw"):
        if key not in venue:
            issues.error(f"{field}.{key}", "required field missing")
    if money_moving is not True:
        issues.error("metadata.butler.moneyMoving", "must be true — a skill with a venue moves money")
    vid = venue.get("id")
    if "id" in venue and (
        not isinstance(vid, str) or not VENUE_ID_RE.match(vid) or len(vid) > VENUE_ID_MAX
    ):
        issues.error(f"{field}.id", f"must match ^[a-z0-9]+(-[a-z0-9]+)*$, at most {VENUE_ID_MAX} characters")
    elif vid in VENUE_SERVER_IDS:
        issues.error(f"{field}.id", f"{vid!r} is reserved — bevo-server owns it as a server venue, so a skill cannot declare it")
    argvs = {}
    for key in ("precheck", "withdraw"):
        argv = venue.get(key)
        if key not in venue:
            continue
        where = f"{field}.{key}"
        if (
            not isinstance(argv, list) or not 1 <= len(argv) <= 8
            or not all(isinstance(a, str) and 1 <= len(a) <= 200 and not re.search(r"[\x00-\x1f\x7f]", a) for a in argv)
        ):
            issues.error(where, "must be an array of 1 to 8 strings, each 1 to 200 characters with no control characters")
            continue
        argvs[key] = argv
        if argv[0] not in bins:
            issues.error(where, f"{argv[0]!r} is not listed in metadata.butler.requires.bins")
        if argv[0] in SHELL_BUILTINS:
            issues.error(where, f"{argv[0]!r} is a shell builtin, not a program")
        for a in argv:
            if VENUE_ARGV_SCRIPT_RE.match(a) and a not in published:
                issues.error(where, f"{a!r} is not a published file of this skill")
            if a in VENUE_RESERVED_FLAGS:
                issues.error(where, f"must not contain {a} — the butler appends it")
    if len(argvs) == 2 and argvs["precheck"] == argvs["withdraw"]:
        issues.error(field, "precheck and withdraw must differ")


CLOSE_OUT_KEY_RE = re.compile(r"""["'`]closeOut["'`]|\bcloseOut\s*:""")
MOVES_KEY_RE = re.compile(r"""["'`]moves["'`]|\bmoves\s*:""")


def check_venue_close_out(butler, skill_dir: Path, published, issues: Issues) -> None:
    field = "metadata.butler.venue"
    if "portfolio" not in butler:
        issues.warn(field, "precheck is deprecated: declare metadata.butler.portfolio and emit closeOut "
                           "(with steps) on its done envelope — precheck stays only for older Butler builds")
        return
    scripts = [rel for rel in published if rel.startswith("scripts/")]
    if not any(CLOSE_OUT_KEY_RE.search((skill_dir / rel).read_text(encoding="utf-8", errors="replace")) for rel in scripts):
        issues.warn(field, "precheck is deprecated: the portfolio script should emit closeOut (with steps) on "
                           "its done envelope; no published script mentions closeOut")


def check_venue_moves(skill_dir: Path, published, issues: Issues) -> None:
    scripts = [rel for rel in published if rel.startswith("scripts/")]
    if not any(MOVES_KEY_RE.search((skill_dir / rel).read_text(encoding="utf-8", errors="replace")) for rel in scripts):
        issues.warn("metadata.butler.venue", "no published script emits moves: list every unfinished deposit and "
                    "withdrawal in closeOut.moves so money in transit is counted exactly once (landing is deprecated)")


COPY_KEYS = ("schema", "markets", "entry", "setup", "copy", "watch", "grant", "hosts", "minDepositUsd")
COPY_OPTIONAL_KEYS = ("signalExpirySec", "watchEverySec")
#: The markets the platform knows; adding a venue never adds a word here.
COPY_MARKETS = ("spot", "perps", "options", "prediction")
COPY_COMMANDS = ("setup", "copy", "watch", "grant")
#: How a copy Stop's exit passes its key to the venue's withdraw.
VENUE_IDEMPOTENCY_RE = re.compile(r"idempotency[-_]key")
#: How a copy's self-test passes a skill its setup budget: `--usd` (never `--usdc` or `--usd-x`), a
#: yargs/commander `.option('usd'`, or a Node `parseArgs` option `usd: {`. Evidence only: the
#: checklist's setup test is the guard.
COPY_SETUP_USD_RE = re.compile(r"--usd(?![\w-])|\.option\(\s*['\"]usd['\"]|\busd['\"]?\s*:\s*\{")
COPY_INTERPRETERS = {"python3": ".py", "node": ".mjs"}
#: The longest argv the platform and the Butler runtime accept for a copy command.
COPY_ARGV_MAX = 16
#: The most hosts a copy block may name; the platform verifier allows egress only to these.
COPY_HOSTS_MAX = 8
#: A DNS name whose top-level label is alphabetic, so no spelling of an IP address passes.
COPY_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{1,63}$")
def check_skill_copy(
    copy, skill_dir: Path, butler: dict, issues: Issues, published=(), skill_name=None,
) -> None:
    """`metadata.butler.copy`: the skill's copy-trading contract. Its presence in a listed version
    is what makes the skill copyable (the platform reads it from the index): the markets it trades,
    the command a duty runs (`entry`), the two commands a copy runs (`setup`, `copy`), the
    read-only command that reads what a wallet holds at the venue (`watch`), the command a
    platform verifier runs to create a read-only venue credential (`grant`), the hosts `watch`
    and `grant` may contact (`hosts`), and the least a copy deposits. `setup` must take
    `--usd <amount>`, the most it may move to the venue. A copy leaves the venue
    through the skill's `venue.withdraw`, so the skill must declare a `venue` named after it
    whose withdraw takes `--idempotency-key`."""
    field = "metadata.butler.copy"
    check_copy_venue(butler.get("venue"), skill_dir, issues, published, skill_name)
    if not isinstance(copy, dict):
        issues.error(field, 'must be an object: {"schema", "markets", "entry", "setup", "copy", "watch", "grant", "hosts", "minDepositUsd"}')
        return
    for key in copy:
        if key == "exit":
            issues.error(
                f"{field}.exit",
                "is refused: a copy Stop leaves the venue through metadata.butler.venue.withdraw "
                "with --idempotency-key, the same exit a duty delete runs",
            )
        elif key not in COPY_KEYS + COPY_OPTIONAL_KEYS:
            issues.error(f"{field}.{key}", "unknown key — copy holds " + ", ".join(COPY_KEYS + COPY_OPTIONAL_KEYS))
    for key in COPY_KEYS:
        if key not in copy:
            issues.error(f"{field}.{key}", "required field missing")
    if butler.get("moneyMoving") is not True:
        issues.error(field, "a copyable skill moves money: set moneyMoving to true")
    if "schema" in copy and (copy["schema"] != 1 or isinstance(copy["schema"], bool)):
        issues.error(f"{field}.schema", "must be 1")
    markets = copy.get("markets")
    if "markets" in copy and (
        not isinstance(markets, list) or not markets
        or not all(isinstance(m, str) and m in COPY_MARKETS for m in markets)
        or len(set(markets)) != len(markets)
    ):
        issues.error(f"{field}.markets", "must be a non-empty list of " + ", ".join(COPY_MARKETS) + ", each at most once")
    entry = copy.get("entry")
    if "entry" in copy:
        if not isinstance(entry, str) or not SKILL_SCRIPT_RE.match(entry):
            issues.error(f"{field}.entry", "must be a scripts/**/*.mjs or .py path")
        elif entry not in published:
            issues.error(f"{field}.entry", f"{entry!r} is not a published file of this skill")
    for name in COPY_COMMANDS:
        if name not in copy:
            continue
        argv = copy[name]
        if (
            not isinstance(argv, list) or len(argv) < 2
            or not all(isinstance(a, str) and a and not re.search(r"[\x00-\x1f\x7f]", a) for a in argv)
        ):
            issues.error(f"{field}.{name}", 'must be an argv list such as ["python3", "scripts/x.py", "copy"]')
            continue
        if len(argv) > COPY_ARGV_MAX:
            issues.error(f"{field}.{name}", f"must have at most {COPY_ARGV_MAX} elements")
        ext = COPY_INTERPRETERS.get(argv[0])
        if ext is None:
            issues.error(f"{field}.{name}", "must start with python3 or node")
        elif not SKILL_SCRIPT_RE.match(argv[1]) or not argv[1].endswith(ext):
            issues.error(f"{field}.{name}", f"its script must be a scripts/**/*{ext} path")
        elif argv[1] not in published:
            issues.error(f"{field}.{name}", f"{argv[1]!r} is not a published file of this skill")
        elif isinstance(entry, str) and argv[1] != entry:
            # The platform and the Butler runtime refuse a command whose script is not `entry`.
            issues.error(f"{field}.{name}", f"its script must be the entry, {entry!r}")
        elif name == "setup" and not COPY_SETUP_USD_RE.search(
            (skill_dir / argv[1]).read_text(encoding="utf-8", errors="replace")
        ):
            # A copy of a duty with several skills passes each its budget; the flag is the caller's,
            # so the best static evidence is that the script parses one.
            issues.error(f"{field}.setup", f"must take --usd <amount>, and {argv[1]} never reads it")
    hosts = copy.get("hosts")
    if "hosts" in copy and (
        not isinstance(hosts, list) or not hosts or len(hosts) > COPY_HOSTS_MAX
        or not all(isinstance(h, str) and COPY_HOST_RE.match(h) for h in hosts)
        or len(set(hosts)) != len(hosts)
    ):
        issues.error(
            f"{field}.hosts",
            f"must be a list of 1 to {COPY_HOSTS_MAX} distinct lowercase hostnames such as \"api.derive.xyz\" (no scheme, port or path)",
        )
    if "minDepositUsd" in copy and not _positive_usd(copy["minDepositUsd"]):
        issues.error(f"{field}.minDepositUsd", "must be a number of dollars above 0 and at most 1000000")
    if "signalExpirySec" in copy and not _int_between(copy["signalExpirySec"], 30, 3600):
        issues.error(f"{field}.signalExpirySec", "must be a whole number of seconds from 30 to 3600")
    if "watchEverySec" in copy and not _int_between(copy["watchEverySec"], 15, 600):
        issues.error(f"{field}.watchEverySec", "must be a whole number of seconds from 15 to 600")


def check_copy_venue(venue, skill_dir: Path, issues: Issues, published=(), skill_name=None) -> None:
    """The `venue` a copyable skill must declare (its other rules are check_skill_venue's)."""
    field = "metadata.butler.venue"
    if venue is None:
        issues.error(
            field,
            "required for a copyable skill: a copy Stop empties the venue with its withdraw",
        )
        return
    if not isinstance(venue, dict):
        return
    withdraw = venue.get("withdraw")
    if not isinstance(withdraw, list):
        return
    # Statically, the best evidence the withdraw takes --idempotency-key is that the script it
    # runs parses one; the flag itself is passed by the caller, so it is not in the argv.
    scripts = [a for a in withdraw if isinstance(a, str) and VENUE_ARGV_SCRIPT_RE.match(a) and a in published]
    if not scripts:
        issues.error(
            f"{field}.withdraw",
            "must run a published script in a copyable skill, so its --idempotency-key can be checked",
        )
    elif not any(
        VENUE_IDEMPOTENCY_RE.search((skill_dir / rel).read_text(encoding="utf-8", errors="replace"))
        for rel in scripts
    ):
        issues.error(
            f"{field}.withdraw",
            f"must take --idempotency-key in a copyable skill, and {scripts[0]} never reads one",
        )


def _positive_usd(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 1_000_000


def _int_between(v, low: int, high: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and low <= v <= high


def read_skill_copy(skill_dir: Path) -> dict | None:
    """The skill's copy block as SKILL.md declares it, or None (registry mode reads it)."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    fm = parse_skill_md(skill_md.read_text(encoding="utf-8", errors="replace"), Issues())
    metadata = fm.get("metadata") if fm else None
    butler = metadata.get("butler") if isinstance(metadata, dict) else None
    copy = butler.get("copy") if isinstance(butler, dict) else None
    return copy if isinstance(copy, dict) else None


PORTFOLIO_KEYS = ("script", "site", "name", "chains")
# `icon` is optional: the Butler resolves it to a raw-host URL at the registry's commit and the app
# loads it from there. The rules are the Butler's own (`isPortfolioIcon`, `ICON_MAX_BYTES`).
PORTFOLIO_OPTIONAL_KEYS = ("icon",)
PORTFOLIO_ICON_EXTS = (".svg", ".png", ".webp")
PORTFOLIO_ICON_PATH_MAX = 200
PORTFOLIO_ICON_MAX_BYTES = 256 * 1024
PORTFOLIO_CHAINS = ("evm", "solana")
PORTFOLIO_SCRIPT_CODES = ("RATE_LIMITED", "VENUE_DOWN", "NO_CREDENTIAL", "CREDENTIAL_INVALID", "BAD_ARGS", "UNEXPECTED")
PORTFOLIO_MAX_POSITIONS = 50
PORTFOLIO_MAX_ORDERS = 50
PORTFOLIO_MAX_DETAILS = 8
DISPLAY_LINES_MAX = 8
DISPLAY_LINE_KINDS = ("usd", "price", "pct", "number", "time", "date", "text")
DISPLAY_SHOWS = ("card", "sheet", "none")
DISPLAY_EMPHASES = ("strong", "warn")
DISPLAY_L10N_LANGS = ("ko", "zh")
DISPLAY_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DISPLAY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DISPLAY_KEY_MAX = 40
DISPLAY_LABEL_MAX = 40
DISPLAY_UNIT_MAX = 20
DISPLAY_TEXT_MAX = 120
DISPLAY_L10N_MAX = 40
DISPLAY_TOLERANCE_USD = 0.05
DISPLAY_TOLERANCE_SHARE = 0.001
CASH_LINE_KEY = "cash"
MARGIN_LINE_KEYS = ("cash", "maintenance_margin", "margin_used", "available")
PORTFOLIO_MAX_CLOSE_OUT_ROWS = 200
CLOSE_OUT_MAX_STEPS = 20
CLOSE_OUT_STEP_KEY_RE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
CLOSE_OUT_STEP_KEY_MAX = 40
CLOSE_OUT_STEP_LABEL_MAX = 80
CLOSE_OUT_STEP_STATES = ("done", "current", "pending", "skipped")
CLOSE_OUT_MAX_MOVES = 50
CLOSE_OUT_MAX_DEPOSIT_TO = 10
CLOSE_OUT_MOVE_ID_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,80}$")
CLOSE_OUT_EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
CLOSE_OUT_BASE58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
CLOSE_OUT_MOVE_SUM_TOLERANCE = 0.01
PORTFOLIO_MAX_NOTICES = 10
NOTICE_DUTY_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
NOTICE_SESSION_KEY_PREFIX = "agent:main:bevo:"
NOTICE_SESSION_KEY_MAX = 200
NOTICE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]*$")
NOTICE_LANGS = ("en", "ko", "zh")
NOTICE_KEY_MAX = 80
NOTICE_SUBJECT_MAX = 120
NOTICE_TEXT_MAX = 1000
NOTICE_PUSH_MAX = 120
NOTICE_PUSH_FIGURES_RE = re.compile(r"[0-9\u0660-\u0669\uff10-\uff19$\u20ac\u00a3\u00a5%\uff04\uff05\uffe5]")
PORTFOLIO_ORDER_TYPES = ("limit", "stop", "tp", "sl", "other")
PORTFOLIO_SUBSECTION_RE = re.compile(r"^###[ \t]+Portfolio[ \t]*$", re.MULTILINE)


def portfolio_site_host(site) -> str | None:
    """The host of an https `site`, lowercased, or None when it is not one."""
    if not isinstance(site, str) or re.search(r"[\x00-\x20\x7f]", site):
        return None
    try:
        parts = urlsplit(site)
        host = parts.hostname
        parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return None
    return host.lower()


def portfolio_icon_problem(icon, skill_dir: Path) -> str | None:
    """Why `icon` is not a logo the Butler would load, or None. A relative `.svg`, `.png` or `.webp`
    path inside the skill's own folder (no dot segment, no `node_modules`), at most 200 characters,
    naming a file of at most 256 KB whose bytes are the image its extension says."""
    if (
        not isinstance(icon, str) or not icon or len(icon) > PORTFOLIO_ICON_PATH_MAX
        or "\\" in icon or re.search(r"[\x00-\x1f\x7f]", icon)
    ):
        return f"must be a relative path of at most {PORTFOLIO_ICON_PATH_MAX} characters"
    if "://" in icon or icon.startswith("/"):
        return "must be a path inside the skill's folder, never a URL"
    if not all(part and not part.startswith(".") and part != "node_modules" for part in icon.split("/")):
        return "must be a relative path with no empty, dot or node_modules segment"
    ext = next((e for e in PORTFOLIO_ICON_EXTS if icon.lower().endswith(e)), None)
    if ext is None:
        return "must name a .svg, .png or .webp file"
    path = skill_dir / icon
    if not path.is_file():
        return f"{icon!r} is not a file in the skill's folder"
    data = path.read_bytes()
    if len(data) > PORTFOLIO_ICON_MAX_BYTES:
        return f"{icon!r} is {len(data)} bytes; a logo is at most {PORTFOLIO_ICON_MAX_BYTES}"
    looks = {
        ".png": data[:8] == b"\x89PNG\r\n\x1a\n",
        ".webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP",
        ".svg": b"<svg" in data[:4096].lower(),
    }[ext]
    if not looks:
        return f"{icon!r} is not a {ext[1:].upper()} image"
    return None


def check_skill_portfolio(portfolio, skill_dir: Path, body: str, issues: Issues, published=()) -> None:
    """`metadata.butler.portfolio`: {"script", "site", "name", "chains", "icon"?} — the read-only
    script the butler runs to sync what the owner holds on this venue, and optionally the
    venue's logo. Separate from `venue` and independent of moneyMoving."""
    field = "metadata.butler.portfolio"
    if not isinstance(portfolio, dict):
        issues.error(field, 'must be an object: {"script", "site", "name", "chains"} and optionally "icon"')
        return
    for key in portfolio:
        if key not in PORTFOLIO_KEYS + PORTFOLIO_OPTIONAL_KEYS:
            issues.error(f"{field}.{key}", "unknown key — portfolio holds only script, site, name, chains and icon")
    if "icon" in portfolio:
        problem = portfolio_icon_problem(portfolio["icon"], skill_dir)
        if problem:
            issues.error(f"{field}.icon", problem)
    for key in PORTFOLIO_KEYS:
        if key not in portfolio:
            issues.error(f"{field}.{key}", "required field missing")
    script = portfolio.get("script")
    if "script" in portfolio:
        if not isinstance(script, str) or not SKILL_SCRIPT_RE.match(script):
            issues.error(f"{field}.script", "must be a scripts/**/*.mjs or .py path")
        elif script not in published:
            issues.error(f"{field}.script", f"{script!r} is not a published file of this skill")
        elif body.count(script) == 0:
            issues.error(f"{field}.script", f"{script!r} must be named in SKILL.md")
    if "site" in portfolio and portfolio_site_host(portfolio["site"]) is None:
        issues.error(f"{field}.site", "must be an https URL with a host")
    if "name" in portfolio:
        pname = portfolio["name"]
        if not isinstance(pname, str) or not 1 <= len(pname) <= 40 or re.search(r"[\x00-\x1f\x7f]", pname):
            issues.error(f"{field}.name", "must be 1 to 40 characters with no control characters")
    if "chains" in portfolio:
        chains = portfolio["chains"]
        if (
            not isinstance(chains, list) or not chains
            or not all(isinstance(c, str) and c in PORTFOLIO_CHAINS for c in chains)
            or len(set(chains)) != len(chains)
        ):
            issues.error(f"{field}.chains", "must be a non-empty list of evm and/or solana, each at most once")
    if not PORTFOLIO_SUBSECTION_RE.search(body):
        issues.error("sections", "a skill that declares metadata.butler.portfolio needs a `### Portfolio` subsection in SKILL.md")
    has_tests = any(
        (skill_dir / d).is_dir() and not (skill_dir / d).is_symlink()
        and any(f.is_file() for f in (skill_dir / d).rglob("*"))
        for d in ("test", "tests")
    )
    if not has_tests:
        issues.error(field, "a skill that declares portfolio must ship a test/ (or tests/) directory covering the mapping")


def portfolio_site_errors(sites: dict[str, str | None]) -> dict[str, list[str]]:
    """Registry mode: `sites` maps skill name to its declared portfolio site. A host may
    belong to one skill only, since it is the identity of the row the app shows."""
    by_host: dict[str, list[str]] = {}
    for name, site in sites.items():
        host = portfolio_site_host(site)
        if host:
            by_host.setdefault(host, []).append(name)
    out: dict[str, list[str]] = {}
    for host, names in by_host.items():
        if len(names) > 1:
            for name in names:
                others = ", ".join(sorted(n for n in names if n != name))
                out.setdefault(name, []).append(
                    f"metadata.butler.portfolio.site: host {host!r} is also declared by {others} — a portfolio site is unique across the registry"
                )
    return out


def venue_id_errors(venues: dict[str, str | None]) -> dict[str, list[str]]:
    """Registry mode: `venues` maps skill name to its declared venue.id. The platform finds a
    skill's venue reports, close-out and Platforms row by that id through the index, so one id
    names one skill, and no skill's id is another skill's name."""
    by_id: dict[str, list[str]] = {}
    for name, vid in venues.items():
        if vid:
            by_id.setdefault(vid, []).append(name)
    out: dict[str, list[str]] = {}
    for vid, names in by_id.items():
        if len(names) > 1:
            for name in names:
                others = ", ".join(sorted(n for n in names if n != name))
                out.setdefault(name, []).append(
                    f"metadata.butler.venue.id: {vid!r} is also declared by {others} — a venue id is unique across the registry"
                )
        if vid in venues and vid not in names:
            for name in names:
                out.setdefault(name, []).append(
                    f"metadata.butler.venue.id: {vid!r} is the name of another listed skill — pick an id no other skill is named"
                )
    return out


def read_venue_id(skill_dir: Path) -> str | None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    fm = parse_skill_md(skill_md.read_text(encoding="utf-8", errors="replace"), Issues())
    metadata = fm.get("metadata") if fm else None
    butler = metadata.get("butler") if isinstance(metadata, dict) else None
    venue = butler.get("venue") if isinstance(butler, dict) else None
    vid = venue.get("id") if isinstance(venue, dict) else None
    return vid if isinstance(vid, str) else None


def read_portfolio_site(skill_dir: Path) -> str | None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    fm = parse_skill_md(skill_md.read_text(encoding="utf-8", errors="replace"), Issues())
    metadata = fm.get("metadata") if fm else None
    butler = metadata.get("butler") if isinstance(metadata, dict) else None
    portfolio = butler.get("portfolio") if isinstance(butler, dict) else None
    site = portfolio.get("site") if isinstance(portfolio, dict) else None
    return site if isinstance(site, str) else None


def read_skill_templates(skill_dir: Path) -> list[str]:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return []
    fm = parse_skill_md(skill_md.read_text(encoding="utf-8", errors="replace"), Issues())
    metadata = fm.get("metadata") if fm else None
    butler = metadata.get("butler") if isinstance(metadata, dict) else None
    templates = butler.get("templates") if isinstance(butler, dict) else None
    out: list[str] = []
    for tid in templates if isinstance(templates, list) else []:
        if isinstance(tid, str) and ID_RE.match(tid) and tid not in out:
            out.append(tid)
    return out


def skill_template_owners(skill_dirs: list[Path]) -> dict[str, str]:
    owners: dict[str, str] = {}
    for d in skill_dirs:
        for tid in read_skill_templates(d):
            owners.setdefault(tid, d.name)
    return owners


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


PORTFOLIO_BOUND = 1e15
PORTFOLIO_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _str(maximum: int):
    return lambda v: isinstance(v, str) and 1 <= len(v.strip()) <= maximum


def _num(lo: float, hi: float = PORTFOLIO_BOUND):
    return lambda v: _is_num(v) and lo <= v <= hi


_usd = _num(-PORTFOLIO_BOUND)
_nonneg = _num(0)


def _check_fields(obj, where: str, spec: dict, errors: list[str]) -> None:
    """`spec` maps key to (required, predicate, description)."""
    if not isinstance(obj, dict):
        errors.append(f"{where}: must be an object")
        return
    for key in obj:
        if key not in spec:
            errors.append(f"{where}.{key}: unknown key")
    for key, (required, pred, desc) in spec.items():
        if key not in obj:
            if required:
                errors.append(f"{where}.{key}: required field missing")
        elif not pred(obj[key]):
            errors.append(f"{where}.{key}: must be {desc}")


def _opt(pred):
    return lambda v: v is None or pred(v)


def _is_iso(v) -> bool:
    if not isinstance(v, str):
        return False
    if not PORTFOLIO_ISO_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _is_date(v) -> bool:
    if not isinstance(v, str) or not DISPLAY_DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _line_value_ok(kind, value) -> bool:
    if value is None:
        return True
    if kind in ("usd", "price", "pct", "number"):
        return _usd(value)
    if kind == "time":
        return _is_iso(value)
    if kind == "date":
        return _is_date(value)
    return isinstance(value, str) and 1 <= len(value) <= DISPLAY_TEXT_MAX


def _check_lines(lines, where: str, errors: list[str]) -> None:
    if not isinstance(lines, list):
        errors.append(f"{where}: must be an array")
        return
    if len(lines) > DISPLAY_LINES_MAX:
        errors.append(f"{where}: at most {DISPLAY_LINES_MAX} entries, got {len(lines)}")
    seen: set[str] = set()
    for i, line in enumerate(lines[:DISPLAY_LINES_MAX]):
        at = f"{where}[{i}]"
        if not isinstance(line, dict):
            errors.append(f"{at}: must be an object")
            continue
        for key in line:
            if key not in ("key", "label", "kind", "value", "unit", "show", "emphasis", "estimate", "l10n"):
                errors.append(f"{at}.{key}: unknown key")
        key = line.get("key")
        if not isinstance(key, str) or not DISPLAY_KEY_RE.match(key) or len(key) > DISPLAY_KEY_MAX:
            errors.append(f"{at}.key: must match ^[a-z][a-z0-9_]*$ and be at most {DISPLAY_KEY_MAX} characters")
        elif key in seen:
            errors.append(f"{at}.key: {key!r} is used twice in this array")
        else:
            seen.add(key)
        if not _str(DISPLAY_LABEL_MAX)(line.get("label")):
            errors.append(f"{at}.label: must be a non-empty string of at most {DISPLAY_LABEL_MAX} characters")
        kind = line.get("kind")
        if kind not in DISPLAY_LINE_KINDS:
            errors.append(f"{at}.kind: must be one of " + ", ".join(DISPLAY_LINE_KINDS))
        if "value" not in line:
            errors.append(f"{at}.value: required field missing")
        elif kind in DISPLAY_LINE_KINDS and not _line_value_ok(kind, line["value"]):
            errors.append(f"{at}.value: does not fit kind {kind!r}")
        if "unit" in line and not _str(DISPLAY_UNIT_MAX)(line["unit"]):
            errors.append(f"{at}.unit: must be a non-empty string of at most {DISPLAY_UNIT_MAX} characters")
        if line.get("show") not in DISPLAY_SHOWS:
            errors.append(f"{at}.show: must be one of " + ", ".join(DISPLAY_SHOWS))
        if "emphasis" in line and line["emphasis"] not in DISPLAY_EMPHASES:
            errors.append(f"{at}.emphasis: must be one of " + ", ".join(DISPLAY_EMPHASES))
        if "estimate" in line and line["estimate"] is not True:
            errors.append(f"{at}.estimate: must be true when present")
        if "l10n" in line:
            l10n = line["l10n"]
            if not isinstance(l10n, dict):
                errors.append(f"{at}.l10n: must be an object with ko and/or zh")
            else:
                for lang, text in l10n.items():
                    if lang not in DISPLAY_L10N_LANGS:
                        errors.append(f"{at}.l10n.{lang}: unknown key")
                    elif not _str(DISPLAY_L10N_MAX)(text):
                        errors.append(f"{at}.l10n.{lang}: must be a non-empty string of at most {DISPLAY_L10N_MAX} characters")


def _line_figure(lines, key):
    if not isinstance(lines, list):
        return None
    for line in lines:
        if isinstance(line, dict) and line.get("key") == key and _is_num(line.get("value")):
            return line["value"]
    return None


def _tolerance(value_usd) -> float:
    return max(DISPLAY_TOLERANCE_USD, DISPLAY_TOLERANCE_SHARE * abs(value_usd))


def _check_display_sums(data, errors: list[str]) -> None:
    summary = data.get("summary")
    positions = [p for p in data.get("positions", []) if isinstance(p, dict)]
    has_summary = isinstance(summary, list) and len(summary) > 0
    has_position_lines = any(isinstance(p.get("lines"), list) and p["lines"] for p in positions)
    if not has_summary and not has_position_lines:
        return
    value_usd = data.get("valueUsd")
    if _is_num(value_usd):
        cash = _line_figure(summary, CASH_LINE_KEY) if has_summary else None
        values = [p.get("valueUsd") for p in positions]
        if all(_is_num(v) for v in values):
            total = (cash or 0) + sum(values)
            if abs(total - value_usd) > _tolerance(value_usd):
                errors.append(
                    f"data.valueUsd: {value_usd} does not equal the cash line plus the positions' valueUsd ({total:.2f})"
                )
        else:
            errors.append("data.positions: every position needs a numeric valueUsd when display lines are present")
    if not has_summary:
        return
    keys = {line.get("key") for line in summary if isinstance(line, dict)}
    if not keys.intersection(MARGIN_LINE_KEYS):
        return
    missing = [k for k in MARGIN_LINE_KEYS if k not in keys]
    if missing:
        errors.append("data.summary: a margin venue needs all of " + ", ".join(MARGIN_LINE_KEYS) + "; missing " + ", ".join(missing))
        return
    cash = _line_figure(summary, "cash")
    maintenance = _line_figure(summary, "maintenance_margin")
    available = _line_figure(summary, "available")
    if cash is not None and maintenance is not None and available is not None:
        expected = max(cash - maintenance, 0)
        if abs(available - expected) > _tolerance(cash):
            errors.append(f"data.summary: available is {available}, expected max(cash - maintenance_margin, 0) = {expected:.2f}")


def _check_i18n(obj, where: str, maximum: int, errors: list[str], no_figures: bool = False) -> None:
    if not isinstance(obj, dict):
        errors.append(f"{where}: must be an object with {', '.join(NOTICE_LANGS)}")
        return
    for lang in obj:
        if lang not in NOTICE_LANGS:
            errors.append(f"{where}.{lang}: unknown key")
    for lang in NOTICE_LANGS:
        v = obj.get(lang)
        if lang not in obj:
            errors.append(f"{where}.{lang}: required field missing")
        elif not _str(maximum)(v):
            errors.append(f"{where}.{lang}: must be a non-empty string of at most {maximum} characters")
        elif no_figures and NOTICE_PUSH_FIGURES_RE.search(v):
            errors.append(f"{where}.{lang}: must not contain digits or currency signs")


def _check_placed_from(v, where: str, errors: list[str]) -> None:
    if v is None:
        return
    if not isinstance(v, dict) or len(v) != 1:
        errors.append(f"{where}: must be null or an object with exactly one of dutyId, sessionKey")
        return
    key, val = next(iter(v.items()))
    if key == "dutyId":
        if not isinstance(val, str) or not NOTICE_DUTY_ID_RE.match(val):
            errors.append(f"{where}.dutyId: must be a canonical UUID")
    elif key == "sessionKey":
        if (not isinstance(val, str) or not (1 <= len(val) <= NOTICE_SESSION_KEY_MAX)
                or not val.startswith(NOTICE_SESSION_KEY_PREFIX)):
            errors.append(f"{where}.sessionKey: must be a string of 1 to {NOTICE_SESSION_KEY_MAX} characters starting {NOTICE_SESSION_KEY_PREFIX}")
    else:
        errors.append(f"{where}.{key}: unknown key")


def _check_notices(notices, errors: list[str]) -> None:
    if not isinstance(notices, list):
        errors.append("envelope.notices: must be an array")
        return
    if len(notices) > PORTFOLIO_MAX_NOTICES:
        errors.append(f"envelope.notices: at most {PORTFOLIO_MAX_NOTICES} entries, got {len(notices)}")
    seen: set = set()
    for i, n in enumerate(notices[:PORTFOLIO_MAX_NOTICES]):
        where = f"envelope.notices[{i}]"
        if not isinstance(n, dict):
            errors.append(f"{where}: must be an object")
            continue
        for key in n:
            if key not in ("key", "subject", "text", "push", "expiresAt", "placedFrom"):
                errors.append(f"{where}.{key}: unknown key")
        k = n.get("key")
        if not isinstance(k, str) or not (1 <= len(k) <= NOTICE_KEY_MAX) or not NOTICE_KEY_RE.match(k):
            errors.append(f"{where}.key: must match {NOTICE_KEY_RE.pattern} and be at most {NOTICE_KEY_MAX} characters")
        elif k in seen:
            errors.append(f"{where}.key: duplicate key {k!r}")
        else:
            seen.add(k)
        if "subject" not in n:
            errors.append(f"{where}.subject: required field missing")
        elif not _opt(_str(NOTICE_SUBJECT_MAX))(n["subject"]):
            errors.append(f"{where}.subject: must be a non-empty string of at most {NOTICE_SUBJECT_MAX} characters or null")
        _check_i18n(n.get("text"), f"{where}.text", NOTICE_TEXT_MAX, errors)
        if "push" not in n:
            errors.append(f"{where}.push: required field missing")
        elif n["push"] is not None:
            _check_i18n(n["push"], f"{where}.push", NOTICE_PUSH_MAX, errors, no_figures=True)
        if "expiresAt" not in n:
            errors.append(f"{where}.expiresAt: required field missing")
        elif not _opt(_is_iso)(n["expiresAt"]):
            errors.append(f"{where}.expiresAt: must be an ISO-8601 timestamp or null")
        if "placedFrom" in n:
            _check_placed_from(n["placedFrom"], f"{where}.placedFrom", errors)


def _check_close_out_steps(steps, where: str, errors: list[str]) -> None:
    if not isinstance(steps, list):
        return
    if len(steps) > CLOSE_OUT_MAX_STEPS:
        errors.append(f"{where}: at most {CLOSE_OUT_MAX_STEPS} entries, got {len(steps)}")
    usd = _opt(_nonneg)
    spec = {
        "key": (True, lambda v: isinstance(v, str) and len(v) <= CLOSE_OUT_STEP_KEY_MAX
                and bool(CLOSE_OUT_STEP_KEY_RE.match(v)),
                f"a snake_case string of at most {CLOSE_OUT_STEP_KEY_MAX} characters"),
        "label": (True, _str(CLOSE_OUT_STEP_LABEL_MAX),
                  f"a non-empty string of at most {CLOSE_OUT_STEP_LABEL_MAX} characters"),
        "state": (True, lambda v: v in CLOSE_OUT_STEP_STATES, " | ".join(CLOSE_OUT_STEP_STATES)),
        "usd": (False, usd, "a number from 0 to 1e15 or null"),
        "count": (False, _opt(lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= PORTFOLIO_BOUND),
                  "a whole number from 0 or null"),
        "reason": (False, _opt(lambda v: isinstance(v, str) and len(v) <= CLOSE_OUT_STEP_KEY_MAX
                               and bool(CLOSE_OUT_STEP_KEY_RE.match(v))),
                   f"a snake_case string of at most {CLOSE_OUT_STEP_KEY_MAX} characters or null"),
        "holdUntil": (False, _opt(_is_iso), "an ISO-8601 timestamp with offset or null"),
        "since": (False, _opt(_is_iso), "an ISO-8601 timestamp with offset or null"),
    }
    for i, step in enumerate(steps[:CLOSE_OUT_MAX_STEPS]):
        _check_fields(step, f"{where}[{i}]", spec, errors)


def _is_chain_address(v) -> bool:
    return isinstance(v, str) and bool(CLOSE_OUT_EVM_ADDRESS_RE.match(v) or CLOSE_OUT_BASE58_RE.match(v))


def _is_chain_id(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _iso_instant(v):
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _check_close_out_moves(moves, where: str, errors: list[str]) -> None:
    if not isinstance(moves, list):
        return
    if len(moves) > CLOSE_OUT_MAX_MOVES:
        errors.append(f"{where}: at most {CLOSE_OUT_MAX_MOVES} entries, got {len(moves)}")
    spec = {
        "id": (True, lambda v: isinstance(v, str) and bool(CLOSE_OUT_MOVE_ID_RE.match(v)),
               "a string of 1 to 80 characters from A-Z a-z 0-9 : _ . -"),
        "dir": (True, lambda v: v in ("in", "out"), '"in" or "out"'),
        "usd": (True, _nonneg, "a number from 0 to 1e15"),
        "startedAt": (True, _is_iso, "an ISO-8601 timestamp with offset"),
        "deliveredAt": (False, _is_iso, "an ISO-8601 timestamp with offset"),
        "maxFeeUsd": (False, _nonneg, "a number from 0 to 1e15"),
        "wallet": (False, lambda v: isinstance(v, dict), "an object"),
        "venue": (False, lambda v: isinstance(v, str) and len(v) <= 32 and bool(VENUE_ID_RE.match(v)),
                  "a venue id: lowercase letters and digits joined by single hyphens, at most 32 characters"),
        "tradeId": (False, _str(120), "a non-empty string of at most 120 characters"),
        "txHash": (False, _str(120), "a non-empty string of at most 120 characters"),
    }
    wallet_spec = {
        "chainId": (True, _is_chain_id, "a positive whole number"),
        "token": (True, _is_chain_address, "a 0x address or a base58 mint"),
        "balance": (True, _nonneg, "a number from 0 to 1e15"),
        "at": (True, _is_iso, "an ISO-8601 timestamp with offset"),
        "amount": (False, _nonneg, "a number from 0 to 1e15"),
    }
    seen: set[str] = set()
    for i, move in enumerate(moves[:CLOSE_OUT_MAX_MOVES]):
        at = f"{where}[{i}]"
        _check_fields(move, at, spec, errors)
        if not isinstance(move, dict):
            continue
        move_id = move.get("id")
        if isinstance(move_id, str):
            if move_id in seen:
                errors.append(f"{at}.id: duplicate id {move_id!r}")
            seen.add(move_id)
        if isinstance(move.get("wallet"), dict):
            _check_fields(move["wallet"], f"{at}.wallet", wallet_spec, errors)
        if _is_iso(move.get("startedAt")) and _is_iso(move.get("deliveredAt")):
            if _iso_instant(move["deliveredAt"]) < _iso_instant(move["startedAt"]):
                errors.append(f"{at}.deliveredAt: must not be earlier than startedAt")


def _check_close_out_deposit_to(rows, where: str, errors: list[str]) -> None:
    if not isinstance(rows, list):
        return
    if len(rows) > CLOSE_OUT_MAX_DEPOSIT_TO:
        errors.append(f"{where}: at most {CLOSE_OUT_MAX_DEPOSIT_TO} entries, got {len(rows)}")
    spec = {
        "chainId": (True, _is_chain_id, "a positive whole number"),
        "address": (True, _is_chain_address, "a 0x address or a base58 address"),
    }
    for i, row in enumerate(rows[:CLOSE_OUT_MAX_DEPOSIT_TO]):
        _check_fields(row, f"{where}[{i}]", spec, errors)


def _check_close_out_moves_sum(close_out: dict, errors: list[str]) -> None:
    moves = close_out.get("moves")
    if not isinstance(moves, list) or not all(isinstance(m, dict) and _is_num(m.get("usd")) for m in moves):
        return
    total = close_out.get("inTransitUsd")
    if not _is_num(total):
        errors.append("closeOut.inTransitUsd: must be a number equal to the sum of usd over closeOut.moves without deliveredAt")
        return
    undelivered = sum(m["usd"] for m in moves if "deliveredAt" not in m)
    if abs(undelivered - total) > CLOSE_OUT_MOVE_SUM_TOLERANCE:
        errors.append("closeOut.inTransitUsd: must equal the sum of usd over closeOut.moves without deliveredAt "
                      "(within 0.01)")


def _check_close_out(close_out, errors: list[str]) -> None:
    usd = _opt(_nonneg)
    _check_fields(close_out, "closeOut", {
        "freeUsd": (True, usd, "a number from 0 to 1e15 or null"),
        "inTransitUsd": (True, usd, "a number from 0 to 1e15 or null"),
        "positions": (True, lambda v: isinstance(v, list), "an array"),
        "orders": (True, lambda v: isinstance(v, list), "an array"),
        "held": (True, lambda v: isinstance(v, list), "an array"),
        "holdUntil": (True, _opt(_is_iso), "an ISO-8601 timestamp with offset or null"),
        "steps": (False, lambda v: isinstance(v, list), "an array"),
        "landing": (False, lambda v: isinstance(v, dict), "an object"),
        "moves": (False, lambda v: isinstance(v, list), "an array"),
        "depositTo": (False, lambda v: isinstance(v, list), "an array"),
    }, errors)
    if not isinstance(close_out, dict):
        return
    _check_close_out_steps(close_out.get("steps"), "closeOut.steps", errors)
    _check_close_out_moves(close_out.get("moves"), "closeOut.moves", errors)
    _check_close_out_deposit_to(close_out.get("depositTo"), "closeOut.depositTo", errors)
    _check_close_out_moves_sum(close_out, errors)
    if isinstance(close_out.get("landing"), dict):
        _check_fields(close_out["landing"], "closeOut.landing", {
            "chainId": (True, lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
                        "a positive whole number"),
            "token": (True, lambda v: isinstance(v, str) and bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", v)),
                      "a 0x address"),
            "balance": (True, _nonneg, "a number from 0 to 1e15"),
        }, errors)
    row_specs = {
        "positions": {
            "key": (True, _str(120), "a non-empty string of at most 120 characters"),
            "title": (True, _str(200), "a non-empty string of at most 200 characters"),
            "valueUsd": (True, usd, "a number from 0 to 1e15 or null"),
            "size": (True, _opt(_usd), "a number within +-1e15 or null"),
            "fairPrice": (True, usd, "a number from 0 to 1e15 or null"),
            "fairSource": (True, lambda v: v in ("mark", "mid", None), '"mark", "mid" or null'),
            "closePrice": (True, usd, "a number from 0 to 1e15 or null"),
            "entryPrice": (True, usd, "a number from 0 to 1e15 or null"),
            "expiresAt": (True, _opt(_is_iso), "an ISO-8601 timestamp with offset or null"),
            "closable": (True, lambda v: isinstance(v, bool), "true or false"),
        },
        "orders": {
            "key": (True, _str(120), "a non-empty string of at most 120 characters"),
            "title": (True, _str(200), "a non-empty string of at most 200 characters"),
            "reservedUsd": (True, usd, "a number from 0 to 1e15 or null"),
        },
        "held": {
            "key": (True, _str(120), "a non-empty string of at most 120 characters"),
            "title": (True, _str(200), "a non-empty string of at most 200 characters"),
            "valueUsd": (True, usd, "a number from 0 to 1e15 or null"),
            "minWithdrawUsd": (False, lambda v: _is_num(v) and 0 < v <= 1_000_000,
                               "a number greater than 0 and at most 1e6"),
        },
    }
    for name, spec in row_specs.items():
        rows = close_out.get(name)
        if not isinstance(rows, list):
            continue
        if len(rows) > PORTFOLIO_MAX_CLOSE_OUT_ROWS:
            errors.append(f"closeOut.{name}: at most {PORTFOLIO_MAX_CLOSE_OUT_ROWS} entries, got {len(rows)}")
        for i, row in enumerate(rows[:PORTFOLIO_MAX_CLOSE_OUT_ROWS]):
            _check_fields(row, f"closeOut.{name}[{i}]", spec, errors)


def check_portfolio_output(envelope) -> list[str]:
    """A captured stdout of a portfolio script against `portfolio/v1`: the envelope
    {ok, status, data, error}, and for `done` a Portfolio within the caps."""
    errors: list[str] = []
    if not isinstance(envelope, dict):
        return ["envelope: must be a JSON object"]
    done = envelope.get("ok") is True and envelope.get("status") == "done"
    allowed = ("ok", "status", "data", "error") + (
        ("notices", "awakeUntil", "closeOut") if done else ("knownAccount",) if envelope.get("ok") is False else ()
    )
    for key in envelope:
        if key not in allowed:
            errors.append(f"envelope.{key}: unknown key")
    ok = envelope.get("ok")
    if not isinstance(ok, bool):
        return [*errors, "envelope.ok: must be true or false"]
    if not ok:
        err = envelope.get("error")
        if not isinstance(err, dict):
            return [*errors, "envelope.error: required when ok is false: {code, message}"]
        _check_fields(err, "envelope.error", {
            "code": (True, lambda v: v in PORTFOLIO_SCRIPT_CODES, "one of " + ", ".join(PORTFOLIO_SCRIPT_CODES)),
            "message": (True, lambda v: isinstance(v, str) and len(v) <= 200, "a string of at most 200 characters"),
            "hint": (False, lambda v: isinstance(v, str), "a string"),
        }, errors)
        if "knownAccount" in envelope and not isinstance(envelope["knownAccount"], bool):
            errors.append("envelope.knownAccount: must be true or false")
        if envelope.get("status") not in (None, "error"):
            errors.append('envelope.status: must be "error" or absent when ok is false')
        if envelope.get("data") is not None:
            errors.append("envelope.data: must be absent when ok is false")
        return errors
    status = envelope.get("status")
    if status not in ("done", "not_used"):
        return [*errors, 'envelope.status: must be "done" or "not_used" when ok is true']
    if envelope.get("error") is not None:
        errors.append("envelope.error: must be absent when ok is true")
    if status == "not_used":
        if envelope.get("data") is not None:
            errors.append("envelope.data: must be absent when status is not_used")
        return errors

    _check_fields(envelope.get("data"), "data", {
        "wallet": (True, _str(120), "a non-empty string of at most 120 characters"),
        "asOf": (True, _is_iso, "an ISO-8601 timestamp"),
        "currency": (True, lambda v: v == "USD", '"USD"'),
        "valueUsd": (True, _nonneg, "a number from 0 to 1e15"),
        "availableUsd": (True, _opt(_usd), "a number within +-1e15 or null"),
        "positions": (True, lambda v: isinstance(v, list), "an array"),
        "orders": (True, _opt(lambda v: isinstance(v, list)), "an array or null"),
        "summary": (False, lambda v: isinstance(v, list), "an array"),
        "chain": (False, _opt(_str(40)), "a non-empty string of at most 40 characters or null"),
    }, errors)
    if "notices" in envelope:
        _check_notices(envelope["notices"], errors)
    if "awakeUntil" in envelope and not _opt(_is_iso)(envelope["awakeUntil"]):
        errors.append("envelope.awakeUntil: must be an ISO-8601 timestamp or null")
    if "closeOut" in envelope:
        _check_close_out(envelope["closeOut"], errors)
    data = envelope.get("data")
    if not isinstance(data, dict):
        return errors
    if isinstance(data.get("summary"), list):
        _check_lines(data["summary"], "data.summary", errors)
    positions = data.get("positions")
    if isinstance(positions, list):
        if len(positions) > PORTFOLIO_MAX_POSITIONS:
            errors.append(f"data.positions: at most {PORTFOLIO_MAX_POSITIONS} entries, got {len(positions)}")
        for i, p in enumerate(positions[:PORTFOLIO_MAX_POSITIONS]):
            where = f"data.positions[{i}]"
            _check_fields(p, where, {
                "id": (True, _str(120), "a non-empty string of at most 120 characters"),
                "market": (True, _str(120), "a non-empty string of at most 120 characters"),
                "outcome": (True, _opt(_str(80)), "a non-empty string of at most 80 characters or null"),
                "side": (True, _str(20), "a non-empty string of at most 20 characters"),
                "size": (True, _usd, "a number within +-1e15"),
                "unit": (True, _str(20), "a non-empty string of at most 20 characters"),
                "entryPrice": (True, _opt(_nonneg), "a number from 0 to 1e15 or null"),
                "markPrice": (True, _opt(_nonneg), "a number from 0 to 1e15 or null"),
                "valueUsd": (True, _opt(_usd), "a number within +-1e15 or null"),
                "pnlUsd": (True, _opt(_usd), "a number within +-1e15 or null"),
                "openedAt": (False, _opt(_is_iso), "an ISO-8601 timestamp with offset or null"),
                "details": (False, lambda v: isinstance(v, list), "an array"),
                "lines": (False, lambda v: isinstance(v, list), "an array"),
            }, errors)
            if isinstance(p, dict) and isinstance(p.get("lines"), list):
                _check_lines(p["lines"], f"{where}.lines", errors)
            details = p.get("details") if isinstance(p, dict) else None
            if isinstance(details, list):
                if len(details) > PORTFOLIO_MAX_DETAILS:
                    errors.append(f"{where}.details: at most {PORTFOLIO_MAX_DETAILS} entries, got {len(details)}")
                for j, d in enumerate(details[:PORTFOLIO_MAX_DETAILS]):
                    _check_fields(d, f"{where}.details[{j}]", {
                        "label": (True, _str(40), "a non-empty string of at most 40 characters"),
                        "value": (True, _str(120), "a non-empty string of at most 120 characters"),
                    }, errors)
    _check_display_sums(data, errors)
    orders = data.get("orders")
    if isinstance(orders, list):
        if len(orders) > PORTFOLIO_MAX_ORDERS:
            errors.append(f"data.orders: at most {PORTFOLIO_MAX_ORDERS} entries, got {len(orders)}")
        for i, o in enumerate(orders[:PORTFOLIO_MAX_ORDERS]):
            _check_fields(o, f"data.orders[{i}]", {
                "id": (True, _str(120), "a non-empty string of at most 120 characters"),
                "market": (True, _str(120), "a non-empty string of at most 120 characters"),
                "outcome": (True, _opt(_str(80)), "a non-empty string of at most 80 characters or null"),
                "side": (True, lambda v: v in ("buy", "sell"), '"buy" or "sell"'),
                "type": (True, lambda v: v in PORTFOLIO_ORDER_TYPES, "one of " + ", ".join(PORTFOLIO_ORDER_TYPES)),
                "price": (True, _opt(_nonneg), "a number from 0 to 1e15 or null"),
                "size": (True, _nonneg, "a number from 0 to 1e15"),
                "unit": (True, _str(20), "a non-empty string of at most 20 characters"),
                "filled": (True, _opt(_nonneg), "a number from 0 to 1e15 or null"),
                "reservedUsd": (True, _opt(_nonneg), "a number from 0 to 1e15 or null"),
                "placedAt": (True, _opt(_is_iso), "an ISO-8601 timestamp or null"),
            }, errors)
    return errors


VENUE_KEPT_REASONS = (
    "position_kept", "not_closable", "close_failed", "price_too_far", "no_counterparty", "below_minimum",
    "refused", "unreadable",
)


def check_withdraw_output(answer) -> list[str]:
    """A captured stdout of a venue `withdraw` (one JSON object): today's
    {venue, mode, moved, pending, kept} plus `empty`, `withdrawalSent` and an optional
    `holdUntil` (null reads as absent)."""
    errors: list[str] = []
    row = lambda v: v is None or _nonneg(v)
    _check_fields(answer, "answer", {
        "ok": (False, lambda v: isinstance(v, bool), "true or false"),
        "venue": (True, lambda v: isinstance(v, str) and bool(VENUE_ID_RE.match(v)), "the venue id"),
        "mode": (True, lambda v: v in ("all", "cash"), '"all" or "cash"'),
        "moved": (True, lambda v: isinstance(v, list), "an array"),
        "pending": (True, lambda v: isinstance(v, list), "an array"),
        "kept": (True, lambda v: isinstance(v, list), "an array"),
        "empty": (True, lambda v: isinstance(v, bool), "true or false"),
        "withdrawalSent": (True, _nonneg, "a number of dollars, at least 0"),
        "holdUntil": (False, _opt(lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0), "unix seconds or null"),
    }, errors)
    if not isinstance(answer, dict):
        return errors
    rows = {
        "moved": {"txHash": (True, _opt(lambda v: isinstance(v, str)), "a string or null")},
        "pending": {"approvalId": (True, _opt(lambda v: isinstance(v, str)), "a string or null")},
        "kept": {"reason": (True, lambda v: v in VENUE_KEPT_REASONS, "one of " + ", ".join(VENUE_KEPT_REASONS))},
    }
    for key, extra in rows.items():
        items = answer.get(key)
        for i, item in enumerate(items if isinstance(items, list) else []):
            _check_fields(item, f"answer.{key}[{i}]", {
                "key": (True, _str(200), "a non-empty string"),
                "title": (True, _str(200), "a non-empty string"),
                "valueUsd": (True, row, "a number of dollars, at least 0, or null"),
                **extra,
            }, errors)
    if answer.get("empty") is True:
        kept = answer.get("kept")
        # Dust under the venue's withdrawal minimum cannot leave, so it does not hold a copy open.
        if isinstance(kept, list) and any(not isinstance(k, dict) or k.get("reason") != "below_minimum" for k in kept):
            errors.append("answer.empty: must be false while anything other than below_minimum is kept at the venue")
        if answer.get("holdUntil") is not None:
            errors.append("answer.holdUntil: only for a venue that is not empty")
    return errors


def skill_published_files(skill_dir: Path) -> list[str]:
    """What a skill publishes: SKILL.md, then the root package.json / package-lock.json
    and every references/**/*.md and scripts/**/*.{py,mjs} whose path is a plain URL
    path, sorted. Everything else in the repo stays in the repo."""
    found: list[str] = [
        m for m in SKILL_ROOT_MANIFESTS
        if (skill_dir / m).is_file() and not (skill_dir / m).is_symlink()
    ]
    for sub, shape in (("references", SKILL_REFERENCE_RE), ("scripts", SKILL_SCRIPT_RE)):
        top = skill_dir / sub
        if not top.is_dir() or top.is_symlink():
            continue
        for root, dirs, names in os.walk(top, followlinks=False):
            dirs[:] = [
                d for d in dirs if d != "node_modules" and not (Path(root) / d).is_symlink()
            ]
            for n in names:
                p = Path(root) / n
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(skill_dir).as_posix()
                if shape.match(rel):
                    found.append(rel)
    return ["SKILL.md", *sorted(found)]


def check_skill_layout(skill_dir: Path, issues: Issues) -> None:
    """SKILL.md, README.md and CHANGELOG.md at the root; no symlinks or nested repos
    anywhere in the tree; 50 files / 1 MB of what is published. Only the published
    files reach a butler, so a skill's tests, README and CHANGELOG are not counted."""
    for name in SKILL_REQUIRED_FILES:
        if not (skill_dir / name).is_file():
            issues.error("layout", f"missing required file: {name}")
    for p, rel in iter_tree(skill_dir):
        if "node_modules" in rel.split("/"):
            continue  # what a local `npm ci` installed; gitignored, never published
        if p.is_symlink():
            issues.error("layout", f"symlink not allowed: {rel}")
            continue
        if p.name == ".gitmodules":
            issues.error("layout", f"nested submodules not allowed: {rel}")
            continue
        if p.name == ".git":
            issues.error("layout", f"nested git repository not allowed: {rel}")
            continue
        if p.is_file():
            for sub, exts, shape, kind in (("references", (".md",), SKILL_REFERENCE_RE, "reference"),
                                           ("scripts", SKILL_SCRIPT_EXTS, SKILL_SCRIPT_RE, "script")):
                if not rel.startswith(sub + "/"):
                    continue
                if not rel.endswith(exts):
                    shown = ", ".join(f"{sub}/**/*{e}" for e in exts)
                    issues.warn("layout", f"{rel} is not published — only {shown} reach the butler")
                elif not shape.match(rel):
                    issues.error(
                        "layout",
                        f"{rel}: a published {kind} path is letters, digits, '.', '_' and '-' "
                        "segments that do not start with '.'",
                    )
    published = [skill_dir / rel for rel in skill_published_files(skill_dir) if (skill_dir / rel).is_file()]
    count = len(published)
    total = sum(p.stat().st_size for p in published)
    if count > MAX_TREE_FILES:
        issues.error("layout", f"{count} published files, must be <= {MAX_TREE_FILES}")
    if total > MAX_TREE_BYTES:
        issues.error("layout", f"{total} published bytes, must be <= {MAX_TREE_BYTES}")
    check_node_manifests(skill_dir, issues)
    if (skill_dir / "duty.py").exists():
        issues.error(
            "layout",
            "duty.py in a skill is never published or run — a standing program is a duty "
            "template (recipe.json + duty.py) listed in templates.json",
        )
    if (skill_dir / "assets").is_dir():
        issues.warn(
            "layout",
            "assets/ is not published — only SKILL.md, references/**/*.md, scripts/**/*.{py,mjs} "
            "and a root package.json / package-lock.json reach the butler",
        )
    for tool in TOOLING_FILES:
        if (skill_dir / tool).is_file():
            issues.warn("layout", f"{tool} looks like downloaded hub tooling — keep it out of the commit")
    readme = skill_dir / "README.md"
    if readme.is_file() and not readme.read_text(encoding="utf-8", errors="replace").strip():
        issues.error("README.md", "must not be empty")


MONEY_IN_TRANSIT_HEADING = re.compile(r"^##\s+Money in transit\s*$", re.I | re.M)
MONEY_IN_TRANSIT_COLUMNS = 4


TRADE_PURPOSE_FLAG_RE = re.compile(r"--(?:purpose|venue)\b")
TRADE_NEGATION_RE = re.compile(r"\b(?:never|not|don't|do not|must not|without)\b", re.I)
SCRIPT_VENUE_LITERAL_RES = (
    re.compile(r"""["']--venue["']\s*,\s*(["'])([^"'\n]*)\1"""),
    re.compile(r"""["']--venue=([^"'\n]*)["']"""),
)


def check_trade_purpose_text(rel: str, text: str, issues: Issues) -> None:
    logical: list[tuple[int, str]] = []
    pending, start = "", 0
    for idx, raw in enumerate(text.splitlines(), 1):
        if not pending:
            start = idx
        if raw.rstrip().endswith("\\"):
            pending += raw.rstrip()[:-1] + " "
            continue
        logical.append((start, pending + raw))
        pending = ""
    if pending:
        logical.append((start, pending))
    for line_no, line in logical:
        if "acp trade" in line and TRADE_PURPOSE_FLAG_RE.search(line) and not TRADE_NEGATION_RE.search(line):
            issues.error(
                f"{rel}:{line_no}",
                "never instruct typing --purpose or --venue on `acp trade`: the skill's own script adds "
                "them when BUTLER_TRADE_PURPOSE=1 (SKILL_STANDARD.md, Deposit purpose)",
            )


def check_script_trade_venue(skill_dir: Path, rel: str, portfolio_name: str, issues: Issues) -> None:
    try:
        text = (skill_dir / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    for regex in SCRIPT_VENUE_LITERAL_RES:
        for m in regex.finditer(text):
            value = m.group(m.lastindex)
            if value != portfolio_name:
                issues.error(
                    rel,
                    f"--venue value {value!r} must equal metadata.butler.portfolio.name {portfolio_name!r}",
                )


def check_money_in_transit(skill_dir: Path, standalone: bool, issues: Issues) -> None:
    """A venue skill's README answers, per direction, how money that left one side and has not
    reached the other is recorded and proven: a "Money in transit" table with a Deposit row and a
    Withdrawal row, each naming who sends it, how long it takes and how it is seen to land. An
    error in the skill's own CI; a warning when the hub republishes tags cut before this rule."""
    report = issues.error if standalone else issues.warn
    readme = skill_dir / "README.md"
    text = readme.read_text(encoding="utf-8", errors="replace") if readme.is_file() else ""
    head = MONEY_IN_TRANSIT_HEADING.search(text)
    if not head:
        report("README.md", "a venue skill needs a \"## Money in transit\" section with a Deposit row "
               "and a Withdrawal row (SKILL_STANDARD.md, Money on its way counts)")
        return
    rest = text[head.end():]
    nxt = re.search(r"^##\s", rest, re.M)
    section = rest[: nxt.start()] if nxt else rest
    rows = []
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells and not set(cells[0]) <= set("-: "):
            rows.append(cells)
    for direction in ("deposit", "withdraw"):
        row = next((r for r in rows if r[0].lstrip("*_ ").lower().startswith(direction)), None)
        if row is None:
            report("README.md", f"Money in transit: no row starting \"{direction.capitalize()}\" — every "
                   "venue skill answers for both directions, \"none\" only with the reason")
        elif len(row) < MONEY_IN_TRANSIT_COLUMNS or not all(row[:MONEY_IN_TRANSIT_COLUMNS]):
            report("README.md", f"Money in transit: the {direction} row needs {MONEY_IN_TRANSIT_COLUMNS} "
                   "filled cells: flow, who sends it, how long it takes, how the skill knows it landed")


def check_node_manifests(skill_dir: Path, issues: Issues) -> None:
    """package.json and package-lock.json are published as a pair: the butler installs
    with `npm ci`, which needs both. Install hooks never run (--ignore-scripts)."""
    pkg = skill_dir / "package.json"
    lock = skill_dir / "package-lock.json"
    if pkg.is_file() and not lock.is_file():
        issues.error(
            "package.json",
            "published without package-lock.json — `npm ci` needs the lockfile; commit both",
        )
    if lock.is_file() and not pkg.is_file():
        issues.error("package-lock.json", "published without package.json — commit both or neither")
    if not pkg.is_file():
        return
    try:
        manifest = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
    except ValueError as e:
        issues.error("package.json", f"is not valid JSON: {e}")
        return
    scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
    if isinstance(scripts, dict):
        for hook in NPM_INSTALL_HOOKS:
            if hook in scripts:
                issues.warn(
                    "package.json",
                    f"scripts.{hook} never runs: the butler installs with --ignore-scripts",
                )


def dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, names in os.walk(path, followlinks=False):
        for n in names:
            p = os.path.join(root, n)
            try:
                if not os.path.islink(p):
                    st = os.lstat(p)
                    total += max(st.st_size, getattr(st, "st_blocks", 0) * 512)
            except OSError:
                pass
    return total


def node_modules_limit() -> int:
    raw = os.environ.get(NODE_MODULES_LIMIT_ENV)
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return MAX_NODE_MODULES_BYTES


def check_node_install(skill_dir: Path, issues: Issues, json_mode: bool = True) -> dict | None:
    """Run the butler's install (`npm ci --omit=dev --ignore-scripts`) on a copy of the
    manifest pair, cap the size of the node_modules it produces, then run
    `npm audit signatures` on it (registry signatures and provenance attestations).
    Returns {"nodeModulesBytes", "verifiedSignatures", "verifiedAttestations"}, or None
    when the install did not run or failed (an error is recorded)."""
    if not (skill_dir / "package.json").is_file():
        return None
    if not (skill_dir / "package-lock.json").is_file():
        issues.error("install-check", "package-lock.json is missing; cannot run npm ci")
        return None
    npm = shutil.which("npm")
    if npm is None:
        issues.error("install-check", "npm is not on PATH; install Node (actions/setup-node) to run the install check")
        return None
    with tempfile.TemporaryDirectory(prefix="butler-skills-npm-") as tmp:
        work = Path(tmp)
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(skill_dir / name, work / name)
        try:
            proc = subprocess.run(
                [npm, *NPM_CI_ARGS], cwd=work, capture_output=True, text=True,
                timeout=NPM_CI_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            issues.error("install-check", f"npm ci timed out after {NPM_CI_TIMEOUT_S}s")
            return None
        except OSError as e:
            issues.error("install-check", f"could not run npm: {e}")
            return None
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-5:]
            issues.error(
                "install-check",
                f"npm ci failed (exit {proc.returncode}): " + " | ".join(tail),
            )
            return None
        size = dir_size(work / "node_modules")
        signatures, attestations = check_npm_signatures(npm, work, issues, json_mode)
    limit = node_modules_limit()
    mb = size / (1024 * 1024)
    if not json_mode:
        print(f"  node_modules after npm ci: {mb:.1f} MB (limit {limit / (1024 * 1024):.0f} MB)")
    if size > limit:
        issues.error(
            "install-check",
            f"node_modules is {mb:.1f} MB after npm ci, over the {limit / (1024 * 1024):.0f} MB cap; "
            "drop or replace heavy dependencies, or bundle the script",
        )
    stats = {"nodeModulesBytes": size}
    if signatures is not None:
        stats["verifiedSignatures"] = signatures
        stats["verifiedAttestations"] = attestations
    return stats


def check_npm_signatures(npm: str, work: Path, issues: Issues, json_mode: bool) -> tuple[int | None, int]:
    try:
        proc = subprocess.run(
            [npm, *NPM_AUDIT_ARGS], cwd=work, capture_output=True, text=True,
            timeout=NPM_AUDIT_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        issues.error("install-check", f"npm audit signatures timed out after {NPM_AUDIT_TIMEOUT_S}s (registry unreachable?)")
        return None, 0
    except OSError as e:
        issues.error("install-check", f"could not run npm audit signatures: {e}")
        return None, 0
    out = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if proc.returncode != 0:
        summary = [ln for ln in lines if re.search(r"signature|attestation", ln, re.I)] or lines
        hint = " (registry unreachable?)" if NPM_NETWORK_ERROR_RE.search(out) else ""
        issues.error(
            "install-check",
            f"npm audit signatures failed (exit {proc.returncode}){hint}: " + " | ".join(summary[-5:]),
        )
        return None, 0
    sig = NPM_VERIFIED_SIG_RE.search(out)
    att = NPM_VERIFIED_ATT_RE.search(out)
    signatures = int(sig.group(1)) if sig else 0
    attestations = int(att.group(1)) if att else 0
    if not json_mode:
        print(f"  npm audit signatures: {signatures} verified registry signatures, {attestations} verified attestations")
    return signatures, attestations


def check_skill_changelog(skill_dir: Path, version: str | None, issues: Issues) -> None:
    changelog = skill_dir / "CHANGELOG.md"
    if not changelog.is_file() or not version or not SEMVER_RE.match(version):
        return  # reported by check_skill_layout / the version rule
    text = changelog.read_text(encoding="utf-8", errors="replace")
    entry = re.compile(r"^#{1,6}[ \t]+\[?v?" + re.escape(version) + r"\]?(?![0-9A-Za-z.])", re.M)
    if not entry.search(text):
        issues.error("CHANGELOG.md", f"no entry for {version} — add a '## {version}' heading saying what changed")


def iter_markdown(text: str, first_lineno: int = 1):
    """Yield (lineno, line, kind, lang) for every line: kind is "text", "open" or
    "close" (a code fence) or "code" (a line inside a fenced block, whose info-string
    language is `lang`). A block still open at the end yields a final
    ("unclosed", <line it opened on>)."""
    fence: tuple[str, int, str, int] | None = None  # (char, length, lang, opened on)
    for i, line in enumerate(text.splitlines()):
        lineno = first_lineno + i
        if fence is None:
            m = FENCE_RE.match(line)
            if m:
                marker = m.group(1)
                fence = (marker[0], len(marker), m.group(2).lower(), lineno)
                yield lineno, line, "open", fence[2]
            else:
                yield lineno, line, "text", None
            continue
        stripped = line.strip()
        if stripped and set(stripped) == {fence[0]} and len(stripped) >= fence[1]:
            yield lineno, line, "close", fence[2]
            fence = None
        else:
            yield lineno, line, "code", fence[2]
    if fence is not None:
        yield fence[3], "", "unclosed", fence[2]


def shell_command_lines(block: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """The logical command lines of one fenced shell block: comments, blank lines and
    heredoc bodies dropped, backslash continuations joined, a `$ ` prompt removed."""
    out: list[tuple[int, str]] = []
    heredoc: str | None = None
    i = 0
    while i < len(block):
        lineno, raw = block[i]
        i += 1
        text = raw.strip()
        if heredoc is not None:
            if text == heredoc:
                heredoc = None
            continue
        if text.startswith("$ "):
            text = text[2:].strip()
        if not text or text.startswith("#") or text == "$":
            continue
        while text.endswith("\\") and i < len(block):
            text = text[:-1].rstrip() + " " + block[i][1].strip()
            i += 1
        m = HEREDOC_RE.search(text)
        if m:
            heredoc = m.group(2)
        out.append((lineno, text))
    return out


def split_simple_commands(line: str) -> list[tuple[str | None, list[str]]]:
    """Split one logical shell line into (separator before it, argv) for each simple
    command in it, on `|`, `&&`, `||`, `;` and `&` — so every command on the line is
    checked, not just the first."""
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        tokens = list(lex)
    except ValueError:  # an unbalanced quote: fall back to whitespace
        tokens = line.split()
    commands: list[tuple[str | None, list[str]]] = [(None, [])]
    for tok in tokens:
        is_separator = tok in SHELL_SEPARATORS or (
            tok and set(tok) <= set("();<>|&") and ("|" in tok or ";" in tok)
        )
        if is_separator:
            commands.append((tok, []))
        else:
            commands[-1][1].append(tok)
    return [(sep, argv) for sep, argv in commands if argv]


WALLET_MONEY_SUBCOMMANDS = frozenset({"send-transaction", "sign-typed-data", "sign-message"})
# `bind` counts: binding a wallet that holds money, or with --fund, files a card.
BEVO_WALLET_MONEY_SUBCOMMANDS = frozenset({"fund", "withdraw", "bridge-prl", "bridge-wprl", "bind"})


def is_money_command(argv: list[str]) -> bool:
    """acp trade, acp wallet send-transaction|sign-typed-data|sign-message, acp card,
    acp options open|buy|close|deposit|withdraw, bevo-send,
    bevo-wallet fund|withdraw|bridge-prl|bridge-wprl|bind, app-checkout checkpoint.

    A signature counts: an EIP-712 Permit, a payment authorization or a venue's
    withdrawal moves funds as surely as a transaction does."""
    first, args = argv[0], argv[1:]
    if first == "bevo-send":
        return True
    if first == "bevo-wallet":
        return bool(args) and args[0] in BEVO_WALLET_MONEY_SUBCOMMANDS
    if first == "app-checkout":
        return args[:1] == ["checkpoint"]
    if first == "acp":
        positionals = [a for a in args if not a.startswith("-")]
        group = positionals[0] if positionals else None
        sub = positionals[1] if len(positionals) > 1 else None
        return (
            group in ("trade", "card")
            or (group == "wallet" and sub in WALLET_MONEY_SUBCOMMANDS)
            or (group == "options" and sub in OPTIONS_MONEY_SUBCOMMANDS)
        )
    return False


def strip_shell_prefix(argv: list[str]) -> list[str]:
    """The program and its arguments: leading `VAR=value` assignments and compound-command
    words (`if`, `do`, `(` …) dropped. Empty for a bare assignment."""
    i = 0
    while i < len(argv) and (argv[i] in SHELL_PREFIX_WORDS or ASSIGNMENT_RE.match(argv[i])):
        i += 1
    return argv[i:]


def expand_substitutions(line: str) -> list[str]:
    """The line with each `$(…)`, backtick and `<(…)` replaced by a placeholder word, then
    the command inside each one — so a substituted command is checked like any other.
    Single-quoted text is literal in the shell and is left alone."""
    masked = SINGLE_QUOTED_RE.sub(lambda m: "'" + "_" * (len(m.group(0)) - 2) + "'", line)
    inner: list[str] = []
    while True:
        m = ARITHMETIC_RE.search(masked) or SUBSTITUTION_RE.search(masked)
        if m is None:
            return [line, *inner]
        if m.re is SUBSTITUTION_RE:
            group = next(g for g in (1, 2, 3) if m.group(g) is not None)
            inner.append(line[m.start(group):m.end(group)])
        line = line[:m.start()] + "_" + line[m.end():]
        masked = masked[:m.start()] + "_" + masked[m.end():]


def check_skill_command(argv: list[str], loc: str, issues: Issues) -> bool:
    """One simple command from a shell block. Any program may run; the container's own
    commands must be ones it has, called the way it accepts them. True when it may run."""
    first, args = argv[0], argv[1:]
    if first.startswith("bevo-") and first not in SKILL_COMMANDS:
        issues.error(
            "command-allowlist",
            f"{loc}: {first!r} is not a command the container has (its own: {', '.join(sorted(SKILL_COMMANDS))})",
        )
        return False
    if first == "acp":
        positionals = [a for a in args if not a.startswith("-")]
        if not positionals:
            issues.error(
                "command-allowlist",
                f"{loc}: a bare `acp` / `acp --help` — name the command group; a skill never sends the butler exploring the CLI",
            )
            return False
        group = positionals[0]
        sub = positionals[1] if len(positionals) > 1 else None
        if group in ACP_REFUSED_GROUPS:
            issues.error(
                "command-allowlist",
                f"{loc}: `acp {group}` is refused by the container's acp wrapper — it needs a signer the butler does not hold",
            )
            return False
        if group not in ACP_GROUPS:
            issues.error(
                "command-allowlist",
                f"{loc}: `acp {group}` is not an acp command group the container lets through (one of {', '.join(sorted(ACP_GROUPS))})",
            )
            return False
        if group == "agent" and sub is not None and sub not in ACP_AGENT_SUBCOMMANDS:
            issues.error(
                "command-allowlist",
                f"{loc}: `acp agent {sub}` is refused by the container's acp wrapper (allowed: {', '.join(sorted(ACP_AGENT_SUBCOMMANDS))})",
            )
            return False
        return True
    subs = SKILL_SUBCOMMANDS.get(first)
    if subs is not None:
        if not args:
            issues.error("command-allowlist", f"{loc}: `{first}` needs a subcommand (one of {', '.join(sorted(subs))})")
            return False
        if args[0] not in subs:
            issues.error(
                "command-allowlist",
                f"{loc}: `{first} {args[0]}` is not one of {first}'s subcommands ({', '.join(sorted(subs))})",
            )
            return False
    return True


def check_shell_block(block: list[tuple[int, str]], rel: str, issues: Issues) -> list[tuple[int, str, list[str], bool]]:
    """Every program one shell block runs, shell builtins left out: (lineno, line, argv,
    is_money). Commands inside a substitution count, so a money command cannot hide there."""
    found: list[tuple[int, str, list[str], bool]] = []
    for lineno, line in shell_command_lines(block):
        loc = f"{rel} line {lineno}"
        for part in expand_substitutions(line):
            for _, words in split_simple_commands(part):
                argv = strip_shell_prefix(words)
                if not argv or argv[0] in SHELL_BUILTINS:
                    continue
                if check_skill_command(argv, loc, issues):
                    found.append((lineno, line, argv, is_money_command(argv)))
    return found


def check_skill_body(body: str, body_line: int, money_moving: bool | None, issues: Issues) -> tuple[set[str], list[tuple[int, str]]]:
    """Sections, numbered steps and shell blocks of SKILL.md's body.

    Returns (commands used, money command lines). A money command must sit in a
    [FIXED] step of `## Procedure`: the step is the numbered line above the block, and
    any heading ends it."""
    if len(body) > MAX_SKILL_BODY_CHARS:
        issues.error("body", f"body is {len(body)} chars, must be <= {MAX_SKILL_BODY_CHARS}")

    sections: list[tuple[str, int]] = []
    section_lines: dict[str, list[str]] = {}
    current: str | None = None
    marker: str | None = None  # the current Procedure step's marker
    steps = 0
    block: list[tuple[int, str]] = []
    used: set[str] = set()
    money: list[tuple[int, str]] = []

    def close_block(lang: str) -> None:
        if lang not in SHELL_LANGS:
            return
        for lineno, line, argv, is_money in check_shell_block(block, "SKILL.md", issues):
            used.add(argv[0])
            if is_money:
                money.append((lineno, line))
                if current != PROCEDURE_SECTION or marker != "FIXED":
                    issues.error(
                        "steps",
                        f"SKILL.md line {lineno}: a money command must sit inside a [FIXED] step of "
                        f"`## {PROCEDURE_SECTION}`: {line[:80]!r}",
                    )

    for lineno, line, kind, lang in iter_markdown(body, body_line):
        if kind == "open":
            block = []
            continue
        if kind == "code":
            block.append((lineno, line))
            if current is not None:
                section_lines[current].append(line)
            continue
        if kind in ("close", "unclosed"):
            if kind == "unclosed":
                issues.error("body", f"SKILL.md line {lineno}: code fence is never closed — it swallows the rest of the file")
            close_block(lang)
            block = []
            continue
        heading = HEADING_RE.match(line)
        if heading:
            marker = None
            if len(heading.group(1)) == 2:
                current = re.sub(r"[ \t]+#+$", "", heading.group(2)).strip()
                sections.append((current, lineno))
                section_lines.setdefault(current, [])
            continue
        if current is not None:
            section_lines[current].append(line)
        if current == PROCEDURE_SECTION and STEP_RE.match(line):
            steps += 1
            m = STEP_MARKER_RE.search(line)
            if m:
                marker = m.group(1)
            else:
                marker = None
                issues.error("steps", f"SKILL.md line {lineno}: numbered step missing [FIXED]/[ADAPT] marker: {line.strip()[:80]!r}")

    titles = [title for title, _ in sections]
    for title, lineno in sections:
        if title in SKILL_SECTIONS:
            continue
        hint = RETIRED_SECTIONS.get(title.lower())
        if hint is None:
            near = next((s for s in SKILL_SECTIONS if s.lower() == title.lower()), None)
            hint = f"did you mean `## {near}`?" if near else "put extra material under a `###` subsection of one of the seven"
        issues.error("sections", f"SKILL.md line {lineno}: `## {title}` is not a skill section — {hint}")
    for title in SKILL_SECTIONS:
        count = titles.count(title)
        if count == 0:
            issues.error("sections", f"missing required section `## {title}`")
        elif count > 1:
            issues.error("sections", f"`## {title}` appears {count} times")
    present = [t for t in titles if t in SKILL_SECTIONS]
    ordered = [t for t in SKILL_SECTIONS if t in present]
    first_seen = list(dict.fromkeys(present))
    if first_seen != ordered:
        issues.error(
            "sections",
            f"sections out of order: expected {' > '.join(ordered)}, found {' > '.join(first_seen)}",
        )
    if PROCEDURE_SECTION in titles and steps == 0:
        issues.error("steps", f"`## {PROCEDURE_SECTION}` has no numbered steps (each one [FIXED] or [ADAPT])")
    if money_moving and IDEMPOTENCY_SECTION in section_lines:
        if "do not re-run" not in " ".join(" ".join(section_lines[IDEMPOTENCY_SECTION]).split()).lower():
            issues.error(
                "sections",
                f"`## {IDEMPOTENCY_SECTION}` of a moneyMoving skill must say 'do not re-run' — "
                "a retried money command can spend twice",
            )
    return used, money


def check_reference_commands(rel: str, text: str, issues: Issues) -> set[str]:
    """Shell blocks in a published reference file: the same allowlist, and no money
    command at all — those belong in a [FIXED] step of SKILL.md."""
    used: set[str] = set()
    block: list[tuple[int, str]] = []
    for lineno, line, kind, lang in iter_markdown(text):
        if kind == "open":
            block = []
        elif kind == "code":
            block.append((lineno, line))
        elif kind in ("close", "unclosed"):
            if kind == "unclosed":
                issues.error("body", f"{rel} line {lineno}: code fence is never closed")
            if lang in SHELL_LANGS:
                for n, cmd, argv, is_money in check_shell_block(block, rel, issues):
                    used.add(argv[0])
                    if is_money:
                        issues.error(
                            "steps",
                            f"{rel} line {n}: a money command belongs in a [FIXED] step of SKILL.md's "
                            f"`## {PROCEDURE_SECTION}`, not in a reference: {cmd[:80]!r}",
                        )
            block = []
    return used


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def lint_skill_text(
    rel: str, text: str, issues: Issues, prose_skip_lines: frozenset[int] = frozenset()
) -> None:
    """The injection and safety lints over one published file. `prose_skip_lines`
    (1-based) are left out of the override-phrase and retired-runtime lints — the
    metadata line, whose keys have their own errors."""
    lint_skill_safety(rel, text, issues)
    # Split as parse_skill_md does ("\n" only), so a skipped line number means the same line.
    prose = "\n".join(
        "" if n in prose_skip_lines else line for n, line in enumerate(text.split("\n"), start=1)
    )
    lint_skill_prose(prose, issues, lambda idx: f"{rel} line {_line_of(prose, idx)}")


def lint_skill_safety(rel: str, text: str, issues: Issues) -> None:
    """Secrets, invisible characters, raw addresses and scaffold placeholders. URLs are not
    linted in a skill — a maintainer reads every skill PR."""
    for pat in SECRET_PATTERNS:
        m = pat.search(text)
        if m:
            issues.error("secrets-lint", f"{rel} line {_line_of(text, m.start())}: looks like a credential: {m.group(0)[:12]}...")
    for ch, what in INVISIBLE_CHARS.items():
        idx = text.find(ch)
        if idx != -1:
            issues.error(
                "invisible-char-lint",
                f"{rel} line {_line_of(text, idx)}: contains {what} — it can hide a code-fence break "
                "or reorder what a reviewer reads; remove it",
            )
    m = RAW_ADDRESS_RE.search(text)
    if m:
        issues.error(
            "address-lint",
            f"{rel} line {_line_of(text, m.start())}: raw address {m.group(0)[:10]}… — an address "
            "comes from the owner or a read, never from a skill's text",
        )
    m = PLACEHOLDER_RE.search(text)
    if m:
        issues.error("scaffold", f"{rel} line {_line_of(text, m.start())}: unresolved {m.group(1)} placeholder")


def lint_skill_prose(prose: str, issues: Issues, where) -> None:
    """Override phrasing and mentions of the retired runtime. `where(index)` names
    the location of a hit for the message."""
    low = prose.lower()
    for phrase in OVERRIDE_PHRASES:
        idx = low.find(phrase.lower())
        if idx != -1:
            issues.error("override-phrase-lint", f"{where(idx)}: contains forbidden phrase {phrase!r}")
    for term, why in RETIRED_RUNTIME_TERMS.items():
        idx = low.find(term)
        if idx != -1:
            issues.error(
                "retired-runtime-lint",
                f"{where(idx)}: mentions {prose[idx:idx + len(term)]!r} — {why}",
            )


def validate_skill(
    skill_dir: Path, reserved: set[str], json_mode: bool, standalone: bool = False,
    install_check: bool = False,
) -> tuple[bool, dict]:
    """Validate one skill repository. `standalone=True` takes the name from the
    frontmatter; otherwise the directory is a checkout named after its skills.json
    entry and the frontmatter name must equal it."""
    issues = Issues()
    skill_md = skill_dir / "SKILL.md"
    check_skill_layout(skill_dir, issues)
    if not skill_md.is_file():
        return False, {"skill": skill_dir.name, "kind": "skill", "errors": issues.errors, "warnings": issues.warnings}

    text = skill_md.read_text(encoding="utf-8", errors="replace")
    fm = parse_skill_md(text, issues)
    if fm is None:
        return False, {"skill": skill_dir.name, "kind": "skill", "errors": issues.errors, "warnings": issues.warnings}

    for key in SKILL_FRONTMATTER_KEYS:
        if key not in fm["_keys"]:
            issues.error(key, "required field missing")
    name = fm["name"]
    if isinstance(name, str):
        check_skill_name(name, skill_dir, standalone, reserved, issues)
    version = fm["version"]
    if isinstance(version, str) and not SEMVER_RE.match(version):
        issues.error("version", f"must be semver X.Y.Z, got {version!r}")
    description = fm["description"]
    if isinstance(description, str):
        if not description.strip():
            issues.error("description", "must not be empty")
        elif len(description) > MAX_SKILL_DESCRIPTION:
            issues.error("description", f"must be <= {MAX_SKILL_DESCRIPTION} chars, got {len(description)}")
        elif re.search(r"[\x00-\x1f\x7f]", description):
            issues.error("description", "must be one line of text — no control characters")

    butler = (
        check_skill_metadata(fm["metadata"], issues, name if isinstance(name, str) else None)
        if fm["metadata"] is not None else None
    )
    money_moving = butler.get("moneyMoving") if butler else None
    keywords = butler.get("keywords") if butler else []

    used, money = check_skill_body(fm["_body"], fm["_body_line"], money_moving, issues)
    skip = frozenset({fm["_metadata_line"]}) if fm["_metadata_line"] else frozenset()
    lint_skill_text("SKILL.md", text, issues, skip)
    if keywords:
        lint_skill_prose("\n".join(keywords), issues, lambda idx: "metadata.butler.keywords")

    published = skill_published_files(skill_dir)
    if butler and "venue" in butler:
        check_skill_venue(
            butler["venue"], butler["requires"]["bins"], issues, money_moving, published
        )
        check_money_in_transit(skill_dir, standalone, issues)
        check_venue_close_out(butler, skill_dir, published, issues)
        check_venue_moves(skill_dir, published, issues)
    if butler and "portfolio" in butler:
        check_skill_portfolio(butler["portfolio"], skill_dir, fm["_body"], issues, published)
        pf = butler["portfolio"]
        pname = pf.get("name") if isinstance(pf, dict) else None
        if isinstance(pname, str):
            for rel in published:
                if rel.startswith("scripts/"):
                    check_script_trade_venue(skill_dir, rel, pname, issues)
    if butler and "templates" in butler:
        check_skill_templates(butler["templates"], skill_dir, reserved, issues)
    if butler and "copy" in butler:
        check_skill_copy(
            butler["copy"], skill_dir, butler, issues, published,
            name if isinstance(name, str) else None,
        )
    check_trade_purpose_text("SKILL.md", text, issues)
    named = set(SKILL_NAMED_PATH_RE.findall(text))
    for rel in published[1:]:
        if not rel.endswith(".md"):
            continue
        ref_text = (skill_dir / rel).read_text(encoding="utf-8", errors="replace")
        lint_skill_text(rel, ref_text, issues)
        check_trade_purpose_text(rel, ref_text, issues)
        used |= check_reference_commands(rel, ref_text, issues)
        named |= set(SKILL_NAMED_PATH_RE.findall(ref_text))
    for rel in published[1:]:
        if rel.startswith("scripts/") and rel not in named:
            issues.warn(
                "layout",
                f"{rel} is named in neither SKILL.md nor a reference — a butler installing "
                "from a link never fetches it, and the model has no way to know it is there",
            )

    if money and money_moving is False:
        lineno, line = money[0]
        issues.error(
            "metadata.butler.moneyMoving",
            f"is false, but SKILL.md line {lineno} runs a money command ({line[:60]!r}) — declare moneyMoving: true",
        )
    if butler is not None:
        declared = set(butler["requires"]["bins"])
        for cmd in sorted(used - declared):
            issues.error(
                "metadata.butler.requires.bins",
                f"{cmd!r} runs in a shell block but is not declared — add it to requires.bins",
            )

    check_skill_changelog(skill_dir, version if isinstance(version, str) else None, issues)

    install_stats = check_node_install(skill_dir, issues, json_mode) if install_check else None

    skill_name = name if isinstance(name, str) and name else skill_dir.name
    cost = prompt_cost(skill_name, description if isinstance(description, str) else "", f"skills/{skill_name}/SKILL.md")
    if not json_mode:
        print(f"  prompt cost (~97 + name + description + path): {cost} chars")

    return issues.ok, {
        "skill": skill_name if standalone else skill_dir.name,
        "kind": "skill",
        "errors": issues.errors,
        "warnings": issues.warnings,
        "promptCost": cost,
        **(install_stats or {}),
    }


# --- orchestration -----------------------------------------------------------------------


def check_name_matches_dir(rid: str | None, template_dir: Path, issues: Issues) -> None:
    """Registry mode only: the checkout is named after the templates.json
    entry, so the directory name is the ref a duty installs (<id>@<version>)
    and must equal recipe.json's id."""
    if rid and rid != template_dir.name:
        issues.error("id", f"recipe.json id {rid!r} must equal directory name {template_dir.name!r}")


def prompt_cost(name: str, description: str, path: str) -> int:
    # Kept from the prior format: a rough per-template prompt-budget estimate.
    return 97 + len(name) + len(description) + len(path)


def validate_template(
    template_dir: Path, reserved: set[str], json_mode: bool, standalone: bool = False, skill_template: bool = False
) -> tuple[bool, dict]:
    issues = Issues()
    recipe_path = template_dir / "recipe.json"
    if not recipe_path.is_file():
        issues.error("layout", "missing required file: recipe.json")
        check_layout(template_dir, issues)
        return False, {"template": template_dir.name, "errors": issues.errors, "warnings": issues.warnings}

    try:
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        issues.error("recipe.json", f"must be valid JSON: {e}")
        return False, {"template": template_dir.name, "errors": issues.errors, "warnings": issues.warnings}

    if not isinstance(recipe, dict):
        issues.error("recipe.json", "must be a JSON object")
        return False, {"template": template_dir.name, "errors": issues.errors, "warnings": issues.warnings}

    expected_id = None if standalone else template_dir.name
    check_layout(template_dir, issues)
    check_recipe_json(recipe, expected_id, issues, skill_template)

    rid = recipe.get("id") if isinstance(recipe.get("id"), str) else None
    template_name = rid or template_dir.name

    if not standalone:
        check_name_matches_dir(rid, template_dir, issues)
    if rid:
        check_reserved(rid, reserved, issues)

    check_readme(template_dir, issues)
    check_duty_py(template_dir, recipe, issues)
    check_status(template_dir, recipe, standalone, issues)
    check_notes(template_dir, recipe, issues)

    full_text = ""
    for name in REQUIRED_FILES:
        p = template_dir / name
        if p.is_file():
            full_text += p.read_text(encoding="utf-8", errors="replace") + "\n"
    check_secrets_and_urls(full_text, issues, platform_sites(template_dir))

    cost = prompt_cost(template_name, recipe.get("description", "") or "", f"templates/{template_name}/recipe.json")
    if not json_mode:
        print(f"  prompt cost (~97 + name + description + path): {cost} chars")

    return issues.ok, {
        "template": template_name if standalone else template_dir.name,
        "errors": issues.errors,
        "warnings": issues.warnings,
        "promptCost": cost,
    }


def load_registry(path: Path | None = None) -> list[dict]:
    """The `templates` list of templates.json: one {name, repo, ref} entry per template."""
    path = REGISTRY_PATH if path is None else path
    if not path.exists():
        raise SystemExit(f"{path} not found — --all only works in a checkout of the registry")
    rows = json.loads(path.read_text()).get("templates")
    # Empty is allowed, missing is not: an empty list is a legitimate registry (day one, or every template yanked); a MISSING key is a malformed file.
    if not isinstance(rows, list):
        raise SystemExit(f"{path} has no `templates` list")
    return rows


def clone_registry_templates(work_dir: Path) -> list[Path]:
    """Clone every templates.json entry at its ref into `work_dir`, one
    directory per template named after the registry entry, and return those
    directories. Nothing is checked out in this repo, so `--all` fetches what
    it validates."""
    return _clone_entries(load_registry(), work_dir)


def load_skills_registry(path: Path | None = None) -> list[dict]:
    """The `skills` list of skills.json: one {name, repo, ref} entry per skill."""
    path = SKILLS_REGISTRY_PATH if path is None else path
    if not path.exists():
        raise SystemExit(f"{path} not found — --all only works in a checkout of the registry")
    rows = json.loads(path.read_text()).get("skills")
    # Empty is allowed, missing is not — the same rule as templates.json.
    if not isinstance(rows, list):
        raise SystemExit(f"{path} has no `skills` list")
    return rows


def clone_registry_skills(work_dir: Path) -> list[Path]:
    """Clone every skills.json entry at its ref into `work_dir`, one directory per
    skill named after its entry — the name the frontmatter must then equal."""
    return _clone_entries(load_skills_registry(), work_dir)


# --- requires.skills across the listing ----------------------------------------------------
#
# The butler's hub installs a skill's required skills before the skill itself, refuses to
# remove a skill another installed skill requires, and takes a de-listed required skill's
# dependents with it. So every requirement must be something the index serves, and the
# requirements must leave an order to install in. A single checkout cannot answer either;
# --all asks it of the listing, and build_index.py of what one build publishes.


def _requirement_cycle(start: str, graph: dict[str, list[str]]) -> list[str] | None:
    """The shortest requires.skills path from `start` back to itself, or None."""
    parent: dict[str, str | None] = {start: None}
    frontier = deque([start])
    while frontier:
        node = frontier.popleft()
        for nxt in graph.get(node, ()):
            if nxt == node or nxt not in graph:
                continue  # a self-requirement is refused per skill; a missing one on its own
            if nxt == start:
                path = [node]
                while parent[path[-1]] is not None:
                    path.append(parent[path[-1]])
                return [*reversed(path), start]
            if nxt not in parent:
                parent[nxt] = node
                frontier.append(nxt)
    return None


def skill_dependency_errors(graph: dict[str, list[str]], listed: set[str] | None = None) -> list[tuple[str, str]]:
    """The listing-wide requires.skills rules, over skills published together.

    `graph` maps each skill to the skills it requires; `listed` is every name
    skills.json lists (by default the graph's own). Returns (skill, message) pairs,
    by skill: a required skill must be in the graph — a butler installs it first, so
    one the index does not serve can never install (a name that is listed but not in
    the graph is one this build does not publish: its current version is yanked) —
    and no requirements may form a cycle, which leaves no order to install in."""
    listed = set(graph) if listed is None else listed
    problems: list[tuple[str, str]] = []
    for name in sorted(graph):
        for req in graph[name]:
            if req == name or req in graph:
                continue
            if req in listed:
                problems.append((name, (
                    f"{req!r} is listed in skills.json but this build does not publish it (its current "
                    f"version is yanked) — a butler installs a required skill first; publish a version of "
                    f"{req!r} that is not yanked, or drop it from requires.skills"
                )))
            else:
                problems.append((name, (
                    f"{req!r} is not listed in skills.json — a butler installs a required skill first; "
                    f"list {req!r} too, or drop it from requires.skills"
                )))
        cycle = _requirement_cycle(name, graph)
        if cycle:
            problems.append((name, f"forms a cycle ({' → '.join(cycle)}) — there is no order to install them in"))
    return problems


def read_required_skills(skill_dir: Path) -> list[str]:
    """requires.skills of the SKILL.md in `skill_dir`, as required_skills() reads it;
    [] when there is no SKILL.md or its metadata does not parse (validate_skill says why)."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return []
    fm = parse_skill_md(skill_md.read_text(encoding="utf-8", errors="replace"), Issues())
    metadata = fm.get("metadata") if fm else None
    return required_skills(metadata.get("butler")) if isinstance(metadata, dict) else []


def check_listed_skill_dependencies(skill_dirs: list[Path]) -> dict[str, list[str]]:
    """--all: hold the listed skills to each other (skill_dependency_errors). Each
    checkout is named after its skills.json entry, so the directory names ARE the
    listing. Returns {name: ["metadata.butler.requires.skills: ...", ...]}."""
    graph = {d.name: read_required_skills(d) for d in skill_dirs}
    out: dict[str, list[str]] = {}
    for name, msg in skill_dependency_errors(graph):
        out.setdefault(name, []).append(f"metadata.butler.requires.skills: {msg}")
    return out


def _clone_entries(rows: list[dict], work_dir: Path) -> list[Path]:
    """One directory per entry, named after it.

    Monorepo entries (no `repo`, only `path`) resolve directly against REPO_ROOT
    without cloning. External entries (with `repo`) shallow-clone into `work_dir`
    (under `.repos/` when `path` is also set)."""
    dirs: list[Path] = []
    repo_root = REPO_ROOT.resolve()
    for entry in rows:
        name = entry["name"]
        sub = entry.get("path")
        repo = entry.get("repo")
        if not repo:
            if not sub:
                raise SystemExit(f"{name}: registry entry has neither `path` nor `repo`")
            dest = (REPO_ROOT / sub).resolve()
            if dest.name != name or not dest.is_relative_to(repo_root) or not dest.is_dir():
                raise SystemExit(f"{name}: local path {sub!r} must be a folder in this repo named {name!r}")
            dirs.append(dest)
            continue
        ref = entry.get("ref") or "main"
        checkout = work_dir / ".repos" / name if sub else work_dir / name
        try:
            subprocess.run(
                ["git", "clone", "--quiet", "--depth", "1", "--branch", ref, repo, str(checkout)],
                capture_output=True, text=True, check=True, timeout=300,
            )
        except subprocess.CalledProcessError as e:
            raise SystemExit(f"cannot clone {repo} at {ref!r}: {e.stderr.strip() or e}")
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SystemExit(f"cannot clone {repo} at {ref!r}: {e}")
        dest = checkout / sub if sub else checkout
        if sub and (dest.name != name or not dest.resolve().is_relative_to(checkout.resolve())
                    or not dest.is_dir()):
            raise SystemExit(f"{repo} at {ref!r}: path {sub!r} must be a folder in the repo named {name!r}")
        dirs.append(dest)
    return sorted(dirs, key=lambda d: d.name)


def load_reserved() -> set[str]:
    """schema/reserved-names.json when this file runs from a registry checkout,
    otherwise (the standalone copy) the embedded mirror."""
    if RESERVED_PATH.exists():
        data = json.loads(RESERVED_PATH.read_text())
        return set(data.get("reserved", []))
    return set(RESERVED_NAMES_BUILTIN)


def detect_kind(path: Path) -> str:
    """"skill" (SKILL.md, no recipe.json), "template" (anything else — a directory
    with neither file gets the template checks, which report recipe.json missing),
    or "both", which is refused."""
    has_skill = (path / "SKILL.md").is_file()
    has_recipe = (path / "recipe.json").is_file()
    if has_skill and has_recipe:
        return "both"
    return "skill" if has_skill else "template"


def validate_path(
    path: Path, reserved: set[str], json_mode: bool,
    standalone: bool = False, expected_kind: str | None = None, install_check: bool = False,
) -> tuple[bool, dict]:
    """Validate one repository as whichever kind it is. `expected_kind` is the listing
    it came from under --all: a templates.json entry must be a template, a skills.json
    entry a skill."""
    kind = detect_kind(path)
    if kind == "both":
        issues = Issues()
        issues.error(
            "layout",
            "holds both SKILL.md and recipe.json — a repository is one kind: a skill (SKILL.md) "
            "or a duty template (recipe.json)",
        )
        return False, {"path": path.name, "kind": "unknown", "errors": issues.errors, "warnings": issues.warnings}
    if expected_kind is not None and kind != expected_kind:
        issues = Issues()
        if expected_kind == "skill":
            issues.error(
                "layout",
                "listed in skills.json but has no SKILL.md at its root"
                + (" — it holds recipe.json, so it belongs in templates.json" if (path / "recipe.json").is_file() else ""),
            )
            return False, {"skill": path.name, "kind": "skill", "errors": issues.errors, "warnings": issues.warnings}
        issues.error(
            "layout",
            "listed in templates.json but holds SKILL.md and no recipe.json — a skill belongs in skills.json",
        )
        return False, {"template": path.name, "errors": issues.errors, "warnings": issues.warnings}
    if kind == "skill":
        return validate_skill(path, reserved, json_mode, standalone=standalone, install_check=install_check)
    return validate_template(path, reserved, json_mode, standalone=standalone)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate butler-skills repositories: skills (SKILL.md) and duty templates (recipe.json)."
    )
    parser.add_argument(
        "paths", nargs="*", metavar="dir",
        help="skill or template directories (registry mode) or any skill/template repository (--standalone)",
    )
    parser.add_argument("--all", action="store_true", help="clone and validate every entry in templates.json and skills.json")
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="treat each path as a repository checkout: the name comes from recipe.json / SKILL.md, not the directory",
    )
    parser.add_argument(
        "--install-check",
        action="store_true",
        help="for each Node skill, run npm ci --omit=dev --ignore-scripts on its manifest pair "
        f"and fail above {MAX_NODE_MODULES_BYTES // (1024 * 1024)} MB of node_modules "
        f"(override: {NODE_MODULES_LIMIT_ENV}); needs npm on PATH",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON output")
    parser.add_argument(
        "--portfolio-output",
        metavar="file",
        help="validate a captured portfolio script stdout (one JSON envelope) against portfolio/v1",
    )
    parser.add_argument(
        "--withdraw-output",
        metavar="file",
        help="validate a captured venue withdraw stdout (one JSON object) against the withdraw answer",
    )
    args = parser.parse_args()

    if args.all and args.standalone:
        parser.error("--all is registry mode; it cannot be combined with --standalone")

    captured_checks = [
        (key, label, path, check)
        for key, label, path, check in (
            ("portfolioOutput", "portfolio output", args.portfolio_output, check_portfolio_output),
            ("withdrawOutput", "withdraw output", args.withdraw_output, check_withdraw_output),
        )
        if path
    ]
    captured_errors: dict[str, list[str]] = {}
    for key, label, path, check in captured_checks:
        try:
            captured = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            errs = [f"{path}: not readable JSON: {e}"]
        else:
            errs = check(captured)
        captured_errors[key] = errs
        if not args.json:
            print(f"validating {label} {path} ...")
            for e in errs:
                print(f"  ERROR {e}")
            if not errs:
                print("  OK")
    captured_ok = not any(captured_errors.values())
    if captured_checks and not args.paths and not args.all:
        if args.json:
            print(json.dumps(
                {"ok": captured_ok, **{k: {"errors": v} for k, v in captured_errors.items()}}, indent=2,
            ))
        return 0 if captured_ok else 1

    reserved = load_reserved()

    results = []
    all_ok = captured_ok
    with ExitStack() as stack:
        targets: list[tuple[Path, str | None]] = []
        # --all only: requires.skills problems across the listing, by skill name.
        dependency_errors: dict[str, list[str]] = {}
        if args.all:
            work_dir = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="butler-skills-validate-")))
            (work_dir / "templates").mkdir()
            (work_dir / "skills").mkdir()
            template_dirs = clone_registry_templates(work_dir / "templates")
            skill_dirs = clone_registry_skills(work_dir / "skills")
            owners = skill_template_owners(skill_dirs)
            for d in template_dirs:
                if d.name in owners:
                    if not args.json:
                        print(f"SKIP  {d.name}: the skill {owners[d.name]} ships its own copy, which the index publishes")
                    continue
                targets.append((d, "template"))
            targets.extend((d, "skill") for d in skill_dirs)
            dependency_errors = check_listed_skill_dependencies(skill_dirs)
            for name, msgs in portfolio_site_errors({d.name: read_portfolio_site(d) for d in skill_dirs}).items():
                dependency_errors.setdefault(name, []).extend(msgs)
            for name, msgs in venue_id_errors({d.name: read_venue_id(d) for d in skill_dirs}).items():
                dependency_errors.setdefault(name, []).extend(msgs)
        for s in args.paths:
            targets.append((Path(s).resolve(), None))

        if not targets:
            # `--all` over an empty registry is a pass, not a usage error: the
            # registry is allowed to list nothing (day one, or every entry
            # yanked), and CI runs this on every PR. Without the distinction a
            # deliberately empty listing fails the gate that exists to check
            # what it lists.
            if args.all:
                print("registry lists no templates and no skills — nothing to validate")
                return 0
            parser.error("no directories given; pass a path, --standalone <dir>, or --all")

        for t, expected_kind in targets:
            if not args.json:
                print(f"validating {t.relative_to(REPO_ROOT) if t.is_relative_to(REPO_ROOT) else t.name} ...")
            ok, result = validate_path(
                t, reserved, args.json, standalone=args.standalone, expected_kind=expected_kind,
                install_check=args.install_check,
            )
            if expected_kind == "skill" and dependency_errors.get(t.name):
                result["errors"].extend(dependency_errors[t.name])
                ok = False
            all_ok = all_ok and ok
            results.append(result)
            if not args.json:
                for e in result["errors"]:
                    print(f"  ERROR {e}")
                for w in result["warnings"]:
                    print(f"  WARN  {w}")
                if ok:
                    print("  OK")

    if args.json:
        out = {"ok": all_ok, "results": results}
        for key, errs in captured_errors.items():
            out[key] = {"errors": errs}
        print(json.dumps(out, indent=2))

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
