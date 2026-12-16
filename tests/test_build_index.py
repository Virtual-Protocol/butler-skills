"""test_build_index.py — pytest coverage for scripts/build_index.py.

Templates and skills are not checked out in this repo: each build reads
templates.json and skills.json, clones every entry at its ref into a throwaway
directory and indexes that. So the fixtures here are synthetic — a git repo
built in tmp_path standing in for one of those clones — which keeps the suite
offline and fast while still exercising the real thing: recipe.json parsing,
the per-file sha256 that lets a container verify what it fetched, the `source`
block (repo and ref from the registry entry, commit resolved from the
checkout), the yanked tombstones, the `supersedes` -> `aliases` flattening,
and for skills: validation that aborts the build, cross-build immutability
against the live index, and the `skills[]` rows and tombstones.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_build_index_module():
    spec = importlib.util.spec_from_file_location("butler_skills_build_index", REPO_ROOT / "scripts" / "build_index.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


build_index = _load_build_index_module()

RECIPE_JSON = json.dumps({
    "id": "dca",
    "version": 2,
    "description": "Buy a fixed dollar amount of one token on a schedule.",
    "keywords": ["dca", "schedule"],
    "triggers": ["timer"],
    "supersedes": ["dca@1"],
    "keys": ["buy:<duty>:slot:<slot>"],
    "params": {"type": "object", "properties": {"TOKEN": {"type": "string"}}},
})

ENTRY = {"name": "dca", "repo": "https://github.com/Virtual-Protocol/butler-skill-dca", "ref": "main"}

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True, env=GIT_ENV).stdout


def make_checkout(tmp_path: Path, recipe_json: str = RECIPE_JSON, extra: dict[str, str] | None = None) -> Path:
    """A template checkout of the shape build_index gets back from
    clone_template(): a real git repo, so the commit in the source block has
    something to resolve against."""
    d = tmp_path / "checkout"
    d.mkdir()
    (d / "recipe.json").write_text(recipe_json)
    (d / "duty.py").write_text("import bevo\nbevo.log('x')\n")
    (d / "README.md").write_text("# dca\n")
    for name, text in (extra or {}).items():
        (d / name).write_text(text)
    git("init", "-q", "-b", "main", cwd=d)
    git("add", "-A", cwd=d)
    git("commit", "-q", "-m", "init", cwd=d)
    return d


def head(d: Path) -> str:
    return git("rev-parse", "HEAD", cwd=d).strip()


def test_collect_template_reads_recipe_json(tmp_path):
    d = make_checkout(tmp_path)
    entry = build_index.collect_template(d, ENTRY)
    assert entry["name"] == "dca"
    assert entry["version"] == 2
    assert entry["description"] == "Buy a fixed dollar amount of one token on a schedule."
    assert entry["keywords"] == ["dca", "schedule"]
    assert entry["triggers"] == ["timer"]
    assert entry["keys"] == ["buy:<duty>:slot:<slot>"]


def test_collect_template_hashes_every_published_file(tmp_path):
    d = make_checkout(tmp_path, extra={"NOTES.md": "not published\n"})
    entry = build_index.collect_template(d, ENTRY)
    assert {f["path"] for f in entry["files"]} == {"recipe.json", "duty.py", "README.md"}
    for f in entry["files"]:
        blob = (d / f["path"]).read_bytes()
        assert f["sha256"] == hashlib.sha256(blob).hexdigest()
        assert f["sha256"] == build_index.sha256_file(d / f["path"])
        assert f["bytes"] == len(blob) > 0


def test_source_block_pins_the_resolved_commit_and_short_repo(tmp_path):
    d = make_checkout(tmp_path)
    src = build_index.source_block(d, ENTRY)
    assert set(src) == {"repo", "ref", "commit"}
    assert src["repo"] == "Virtual-Protocol/butler-skill-dca"
    assert src["ref"] == ENTRY["ref"]
    assert re.fullmatch(r"[0-9a-f]{40}", src["commit"]), src["commit"]
    assert src["commit"] == head(d)


def test_a_template_in_a_folder_is_cloned_and_indexed_from_that_folder(tmp_path):
    repo = tmp_path / "repo"
    (repo / "templates").mkdir(parents=True)
    shutil.move(str(make_checkout(tmp_path)), str(repo / "templates" / "dca"))
    shutil.rmtree(repo / "templates" / "dca" / ".git")
    (repo / "SKILL.md").write_text("---\nname: a-skill\n---\n")
    git("init", "-q", "-b", "main", cwd=repo)
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)
    entry = dict(ENTRY, repo=repo.as_uri(), path="templates/dca")

    work = tmp_path / "work"
    work.mkdir()
    d = build_index.clone_template(entry, work / "dca")
    assert d.name == "dca" and (d / "recipe.json").exists()
    row = build_index.collect_template(d, entry)
    assert row["source"]["path"] == "templates/dca"
    assert row["source"]["commit"] == head(repo)
    assert {f["path"] for f in row["files"]} == {"recipe.json", "duty.py", "README.md"}


def test_a_path_with_no_template_in_it_fails_the_build(tmp_path):
    repo = make_checkout(tmp_path)
    entry = dict(ENTRY, repo=repo.as_uri(), path="templates/dca")
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(SystemExit):
        build_index.clone_template(entry, work / "dca")


def test_collect_template_carries_the_source_block(tmp_path):
    d = make_checkout(tmp_path)
    entry = build_index.collect_template(d, ENTRY)
    assert entry["source"] == build_index.source_block(d, ENTRY)


def test_a_new_commit_on_the_ref_changes_the_pinned_commit(tmp_path):
    d = make_checkout(tmp_path)
    before = build_index.source_block(d, ENTRY)
    (d / "recipe.json").write_text(RECIPE_JSON.replace('"version": 2', '"version": 3'))
    git("commit", "-qam", "bump", cwd=d)
    after = build_index.source_block(d, ENTRY)
    assert after["ref"] == before["ref"] == "main"
    assert after["commit"] != before["commit"]
    assert build_index.collect_template(d, ENTRY)["version"] == 3


def test_build_aliases_flattens_supersedes(tmp_path):
    d = make_checkout(tmp_path)
    aliases = build_index.build_aliases([(ENTRY, d)])
    assert aliases == [{"ref": "dca@1", "supersededBy": "dca@2"}]


def test_build_aliases_carries_force_update_for_a_template_that_never_spends(tmp_path):
    watcher = json.dumps({**json.loads(RECIPE_JSON), "keys": []})
    d = make_checkout(tmp_path, recipe_json=watcher)
    entry = {**ENTRY, "forceUpdate": True}
    assert build_index.build_aliases([(entry, d)]) == [
        {"ref": "dca@1", "supersededBy": "dca@2", "force": {"title": "Dca"}}
    ]


def test_build_aliases_refuses_force_update_on_a_template_that_spends(tmp_path):
    d = make_checkout(tmp_path)
    with pytest.raises(SystemExit, match="never spend"):
        build_index.build_aliases([({**ENTRY, "forceUpdate": True}, d)])


def test_build_aliases_is_empty_with_no_supersedes(tmp_path):
    no_supersedes = json.dumps({**json.loads(RECIPE_JSON), "supersedes": []})
    d = make_checkout(tmp_path, recipe_json=no_supersedes)
    assert build_index.build_aliases([(ENTRY, d)]) == []


def test_yanked_version_without_a_registry_entry_is_published_as_a_tombstone(tmp_path):
    live = [build_index.collect_template(make_checkout(tmp_path), ENTRY)]
    schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())
    entry_schema = schema["properties"]["templates"]["items"]
    tombstones = build_index.tombstone_entries({"gone-template@2", "gone-template@1"}, live)
    assert [(t["name"], t["version"]) for t in tombstones] == [("gone-template", 1), ("gone-template", 2)]
    for t in tombstones:
        assert t["files"] == [] and "source" not in t
        assert set(entry_schema["required"]) <= set(t) <= set(entry_schema["properties"])
        assert len(t["description"]) <= entry_schema["properties"]["description"]["maxLength"]
    # a yanked version of a template that is still listed (at any version) is
    # never tombstoned: its live entry is what supersedes it
    assert build_index.tombstone_entries({f"{live[0]['name']}@1"}, live) == []
    assert build_index.tombstone_entries({f"{live[0]['name']}@{live[0]['version']}"}, live) == []
    assert build_index.tombstone_entries(set(), live) == []


def test_malformed_yanked_spec_fails_loudly():
    for bad in ("gone-template", "gone-template@x", "Gone@1", "gone-template@1.0.0"):
        try:
            build_index.tombstone_entries({bad}, [])
        except SystemExit as e:
            assert "yanked.json" in str(e) and bad in str(e)
        else:
            raise AssertionError(f"expected SystemExit for {bad!r}")


def test_real_yanked_json_entries_without_a_registry_entry_are_tombstoned():
    """The checked-in yanked.json against the checked-in templates.json — no
    clone needed: whether a yank becomes a tombstone depends only on whether
    the registry still lists that name."""
    yanked = build_index.load_yanked()
    live = [{"name": row["name"]} for row in build_index.load_registry()]
    live_names = {e["name"] for e in live}
    expected = {spec for spec in yanked if spec.split("@", 1)[0] not in live_names}
    tombstones = build_index.tombstone_entries(yanked, live)
    assert {f"{t['name']}@{t['version']}" for t in tombstones} == expected


def test_two_templates_resolving_to_the_same_ref_are_refused(tmp_path, monkeypatch):
    """The duplicate-ref guard lives inside main(); exercise it end to end
    against a two-entry registry whose recipe.json both say dca@2 (a name
    typo in templates.json, or two forks of the same template)."""
    reg = tmp_path / "templates.json"
    reg.write_text(json.dumps({"templates": [
        {"name": "dca", "repo": _local_repo(tmp_path / "a", RECIPE_JSON), "ref": "main"},
        {"name": "dca-fork", "repo": _local_repo(tmp_path / "b", RECIPE_JSON), "ref": "main"},
    ]}))
    monkeypatch.setattr(build_index, "REGISTRY_PATH", reg)
    (tmp_path / "skills.json").write_text(json.dumps({"skills": []}))
    monkeypatch.setattr(build_index, "SKILLS_REGISTRY_PATH", tmp_path / "skills.json")
    monkeypatch.setattr(build_index, "REPO_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["build_index.py", "--dry-run"])
    try:
        build_index.main()
        raised = False
    except SystemExit as e:
        raised = "resolve to the same" in str(e)
    assert raised, "two registry entries whose recipe.json both say dca@2 must refuse the build"


def _local_repo(root: Path, recipe_json: str) -> str:
    root.mkdir(parents=True, exist_ok=True)
    (root / "recipe.json").write_text(recipe_json)
    (root / "duty.py").write_text("import bevo\nbevo.log('x')\n")
    (root / "README.md").write_text("# fixture\n")
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root.as_uri()


def test_index_schema_pins_schema_version_3():
    schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())
    assert schema["properties"]["schemaVersion"]["enum"] == [3]
    src = schema["properties"]["templates"]["items"]["properties"]["source"]
    assert set(src["required"]) == {"repo", "ref", "commit"}


def test_build_index_dry_run_end_to_end(tmp_path, monkeypatch):
    """A full --dry-run against a synthetic one-entry registry, proving
    main() wires load_registry -> fetch_templates -> collect_template ->
    tombstone_entries -> build_aliases -> the index dict together."""
    reg = tmp_path / "templates.json"
    reg.write_text(json.dumps({"templates": [ENTRY | {"repo": _local_repo(tmp_path / "src", RECIPE_JSON)}]}))
    monkeypatch.setattr(build_index, "REGISTRY_PATH", reg)
    (tmp_path / "skills.json").write_text(json.dumps({"skills": []}))  # offline: never the real listing
    monkeypatch.setattr(build_index, "SKILLS_REGISTRY_PATH", tmp_path / "skills.json")
    monkeypatch.setattr(build_index, "YANKED_PATH", tmp_path / "no-such-yanked.json")
    monkeypatch.setattr(build_index, "REPO_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["build_index.py", "--dry-run"])
    assert build_index.main() == 0
    assert not (tmp_path / "dist" / "templates").exists()  # dry-run writes nothing


# === skills ================================================================================


SKILL_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "skills"


def _skill_repo(root: Path, fixture: str = "valid") -> str:
    """A real local git repo holding one skill fixture, named after it on disk."""
    shutil.copytree(SKILL_FIXTURES / fixture, root)
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root.as_uri()


def _build(tmp_path: Path, monkeypatch, *, skills: list[dict], templates: list[dict] | None = None,
           yanked: list[str] | None = None, live: dict | None = None, dry_run: bool = False,
           translations: dict | None = None) -> dict:
    """Run main() in a tmp REPO_ROOT against synthetic listings; return the index it
    wrote (or would have written). `live` is served as the live index via file://;
    `translations` is written as the root's i18n/descriptions.json (none by default)."""
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    if templates is None:
        templates = [ENTRY | {"repo": _local_repo(tmp_path / "tmpl-src", RECIPE_JSON)}]
    (root / "templates.json").write_text(json.dumps({"templates": templates}))
    (root / "skills.json").write_text(json.dumps({"skills": skills}))
    (root / "yanked.json").write_text(json.dumps({"yanked": yanked or []}))
    if translations is not None:
        (root / "i18n").mkdir(exist_ok=True)
        (root / "i18n" / "descriptions.json").write_text(json.dumps(translations, ensure_ascii=False))
    live_path = tmp_path / "live-index.json"
    if live is not None:
        live_path.write_text(json.dumps(live))
    monkeypatch.setattr(build_index, "REPO_ROOT", root)
    monkeypatch.setattr(build_index, "REGISTRY_PATH", root / "templates.json")
    monkeypatch.setattr(build_index, "SKILLS_REGISTRY_PATH", root / "skills.json")
    monkeypatch.setattr(build_index, "YANKED_PATH", root / "yanked.json")
    monkeypatch.setenv(build_index.LIVE_INDEX_ENV, live_path.as_uri())
    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["build_index.py", *(["--dry-run"] if dry_run else [])])
    assert build_index.main() == 0
    index_path = root / "dist" / "index.json"
    return json.loads(index_path.read_text()) if index_path.exists() else {}


