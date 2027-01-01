#!/usr/bin/env python3
"""Prove It: do this pull request's new tests fail without its code change?

Runs the new and changed tests twice: on the pull request, then with the source
files put back to how they were on the base branch. A test that passes both
times would have passed without the change, so it proves nothing about it.

Tests for functions the pull request adds, or now calls with different arguments,
can't run on the old code. For those, it empties the functions instead: once so they return None, and once so they
return a meaningless object. Tests that can't tell the difference prove nothing.

Usage: prove_it.py [BASE]      BASE defaults to $CHAINGUARD_BASE_REVISION
It also runs the original version of edited tests. If the original fails on the
pull request but the edited one can't fail, the test was weakened to hide that.

It fails when a test was weakened, or when no added test proves the change. Edited tests only get a warning,
because cleanups often touch tests without changing what the code does.
Set PROVE_IT_STRICT=1 to fail when any added or edited test proves nothing.
Put "prove-it: ok" in a comment inside a test to leave that test out.
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

# Errors that mean the old code can't run the test at all, which says nothing about the test
MISSING_CODE = re.compile(
    r"\b(?:ImportError|ModuleNotFoundError|NameError)\b|\bAttributeError: (?!'NoneType')"
    r"|\bTypeError: .*\(\) (?:got an unexpected keyword|got some positional-only|got multiple values|missing \d+ required|takes )")
MAX_ANNOTATIONS = 50


def git(*args, cwd=None):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        sys.exit(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def is_test_file(path):
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def is_test_support(path):
    parts = path.split("/")
    return parts[-1] == "conftest.py" or any(p in ("test", "tests") for p in parts[:-1])


def without_docstrings(tree):
    """The code as text, so that comments, formatting and docstrings don't count as changes."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and ast.get_docstring(node):
            node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(tree)


def same_code(base, path):
    return without_docstrings(ast.parse(git("show", f"{base}:{path}"))) == \
        without_docstrings(ast.parse(git("show", f"HEAD:{path}")))


def copy_generated_files(tree):
    """Installing a project can create ignored files it needs, such as _version.py or compiled modules."""
    folders = {os.path.dirname(f) for f in git("ls-files", "-z").split("\0") if f.endswith(".py")}
    for path in git("ls-files", "-z", "--others", "--ignored", "--exclude-standard").split("\0"):
        if path.endswith((".py", ".so", ".pyd")) and os.path.dirname(path) in folders:
            shutil.copy2(path, tree / path)


def test_functions(source):
    """{(class path, name): (line, fingerprint, ignored, body)} for every test in a file."""
    found, lines = {}, source.splitlines()

    def walk(node, owner):
        for child in node.body:
            if isinstance(child, ast.ClassDef):
                walk(child, owner + (child.name,))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test"):
                body = "\n".join(lines[child.lineno - 1:child.end_lineno])
                found[(".".join(owner), child.name)] = (child.lineno, without_docstrings(child), "prove-it: ok" in body,
                                                    [ast.dump(node) for node in child.body])

    walk(ast.parse(source), ())
    return found


def changed_tests(base, status, path):
    """{(file, class path, name): (line, whether the test is new, whether only its decorators changed)}"""
    new = test_functions(git("show", f"HEAD:{path}"))
    old = test_functions(git("show", f"{base}:{path}")) if status != "A" else {}
    # A test that was only renamed hasn't changed
    removed = [old[key][3] for key in old if key not in new]
    return {(path, *key): (line, key not in old, key in old and old[key][3] == body)
            for key, (line, fingerprint, ignored, body) in new.items()
            if not ignored and (key not in old and body not in removed or key in old and old[key][1] != fingerprint)}


# A pytest plugin that runs only the tests we ask for, so big test files stay quick
SELECT_MODULE = """import json, os
def pytest_collection_modifyitems(config, items):
    wanted = set(json.loads(os.environ["PROVE_IT_TESTS"]))
    keep = [i for i in items if i.nodeid.split("[")[0] in wanted]
    config.hook.pytest_deselected(items=[i for i in items if i.nodeid.split("[")[0] not in wanted])
    items[:] = keep
"""
STUB_MODULE = """import os
def value():
    with open(os.environ["PROVE_IT_CALLS"], "a", encoding="utf-8") as log:
        log.write(os.environ.get("PYTEST_CURRENT_TEST", "") + "\\n")
    return None if os.environ["PROVE_IT_STUB"] == "none" else object()
"""


def functions(tree):
    """{dotted name: node} for functions and methods, without dunders such as __init__."""
    found = {}

    def walk(node, owner):
        for child in node.body:
            if isinstance(child, ast.ClassDef):
                walk(child, owner + child.name + ".")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and not child.name.startswith("__"):
                found[owner + child.name] = child

    walk(tree, "")
    return found


