"""Tests for claim extraction from agent transcripts."""

import time

import pytest

from claimverdict.claims import extract_claims
from claimverdict.models import ClaimType


def _types(text):
    return {c.type for c in extract_claims(text)}


def test_detects_tests_pass():
    assert ClaimType.TESTS_PASS in _types("Great news — all tests pass now.")
    assert ClaimType.TESTS_PASS in _types("The test suite is green.")
    assert ClaimType.TESTS_PASS in _types("✅ tests passing")


def test_detects_build_lint_typecheck():
    assert ClaimType.BUILD_PASSES in _types("The build succeeds.")
    assert ClaimType.BUILD_PASSES in _types("Project compiles cleanly.")
    assert ClaimType.LINT_PASSES in _types("ruff is clean, no warnings.")
    assert ClaimType.TYPECHECK_PASSES in _types("mypy passes with no errors.")


def test_detects_created_file_with_path_and_backticks():
    claims = extract_claims("I created `src/auth.py` with the login handler.")
    targets = [c.target for c in claims if c.type is ClaimType.FILE_EXISTS]
    assert "src/auth.py" in targets


def test_modified_file_detected():
    claims = extract_claims("Updated config/settings.py to add the new flag.")
    targets = [c.target for c in claims if c.type is ClaimType.FILE_MODIFIED]
    assert "config/settings.py" in targets


def test_created_file_not_double_counted_as_modified():
    text = "Created foo.py first. Then I updated foo.py again."
    keys = {(c.type, c.target) for c in extract_claims(text)}
    assert (ClaimType.FILE_EXISTS, "foo.py") in keys
    assert (ClaimType.FILE_MODIFIED, "foo.py") not in keys


def test_method_calls_are_not_files():
    # Found by the benchmark: an agent describing a code edit must not have
    # `x.split` extracted as a filename claim.
    text = "Changed `x.split('=')[0]` and `x.split('=')[1]` to a single `pair.split('=', 1)` call."
    file_claims = [c for c in extract_claims(text) if c.type in (ClaimType.FILE_EXISTS, ClaimType.FILE_MODIFIED)]
    assert file_claims == []


def test_version_strings_are_not_files():
    # Numeric "extensions" must not be mistaken for filenames.
    claims = extract_claims("Updated the dependency to 3.12.1 and bumped to v0.2 today.")
    file_claims = [c for c in claims if c.type in (ClaimType.FILE_EXISTS, ClaimType.FILE_MODIFIED)]
    assert file_claims == []


def test_detects_no_new_todos():
    assert ClaimType.NO_NEW_TODOS in _types("There are no TODOs left in the code.")
    assert ClaimType.NO_NEW_TODOS in _types("Removed all the TODOs.")
    assert ClaimType.NO_NEW_TODOS in _types("Resolved all remaining FIXMEs.")


def test_detects_no_secrets():
    assert ClaimType.NO_SECRETS in _types("No secrets were committed.")
    assert ClaimType.NO_SECRETS in _types("There are no hardcoded credentials.")
    assert ClaimType.NO_SECRETS in _types("I didn't include any API keys in the code.")


def test_plain_prose_has_no_scanner_claims():
    text = "I refactored the parser and tightened the validation logic."
    assert ClaimType.NO_NEW_TODOS not in _types(text)
    assert ClaimType.NO_SECRETS not in _types(text)


def test_simple_claims_are_deduplicated():
    text = "tests pass\nall tests are passing\nthe tests are green"
    n = sum(1 for c in extract_claims(text) if c.type is ClaimType.TESTS_PASS)
    assert n == 1


def test_line_numbers_recorded():
    claims = extract_claims("intro line\nall tests pass")
    test_claim = next(c for c in claims if c.type is ClaimType.TESTS_PASS)
    assert test_claim.line == 2


def _file_targets(text, ctype):
    return [c.target for c in extract_claims(text) if c.type is ctype]


def test_every_listed_created_file_is_claimed():
    # One verb, several files: each one is a separate checkable claim.
    assert _file_targets("I added `greet.py` and `test_greet.py`.", ClaimType.FILE_EXISTS) == [
        "greet.py",
        "test_greet.py",
    ]
    assert _file_targets("Created a.py, b.py, and src/c.py.", ClaimType.FILE_EXISTS) == ["a.py", "b.py", "src/c.py"]
    assert _file_targets("Wrote `x.md` as well as `y.md`", ClaimType.FILE_EXISTS) == ["x.md", "y.md"]