def test_the_templates_part_is_the_same_with_or_without_skills(tmp_path, monkeypatch):
    """Adding the skill kind must not move a byte of what a template-only butler reads."""
    src = _local_repo(tmp_path / "tmpl-src", RECIPE_JSON)
    templates = [ENTRY | {"repo": src}]
    without = _build(tmp_path / "a", monkeypatch, skills=[], templates=templates)
    with_skill = _build(tmp_path / "b", monkeypatch, templates=templates,
                        skills=[{"name": "valid", "repo": _skill_repo(tmp_path / "skill-src"), "ref": "main"}])
    assert list(without) == ["schemaVersion", "generatedAt", "templates", "aliases", "skills"]
    assert without["schemaVersion"] == with_skill["schemaVersion"] == 3
    assert without["templates"] == with_skill["templates"] == [build_index.collect_template(tmp_path / "tmpl-src", templates[0])]
    assert without["aliases"] == with_skill["aliases"] == [{"ref": "dca@1", "supersededBy": "dca@2"}]
    assert without["skills"] == [] and len(with_skill["skills"]) == 1


def test_a_skill_row_and_its_published_files(tmp_path, monkeypatch):
    src = tmp_path / "skill-src"
    index = _build(tmp_path, monkeypatch, skills=[{"name": "valid", "repo": _skill_repo(src), "ref": "main"}])
    [row] = index["skills"]
    assert row["name"] == "valid" and row["version"] == "1.0.0"
    assert row["description"].startswith("A minimal, fully compliant skill fixture")
    assert row["keywords"] == ["fixture", "buy once"] and row["moneyMoving"] is True
    assert row["requires"] == {"bins": ["acp", "bevo-read", "bevo-notify"], "skills": []}
    assert "maxSteps" not in row  # only a skill that sets one carries it
    assert row["source"] == {"repo": src.as_uri().split("://", 1)[1].strip("/"), "ref": "main", "commit": head(src)}
    assert [f["path"] for f in row["files"]] == ["SKILL.md", "references/sizing.md"]  # README/CHANGELOG stay home
    dist = tmp_path / "repo" / "dist" / "skills" / "valid" / "1.0.0"
    for f in row["files"]:
        blob = (dist / f["path"]).read_bytes()
        assert blob == (src / f["path"]).read_bytes()
        assert f["sha256"] == hashlib.sha256(blob).hexdigest() and f["bytes"] == len(blob)
    assert not (dist / "README.md").exists() and not (dist / "CHANGELOG.md").exists()

    schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())
    skill_schema = schema["definitions"]["skill"]
    assert set(skill_schema["required"]) <= set(row) <= set(skill_schema["properties"])
    assert re.fullmatch(skill_schema["properties"]["files"]["items"]["properties"]["path"]["pattern"], "references/sizing.md")


