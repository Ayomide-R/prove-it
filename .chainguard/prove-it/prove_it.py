#!/usr/bin/env python3
"""Prove It: do this pull request's new tests fail without its code change?

Runs the new and changed tests twice: on the pull request, then with the source
files put back to how they were on the base branch. A test that passes both
times would have passed without the change, so it proves nothing about it.

Usage: prove_it.py [BASE]      BASE defaults to $CHAINGUARD_BASE_REVISION
Set PROVE_IT_STRICT=1 to fail when any new test proves nothing.
Put "prove-it: ok" in a comment inside a test to leave that test out.
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

MISSING_CODE = re.compile(r"\b(ImportError|ModuleNotFoundError|AttributeError|NameError)\b")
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


def test_functions(source):
    """{(class path, name): (line, fingerprint, ignored)} for every test in a file."""
    found, lines = {}, source.splitlines()

    def walk(node, owner):
        for child in node.body:
            if isinstance(child, ast.ClassDef):
                walk(child, owner + (child.name,))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test"):
                body = "\n".join(lines[child.lineno - 1:child.end_lineno])
                found[(".".join(owner), child.name)] = (child.lineno, ast.dump(child), "prove-it: ok" in body)

    walk(ast.parse(source), ())
    return found


def changed_tests(base, status, path):
    new = test_functions(git("show", f"HEAD:{path}"))
    old = test_functions(git("show", f"{base}:{path}")) if status != "A" else {}
    return {(path, *key): line for key, (line, body, ignored) in new.items()
            if not ignored and (key not in old or old[key][1] != body)}


def run_tests(tree, files):
    """Run pytest and return {(file, class path, name): 'pass' | 'fail' | 'missing-code' | 'skip'}."""
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp, "report.xml")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
               # Import this tree's code, not a copy installed from the pull request
               "PYTHONPATH": os.pathsep.join([str(tree), str(Path(tree, "src")), os.environ.get("PYTHONPATH", "")])}
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            "--continue-on-collection-errors", "-o", "junit_family=xunit1",
                            f"--junitxml={report}", *files],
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
              if not is_test_file(p) and not is_test_support(p) and not p.startswith(".chainguard/")]
    if not tests or not source:
        summary("Skipped, this pull request doesn't change both Python code and tests")
        return 0

    files = sorted({key[0] for key in tests})
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp, "tree")
        git("worktree", "add", "--detach", str(tree), "HEAD")
        try:
            print("== With the change")
            after = run_tests(tree, files)
            for status, path in source:
                if status == "A":
                    (tree / path).unlink()
                else:
                    git("checkout", base, "--", path, cwd=tree)
            print("== Without the change")
            before = run_tests(tree, files)
        finally:
            git("worktree", "remove", "--force", str(tree))

    proven, nothing, unclear, broken = [], [], [], []
    for key in sorted(tests, key=lambda k: (k[0], tests[k])):
        if after.get(key) == "skip":
            continue
        if after.get(key) != "pass":
            broken.append(key)
        elif before.get(key) == "pass":
            nothing.append(key)
        elif before.get(key) == "fail":
            proven.append(key)
        else:
            unclear.append(key)

    strict = os.environ.get("PROVE_IT_STRICT") == "1"
    failed = bool(broken or (nothing and (strict or not (proven or unclear))))
    notes = []
    for key in broken:
        notes.append(("error", key, "This test doesn't pass on the pull request, so it can't prove the change works."))
    for key in nothing:
        notes.append(("error" if failed else "warning", key,
                      "This test still passes when the code change is removed, so it doesn't test the change. "
                      "Assert the behaviour that is different now, then check that the test fails on the old code."))
    for level, (path, _, name), message in notes[:MAX_ANNOTATIONS]:
        print(f"::{level} file={path},line={tests[path, _, name]},title={name}::{message}")

    def listed(label, keys):
        return [f"- {label}: `{k[0]}:{tests[k]}` {k[2]}" for k in keys]
    summary("failed" if failed else "passed", [
        f"{len(proven)} proven, {len(nothing)} prove nothing, {len(unclear)} unclear, {len(broken)} not passing", "",
        *listed("✅ Fails without the change", proven), *listed("❌ Passes without the change", nothing),
        *listed("❔ Uses code that didn't exist before", unclear), *listed("⚠️ Doesn't pass on this pull request", broken)])
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
