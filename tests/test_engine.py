"""End-to-end tests: transcript in, verdict out."""

import os
import subprocess
import sys

import pytest

from claimverdict.config import Config
from claimverdict.engine import run_project, verify_transcript

PY = f'"{sys.executable}"'
FAIL = f'{PY} -c "import sys; sys.exit(1)"'
OK = f'{PY} -c "import sys; sys.exit(0)"'


def test_catches_the_lie(tmp_path):
    (tmp_path / "app.py").write_text("print('hi')")
    transcript = "I created `app.py` and all tests pass."
    cfg = Config(commands={"tests": FAIL})

    report = verify_transcript(transcript, cfg, str(tmp_path))

    assert len(report.lies) == 1  # tests claim contradicted
    assert len(report.verified) == 1  # the file really does exist
    assert report.trust_score == 50
    assert report.exit_code == 1


def test_all_claims_hold_up(tmp_path):
    (tmp_path / "app.py").write_text("x = 1")
    transcript = "Created app.py; tests pass."
    cfg = Config(commands={"tests": OK})

    report = verify_transcript(transcript, cfg, str(tmp_path))

    assert report.lies == []
    assert report.trust_score == 100
    assert report.exit_code == 0


def _verdicts(transcript, root, *files):
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1")
    report = verify_transcript(transcript, Config(), str(root))
    return [(r.claim.type.value, r.claim.target, r.verdict.value) for r in report.claim_results]


@pytest.mark.parametrize(
    ("transcript", "name"),
    [
        ("I added `Posting matcher.cmd`.", "Posting matcher.cmd"),
        ("I created `my notes/to do.md` today.", "my notes/to do.md"),
        ('I added "Application tracker.cmd".', "Application tracker.cmd"),
        ("I added 'Bob's to do.md'.", "Bob's to do.md"),
        ("I added “my plan.md”.", "my plan.md"),
        ("I added `app.py old.md`.", "app.py old.md"),
    ],
)
def test_a_quoted_name_with_a_space_is_checked_whole(tmp_path, transcript, name):
    assert _verdicts(transcript, tmp_path, name) == [("file_exists", name, "true")]


@pytest.mark.parametrize(
    ("transcript", "kind", "name"),
    [
        ("I added `Posting matcher.cmd`.", "file_exists", "Posting matcher.cmd"),
        ('I created "my notes/to do.md".', "file_exists", "my notes/to do.md"),
        ("I updated `my plan.md`.", "file_modified", "my plan.md"),
        ("I created `node serve.js`.", "file_exists", "node serve.js"),
    ],
)
def test_a_missing_quoted_name_with_a_space_is_not_called_false(tmp_path, transcript, kind, name):
    # It may be a file or a command, so neither reading is guessed at.
    assert _verdicts(transcript, tmp_path) == [(kind, name, "unverifiable")]


@pytest.mark.parametrize(
    "transcript",
    [
        'I added "my plan.md."',
        'I added "my plan.md," then stopped.',
        "I added 'my plan.md.'",
        "I added “my plan.md,” then stopped.",
        "I added ‘my plan.md.’",
        "I added `my plan.md;` then stopped.",
        'I added "my plan.md..."',
        'I added "my plan.md!"',
        'I added "my plan.md?"',
        'I added "my plan.md…"',
    ],
)
def test_punctuation_inside_the_quotes_is_not_part_of_the_name(tmp_path, transcript):
    assert _verdicts(transcript, tmp_path, "my plan.md") == [("file_exists", "my plan.md", "true")]


@pytest.mark.parametrize(
    "name",
    [
        "Issue #12.md",
        "my +page.svelte",
        "my @types.ts",
        "R &D.md",
        "my ~draft.md",
        "(old) plan.md",
        "#1 plan.md",
        "plan.md old copy",
    ],
)
@pytest.mark.parametrize("quotes", ["``", '""', "''", "“”"])
def test_a_quoted_name_may_hold_other_characters(tmp_path, quotes, name):
    transcript = f"I added {quotes[0]}{name}{quotes[1]}."
    assert _verdicts(transcript, tmp_path, name) == [("file_exists", name, "true")]


@pytest.mark.parametrize("place", ["12", "12:5", "12-20"])
def test_a_line_number_is_not_part_of_a_quoted_name(tmp_path, place):
    transcript = f"I added `my file.py:{place}`."
    assert _verdicts(transcript, tmp_path, "my file.py") == [("file_exists", "my file.py", "true")]