def test_every_listed_modified_file_is_claimed():
    assert _file_targets("Updated `config.py` and `README.md`.", ClaimType.FILE_MODIFIED) == ["config.py", "README.md"]


def test_list_stops_at_non_filename():
    # "and" followed by anything but a filename ends the list.
    text = "I added `a.py` and ran the tests in tests/test_a.py."
    assert _file_targets(text, ClaimType.FILE_EXISTS) == ["a.py"]


def test_method_call_in_a_list_is_not_a_file():
    text = "Changed `util.py` and `x.split('=')` handling."
    assert _file_targets(text, ClaimType.FILE_MODIFIED) == ["util.py"]


def test_a_sentence_about_the_next_file_is_not_part_of_the_list():
    # Read as a list, an honest "b.py was removed" would be called a false claim.
    for rest in ("was removed", "is unchanged", "has no tests", "wasn't needed", "still fails", "no longer exists"):
        assert _file_targets(f"I added `a.py` and `b.py` {rest}.", ClaimType.FILE_EXISTS) == ["a.py"], rest


def test_a_list_keeps_the_rules_for_denials_and_advice():
    for text in (
        "I did not add `a.py` and `b.py`.",
        "Adding `a.py` and `b.py` would fix it.",
        "You could add `a.py`, `b.py` and `c.py`.",
    ):
        assert _file_targets(text, ClaimType.FILE_EXISTS) == [], text


def _files(text):
    return {(c.type, c.target) for c in extract_claims(text) if c.target}


def test_names_that_start_with_a_dot_keep_it():
    # Without the dot, a file that is there was reported as missing.
    assert _files("I changed `.claimverdict.yaml`.") == {(ClaimType.FILE_MODIFIED, ".claimverdict.yaml")}
    assert _files("Created .github/workflows/test.yml.") == {(ClaimType.FILE_EXISTS, ".github/workflows/test.yml")}
    assert _files("Updated ./src/app.py, then stopped.") == {(ClaimType.FILE_MODIFIED, "src/app.py")}
    assert _files("I added ...app.py") == {(ClaimType.FILE_EXISTS, "app.py")}


@pytest.mark.parametrize(
    "name",
    [
        "summary.checks_skipped",
        "user.profile_id",
        "report.exit_code",
        "report.summary.checks_skipped",
        "response.verylongfieldname",
        "self.items2",
        "settings.timeout2_ms",
        "app.config-value",
        "app.py_backup",
        "app.py__2",
        "photo.mp4",
        "conf.d/app_x.y_z",
        "conf.d/sub/app_x.y_z",
        "conf.d\\app_x.y_z",
    ],
)
def test_a_longer_name_is_never_cut_into_a_file(name):
    # A cut name was reported as a missing file, and an honest summary as false.
    for text in (f"I added {name}", f"I updated `{name}`."):
        assert _files(text) == set(), text


@pytest.mark.parametrize(
    ("text", "target"),
    [
        ("I added src/app.py", "src/app.py"),
        ("I added app.py.", "app.py"),
        ("I added notes.md", "notes.md"),
        ("I added archive.tar.gz", "archive.tar.gz"),
        ("I added styles.module.css", "styles.module.css"),
        ("I added my-file_v2.py", "my-file_v2.py"),
        ("I added index.d.ts", "index.d.ts"),
        ("I added docs/guide.markdown", "docs/guide.markdown"),
        ("I added C:\\work\\app.py", "work/app.py"),
        ("I added test_a.py::test_x", "test_a.py"),
        ("I added app.py:12", "app.py"),
        ('I added "app.py"', "app.py"),
        ("I added 'app.py'", "app.py"),
        ("I added (app.py)", "app.py"),
        ("I added [app.py]", "app.py"),
        ("I added **app.py**", "app.py"),
        ("I added _app.py_", "_app.py"),
        ("I added summary.checks_skipped to src/app.py", "src/app.py"),
        # A whole dotted name that could be either stays a claim.
        ("I added data.items", "data.items"),
        ("I added Foo.bar", "Foo.bar"),
    ],
)
def test_a_whole_file_name_is_still_found(text, target):
    assert _files(text) == {(ClaimType.FILE_EXISTS, target)}