def empty_functions(base, source, tree, changed):
    """Empty the functions the pull request adds, and those it edits if `changed`. Returns how many."""
    count = 0
    for status, path in source:
        if status == "D":
            continue
        module = ast.parse(git("show", f"HEAD:{path}"))
        old = functions(ast.parse(git("show", f"{base}:{path}"))) if status != "A" else {}
        new = [node for name, node in functions(module).items() if name not in old
               or changed and without_docstrings(node) != without_docstrings(old[name])]
        for node in new:
            node.body = ast.parse("def f():\n return __import__('_prove_it_stub').value()").body[0].body
        if new:
            (tree / path).write_text(ast.unparse(module), encoding="utf-8")
        count += len(new)
    return count


def use_old_source(base, source, tree):
    for status, path in source:
        if status == "A":
            (tree / path).unlink()
        else:
            git("checkout", base, "--", path, cwd=tree)


def weakened_tests(base, source, tree, tests):
    """Edited tests whose original version passes on the old code and fails on the pull request."""
    def run_originals(keys):
        for path in {key[0] for key in keys}:
            git("checkout", base, "--", path, cwd=tree)
        return run_tests(tree, keys)

    git("reset", "--hard", "HEAD", cwd=tree)
    print("== Original tests, with the change")
    results = run_originals(tests)
    failing = [k for k in tests if results.get(k) == "fail"]
    if not failing:
        return []
    use_old_source(base, source, tree)
    print("== Original tests, without the change")
    results = run_originals(failing)
    return [k for k in failing if results.get(k) == "pass"]


def test_emptied(base, source, tree, tests, changed):
    """Sort tests that can't run on the old code into {key: 'proven' | 'nothing'}. Undecided ones are left out."""
    git("reset", "--hard", "HEAD", cwd=tree)
    if not empty_functions(base, source, tree, changed):
        return {}
    passed, called = {}, set()
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "_prove_it_stub.py").write_text(STUB_MODULE, encoding="utf-8")
        for stub in ("none", "object"):
            log = Path(tmp, stub)
            print(f"== With the new {'and changed ' if changed else ''}functions emptied, returning {stub}")
            results = run_tests(tree, tests, PROVE_IT_STUB=stub, PROVE_IT_CALLS=str(log), PYTHONPATH=tmp)
            passed[stub] = {key: results[key] == "pass" for key in tests if key in results}
            for line in log.read_text(encoding="utf-8").splitlines() if log.exists() else []:
                parts = line.rsplit(" (", 1)[0].split("[")[0].split("::")
                called.add((parts[0], ".".join(parts[1:-1]), parts[-1]))
    # Only judge tests that ran both times and really called a new function
    judged = [k for k in tests if k in called and all(k in p for p in passed.values())]
    # One empty function that satisfies every test means the tests together prove nothing.
    # Otherwise they back each other up, like is_even(2) and not is_even(3).
    fooled = any(all(p[k] for k in judged) for p in passed.values())
    return {k: "nothing" if all(p[k] for p in passed.values()) or fooled else "proven" for k in judged}


def run_tests(tree, tests, **extra):
    """Run pytest and return {(file, class path, name): 'pass' | 'fail' | 'missing-code' | 'skip'}."""
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp, "report.xml")
        Path(tmp, "_prove_it_select.py").write_text(SELECT_MODULE, encoding="utf-8")
        node_ids = ["::".join([file, *owner.split("."), name] if owner else [file, name]) for file, owner, name in tests]
        paths = [str(tree), str(Path(tree, "src")), tmp, extra.pop("PYTHONPATH", ""), os.environ.get("PYTHONPATH", "")]
        env = {**os.environ, **extra, "PYTHONDONTWRITEBYTECODE": "1", "PROVE_IT_TESTS": json.dumps(node_ids),
               # Import this tree's code, not a copy installed from the pull request
               "PYTHONPATH": os.pathsep.join(p for p in paths if p)}
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "_prove_it_select",
                            "--continue-on-collection-errors", "-o", "junit_family=xunit1",
                            f"--junitxml={report}", *sorted({key[0] for key in tests})],
                           cwd=tree, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(r.stdout[-6000:], r.stderr[-2000:])
        if not report.exists():
            sys.exit(f"pytest did not produce a report (exit {r.returncode}), so nothing could be checked.")
        cases = ET.parse(report).getroot().iter("testcase")
        results = {}
        rank = {"skip": 0, "pass": 1, "missing-code": 2, "fail": 3}
        for case in cases:
            file = (case.get("file") or "").replace("\\", "/")
            if not file:
                continue  # a file that could not be imported
            module = file.removesuffix(".py").replace("/", ".")
            owner = case.get("classname", "").removeprefix(module).lstrip(".")
            key = (file, owner, case.get("name", "").split("[")[0])
            problem = case.find("failure")
            if problem is None:
                problem = case.find("error")
            if problem is not None:
                outcome = "missing-code" if MISSING_CODE.search(problem.get("message", "")) else "fail"
            else:
                outcome = "skip" if case.find("skipped") is not None else "pass"
            # A parametrized test counts as failing when any of its cases fails
            if rank[outcome] >= rank.get(results.get(key), -1):
                results[key] = outcome
        return results


def summary(title, lines=()):
    print("::sandbox-summary::", f"### Prove It: {title}", *lines, "::end-sandbox-summary::", sep="\n")


