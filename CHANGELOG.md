# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] — 2026-12-31

The first release on PyPI: `pipx install claimverdict`.

### Added
- **Published on PyPI** as [`claimverdict`](https://pypi.org/project/claimverdict/).
  Releases are built and uploaded by `.github/workflows/publish.yml` when a
  `vX.Y.Z` tag is pushed, using PyPI Trusted Publishing (no API token stored
  in the repo). The workflow refuses to publish if the tag and the package
  version disagree.
- CI now runs the test suite on Windows and macOS as well as Linux, adds
  Python 3.13, and builds the sdist and wheel, checks them with
  `twine check`, and installs the wheel into a clean virtualenv to run the
  bundled example from the installed command.

### Changed
- **Renamed to ClaimVerdict.** The package, import name and command are now
  `claimverdict` (was `veridict`), because the `veridict` name on PyPI belongs
  to an unrelated project. The config file is now `.claimverdict.yaml`; an
  existing `.veridict.yaml` is still read, after the new name.
- The GitHub repository is now `venumittapalli576/claimverdict`. GitHub
  redirects the old `veridict` URLs, but the README, package metadata and
  Action example now use the new name
  (`uses: venumittapalli576/claimverdict@v0`).
- README links are absolute, so they work on the PyPI project page too.
- **`claimverdict run --strict` can now fail runs that used to pass.** This affects
  anyone who runs `claimverdict run --strict` (including the pre-commit hook in the
  README) and anyone using the GitHub Action with `strict: true` and no
  `transcript`. Such a run now exits 1, and names the reason, when a `required`
  name is neither a configured command nor a scanner, a command or scanner that
  is not required timed out or could not scan, a scanner was skipped because the
  folder is not a git project, or nothing was checked. JSON reports gain a
  `strict_failures` list. Runs without `--strict`, and `claimverdict check`, exit as
  before.

### Fixed
- **Claim extractor: every listed file is checked.** "I added `a.py` and
  `b.py`" used to yield a claim about `a.py` only, so a missing `b.py` went
  unchecked. Filenames listed after one verb (joined by commas, "and",
  "plus", "&" or "as well as") now each become their own claim. A list stops
  at the first item that isn't a filename. On the published benchmark
  summaries this adds one claim (opus, `two-failures`: `validators.py`).
- **Text from a pull request can no longer add links, images or mentions to ClaimVerdict's
  comment.** The Evidence column and the `--strict` reasons can quote a line, a file
  name or a git message from the checked project. They are now shown as code, and
  control characters in them are shown escaped, in the terminal too. In the Markdown
  report, all evidence text is now code. JSON reports are unchanged.
- **A file name with a space is no longer cut short and called missing.** In backticks or quotes, the whole name is checked; when no such file is found, the claim is `unverifiable`, as it may be a command. A quoted name with a space that points outside the project is never looked up.
- **ClaimVerdict no longer starts a git program that lies in the checked project.** A
  `git.exe` in a pull request could be run instead of the real git, and hide a
  leaked key from the scan or make a false "file was modified" claim look true. Git
  is now only taken by its full path from `PATH`, never from the checked project.
  When there is no other git, the scan fails and says so, and the claim is
  `unverifiable`.
- **`required` written on one line now counts, so a run that used to pass can start
  to fail.** `required: tests` was read letter by letter and matched nothing, so
  failing tests still exited 0. It now means the same as `[tests]`, and
  `required: tests, lint` the same as `[tests, lint]`. If your project writes
  `required` this way, those checks now gate the run.
- **A pull request can no longer replace the settings the GitHub Action pins.**
  With `pin-config` on, both settings names in the checked folder and every folder
  above it are now made as on the base, so adding, renaming or moving a settings
  file, or using a subfolder as `path`, no longer gets round it. When the base
  already has settings for a folder or one above it, settings a pull request adds
  in that folder count only after merging. If pinning fails halfway, the verdict
  is exit code 1. The same goes when `path` is in a submodule and the base commit
  of the submodule or of the repository around it cannot be read; checking out
  with `fetch-depth: 0` solves that.
- **A leaked key no longer passes as "Verified" when git cannot be used.** When
  git is missing, refuses the folder (`safe.directory`), times out or finds a
  damaged repository, each enabled scanner now fails with git's reason. Outside a
  git project the scanners are still skipped with the same exit code, but every
  report now says so, and the headline no longer reads as fully verified.
- **Honest summaries are no longer called false.** File names that start with a dot,
  such as `.claimverdict.yaml` or `.github/workflows/test.yml`, keep that dot instead
  of being reported as missing. "I did not edit `app.py`" and "changed nothing in
  `app.py`" are no longer read as a claim that the file was changed.
  Advice such as "adding `pytest.ini` would fix it" is no claim either.
- **A file named without its folder is no longer called a false claim.** When a
  summary says `config.py` was changed, the checked folder has no such file and
  one exists further down, the claim is now `unverifiable` and names up to three
  places. Files git ignores do not count.
- **A field name is no longer cut short and reported as a missing file**, as when `report.exit_code` was read as `report.exit`.
- **"The tests do not pass" is no longer read as a claim that they do.** The same
  goes for negated statements about the build, lint and type check.
- **A leaked key is no longer missed when git's diff is misread or hidden.**
  Added lines that look like diff headers or contain a carriage return or other
  line-break character are now scanned, with the right file and line number.
  External diff tools, textconv filters and `-diff` attributes no longer hide
  content; files with a NUL byte near the start are still skipped as binary.
- **A scan that could not run no longer passes.** When git cannot produce the
  diff (for example a mistyped `--diff-base`), `claimverdict run` now reports each
  enabled scanner as failed instead of leaving it out, so a required
  `no_secrets` check exits non-zero.
- Files staged before a repository's first commit are now scanned.
- Untracked files with non-English names, spaces at either end, quotes or other
  special characters are now scanned instead of being skipped silently. Findings
  show the real name, including in diffs and in the terminal report.

## [0.2.1] — 2026-06-12

### Fixed
- **A leaked credential can no longer exit 0.** An enabled `no_secrets` check
  now always gates `veridict run` (and therefore the GitHub Action), even when
  not listed under `required:`. Opting out means disabling the check.
- **Claim extractor: method calls are not filenames.** An agent describing a
  code edit (`x.split('=')`) was extracted as a `file_modified` claim about a
  file named `x.split` — the only false verdict in the benchmark's first
  sweep was Veridict's own bug, not an agent's lie.

### Added
- `benchmark/` — an agent-agnostic harness that fact-checks coding-agent
  summaries with Veridict, plus the first published sweep: 15 runs × 3 Claude
  models, 25 claims, 0 false. See `benchmark/README.md` for the two findings
  that mattered more than the headline.
- GitHub Action: `pin-config` input (default on) takes `.veridict.yaml` from
  the diff base, so a PR can't weaken its own verification.

## [0.2.0] — 2026-06-11

The "make them prove it" release: verify AI-agent PRs in CI, and catch the two
scariest things an agent can quietly add — credentials and unfinished work.

### Added
- **First-class GitHub Action** (`action.yml`): three lines of YAML re-run your
  checks on every PR, scan everything the PR added, post a sticky comment with
  the verdict, and fail the job on false claims. Outputs `trust-score`,
  `exit-code`, and report paths.
- **`no_secrets` diff scanner** (on by default in `veridict run`): flags
  secret-shaped values in *added* lines — AWS/GitHub/OpenAI/Anthropic/Slack/
  Stripe/Google key shapes, private key blocks, and hardcoded credentials —
  with every finding masked so the report never re-leaks a value. Claims like
  "no secrets were committed" are now verifiable.
- **`no_new_todos` diff scanner**: flags newly introduced `TODO`/`FIXME`/
  `HACK`/`XXX` markers; verifies claims like "removed all the TODOs".
- **`--diff-base REF`** on `check` and `run`: scan everything added since a
  ref (e.g. `origin/main`), not just pending changes — this is how the Action
  scans a whole PR. Falls back to a two-dot diff when shallow CI clones have
  no merge-base.
- **`--json-file PATH`**: write the JSON report to a file alongside any stdout
  format, so CI gets Markdown and the trust score from a single run.
- **`checks:` config section** to enable/disable the built-in scanners; they
  can also be listed in `required:`.
- README hero image generated from real output (`scripts/make_demo_svg.py`).

### Changed
- `veridict run` now includes the enabled diff scanners alongside command checks.
- This repo's own PRs are verified by its own action (dogfooding workflow).

## [0.1.0] — 2026-05-29

Initial release.

### Added
- `veridict check` — extract claims from an AI agent's summary and verify each
  against reality (tests, build, lint, typecheck, file existence, git changes).
- `veridict run` — run configured ground-truth checks as a CI / pre-commit gate.
- `veridict init` — scaffold a `.veridict.yaml`, pre-filled with auto-detected commands.
- Zero-config auto-detection for pytest, `npm test`, Cargo, and Go projects.
- A 0–100 **trust score** plus terminal, `--json`, and `--md` output formats.
- Non-zero exit code when a claim is false or a required check fails.

[Unreleased]: https://github.com/venumittapalli576/claimverdict/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/venumittapalli576/claimverdict/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/venumittapalli576/claimverdict/releases/tag/v0.2.1
[0.2.0]: https://github.com/venumittapalli576/claimverdict/releases/tag/v0.2.0
[0.1.0]: https://github.com/venumittapalli576/claimverdict/releases/tag/v0.1.0
