#!/usr/bin/env python3
"""check_registry.py — templates.json and skills.json are the registry; check them.

This repository is a self-contained monorepo: every duty template lives under
`templates/<name>/` (or `skills/<skill>/templates/<name>/`) and every skill
lives under `skills/<name>/`. This checks the LISTINGS and local directory
boundaries:

  (a) every entry has a valid name — a template id in templates.json, a
      Mastra skill name in skills.json — unique across BOTH files, so one name
      never means two things
  (b) `path` is a plain relative path inside this repository (no "..", no
      leading "/", no hidden segments) ending in the entry's own name,
      pointing to an existing directory holding `recipe.json` (templates.json)
      or `SKILL.md` (skills.json)
  (c) each file is sorted by name and contains no unexpected keys
  (d) `forceUpdate` (when present) is `true` and allowed in templates.json only
  (e) i18n/descriptions.json, the entries' descriptions in the app's other
      languages, is well formed (build_index.description_i18n_errors) and names
      only listed entries — an ERROR. A listed entry it does not translate into
      every language is a WARN, not an error.

`--offline` is accepted for backwards compatibility (all checks are local).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = REPO_ROOT / "templates.json"
SKILLS_REGISTRY_PATH = REPO_ROOT / "skills.json"
DESCRIPTION_I18N_PATH = REPO_ROOT / "i18n" / "descriptions.json"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
# Mastra's skill-name rule: lowercase, digits, single hyphens, none leading or trailing.
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_SKILL_NAME = 64
# One folder name inside the repo: no "." or "..", nothing hidden.
PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")
MAX_PATH = 200


def fail(msg: str) -> None:
    print(f"ERROR {msg}")


def valid_template_name(name) -> bool:
    return bool(NAME_RE.match(str(name or "")))


def valid_entry_path(path, name) -> bool:
    """An entry's folder inside the monorepo: plain relative segments, ending in the
    entry's own name, so the folder validated is still named after the entry."""
    if not isinstance(path, str) or not path:
        return False
    parts = path.split("/")
    return len(path) <= MAX_PATH and all(PATH_SEGMENT_RE.match(p) for p in parts) and parts[-1] == name


# Alias preserved for callers/tests importing the older name.
valid_template_path = valid_entry_path


def valid_skill_name(name) -> bool:
    return bool(SKILL_NAME_RE.match(str(name or ""))) and len(str(name)) <= MAX_SKILL_NAME


def check_listing(
    path: Path,
    key: str,
    noun: str,
    name_ok,
    owners: dict[str, str],
    required_file: str,
    allow_force_update: bool = False,
) -> int:
    """Check one listing file; returns the number of problems. `owners` maps every
    name seen so far to the file that listed it, across both files."""
    if not path.exists():
        fail(f"{path.name} not found")
        return 1
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rows = data.get(key)
    if not isinstance(rows, list):
        fail(f"{path.name} has no `{key}` list")
        return 1

    allowed_keys = {"name", "path"} | ({"forceUpdate"} if allow_force_update else set())
    repo_root = REPO_ROOT.resolve()
    problems = 0
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            fail(f"{path.name}: entry must be an object, got {type(row).__name__}")
            problems += 1
            continue
        name = row.get("name")
        if not name_ok(name):
            fail(f"{name!r} is not a valid {noun}")
            problems += 1
            continue
        if name in seen:
            fail(f"{name}: listed twice")
            problems += 1
            continue
        seen.add(name)
        if name in owners:
            fail(f"{name}: listed in both {owners[name]} and {path.name} — one name, one kind")
            problems += 1
            continue
        owners[name] = path.name

        extra_keys = set(row) - allowed_keys
        if extra_keys:
            if "repo" in extra_keys:
                fail(f"{name}: external `repo` links are no longer used — move the entry into this monorepo and set `path`")
            elif "forceUpdate" in extra_keys:
                fail(f"{name}: `forceUpdate` is for templates.json only")
            else:
                fail(f"{name}: unexpected key(s) {sorted(extra_keys)}")
            problems += 1
            continue

        sub = row.get("path")
        if not valid_entry_path(sub, name):
            expected_prefix = "templates" if allow_force_update else "skills"
            fail(
                f"{name}: path must be a relative folder in this repo ending in {name!r} "
                f"({expected_prefix}/{name}), got {sub!r}"
            )
            problems += 1
            continue

        force = row.get("forceUpdate")
        if force is not None and force is not True:
            fail(f"{name}: forceUpdate must be true, got {force!r}")
            problems += 1
            continue

        target = (REPO_ROOT / sub).resolve()
        if not target.is_relative_to(repo_root) or not target.is_dir():
            fail(f"{name}: directory {sub!r} does not exist in this repository")
            problems += 1
            continue
        if not (target / required_file).is_file():
            fail(f"{name}: {sub!r} has no {required_file}")
            problems += 1
            continue

        print(f"OK    {name} = {sub}")

    if sorted(seen) != [r.get("name") for r in rows if isinstance(r, dict)]:
        fail(f"{path.name} is not sorted by name")
        problems += 1
    return problems


def _build_index():
    """scripts/build_index.py, loaded by path: the build is what reads the
    translations, so its shape check is the one this runs."""
    spec = importlib.util.spec_from_file_location(
        "butler_skills_build_index", Path(__file__).resolve().parent / "build_index.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def check_description_i18n(path: Path, owners: dict[str, str]) -> int:
    """Check the translated descriptions against both listings (`owners`: every
    listed name and the file listing it); returns the number of problems. A missing
    file is no translations, so every listed entry warns."""
    build_index = _build_index()
    label = build_index.DESCRIPTION_I18N_FILE
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            fail(f"{label}: not valid JSON ({exc})")
            return 1
    problems = 0
    for error in build_index.description_i18n_errors(data):
        fail(f"{label}: {error}")
        problems += 1
    if not isinstance(data, dict):
        return problems
    for name in data:
        if name not in owners:
            fail(
                f"{label}: {name!r} is not listed in templates.json or skills.json — "
                "translate a listed entry, and drop an entry's translations when it is de-listed"
            )
            problems += 1
    for name, listing in owners.items():
        texts = data.get(name)
        missing = [
            lang
            for lang in build_index.DESCRIPTION_LANGUAGES
            if not (isinstance(texts, dict) and lang in texts)
        ]
        if missing:
            print(
                f"WARN  {name} ({listing}): no {'/'.join(missing)} description in {label} — "
                "the app shows the English there"
            )
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="Check templates.json and skills.json")
    ap.add_argument(
        "--offline",
        action="store_true",
        help="accepted for compatibility (monorepo checks are always local)",
    )
    ap.parse_args()

    owners: dict[str, str] = {}
    problems = check_listing(
        REGISTRY_PATH,
        "templates",
        "template id",
        valid_template_name,
        owners,
        required_file="recipe.json",
        allow_force_update=True,
    )
    problems += check_listing(
        SKILLS_REGISTRY_PATH,
        "skills",
        "skill name",
        valid_skill_name,
        owners,
        required_file="SKILL.md",
        allow_force_update=False,
    )
    problems += check_description_i18n(DESCRIPTION_I18N_PATH, owners)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
