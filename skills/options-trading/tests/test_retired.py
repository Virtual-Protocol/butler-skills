"""The retired duty templates, and the hand-off skill that replaced the old rail.

    python3 -m unittest discover -s tests -v
"""

import ast
import json
import re
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
RETIRED = {"options-account": 8, "options-lifecycle": 13}
VENUE_SKILLS = ["derive-xyz", "paradex-trade", "rysk-finance"]


class Finished(SystemExit):
    pass


def fake_bevo(locale=None, me_fails=False, ticks=3):
    bevo = types.ModuleType("bevo")
    bevo.reads, bevo.statuses, bevo.done_with, bevo.notes = [], [], [], []

    def read(path, query=None):
        bevo.reads.append(path)
        if me_fails:
            raise RuntimeError("unreachable")
        return {"user": {"locale": locale}} if locale else {}

    def done(summary=None, **_values):
        bevo.done_with.append(summary)
        raise Finished(0)

    bevo.read = read
    bevo.ticks = lambda: iter(range(ticks))
    bevo.status = lambda state, **values: bevo.statuses.append(state)
    bevo.notify = lambda text, **_kw: bevo.notes.append(text)
    bevo.done = done
    return bevo


def run(name, params=None, **kwargs):
    bevo = fake_bevo(**kwargs)
    env = {"PARAMS": json.dumps(params or {})}
    with mock.patch.dict(sys.modules, {"bevo": bevo}), mock.patch.dict("os.environ", env), \
            mock.patch("subprocess.run", side_effect=AssertionError("runs no command")):
        with unittest.TestCase().assertRaises(Finished):
            runpy.run_path(str(ROOT / "templates" / name / "duty.py"))
    return bevo


def words(name):
    tree = ast.parse((ROOT / "templates" / name / "duty.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "WORDS":
            return ast.literal_eval(node.value)
    raise AssertionError("no WORDS")


class RetiredTemplates(unittest.TestCase):
    def test_finishes_on_its_first_check_reading_only_the_language(self):
        for name in RETIRED:
            bevo = run(name)
            self.assertEqual(bevo.statuses, ["finished"])
            self.assertEqual(bevo.done_with, [words(name)["en"]["retired"]["text"]])
            self.assertEqual(set(bevo.reads), {"/me"})
            self.assertEqual(bevo.notes, [])

    def test_speaks_the_app_language_or_english(self):
        for name in RETIRED:
            self.assertEqual(run(name, locale="ko-KR").done_with, [words(name)["ko"]["retired"]["text"]])
            self.assertEqual(run(name, locale="zh").done_with, [words(name)["zh"]["retired"]["text"]])
            self.assertEqual(run(name, locale="fr").done_with, [words(name)["en"]["retired"]["text"]])
            self.assertEqual(run(name, me_fails=True).done_with, [words(name)["en"]["retired"]["text"]])

    def test_old_settings_still_run(self):
        bevo = run("options-lifecycle", {"HEADS_UP_HOURS": 12, "EXCEPT": ["ETH-20261030-2450-P"]})
        self.assertEqual(bevo.statuses, ["finished"])

    def test_every_language_has_the_note(self):
        for name in RETIRED:
            table = words(name)
            self.assertEqual(sorted(table), ["en", "ko", "zh"])
            for lang in table:
                self.assertEqual(set(table[lang]), {"retired"})
                self.assertNotIn("{", table[lang]["retired"]["text"])
                self.assertNotIn("push", table[lang]["retired"])

    def test_recipe_supersedes_every_older_version_and_never_spends(self):
        for name, version in RETIRED.items():
            recipe = json.loads((ROOT / "templates" / name / "recipe.json").read_text())
            self.assertEqual(recipe["version"], version)
            self.assertFalse(recipe.get("keys"))
            own = {ref for ref in recipe["supersedes"] if ref.startswith(name + "@")}
            self.assertEqual(own, {f"{name}@{n}" for n in range(1, version)})
            self.assertEqual(set(recipe["status"]), {"starting", "finished"})


class HandOff(unittest.TestCase):
    PUBLISHED = [ROOT / "SKILL.md", *sorted((ROOT / "references").glob("**/*.md"))]

    def frontmatter(self):
        text = (ROOT / "SKILL.md").read_text()
        head = text.split("---\n")[1]
        return dict(line.split(": ", 1) for line in head.strip().splitlines())

    def test_requires_the_three_venue_skills(self):
        meta = json.loads(self.frontmatter()["metadata"])["butler"]
        self.assertEqual(meta["requires"]["skills"], VENUE_SKILLS)
        self.assertNotIn("acp", meta["requires"]["bins"])

    def test_no_old_rail_anywhere(self):
        tracked = [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts
                   and "__pycache__" not in p.parts and p.name not in ("CHANGELOG.md", "test_retired.py")]
        for path in tracked:
            text = path.read_text(errors="ignore")
            self.assertIsNone(re.search(r"acp\s+options", text), path)
            self.assertNotIn("/options/", text, path)

    def test_hands_off_to_each_venue_by_name(self):
        text = "\n".join(p.read_text() for p in self.PUBLISHED)
        for skill in VENUE_SKILLS:
            self.assertIn(f"`{skill}`", text)
        for old in ("options-account", "options-lifecycle", "options-order-manager", "options-put-delivery"):
            self.assertIn(old, text)

    def test_keeps_the_general_options_keywords(self):
        keywords = json.loads(self.frontmatter()["metadata"])["butler"]["keywords"]
        for ask in ("options", "sell a put", "buy a call", "my options", "cash secured put", "yield"):
            self.assertIn(ask, keywords)


if __name__ == "__main__":
    unittest.main()