def test_an_invalid_skill_aborts_the_whole_build(tmp_path, monkeypatch):
    """Failing loudly keeps the last deploy live; skipping would delist the skill fleet-wide."""
    bad = _skill_repo(tmp_path / "yaml-colon", "yaml-colon")
    with pytest.raises(SystemExit) as e:
        _build(tmp_path, monkeypatch, skills=[{"name": "yaml-colon", "repo": bad, "ref": "main"}])
    assert "skill yaml-colon" in str(e.value) and "ERROR description:" in str(e.value)
    assert "the last deploy stays live" in str(e.value)
    assert not (tmp_path / "repo" / "dist").exists()


def test_a_skill_version_is_immutable_across_builds(tmp_path, monkeypatch):
    src = tmp_path / "skill-src"
    listing = [{"name": "valid", "repo": _skill_repo(src), "ref": "main"}]
    first = _build(tmp_path / "one", monkeypatch, skills=listing)

    # the same bytes under the same version republish fine
    again = _build(tmp_path / "two", monkeypatch, skills=listing, live=first)
    assert again["skills"] == first["skills"]

    # changed bytes under a version the live index serves are refused
    (src / "SKILL.md").write_text((src / "SKILL.md").read_text().replace("right now", "right away"))
    git("commit", "-qam", "reword", cwd=src)
    with pytest.raises(SystemExit) as e:
        _build(tmp_path / "three", monkeypatch, skills=listing, live=first)
    assert "refusing to republish valid@1.0.0 with different bytes" in str(e.value) and "SKILL.md" in str(e.value)

    # a version the live index has yanked cannot come back
    yanked_live = {**first, "skills": [{"name": "valid", "version": "1.0.0", "yanked": True, "files": []}]}
    with pytest.raises(SystemExit) as e:
        _build(tmp_path / "four", monkeypatch, skills=listing, live=yanked_live)
    assert "the live index has it yanked" in str(e.value)


