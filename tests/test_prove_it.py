"""Each test builds a real git repo with a base commit and a pull request commit."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".chainguard/prove-it/prove_it.py"
BUGGY = "def total(price, off):\n    return price\n"
FIXED = "def total(price, off):\n    return price - off\n"
REAL = "from shop import total\ndef test_discount():\n    assert total(10, 3) == 7\n"
FAKE = "from shop import total\ndef test_discount():\n    assert total(10, 3) is not None\n"


@pytest.fixture
def check(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false",
                               *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    def commit(files):
        for name, text in files.items():
            path = tmp_path / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "x", "--allow-empty")
        return git("rev-parse", "HEAD")

    def run(before, after, **env):
        git("init", "-q")
        base = commit(before)
        commit(after)
        r = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                           env={**os.environ, "CHAINGUARD_BASE_REVISION": base, **env})
        assert git("status", "--porcelain") == "" and git("worktree", "list").count("\n") == 0
        return r.returncode, r.stdout + r.stderr
    return run


def test_real_test_passes(check):
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": REAL})
    assert code == 0 and "1 proven, 0 prove nothing" in out


def test_fake_test_fails_and_points_to_the_line(check):
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": FAKE})
    assert code == 1 and "::error file=tests/test_shop.py,line=2,title=test_discount::" in out


def test_weakened_test_is_caught(check):
    code, _ = check({"shop.py": BUGGY, "tests/test_shop.py": REAL}, {"shop.py": FIXED, "tests/test_shop.py": FAKE})
    assert code == 1


def test_extra_test_only_warns_unless_strict(check):
    both = REAL + "def test_zero():\n    assert total(5, 0) == 5\n"
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": both})
    assert code == 0 and "::warning" in out


def test_strict_mode(check):
    both = REAL + "def test_zero():\n    assert total(5, 0) == 5\n"
    assert check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": both}, PROVE_IT_STRICT="1")[0] == 1


def test_ignored_test(check):
    marked = FAKE.replace("is not None", "is not None  # prove-it: ok, smoke test")
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": marked})
    assert code == 0 and "Skipped" in out


def test_new_function_is_unclear(check):
    code, out = check({"shop.py": "x = 1\n"}, {"shop.py": "x = 1\n" + FIXED, "tests/test_shop.py": REAL})
    assert code == 0 and "1 unclear" in out


def test_new_module_does_not_hide_a_fake_in_another_file(check):
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": FAKE, "new.py": "y = 1\n",
                                          "tests/test_new.py": "from new import y\ndef test_y():\n    assert y == 1\n"})
    assert code == 0 and "1 prove nothing, 1 unclear" in out


@pytest.mark.parametrize("after", [{"README.md": "hi"}, {"shop.py": FIXED}, {"tests/test_shop.py": FAKE}])
def test_skips_when_there_is_nothing_to_compare(check, after):
    code, out = check({"shop.py": BUGGY}, after)
    assert code == 0 and "Skipped" in out


def test_classes_and_parameters_in_src_layout(check):
    suite = ("import pytest\nfrom shop import total\nclass TestShop:\n"
             "    @pytest.mark.parametrize('off,want', [(0, 10), (3, 7)])\n"
             "    def test_total(self, off, want):\n        assert total(10, off) == want\n")
    code, out = check({"src/shop.py": BUGGY}, {"src/shop.py": FIXED, "tests/test_shop.py": suite})
    assert code == 0 and "1 proven" in out


def test_broken_test_fails(check):
    broken = REAL.replace("== 7", "== 8")
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": broken})
    assert code == 1 and "1 not passing" in out
