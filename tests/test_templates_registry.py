"""test_templates_registry.py — templates.json and skills.json list the local
folders in this monorepo. Verify shape, uniqueness, sorting, and that every
listed path exists on disk with its required entry file."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = REPO_ROOT / "templates.json"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")


def _load_build_index_module():
    spec = importlib.util.spec_from_file_location(
        "butler_skills_build_index", REPO_ROOT / "scripts" / "build_index.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


build_index = _load_build_index_module()


def raw_templates() -> list[dict]:
    return json.loads(REGISTRY_PATH.read_text())["templates"]


def test_registry_exists_and_is_well_formed():
    assert REGISTRY_PATH.exists(), "templates.json is the registry — it must exist"
    assert isinstance(raw_templates(), list), "templates.json has no `templates` list"


def test_every_entry_is_a_name_and_local_monorepo_path():
    for row in raw_templates():
        assert set(row) <= {"name", "path", "forceUpdate"}, f"{row}: unexpected key"
        name, rel = row.get("name"), row.get("path")
        assert NAME_RE.match(str(name)), f"{name!r} is not a valid template id"
        assert isinstance(rel, str) and rel, f"{name}: missing local path"
        parts = rel.split("/")
        assert all(PATH_SEGMENT_RE.match(p) for p in parts), f"{name}: invalid path {rel!r}"
        assert parts[-1] == name, f"{name}: path {rel!r} must end in its name"
        assert (REPO_ROOT / rel / "recipe.json").is_file(), f"{name}: {rel}/recipe.json missing"


def test_names_are_unique_and_sorted():
    names = [row["name"] for row in raw_templates()]
    assert len(set(names)) == len(names), f"duplicate template id in templates.json: {names}"
    assert names == sorted(names), f"templates.json is not sorted by name: {names}"


def test_load_registry_agrees_with_the_file():
    assert build_index.load_registry() == raw_templates()


def test_skills_listing_is_well_formed():
    path = REPO_ROOT / "skills.json"
    rows = json.loads(path.read_text())["skills"]
    assert isinstance(rows, list)
    assert build_index.load_skills_registry() == rows
    names = [row["name"] for row in rows]
    assert names == sorted(set(names))
    assert not set(names) & {row["name"] for row in raw_templates()}
    for row in rows:
        assert set(row) <= {"name", "path"}
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", row["name"]) and len(row["name"]) <= 64
        rel = row["path"]
        assert rel == f"skills/{row['name']}", f"{row['name']}: expected skills/{row['name']}, got {rel!r}"
        assert (REPO_ROOT / rel / "SKILL.md").is_file(), f"{row['name']}: {rel}/SKILL.md missing"


def test_no_submodule_machinery_remains():
    assert not (REPO_ROOT / ".gitmodules").exists(), ".gitmodules must not exist in the monorepo"