def test_an_unreachable_live_index_is_a_warning(tmp_path, monkeypatch, capsys):
    listing = [{"name": "valid", "repo": _skill_repo(tmp_path / "skill-src"), "ref": "main"}]
    index = _build(tmp_path, monkeypatch, skills=listing, dry_run=True)  # no live file written
    assert index == {}  # dry-run writes nothing
    out = capsys.readouterr().out
    assert "WARN  could not read the live index" in out and "1 skill(s) indexed" in out
    assert not (tmp_path / "repo" / "dist").exists()


def test_yanked_skill_versions_become_tombstones(tmp_path, monkeypatch, capsys):
    listing = [{"name": "valid", "repo": _skill_repo(tmp_path / "skill-src"), "ref": "main"}]
    # an unlisted skill's version and the listed skill's own current version
    index = _build(tmp_path, monkeypatch, skills=listing, yanked=["gone@1.2.10", "gone@1.2.9", "valid@1.0.0"])
    assert index["skills"] == [
        {"name": "gone", "version": "1.2.9", "yanked": True, "files": []},
        {"name": "gone", "version": "1.2.10", "yanked": True, "files": []},
        {"name": "valid", "version": "1.0.0", "yanked": True, "files": []},
    ]
    assert "valid@1.0.0 is listed in skills.json but yanked" in capsys.readouterr().out
    assert not (tmp_path / "repo" / "dist" / "skills").exists()
    assert index["templates"][0]["name"] == "dca"  # template tombstones and entries unaffected

    tomb = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())["definitions"]["skillTombstone"]
    for row in index["skills"]:
        assert set(tomb["required"]) == set(row)