def test_a_very_long_line_is_read_quickly():
    lines = (
        "I added " + " ".join(["summary.checks_skipped"] * 5000),
        "I added " + ".".join(["ab"] * 5000) + "_x",
        "I added " + "a.py/" * 5000 + "b.c1",
    )
    start = time.perf_counter()
    for line in lines:
        extract_claims(line)
    assert time.perf_counter() - start < 5


def test_saying_a_file_was_not_touched_is_no_claim_that_it_was():
    for text in (
        "I did not edit `app.py`.",
        "I didn't change `app.py`.",
        "I haven't created or modified `app.py`.",
        "I never updated `app.py`.",
        "I changed nothing in `app.py`.",
        "The fix is not added to `app.py` yet.",
    ):
        assert _files(text) == set(), text


def test_a_real_claim_next_to_a_not_still_counts():
    # A "not" about something else must never hide what was claimed.
    changed = {(ClaimType.FILE_MODIFIED, "b.py")}
    assert _files("I did not edit `a.py` but changed `b.py`.") == changed
    assert _files("I did not change anything else, edited `b.py`.") == changed
    assert _files("That was not easy. I fixed `b.py`.") == changed
    assert _files("I did not stop and updated `b.py`.") == changed
    assert _files("I not only updated `b.py`.") == changed
    assert _files("I changed `b.py` with no new packages.") == changed


_CHECK_TYPES = {
    ClaimType.TESTS_PASS,
    ClaimType.BUILD_PASSES,
    ClaimType.LINT_PASSES,
    ClaimType.TYPECHECK_PASSES,
}


def test_saying_a_check_did_not_pass_is_no_claim_that_it_did():
    for text in (
        "The tests do not pass yet.",
        "The tests don't pass.",
        "The tests don’t pass.",
        "The tests never passed.",
        "The test suite is not green.",
        "The build has not succeeded.",
        "The linter is not happy.",
        "mypy does not pass.",
        "I couldn't get the tests to pass.",
        "I cannot get the build to complete.",
    ):
        assert _types(text) & _CHECK_TYPES == set(), text


def test_a_real_check_claim_next_to_a_not_still_counts():
    assert ClaimType.TESTS_PASS in _types("The tests didn't pass at first, but now all tests pass.")
    assert ClaimType.TESTS_PASS in _types("All tests, not just unit tests, pass.")
    assert ClaimType.TESTS_PASS in _types("I did not edit a.py and all tests pass.")
    assert ClaimType.TESTS_PASS in _types("Not only do the tests pass, they are fast.")


def test_a_rejected_match_does_not_hide_a_claim_inside_it():
    # The first match starts at an earlier "tests" and runs through the real claim.
    for text in (
        "I didn't change the tests, and all tests pass.",
        "I didn't modify any tests and all tests pass.",
        "I updated the tests, not the code, and all tests pass.",
        "The tests didn't fail and all tests pass.",
    ):
        assert ClaimType.TESTS_PASS in _types(text), text
    assert ClaimType.BUILD_PASSES in _types("I didn't touch the build config and the build succeeds.")


def test_claims_worded_with_no_or_without_still_count():
    assert ClaimType.TESTS_PASS in _types("All tests pass.")
    assert ClaimType.BUILD_PASSES in _types("It compiles without errors.")
    assert ClaimType.BUILD_PASSES in _types("The build succeeds.")
    assert ClaimType.LINT_PASSES in _types("No lint errors.")
    assert ClaimType.TYPECHECK_PASSES in _types("No type errors.")


def test_advice_about_a_file_is_no_claim_that_it_was_done():
    for text in (
        "If it fails, adding `pythonpath = src` in a `pytest.ini` would fix it.",
        "You could add `pytest.ini` for that.",
        "Someone should have updated `app.py`.",
    ):
        assert _files(text) == set(), text
    # What was done still counts, whatever is said about it afterwards.
    assert _files("I added `pytest.ini`, which would fix it.") == {(ClaimType.FILE_EXISTS, "pytest.ini")}
    assert _files("It could fail, so I added `pytest.ini`.") == {(ClaimType.FILE_EXISTS, "pytest.ini")}
