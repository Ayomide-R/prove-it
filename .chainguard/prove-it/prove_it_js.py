#!/usr/bin/env python3
"""Prove It for JavaScript and TypeScript projects tested with Jest or Vitest.

Runs the new and edited tests on the pull request and on the old code, and the
original version of edited tests on both. See prove_it.py for how it decides.

Usage: prove_it_js.py [BASE]      BASE defaults to $CHAINGUARD_BASE_REVISION
       prove_it_js.py --needed    exit 0 only if there is something to check
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True
from prove_it import as_strict, git, report, summary, use_old_source  # noqa: E402

CODE = re.compile(r"\.([cm]?[jt]sx?|vue|svelte)$")
TEST = re.compile(r"(\.(test|spec)\.[cm]?[jt]sx?|(^|/)__tests__/.*\.[cm]?[jt]sx?)$")
NOT_SOURCE = re.compile(r"(^|/)(tests?|__tests__|__mocks__|__fixtures__|e2e|cypress|playwright|\.chainguard)/"
                        r"|\.(config|setup|stories)\.[cm]?[jt]sx?$|\.d\.[cm]?ts$")
OTHER_RUNNER = re.compile(r"(^|/)(e2e|cypress|playwright)/")
# Errors that mean the old code can't run the test at all, which says nothing about the test
MISSING_CODE = re.compile(r"is not a (function|constructor)|is not defined|Cannot find module|does not provide an export|No \"\w+\" export")

# The title in test.each(cases)('title', ...) and test.each`table`('title', ...)
EACH_TITLE = re.compile(r"""[)`]\s*\(\s*(['"`])((?:\\.|(?!\1).)*)\1""", re.S)
EXACT = re.compile(r"\.(toBe|toEqual|toStrictEqual|toBeNull|toBeUndefined|toMatch\w*|toContain\w*|toHave\w+|toThrow\w*(?=\([^)])"
                   r"|toBeCloseTo|toReturnWith)\(")


def strictness(text):
    """(exact checks, all checks) in a test, like the Python version."""
    exact = [m for m in EXACT.finditer(text) if not text[:m.start()].endswith(".not")]
    return len(exact), len(re.findall(r"\bexpect(?:\.soft)?\(|\bassert\b", text))


def without_comments(text):
    """Good enough to spot changes to whole comment lines and formatting."""
    lines = [line.strip() for line in re.sub(r"(?ms)^\s*/\*.*?\*/\s*$", "", text).splitlines()]
    return " ".join(line for line in lines if line and not line.startswith("//"))


def link(target, path):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


def find_runner(root, test_file):
    """(folder to run in, runner) for a test file, from the closest package.json that leads to one."""
    fallback = None
    for folder in PurePosixPath(test_file).parents:
        manifest = Path(root, folder, "package.json")
        if not manifest.exists():
            continue
        fallback = fallback or folder
        data = json.loads(manifest.read_text(encoding="utf-8"))
        names = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
        scripts = " ".join(data.get("scripts", {}).values())
        for runner in ("vitest", "jest"):
            if runner in names or re.search(rf"\b{runner}\b", scripts):
                return fallback, runner
    return None


def runner_command(folder, runner):
    script = {"jest": "jest/bin/jest.js", "vitest": "vitest/vitest.mjs"}[runner]
    for parent in [folder, *folder.parents]:
        if (parent / "node_modules" / script).exists():
            return ["node", str(parent / "node_modules" / script)]
    sys.exit(f"{runner} isn't installed. Check that the project's dependencies are installed.")


def run_tests(tree, groups):
    """{file: {test key: (outcome, line, source text, number of cases, text without the cases)}}. Files that can't load have no tests."""
    found = {}
    for (folder, runner), files in groups.items():
        cwd = tree / folder
        files = [f for f in files if (tree / f).exists()]
        if not files:
            continue
        paths = [PurePosixPath(f).relative_to(folder).as_posix() for f in files]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "report.json")
            options = {"jest": ["--json", f"--outputFile={out}", "--testLocationInResults", "--coverage=false", "--runTestsByPath"],
                       "vitest": ["run", "--reporter=json", f"--outputFile={out}", "--includeTaskLocation", "--coverage.enabled=false"]}
            r = subprocess.run([*runner_command(cwd, runner), *options[runner], *paths], cwd=cwd,
                               env={**os.environ, "CI": "true", "NO_COLOR": "1"},
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            print(r.stdout[-1500:] if not out.exists() else "", r.stderr[-4000:])
            if not out.exists():
                sys.exit(f"{runner} did not produce a report (exit {r.returncode}), so nothing could be checked.")
            results = json.loads(out.read_text(encoding="utf-8"))["testResults"]
        root = tree.resolve()
        for result in results:
            file = Path(result["name"]).resolve().relative_to(root).as_posix()
            found[file] = group_cases(result["assertionResults"], (tree / file).read_text(encoding="utf-8"))
    return found


def group_cases(cases, source):
    """Cases made by one it.each or loop share a line, so they count as one test."""
    lines = source.splitlines()
    starts = sorted({(c.get("location") or {}).get("line", 1) for c in cases})
    by_line = {}
    for case in cases:
        by_line.setdefault((case.get("location") or {}).get("line", 1), []).append(case)
    tests = {}
    for line, group in by_line.items():
        following = [s for s in starts if s > line]
        text = without_comments("\n".join(lines[line - 1:following[0] - 1 if following else None]))
        first = lines[line - 1].strip() if line <= len(lines) else ""
        name, body = first if len(group) > 1 else group[0]["title"], text
        # With cases on several lines, the runners report the line that closes the list
        each = EACH_TITLE.search(text) if ".each" in first or first[:1] in ("]", ")", "`") else None
        if each:
            name, body = each[2], text[each.start(2):]
        outcomes = {outcome(c) for c in group}
        worst = next(o for o in ("fail", "missing-code", "pass", "skip") if o in outcomes)
        ignored = any("prove-it: ok" in x for x in lines[line - 1:following[0] - 1 if following else None])
        tests[" > ".join(group[0].get("ancestorTitles", [])), name] = (worst, line, None if ignored else text, len(group), body)
    return tests


def outcome(case):
    if case["status"] == "passed":
        return "pass"
    if case["status"] == "failed":
        return "missing-code" if MISSING_CODE.search("\n".join(case.get("failureMessages") or [])) else "fail"
    return "skip"


def outcomes(found):
    return {(file, *key): test[0] for file, tests in found.items() for key, test in tests.items()}


def pick_changes(base):
    fields = git("diff", "--name-status", "--no-renames", "-z", base, "HEAD").split("\0")
    changes = [(s, p) for s, p in zip(fields[::2], fields[1::2]) if CODE.search(p)]
    tests = [(s, p) for s, p in changes if s != "D" and TEST.search(p) and not OTHER_RUNNER.search(p)]
    source = [(s, p) for s, p in changes if not TEST.search(p) and not NOT_SOURCE.search(p)
              and not (s == "M" and without_comments(git("show", f"{base}:{p}")) == without_comments(git("show", f"HEAD:{p}")))]
    return tests, source


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if a != "--needed"]
    base = args[0] if args else os.environ.get("CHAINGUARD_BASE_REVISION")
    if not base:
        summary("Skipped, no base commit to compare with")
        return 1 if "--needed" in sys.argv else 0
    test_files, source = pick_changes(base)
    if not test_files or not source:
        summary("Skipped, this pull request doesn't change both JavaScript code and tests")
        return 1 if "--needed" in sys.argv else 0
    if "--needed" in sys.argv:
        return 0

    groups, edited_groups = {}, {}
    for status, file in test_files:
        where = find_runner(".", file)
        if where:
            groups.setdefault(where, []).append(file)
            if status != "A":
                edited_groups.setdefault(where, []).append(file)
    if not groups:
        summary("Skipped, the changed tests don't use Jest or Vitest")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        tree, links = Path(tmp, "tree"), []
        git("worktree", "add", "--detach", str(tree), "HEAD")
        try:
            for manifest in git("ls-files", "-z", "--", "package.json", "**/package.json").split("\0"):
                modules = Path(manifest).parent / "node_modules"
                if manifest and modules.is_dir() and not (tree / modules).exists():
                    link(modules.resolve(), tree / modules)
                    links.append(tree / modules)
            print("== With the change")
            new = run_tests(tree, groups)
            use_old_source(base, source, tree)
            print("== Without the change")
            before = outcomes(run_tests(tree, groups))
            old = {}
            if edited_groups:
                for files in edited_groups.values():
                    git("checkout", base, "--", *files, cwd=tree)
                print("== Original tests, without the change")
                old = run_tests(tree, edited_groups)

            tests = {}
            for file, found in new.items():
                originals = old.get(file, {})
                removed = [t[2] for key, t in originals.items() if key not in found]
                for key, (_, line, text, cases, body) in found.items():
                    original = originals.get(key)
                    if text is None or (original and (original[2], original[3]) == (text, cases)) or (not original and text in removed):
                        continue
                    tests[file, *key] = (line, original is None, bool(original) and as_strict(strictness(body), strictness(original[4])))
            after = outcomes(new)
            harmless = [k for k in tests if not tests[k][1] and outcomes(old).get(k) == "pass"
                        and (after[k] == "skip" or after[k] == before.get(k) == "pass")]
            weakened = []
            if harmless:
                git("reset", "--hard", "HEAD", cwd=tree)
                for files in edited_groups.values():
                    git("checkout", base, "--", *files, cwd=tree)
                print("== Original tests, with the change")
                results = outcomes(run_tests(tree, edited_groups))
                weakened = [k for k in harmless if results.get(k) == "fail"]
        finally:
            # Remove the links first, so that cleaning up can't reach the real node_modules
            for path in links:
                os.rmdir(path) if os.name == "nt" else path.unlink()
            git("worktree", "remove", "--force", str(tree))

    for status, file in test_files:  # a new or edited file that can't load would otherwise go unnoticed
        if file in new and not new[file]:
            tests[file, "", "the whole file"] = (1, status == "A", False)
    if not tests:
        summary("Skipped, no test was added or edited")
        return 0
    return report(tests, after, before, {}, weakened)


if __name__ == "__main__":
    sys.exit(main())
