"""test_check_registry.py — scripts/check_registry.py against synthetic
monorepo templates.json and skills.json files."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_check_registry():
    spec = importlib.util.spec_from_file_location(
        "butler_skills_check_registry", REPO_ROOT / "scripts" / "check_registry.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


check_registry = _load_check_registry()

GOOD = [
    {"name": "tmpl-alpha", "path": "templates/tmpl-alpha"},
    {"name": "tmpl-beta", "path": "templates/tmpl-beta"},
]

SKILLS = [
    {"name": "butler-app-checkout", "path": "skills/butler-app-checkout"},
    {"name": "zeta", "path": "skills/zeta"},
]


def _seed_entries(root: Path, templates: list[dict], skills: list[dict]) -> None:
    for row in templates:
        p = row.get("path")
        if isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/"):
            d = root / p
            d.mkdir(parents=True, exist_ok=True)
            (d / "recipe.json").write_text("{}\n")
    for row in skills:
        p = row.get("path")
        if isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/"):
            d = root / p
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text("---\nname: x\n---\n")


def run(
    monkeypatch,
    tmp_path,
    templates,
    *argv,
    skill_rows=None,
    i18n=None,
    seed: bool = True,
) -> int:
    skill_rows = skill_rows or []
    if seed:
        _seed_entries(tmp_path, templates, skill_rows)
    registry = tmp_path / "templates.json"
    registry.write_text(json.dumps({"templates": templates}, indent=2) + "\n")
    skills_path = tmp_path / "skills.json"
    skills_path.write_text(json.dumps({"skills": skill_rows}, indent=2) + "\n")
    monkeypatch.setattr(check_registry, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(check_registry, "REGISTRY_PATH", registry)
    monkeypatch.setattr(check_registry, "SKILLS_REGISTRY_PATH", skills_path)
    i18n_path = tmp_path / "descriptions.json"
    if i18n is not None:
        i18n_path.write_text(i18n if isinstance(i18n, str) else json.dumps(i18n, ensure_ascii=False))
    elif i18n_path.exists():
        i18n_path.unlink()
    monkeypatch.setattr(check_registry, "DESCRIPTION_I18N_PATH", i18n_path)
    monkeypatch.setattr(sys, "argv", ["check_registry.py", *argv])
    return check_registry.main()


def test_valid_registry_passes(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, GOOD) == 0
    out = capsys.readouterr().out
    assert "OK    tmpl-alpha = templates/tmpl-alpha" in out
    assert "OK    tmpl-beta = templates/tmpl-beta" in out


def test_offline_flag_still_accepted(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, GOOD, "--offline") == 0


def test_bad_name_fails(monkeypatch, tmp_path, capsys):
    bad = [{"name": "Butler_Alpha", "path": "templates/Butler_Alpha"}]
    assert run(monkeypatch, tmp_path, bad) == 1
    assert "is not a valid template id" in capsys.readouterr().out


def test_duplicate_name_fails(monkeypatch, tmp_path, capsys):
    dupe = [
        {"name": "tmpl-alpha", "path": "templates/tmpl-alpha"},
        {"name": "tmpl-alpha", "path": "skills/x/templates/tmpl-alpha"},
    ]
    assert run(monkeypatch, tmp_path, dupe) == 1
    assert "tmpl-alpha: listed twice" in capsys.readouterr().out


def test_external_repo_link_is_refused(monkeypatch, tmp_path, capsys):
    rows = [{"name": "tmpl-alpha", "repo": "https://github.com/someone/butler-skill-alpha", "ref": "main"}]
    assert run(monkeypatch, tmp_path, rows, seed=False) == 1
    assert "external `repo` links are no longer used" in capsys.readouterr().out


def test_missing_directory_or_required_file_fails(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, GOOD, seed=False) == 1
    assert "does not exist in this repository" in capsys.readouterr().out

    (tmp_path / "templates" / "tmpl-alpha").mkdir(parents=True)
    assert run(monkeypatch, tmp_path, [GOOD[0]], seed=False) == 1
    assert "has no recipe.json" in capsys.readouterr().out


def test_unsorted_registry_fails(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, list(reversed(GOOD))) == 1
    assert "not sorted by name" in capsys.readouterr().out


def test_missing_templates_list_fails(monkeypatch, tmp_path, capsys):
    registry = tmp_path / "templates.json"
    registry.write_text(json.dumps({"comment": "no templates here"}) + "\n")
    skills_path = tmp_path / "skills.json"
    skills_path.write_text(json.dumps({"skills": []}) + "\n")
    monkeypatch.setattr(check_registry, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(check_registry, "REGISTRY_PATH", registry)
    monkeypatch.setattr(check_registry, "SKILLS_REGISTRY_PATH", skills_path)
    monkeypatch.setattr(check_registry, "DESCRIPTION_I18N_PATH", tmp_path / "descriptions.json")
    monkeypatch.setattr(sys, "argv", ["check_registry.py"])
    assert check_registry.main() == 1
    assert "no `templates` list" in capsys.readouterr().out


def test_real_registry_listing_passes(monkeypatch, capsys):
    """The real monorepo templates.json, skills.json, and i18n/descriptions.json."""
    monkeypatch.setattr(sys, "argv", ["check_registry.py"])
    assert check_registry.main() == 0, capsys.readouterr().out


def test_a_valid_skills_listing_passes(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, GOOD, skill_rows=SKILLS) == 0
    out = capsys.readouterr().out
    assert "OK    butler-app-checkout = skills/butler-app-checkout" in out
    assert "OK    tmpl-alpha = templates/tmpl-alpha" in out


def test_a_skill_name_mastra_would_drop_fails(monkeypatch, tmp_path, capsys):
    for name in ("foo--bar", "Foo", "foo-", "foo_bar", "a" * 65):
        rows = [{"name": name, "path": f"skills/{name}"}]
        assert run(monkeypatch, tmp_path, GOOD, skill_rows=rows) == 1, name
        assert "is not a valid skill name" in capsys.readouterr().out


def test_one_name_is_one_kind_across_both_files(monkeypatch, tmp_path, capsys):
    rows = [{"name": "tmpl-alpha", "path": "skills/tmpl-alpha"}]
    assert run(monkeypatch, tmp_path, GOOD, skill_rows=rows) == 1
    assert "tmpl-alpha: listed in both templates.json and skills.json" in capsys.readouterr().out


def test_skills_json_rules(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, GOOD, skill_rows=list(reversed(SKILLS))) == 1
    assert "skills.json is not sorted by name" in capsys.readouterr().out

    rows = [{"name": "zeta", "path": "skills/zeta", "forceUpdate": True}]
    assert run(monkeypatch, tmp_path, GOOD, skill_rows=rows) == 1
    assert "zeta: `forceUpdate` is for templates.json only" in capsys.readouterr().out

    (tmp_path / "skills.json").write_text(json.dumps({"comment": "no skills key"}))
    monkeypatch.setattr(sys, "argv", ["check_registry.py"])
    assert check_registry.main() == 1
    assert "skills.json has no `skills` list" in capsys.readouterr().out


def test_a_template_may_live_in_a_skill_subfolder_with_force_update(monkeypatch, tmp_path, capsys):
    rows = [{"name": "tmpl-alpha", "path": "skills/my-skill/templates/tmpl-alpha", "forceUpdate": True}]
    assert run(monkeypatch, tmp_path, rows) == 0
    assert "OK    tmpl-alpha = skills/my-skill/templates/tmpl-alpha" in capsys.readouterr().out


def test_bad_paths_are_refused(monkeypatch, tmp_path, capsys):
    for bad in ("templates/other", "templates/../tmpl-alpha", "/tmpl-alpha", "templates/.tmpl-alpha",
                "templates//tmpl-alpha", "", "tmpl-alpha/"):
        rows = [{"name": "tmpl-alpha", "path": bad}]
        assert run(monkeypatch, tmp_path, rows, seed=False) == 1, bad
        assert "tmpl-alpha: path must be a relative folder in this repo ending in 'tmpl-alpha'" in capsys.readouterr().out


# --- i18n/descriptions.json ---------------------------------------------------------------------


def test_translations_of_listed_entries_pass_and_a_missing_language_only_warns(monkeypatch, tmp_path, capsys):
    i18n = {
        "butler-app-checkout": {"ko": "앱에서 심부름을 해요", "zh": "在 App 里替你跑腿"},
        "tmpl-alpha": {"ko": "알파", "zh": "阿尔法"},
        "tmpl-beta": {"ko": "베타"},
    }
    assert run(monkeypatch, tmp_path, GOOD, skill_rows=SKILLS, i18n=i18n) == 0
    out = capsys.readouterr().out
    assert "WARN  tmpl-beta (templates.json): no zh description in i18n/descriptions.json" in out
    assert "WARN  zeta (skills.json): no ko/zh description" in out
    assert "tmpl-alpha (" not in out and "butler-app-checkout (" not in out
    assert "ERROR" not in out


def test_no_translations_file_is_warnings_only(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, GOOD) == 0
    assert "WARN  tmpl-alpha (templates.json): no ko/zh description" in capsys.readouterr().out


def test_a_translation_for_an_unlisted_name_fails(monkeypatch, tmp_path, capsys):
    i18n = {"tmpl-alpha": {"ko": "알파", "zh": "阿尔法"}, "tmpl-gone": {"ko": "없음", "zh": "没有"}}
    assert run(monkeypatch, tmp_path, GOOD, i18n=i18n) == 1
    assert "ERROR i18n/descriptions.json: 'tmpl-gone' is not listed in templates.json or skills.json" in capsys.readouterr().out


def test_malformed_translations_fail(monkeypatch, tmp_path, capsys):
    cases = {
        "not JSON": ("{", "not valid JSON"),
        "not an object": ([], "must be a JSON object"),
        "unsorted": ({"tmpl-beta": {"ko": "베타"}, "tmpl-alpha": {"ko": "알파"}}, "is not sorted by name"),
        "an empty entry": ({"tmpl-alpha": {}}, "tmpl-alpha: must be an object of one or more"),
        "a language the app does not ship": ({"tmpl-alpha": {"ja": "アルファ"}}, "tmpl-alpha.ja: 'ja' is not a language the app ships (ko, zh)"),
        "an empty text": ({"tmpl-alpha": {"ko": "  "}}, "tmpl-alpha.ko: must be a non-empty string"),
        "padding": ({"tmpl-alpha": {"zh": " 阿尔法"}}, "tmpl-alpha.zh: has leading or trailing whitespace"),
        "too long": ({"tmpl-alpha": {"zh": "长" * 201}}, "tmpl-alpha.zh: must be <= 200 chars, got 201"),
        "two lines": ({"tmpl-alpha": {"ko": "알파\n베타"}}, "tmpl-alpha.ko: must be one line of text"),
        "a bidi override": ({"tmpl-alpha": {"ko": "알파\u202e베타"}}, "tmpl-alpha.ko: contains U+202E bidi override"),
    }
    for case, (i18n, message) in cases.items():
        assert run(monkeypatch, tmp_path, GOOD, i18n=i18n) == 1, case
        assert f"ERROR i18n/descriptions.json: {message}" in capsys.readouterr().out, case
