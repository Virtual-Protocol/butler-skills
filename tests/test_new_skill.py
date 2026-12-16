"""test_new_skill.py — scripts/new_skill.py prints the monorepo flow for a
duty template or skill and keeps the reserved-id / naming gates."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "new_skill.py"


def run(*args: str):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, cwd=str(REPO_ROOT))


def test_prints_create_validate_and_registry_entry_steps():
    proc = run("my-dca", "--owner", "alice")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "mkdir -p templates/my-dca" in out
    assert "python3 scripts/check_registry.py" in out
    assert "python3 scripts/validate.py templates/my-dca" in out
    assert "python3 tests/replay.py --standalone templates/my-dca --fixture trade-activity-page" in out
    assert '{"name": "my-dca", "path": "templates/my-dca"}' in out
    assert "gh pr create --repo Virtual-Protocol/butler-skills --base main" in out
    assert '{"my-dca": {"ko": "...", "zh": "..."}}' in out
    assert "`status`" in out and "TEMPLATE_STANDARD.md § Status line" in out


def test_butler_prefix_strips_to_repo_name():
    proc = run("butler-thing")
    assert proc.returncode == 0, proc.stderr
    assert '"name": "butler-thing"' in proc.stdout
    assert '"path": "templates/butler-thing"' in proc.stdout


def test_reserved_id_and_prefixes_are_refused():
    assert run("clawhub").returncode != 0
    assert run("Bad_Name").returncode != 0
    proc = run("bevo-thing")
    assert proc.returncode != 0
    assert "bundled-command" in proc.stderr


def test_skill_mode_prints_the_skills_json_flow():
    proc = run("gas-watch", "--skill", "--owner", "alice")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "mkdir -p skills/gas-watch" in out
    assert "SKILL.md" in out and "CHANGELOG.md" in out and "recipe.json" not in out
    assert "python3 scripts/validate.py skills/gas-watch" in out and "replay.py" not in out
    assert '{"name": "gas-watch", "path": "skills/gas-watch"}' in out
    assert 'git commit -m "skills: add gas-watch"' in out
    assert "maintainer-only" in out and "two maintainer" in out


def test_skill_mode_uses_mastras_name_rule():
    assert run("foo--bar", "--skill").returncode != 0
    assert run("foo--bar").returncode == 0
    assert run("duty-code", "--skill").returncode != 0


if __name__ == "__main__":
    sys.exit(0)
