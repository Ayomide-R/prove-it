# Prove It

A [Chainguard Check](https://www.chainguard.dev/docs/chainguard/checks) that catches tests which prove nothing.

Coding agents often fix a bug and add a test that would have passed without the fix. The pull request looks tested, but it isn't. Prove It runs the new and changed tests twice: once on the pull request, and once with the old code put back. A test that passes both times doesn't test the change.

Tests for brand-new functions, or ones now called with different arguments, can't run on the old code, so Prove It empties those functions instead. If the tests still pass when the functions do nothing useful, they prove nothing.

```python
def test_discount():
    assert total(10, 3) is not None   # passes with or without the fix
```

```
::error file=tests/test_shop.py,line=2,title=test_discount::This test still passes when the code change is removed
```

It also catches tests that were weakened. If the original version of an edited test fails on the pull request, but the edited version can't fail, the pull request broke something and the test was changed to hide it. If the edited test is as strict as before, for example with a different input or fewer cases, you only get a warning, because that is often deliberate.

## Add it to your project

It works with:

- **Python** tested with pytest (`prove-it.yaml`)
- **JavaScript and TypeScript** tested with Jest or Vitest (`prove-it-js.yaml`)

Copy the `.chainguard` folder into your repo:

```bash
cp -r .chainguard /path/to/your/repo/
```

If your repo already has a single `.chainguard/ci.yaml` file, copy `.chainguard/prove-it/` as it is and put the files from `ci/` straight into `.chainguard/`. You can delete the file for a language you don't use. Each one skips pull requests that don't change both code and tests in its language.

## What to change

- **Dependencies:** the Check installs your package, its `test` or `tests` extra or dependency group, and `requirements.txt`, `requirements-test.txt` and `requirements-dev.txt`, if it finds them. For JavaScript it uses npm, pnpm or Yarn, depending on your lockfile. If your project installs its dependencies another way, edit those lines in the YAML file.
- **Blocking merges:** the Python check fails the pull request, and the JavaScript one starts as advisory. Add or remove `advisory: true` in the YAML file to change that. To stop merges, also make **Chainguard Checks (presubmit)** a required status check on GitHub.
- **Strict mode:** by default it fails when a test was weakened, or when none of the added tests prove the change. It warns about the others, and about edited tests, because cleanups often touch tests without changing what the code does. Set `PROVE_IT_STRICT=1` to fail on any of them.
- **Leaving a test out:** put `prove-it: ok` in a comment inside the test.

## Results

| Result | Meaning |
|---|---|
| Proven | The test fails without the change, or with the functions emptied |
| Proves nothing | The test passes either way |
| Unclear | The test uses new code that Prove It can't empty, such as a constant |
| Weakened | The original test fails on the pull request, and the edited one passes either way or is skipped |
| Not passing | The test doesn't pass on the pull request |

## How well it works

I ran it on past commits from real open-source projects: click, humanize, marshmallow, more-itertools, packaging and PyJWT for Python, and Commander, defu, destr and cookie-es for JavaScript.

| Test | Result |
|---|---|
| Python: tests weakened to hide a bug | 20 of 20 caught |
| Python: fake tests | 35 of 44 caught |
| Python: normal commits that edited tests | 0 false alarms in 21 |
| JavaScript: normal commits | 3 of 24 failed: 1 real problem, 1 caused by my Node version, 1 debatable |

I made the weakened and fake tests by automatically loosening the real tests in those commits. I left out rewritten tests that could still detect the bug, for example because the old code crashed, and I sorted those by hand. All 9 missed fakes come from one commit. Ten of the 24 JavaScript commits were skipped because there was nothing to compare, and I haven't measured the JavaScript catch rate.

## What it can't do yet

- In JavaScript, tests for brand-new functions are reported as unclear.
- In JavaScript monorepos, packages that import each other through `node_modules` may run with the new code both times.
- Tests added along with a refactor pass on the old code, so they look like they prove nothing. Put `prove-it: ok` in those tests.

## Network access

Only what it needs to install your dependencies: `pypi.org` and `files.pythonhosted.org` for Python, and `registry.npmjs.org` for JavaScript.

## Run the tests

```bash
pip install pytest
(cd tests/js && npm ci)   # only for the JavaScript tests
pytest
```

## Licence

MIT
