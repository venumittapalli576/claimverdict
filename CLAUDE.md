# ClaimVerdict

CLI and GitHub Action that checks whether an AI agent's claims about its work are true.

## Commands
Windows paths shown; on Linux or macOS use `.venv/bin/`. CI runs the same three checks on Python 3.10 to 3.13.

- Install (ask first): `python -m venv .venv`, then `.venv\Scripts\pip install -e ".[dev]"`
- Lint: `.venv\Scripts\ruff check .` (healthy: "All checks passed!")
- Tests: `.venv\Scripts\pytest` (healthy: all passed, a few seconds)
- One file: `.venv\Scripts\pytest tests/test_claims.py`
- **Full check before finishing:** `.venv\Scripts\claimverdict run` with `.venv\Scripts` on PATH, because it
  calls `pytest` and `ruff` by name. It runs tests, lint and the secret scan. Healthy: exit code 0 and
  "Verified".

`pytest -q` prints only dots, since the config already passes `-q`. Use plain `pytest` to see the count.

## The rule that matters most
Never guess. A verifier returns true or false only when it can prove it; anything ambiguous is
`unverifiable`. Don't widen a claim pattern to raise a score. A wrong "false" is as harmful as a wrong
"true".

## Working here
- Every new claim type or verifier needs tests for the true, false and unverifiable cases.
- Bug fixes start with a failing test. Don't weaken `.claimverdict.yaml`, a scanner or a test to get a pass:
  this project exists to catch exactly that.
- A leaked credential must never exit 0. Keep that behaviour covered by a test.

## Gotchas
- `.claimverdict.yaml` turns off `no_new_todos` for this repo only, because the scanner's own patterns and
  fixtures contain those markers. It isn't a default to copy.
- `examples/demo_project` is excluded from lint on purpose. Don't "fix" it.
- The version is in both `pyproject.toml` and `src/claimverdict/__init__.py`. Change them together, with a
  `CHANGELOG.md` entry.
- `benchmark/run_benchmark.py` launches real AI agents and uses paid quota. Don't run it without asking.

## Releasing
Don't push, tag or release without explicit approval. Pushing a `vX.Y.Z` tag publishes that version on
PyPI through `.github/workflows/publish.yml`, and a published version can never be replaced. Other
people's workflows can use the `v0` tag, so moving it changes their CI.