def _requiring_skill_repo(root: Path, name: str, requires: list[str]) -> str:
    """The valid fixture renamed `name`, requiring `requires`, as a real local git repo."""
    shutil.copytree(SKILL_FIXTURES / "valid", root)
    md = root / "SKILL.md"
    bins = '"requires":{"bins":["acp","bevo-read","bevo-notify"]'
    md.write_text(md.read_text().replace("name: valid", f"name: {name}", 1)
                  .replace(bins, bins + ',"skills":' + json.dumps(requires), 1))
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root.as_uri()


def test_a_skill_row_carries_its_step_budget_and_required_skills(tmp_path, monkeypatch):
    index = _build(tmp_path, monkeypatch, skills=[
        {"name": "requires-skill", "repo": _skill_repo(tmp_path / "dependent", "requires-skill"), "ref": "main"},
        {"name": "valid", "repo": _skill_repo(tmp_path / "base"), "ref": "main"},
    ])
    rows = {row["name"]: row for row in index["skills"]}
    assert rows["requires-skill"]["maxSteps"] == 150
    assert rows["requires-skill"]["requires"] == {"bins": ["bevo-read"], "skills": ["valid"]}
    assert "maxSteps" not in rows["valid"] and rows["valid"]["requires"]["skills"] == []

    skill_schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())["definitions"]["skill"]
    steps = skill_schema["properties"]["maxSteps"]
    assert steps["minimum"] <= rows["requires-skill"]["maxSteps"] <= steps["maximum"]
    for row in rows.values():
        assert set(skill_schema["required"]) <= set(row) <= set(skill_schema["properties"])
        assert set(row["requires"]) == set(skill_schema["properties"]["requires"]["required"])


def test_a_skill_requiring_one_the_build_does_not_publish_fails_the_build(tmp_path, monkeypatch):
    """A butler installs a required skill first, so the index never serves a row whose
    requirement it does not serve too — and the whole build fails, like an invalid skill."""
    dependent = {"name": "requires-skill", "repo": _skill_repo(tmp_path / "dependent", "requires-skill"), "ref": "main"}
    base = {"name": "valid", "repo": _skill_repo(tmp_path / "base"), "ref": "main"}

    with pytest.raises(SystemExit) as e:  # not listed
        _build(tmp_path / "unlisted", monkeypatch, skills=[dependent])
    assert ("skill requires-skill: ERROR metadata.butler.requires.skills: 'valid' is not listed in skills.json"
            in str(e.value))
    assert "the last deploy stays live" in str(e.value)
    assert not (tmp_path / "unlisted" / "repo" / "dist").exists()

    with pytest.raises(SystemExit) as e:  # listed, but the build publishes only its tombstone
        _build(tmp_path / "yanked", monkeypatch, skills=[dependent, base], yanked=["valid@1.0.0"])
    assert "'valid' is listed in skills.json but this build does not publish it" in str(e.value)

    cycle = [{"name": a, "repo": _requiring_skill_repo(tmp_path / a, a, [b]), "ref": "main"}
             for a, b in (("one", "two"), ("two", "one"))]
    with pytest.raises(SystemExit) as e:
        _build(tmp_path / "cycle", monkeypatch, skills=cycle)
    assert "skill one: ERROR metadata.butler.requires.skills: forms a cycle (one → two → one)" in str(e.value)


def test_yanked_json_splits_by_kind_and_still_refuses_typos():
    assert build_index.split_yanked({"dca@2", "valid@1.0.0", "typo"}) == ({"dca@2", "typo"}, {"valid@1.0.0"})
    with pytest.raises(SystemExit) as e:
        build_index.tombstone_entries({"typo"}, [])
    assert "yanked.json" in str(e.value)


# === translated descriptions =================================================================


def test_translated_descriptions_ride_beside_the_english(tmp_path, monkeypatch, capsys):
    """i18n/descriptions.json lands on each row it names as `descriptionI18n`, right
    after `description`, for templates and skills alike; a row it does not name has no
    such key, a tombstone never does, and schemaVersion stays 3 (the container ignores
    the field)."""
    listing = [
        {"name": "requires-skill", "repo": _skill_repo(tmp_path / "dependent", "requires-skill"), "ref": "main"},
        {"name": "valid", "repo": _skill_repo(tmp_path / "base"), "ref": "main"},
    ]
    translations = {
        "dca": {"ko": "정해진 일정에 따라 일정 금액씩 매수해요.", "zh": "按计划用固定金额买入。"},
        "gone": {"zh": "已下架。"},  # yanked, unlisted: its tombstone stays English-only
        "valid": {"zh": "一个最小的合规技能示例。"},
    }
    index = _build(tmp_path, monkeypatch, skills=listing, translations=translations, yanked=["gone@1.0.0"])
    assert index["schemaVersion"] == 3

    [dca] = index["templates"]
    assert list(dca)[:3] == ["name", "version", "description"] and list(dca)[3] == "descriptionI18n"
    assert dca["descriptionI18n"] == translations["dca"]
    assert dca["description"] == "Buy a fixed dollar amount of one token on a schedule."  # the English is untouched

    rows = {(r["name"], r.get("yanked", False)): r for r in index["skills"]}
    assert rows[("valid", False)]["descriptionI18n"] == {"zh": "一个最小的合规技能示例。"}  # only the languages given
    assert "descriptionI18n" not in rows[("requires-skill", False)]
    assert "descriptionI18n" not in rows[("gone", True)]
    assert "2 description(s) translated (i18n/descriptions.json)" in capsys.readouterr().out

    schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())
    i18n_schema = schema["definitions"]["descriptionI18n"]
    assert set(schema["properties"]["templates"]["items"]["properties"]) >= set(dca)
    assert set(schema["definitions"]["skill"]["properties"]) >= set(rows[("valid", False)])
    assert set(i18n_schema["properties"]) == set(build_index.DESCRIPTION_LANGUAGES)
    for row in (dca, rows[("valid", False)]):
        assert set(row["descriptionI18n"]) <= set(i18n_schema["properties"])


