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

It also catches tests that were weakened. If the original version of an edited test fails on the pull request, but the edited version can't fail, the pull request broke something and the test was changed to hide it. Removing cases from a parametrized test only gets a warning, because that is often deliberate.

## Add it to your project

It works with Python projects tested with pytest. Copy the `.chainguard` folder into your repo:

```bash
cp -r .chainguard /path/to/your/repo/
```

If your repo already has a single `.chainguard/ci.yaml` file, copy `.chainguard/prove-it/` as it is and put `ci/prove-it.yaml` at `.chainguard/prove-it.yaml`.

## What to change

- **Dependencies:** the Check installs your package, its `test` or `tests` extra or dependency group, and `requirements.txt`, `requirements-test.txt` and `requirements-dev.txt`, if it finds them. If your project installs its dependencies another way, edit those lines in `prove-it.yaml`.
- **Blocking merges:** it starts as advisory. Remove `advisory: true` to make it count.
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

It skips pull requests that don't change both Python code and tests.

## Network access

Only `pypi.org` and `files.pythonhosted.org`, to install pytest and your dependencies.

## Run the tests

```bash
pip install pytest
pytest
```

## Licence

MIT
