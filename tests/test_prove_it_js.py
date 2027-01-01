"""The same kind of checks as test_prove_it.py, on real Jest and Vitest projects."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / ".chainguard/prove-it"))
sys.dont_write_bytecode = True
MODULES = ROOT / "tests/js/node_modules"
SCRIPT = ROOT / ".chainguard/prove-it/prove_it_js.py"
pytestmark = pytest.mark.skipif(not MODULES.exists(), reason="run npm install in tests/js first")

BUGGY, FIXED = "return price", "return price - off"
REAL = "test('discount', () => { expect(total(10, 3)).toBe(7) })\n"
FAKE = "test('discount', () => { expect(total(10, 3)).toBeDefined() })\n"


@pytest.fixture(params=["jest", "vitest"])
def check(request, tmp_path):
    from prove_it_js import link
    runner = request.param

    def source(body):
        code = f"function total(price, off) {{ {body} }}\n"
        return code + ("module.exports = { total }\n" if runner == "jest" else "export { total }\n")

    def suite(tests):
        if runner == "jest":
            return "const { total } = require('./shop')\n" + tests
        return "import { expect, test, describe } from 'vitest'\nimport { total } from './shop'\n" + tests

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false",
                               *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    def commit(code, tests):
        if code is not None:
            (tmp_path / "shop.js").write_text(source(code), encoding="utf-8")
        if tests is not None:
            (tmp_path / "shop.test.js").write_text(suite(tests), encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "x", "--allow-empty")
        return git("rev-parse", "HEAD")

    def run(before, after, *args):
        git("init", "-q")
        (tmp_path / ".gitignore").write_text("node_modules\n")
        (tmp_path / "package.json").write_text(json.dumps({"devDependencies": {runner: "*"}}))
        link(MODULES, tmp_path / "node_modules")
        base = commit(*before)
        commit(*after)
        r = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=tmp_path, capture_output=True, text=True,
                           encoding="utf-8", env={**os.environ, "CHAINGUARD_BASE_REVISION": base})
        assert git("status", "--porcelain") == "" and git("worktree", "list").count("\n") == 0
        assert (MODULES / runner / "package.json").exists(), "cleaning up must not touch the real node_modules"
        return r.returncode, r.stdout + r.stderr
    yield run
    modules = tmp_path / "node_modules"
    if modules.exists():
        os.rmdir(modules) if os.name == "nt" else modules.unlink()


def test_real_test_passes(check):
    code, out = check((BUGGY, None), (FIXED, REAL))
    assert code == 0 and "1 proven" in out


def test_fake_test_fails_and_points_to_the_line(check):
    code, out = check((BUGGY, "test('other', () => {})\n"), (FIXED, "test('other', () => {})\n" + FAKE))
    assert code == 1 and "title=discount::" in out and "1 prove nothing" in out


@pytest.mark.parametrize("edited", [FAKE, REAL.replace("test(", "test.skip(")])
def test_weakened_test_fails(check, edited):
    code, out = check((FIXED, REAL), (BUGGY, edited))
    assert code == 1 and "1 weakened" in out


def test_intended_behaviour_change(check):
    code, out = check((FIXED, REAL), (BUGGY, REAL.replace("toBe(7)", "toBe(10)")))
    assert code == 0 and "1 proven" in out


def test_edited_test_only_warns(check):
    code, out = check((FIXED, REAL), ("return -off + price", FAKE))
    assert code == 0 and "::warning" in out and "0 weakened" in out


CASES = ("describe('shop', () => {\n  test.each([\n    [0, 10],\n    [3, 7],\n  ])('off %i', (off, want) => {\n"
         "    expect(total(10, off)).toBe(want)\n  })\n})\n")


def test_removing_cases_only_warns(check):
    code, out = check((FIXED, CASES), (BUGGY, CASES.replace("    [3, 7],\n", "")))
    assert code == 0 and "Adjusted" in out


def test_removing_cases_on_one_line_only_warns(check):
    cases = "test.each([[0, 10], [3, 7]])('off %i', (off, want) => { expect(total(10, off)).toBe(want) })\n"
    code, out = check((FIXED, cases), (BUGGY, cases.replace(", [3, 7]", "")))
    assert code == 0 and "Adjusted" in out


def test_changed_input_only_warns(check):
    code, out = check((FIXED, REAL), (BUGGY, REAL.replace("total(10, 3)", "total(7, 0)")))
    assert code == 0 and "Adjusted" in out


def test_loosening_a_test_with_cases_fails(check):
    code, out = check((FIXED, CASES), (BUGGY, CASES.replace("toBe(want)", "toBeDefined()")))
    assert code == 1 and "1 weakened" in out


def test_comments_are_ignored(check):
    code, out = check((BUGGY, FAKE), (FIXED, "// a note\n" + FAKE))
    assert code == 0 and "Skipped, no test" in out


def test_new_function_is_unclear(check):
    suite = "test('double', () => { expect(total.double(2)).toBe(4) })\n"
    code, out = check((BUGGY, None), (BUGGY + " } total.double = (n) => { return n * 2", suite))
    assert code == 0 and "1 unclear" in out


def test_broken_test_fails(check):
    assert check((BUGGY, None), (FIXED, REAL.replace("7", "8")))[0] == 1


def test_file_that_cannot_load_fails(check):
    code, out = check((BUGGY, None), (FIXED, "import nothing from './missing'\n" + REAL))
    assert code == 1 and "couldn't be loaded" in out


def test_needed(check):
    assert check((BUGGY, REAL), (FIXED, None), "--needed")[0] == 1