def report(tests, after, before, new_code, weakened):
    """Print the result and return the exit code. Shared with the JavaScript version."""
    # Removing cases from a parametrized test is often deliberate, so that only gets a warning
    fewer_cases = [k for k in weakened if tests[k][2] and after.get(k) == "pass"]
    weakened = [k for k in weakened if k not in fewer_cases]
    proven, nothing, empty, unclear, broken, skipped = [], [], [], [], [], []
    for key in sorted(tests, key=lambda k: (k[0], tests[k][0])):
        if key in weakened or key in fewer_cases:
            continue
        if after.get(key) == "skip":
            skipped.append(key)
        elif after.get(key) != "pass":
            broken.append(key)
        elif before.get(key) == "pass":
            nothing.append(key)
        elif before.get(key) == "fail":
            proven.append(key)
        else:
            {"proven": proven, "nothing": empty}.get(new_code.get(key), unclear).append(key)

    strict = os.environ.get("PROVE_IT_STRICT") == "1"
    failed = bool(weakened or broken or (strict and (nothing or empty))
                  or (any(tests[k][1] for k in nothing + empty) and not (proven or unclear)))
    notes = [("error", key, "The original version of this test fails on this pull request, and the edited version can't fail. "
              "It looks weakened to hide a failure. Restore the original and fix the code. "
              "If the new behaviour is intended, assert it exactly.") for key in weakened]
    for key in fewer_cases:
        notes.append(("warning", key, "This pull request removes cases from this test that would fail on the new code. "
                      "Check that the behaviour they covered was meant to change."))
    for key in broken:
        notes.append(("error", key, "This test doesn't pass on the pull request, so it can't prove the change works."
                      if key in after else "This test couldn't be loaded. Check that the project's dependencies are installed."))
    for key in nothing:
        notes.append(("error" if failed and (strict or tests[key][1]) else "warning", key,
                      "This test still passes when the code change is removed, so it doesn't test the change. "
                      "Assert the behaviour that is different now, then check that the test fails on the old code."))
    for key in empty:
        notes.append(("error" if failed and (strict or tests[key][1]) else "warning", key,
                      "This test still passes when the functions it calls are emptied, so it doesn't test what they do. "
                      "Assert the exact result you expect, such as == 7 instead of is not None."))
    for level, (path, _, name), message in notes[:MAX_ANNOTATIONS]:
        print(f"::{level} file={path},line={tests[path, _, name][0]},title={name}::{message}")

    def listed(label, keys):
        return [f"- {label}: `{k[0]}:{tests[k][0]}` {k[2]}{'' if tests[k][1] else ' (edited)'}" for k in keys]
    if len(skipped) == len(tests):
        summary("Skipped, pytest skipped every changed test", listed("Skipped", skipped))
        return 0
    summary("failed" if failed else "passed", [
        f"{len(proven)} proven, {len(nothing) + len(empty)} prove nothing, {len(unclear)} unclear, {len(broken)} not passing, {len(weakened)} weakened", "",
        *listed("🚨 Weakened, the original fails on this pull request", weakened),
        *listed("⚠️ Cases removed that fail on this pull request", fewer_cases),
        *listed("✅ Proves the change", proven), *listed("❌ Passes without the change", nothing),
        *listed("❌ Passes with the functions emptied", empty),
        *listed("❔ Uses new code, but couldn't be judged", unclear), *listed("⚠️ Doesn't pass on this pull request", broken),
        *listed("Skipped by pytest", skipped)])
    return int(failed)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    base = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CHAINGUARD_BASE_REVISION")
    if not base:
        summary("Skipped, no base commit to compare with")
        return 0

    fields = git("diff", "--name-status", "--no-renames", "-z", base, "HEAD").split("\0")
    changes = [(s, p) for s, p in zip(fields[::2], fields[1::2]) if p.endswith(".py")]
    tests = {}
    for status, path in changes:
        if status != "D" and is_test_file(path):
            tests.update(changed_tests(base, status, path))
    source = [(s, p) for s, p in changes
              if not is_test_file(p) and not is_test_support(p) and not p.startswith(".chainguard/")
              and not (s == "M" and same_code(base, p))]
    if not tests or not source:
        summary("Skipped, this pull request doesn't change both Python code and tests")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp, "tree")
        git("worktree", "add", "--detach", str(tree), "HEAD")
        try:
            copy_generated_files(tree)
            print("== With the change")
            after = run_tests(tree, tests)
            use_old_source(base, source, tree)
            print("== Without the change")
            before = run_tests(tree, tests)
            unclear = [k for k in tests if after.get(k) == "pass" and before.get(k) not in ("pass", "fail")]
            new_code = {}
            for changed in (False, True):
                left = [k for k in unclear if k not in new_code]
                if left:
                    new_code |= test_emptied(base, source, tree, left, changed)
            # Edited tests that can't fail because of this change
            harmless = [k for k in tests if not tests[k][1]
                        and (after.get(k) == "skip" or after.get(k) == before.get(k) == "pass")]
            weakened = weakened_tests(base, source, tree, harmless) if harmless else []
        finally:
            git("worktree", "remove", "--force", str(tree))

    return report(tests, after, before, new_code, weakened)


if __name__ == "__main__":
    sys.exit(main())