def test_malformed_translations_fail_the_build(tmp_path, monkeypatch):
    """Like a typo in yanked.json: nothing is published, and the last deploy stays live."""
    listing = [{"name": "valid", "repo": _skill_repo(tmp_path / "skill-src"), "ref": "main"}]
    with pytest.raises(SystemExit) as e:
        _build(tmp_path, monkeypatch, skills=listing, translations={"valid": {"ja": "有効"}})
    assert "i18n/descriptions.json: ERROR valid.ja: 'ja' is not a language the app ships" in str(e.value)
    assert "the last deploy stays live" in str(e.value)
    assert not (tmp_path / "repo" / "dist").exists()



def _portfolio_skill_repo(root: Path, icon: str | None = None) -> str:
    shutil.copytree(SKILL_FIXTURES / "valid", root)
    md = root / "SKILL.md"
    bins = '"requires":{"bins":["acp","bevo-read","bevo-notify"]'
    portfolio = {"script": "scripts/portfolio.mjs", "site": "https://outcome.xyz", "name": "Outcome", "chains": ["evm"]}
    if icon:
        portfolio["icon"] = icon
        (root / icon).parent.mkdir(parents=True, exist_ok=True)
        (root / icon).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    text = md.read_text().replace(bins, bins + '},"portfolio":' + json.dumps(portfolio, separators=(",", ":")), 1)
    text = text.replace('"portfolio":' + json.dumps(portfolio, separators=(",", ":")) + "}", '"portfolio":' + json.dumps(portfolio, separators=(",", ":")), 1)
    md.write_text(text + "\n### Portfolio\n\nRun `scripts/portfolio.mjs --wallet <addr>`.\n")
    (root / "scripts").mkdir()
    (root / "scripts" / "portfolio.mjs").write_text("// fixture\n")
    (root / "test").mkdir()
    (root / "test" / "portfolio.test.mjs").write_text("// fixture\n")
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root.as_uri()


def test_a_skill_row_carries_its_portfolio_declaration_and_others_are_unchanged(tmp_path, monkeypatch):
    index = _build(tmp_path, monkeypatch, skills=[
        {"name": "valid", "repo": _portfolio_skill_repo(tmp_path / "with"), "ref": "main"},
        {"name": "requires-skill", "repo": _skill_repo(tmp_path / "without", "requires-skill"), "ref": "main"},
    ])
    rows = {row["name"]: row for row in index["skills"]}
    assert rows["valid"]["portfolio"] == {
        "script": "scripts/portfolio.mjs", "site": "https://outcome.xyz", "name": "Outcome", "chains": ["evm"],
    }
    assert "portfolio" not in rows["requires-skill"]
    skill_schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())["definitions"]["skill"]
    for row in rows.values():
        assert set(skill_schema["required"]) <= set(row) <= set(skill_schema["properties"])


def test_a_skill_row_carries_its_portfolio_icon(tmp_path, monkeypatch):
    index = _build(tmp_path, monkeypatch, skills=[
        {"name": "valid", "repo": _portfolio_skill_repo(tmp_path / "with", icon="assets/icon.png"), "ref": "main"},
    ])
    row = index["skills"][0]
    assert row["portfolio"]["icon"] == "assets/icon.png"
    assert "assets/icon.png" not in [f["path"] for f in row["files"]]
    pf_schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())["definitions"]["skill"][
        "properties"]["portfolio"]
    assert set(row["portfolio"]) <= set(pf_schema["properties"])
    assert re.search(pf_schema["properties"]["icon"]["pattern"], row["portfolio"]["icon"])



def _skill_with_template(root: Path, supersedes: list[str]) -> str:
    shutil.copytree(SKILL_FIXTURES / "valid", root)
    md = root / "SKILL.md"
    md.write_text(md.read_text().replace('"moneyMoving":true,', '"moneyMoving":true,"templates":["dca"],', 1))
    tdir = root / "templates" / "dca"
    shutil.copytree(REPO_ROOT / "tests" / "fixtures" / "templates" / "valid", tdir)
    recipe = json.loads((tdir / "recipe.json").read_text())
    recipe["id"] = "dca"
    recipe.pop("version", None)
    recipe["supersedes"] = supersedes
    (tdir / "recipe.json").write_text(json.dumps(recipe))
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root.as_uri()


