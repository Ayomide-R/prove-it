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
                           env={**os.environ, "CHAINGUARD_BASE_REVISION": base,
                                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", **env})
        assert git("status", "--porcelain") == "" and git("worktree", "list").count("\n") == 0
        return r.returncode, r.stdout + r.stderr
    return run


def test_real_test_passes(check):
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": REAL})
    assert code == 0 and "1 proven, 0 prove nothing" in out


def test_fake_test_fails_and_points_to_the_line(check):
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": FAKE})
    assert code == 1 and "::error file=tests/test_shop.py,line=2,title=test_discount::" in out


def test_edited_test_only_warns_unless_strict(check):
    before, after = {"shop.py": BUGGY, "tests/test_shop.py": REAL}, {"shop.py": FIXED, "tests/test_shop.py": FAKE}
    code, out = check(before, after)
    assert code == 0 and "::warning" in out and "(edited)" in out


def test_edited_test_fails_when_strict(check):
    before, after = {"shop.py": BUGGY, "tests/test_shop.py": REAL}, {"shop.py": FIXED, "tests/test_shop.py": FAKE}
    assert check(before, after, PROVE_IT_STRICT="1")[0] == 1


@pytest.mark.parametrize("edited", [FAKE, "import pytest\n" + REAL.replace("def test", "@pytest.mark.skip\ndef test")])
def test_weakened_test_fails(check, edited):
    # The pull request breaks working code, then edits the test so that nobody notices
    code, out = check({"shop.py": FIXED, "tests/test_shop.py": REAL}, {"shop.py": BUGGY, "tests/test_shop.py": edited})
    assert code == 1 and "1 weakened" in out and "::error file=tests/test_shop.py" in out


def test_weakened_test_fails_even_next_to_a_good_one(check):
    good = "def test_same():\n    from shop import double\n    assert double(2) == 4\n"
    code, out = check({"shop.py": FIXED, "tests/test_shop.py": REAL},
                      {"shop.py": BUGGY + "def double(n):\n    return n * 2\n", "tests/test_shop.py": FAKE + good})
    assert code == 1 and "1 proven" in out and "1 weakened" in out


def test_marking_a_test_xfail_is_weakening(check):
    marked = "import pytest\n" + REAL.replace("def test", "@pytest.mark.xfail\ndef test")
    assert check({"shop.py": FIXED, "tests/test_shop.py": REAL}, {"shop.py": BUGGY, "tests/test_shop.py": marked})[0] == 1


def test_removing_cases_only_warns(check):
    suite = ("import pytest\nfrom shop import total\n@pytest.mark.parametrize('off,want', [(0, 10), (3, 7)])\n"
             "def test_total(off, want):\n    assert total(10, off) == want\n")
    code, out = check({"shop.py": FIXED, "tests/test_shop.py": suite},
                      {"shop.py": BUGGY, "tests/test_shop.py": suite.replace(", (3, 7)", "")})
    assert code == 0 and "::warning file=tests/test_shop.py" in out and "Adjusted" in out


def test_changed_input_only_warns(check):
    code, out = check({"shop.py": FIXED, "tests/test_shop.py": REAL},
                      {"shop.py": BUGGY, "tests/test_shop.py": REAL.replace("total(10, 3) == 7", "total(7, 0) == 7")})
    assert code == 0 and "Adjusted" in out


@pytest.mark.parametrize("loose", ["total(10, 3) > 0", "total(10, 3) == 7 or True", "total(10, 3)"])
def test_vaguer_assertions_are_weakening(check, loose):
    edited = REAL.replace("total(10, 3) == 7", loose)
    assert check({"shop.py": FIXED, "tests/test_shop.py": REAL}, {"shop.py": BUGGY, "tests/test_shop.py": edited})[0] == 1


def test_intended_behaviour_change_is_not_weakened(check):
    after = REAL.replace("== 7", "== 10")
    code, out = check({"shop.py": FIXED, "tests/test_shop.py": REAL}, {"shop.py": BUGGY, "tests/test_shop.py": after})
    assert code == 0 and "1 proven" in out and "0 weakened" in out


def test_tidied_test_is_not_weakened(check):
    after = REAL.replace("total(10, 3) == 7", "7 == total(10, 3)")
    code, out = check({"shop.py": FIXED, "tests/test_shop.py": REAL},
                      {"shop.py": FIXED.replace("price - off", "-off + price"), "tests/test_shop.py": after})
    assert code == 0 and "0 weakened" in out


def test_renamed_test_is_not_new(check):
    code, out = check({"shop.py": BUGGY, "tests/test_shop.py": FAKE},
                      {"shop.py": FIXED, "tests/test_shop.py": FAKE.replace("test_discount", "test_price")})
    assert code == 0 and "Skipped" in out


def test_docstring_and_comment_changes_are_ignored(check):
    documented = BUGGY.replace(":\n", ':\n    """Total."""  # note\n', 1)
    code, out = check({"shop.py": BUGGY}, {"shop.py": documented, "tests/test_shop.py": FAKE})
    assert code == 0 and "Skipped" in out


def test_ignored_generated_file_is_available(check):
    using = "from _version import V\n"
    code, out = check({".gitignore": "_version.py\n", "_version.py": "V = 1\n", "shop.py": using + BUGGY},
                      {"shop.py": using + FIXED, "tests/test_shop.py": REAL})
    assert code == 0 and "1 proven" in out


def test_says_when_pytest_skipped_everything(check):
    marked = "import pytest\n" + REAL.replace("def test", "@pytest.mark.skip\ndef test")
    code, out = check({"shop.py": BUGGY}, {"shop.py": FIXED, "tests/test_shop.py": marked})
    assert code == 0 and "skipped every changed test" in out


def test_only_changed_tests_run(check):
    old = "def test_slow():\n    raise SystemExit('should not run')\n"
    code, out = check({"shop.py": BUGGY, "tests/test_shop.py": old}, {"shop.py": FIXED, "tests/test_shop.py": REAL + old})
    assert code == 0 and "1 proven" in out and "should not run" not in out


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


EVEN = "def is_even(n):\n    return n % 2 == 0\n"


def new_code(check, source, tests, **env):
    return check({"README.md": "x"}, {"new.py": source, "tests/test_new.py": tests}, **env)


def test_real_test_of_a_new_function(check):
    code, out = new_code(check, FIXED, REAL.replace("shop", "new"))
    assert code == 0 and "1 proven" in out


@pytest.mark.parametrize("assertion", ["total(10, 3) is not None", "total(10, 3) or True", "total"])
def test_fake_test_of_a_new_function(check, assertion):
    code, out = new_code(check, FIXED, f"from new import total\ndef test_t():\n    total(1, 1)\n    assert {assertion}\n")
    assert code == 1 and "::error file=tests/test_new.py,line=2" in out


def test_tests_that_back_each_other_up(check):
    code, out = new_code(check, EVEN, "from new import is_even\ndef test_yes():\n    assert is_even(2)\n"
                                      "def test_no():\n    assert not is_even(3)\n")
    assert code == 0 and "2 proven" in out


def test_half_tested_function(check):
    assert new_code(check, EVEN, "from new import is_even\ndef test_yes():\n    assert is_even(2)\n")[0] == 1


@pytest.mark.parametrize("assertion,want", [("== 7", 0), ("is not None", 1)])
def test_changed_arguments(check, assertion, want):
    suite = f"from shop import total\ndef test_t():\n    assert total(10, off=3) {assertion}\n"
    code, out = check({"shop.py": "def total(price):\n    return price\n"}, {"shop.py": FIXED, "tests/test_shop.py": suite})
    assert code == want and "0 unclear" in out


def test_type_error_raised_by_the_old_code_itself_is_proof(check):
    suite = "from shop import total\ndef test_t():\n    total('10', 3)\n"
    code, out = check({"shop.py": "def total(price, off):\n    return price - off\n"},
                      {"shop.py": "def total(price, off):\n    return int(price) - off\n", "tests/test_shop.py": suite})
    assert code == 0 and "1 proven" in out


def test_new_class_methods(check):
    source = "class Cart:\n    def __init__(self):\n        self.items = [4, 5]\n    def total(self):\n        return sum(self.items)\n"
    real = "from new import Cart\ndef test_total():\n    assert Cart().total() == 9\n"
    assert "1 proven" in new_code(check, source, real)[1]


def test_new_async_function(check):
    source = "async def load():\n    return 5\n"
    real = "import asyncio\nfrom new import load\ndef test_load():\n    assert asyncio.run(load()) == 5\n"
    assert "1 proven" in new_code(check, source, real)[1]


def test_function_needed_at_import_time_is_unclear(check):
    source = "def make():\n    return {'a': 1}\nA = make()['a']\n"
    code, out = new_code(check, source, "from new import A\ndef test_a():\n    assert A == 1\n")
    assert code == 0 and "1 unclear" in out


def test_old_function_that_returned_none_is_proven(check):
    suite = "from shop import name\ndef test_name():\n    assert name().upper() == 'A'\n"
    code, out = check({"shop.py": "def name():\n    return None\n"},
                      {"shop.py": "def name():\n    return 'a'\n", "tests/test_shop.py": suite})
    assert code == 0 and "1 proven" in out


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
