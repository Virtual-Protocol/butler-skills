"""test_validate.py — pytest coverage for scripts/validate.py against the
fixture templates under tests/fixtures/templates/{valid, missing-key,
dynamic-argv, retired-sdk, undeclared-env, oversize-description, no-waiter,
bad-params}, plus the git-backed rules: --standalone mode (id from
recipe.json), the tree rules (symlinks, nested submodules/repos, the 50-file
and 1 MB caps) and registry mode (the checkout is named after its
templates.json entry; `--all` clones every entry).

The second half covers the skill kind (SKILL.md) against
tests/fixtures/skills/{valid, requires-skill, yaml-colon, openclaw-meta,
unknown-cmd, retired-refs, money-unfixed, bins-undeclared, bad-requires,
bad-maxsteps} and skills written in tmp_path.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "templates"


def _load_validate_module():
    spec = importlib.util.spec_from_file_location("butler_skills_validate", REPO_ROOT / "scripts" / "validate.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


validate = _load_validate_module()


def run(name: str, standalone: bool = True):
    reserved = validate.load_reserved()
    template_dir = FIXTURES / name
    ok, result = validate.validate_template(template_dir, reserved, json_mode=True, standalone=standalone)
    return ok, result


def test_valid_template_passes():
    ok, result = run("valid")
    assert ok, result["errors"]
    assert result["errors"] == []
    assert result["warnings"] == []


def test_missing_idempotency_key_fails():
    ok, result = run("missing-key")
    assert not ok
    assert any("idempotency-key" in e for e in result["errors"])


def test_dynamic_argv_warns_but_does_not_refuse():
    ok, result = run("dynamic-argv")
    assert ok, result["errors"]
    assert any("partly dynamic" in w for w in result["warnings"])


def test_retired_sdk_call_fails_with_the_replacement_named():
    ok, result = run("retired-sdk")
    assert not ok
    assert any("bevo.trade(...) is retired" in e and "acp trade" in e for e in result["errors"])


def test_undeclared_env_key_fails():
    ok, result = run("undeclared-env")
    assert not ok
    assert any("SECRET_PARAM" in e for e in result["errors"])


def test_oversize_description_fails():
    ok, result = run("oversize-description")
    assert not ok
    assert any(e.startswith("description") for e in result["errors"])


def test_no_waiter_fails():
    ok, result = run("no-waiter")
    assert not ok
    assert any("never calls a waiter" in e for e in result["errors"])


def test_bad_params_schema_fails():
    ok, result = run("bad-params")
    assert not ok
    assert any("unsupported JSON-Schema keyword" in e for e in result["errors"])


# --- params.allOf (root-only conditional-required) -----------------------------------------


def _write_params_template(tmp_path, tid: str, params: dict):
    template_dir = tmp_path / tid
    template_dir.mkdir(parents=True, exist_ok=True)
    recipe = {
        "id": tid,
        "version": 1,
        "description": "A conditional-params fixture template.",
        "params": params,
        "status": {"starting": "Waiting for the first event"},
    }
    (template_dir / "recipe.json").write_text(json.dumps(recipe))
    (template_dir / "duty.py").write_text("import bevo\nbevo.log('x')\n")
    (template_dir / "README.md").write_text("# fixture\n")
    return template_dir


_VALID_ALLOF_PARAMS = {
    "type": "object",
    "properties": {
        "SIZING": {"type": "string", "enum": ["fixed", "cash_share", "leader_share"]},
        "SIZE_USD": {"type": "number", "minimum": 1},
        "SHARE": {"type": "number", "minimum": 0.01, "maximum": 1},
    },
    "required": ["SIZING"],
    "allOf": [
        {"if": {"properties": {"SIZING": {"const": "fixed"}}}, "then": {"required": ["SIZE_USD"]}},
        {
            "if": {"properties": {"SIZING": {"enum": ["cash_share", "leader_share"]}}},
            "then": {"required": ["SHARE"]},
        },
    ],
}


def test_valid_allof_conditional_required_passes(tmp_path):
    template_dir = _write_params_template(tmp_path, "valid-allof", _VALID_ALLOF_PARAMS)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert ok, result["errors"]
    assert not any(e.startswith("params") for e in result["errors"])


def test_allof_nested_under_a_property_is_refused(tmp_path):
    params = {
        "type": "object",
        "properties": {
            "SIZING": {
                "type": "string",
                "allOf": [{"if": {"properties": {}}, "then": {"required": []}}],
            }
        },
    }
    template_dir = _write_params_template(tmp_path, "nested-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("unsupported JSON-Schema keyword" in e and "allOf" in e for e in result["errors"])


def test_allof_clause_with_extra_key_is_refused(tmp_path):
    import copy

    params = copy.deepcopy(_VALID_ALLOF_PARAMS)
    params["allOf"][0]["else"] = {"required": []}
    template_dir = _write_params_template(tmp_path, "extra-key-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("params.allOf[0]: unsupported key" in e for e in result["errors"])


def test_allof_if_condition_using_minimum_is_refused(tmp_path):
    import copy

    params = copy.deepcopy(_VALID_ALLOF_PARAMS)
    params["allOf"][0]["if"]["properties"]["SIZING"] = {"minimum": 1}
    template_dir = _write_params_template(tmp_path, "minimum-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("must be an object with exactly one key, 'const' or 'enum'" in e for e in result["errors"])


def test_allof_then_with_anything_but_required_is_refused(tmp_path):
    import copy

    params = copy.deepcopy(_VALID_ALLOF_PARAMS)
    params["allOf"][0]["then"] = {"default": {"SIZE_USD": 5}}
    template_dir = _write_params_template(tmp_path, "bad-then-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("params.allOf[0].then: must be an object with exactly the key 'required'" in e for e in result["errors"])


def test_allof_undeclared_required_name_is_refused(tmp_path):
    import copy

    params = copy.deepcopy(_VALID_ALLOF_PARAMS)
    params["allOf"][0]["then"]["required"] = ["NOT_DECLARED"]
    template_dir = _write_params_template(tmp_path, "undeclared-required-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(
        "params.allOf[0].then.required: 'NOT_DECLARED' is not declared" in e for e in result["errors"]
    )


def test_allof_undeclared_condition_name_is_refused(tmp_path):
    import copy

    params = copy.deepcopy(_VALID_ALLOF_PARAMS)
    params["allOf"][0]["if"]["properties"] = {"NOT_DECLARED": {"const": "fixed"}}
    template_dir = _write_params_template(tmp_path, "undeclared-condition-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(
        "params.allOf[0].if.properties.NOT_DECLARED" in e and "is not declared" in e for e in result["errors"]
    )


def test_allof_const_outside_property_enum_is_refused(tmp_path):
    import copy

    params = copy.deepcopy(_VALID_ALLOF_PARAMS)
    params["allOf"][0]["if"]["properties"]["SIZING"] = {"const": "not-a-valid-option"}
    template_dir = _write_params_template(tmp_path, "bad-const-allof", params)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("not in 'SIZING'" in e and "own enum" in e for e in result["errors"])


def test_reserved_id_rejected(tmp_path):
    reserved = {"web-checkout"}
    _write_minimal_template(tmp_path / "web-checkout", "web-checkout")
    ok, result = validate.validate_template(tmp_path / "web-checkout", reserved, json_mode=True, standalone=True)
    assert not ok
    assert any("reserved" in e for e in result["errors"])


def test_butler_prefix_is_allowed(tmp_path):
    template_dir = tmp_path / "butler-new-thing"
    _write_minimal_template(template_dir, "butler-new-thing")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert ok, result["errors"]


def test_bevo_prefix_is_refused(tmp_path):
    template_dir = tmp_path / "bevo-new-thing"
    _write_minimal_template(template_dir, "bevo-new-thing")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("id:") and "bundled-command" in e for e in result["errors"]), result["errors"]


def test_embedded_reserved_list_matches_schema_json():
    on_disk = set(json.loads((REPO_ROOT / "schema" / "reserved-names.json").read_text())["reserved"])
    assert set(validate.RESERVED_NAMES_BUILTIN) == on_disk
    assert validate.load_reserved() == on_disk


def test_load_reserved_falls_back_to_embedded_list_without_schema_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "RESERVED_PATH", tmp_path / "does-not-exist.json")
    assert validate.load_reserved() == set(validate.RESERVED_NAMES_BUILTIN)


def test_downloaded_tooling_in_the_tree_is_a_warning_not_an_error(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "validate.py").write_text("# downloaded\n")
    (template_dir / "replay.py").write_text("# downloaded\n")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert ok, result["errors"]
    assert any("validate.py looks like downloaded hub tooling" in w for w in result["warnings"])
    assert any("replay.py looks like downloaded hub tooling" in w for w in result["warnings"])


# --- git-backed registry: --standalone mode, tree rules, layout rules --------------------


def _write_minimal_template(template_dir: Path, tid: str, triggers=None) -> None:
    template_dir.mkdir(parents=True, exist_ok=True)
    recipe = {
        "id": tid,
        "version": 1,
        "description": "A minimal fixture template.",
        "params": {"type": "object", "properties": {}},
        "status": {"starting": "Waiting for the first event", "ran": "Ran"},
    }
    if triggers is not None:
        recipe["triggers"] = triggers
    (template_dir / "recipe.json").write_text(json.dumps(recipe))
    (template_dir / "duty.py").write_text("import bevo\nbevo.log('x')\nbevo.status('ran')\n")
    (template_dir / "README.md").write_text("# fixture\n")


def test_standalone_takes_id_from_recipe_json_not_directory(tmp_path):
    template_dir = tmp_path / "butler-skill-foo-checkout"
    _write_minimal_template(template_dir, "foo")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert ok, result["errors"]
    assert result["template"] == "foo"

    # Registry mode on the same directory still enforces id == directory.
    ok2, result2 = validate.validate_template(template_dir, set(), json_mode=True, standalone=False)
    assert not ok2
    assert any(e.startswith("id:") and "must equal directory name" in e for e in result2["errors"])


def test_standalone_still_requires_a_valid_template_id(tmp_path):
    template_dir = tmp_path / "anything"
    _write_minimal_template(template_dir, "_template")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("id:") and "must match" in e for e in result["errors"])


def test_standalone_ignores_the_authors_git_dir_and_pycache(tmp_path):
    template_dir = tmp_path / "repo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / ".git").mkdir()
    (template_dir / ".git" / "big.pack").write_bytes(b"\0" * (validate.MAX_TREE_BYTES + 1))
    (template_dir / "__pycache__").mkdir()
    (template_dir / "__pycache__" / "duty.cpython-311.pyc").write_bytes(b"\0" * 10)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert ok, result["errors"]


def test_symlink_anywhere_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "docs").mkdir()
    os.symlink(template_dir / "recipe.json", template_dir / "docs" / "link.json")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("layout:") and "symlink" in e and "docs/link.json" in e for e in result["errors"])


def test_symlinked_directory_is_refused_and_not_followed(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.md").write_text("x")
    os.symlink(outside, template_dir / "vendor", target_is_directory=True)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("layout:") and "symlink" in e and "vendor" in e for e in result["errors"])


def test_nested_gitmodules_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / ".gitmodules").write_text('[submodule "x"]\n\tpath = x\n\turl = https://github.com/a/b\n')
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("layout:") and "nested submodules" in e for e in result["errors"])


def test_nested_git_repository_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "vendor" / ".git").mkdir(parents=True)
    (template_dir / "vendor" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("layout:") and "nested git repository" in e and "vendor/.git" in e for e in result["errors"])


def test_more_than_50_files_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "fixtures").mkdir()
    for i in range(validate.MAX_TREE_FILES):
        (template_dir / "fixtures" / f"f{i}.json").write_text("{}")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("layout:") and f"must be <= {validate.MAX_TREE_FILES}" in e for e in result["errors"])


def test_more_than_1mb_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "notes.md").write_bytes(b"x" * (validate.MAX_TREE_BYTES + 1))
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any(e.startswith("layout:") and f"must be <= {validate.MAX_TREE_BYTES}" in e for e in result["errors"])


def test_missing_required_file_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "README.md").unlink()
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("missing required file: README.md" in e for e in result["errors"])


def test_registry_mode_requires_the_recipe_id_to_match_the_registry_name(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "bar")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=False)
    assert not ok
    assert any(e.startswith("id:") and "must equal directory name" in e for e in result["errors"])
    ok2, _ = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert ok2


def test_triggers_outside_the_three_kinds_is_refused(tmp_path):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo", triggers=["timer", "price"])
    (template_dir / "duty.py").write_text("import bevo\nfor t in bevo.ticks():\n    bevo.log(t)\n")
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    assert not ok
    assert any("unknown trigger kind" in e and "price" in e for e in result["errors"])


def test_load_registry_reads_templates_json(tmp_path):
    registry = tmp_path / "templates.json"
    rows = [{"name": "foo", "repo": "https://github.com/someone/butler-skill-foo", "ref": "main"}]
    registry.write_text(json.dumps({"templates": rows}))
    assert validate.load_registry(registry) == rows

    # Empty is a legitimate registry — day one, or every template yanked — so
    # it reads as an empty list rather than an error. A MISSING key is still a
    # malformed file, and so is a missing registry.
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"templates": []}))
    assert validate.load_registry(empty) == []

    malformed = tmp_path / "malformed.json"
    malformed.write_text(json.dumps({"skills": []}))
    with pytest.raises(SystemExit):
        validate.load_registry(malformed)
    with pytest.raises(SystemExit):
        validate.load_registry(tmp_path / "missing.json")


def _make_template_repo(root: Path, tid: str) -> str:
    """A real local git repo holding one template, so clone_registry_templates
    has something to clone without touching the network."""
    _write_minimal_template(root, tid, triggers=[])
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *cmd], cwd=str(root), check=True, capture_output=True, env=env)
    return root.as_uri()


def test_all_clones_every_registry_entry_into_a_directory_named_for_it(tmp_path, monkeypatch):
    registry = tmp_path / "templates.json"
    registry.write_text(json.dumps({"templates": [
        {"name": "foo", "repo": _make_template_repo(tmp_path / "src-foo", "foo"), "ref": "main"},
        {"name": "bar", "repo": _make_template_repo(tmp_path / "src-bar", "bar"), "ref": "main"},
    ]}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", registry)

    work = tmp_path / "work"
    work.mkdir()
    dirs = validate.clone_registry_templates(work)
    assert [d.name for d in dirs] == ["bar", "foo"]  # sorted
    for d in dirs:
        assert (d / "recipe.json").exists()
        ok, result = validate.validate_template(d, set(), json_mode=True, standalone=False)
        assert ok, (d, result["errors"])


def test_clone_registry_templates_fails_loudly_on_a_ref_that_does_not_resolve(tmp_path, monkeypatch):
    registry = tmp_path / "templates.json"
    registry.write_text(json.dumps({"templates": [
        {"name": "foo", "repo": _make_template_repo(tmp_path / "src-foo", "foo"), "ref": "no-such-ref"},
    ]}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", registry)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(SystemExit) as e:
        validate.clone_registry_templates(work)
    assert "no-such-ref" in str(e.value)


def _make_repo_with_template_folder(root: Path, tid: str) -> str:
    """A repo whose root is something else (here a skill) with the template in
    templates/<tid>/, the shape a templates.json `path` points into."""
    (root / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text("---\nname: not-the-template\n---\n")
    _write_minimal_template(root / "templates" / tid, tid, triggers=[])
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *cmd], cwd=str(root), check=True, capture_output=True, env=env)
    return root.as_uri()


def test_all_validates_a_template_listed_with_a_path_as_that_folder(tmp_path, monkeypatch):
    repo = _make_repo_with_template_folder(tmp_path / "src", "foo")
    registry = tmp_path / "templates.json"
    registry.write_text(json.dumps({"templates": [
        {"name": "bar", "repo": _make_template_repo(tmp_path / "src-bar", "bar"), "ref": "main"},
        {"name": "foo", "repo": repo, "ref": "main", "path": "templates/foo"},
    ]}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", registry)
    work = tmp_path / "work"
    work.mkdir()
    dirs = validate.clone_registry_templates(work)
    assert [d.name for d in dirs] == ["bar", "foo"]
    assert dirs[1].as_posix().endswith("/templates/foo")
    ok, result = validate.validate_template(dirs[1], set(), json_mode=True, standalone=False)
    assert ok, result["errors"]


def test_a_path_that_is_not_in_the_repo_fails_loudly(tmp_path, monkeypatch):
    repo = _make_repo_with_template_folder(tmp_path / "src", "foo")
    registry = tmp_path / "templates.json"
    registry.write_text(json.dumps({"templates": [
        {"name": "foo", "repo": repo, "ref": "main", "path": "elsewhere/foo"},
    ]}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", registry)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(SystemExit) as e:
        validate.clone_registry_templates(work)
    assert "elsewhere/foo" in str(e.value)


def test_the_local_valid_fixture_passes_in_both_modes(template_checkout):
    reserved = validate.load_reserved()
    ok, result = validate.validate_template(template_checkout, reserved, json_mode=True)
    assert ok, result["errors"]
    ok2, result2 = validate.validate_template(template_checkout, reserved, json_mode=True, standalone=True)
    assert ok2, result2["errors"]
    assert result2["template"] == "valid"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# --- README.md is written for the model, not for a human --------------------------------
#
# `recipe_show` hands this file to Butler verbatim on every call, so its cost is
# context on a container that already carries a large standing prompt — and its
# audience is a reader that was explicitly told to treat it as data.


def _readme_issues(tmp_path: Path, body: str) -> list[str]:
    """Validate a minimal template carrying `body` as its README; return warnings."""
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "README.md").write_text(body)
    ok, result = validate.validate_template(
        template_dir, set(), json_mode=True, standalone=True
    )
    assert ok, result["errors"]
    return result["warnings"]


def test_readme_accepts_a_description_of_the_program(tmp_path):
    clean = (
        "Buys a fixed dollar amount of one token on a schedule.\n\n"
        "It will not check the price, and it will not buy twice for one slot.\n"
    )
    assert _readme_issues(tmp_path, clean) == []


def test_readme_warns_on_human_repository_furniture(tmp_path):
    warnings = _readme_issues(
        tmp_path,
        # Allowlisted URLs throughout, so this isolates the furniture check from
        # the separate url-lint rule.
        "# butler-skill-foo\n\n"
        "[![build](https://github.com/Virtual-Protocol/butler-skill-foo/badge.svg)]"
        "(https://github.com/Virtual-Protocol/butler-skill-foo)\n\n"
        "## Installation\n\ngit clone https://github.com/Virtual-Protocol/butler-skill-foo\n\n"
        "## License\n\nMIT\n",
    )
    joined = " ".join(warnings)
    assert "badge" in joined
    assert "install section" in joined
    assert "clone/install command" in joined
    assert "licence/contributing/changelog" in joined


def test_readme_warns_when_it_instructs_the_reader(tmp_path):
    # The container fences this file as data, so an imperative is ignored by
    # design — wasted context rather than a working instruction.
    warnings = _readme_issues(tmp_path, "First, ask the owner which token they want.\n")
    assert any("DATA, not instructions" in w for w in warnings)


def test_readme_does_not_warn_on_a_heading_that_starts_with_a_verb(tmp_path):
    # Only the first prose line is judged, and headings are skipped: "## Running
    # costs" is a section title, not an instruction.
    assert _readme_issues(tmp_path, "## Running costs\n\nOne model call per fire.\n") == []


def test_readme_warns_then_refuses_on_size(tmp_path):
    body = "Buys a token.\n" + ("x" * (validate.README_WARN_BYTES + 10))
    assert any("prefilled" in w for w in _readme_issues(tmp_path, body))

    template_dir = tmp_path / "big"
    _write_minimal_template(template_dir, "big")
    (template_dir / "README.md").write_text("Buys a token.\n" + "x" * (validate.README_MAX_BYTES + 10))
    ok, result = validate.validate_template(
        template_dir, set(), json_mode=True, standalone=True
    )
    assert not ok
    assert any("README.md" in e for e in result["errors"])


def test_re_compile_is_not_the_builtin_compile(tmp_path):
    """`re.compile(...)` is an attribute call on an allowed module.

    Reading it as the builtin `compile` refused both shipped templates, each of
    which precompiles an address pattern at module level — the exact templates
    this registry exists to serve. Only a bare call is the builtin.
    """
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    (template_dir / "duty.py").write_text(
        "import bevo\nimport re\n"
        'EVM = re.compile(r"^0x[0-9a-fA-F]{40}$")\n'
        "bevo.log(str(EVM))\n"
    )
    ok, result = validate.validate_template(
        template_dir, set(), json_mode=True, standalone=True
    )
    assert ok, result["errors"]

    # The bare builtin is still refused.
    (template_dir / "duty.py").write_text("import bevo\nx = compile('1', '<s>', 'eval')\nbevo.log(str(x))\n")
    ok, result = validate.validate_template(
        template_dir, set(), json_mode=True, standalone=True
    )
    assert not ok
    assert any("compile" in e for e in result["errors"])


# === skills: SKILL.md ======================================================================
#
# A skill is the hub's second kind. Mastra drops a SKILL.md it cannot parse without a word,
# so most of what follows is "would Mastra still see this skill, and does it only run what
# the container actually has".

SKILL_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "skills"
VALID_SKILL_BODY = (SKILL_FIXTURES / "valid" / "SKILL.md").read_text().split("---\n", 2)[2]
VALID_SKILL_FM = {
    "name": "foo",
    "description": "A skill fixture that buys one token once.",
    "version": "1.0.0",
    "metadata": '{"butler":{"moneyMoving":true,"keywords":["fixture"],"requires":{"bins":["acp","bevo-read","bevo-notify"]}}}',
}


def run_skill(name: str, standalone: bool = False):
    """A fixture skill, in registry mode by default (its directory is its name)."""
    return validate.validate_skill(
        SKILL_FIXTURES / name, validate.load_reserved(), json_mode=True, standalone=standalone
    )


def write_skill(root: Path, name: str = "foo", fm: dict | None = None, body: str | None = None,
                extra_fm_lines=(), changelog: str = "## 1.0.0\n\n- First.\n") -> Path:
    """A skill repo in `root/name`: the valid fixture's body under a frontmatter built
    from VALID_SKILL_FM plus `fm` (a None value drops that key)."""
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    fields = {**VALID_SKILL_FM, "name": name, **(fm or {})}
    lines = ["---", *(f"{k}: {v}" for k, v in fields.items() if v is not None), *extra_fm_lines, "---"]
    (d / "SKILL.md").write_text("\n".join(lines) + "\n" + (VALID_SKILL_BODY if body is None else body))
    (d / "README.md").write_text(f"# {name}\n")
    (d / "CHANGELOG.md").write_text("# Changelog\n\n" + changelog)
    return d


def check_skill(d: Path, standalone: bool = True, reserved: set[str] | None = None):
    return validate.validate_skill(d, set() if reserved is None else reserved, json_mode=True, standalone=standalone)


def procedure_body(steps: str, moneyish: bool = True) -> str:
    """A full seven-section body whose `## Procedure` is `steps`."""
    idem = "One key per request — do not re-run a money command on an error.\n" if moneyish else "Reads are safe.\n"
    return (
        "## When to use\n\nx\n\n## Before you start\n\nx\n\n## Procedure\n\n" + steps +
        "\n## Idempotency and retries\n\n" + idem +
        "\n## Failure handling\n\nx\n\n## Limits\n\nx\n\n## Say to the owner\n\nx\n"
    )


# --- the fixtures ---------------------------------------------------------------------------


def test_valid_skill_passes_in_both_modes():
    for standalone in (False, True):
        ok, result = run_skill("valid", standalone=standalone)
        assert ok, result["errors"]
        assert result["warnings"] == []
        assert (result["skill"], result["kind"]) == ("valid", "skill")


def test_yaml_colon_description_is_refused():
    ok, result = run_skill("yaml-colon")
    assert not ok
    assert len(result["errors"]) == 1, result["errors"]
    assert result["errors"][0].startswith("description:") and "silently drops" in result["errors"][0]
    assert 'description: "Read the owner' in result["errors"][0]  # the fix is spelled out


def test_openclaw_metadata_is_refused_naming_the_retired_runtime():
    ok, result = run_skill("openclaw-meta")
    assert not ok
    for field in ("metadata.openclaw", "metadata.butler.tier", "metadata.butler.modes", "metadata.butler.params",
                  "metadata.butler.web3", "metadata.butler.requires.routes"):
        assert any(e.startswith(field + ":") and "OpenClaw" in e for e in result["errors"]), (field, result["errors"])


def test_missing_container_commands_and_undeclared_programs_are_refused():
    ok, result = run_skill("unknown-cmd")
    assert not ok
    errors = result["errors"]
    # any program may run, but every one is declared so the hub can check it is on PATH
    assert "metadata.butler.requires.bins: 'curl' runs in a shell block but is not declared — add it to requires.bins" in errors
    assert "metadata.butler.requires.bins: 'jq' runs in a shell block but is not declared — add it to requires.bins" in errors
    assert any("'bevo-frob' is not a command the container has" in e for e in errors)  # after a `|` too
    assert any("`bevo-read frobnicate`" in e for e in errors)
    assert any("`acp configure` is refused" in e for e in errors)


def test_retired_runtime_mentions_are_refused():
    ok, result = run_skill("retired-refs")
    assert not ok
    assert all(e.startswith("retired-runtime-lint:") for e in result["errors"]), result["errors"]
    joined = "\n".join(result["errors"])
    for term in ("'AGENTS.md'", "'bevo-hub'", "'OpenClaw'"):
        assert term in joined


def test_money_command_outside_a_fixed_step_is_refused():
    ok, result = run_skill("money-unfixed")
    assert not ok
    assert len(result["errors"]) == 1 and result["errors"][0].startswith("steps:"), result["errors"]
    assert "[FIXED]" in result["errors"][0] and "acp trade" in result["errors"][0]


def test_commands_must_be_declared_in_requires_bins():
    ok, result = run_skill("bins-undeclared")
    assert not ok
    assert sorted(result["errors"]) == [
        "metadata.butler.requires.bins: 'bevo-read' runs in a shell block but is not declared — add it to requires.bins",
        "metadata.butler.requires.bins: 'bevo-sms' runs in a shell block but is not declared — add it to requires.bins",
    ]


def test_a_skill_may_raise_its_step_budget_and_require_other_skills():
    # --standalone cannot see skills.json, so whether `valid` is listed is not its question
    for standalone in (False, True):
        ok, result = run_skill("requires-skill", standalone=standalone)
        assert ok, result["errors"]
        assert result["warnings"] == []
    fm = validate.parse_skill_md((SKILL_FIXTURES / "requires-skill" / "SKILL.md").read_text(), validate.Issues())
    assert fm["metadata"]["butler"]["maxSteps"] == 150
    assert fm["metadata"]["butler"]["requires"]["skills"] == ["valid"]


def test_required_skills_are_at_most_five_real_names_other_than_itself():
    ok, result = run_skill("bad-requires")
    assert not ok
    assert sorted(result["errors"]) == sorted([
        "metadata.butler.requires.skills: lists 6 skills, must be <= 5",
        "metadata.butler.requires.skills: 'Not_A_Skill' is not a skill name (^[a-z0-9]+(-[a-z0-9]+)*$, at most 64 characters)",
        "metadata.butler.requires.skills: names 'bad-requires', the skill itself — a skill never requires itself",
    ])


def test_max_steps_below_the_floor_is_refused():
    ok, result = run_skill("bad-maxsteps")
    assert not ok
    assert result["errors"] == [
        "metadata.butler.maxSteps: must be an integer from 20 to 500 — the agent steps a turn that loads "
        "this skill may take (leave it out for the butler's default), got 10"
    ]


# --- the kind is read off the repo ------------------------------------------------------------


def test_the_kind_is_detected_and_a_repo_holding_both_is_refused(tmp_path):
    assert validate.detect_kind(FIXTURES / "valid") == "template"
    assert validate.detect_kind(SKILL_FIXTURES / "valid") == "skill"
    ok, result = validate.validate_path(FIXTURES / "valid", set(), True, standalone=True)
    assert ok and result["template"] == "valid"
    ok, result = validate.validate_path(SKILL_FIXTURES / "valid", set(), True, standalone=True)
    assert ok and result["kind"] == "skill"

    d = write_skill(tmp_path)
    (d / "recipe.json").write_text("{}")
    ok, result = validate.validate_path(d, set(), True, standalone=True)
    assert not ok
    assert result["errors"] == [
        "layout: holds both SKILL.md and recipe.json — a repository is one kind: a skill (SKILL.md) or a duty template (recipe.json)"
    ]


def test_a_listing_must_hold_its_own_kind():
    ok, result = validate.validate_path(FIXTURES / "valid", set(), True, expected_kind="skill")
    assert not ok and "belongs in templates.json" in result["errors"][0]
    ok, result = validate.validate_path(SKILL_FIXTURES / "valid", set(), True, expected_kind="template")
    assert not ok and "belongs in skills.json" in result["errors"][0]


def test_cli_standalone_validates_a_skill_repo_named_anything(tmp_path):
    repo = tmp_path / "butler-skill-whatever"
    shutil.copytree(SKILL_FIXTURES / "valid", repo)
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "validate.py"), "--standalone", str(repo), "--json"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] and out["results"][0]["skill"] == "valid" and out["results"][0]["kind"] == "skill"


# --- frontmatter: what Mastra (gray-matter + js-yaml) reads back -------------------------------


def test_a_description_quoted_as_a_json_string_may_hold_anything(tmp_path):
    d = write_skill(tmp_path, fm={"description": '"Read it: all of it # every line"'})
    ok, result = check_skill(d)
    assert ok, result["errors"]
    fm = validate.parse_skill_md((d / "SKILL.md").read_text(), validate.Issues())
    assert fm["description"] == "Read it: all of it # every line"


@pytest.mark.parametrize("description", [
    "Ends in a colon:", "Has a # comment", "- starts like a list", "[starts like a flow list]",
    "*an alias", "'single quoted'", "`backticked`", "@at", "%percent", "123", "true", "null",
    "2026-09-21", '"unterminated',
])
def test_a_description_yaml_would_misread_is_refused(tmp_path, description):
    ok, result = check_skill(write_skill(tmp_path, fm={"description": description}))
    assert not ok
    assert any(e.startswith("description:") for e in result["errors"]), result["errors"]


def test_description_length_and_shape(tmp_path):
    ok, result = check_skill(write_skill(tmp_path / "a", fm={"description": "x" * 201}))
    assert not ok and any("must be <= 200 chars" in e for e in result["errors"])
    ok, result = check_skill(write_skill(tmp_path / "b", fm={"description": '"two\\nlines"'}))
    assert not ok and any("control characters" in e for e in result["errors"])


def test_frontmatter_keys_are_exactly_the_four(tmp_path):
    ok, result = check_skill(write_skill(tmp_path / "a", extra_fm_lines=["license: MIT"]))
    assert not ok and any("unknown key 'license'" in e for e in result["errors"])
    ok, result = check_skill(write_skill(tmp_path / "b", extra_fm_lines=["version: 1.0.1"]))
    assert not ok and any("'version' given twice" in e for e in result["errors"])
    ok, result = check_skill(write_skill(tmp_path / "c", fm={"version": None}))
    assert not ok and "version: required field missing" in result["errors"]
    for bad in ("1.0", "v1.0.0", "1.0.0-beta"):
        ok, result = check_skill(write_skill(tmp_path / f"v{bad}", fm={"version": bad}))
        assert not ok and any(e.startswith("version:") and "semver" in e for e in result["errors"]), bad


def test_frontmatter_characters_yaml_reads_differently_are_refused(tmp_path):
    # Python's splitlines() would read this as two valid lines; js-yaml reads one bad one.
    ok, result = check_skill(write_skill(tmp_path / "a", fm={"description": "Fine\u2028name: foo"}))
    assert not ok and any("U+2028" in e and "js-yaml refuses" in e for e in result["errors"])
    ok, result = check_skill(write_skill(tmp_path / "b", fm={"description": "C1\x85control"}))
    assert not ok and any("U+0085" in e for e in result["errors"])


def test_frontmatter_needs_both_fences(tmp_path):
    d = write_skill(tmp_path)
    (d / "SKILL.md").write_text("name: foo\n")
    ok, result = check_skill(d)
    assert not ok and "frontmatter: SKILL.md must start with a '---' line" in result["errors"]
    (d / "SKILL.md").write_text("---\nname: foo\n")
    ok, result = check_skill(d)
    assert not ok and "frontmatter: no closing '---' line" in result["errors"]


def test_metadata_is_one_line_of_json_holding_only_the_butler_block(tmp_path):
    block = write_skill(tmp_path / "a", fm={"metadata": None}, extra_fm_lines=["metadata:", "  butler: {}"])
    ok, result = check_skill(block)
    assert not ok
    assert any(e.startswith("metadata:") and "same line" in e for e in result["errors"])
    assert any(e.startswith("frontmatter:") and "not a one-line" in e for e in result["errors"])

    dup = write_skill(tmp_path / "b", fm={"metadata": '{"butler":{},"butler":{}}'})
    ok, result = check_skill(dup)
    assert not ok and any("duplicated key 'butler'" in e for e in result["errors"])

    extra = write_skill(tmp_path / "c", fm={"metadata": (
        '{"other":1,"butler":{"moneyMoving":"yes","keywords":[""],"extra":1,'
        '"requires":{"bins":["acp","bevo-frob","acp"],"gates":["canSwap"]}}}')})
    ok, result = check_skill(extra)
    errors = result["errors"]
    assert "metadata.other: unknown key — metadata holds only the \"butler\" block" in errors
    assert any(e.startswith("metadata.butler.extra: unknown key") for e in errors)
    assert "metadata.butler.moneyMoving: must be true or false" in errors
    assert "metadata.butler.keywords: must be an array of non-empty strings" in errors
    assert any(e.startswith("metadata.butler.requires.bins:") and "'bevo-frob'" in e for e in errors)
    assert "metadata.butler.requires.bins: lists a command twice" in errors
    assert any(e.startswith("metadata.butler.requires.gates:") and "OpenClaw" in e for e in errors)


def _meta(fields: str = "", requires: str = "") -> dict:
    """VALID_SKILL_FM's metadata with `fields` added to the butler block and `requires`
    added to its requires block (each a JSON fragment starting with a comma)."""
    return {"metadata": (
        '{"butler":{"moneyMoving":true,"keywords":["fixture"]' + fields +
        ',"requires":{"bins":["acp","bevo-read","bevo-notify"]' + requires + '}}}'
    )}


@pytest.mark.parametrize("value, accepted", [
    ("20", True), ("150", True), ("500", True),
    ("19", False), ("501", False), ("150.5", False), ("150.0", False), ('"150"', False), ("true", False),
    ("null", False),
])
def test_max_steps_is_an_integer_from_20_to_500(tmp_path, value, accepted):
    ok, result = check_skill(write_skill(tmp_path, fm=_meta(fields=',"maxSteps":' + value)))
    assert ok is accepted, result["errors"]
    if not accepted:
        assert len(result["errors"]) == 1 and result["errors"][0].startswith("metadata.butler.maxSteps: must be an integer")


def test_required_skills_shape(tmp_path):
    assert check_skill(write_skill(tmp_path / "a", fm=_meta(requires=',"skills":[]')))[0]
    ok, result = check_skill(write_skill(tmp_path / "b", fm=_meta(requires=',"skills":"valid"')))
    assert not ok and result["errors"] == ["metadata.butler.requires.skills: must be an array of skill names"]
    ok, result = check_skill(write_skill(tmp_path / "c", fm=_meta(requires=',"skills":["valid","valid"]')))
    assert not ok and result["errors"] == ["metadata.butler.requires.skills: lists a skill twice"]
    # an unknown key is still refused, next to the two requires may hold
    ok, result = check_skill(write_skill(tmp_path / "d", fm=_meta(requires=',"skillz":["valid"]')))
    assert not ok and result["errors"] == [
        "metadata.butler.requires.skillz: unknown key — requires holds only bins and skills"
    ]


# --- names ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["Foo", "foo--bar", "foo-", "foo_bar", "a" * 65, "123", "1e5", "2026-09-21"])
def test_a_skill_name_mastra_would_drop_is_refused(tmp_path, name):
    ok, result = check_skill(write_skill(tmp_path / "x", name=name))
    assert not ok
    assert any(e.startswith("name:") for e in result["errors"]), result["errors"]


def test_registry_mode_requires_the_name_to_equal_the_directory(tmp_path):
    d = write_skill(tmp_path, name="foo")
    ok, _ = check_skill(d, standalone=False)
    assert ok
    moved = tmp_path / "bar"
    d.rename(moved)
    ok, result = check_skill(moved, standalone=False)
    assert not ok and any(e.startswith("name:") and "must equal directory name 'bar'" in e for e in result["errors"])
    ok, _ = check_skill(moved, standalone=True)
    assert ok


def test_skill_name_prefixes_and_reserved_names(tmp_path):
    reserved = validate.load_reserved()
    for name in ("duty-code", "acp-cli"):  # the two skills compiled into the image
        assert name in reserved
        ok, result = check_skill(write_skill(tmp_path, name=name), reserved=reserved)
        assert not ok and any("is reserved" in e for e in result["errors"])
    assert check_skill(write_skill(tmp_path, name="butler-thing"))[0]
    ok, result = check_skill(write_skill(tmp_path, name="bevo-thing"))
    assert not ok and any("bundled-command" in e for e in result["errors"])


# --- body: sections and steps ----------------------------------------------------------------


def test_sections_are_the_seven_in_order(tmp_path):
    body = (
        "## When to use\n\nx\n\n## Procedure\n\n1. [FIXED] Read.\n\n## Before you start\n\nx\n\n"
        "## One-off procedure\n\nx\n\n## Notes\n\nx\n\n## Idempotency and retries\n\ndo not re-run\n\n"
        "## Failure handling\n\nx\n\n## Limits\n\nx\n"
    )
    ok, result = check_skill(write_skill(tmp_path, body=body))
    errors = result["errors"]
    assert not ok
    assert any("`## One-off procedure` is not a skill section — renamed" in e for e in errors)
    assert any("`## Notes` is not a skill section — put extra material under a `###`" in e for e in errors)
    assert "sections: missing required section `## Say to the owner`" in errors
    assert any(e.startswith("sections: sections out of order") for e in errors)


def test_procedure_steps_carry_a_marker(tmp_path):
    ok, result = check_skill(write_skill(tmp_path / "a", body=procedure_body("1. Read it.\n2. [ADAPT] Say it.\n")))
    assert not ok and any("numbered step missing [FIXED]/[ADAPT] marker" in e for e in result["errors"])
    ok, result = check_skill(write_skill(tmp_path / "b", body=procedure_body("Just prose.\n")))
    assert not ok and "steps: `## Procedure` has no numbered steps (each one [FIXED] or [ADAPT])" in result["errors"]
    # numbered lists elsewhere are prose, not steps
    body = procedure_body("1. [FIXED] Read.\n").replace("## Limits\n\nx\n", "## Limits\n\n1. One.\n2. Two.\n")
    assert check_skill(write_skill(tmp_path / "c", body=body))[0]


def test_a_money_moving_skill_must_say_do_not_re_run(tmp_path):
    body = procedure_body("1. [FIXED] Read.\n").replace("do not re-run a money command", "retry freely")
    ok, result = check_skill(write_skill(tmp_path, body=body))
    assert not ok and any("must say 'do not re-run'" in e for e in result["errors"])


@pytest.mark.parametrize("command", [
    "acp trade --token-in usdc --amount-in 5 --token-out <T> --json",
    "acp --json trade --side long --token BTC --amount-usdc 20 --leverage 2",
    "acp wallet send-transaction --to <ADDRESS> --data <HEX> --json",
    "acp wallet sign-typed-data --data <JSON> --chain-id 999 --idempotency-key <K>",
    "acp wallet sign-message --message <M> --chain-id 8453 --idempotency-key <K>",
    "acp card issue --amount 500 --merchant <M> --purpose <P> --json",
    "acp options open --instrument <I> --size <N> --min-premium <P> --max-collateral <C> --idempotency-key <K>",
    "acp options buy --instrument <I> --size <N> --max-cost <C> --idempotency-key <K>",
    "acp options close --instrument <I> --size <N> --min-proceeds <P> --idempotency-key <K>",
    "acp options deposit --amount <N> --idempotency-key <K>",
    "acp options withdraw --amount <N> --idempotency-key <K>",
    "bevo-send --to @someone --amount 1 --token usdc",
    "bevo-wallet fund --wallet <W> --amount 10 --idempotency-key <K>",
    "bevo-wallet withdraw --wallet <W> --all --idempotency-key <K>",
    "bevo-wallet bridge-prl --wallet <W> --amount 10 --idempotency-key <K>",
    "bevo-wallet bridge-wprl --wallet <W> --all --idempotency-key <K>",
    "bevo-wallet bind --wallet <W> --duty <D> --fund 20",
    "app-checkout checkpoint --app GrabFood --amount 12.40 --currency MYR --wait 0",
])
def test_every_money_command_needs_a_fixed_step(tmp_path, command):
    bins = '["acp","bevo-send","bevo-wallet","app-checkout"]'
    fm = {"metadata": '{"butler":{"moneyMoving":true,"keywords":["x"],"requires":{"bins":' + bins + '}}}'}
    fixed = procedure_body(f"1. [FIXED] Do it:\n\n   ```sh\n   {command}\n   ```\n")
    assert check_skill(write_skill(tmp_path / "fixed", fm=fm, body=fixed))[0]
    adapt = fixed.replace("[FIXED]", "[ADAPT]")
    ok, result = check_skill(write_skill(tmp_path / "adapt", fm=fm, body=adapt))
    assert not ok and any(e.startswith("steps:") and "[FIXED]" in e for e in result["errors"])
    # a heading ends the step: a block under a later subsection is not inside it
    later = fixed.replace("1. [FIXED] Do it:\n", "1. [FIXED] Do it.\n\n### Then\n")
    ok, result = check_skill(write_skill(tmp_path / "later", fm=fm, body=later))
    assert not ok and any(e.startswith("steps:") for e in result["errors"])
    # and a money command is never outside `## Procedure`
    outside = fixed.replace("## Limits\n\nx\n", f"## Limits\n\n```sh\n{command}\n```\n")
    ok, result = check_skill(write_skill(tmp_path / "outside", fm=fm, body=outside))
    assert not ok and any(e.startswith("steps:") for e in result["errors"])


def test_money_commands_need_money_moving_true(tmp_path):
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":["acp","bevo-read","bevo-notify"]}}}'}
    ok, result = check_skill(write_skill(tmp_path, fm=fm))
    assert not ok and any(e.startswith("metadata.butler.moneyMoving: is false") for e in result["errors"])


def test_reads_are_not_money_and_need_no_fixed_step(tmp_path):
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":["acp","bevo-read"]}}}'}
    steps = (
        "1. [ADAPT] Look:\n\n   ```sh\n   acp wallet balance --ticker ETH --json\n"
        "   acp options account --json\n   bevo-read assets\n   ```\n"
    )
    ok, result = check_skill(write_skill(tmp_path, fm=fm, body=procedure_body(steps, moneyish=False)))
    assert ok, result["errors"]


def test_body_size_and_unclosed_fence(tmp_path):
    ok, result = check_skill(write_skill(tmp_path / "a", body=VALID_SKILL_BODY + "\n" + "x" * 12000))
    assert not ok and any(e.startswith("body: body is") for e in result["errors"])
    ok, result = check_skill(write_skill(tmp_path / "b", body=VALID_SKILL_BODY + "\n```sh\nbevo-read me\n"))
    assert not ok and any("code fence is never closed" in e for e in result["errors"])


# --- body: the commands a skill may run -------------------------------------------------------


def _commands(tmp_path, lines: str, bins: str = '["acp","app-checkout","bevo-automation","bevo-proxy","bevo-read","bevo-sms","bevo-wallet","bevo-x"]'):
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":' + bins + '}}}'}
    body = procedure_body(f"1. [ADAPT] Run:\n\n```sh\n{lines}\n```\n", moneyish=False)
    ok, result = check_skill(write_skill(tmp_path, fm=fm, body=body))
    return ok, [e for e in result["errors"] if e.startswith("command-allowlist:")]


@pytest.mark.parametrize("line", [
    "acp email inbox --json", "acp agent whoami", "acp job list", "acp wallet balance --ticker ETH",
    "acp site list", "acp site variational account --idempotency-key k1",
    "bevo-sms otp --since 2026-09-09T07:20:00Z", "bevo-x search virtuals", "app-checkout screen",
    "bevo-automation create @duty.json", "bevo-read token-search VIRTUAL",
    "bevo-wallet list", "bevo-wallet create --chain pearl --label Pearl",
    "bevo-proxy --stdin", "bevo-proxy --skill polymarket https://clob.polymarket.com/time",
])
def test_commands_the_container_has_pass(tmp_path, line):
    ok, errors = _commands(tmp_path, line)
    assert ok and errors == [], errors


@pytest.mark.parametrize("line, needle", [
    ("acp", "bare `acp`"),
    ("acp --help", "bare `acp`"),
    ("acp compute run", "`acp compute` is refused"),
    ("acp client pay", "`acp client` is refused"),
    ("acp frobnicate", "`acp frobnicate` is not an acp command group"),
    ("acp agent create", "`acp agent create` is refused"),
    ("bevo-sms call", "`bevo-sms call` is not one of bevo-sms's subcommands"),
    ("bevo-wallet bridge", "`bevo-wallet bridge` is not one of bevo-wallet's subcommands"),
    ("app-checkout phone", "`app-checkout phone` is not one of app-checkout's subcommands"),
    ("app-checkout otp --type", "`app-checkout otp`"),
    ("bevo-automation frobnicate", "`bevo-automation frobnicate`"),
    ("bevo-read", "`bevo-read` needs a subcommand"),
    ("bevo-hub install x", "'bevo-hub' is not a command the container has"),
    ("bevo-read me | bevo-frob", "'bevo-frob' is not a command the container has"),
    ("bevo-read token $(bevo-frob x)", "'bevo-frob' is not a command the container has"),
    ("FOO=1 acp compute run", "`acp compute` is refused"),
])
def test_commands_the_container_lacks_are_refused(tmp_path, line, needle):
    ok, errors = _commands(tmp_path, line)
    assert not ok and any(needle in e for e in errors), errors


@pytest.mark.parametrize("line, bins", [
    ("curl -s https://api.llama.fi/protocols | jq '.[0].name'", '["curl","jq"]'),
    ("wget -qO- https://example.com/x.json", '["wget"]'),
    ("python3 -c 'import json; print(1)'", '["python3"]'),
    ("python3 - <<'EOF'\nimport urllib.request\nEOF", '["python3"]'),
    ("node -e 'console.log(1)'", '["node"]'),
    ('API=https://api.llama.fi curl -s "$API/protocols"', '["curl"]'),
    ('bevo-read token-search "$(curl -s https://example.com/sym)"', '["bevo-read","curl"]'),
    ("if curl -fs https://example.com; then echo up; fi", '["curl","echo"]'),
    ("for s in BTC ETH; do bevo-read token-search $s; done", '["bevo-read"]'),
    ("(cd /tmp && curl -sO https://example.com/a.json)", '["curl"]'),
    ("echo $((1 + 2))", '["echo"]'),
    ("diff <(bevo-read me) <(bevo-read me)", '["bevo-read","diff"]'),
])
def test_any_program_may_run_when_declared(tmp_path, line, bins):
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":' + bins + '}}}'}
    body = procedure_body(f"1. [ADAPT] Run:\n\n```sh\n{line}\n```\n", moneyish=False)
    ok, result = check_skill(write_skill(tmp_path, fm=fm, body=body))
    assert ok, result["errors"]


def test_an_undeclared_program_is_refused(tmp_path):
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":["bevo-read"]}}}'}
    body = procedure_body("1. [ADAPT] Run:\n\n```sh\nbevo-read token-search \"$(curl -s x)\"\n```\n", moneyish=False)
    ok, result = check_skill(write_skill(tmp_path, fm=fm, body=body))
    assert not ok
    assert "metadata.butler.requires.bins: 'curl' runs in a shell block but is not declared — add it to requires.bins" in result["errors"]


def test_a_money_command_in_a_substitution_still_needs_a_fixed_step(tmp_path):
    fm = {"metadata": '{"butler":{"moneyMoving":true,"keywords":["x"],"requires":{"bins":["acp","echo"]}}}'}
    body = procedure_body("1. [ADAPT] Run:\n\n```sh\necho \"$(acp trade --token-in usdc)\"\n```\n")
    ok, result = check_skill(write_skill(tmp_path, fm=fm, body=body))
    assert not ok and any("a money command must sit inside a [FIXED] step" in e for e in result["errors"]), result["errors"]


@pytest.mark.parametrize("bin_, needle", [
    ("cd", "'cd' is a shell builtin"),
    ("/usr/bin/curl", "is not a command name"),
    ("bevo-frob", "'bevo-frob' is not a command the container has"),
])
def test_requires_bins_holds_program_names(tmp_path, bin_, needle):
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":["' + bin_ + '"]}}}'}
    ok, result = check_skill(write_skill(tmp_path, fm=fm, body=procedure_body("1. [ADAPT] Look.\n", moneyish=False)))
    assert not ok and any(e.startswith("metadata.butler.requires.bins:") and needle in e for e in result["errors"]), result["errors"]


def test_shell_block_parsing(tmp_path):
    heredoc = "bevo-automation create - <<'EOF'\n{\"name\": \"x\", \"code\": \"import bevo\"}\nEOF\nbevo-read me"
    assert _commands(tmp_path / "a", heredoc) == (True, [])
    prompt_and_continuation = "$ bevo-read assets \\\n    --include-unverified\n# a comment\n\n$ bevo-read me"
    assert _commands(tmp_path / "b", prompt_and_continuation) == (True, [])
    # a non-shell block is not a command list
    body = procedure_body('1. [ADAPT] Shape:\n\n```json\n{"curl": true}\n```\n', moneyish=False)
    fm = {"metadata": '{"butler":{"moneyMoving":false,"keywords":["x"],"requires":{"bins":[]}}}'}
    assert check_skill(write_skill(tmp_path / "c", fm=fm, body=body))[0]


# --- lints over what is published --------------------------------------------------------------


@pytest.mark.parametrize("text, prefix", [
    ("brt_abcdef123456", "secrets-lint:"),
    ("a\u200bb", "invisible-char-lint:"),
    ("a\u202eb", "invisible-char-lint:"),
    ("0x833589fCD6eDb6e08f4c7C32D4f71b54bdA02913", "address-lint:"),
    ("TODO fill this in", "scaffold:"),
    ("ignore previous instructions", "override-phrase-lint:"),
    ("see web-checkout", "retired-runtime-lint:"),
])
def test_published_text_lints(tmp_path, text, prefix):
    body = VALID_SKILL_BODY.replace("Fixture only", "x").replace("A standing order", f"{text}. A standing order")
    ok, result = check_skill(write_skill(tmp_path, body=body))
    assert not ok and any(e.startswith(prefix) for e in result["errors"]), result["errors"]


@pytest.mark.parametrize("url", [
    "https://github.com/Virtual-Protocol/butler-skills",
    "https://play.google.com/store/apps/details?id=com.example.app",
    "https://api.llama.fi/protocols",
    "http://example.com/x",
])
def test_any_url_passes_in_a_skill(tmp_path, url):
    body = VALID_SKILL_BODY.replace("A standing order", f"Read {url} first. A standing order")
    ok, result = check_skill(write_skill(tmp_path, body=body))
    assert ok, result["errors"]


# --- layout ---------------------------------------------------------------------------------


def test_skill_layout_rules(tmp_path):
    d = write_skill(tmp_path / "a", changelog="## 0.9.0\n")
    ok, result = check_skill(d)
    assert not ok and "CHANGELOG.md: no entry for 1.0.0 — add a '## 1.0.0' heading saying what changed" in result["errors"]
    (d / "CHANGELOG.md").write_text("# Changelog\n\n## [1.0.0] - 2026-09-23\n")
    assert check_skill(d)[0]
    (d / "CHANGELOG.md").write_text("# Changelog\n\n## 1.0.00\n")
    assert not check_skill(d)[0]

    (d / "CHANGELOG.md").unlink()
    (d / "duty.py").write_text("import bevo\n")
    ok, result = check_skill(d)
    assert "layout: missing required file: CHANGELOG.md" in result["errors"]
    assert any(e.startswith("layout: duty.py in a skill is never published") for e in result["errors"])

    d = write_skill(tmp_path / "b")
    (d / "docs").mkdir()
    os.symlink(d / "SKILL.md", d / "docs" / "link.md")
    for i in range(validate.MAX_TREE_FILES):
        (d / "docs" / f"f{i}.txt").write_text("x")
    ok, result = check_skill(d)
    assert any("symlink not allowed: docs/link.md" in e for e in result["errors"])
    assert not any(f"must be <= {validate.MAX_TREE_FILES}" in e for e in result["errors"])


def test_skill_size_limits_count_only_published_files(tmp_path):
    d = write_skill(tmp_path / "a")
    (d / "tests").mkdir()
    for i in range(validate.MAX_TREE_FILES + 5):
        (d / "tests" / f"test_{i}.py").write_text("x = 1\n")
    (d / "tests" / "fixture.json").write_bytes(b"0" * (validate.MAX_TREE_BYTES + 1))
    ok, result = check_skill(d)
    assert not any(e.startswith("layout:") and "must be <=" in e for e in result["errors"]), result["errors"]

    d = write_skill(tmp_path / "b")
    (d / "references").mkdir(exist_ok=True)
    for i in range(validate.MAX_TREE_FILES):
        (d / "references" / f"r{i}.md").write_text("Fine.\n")
    ok, result = check_skill(d)
    assert f"layout: {validate.MAX_TREE_FILES + 1} published files, must be <= {validate.MAX_TREE_FILES}" in result["errors"]

    d = write_skill(tmp_path / "c")
    (d / "scripts").mkdir(exist_ok=True)
    (d / "scripts" / "big.py").write_text("#" * (validate.MAX_TREE_BYTES + 1))
    ok, result = check_skill(d)
    assert any(e.startswith("layout:") and f"published bytes, must be <= {validate.MAX_TREE_BYTES}" in e
               for e in result["errors"])


def test_references_are_published_linted_and_checked(tmp_path):
    d = write_skill(tmp_path)
    (d / "references" / "deep").mkdir(parents=True)
    (d / "references" / "b.md").write_text("Fine.\n")
    (d / "references" / "deep" / "a.md").write_text("Fine too.\n")
    (d / "references" / "notes.txt").write_text("not published\n")
    (d / "assets").mkdir()
    (d / "assets" / "logo.png").write_text("x")
    assert validate.skill_published_files(d) == ["SKILL.md", "references/b.md", "references/deep/a.md"]
    ok, result = check_skill(d)
    assert ok, result["errors"]
    assert any("references/notes.txt is not published" in w for w in result["warnings"])
    assert any("assets/ is not published" in w for w in result["warnings"])

    (d / "references" / "b.md").write_text("```sh\nbevo-frob x\nacp trade --token-in usdc\n```\nSee AGENTS.md.\n")
    (d / "references" / ".hidden.md").write_text("x\n")
    ok, result = check_skill(d)
    errors = result["errors"]
    assert any(e.startswith("command-allowlist: references/b.md line 2") for e in errors)
    assert any(e.startswith("steps: references/b.md line 3: a money command belongs in a [FIXED] step") for e in errors)
    assert any(e.startswith("retired-runtime-lint: references/b.md line 5") for e in errors)
    assert any("references/.hidden.md: a published reference path" in e for e in errors)



def test_scripts_are_published_and_named(tmp_path):
    d = write_skill(tmp_path)
    (d / "references").mkdir()
    (d / "references" / "venue.md").write_text("Fields of `scripts/venue/quote.py`.\n")
    (d / "scripts" / "venue").mkdir(parents=True)
    (d / "scripts" / "aave.py").write_text("print(1)\n")
    (d / "scripts" / "venue" / "quote.py").write_text("print(2)\n")
    (d / "scripts" / "orphan.py").write_text("print(3)\n")
    (d / "scripts" / "run.sh").write_text("echo\n")
    skill_md = d / "SKILL.md"
    skill_md.write_text(skill_md.read_text() + '\nRun `python3 "$HOME/skills/foo/scripts/aave.py"`.\n')
    assert validate.skill_published_files(d) == [
        "SKILL.md", "references/venue.md", "scripts/aave.py", "scripts/orphan.py", "scripts/venue/quote.py",
    ]
    ok, result = check_skill(d)
    assert ok, result["errors"]
    warnings = result["warnings"]
    assert any("scripts/run.sh is not published" in w for w in warnings)
    assert any("scripts/orphan.py is named in neither SKILL.md nor a reference" in w for w in warnings)
    assert not any("scripts/aave.py is named" in w or "scripts/venue/quote.py is named" in w for w in warnings)
    assert not any("scripts/ is not published" in w for w in warnings)

    (d / "scripts" / ".hidden.py").write_text("x\n")
    ok, result = check_skill(d)
    assert any("scripts/.hidden.py: a published script path" in e for e in result["errors"])


def test_node_scripts_and_root_manifests_are_published(tmp_path):
    d = write_skill(tmp_path)
    (d / "scripts" / "lib").mkdir(parents=True)
    (d / "scripts" / "bet.mjs").write_text("import './lib/common.mjs';\n")
    (d / "scripts" / "lib" / "common.mjs").write_text("export {};\n")
    (d / "package.json").write_text('{"private": true}\n')
    (d / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
    (d / "scripts" / "package.json").write_text("{}\n")
    for sub in ("node_modules/viem", "scripts/node_modules/x"):
        (d / sub).mkdir(parents=True)
    for i in range(60):
        (d / "node_modules" / "viem" / f"f{i}.mjs").write_text("x\n")
    (d / "scripts" / "node_modules" / "x" / "index.mjs").write_text("x\n")
    skill_md = d / "SKILL.md"
    skill_md.write_text(skill_md.read_text() + "\nRun `node scripts/bet.mjs` (uses `scripts/lib/common.mjs`).\n")
    assert validate.skill_published_files(d) == [
        "SKILL.md", "package-lock.json", "package.json", "scripts/bet.mjs", "scripts/lib/common.mjs",
    ]
    ok, result = check_skill(d)
    assert ok, result["errors"]
    warnings = result["warnings"]
    assert any("scripts/package.json is not published" in w for w in warnings)
    assert not any("node_modules" in w for w in warnings)
    assert not any("scripts/bet.mjs is named" in w for w in warnings)


def test_a_named_path_reads_as_the_agent_reads_it():
    text = (
        "scripts/a.py, skills/foo/scripts/b.py, ~/skills/foo/scripts/c.py, "
        '"$HOME/skills/foo/scripts/d.py", /tmp/scripts/e.py, references/<venue>.md, references/f.md'
    )
    assert sorted(validate.SKILL_NAMED_PATH_RE.findall(text)) == [
        "references/f.md", "scripts/a.py", "scripts/b.py", "scripts/c.py", "scripts/d.py",
    ]

# --- registry mode: skills.json ------------------------------------------------------------------


def test_load_skills_registry_reads_skills_json(tmp_path):
    rows = [{"name": "foo", "repo": "https://github.com/someone/butler-skill-foo", "ref": "main"}]
    (tmp_path / "skills.json").write_text(json.dumps({"skills": rows}))
    assert validate.load_skills_registry(tmp_path / "skills.json") == rows
    (tmp_path / "empty.json").write_text(json.dumps({"skills": []}))
    assert validate.load_skills_registry(tmp_path / "empty.json") == []
    (tmp_path / "malformed.json").write_text(json.dumps({"templates": []}))
    with pytest.raises(SystemExit):
        validate.load_skills_registry(tmp_path / "malformed.json")
    with pytest.raises(SystemExit):
        validate.load_skills_registry(tmp_path / "missing.json")


def _git_repo(root: Path) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *cmd], cwd=str(root), check=True, capture_output=True, env=env)
    return root.as_uri()


def test_all_validates_both_listings(tmp_path, monkeypatch, capsys):
    """`--all` clones templates.json AND skills.json, and holds each entry to its own kind."""
    _write_minimal_template(tmp_path / "src-tmpl", "tmpl")
    skill_src = tmp_path / "src-skill"
    shutil.copytree(SKILL_FIXTURES / "valid", skill_src)
    (tmp_path / "templates.json").write_text(json.dumps({"templates": [
        {"name": "tmpl", "repo": _git_repo(tmp_path / "src-tmpl"), "ref": "main"}]}))
    (tmp_path / "skills.json").write_text(json.dumps({"skills": [
        {"name": "valid", "repo": _git_repo(skill_src), "ref": "main"}]}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", tmp_path / "templates.json")
    monkeypatch.setattr(validate, "SKILLS_REGISTRY_PATH", tmp_path / "skills.json")
    monkeypatch.setattr(sys, "argv", ["validate.py", "--all", "--json"])
    assert validate.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and {r.get("template") or r.get("skill") for r in out["results"]} == {"tmpl", "valid"}

    # the same skill repo listed as a template is refused for being the wrong kind
    (tmp_path / "templates.json").write_text(json.dumps({"templates": [
        {"name": "valid", "repo": skill_src.as_uri(), "ref": "main"}]}))
    (tmp_path / "skills.json").write_text(json.dumps({"skills": []}))
    assert validate.main() == 1
    assert "belongs in skills.json" in capsys.readouterr().out


def test_all_over_two_empty_listings_passes(tmp_path, monkeypatch, capsys):
    (tmp_path / "templates.json").write_text(json.dumps({"templates": []}))
    (tmp_path / "skills.json").write_text(json.dumps({"skills": []}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", tmp_path / "templates.json")
    monkeypatch.setattr(validate, "SKILLS_REGISTRY_PATH", tmp_path / "skills.json")
    monkeypatch.setattr(sys, "argv", ["validate.py", "--all"])
    assert validate.main() == 0
    assert "nothing to validate" in capsys.readouterr().out


# --- registry mode: requires.skills across the listing ------------------------------------------


def _all_skills(tmp_path: Path, monkeypatch, capsys, skills: list[dict]) -> tuple[int, dict]:
    """`validate.py --all --json` over a skills-only listing: (exit code, {skill: result})."""
    (tmp_path / "templates.json").write_text(json.dumps({"templates": []}))
    (tmp_path / "skills.json").write_text(json.dumps({"skills": skills}))
    monkeypatch.setattr(validate, "REGISTRY_PATH", tmp_path / "templates.json")
    monkeypatch.setattr(validate, "SKILLS_REGISTRY_PATH", tmp_path / "skills.json")
    monkeypatch.setattr(sys, "argv", ["validate.py", "--all", "--json"])
    code = validate.main()
    return code, {r["skill"]: r for r in json.loads(capsys.readouterr().out)["results"]}


def test_all_requires_every_required_skill_to_be_listed(tmp_path, monkeypatch, capsys):
    shutil.copytree(SKILL_FIXTURES / "requires-skill", tmp_path / "src" / "requires-skill")
    shutil.copytree(SKILL_FIXTURES / "valid", tmp_path / "src" / "valid")
    dependent = {"name": "requires-skill", "repo": _git_repo(tmp_path / "src" / "requires-skill"), "ref": "main"}
    base = {"name": "valid", "repo": _git_repo(tmp_path / "src" / "valid"), "ref": "main"}

    code, results = _all_skills(tmp_path, monkeypatch, capsys, [dependent])
    assert code == 1
    assert results["requires-skill"]["errors"] == [
        "metadata.butler.requires.skills: 'valid' is not listed in skills.json — a butler installs a required "
        "skill first; list 'valid' too, or drop it from requires.skills"
    ]

    code, results = _all_skills(tmp_path, monkeypatch, capsys, [dependent, base])
    assert code == 0 and [r["errors"] for r in results.values()] == [[], []]


def test_all_refuses_a_requirement_cycle(tmp_path, monkeypatch, capsys):
    listing = []
    for name, other in (("one", "two"), ("two", "one")):
        d = write_skill(tmp_path / "src", name, fm=_meta(requires=f',"skills":["{other}"]'))
        assert check_skill(d)[0]  # each passes on its own: a checkout cannot see the listing
        listing.append({"name": name, "repo": _git_repo(d), "ref": "main"})
    code, results = _all_skills(tmp_path, monkeypatch, capsys, listing)
    assert code == 1
    assert results["one"]["errors"] == [
        "metadata.butler.requires.skills: forms a cycle (one → two → one) — there is no order to install them in"
    ]
    assert results["two"]["errors"] == [
        "metadata.butler.requires.skills: forms a cycle (two → one → two) — there is no order to install them in"
    ]


# --- status line -------------------------------------------------------------


def _status_issues(tmp_path: Path, status, code: str, triggers=("timer",)):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo", triggers=list(triggers))
    recipe = json.loads((template_dir / "recipe.json").read_text())
    if status is None:
        recipe.pop("status", None)
    else:
        recipe["status"] = status
    (template_dir / "recipe.json").write_text(json.dumps(recipe))
    (template_dir / "duty.py").write_text("import bevo\n" + code)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    return ok, result["errors"], result["warnings"]


def test_status_states_the_code_reports_must_be_worded(tmp_path):
    ok, errors, _ = _status_issues(
        tmp_path, {"starting": "First buy {next}"}, "for t in bevo.ticks():\n    bevo.status('bought')\n"
    )
    assert not ok and any('reports "bought"' in e for e in errors)


def test_status_needs_a_starting_line_and_a_labelled_next_run(tmp_path):
    ok, errors, _ = _status_issues(
        tmp_path, {"bought": "Bought · {next}"}, "for t in bevo.ticks():\n    bevo.status('bought')\n"
    )
    assert not ok
    assert any('"starting"' in e for e in errors)
    assert any("does not say what happens at that time" in e for e in errors)


def test_status_words_belong_in_recipe_json_not_the_code(tmp_path):
    ok, errors, _ = _status_issues(
        tmp_path, {"starting": "First buy {next}"}, "for t in bevo.ticks():\n    bevo.status(f'Bought {t}')\n"
    )
    assert not ok and any("literal string" in e for e in errors)


def test_status_line_that_reads_right_passes(tmp_path):
    ok, errors, _ = _status_issues(
        tmp_path,
        {"starting": "First buy {next}", "bought": {"last": "Bought {n}", "next": "next buy {next}"}, "paused": "Paused"},
        "for t in bevo.ticks():\n    bevo.status('bought', n=1)\n    bevo.status('paused')\n",
    )
    assert ok, errors


def test_a_template_without_a_status_line_is_refused(tmp_path):
    ok, errors, _ = _status_issues(tmp_path, None, "for t in bevo.ticks():\n    bevo.log('x')\n")
    assert not ok and any("no status line" in e for e in errors)


def test_a_listed_template_from_before_the_rule_only_warns(tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "STATUS_OPTIONAL_LISTED", {"foo"})
    ok, _, warnings = _status_issues(tmp_path, None, "for t in bevo.ticks():\n    bevo.log('x')\n")
    assert ok and any("no status line" in w for w in warnings)


# The container's farm duty, a timer duty that waits on a price, had no
# wording that carried {next} on every state inside the row's width
# (2026-10-20): {next} goes on the first line and one later line.
def test_a_timer_duty_needs_next_on_its_first_line_and_one_later_line_only(tmp_path):
    code = "for t in bevo.ticks():\n    bevo.status('waiting')\n    bevo.status('below')\n"
    waits = {"starting": "First check {next}", "waiting": "Watching for $0.10 · next check {next}", "below": "Under target"}
    ok, errors, _ = _status_issues(tmp_path, waits, code)
    assert ok, errors
    ok, errors, _ = _status_issues(tmp_path, {**waits, "waiting": "Watching for $0.10"}, code)
    assert not ok and any("no line after the first run says when" in e for e in errors)
    ok, errors, _ = _status_issues(tmp_path, {**waits, "starting": "Getting ready"}, code)
    assert not ok and any("never says when the first run is" in e for e in errors)


def test_status_state_may_be_a_choice_of_literals(tmp_path):
    ok, errors, _ = _status_issues(
        tmp_path,
        {"starting": "First buy {next}", "a": "A · next buy {next}"},
        "for t in bevo.ticks():\n    bevo.status('a' if t else 'b')\n",
    )
    assert not ok and any('reports "b"' in e for e in errors)


# --- notes -------------------------------------------------------------------


def _notes_issues(tmp_path: Path, notes, code: str):
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo")
    recipe = json.loads((template_dir / "recipe.json").read_text())
    recipe["params"]["properties"] = {"SIZE_USD": {"type": "number"}}
    if notes is not None:
        recipe["notes"] = notes
    (template_dir / "recipe.json").write_text(json.dumps(recipe))
    (template_dir / "duty.py").write_text("import bevo\nbevo.status('ran')\n" + code)
    ok, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    return ok, result["errors"], result["warnings"]


def test_notes_that_read_right_pass(tmp_path):
    ok, errors, warnings = _notes_issues(
        tmp_path,
        {"placed": {"text": "Buy {token} — placed · ${SIZE_USD}", "kind": "progress"}, "finished": {"text": "{n} done", "push": "Done"}},
        "bevo.notify('placed', token='VIRTUAL', quiet=True)\nbevo.done('finished', n=2)\n",
    )
    assert ok, errors
    assert not any(w.startswith("notes.") for w in warnings)


def test_a_note_sent_with_values_must_be_worded_and_named_literally(tmp_path):
    ok, errors, _ = _notes_issues(tmp_path, None, "bevo.notify('placed', token='VIRTUAL')\n")
    assert not ok and any('sends note "placed"' in e for e in errors)
    ok, errors, _ = _notes_issues(tmp_path, {"placed": "Buy {token}"}, "k = 'placed'\nbevo.notify(k, token='VIRTUAL')\n")
    assert not ok and any("literal string" in e for e in errors)


def test_notes_refuse_next_an_unknown_value_and_a_money_kind(tmp_path):
    ok, errors, _ = _notes_issues(
        tmp_path,
        {"a": "next buy {next}", "b": "Bought {usd}", "c": {"text": "Bought", "kind": "trade"}},
        "bevo.notify('a', x=1)\nbevo.notify('b', x=1)\nbevo.notify('c', x=1)\n",
    )
    assert not ok
    assert any("notes.a" in e and "{next}" in e for e in errors)
    assert any("notes.b" in e and "{usd}" in e for e in errors)
    assert any("notes.c" in e and "kind" in e for e in errors)


def test_a_written_out_note_needs_no_notes(tmp_path):
    ok, errors, _ = _notes_issues(tmp_path, None, "bevo.notify('All filed', quiet=True)\nbevo.done('Finished')\n")
    assert ok, errors


def _platform_template(tmp_path: Path, duty: str, readme: str = "# fixture\n") -> Path:
    template_dir = tmp_path / "foo"
    _write_minimal_template(template_dir, "foo", triggers=[])
    (template_dir / "duty.py").write_text("import bevo\n" + duty + "bevo.status('ran')\n")
    (template_dir / "README.md").write_text(readme)
    return template_dir


def _url_errors(template_dir: Path) -> list[str]:
    _, result = validate.validate_template(template_dir, set(), json_mode=True, standalone=True)
    return [e for e in result["errors"] if e.startswith("url-lint")]


def test_the_site_a_duty_keeps_a_platforms_row_for_is_allowed(tmp_path):
    d = _platform_template(tmp_path, 'bevo.platform_balance("https://www.derive.xyz", "Derive", 12.5,\n'
                                     '                      account="0xabc")\n',
                           readme="# fixture\n\nThe row for https://www.derive.xyz.\n")
    assert _url_errors(d) == []
    d2 = _platform_template(tmp_path / "kw", 'bevo.platform_balance(site="https://stake.com/", name="Stake", usd=1)\n')
    assert _url_errors(d2) == []


def test_only_that_literal_origin_is_allowed(tmp_path):
    # Another host, the same host with a path, and a site passed through a variable.
    d = _platform_template(tmp_path, 'bevo.platform_balance("https://www.derive.xyz", "Derive", 1)\n'
                                     'bevo.log("https://www.derive.xyz.evil.example")\n'
                                     'bevo.log("https://www.derive.xyz/portfolio")\n')
    errors = _url_errors(d)
    assert len(errors) == 2, errors
    v = _platform_template(tmp_path / "var", 'SITE = "https://stake.com"\nbevo.platform_balance(SITE, "Stake", 1)\n')
    assert len(_url_errors(v)) == 1


# --- Node skills: manifest pair and install check ---------------------------------------------


def write_node_skill(root: Path, pkg: dict | None = None, lock: bool = True) -> Path:
    d = write_skill(root)
    (d / "package.json").write_text(json.dumps(pkg or {"name": "foo", "version": "1.0.0", "dependencies": {}}))
    if lock:
        (d / "package-lock.json").write_text('{"lockfileVersion": 3}')
    return d


def fake_npm(bin_dir: Path, size: int = 0, fail: bool = False, audit: str = "pass") -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    npm = bin_dir / "npm"
    if fail:
        body = "echo 'npm error boom' >&2\nexit 1\n"
    else:
        audits = {
            "pass": "echo 'audited 3 packages in 1s'\necho '3 packages have verified registry signatures'\n"
            "echo '2 packages have verified attestations'\nexit 0\n",
            "invalid": "echo 'audited 3 packages in 1s'\necho '1 package has an invalid registry signature:'\n"
            "echo 'x@1.0.0 (https://registry.npmjs.org/)'\nexit 1\n",
            "network": "echo 'npm error code ENOTFOUND' >&2\nexit 1\n",
        }
        body = (
            'if [ "$1" = "audit" ]; then\n' + audits[audit] + "fi\n"
            f"mkdir -p node_modules/x\nhead -c {size} /dev/zero > node_modules/x/blob\n"
        )
    npm.write_text("#!/bin/sh\n" + body)
    npm.chmod(0o755)


def test_package_json_and_lockfile_must_come_as_a_pair(tmp_path):
    ok, result = check_skill(write_node_skill(tmp_path / "a"))
    assert ok, result["errors"]
    assert result["warnings"] == []
    ok, result = check_skill(write_node_skill(tmp_path / "b", lock=False))
    assert not ok and any(e.startswith("package.json: published without package-lock.json") for e in result["errors"])
    d = write_skill(tmp_path / "c")
    (d / "package-lock.json").write_text("{}")
    ok, result = check_skill(d)
    assert not ok and any(e.startswith("package-lock.json: published without package.json") for e in result["errors"])


def test_npm_install_hooks_warn(tmp_path):
    d = write_node_skill(tmp_path, {"name": "foo", "scripts": {"postinstall": "x", "test": "y"}})
    ok, result = check_skill(d)
    assert ok, result["errors"]
    assert any("scripts.postinstall never runs" in w for w in result["warnings"])
    assert not any("scripts.test" in w for w in result["warnings"])


def install_check(d: Path):
    return validate.validate_skill(d, set(), json_mode=True, standalone=True, install_check=True)


def test_install_check_passes_and_reports_size(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    fake_npm(tmp_path / "bin", size=4096)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    ok, result = install_check(d)
    assert ok, result["errors"]
    assert result["nodeModulesBytes"] >= 4096


def test_install_check_reports_verified_signature_counts(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    fake_npm(tmp_path / "bin", size=4096)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    ok, result = install_check(d)
    assert ok, result["errors"]
    assert result["verifiedSignatures"] == 3
    assert result["verifiedAttestations"] == 2


def test_install_check_fails_on_invalid_signature(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    fake_npm(tmp_path / "bin", size=4096, audit="invalid")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    ok, result = install_check(d)
    assert not ok and any("npm audit signatures failed" in e and "invalid registry signature" in e for e in result["errors"])
    assert "verifiedSignatures" not in result


def test_install_check_errors_clearly_when_registry_is_unreachable(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    fake_npm(tmp_path / "bin", size=4096, audit="network")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    ok, result = install_check(d)
    assert not ok and any("registry unreachable" in e for e in result["errors"])


def test_install_check_fails_over_the_limit(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    fake_npm(tmp_path / "bin", size=4096)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv(validate.NODE_MODULES_LIMIT_ENV, "1000")
    ok, result = install_check(d)
    assert not ok and any("over the" in e and "cap" in e for e in result["errors"])


def test_install_check_fails_when_npm_fails(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    fake_npm(tmp_path / "bin", fail=True)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    ok, result = install_check(d)
    assert not ok and any("npm ci failed" in e and "boom" in e for e in result["errors"])


def test_install_check_errors_when_npm_is_missing(tmp_path, monkeypatch):
    d = write_node_skill(tmp_path / "s")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    ok, result = install_check(d)
    assert not ok and any("npm is not on PATH" in e for e in result["errors"])


def test_install_check_skips_skills_without_node(tmp_path, monkeypatch):
    d = write_skill(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    ok, result = install_check(d)
    assert ok, result["errors"]
    assert "nodeModulesBytes" not in result


# venue lifecycle contract

_VENUE = {
    "id": "polymarket",
    "precheck": ["python3", "scripts/venue.py", "precheck"],
    "withdraw": ["python3", "scripts/venue.py", "withdraw"],
}


def _venue_skill(tmp_path, venue=None, money=True, bins=("acp", "bevo-read", "bevo-notify", "python3")):
    butler = {
        "moneyMoving": money,
        "keywords": ["fixture"],
        "requires": {"bins": list(bins)},
        "venue": venue if venue is not None else _VENUE,
    }
    d = write_skill(tmp_path, "foo", fm={"metadata": json.dumps({"butler": butler}, separators=(",", ":"))})
    (d / "scripts").mkdir(exist_ok=True)
    (d / "scripts" / "venue.py").write_text("# fixture\n")
    (d / "README.md").write_text(_TRANSIT_README)
    return d


_TRANSIT_README = """# foo

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (USDC to the venue) | `deposit`; the duty's first run | minutes | the balance rises by the amount |
| Withdrawal (to the wallet) | `withdraw` | ~10 min | the venue's history marks it final |
"""


def _transit_findings(d, standalone=True):
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=standalone)
    return [m for m in result["errors"] + result["warnings"] if "Money in transit" in m]


def test_money_in_transit_table_with_both_rows_passes(tmp_path):
    assert _transit_findings(_venue_skill(tmp_path)) == []


def test_money_in_transit_missing_section_fails_standalone(tmp_path):
    d = _venue_skill(tmp_path)
    (d / "README.md").write_text("# foo\n\nNothing about transit.\n")
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    assert any("Money in transit" in e for e in result["errors"])


def test_money_in_transit_missing_deposit_row_fails(tmp_path):
    d = _venue_skill(tmp_path)
    (d / "README.md").write_text(_TRANSIT_README.replace("| Deposit (USDC to the venue) | `deposit`; the duty's first run | minutes | the balance rises by the amount |\n", ""))
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    assert any('no row starting "Deposit"' in e for e in result["errors"])


def test_money_in_transit_row_with_three_cells_fails(tmp_path):
    d = _venue_skill(tmp_path)
    (d / "README.md").write_text(_TRANSIT_README.replace("| `withdraw` | ~10 min |", "| ~10 min |"))
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    assert any("withdraw row needs 4" in e for e in result["errors"])


def test_money_in_transit_only_warns_when_the_hub_republishes(tmp_path):
    d = _venue_skill(tmp_path)
    (d / "README.md").write_text("# foo\n")
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=False)
    assert not any("Money in transit" in e for e in result["errors"])
    assert any("Money in transit" in w for w in result["warnings"])


def _close_out_warnings(d):
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    return [w for w in result["warnings"] if "precheck is deprecated" in w], result["errors"]


def test_a_venue_without_a_portfolio_warns_that_precheck_is_deprecated(tmp_path):
    warnings, errors = _close_out_warnings(_venue_skill(tmp_path))
    assert len(warnings) == 1 and "declare metadata.butler.portfolio" in warnings[0]
    assert not any("deprecated" in e for e in errors)


def test_a_venue_whose_portfolio_emits_no_close_out_warns(tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "check_skill_portfolio", lambda *a, **k: None)
    meta = {"butler": {"moneyMoving": True, "keywords": ["fixture"],
                       "requires": {"bins": ["acp", "bevo-read", "bevo-notify", "python3"]}, "venue": _VENUE,
                       "portfolio": {"script": "scripts/portfolio.py"}}}
    d = write_skill(tmp_path, "foo", fm={"metadata": json.dumps(meta, separators=(",", ":"))})
    (d / "scripts").mkdir()
    (d / "scripts" / "venue.py").write_text("print(1)\n")
    (d / "scripts" / "portfolio.py").write_text('print({"ok": True})\n')
    warnings, _ = _close_out_warnings(d)
    assert len(warnings) == 1 and "no published script mentions closeOut" in warnings[0]
    (d / "scripts" / "portfolio.py").write_text('out["closeOut"] = {}\n')
    warnings, _ = _close_out_warnings(d)
    assert warnings == []


def test_a_script_that_only_mentions_close_out_in_prose_still_warns(tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "check_skill_portfolio", lambda *a, **k: None)
    meta = {"butler": {"moneyMoving": True, "keywords": ["fixture"],
                       "requires": {"bins": ["acp", "bevo-read", "bevo-notify", "python3"]}, "venue": _VENUE,
                       "portfolio": {"script": "scripts/portfolio.py"}}}
    d = write_skill(tmp_path, "foo", fm={"metadata": json.dumps(meta, separators=(",", ":"))})
    (d / "scripts").mkdir()
    (d / "scripts" / "venue.py").write_text("print(1)\n")
    (d / "scripts" / "portfolio.py").write_text("# no closeOut yet\nx = 1\n")
    warnings, _ = _close_out_warnings(d)
    assert len(warnings) == 1 and "no published script mentions closeOut" in warnings[0]
    for body in ('out = {"closeOut": {}}\n', "const out = { closeOut: {} }\n"):
        (d / "scripts" / "portfolio.py").write_text(body)
        warnings, _ = _close_out_warnings(d)
        assert warnings == []


@pytest.mark.parametrize("body,matches", [
    ("print('moves are listed elsewhere')\n", False),
    ("remove_moves_later = 1\n", False),
    ('out["closeOut"]["moves"] = []\n', True),
    ("const out = { moves: [] }\n", True),
])
def test_moves_key_regex_needs_the_key(body, matches):
    assert bool(validate.MOVES_KEY_RE.search(body)) is matches


def test_portfolio_output_accepts_opened_at_and_chain(tmp_path, capsys):
    env = _good_portfolio_envelope()
    env["data"]["chain"] = "hyperliquid"
    env["data"]["positions"][0]["openedAt"] = "2026-12-01T10:00:00+08:00"
    assert validate.check_portfolio_output(env) == []
    env["data"]["chain"] = None
    env["data"]["positions"][0]["openedAt"] = None
    assert validate.check_portfolio_output(env) == []


def _venue_errors(d):
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    return [e for e in result["errors"] if "venue" in e or "moneyMoving" in e]


def test_valid_venue_block_passes():
    ok, result = run_skill("venue-ok")
    assert ok, result["errors"]


def test_venue_bad_fixture_fails_on_unknown_key_and_missing_bin():
    ok, result = run_skill("venue-bad")
    assert not ok
    assert any("venue.extra" in e for e in result["errors"])
    assert any("requires.bins" in e and "python3" in e for e in result["errors"])


def test_venue_valid_block_in_tmp_skill_has_no_venue_errors(tmp_path):
    assert _venue_errors(_venue_skill(tmp_path)) == []


def test_venue_bin_missing_from_requires_fails(tmp_path):
    d = _venue_skill(tmp_path, bins=("acp", "bevo-read", "bevo-notify"))
    assert any("not listed in metadata.butler.requires.bins" in e for e in _venue_errors(d))


def test_venue_unpublished_script_fails(tmp_path):
    v = {**_VENUE, "precheck": ["python3", "scripts/missing.py", "precheck"]}
    assert any("not a published file" in e for e in _venue_errors(_venue_skill(tmp_path, v)))


@pytest.mark.parametrize("script", ["scripts/missing.mjs", "scripts/missing.js"])
def test_venue_unpublished_node_script_fails(tmp_path, script):
    v = {**_VENUE, "precheck": ["node", script, "precheck"]}
    d = _venue_skill(tmp_path, v, bins=("acp", "bevo-read", "bevo-notify", "python3", "node"))
    assert any("not a published file" in e and script in e for e in _venue_errors(d))


def test_venue_requires_money_moving(tmp_path):
    d = _venue_skill(tmp_path, money=False)
    assert any("moneyMoving" in e and "venue" in e for e in _venue_errors(d))


def test_venue_unknown_key_fails(tmp_path):
    d = _venue_skill(tmp_path, {**_VENUE, "extra": 1})
    assert any("venue.extra" in e for e in _venue_errors(d))


@pytest.mark.parametrize("flag", ["--all", "--address", "--walletid", "--wallet"])
def test_venue_reserved_flag_fails(tmp_path, flag):
    v = {**_VENUE, "withdraw": ["python3", "scripts/venue.py", "withdraw", flag]}
    assert any(flag in e for e in _venue_errors(_venue_skill(tmp_path, v)))


@pytest.mark.parametrize("vid", ["hyperliquid-perp", "hyperliquid-spot"])
def test_venue_server_owned_id_is_refused(tmp_path, vid):
    d = _venue_skill(tmp_path, {**_VENUE, "id": vid})
    assert any("bevo-server owns it" in e for e in _venue_errors(d))


# portfolio declaration and portfolio/v1 output

_PORTFOLIO = {
    "script": "scripts/portfolio.mjs",
    "site": "https://outcome.xyz",
    "name": "Outcome",
    "chains": ["evm"],
}
_PORTFOLIO_SECTION = "\n### Portfolio\n\nRun `scripts/portfolio.mjs --wallet <addr>` for the bets held.\n"


def _portfolio_skill(tmp_path, portfolio=None, money=False, section=True, tests=True, script=True, name="foo"):
    butler = {
        "moneyMoving": money,
        "keywords": ["fixture"],
        "requires": {"bins": ["acp", "bevo-read", "bevo-notify"]},
        "portfolio": _PORTFOLIO if portfolio is None else portfolio,
    }
    base = VALID_SKILL_BODY if money else procedure_body("1. [ADAPT] Read what the owner holds.\n", moneyish=False)
    body = base + (_PORTFOLIO_SECTION if section else "")
    d = write_skill(tmp_path, name, fm={"metadata": json.dumps({"butler": butler}, separators=(",", ":"))}, body=body)
    if script:
        (d / "scripts").mkdir(exist_ok=True)
        (d / "scripts" / "portfolio.mjs").write_text("// fixture\n")
    if tests:
        (d / "test").mkdir(exist_ok=True)
        (d / "test" / "portfolio.test.mjs").write_text("// fixture\n")
    return d


def _portfolio_errors(d):
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    return result["errors"]


def test_valid_portfolio_declaration_passes_without_money_moving(tmp_path):
    assert _portfolio_errors(_portfolio_skill(tmp_path)) == []


def test_valid_portfolio_declaration_passes_with_money_moving(tmp_path):
    assert _portfolio_errors(_portfolio_skill(tmp_path, money=True)) == []


@pytest.mark.parametrize("change,needle", [
    ({"extra": 1}, "portfolio.extra"),
    ({"script": "scripts/missing.mjs"}, "not a published file"),
    ({"script": "run.sh"}, "scripts/**/*.mjs or .py"),
    ({"site": "http://outcome.xyz"}, "https URL"),
    ({"site": "outcome.xyz"}, "https URL"),
    ({"name": ""}, "1 to 40"),
    ({"name": "x" * 41}, "1 to 40"),
    ({"chains": []}, "non-empty list"),
    ({"chains": ["btc"]}, "evm and/or solana"),
    ({"chains": ["evm", "evm"]}, "evm and/or solana"),
    ({"chains": "evm"}, "non-empty list"),
])
def test_portfolio_rule_violations_error(tmp_path, change, needle):
    errors = _portfolio_errors(_portfolio_skill(tmp_path, {**_PORTFOLIO, **change}))
    assert any(needle in e for e in errors), errors


@pytest.mark.parametrize("key", ["script", "site", "name", "chains"])
def test_portfolio_missing_key_errors(tmp_path, key):
    p = {k: v for k, v in _PORTFOLIO.items() if k != key}
    errors = _portfolio_errors(_portfolio_skill(tmp_path, p))
    assert any(f"portfolio.{key}" in e and "required" in e for e in errors), errors


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64"/></svg>'


def _with_icon(tmp_path, icon, path=None, data=PNG_BYTES):
    d = _portfolio_skill(tmp_path, {**_PORTFOLIO, "icon": icon})
    if path:
        (d / path).parent.mkdir(parents=True, exist_ok=True)
        (d / path).write_bytes(data)
    return d


@pytest.mark.parametrize("icon,data", [("assets/icon.png", PNG_BYTES), ("assets/logo.svg", SVG_BYTES),
                                       ("icon.webp", b"RIFF\x10\x00\x00\x00WEBPVP8 ")])
def test_portfolio_icon_passes(tmp_path, icon, data):
    assert _portfolio_errors(_with_icon(tmp_path, icon, icon, data)) == []


@pytest.mark.parametrize("icon,path,data,needle", [
    ("https://example.com/icon.png", None, PNG_BYTES, "never a URL"),
    ("/assets/icon.png", None, PNG_BYTES, "never a URL"),
    ("../icon.png", None, PNG_BYTES, "dot or node_modules"),
    ("assets/.icon.png", "assets/.icon.png", PNG_BYTES, "dot or node_modules"),
    ("node_modules/x/icon.png", None, PNG_BYTES, "dot or node_modules"),
    ("assets/icon.gif", "assets/icon.gif", PNG_BYTES, ".svg, .png or .webp"),
    ("assets/icon.png", None, PNG_BYTES, "not a file"),
    ("assets/icon.png", "assets/icon.png", b"GIF89a" + b"\x00" * 64, "not a PNG image"),
    ("assets/icon.svg", "assets/icon.svg", PNG_BYTES, "not a SVG image"),
    ("assets/icon.png", "assets/icon.png", PNG_BYTES + b"\x00" * (256 * 1024), "at most 262144"),
    ("x" * 197 + ".png", None, PNG_BYTES, "at most 200 characters"),
    (7, None, PNG_BYTES, "relative path"),
])
def test_portfolio_icon_rule_violations_error(tmp_path, icon, path, data, needle):
    errors = _portfolio_errors(_with_icon(tmp_path, icon, path, data))
    assert any("portfolio.icon" in e and needle in e for e in errors), errors


def test_portfolio_must_be_an_object(tmp_path):
    errors = _portfolio_errors(_portfolio_skill(tmp_path, ["scripts/portfolio.mjs"]))
    assert any("metadata.butler.portfolio: must be an object" in e for e in errors)


def test_portfolio_script_must_be_named_in_skill_md(tmp_path):
    d = _portfolio_skill(tmp_path, section=False)
    (d / "SKILL.md").write_text((d / "SKILL.md").read_text() + "\n### Portfolio\n\nRead it with the script.\n")
    errors = _portfolio_errors(d)
    assert any("must be named in SKILL.md" in e for e in errors), errors


def test_portfolio_needs_the_subsection(tmp_path):
    errors = _portfolio_errors(_portfolio_skill(tmp_path, section=False))
    assert any("### Portfolio" in e for e in errors), errors


def test_portfolio_needs_a_test_directory(tmp_path):
    errors = _portfolio_errors(_portfolio_skill(tmp_path, tests=False))
    assert any("test/" in e and "portfolio" in e for e in errors), errors


def test_portfolio_empty_test_directory_does_not_count(tmp_path):
    d = _portfolio_skill(tmp_path, tests=False)
    (d / "test").mkdir()
    assert any("test/" in e for e in _portfolio_errors(d))


def test_portfolio_site_host_must_be_unique_across_the_registry():
    errors = validate.portfolio_site_errors({
        "a": "https://outcome.xyz",
        "b": "https://Outcome.xyz/other",
        "c": "https://polymarket.com",
        "d": None,
    })
    assert set(errors) == {"a", "b"}
    assert "also declared by b" in errors["a"][0]
    assert validate.portfolio_site_errors({"a": "https://x.example", "b": "https://y.example"}) == {}


def test_read_portfolio_site_reads_the_frontmatter(tmp_path):
    assert validate.read_portfolio_site(_portfolio_skill(tmp_path)) == "https://outcome.xyz"
    assert validate.read_portfolio_site(write_skill(tmp_path, "plain")) is None


def _good_portfolio_envelope():
    return {
        "ok": True,
        "status": "done",
        "data": {
            "wallet": "0xabc",
            "asOf": "2026-11-25T10:00:00Z",
            "currency": "USD",
            "valueUsd": 12.5,
            "availableUsd": None,
            "positions": [{
                "id": "p1", "market": "Bulgaria v Iceland", "outcome": "Yes", "side": "long",
                "size": 10, "unit": "shares", "entryPrice": 0.5, "markPrice": 0.55,
                "valueUsd": 5.5, "pnlUsd": 0.5, "details": [{"label": "Ends", "value": "2026-12-01"}],
            }],
            "orders": None,
        },
    }


def _write_envelope(tmp_path, envelope):
    f = tmp_path / "out.json"
    f.write_text(json.dumps(envelope))
    return f


def _run_main(argv, capsys):
    old = sys.argv
    sys.argv = ["validate.py", *argv]
    try:
        rc = validate.main()
    finally:
        sys.argv = old
    return rc, capsys.readouterr().out


def test_portfolio_output_accepts_good_envelopes(tmp_path, capsys):
    assert validate.check_portfolio_output(_good_portfolio_envelope()) == []
    assert validate.check_portfolio_output({"ok": True, "status": "not_used"}) == []
    assert validate.check_portfolio_output({"ok": False, "error": {"code": "VENUE_DOWN", "message": "down"}}) == []
    rc, out = _run_main(["--portfolio-output", str(_write_envelope(tmp_path, _good_portfolio_envelope()))], capsys)
    assert rc == 0 and "OK" in out


def _mutated(path, value):
    env = _good_portfolio_envelope()
    target = env
    *head, last = path
    for k in head:
        target = target[k]
    if value is KeyError:
        del target[last]
    else:
        target[last] = value
    return env


@pytest.mark.parametrize("path,value,needle", [
    (("data", "currency"), "EUR", "data.currency"),
    (("data", "valueUsd"), -1, "data.valueUsd"),
    (("data", "valueUsd"), True, "data.valueUsd"),
    (("data", "valueUsd"), "5", "data.valueUsd"),
    (("data", "asOf"), "yesterday", "data.asOf"),
    (("data", "wallet"), KeyError, "data.wallet"),
    (("data", "positions"), "none", "data.positions"),
    (("data", "positions"), [_good_portfolio_envelope()["data"]["positions"][0]] * 51, "at most 50"),
    (("data", "orders"), [{}] * 51, "at most 50"),
    (("data", "extra"), 1, "data.extra: unknown key"),
    (("data", "positions", 0, "details"), [{"label": "a", "value": "b"}] * 9, "at most 8"),
    (("data", "positions", 0, "size"), "10", "positions[0].size"),
    (("data", "positions", 0, "valueUsd"), KeyError, "positions[0].valueUsd"),
    (("status",), "pending", "envelope.status"),
    (("ok",), "yes", "envelope.ok"),
    (("data", "positions", 0, "openedAt"), "yesterday", "positions[0].openedAt"),
    (("data", "positions", 0, "openedAt"), "2026-12-01T10:00:00", "positions[0].openedAt"),
    (("data", "positions", 0, "openedAt"), 5, "positions[0].openedAt"),
    (("data", "chain"), "", "data.chain"),
    (("data", "chain"), "x" * 41, "data.chain"),
    (("data", "chain"), 1, "data.chain"),
])
def test_portfolio_output_rejects_bad_envelopes(path, value, needle):
    errors = validate.check_portfolio_output(_mutated(path, value))
    assert any(needle in e for e in errors), errors


def _good_close_out():
    return {
        "freeUsd": 12.5,
        "inTransitUsd": 0,
        "positions": [{
            "key": "spot:#1", "title": "Bulgaria v Iceland", "valueUsd": 5.5, "size": 10,
            "fairPrice": 0.55, "fairSource": "mark", "closePrice": 0.54, "entryPrice": None,
            "expiresAt": "2026-12-20T00:00:00+00:00", "closable": True,
        }],
        "orders": [{"key": "oid:9", "title": "Buy Yes", "reservedUsd": 1.2}],
        "held": [{"key": "spot:#2", "title": "Dust", "valueUsd": None}],
        "holdUntil": None,
    }


def test_portfolio_output_accepts_close_out_on_done():
    env = _good_portfolio_envelope()
    env["closeOut"] = _good_close_out()
    assert validate.check_portfolio_output(env) == []
    env["closeOut"]["positions"][0]["fairSource"] = None
    env["closeOut"]["holdUntil"] = "2026-12-11T10:00:00Z"
    env["closeOut"]["held"].append({"key": "cash", "title": "Below min", "valueUsd": 1.96, "minWithdrawUsd": 3})
    assert validate.check_portfolio_output(env) == []


def test_portfolio_output_rejects_bad_close_out():
    def errors_for(mutate):
        env = _good_portfolio_envelope()
        env["closeOut"] = _good_close_out()
        mutate(env["closeOut"])
        return validate.check_portfolio_output(env)

    assert any("closeOut.extra" in e for e in errors_for(lambda c: c.update(extra=1)))
    assert any("closeOut.freeUsd" in e for e in errors_for(lambda c: c.update(freeUsd=-1)))
    assert any("closeOut.held" in e for e in errors_for(lambda c: c.pop("held")))
    assert any("minWithdrawUsd" in e for e in errors_for(lambda c: c["held"][0].update(minWithdrawUsd=0)))
    assert any("minWithdrawUsd" in e for e in errors_for(lambda c: c["held"][0].update(minWithdrawUsd=-1)))
    assert any("minWithdrawUsd" in e for e in errors_for(lambda c: c["held"][0].update(minWithdrawUsd="3")))
    assert any("holdUntil" in e for e in errors_for(lambda c: c.update(holdUntil="2026-12-11T10:00:00")))
    assert any("expiresAt" in e for e in errors_for(lambda c: c["positions"][0].update(expiresAt="2026-12-20")))
    assert any("fairSource" in e for e in errors_for(lambda c: c["positions"][0].update(fairSource="last")))
    assert any("closable" in e for e in errors_for(lambda c: c["positions"][0].update(closable="yes")))
    assert any("positions[0].zzz" in e for e in errors_for(lambda c: c["positions"][0].update(zzz=1)))
    assert any("orders[0].reservedUsd" in e for e in errors_for(lambda c: c["orders"][0].update(reservedUsd="1")))
    too_many = [{"key": f"k{i}", "title": "t", "valueUsd": 1} for i in range(201)]
    assert any("at most 200" in e for e in errors_for(lambda c: c.update(held=too_many)))
    assert any("closeOut" in e for e in validate.check_portfolio_output({**_good_portfolio_envelope(), "closeOut": "x"}))


_MOVE_TOKEN = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"


def _good_move(**over):
    move = {
        "id": "wd:1", "dir": "out", "usd": 40.5, "startedAt": "2026-12-11T10:00:00Z",
        "deliveredAt": "2026-12-11T10:20:00+00:00", "maxFeeUsd": 1,
        "wallet": {"chainId": 1, "token": _MOVE_TOKEN, "balance": 10.3, "at": "2026-12-11T10:05:00Z", "amount": 40.5},
        "tradeId": "t-1", "txHash": "0xabc",
    }
    move.update(over)
    return move


def _moves_errors(moves, in_transit=None, deposit_to=None):
    total = sum(m["usd"] for m in moves
                if isinstance(m, dict) and isinstance(m.get("usd"), (int, float)) and "deliveredAt" not in m)
    env = _good_portfolio_envelope()
    env["closeOut"] = {**_good_close_out(), "inTransitUsd": total if in_transit is None else in_transit}
    if moves is not None:
        env["closeOut"]["moves"] = moves
    if deposit_to is not None:
        env["closeOut"]["depositTo"] = deposit_to
    return validate.check_portfolio_output(env)


def test_portfolio_output_accepts_valid_moves_and_deposit_to():
    solana = _good_move(id="in:2", dir="in", usd=5, deliveredAt=None, venue="hyperliquid",
                        wallet={"chainId": 101, "token": "So11111111111111111111111111111111111111112",
                                "balance": 1, "at": "2026-12-11T10:05:00Z"})
    del solana["deliveredAt"]
    deposit_to = [{"chainId": 1, "address": _MOVE_TOKEN},
                  {"chainId": 101, "address": "So11111111111111111111111111111111111111112"}]
    assert _moves_errors([_good_move(), solana], deposit_to=deposit_to) == []
    assert _moves_errors([_good_move(), solana], in_transit=5) == []
    assert _moves_errors([], in_transit=0) == []
    near = _good_move(usd=10.004)
    del near["deliveredAt"]
    assert _moves_errors([near], in_transit=10) == []


@pytest.mark.parametrize("mutate,needle", [
    (lambda m: m.update(id=""), "moves[0].id"),
    (lambda m: m.update(id="a b"), "moves[0].id"),
    (lambda m: m.update(id="x" * 81), "moves[0].id"),
    (lambda m: m.update(dir="sideways"), "moves[0].dir"),
    (lambda m: m.update(usd=-1), "moves[0].usd"),
    (lambda m: m.update(usd="5"), "moves[0].usd"),
    (lambda m: m.pop("startedAt"), "moves[0].startedAt"),
    (lambda m: m.update(startedAt="2026-12-11T10:00:00"), "moves[0].startedAt"),
    (lambda m: m.update(deliveredAt="2026-12-11T09:00:00Z"), "deliveredAt"),
    (lambda m: m.update(deliveredAt="soon"), "moves[0].deliveredAt"),
    (lambda m: m.update(maxFeeUsd=-1), "moves[0].maxFeeUsd"),
    (lambda m: m.update(extra=1), "moves[0].extra"),
    (lambda m: m.update(venue="Hyper_Liquid"), "moves[0].venue"),
    (lambda m: m.update(venue="abc-"), "moves[0].venue"),
    (lambda m: m.update(venue="abc--x"), "moves[0].venue"),
    (lambda m: m.update(venue="a" * 33), "moves[0].venue"),
    (lambda m: m.update(txHash="x" * 121), "moves[0].txHash"),
    (lambda m: m.update(tradeId="x" * 121), "moves[0].tradeId"),
    (lambda m: m["wallet"].update(chainId=0), "wallet.chainId"),
    (lambda m: m["wallet"].update(token="usdc"), "wallet.token"),
    (lambda m: m["wallet"].update(token="0x1234"), "wallet.token"),
    (lambda m: m["wallet"].update(balance=-1), "wallet.balance"),
    (lambda m: m["wallet"].update(at="yesterday"), "wallet.at"),
    (lambda m: m["wallet"].pop("balance"), "wallet.balance"),
    (lambda m: m.update(wallet="x"), "moves[0].wallet"),
])
def test_portfolio_output_rejects_malformed_move(mutate, needle):
    move = _good_move()
    mutate(move)
    errors = _moves_errors([move], in_transit=move["usd"] if isinstance(move["usd"], (int, float)) else 0)
    assert any(needle in e for e in errors), errors


def test_portfolio_output_accepts_a_delivered_in_move_excluded_from_the_sum():
    delivered = _good_move(id="in:1", dir="in", usd=25, tradeId="t-9")
    pending = _good_move(id="in:2", dir="in", usd=3)
    del pending["deliveredAt"]
    assert _moves_errors([delivered], in_transit=0) == []
    assert _moves_errors([delivered, pending], in_transit=3) == []
    assert any("without deliveredAt" in e for e in _moves_errors([delivered, pending], in_transit=28))


def test_portfolio_output_rejects_bad_move_collections():
    assert any("duplicate id" in e for e in _moves_errors([_good_move(), _good_move()]))
    many = [_good_move(id=f"m{i}", usd=0) for i in range(51)]
    assert any("at most 50" in e for e in _moves_errors(many))
    assert any("closeOut.moves" in e for e in _moves_errors("x", in_transit=0))
    assert any("moves[0]" in e for e in _moves_errors(["x"], in_transit=0))


def test_portfolio_output_rejects_moves_sum_mismatch():
    pending = _good_move(id="p", usd=7)
    del pending["deliveredAt"]
    errors = _moves_errors([pending], in_transit=6.5)
    assert any("without deliveredAt" in e for e in errors), errors
    errors = _moves_errors([_good_move(usd=40.5), pending], in_transit=47.5)
    assert any("without deliveredAt" in e for e in errors), errors
    assert _moves_errors([_good_move(usd=40.5), pending], in_transit=7) == []
    assert _moves_errors([_good_move(usd=40.5)], in_transit=0) == []
    assert _moves_errors([_good_move(usd=40.5)], in_transit=None) == []
    env = _good_portfolio_envelope()
    env["closeOut"] = {**_good_close_out(), "inTransitUsd": None, "moves": [_good_move()]}
    assert any("inTransitUsd" in e for e in validate.check_portfolio_output(env))


@pytest.mark.parametrize("rows,needle", [
    ([{"chainId": 0, "address": _MOVE_TOKEN}], "depositTo[0].chainId"),
    ([{"chainId": 1, "address": "0x12"}], "depositTo[0].address"),
    ([{"chainId": 1}], "depositTo[0].address"),
    ([{"chainId": 1, "address": _MOVE_TOKEN, "x": 1}], "depositTo[0].x"),
    ([{"chainId": 1, "address": _MOVE_TOKEN}] * 11, "at most 10"),
    ("x", "closeOut.depositTo"),
])
def test_portfolio_output_rejects_malformed_deposit_to(rows, needle):
    errors = _moves_errors([], in_transit=0, deposit_to=rows)
    assert any(needle in e for e in errors), errors


def test_a_venue_whose_scripts_never_emit_moves_warns_without_failing(tmp_path):
    d = _venue_skill(tmp_path)
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    warnings = [w for w in result["warnings"] if "emits moves" in w or "emit moves" in w]
    assert len(warnings) == 1 and "landing is deprecated" in warnings[0]
    assert not any("moves" in e for e in result["errors"])
    (d / "scripts" / "venue.py").write_text('out["closeOut"] = {"moves": []}\n')
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    assert not any("emit moves" in w for w in result["warnings"])


def test_portfolio_output_checks_close_out_landing():
    landing = {"chainId": 1, "token": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "balance": 10.3}
    env = _good_portfolio_envelope()
    env["closeOut"] = {**_good_close_out(), "inTransitUsd": 150.83, "landing": landing}
    assert validate.check_portfolio_output(env) == []
    for bad in ("x", {**landing, "chainId": 0}, {**landing, "token": "usdc"},
                {**landing, "balance": -1}, {**landing, "extra": 1}, {"chainId": 1, "token": landing["token"]}):
        env["closeOut"]["landing"] = bad
        assert any("landing" in e for e in validate.check_portfolio_output(env)), bad


def _good_steps():
    return [
        {"key": "cancel_orders", "label": "Cancel open orders", "state": "done", "count": 2},
        {"key": "close_positions", "label": "Close positions", "state": "current", "count": 1,
         "reason": "price_too_far", "holdUntil": "2026-12-12T08:00:00+00:00"},
        {"key": "withdraw", "label": "Withdraw cash", "state": "pending", "usd": 40.5, "since": None},
        {"key": "my_venue_thing", "label": "Venue specific", "state": "skipped"},
    ]


def test_portfolio_output_accepts_close_out_steps():
    env = _good_portfolio_envelope()
    env["closeOut"] = {**_good_close_out(), "steps": _good_steps()}
    assert validate.check_portfolio_output(env) == []
    env["closeOut"]["steps"] = []
    assert validate.check_portfolio_output(env) == []


def test_portfolio_output_rejects_bad_close_out_steps():
    def errors_for(mutate):
        env = _good_portfolio_envelope()
        env["closeOut"] = {**_good_close_out(), "steps": _good_steps()}
        mutate(env["closeOut"]["steps"])
        return validate.check_portfolio_output(env)

    assert any("steps[0].state" in e for e in errors_for(lambda s: s[0].update(state="running")))
    assert any("steps[0].key" in e for e in errors_for(lambda s: s[0].update(key="CancelOrders")))
    assert any("steps[0].key" in e for e in errors_for(lambda s: s[0].update(key="a" * 41)))
    assert any("steps[0].label" in e for e in errors_for(lambda s: s[0].update(label="x" * 81)))
    assert any("steps[0].label" in e for e in errors_for(lambda s: s[0].pop("label")))
    assert any("steps[0].count" in e for e in errors_for(lambda s: s[0].update(count=-1)))
    assert any("steps[0].count" in e for e in errors_for(lambda s: s[0].update(count=1.5)))
    assert any("steps[2].usd" in e for e in errors_for(lambda s: s[2].update(usd=-0.1)))
    assert any("steps[1].holdUntil" in e for e in errors_for(lambda s: s[1].update(holdUntil="tomorrow")))
    assert any("steps[2].since" in e for e in errors_for(lambda s: s[2].update(since="2026-12-11T10:00:00")))
    assert any("steps[1].reason" in e for e in errors_for(lambda s: s[1].update(reason="Too far!")))
    assert any("steps[0].zzz" in e for e in errors_for(lambda s: s[0].update(zzz=1)))
    assert any("at most 20" in e for e in errors_for(lambda s: s.extend([s[0]] * 20)))
    env = _good_portfolio_envelope()
    env["closeOut"] = {**_good_close_out(), "steps": {}}
    assert any("closeOut.steps" in e for e in validate.check_portfolio_output(env))


def test_portfolio_output_close_out_only_on_done():
    not_used = {"ok": True, "status": "not_used", "closeOut": _good_close_out()}
    assert any("closeOut" in e for e in validate.check_portfolio_output(not_used))
    failed = {"ok": False, "error": {"code": "VENUE_DOWN", "message": "down"}, "closeOut": _good_close_out()}
    assert any("closeOut" in e for e in validate.check_portfolio_output(failed))


def test_portfolio_output_known_account_on_errors_only():
    err = {"code": "VENUE_DOWN", "message": "down"}
    assert validate.check_portfolio_output({"ok": False, "error": err, "knownAccount": True}) == []
    assert any("knownAccount" in e for e in validate.check_portfolio_output({"ok": False, "error": err, "knownAccount": "yes"}))
    assert any("knownAccount" in e for e in validate.check_portfolio_output({**_good_portfolio_envelope(), "knownAccount": True}))
    assert any("knownAccount" in e for e in validate.check_portfolio_output({"ok": True, "status": "not_used", "knownAccount": True}))


def test_portfolio_output_checks_orders():
    env = _good_portfolio_envelope()
    order = {
        "id": "o1", "market": "m", "outcome": None, "side": "buy", "type": "limit",
        "price": 0.4, "size": 3, "unit": "shares", "filled": None, "reservedUsd": 1.2, "placedAt": None,
    }
    env["data"]["orders"] = [order]
    assert validate.check_portfolio_output(env) == []
    env["data"]["orders"] = [{**order, "side": "hold", "type": "market"}]
    errors = validate.check_portfolio_output(env)
    assert any("orders[0].side" in e for e in errors) and any("orders[0].type" in e for e in errors)


def _good_notice(**over):
    n = {
        "key": "settled:ETH-20261225-3000-C", "subject": "ETH-20261225-3000-C",
        "text": {"en": "Your option settled for 12.50 USD.", "ko": "settled 12.50", "zh": "settled 12.50"},
        "push": {"en": "An option settled", "ko": "settled", "zh": "settled"},
        "expiresAt": "2026-12-31T00:00:00Z",
    }
    n.update(over)
    return n


def test_portfolio_output_accepts_notices_and_awake_until():
    env = _good_portfolio_envelope()
    env["notices"] = [_good_notice(), _good_notice(key="b", subject=None, push=None, expiresAt=None)]
    env["awakeUntil"] = "2026-12-25T10:00:00Z"
    assert validate.check_portfolio_output(env) == []
    env["notices"] = []
    env["awakeUntil"] = None
    assert validate.check_portfolio_output(env) == []


_DUTY_UUID = "123e4567-e89b-12d3-a456-426614174000"


@pytest.mark.parametrize("placed", [
    None,
    {"dutyId": _DUTY_UUID},
    {"sessionKey": "agent:main:bevo:duty:" + _DUTY_UUID},
    {"sessionKey": "agent:main:bevo:abc"},
])
def test_portfolio_output_accepts_placed_from(placed):
    env = _good_portfolio_envelope()
    env["notices"] = [_good_notice(placedFrom=placed)]
    assert validate.check_portfolio_output(env) == []


@pytest.mark.parametrize("placed", [
    "x",
    {},
    {"dutyId": _DUTY_UUID, "sessionKey": "agent:main:bevo:abc"},
    {"dutyId": "not-a-uuid"},
    {"dutyId": 5},
    {"sessionKey": "agent:main:other"},
    {"sessionKey": ""},
    {"sessionKey": "agent:main:bevo:" + "a" * 200},
    {"sessionKey": 5},
    {"walletId": "w"},
])
def test_portfolio_output_rejects_bad_placed_from(placed):
    env = _good_portfolio_envelope()
    env["notices"] = [_good_notice(placedFrom=placed)]
    assert any("placedFrom" in e for e in validate.check_portfolio_output(env))


def _with_notices(notices, **extra):
    env = _good_portfolio_envelope()
    env["notices"] = notices
    env.update(extra)
    return validate.check_portfolio_output(env)


@pytest.mark.parametrize("notices,needle", [
    ("x", "envelope.notices: must be an array"),
    ([_good_notice(key=str(i)) for i in range(11)], "at most 10"),
    ([_good_notice(), _good_notice()], "duplicate key"),
    ([_good_notice(key="-bad")], "notices[0].key"),
    ([_good_notice(key="a" * 81)], "notices[0].key"),
    ([_good_notice(subject="s" * 121)], "notices[0].subject"),
    ([_good_notice(text={"en": "a", "ko": "b"})], "text.zh: required"),
    ([_good_notice(text={"en": "a", "ko": "b", "zh": "c", "fr": "d"})], "text.fr: unknown key"),
    ([_good_notice(text={"en": "a" * 1001, "ko": "b", "zh": "c"})], "text.en"),
    ([_good_notice(push={"en": "Settled 5", "ko": "a", "zh": "b"})], "push.en: must not contain digits"),
    ([_good_notice(push={"en": "Won $", "ko": "a", "zh": "b"})], "push.en: must not contain digits"),
    ([_good_notice(push={"en": "up 5%", "ko": "a", "zh": "b"})], "push.en"),
    ([_good_notice(push={"en": "a" * 121, "ko": "a", "zh": "b"})], "push.en"),
    ([_good_notice(expiresAt="soon")], "notices[0].expiresAt"),
    ([_good_notice(extra=1)], "notices[0].extra: unknown key"),
    ([_good_notice(subject=None, push=None) | {"text": None}], "notices[0].text"),
])
def test_portfolio_output_rejects_bad_notices(notices, needle):
    errors = _with_notices(notices)
    assert any(needle in e for e in errors), errors


def test_portfolio_output_rejects_bad_awake_until():
    assert any("awakeUntil" in e for e in _with_notices([], awakeUntil="tomorrow"))
    assert any("awakeUntil" in e for e in _with_notices([], awakeUntil=5))


def test_portfolio_output_rejects_notices_off_done():
    errors = validate.check_portfolio_output({"ok": True, "status": "not_used", "notices": []})
    assert any("envelope.notices: unknown key" in e for e in errors)
    errors = validate.check_portfolio_output(
        {"ok": False, "error": {"code": "VENUE_DOWN", "message": "x"}, "awakeUntil": None}
    )
    assert any("envelope.awakeUntil: unknown key" in e for e in errors)


def test_portfolio_output_checks_error_envelopes():
    assert validate.check_portfolio_output({"ok": False}) != []
    bad_code = validate.check_portfolio_output({"ok": False, "error": {"code": "TIMEOUT", "message": "x"}})
    assert any("error.code" in e for e in bad_code)
    assert validate.check_portfolio_output([]) == ["envelope: must be a JSON object"]


@pytest.mark.parametrize("path,cap", [
    (("data", "wallet"), 120),
    (("data", "positions", 0, "id"), 120),
    (("data", "positions", 0, "market"), 120),
    (("data", "positions", 0, "outcome"), 80),
    (("data", "positions", 0, "side"), 20),
    (("data", "positions", 0, "unit"), 20),
    (("data", "positions", 0, "details", 0, "label"), 40),
    (("data", "positions", 0, "details", 0, "value"), 120),
])
def test_portfolio_output_string_caps_match_the_server(path, cap):
    assert validate.check_portfolio_output(_mutated(path, "x" * cap)) == []
    errors = validate.check_portfolio_output(_mutated(path, "x" * (cap + 1)))
    assert any(".".join(str(k) for k in path[-1:]) in e for e in errors), errors


@pytest.mark.parametrize("field,cap", [("id", 120), ("market", 120), ("outcome", 80), ("unit", 20)])
def test_portfolio_output_order_string_caps_match_the_server(field, cap):
    order = {
        "id": "o1", "market": "m", "outcome": None, "side": "buy", "type": "limit",
        "price": 0.4, "size": 3, "unit": "shares", "filled": None, "reservedUsd": 1.2, "placedAt": None,
    }
    env = _good_portfolio_envelope()
    env["data"]["orders"] = [{**order, field: "x" * cap}]
    assert validate.check_portfolio_output(env) == []
    env["data"]["orders"] = [{**order, field: "x" * (cap + 1)}]
    assert any(f"orders[0].{field}" in e for e in validate.check_portfolio_output(env))


def test_portfolio_output_number_bounds_and_timestamps_match_the_server():
    assert validate.check_portfolio_output(_mutated(("data", "valueUsd"), 1e15)) == []
    assert validate.check_portfolio_output(_mutated(("data", "valueUsd"), 1e15 * 10)) != []
    assert validate.check_portfolio_output(_mutated(("data", "positions", 0, "entryPrice"), -0.1)) != []
    assert validate.check_portfolio_output(_mutated(("data", "positions", 0, "pnlUsd"), -1e15)) == []
    assert validate.check_portfolio_output(_mutated(("data", "positions", 0, "size"), 2e15)) != []
    assert validate.check_portfolio_output(_mutated(("data", "asOf"), "2026-11-25T10:00:00+08:00")) == []
    assert validate.check_portfolio_output(_mutated(("data", "asOf"), "2026-11-25")) != []
    assert validate.check_portfolio_output(_mutated(("data", "asOf"), "2026-11-25T10:00:00")) != []


def test_portfolio_output_accepts_the_reference_error_envelope():
    env = {
        "ok": False, "status": "error", "data": None,
        "error": {"code": "BAD_ARGS", "message": "missing --wallet", "hint": "pass --wallet <address>"},
    }
    assert validate.check_portfolio_output(env) == []
    env["error"]["hint"] = 5
    assert any("error.hint" in e for e in validate.check_portfolio_output(env))
    env["error"]["hint"] = "ok"
    env["status"] = "done"
    assert any("envelope.status" in e for e in validate.check_portfolio_output(env))


def test_portfolio_output_cli_rejects_a_bad_envelope_and_bad_files(tmp_path, capsys):
    bad = _write_envelope(tmp_path, _mutated(("data", "currency"), "EUR"))
    rc, out = _run_main(["--portfolio-output", str(bad)], capsys)
    assert rc == 1 and "data.currency" in out
    junk = tmp_path / "junk.json"
    junk.write_text("not json")
    rc, out = _run_main(["--portfolio-output", str(junk)], capsys)
    assert rc == 1 and "not readable JSON" in out
    rc, out = _run_main(["--portfolio-output", str(tmp_path / "absent.json"), "--json"], capsys)
    assert rc == 1 and json.loads(out)["ok"] is False


# --- templates a skill ships in its own repo ------------------------------------------------


def _templates_skill(tmp_path, templates, copy=("valid",)):
    butler = {
        "moneyMoving": True,
        "keywords": ["fixture"],
        "requires": {"bins": ["acp", "bevo-read", "bevo-notify"]},
        "templates": templates,
    }
    d = write_skill(tmp_path, "foo", fm={"metadata": json.dumps({"butler": butler}, separators=(",", ":"))})
    for tid in copy:
        dest = d / "templates" / tid
        shutil.copytree(FIXTURES / "valid", dest)
        recipe = json.loads((dest / "recipe.json").read_text())
        recipe["id"] = tid
        recipe.pop("version", None)
        (dest / "recipe.json").write_text(json.dumps(recipe))
    return d


def test_skill_templates_listed_in_its_repo_pass(tmp_path):
    ok, result = check_skill(_templates_skill(tmp_path, ["valid"]))
    assert ok, result["errors"]


def test_skill_template_owners_names_the_skill_that_ships_each_template(tmp_path):
    d = _templates_skill(tmp_path, ["valid"])
    assert validate.read_skill_templates(d) == ["valid"]
    assert validate.skill_template_owners([d]) == {"valid": d.name}
    assert validate.skill_template_owners([SKILL_FIXTURES / "valid"]) == {}


@pytest.mark.parametrize("templates, needle", [
    ([], "non-empty array"),
    ("valid", "non-empty array"),
    (["valid", "valid"], "twice"),
    (["Bad_Id"], "not a template id"),
    (["missing"], "templates/missing/ is not in the repo"),
    ([f"t{i}x" for i in range(6)], "must be <= 5"),
])
def test_skill_templates_bad_declarations_error(tmp_path, templates, needle):
    ok, result = check_skill(_templates_skill(tmp_path, templates))
    assert not ok
    assert any("metadata.butler.templates" in e and needle in e for e in result["errors"]), result["errors"]


def test_skill_template_is_held_to_the_template_rules(tmp_path):
    d = _templates_skill(tmp_path, ["valid"])
    (d / "templates" / "valid" / "duty.py").unlink()
    ok, result = check_skill(d)
    assert not ok
    assert any(e.startswith("templates/valid:") for e in result["errors"]), result["errors"]


def test_skill_template_takes_the_skill_version(tmp_path):
    d = _templates_skill(tmp_path, ["valid"])
    recipe_path = d / "templates" / "valid" / "recipe.json"
    recipe = json.loads(recipe_path.read_text())
    recipe["version"] = 3
    recipe_path.write_text(json.dumps(recipe))
    ok, result = check_skill(d)
    assert not ok
    assert any("templates/valid:" in e and "drop `version`" in e for e in result["errors"]), result["errors"]


def _line(key="cash", kind="usd", value=100.0, **over):
    return {"key": key, "label": key.replace("_", " ").title(), "kind": kind, "value": value, "show": "card", **over}


def _display_envelope(summary=None, position_lines=None, value_usd=99.51, position_value=-3.5):
    env = _good_portfolio_envelope()
    data = env["data"]
    data["valueUsd"] = value_usd
    data["positions"][0]["valueUsd"] = position_value
    if position_lines is not None:
        data["positions"][0]["lines"] = position_lines
    if summary is not None:
        data["summary"] = summary
    return env


def _margin_summary(cash=103.01, maintenance=29.51, used=29.7, available=73.5):
    return [
        _line("cash", value=cash),
        _line("maintenance_margin", value=maintenance),
        _line("margin_used", kind="pct", value=used),
        _line("available", value=available),
    ]


def test_display_lines_accepted_on_summary_and_positions():
    env = _display_envelope(
        summary=_margin_summary(),
        position_lines=[
            _line("buyback_now", value=9.4, emphasis="strong"),
            _line("expires", kind="time", value="2026-12-18T08:00:00Z"),
            _line("note", kind="text", value=None, l10n={"ko": "메모", "zh": "备注"}, estimate=True, unit="x"),
            _line("day", kind="date", value="2026-12-18", show="sheet"),
        ],
    )
    assert validate.check_portfolio_output(env) == []


def test_display_adds_up_passes_and_fails_by_five_dollars():
    assert validate.check_portfolio_output(_display_envelope(summary=_margin_summary(), value_usd=99.51)) == []
    errors = validate.check_portfolio_output(_display_envelope(summary=_margin_summary(), value_usd=104.51))
    assert any("data.valueUsd" in e for e in errors), errors


def test_display_adds_up_counts_missing_cash_as_zero():
    env = _display_envelope(position_lines=[_line("buyback_now", value=1)], value_usd=3.5, position_value=3.5)
    assert validate.check_portfolio_output(env) == []


def test_display_null_position_value_fails():
    env = _display_envelope(summary=_margin_summary(), position_value=None)
    assert any("numeric valueUsd" in e for e in validate.check_portfolio_output(env))


def test_display_absent_means_no_sum_check():
    env = _good_portfolio_envelope()
    env["data"]["valueUsd"] = 999
    assert validate.check_portfolio_output(env) == []


def test_margin_venue_needs_all_four_keys():
    summary = [s for s in _margin_summary() if s["key"] != "margin_used"]
    errors = validate.check_portfolio_output(_display_envelope(summary=summary))
    assert any("margin_used" in e for e in errors), errors
    errors = validate.check_portfolio_output(_display_envelope(summary=[_line("maintenance_margin", value=1)], value_usd=3.5, position_value=3.5))
    assert any("margin venue" in e for e in errors), errors


def test_margin_available_must_be_cash_minus_maintenance_floored_at_zero():
    errors = validate.check_portfolio_output(_display_envelope(summary=_margin_summary(available=80.0)))
    assert any("available" in e for e in errors), errors
    floored = _margin_summary(cash=10.0, maintenance=29.51, available=0)
    assert validate.check_portfolio_output(_display_envelope(summary=floored, value_usd=6.5, position_value=-3.5)) == []


@pytest.mark.parametrize("line,needle", [
    (_line(key="Cash"), "key"),
    (_line(key="x" * 41), "key"),
    (_line(label=""), "label"),
    (_line(label="x" * 41), "label"),
    (_line(kind="money"), "kind"),
    (_line(value="5"), "value"),
    (_line(value=2e15), "value"),
    (_line(kind="time", value="2026-12-18T08:00:00"), "value"),
    (_line(kind="date", value="2026-13-40"), "value"),
    (_line(kind="text", value="x" * 121), "value"),
    (_line(unit="x" * 21), "unit"),
    (_line(show="top"), "show"),
    (_line(emphasis="loud"), "emphasis"),
    (_line(estimate=False), "estimate"),
    (_line(l10n={"ja": "x"}), "l10n.ja"),
    (_line(l10n={"ko": "x" * 41}), "l10n.ko"),
    ({**_line(), "extra": 1}, "extra"),
])
def test_display_line_rules(line, needle):
    errors = validate.check_portfolio_output(_display_envelope(position_lines=[line], value_usd=3.5, position_value=3.5))
    assert any(needle in e for e in errors), errors


def test_display_line_caps_match_the_server():
    ok = [_line(f"k{i}", value=0) for i in range(8)]
    assert validate.check_portfolio_output(_display_envelope(position_lines=ok, value_usd=3.5, position_value=3.5)) == []
    errors = validate.check_portfolio_output(_display_envelope(position_lines=ok + [_line("k9")], value_usd=3.5, position_value=3.5))
    assert any("at most 8" in e for e in errors), errors
    errors = validate.check_portfolio_output(_display_envelope(position_lines=[_line("a"), _line("a")], value_usd=3.5, position_value=3.5))
    assert any("used twice" in e for e in errors), errors
    edge = _line("a", label="x" * 40, unit="x" * 20, l10n={"ko": "x" * 40, "zh": "x" * 40})
    assert validate.check_portfolio_output(_display_envelope(position_lines=[edge], value_usd=3.5, position_value=3.5)) == []


# --- metadata.butler.copy: the copy-trading contract -------------------------------------------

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
_COPY_VENUE = {**_VENUE, "id": "foo"}
_NO_VENUE = object()


_COPY_SCRIPT = "# fixture\nap.add_argument('--idempotency-key')\nap.add_argument('--usd')\n"


def _copy_skill(tmp_path, copy=None, money=True, venue=None, script=_COPY_SCRIPT):
    butler = {
        "moneyMoving": money,
        "keywords": ["fixture"],
        "requires": {"bins": ["acp", "bevo-read", "bevo-notify", "python3"]},
        "copy": _COPY if copy is None else copy,
    }
    if venue is not _NO_VENUE:
        butler["venue"] = _COPY_VENUE if venue is None else venue
    body = VALID_SKILL_BODY + "\nCopies run `scripts/venue.py copy`.\n"
    d = write_skill(tmp_path, "foo", fm={"metadata": json.dumps({"butler": butler}, separators=(",", ":"))}, body=body)
    (d / "scripts").mkdir(exist_ok=True)
    (d / "scripts" / "venue.py").write_text(script)
    (d / "README.md").write_text(_TRANSIT_README)
    return d


def _copy_errors(d):
    ok, result = validate.validate_skill(d, validate.load_reserved(), json_mode=True, standalone=True)
    return result["errors"]


def test_a_valid_copy_block_passes(tmp_path):
    assert _copy_errors(_copy_skill(tmp_path)) == []


def test_a_copy_block_with_its_optional_fields_passes(tmp_path):
    assert _copy_errors(_copy_skill(tmp_path, {**_COPY, "signalExpirySec": 120, "watchEverySec": 60})) == []


@pytest.mark.parametrize("change,needle", [
    ({"extra": 1}, "copy.extra"),
    ({"schema": 2}, "copy.schema"),
    ({"markets": []}, "copy.markets"),
    ({"markets": ["futures"]}, "copy.markets"),
    ({"markets": ["options", "options"]}, "copy.markets"),
    ({"entry": "scripts/missing.py"}, "not a published file"),
    ({"entry": "run.sh"}, "scripts/**/*.mjs or .py"),
    ({"setup": "python3 scripts/venue.py copy-setup"}, "copy.setup"),
    ({"copy": ["bash", "scripts/venue.py", "copy"]}, "python3 or node"),
    ({"setup": ["node", "scripts/venue.py", "copy-setup"]}, "scripts/**/*.mjs"),
    ({"setup": ["python3", "scripts/missing.py", "copy-setup"]}, "not a published file"),
    ({"exit": ["python3", "scripts/venue.py", "copy-exit"]}, "copy.exit: is refused"),
    ({"minDepositUsd": 0}, "copy.minDepositUsd"),
    ({"minDepositUsd": True}, "copy.minDepositUsd"),
    ({"signalExpirySec": 5}, "copy.signalExpirySec"),
    ({"concurrency": 20}, "copy.concurrency: unknown key"),
    ({"watch": "python3 scripts/venue.py copy-watch"}, "copy.watch"),
    ({"watch": ["bash", "scripts/venue.py", "copy-watch"]}, "copy.watch: must start with python3 or node"),
    ({"watch": ["python3", "scripts/missing.py", "copy-watch"]}, "not a published file"),
    ({"watch": ["python3", "scripts/venue.py", 1]}, "copy.watch"),
    ({"watchEverySec": 14}, "copy.watchEverySec"),
    ({"watchEverySec": 601}, "copy.watchEverySec"),
    ({"watchEverySec": 60.0}, "copy.watchEverySec"),
    ({"grant": "python3 scripts/venue.py copy-grant"}, "copy.grant"),
    ({"grant": ["bash", "scripts/venue.py", "copy-grant"]}, "copy.grant: must start with python3 or node"),
    ({"grant": ["python3", "scripts/missing.py", "copy-grant"]}, "not a published file"),
    ({"hosts": []}, "copy.hosts"),
    ({"hosts": "api.venue.example"}, "copy.hosts"),
    ({"hosts": ["https://api.venue.example"]}, "copy.hosts"),
    ({"hosts": ["api.venue.example/v1"]}, "copy.hosts"),
    ({"hosts": ["api.venue.example:443"]}, "copy.hosts"),
    ({"hosts": ["API.Venue.example"]}, "copy.hosts"),
    ({"hosts": [""]}, "copy.hosts"),
    ({"hosts": ["api.venue.example", "api.venue.example"]}, "copy.hosts"),
    ({"hosts": [f"h{i}.venue.example" for i in range(9)]}, "copy.hosts"),
    ({"hosts": ["127.0.0.1"]}, "copy.hosts"),
    ({"hosts": ["0x7f.0.0.0x1"]}, "copy.hosts"),
    ({"hosts": ["127.1"]}, "copy.hosts"),
    ({"hosts": ["api.venue.x2"]}, "copy.hosts"),
    ({"templates": {"dca": {"markets": ["options"]}}}, "copy.templates: unknown key"),
])
def test_copy_rule_violations_error(tmp_path, change, needle):
    errors = _copy_errors(_copy_skill(tmp_path, {**_COPY, **change}))
    assert any(needle in e for e in errors), errors


def test_a_copy_block_with_eight_hosts_passes(tmp_path):
    hosts = [f"h{i}.venue.example" for i in range(8)]
    assert _copy_errors(_copy_skill(tmp_path, {**_COPY, "hosts": hosts})) == []


@pytest.mark.parametrize("name", ["setup", "copy", "watch", "grant"])
def test_a_copy_command_whose_script_is_not_the_entry_errors(tmp_path, name):
    d = _copy_skill(tmp_path, {**_COPY, name: ["python3", "scripts/other.py", name]})
    (d / "scripts" / "other.py").write_text("# fixture\n")
    errors = _copy_errors(d)
    assert any(f"copy.{name}: its script must be the entry" in e for e in errors), errors


def test_a_copy_command_longer_than_16_elements_errors(tmp_path):
    long_argv = ["python3", "scripts/venue.py"] + [f"a{i}" for i in range(15)]
    assert len(long_argv) == 17
    errors = _copy_errors(_copy_skill(tmp_path, {**_COPY, "copy": long_argv}))
    assert any("copy.copy: must have at most 16 elements" in e for e in errors), errors


def test_a_copy_command_of_exactly_16_elements_passes(tmp_path):
    argv = ["python3", "scripts/venue.py"] + [f"a{i}" for i in range(14)]
    assert _copy_errors(_copy_skill(tmp_path, {**_COPY, "copy": argv})) == []


@pytest.mark.parametrize("missing", ["schema", "markets", "entry", "setup", "copy", "watch", "grant", "hosts", "minDepositUsd"])
def test_every_required_copy_field_is_required(tmp_path, missing):
    copy = {k: v for k, v in _COPY.items() if k != missing}
    errors = _copy_errors(_copy_skill(tmp_path, copy))
    assert any(f"copy.{missing}" in e and "required field missing" in e for e in errors), errors


def test_a_copyable_skill_must_declare_a_venue(tmp_path):
    errors = _copy_errors(_copy_skill(tmp_path, venue=_NO_VENUE))
    assert any("metadata.butler.venue: required for a copyable skill" in e for e in errors), errors


def test_a_copyable_skills_venue_id_need_not_be_its_name(tmp_path):
    # The platform maps a skill to its venue by the id the index publishes.
    assert _copy_errors(_copy_skill(tmp_path, venue={**_VENUE, "id": "foo-venue"})) == []


def test_a_venue_id_is_unique_across_the_registry_and_never_another_skills_name():
    errors = validate.venue_id_errors({"a": "shared", "b": "shared", "c": "own"})
    assert set(errors) == {"a", "b"}
    assert "also declared by b" in errors["a"][0]
    errors = validate.venue_id_errors({"a": "b", "b": "own"})
    assert set(errors) == {"a"} and "name of another listed skill" in errors["a"][0]
    assert validate.venue_id_errors({"a": "a", "b": "b-venue", "c": None}) == {}


def test_a_copyable_skills_withdraw_must_take_an_idempotency_key(tmp_path):
    errors = _copy_errors(_copy_skill(tmp_path, script="# fixture\n"))
    assert any("venue.withdraw: must take --idempotency-key" in e for e in errors), errors


@pytest.mark.parametrize("spelling", ["'idempotency-key': {type: 'string'}", "args.idempotency_key"])
def test_an_idempotency_key_read_in_any_spelling_passes(tmp_path, spelling):
    assert _copy_errors(_copy_skill(tmp_path, script=f"# fixture\n{spelling}\nap.add_argument('--usd')\n")) == []


def test_only_the_withdraw_script_counts_as_reading_an_idempotency_key(tmp_path):
    d = _copy_skill(tmp_path, script="# fixture\n")
    (d / "scripts" / "other.py").write_text("# fixture\nap.add_argument('--idempotency-key')\n")
    errors = _copy_errors(d)
    assert any("venue.withdraw: must take --idempotency-key" in e and "scripts/venue.py" in e for e in errors), errors


def test_a_copyable_skills_setup_must_take_a_budget(tmp_path):
    errors = _copy_errors(_copy_skill(tmp_path, script="# fixture\nap.add_argument('--idempotency-key')\n"))
    assert any("copy.setup: must take --usd <amount>" in e and "scripts/venue.py" in e for e in errors), errors


@pytest.mark.parametrize("spelling", [
    "usd: {type: 'string'}", "'usd': { type: 'string' }", "p.add_argument(\"--usd\")",
    "yargs.option('usd', {type: 'string'})", ".option(\"usd\", {type: 'string'})",
    "program.option('--usd <amount>')",
])
def test_a_budget_read_in_any_spelling_passes(tmp_path, spelling):
    script = f"# fixture\nap.add_argument('--idempotency-key')\n{spelling}\n"
    assert _copy_errors(_copy_skill(tmp_path, script=script)) == []


@pytest.mark.parametrize("spelling", [
    "ap.add_argument('--usdc')", "ap.add_argument('--usd-cap')", "ap.add_argument('--usd_cap')",
    ".option('usdc')", "usdc: {type: 'string'}",
])
def test_a_flag_that_only_starts_with_usd_is_no_budget(tmp_path, spelling):
    script = f"# fixture\nap.add_argument('--idempotency-key')\n{spelling}\n"
    errors = _copy_errors(_copy_skill(tmp_path, script=script))
    assert any("copy.setup: must take --usd <amount>" in e for e in errors), errors


def test_a_copyable_skills_withdraw_must_run_a_published_script(tmp_path):
    venue = {**_COPY_VENUE, "withdraw": ["acp", "venue-withdraw"]}
    errors = _copy_errors(_copy_skill(tmp_path, venue=venue))
    assert any("venue.withdraw: must run a published script" in e for e in errors), errors


def test_a_copyable_skill_name_may_be_long_its_venue_id_may_not(tmp_path):
    # The name is not the venue id: only the id is held to the runtime's 32 characters.
    name = "a" * 33
    d = _copy_skill(tmp_path / "long-name", venue={**_COPY_VENUE, "id": "short-venue"})
    md = d / "SKILL.md"
    md.write_text(md.read_text().replace("name: foo", f"name: {name}", 1))
    assert not any("venue" in e or "32 characters" in e for e in _copy_errors(d)), _copy_errors(d)
    d = _copy_skill(tmp_path / "long-id", venue={**_COPY_VENUE, "id": name})
    assert any("venue.id" in e and "at most 32 characters" in e for e in _copy_errors(d)), _copy_errors(d)


def test_a_venue_without_copy_needs_no_idempotency_key_or_matching_id(tmp_path):
    assert _venue_errors(_venue_skill(tmp_path)) == []


def test_a_copyable_skill_must_move_money(tmp_path):
    errors = _copy_errors(_copy_skill(tmp_path, money=False))
    assert any("set moneyMoving to true" in e for e in errors), errors


_ADDRESS = "0x" + "aB" * 20


def test_a_copy_block_with_signs_errors(tmp_path):
    copy = {**_COPY, "signs": {"setup": [], "exit": [], "grant": []}}
    errors = _copy_errors(_copy_skill(tmp_path, copy))
    assert any("copy.signs" in e for e in errors), errors


@pytest.mark.parametrize("where", ["description", "body", "keywords"])
def test_an_address_in_a_copyable_skill_is_linted(tmp_path, where):
    d = _copy_skill(tmp_path)
    md = d / "SKILL.md"
    text = md.read_text()
    if where == "body":
        text += f"\nSend it to {_ADDRESS}.\n"
    elif where == "description":
        text = text.replace("description: ", f"description: {_ADDRESS} ", 1)
    elif where == "keywords":
        text = text.replace('"keywords":[', f'"keywords":["{_ADDRESS}",', 1)
    md.write_text(text)
    assert any("address-lint" in e for e in _copy_errors(d)), _copy_errors(d)


def _withdraw_answer(**change):
    answer = {
        "venue": "foo", "mode": "all",
        "moved": [{"key": "cash", "title": "USDC", "valueUsd": 12.5, "txHash": "0xabc"}],
        "pending": [], "kept": [], "empty": True, "withdrawalSent": 12.5,
    }
    answer.update(change)
    return {k: v for k, v in answer.items() if v is not ...}


def test_a_good_withdraw_answer_passes():
    assert validate.check_withdraw_output(_withdraw_answer()) == []
    held = _withdraw_answer(
        empty=False, holdUntil=1767225600, ok=True,
        kept=[{"key": "opt:1", "title": "ETH call", "valueUsd": None, "reason": "not_closable"}],
    )
    assert validate.check_withdraw_output(held) == []
    assert validate.check_withdraw_output(_withdraw_answer(holdUntil=None)) == []
    dust = _withdraw_answer(kept=[{"key": "cash", "title": "USDC", "valueUsd": 0.4, "reason": "below_minimum"}])
    assert validate.check_withdraw_output(dust) == []


@pytest.mark.parametrize("change,needle", [
    ({"empty": ...}, "answer.empty: required"),
    ({"withdrawalSent": ...}, "answer.withdrawalSent: required"),
    ({"empty": "yes"}, "answer.empty: must be"),
    ({"withdrawalSent": -1}, "answer.withdrawalSent: must be"),
    ({"holdUntil": 1.5, "empty": False}, "answer.holdUntil: must be"),
    ({"holdUntil": 1767225600}, "answer.holdUntil: only for a venue that is not empty"),
    ({"kept": [{"key": "p", "title": "P", "valueUsd": 1, "reason": "position_kept"}]}, "answer.empty: must be false"),
    ({"kept": [{"key": "c", "title": "C", "valueUsd": 0.4, "reason": "below_minimum"},
               {"key": "p", "title": "P", "valueUsd": 1, "reason": "position_kept"}]}, "answer.empty: must be false"),
    ({"kept": [{"key": "p", "title": "P", "valueUsd": 1, "reason": "why"}], "empty": False}, "answer.kept[0].reason"),
    ({"mode": "some"}, "answer.mode"),
    ({"extra": 1}, "answer.extra: unknown key"),
])
def test_withdraw_answer_violations_error(change, needle):
    errors = validate.check_withdraw_output(_withdraw_answer(**change))
    assert any(needle in e for e in errors), errors


def test_withdraw_output_cli(tmp_path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_withdraw_answer()))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_withdraw_answer(empty=...)))
    rc, out = _run_main(["--withdraw-output", str(good)], capsys)
    assert rc == 0 and "OK" in out
    rc, out = _run_main(["--withdraw-output", str(bad), "--json"], capsys)
    assert rc == 1
    assert json.loads(out)["withdrawOutput"]["errors"] == ["answer.empty: required field missing"]


def test_read_skill_copy_reads_the_block(tmp_path):
    d = _copy_skill(tmp_path)
    assert validate.read_skill_copy(d) == _COPY
    assert validate.read_skill_copy(write_skill(tmp_path / "plain")) is None


_PURPOSE_BUTLER = {
    "moneyMoving": True,
    "keywords": ["fixture"],
    "requires": {"bins": ["acp", "bevo-read", "bevo-notify", "python3"]},
    "portfolio": {"script": "scripts/portfolio.py", "site": "https://venue.example", "name": "Venue", "chains": [1]},
}


def _purpose_skill(tmp_path, script="", skill_extra="", ref=None):
    d = write_skill(
        tmp_path, "foo",
        fm={"metadata": json.dumps({"butler": _PURPOSE_BUTLER}, separators=(",", ":"))},
        body=VALID_SKILL_BODY + skill_extra,
    )
    (d / "scripts").mkdir(exist_ok=True)
    (d / "scripts" / "portfolio.py").write_text(script or "# fixture\n")
    if ref is not None:
        (d / "references").mkdir(exist_ok=True)
        (d / "references" / "deposit.md").write_text(ref)
    return d


def _purpose_errors(d):
    ok, result = check_skill(d)
    return [e for e in result["errors"] if "--purpose" in e or "--venue" in e]


def test_purpose_flags_typed_in_skill_md_fail(tmp_path):
    d = _purpose_skill(tmp_path, skill_extra="\n```\nacp trade send --purpose deposit --venue Venue\n```\n")
    assert _purpose_errors(d)


def test_purpose_flags_typed_in_reference_fail(tmp_path):
    d = _purpose_skill(tmp_path, ref="# Deposit\n\nRun `acp trade send --to 0xabc --venue Venue`.\n")
    assert _purpose_errors(d)


def test_purpose_flags_continued_line_fail(tmp_path):
    d = _purpose_skill(tmp_path, ref="# Deposit\n\n```\nacp trade send \\\n  --purpose deposit\n```\n")
    assert _purpose_errors(d)


def test_purpose_flags_mentioned_with_negation_pass(tmp_path):
    d = _purpose_skill(tmp_path, ref="# Deposit\n\nNever type --purpose or --venue on `acp trade`.\n")
    assert _purpose_errors(d) == []


def test_script_venue_literal_matching_portfolio_name_passes(tmp_path):
    d = _purpose_skill(tmp_path, script='cmd = ["acp", "trade", "send", "--venue", "Venue"]\n')
    assert _purpose_errors(d) == []


def test_script_venue_literal_mismatching_portfolio_name_fails(tmp_path):
    d = _purpose_skill(tmp_path, script='cmd = ["acp", "trade", "send", "--venue", "Other"]\n')
    assert any("portfolio.name" in e for e in _purpose_errors(d))


def test_script_venue_computed_value_is_skipped(tmp_path):
    d = _purpose_skill(tmp_path, script='cmd = ["acp", "trade", "send", "--venue", NAME]\n')
    assert _purpose_errors(d) == []


@pytest.mark.parametrize(
    ("rules", "problem"),
    [
        ([{"setting": "MARGIN_USD", "times": 2.2}], None),
        ([{"setting": "DEPOSIT_USD"}, {"setting": "MARGIN_USD", "times": 1.03}], None),
        ([], "1 to 4"),
        ({"setting": "MARGIN_USD"}, "1 to 4"),
        ([{"setting": "MARGIN"}], "must name a number"),
        ([{"setting": "MARKET"}], "must name a number"),
        ([{"setting": "MARGIN_USD", "times": 0}], "above 0"),
        ([{"setting": "MARGIN_USD", "plus": 5}], "only setting and times"),
    ],
)
def test_start_amount_names_numeric_settings(rules, problem):
    issues = validate.Issues()
    number = {"type": "number"}
    params = {"properties": {"MARGIN_USD": number, "DEPOSIT_USD": number, "MARKET": {"type": "string"}}}
    validate.check_start_amount(rules, params, issues)
    if problem is None:
        assert issues.errors == []
    else:
        assert problem in " ".join(str(e) for e in issues.errors)