def test_a_skill_template_replaces_the_templates_json_entry_of_the_same_name(tmp_path, monkeypatch):
    src = tmp_path / "skill-src"
    index = _build(tmp_path, monkeypatch, skills=[{"name": "valid", "repo": _skill_with_template(src, ["dca@2"]), "ref": "main"}])
    [row] = index["templates"]
    assert row["name"] == "dca" and row["version"] == "1.0.0"
    assert row["source"]["path"] == "templates/dca" and row["source"]["commit"] == head(src)
    assert index["aliases"] == [{"ref": "dca@2", "supersededBy": "dca@1.0.0"}]
    dist = tmp_path / "repo" / "dist" / "templates" / "dca"
    assert (dist / "1.0.0" / "duty.py").read_bytes() == (src / "templates" / "dca" / "duty.py").read_bytes()
    assert not (dist / "2").exists()


def test_a_templates_json_entry_no_skill_ships_is_still_published(tmp_path, monkeypatch):
    index = _build(tmp_path, monkeypatch, skills=[{"name": "valid", "repo": _skill_repo(tmp_path / "skill-src"), "ref": "main"}])
    assert [(r["name"], r["version"]) for r in index["templates"]] == [("dca", 2)]


# --- metadata.butler.copy --------------------------------------------------------------------

_COPY = {
    "schema": 1,
    "markets": ["options"],
    "entry": "scripts/venue.py",
    "setup": ["python3", "scripts/venue.py", "copy-setup"],
    "copy": ["python3", "scripts/venue.py", "copy"],
    "watch": ["python3", "scripts/venue.py", "copy-watch"],
    "grant": ["python3", "scripts/venue.py", "copy-grant"],
    "hosts": ["api.venue.example"],
    "minDepositUsd": 30,
}

_COPY_VENUE = {
    "id": "valid",
    "precheck": ["python3", "scripts/venue.py", "precheck"],
    "withdraw": ["python3", "scripts/venue.py", "withdraw"],
}


def _copy_skill_repo(root: Path, copy: dict | None = None) -> str:
    shutil.copytree(SKILL_FIXTURES / "valid", root)
    md = root / "SKILL.md"
    bins = '"requires":{"bins":["acp","bevo-read","bevo-notify"]}'
    block = json.dumps(_COPY if copy is None else copy, separators=(",", ":"))
    venue = json.dumps(_COPY_VENUE, separators=(",", ":"))
    text = md.read_text()
    assert bins in text
    md.write_text(
        text.replace(bins, bins[:-2] + ',"python3"]}' + ',"venue":' + venue + ',"copy":' + block, 1)
        + "\nCopies run `scripts/venue.py copy`.\n"
    )
    (root / "scripts").mkdir()
    (root / "scripts" / "venue.py").write_text("# fixture\nap.add_argument('--idempotency-key')\nap.add_argument('--usd')\n")
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root.as_uri()


def test_a_skill_row_carries_its_copy_block_and_others_have_none(tmp_path, monkeypatch):
    index = _build(tmp_path, monkeypatch, live={"skills": []}, skills=[
        {"name": "valid", "repo": _copy_skill_repo(tmp_path / "with"), "ref": "main"},
        {"name": "requires-skill", "repo": _skill_repo(tmp_path / "without", "requires-skill"), "ref": "main"},
    ])
    rows = {row["name"]: row for row in index["skills"]}
    assert rows["valid"]["copy"] == _COPY
    assert rows["valid"]["venue"] == _COPY_VENUE
    assert "copy" not in rows["requires-skill"] and "venue" not in rows["requires-skill"]
    skill_schema = json.loads((REPO_ROOT / "schema" / "index.schema.json").read_text())["definitions"]["skill"]
    for row in rows.values():
        assert set(skill_schema["required"]) <= set(row) <= set(skill_schema["properties"])
    copy_schema = skill_schema["properties"]["copy"]
    assert set(copy_schema["required"]) <= set(rows["valid"]["copy"]) <= set(copy_schema["properties"])
    venue_schema = skill_schema["properties"]["venue"]
    assert set(venue_schema["required"]) == set(rows["valid"]["venue"])
    assert skill_schema["dependencies"] == {"copy": ["venue"]}


def test_an_unreachable_live_index_is_fatal_when_a_skill_is_copyable(tmp_path, monkeypatch):
    listing = [{"name": "valid", "repo": _copy_skill_repo(tmp_path / "skill-src"), "ref": "main"}]
    with pytest.raises(SystemExit) as e:
        _build(tmp_path, monkeypatch, skills=listing, dry_run=True)  # no live file written
    assert "metadata.butler.copy" in str(e.value) and "cannot be skipped" in str(e.value)