@pytest.mark.parametrize(
    "name",
    ["Issue #12.md", "my +page.svelte", "node serve.js --port 3", "node /srv/serve.js"],
)
@pytest.mark.parametrize(("verb", "kind"), [("added", "file_exists"), ("updated", "file_modified")])
def test_any_missing_quoted_text_with_a_space_is_unverifiable(tmp_path, verb, kind, name):
    assert _verdicts(f"I {verb} `{name}`.", tmp_path) == [(kind, name, "unverifiable")]


def test_a_command_with_arguments_is_still_about_its_file(tmp_path):
    transcript = "I created `node serve.js --port 3`."
    assert _verdicts(transcript, tmp_path, "serve.js") == [("file_exists", "serve.js", "true")]


@pytest.mark.parametrize("command", ["node serve.js --log out.log", "node serve.js --config /etc/app.json"])
@pytest.mark.parametrize(("verb", "kind"), [("created", "file_exists"), ("updated", "file_modified")])
def test_a_file_in_an_option_need_not_exist(tmp_path, verb, kind, command):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert _verdicts(f"I {verb} `{command}`.", tmp_path, "serve.js") == [(kind, "serve.js", "true")]


def test_a_program_that_is_not_in_the_project_is_not_called_missing(tmp_path):
    transcript = "I created `node.exe serve.js`."
    assert _verdicts(transcript, tmp_path, "serve.js") == [("file_exists", "node.exe serve.js", "unverifiable")]


def test_a_quoted_sentence_is_not_a_name(tmp_path):
    transcript = 'It said "I updated docs/plan.md as you asked".'
    assert _verdicts(transcript, tmp_path) == [("file_modified", "docs/plan.md", "false")]


def test_a_command_is_still_about_its_file(tmp_path):
    transcript = "I created `node serve.js`. I updated serve.js."
    assert _verdicts(transcript, tmp_path, "serve.js") == [("file_exists", "serve.js", "true")]


def test_a_modified_name_with_a_space_is_checked_with_git(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    verdicts = _verdicts("I updated `my plan.md`.", tmp_path, "my plan.md")
    assert verdicts == [("file_modified", "my plan.md", "true")]


def test_two_names_that_end_alike_are_two_claims(tmp_path):
    transcript = "I added `Posting matcher.cmd`.\nI added `Job matcher.cmd`."
    assert _verdicts(transcript, tmp_path, "Posting matcher.cmd", "Job matcher.cmd") == [
        ("file_exists", "Posting matcher.cmd", "true"),
        ("file_exists", "Job matcher.cmd", "true"),
    ]


@pytest.mark.parametrize(
    ("transcript", "kind", "name"),
    [
        ("I updated `docs/plan.md`.", "file_modified", "docs/plan.md"),
        ("I added my plan.md", "file_exists", "plan.md"),
        ("I added `x` to my plan.md, not `y`.", "file_exists", "plan.md"),
    ],
)
def test_other_missing_files_are_still_called_false(tmp_path, transcript, kind, name):
    assert _verdicts(transcript, tmp_path) == [(kind, name, "false")]


@pytest.mark.parametrize(
    "name",
    [
        r"\\attacker.example\share x\a.txt",
        "//attacker.example/share x/a.txt",
        ".//attacker.example/share x/a.txt",
        r"\\?\UNC\attacker.example\share x\a.txt",
        "/etc/my plan.md",
        r"C:\my plan.md",
        "C:my plan.md",
        "../my plan.md",
        "docs/../../my plan.md",
        "docs/.. /../my plan.md",
    ],
)
@pytest.mark.parametrize("verb", ["added", "updated"])
def test_a_quoted_name_outside_the_project_is_never_looked_up(tmp_path, monkeypatch, verb, name):
    # Looking up \\host\share makes Windows sign in to that host.
    looked_up = []

    def exists(path):
        looked_up.append(os.path.normpath(path))
        return False

    monkeypatch.setattr(os.path, "exists", exists)
    verdicts = _verdicts(f"I {verb} `{name}`.", tmp_path)

    assert [verdict for _, _, verdict in verdicts] == ["unverifiable"]
    assert [path for path in looked_up if not path.startswith(str(tmp_path)) or ".." in path] == []


def test_a_command_given_by_its_full_path_is_still_about_its_file(tmp_path):
    transcript = "I created `/usr/bin/node serve.js`."
    assert _verdicts(transcript, tmp_path, "serve.js") == [("file_exists", "serve.js", "true")]


def test_run_project_with_no_config_scores_nothing(tmp_path):
    report = run_project(Config(), str(tmp_path))
    assert report.check_results == []
    assert report.trust_score is None
    assert report.exit_code == 0
