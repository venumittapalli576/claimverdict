# Contributing to ClaimVerdict

Thanks for your interest! ClaimVerdict is small, focused, and easy to hack on.

## Development setup

```bash
git clone https://github.com/venumittapalli576/claimverdict.git
cd claimverdict
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Checks

```bash
ruff check .     # lint
pytest -q        # tests
claimverdict run     # dogfood: ClaimVerdict verifying itself
```

All three run in CI on every PR.

## The one rule: never guess

ClaimVerdict's value is that it does not flatter the agent. When you add a verifier or a
claim pattern, it must only return `true`/`false` when it can **prove** the answer. If
something is ambiguous, return `unverifiable` — that honesty is the whole product.

## Where things live

| File | Responsibility |
| --- | --- |
| [`claims.py`](src/claimverdict/claims.py) | Extract claims from a transcript (add patterns here) |
| [`verifiers.py`](src/claimverdict/verifiers.py) | Establish ground truth (add verifiers here) |
| [`engine.py`](src/claimverdict/engine.py) | Wire claims + verifiers into a report |
| [`report.py`](src/claimverdict/report.py) | Terminal / JSON / Markdown rendering |
| [`models.py`](src/claimverdict/models.py) | Shared dataclasses + the trust-score logic |

## Adding a claim type

1. Add the enum value in `models.py` (`ClaimType`).
2. Add detection pattern(s) in `claims.py`.
3. Add a verifier branch in `verifiers.py` (`verify_claim`).
4. Add tests in `tests/`.

Please include tests with every change — ClaimVerdict, of all projects, should not ship
unverified work.