def test_a_version_that_becomes_copyable_is_called_out(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    live = {"skills": [{"name": "valid", "version": "0.9.0", "files": []}]}
    _build(tmp_path, monkeypatch, live=live, dry_run=True,
           skills=[{"name": "valid", "repo": _copy_skill_repo(tmp_path / "skill-src"), "ref": "main"}])
    out = capsys.readouterr().out
    assert "::warning title=Copyable skill::valid@1.0.0 becomes copyable" in out
    assert "valid@1.0.0 becomes copyable" in summary.read_text()


def test_a_changed_copy_block_is_called_out_and_an_unchanged_one_is_not(tmp_path, monkeypatch, capsys):
    live = {"skills": [{"name": "valid", "version": "0.9.0", "files": [], "copy": {**_COPY, "minDepositUsd": 20}}]}
    _build(tmp_path / "a", monkeypatch, live=live, dry_run=True,
           skills=[{"name": "valid", "repo": _copy_skill_repo(tmp_path / "a" / "src"), "ref": "main"}])
    assert "valid@1.0.0 changes its copy block (was 0.9.0)" in capsys.readouterr().out
    same = {"skills": [{"name": "valid", "version": "0.9.0", "files": [], "copy": _COPY}]}
    _build(tmp_path / "b", monkeypatch, live=same, dry_run=True,
           skills=[{"name": "valid", "repo": _copy_skill_repo(tmp_path / "b" / "src"), "ref": "main"}])
    assert "Copyable skill" not in capsys.readouterr().out


def test_monorepo_local_entries_build_without_cloning_and_copy_portfolio_icon(tmp_path, monkeypatch):
    root = tmp_path / "monorepo"
    (root / "templates" / "dca").mkdir(parents=True)
    (root / "templates" / "dca" / "recipe.json").write_text(RECIPE_JSON)
    (root / "templates" / "dca" / "duty.py").write_text("import bevo\nbevo.log('x')\n")
    (root / "templates" / "dca" / "README.md").write_text("# dca\n")

    skill_dir = root / "skills" / "valid"
    shutil.copytree(SKILL_FIXTURES / "valid", skill_dir)
    md = skill_dir / "SKILL.md"
    bins = '"requires":{"bins":["acp","bevo-read","bevo-notify"]'
    portfolio = {
        "script": "scripts/portfolio.mjs",
        "site": "https://outcome.xyz",
        "name": "Outcome",
        "chains": ["evm"],
        "icon": "assets/icon.png",
    }
    (skill_dir / "assets").mkdir()
    (skill_dir / "assets" / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "portfolio.mjs").write_text("// fixture\n")
    (skill_dir / "test").mkdir()
    (skill_dir / "test" / "portfolio.test.mjs").write_text("// fixture\n")
    text = md.read_text().replace(bins, bins + '},"portfolio":' + json.dumps(portfolio, separators=(",", ":")), 1)
    text = text.replace('"portfolio":' + json.dumps(portfolio, separators=(",", ":")) + "}", '"portfolio":' + json.dumps(portfolio, separators=(",", ":")), 1)
    md.write_text(text + "\n### Portfolio\n\nRun `scripts/portfolio.mjs --wallet <addr>`.\n")

    (root / "templates.json").write_text(json.dumps({"templates": [{"name": "dca", "path": "templates/dca"}]}))
    (root / "skills.json").write_text(json.dumps({"skills": [{"name": "valid", "path": "skills/valid"}]}))
    (root / "yanked.json").write_text(json.dumps({"yanked": []}))
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "monorepo", cwd=root)
    commit = head(root)

    live_path = tmp_path / "live.json"
    live_path.write_text(json.dumps({"skills": []}))
    monkeypatch.setattr(build_index, "REPO_ROOT", root)
    monkeypatch.setattr(build_index, "REGISTRY_PATH", root / "templates.json")
    monkeypatch.setattr(build_index, "SKILLS_REGISTRY_PATH", root / "skills.json")
    monkeypatch.setattr(build_index, "YANKED_PATH", root / "yanked.json")
    monkeypatch.setenv(build_index.LIVE_INDEX_ENV, live_path.as_uri())
    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["build_index.py"])
    assert build_index.main() == 0

    index = json.loads((root / "dist" / "index.json").read_text())
    [tmpl] = index["templates"]
    assert tmpl["source"] == {
        "repo": "Virtual-Protocol/butler-skills",
        "ref": "main",
        "commit": commit,
        "path": "templates/dca",
    }
    [skill] = index["skills"]
    assert skill["source"] == {
        "repo": "Virtual-Protocol/butler-skills",
        "ref": "main",
        "commit": commit,
    }
    assert "assets/icon.png" not in [f["path"] for f in skill["files"]]
    assert (root / "dist" / "skills" / "valid" / "1.0.0" / "assets" / "icon.png").is_file()


def test_fetch_live_index_reads_from_git_dist_branch(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", "-b", "dist", cwd=root)
    (root / "index.json").write_text(json.dumps({"schemaVersion": 3, "skills": [{"name": "a", "version": "1.0.0"}]}))
    git("add", "index.json", cwd=root)
    git("commit", "-q", "-m", "dist", cwd=root)
    monkeypatch.setattr(build_index, "REPO_ROOT", root)
    loaded = build_index.fetch_live_index("git:dist:index.json")
    assert loaded == {"schemaVersion": 3, "skills": [{"name": "a", "version": "1.0.0"}]}
