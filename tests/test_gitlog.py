from datetime import date
from pathlib import Path

import pytest

from provex.config import default_config, load_config
from provex.errors import InputError
from provex.gitlog import github_remote, read_commits, read_notes, resolve_repo
from tests.conftest import GitRepo

NOV = (date(2026, 11, 1), date(2026, 11, 30))


def test_trailer_detection_end_to_end(repo: GitRepo) -> None:
    ai = repo.commit("Add parser\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
    human = repo.commit("Fix typo")
    rows = read_commits(repo.path, *NOV, default_config())
    by_sha = {r.sha: r for r in rows}
    assert by_sha[ai].ai_assisted is True
    assert by_sha[ai].matched_rule == "trailer:claude"
    assert by_sha[human].ai_assisted is False
    assert by_sha[human].matched_rule is None
    assert by_sha[human].author == "Alice Example"
    assert by_sha[human].date == "2026-11-10T12:00:00Z"
    assert by_sha[ai].subject == "Add parser"


def test_author_rule_from_config(repo: GitRepo) -> None:
    repo.write_config(
        '[[rules]]\nname = "agent-account"\ntype = "author"\npattern = "@agents\\\\.example>"\n'
    )
    sha = repo.commit("Automated refactor", author="Builder", email="builder@agents.example")
    rows = read_commits(repo.path, *NOV, load_config(repo.path))
    assert [(r.sha, r.matched_rule) for r in rows] == [(sha, "agent-account")]


def test_date_range_is_inclusive_utc_days(repo: GitRepo) -> None:
    repo.commit("before", date="2026-10-31T23:59:59+00:00")
    first = repo.commit("first second", date="2026-11-01T00:00:00+00:00")
    last = repo.commit("last second", date="2026-11-30T23:59:59+00:00")
    repo.commit("after", date="2026-12-01T00:00:00+00:00")
    # 2026-11-01T01:30+02:00 is 2026-10-31T23:30Z: outside the range.
    repo.commit("tz edge", date="2026-11-01T01:30:00+02:00")
    rows = read_commits(repo.path, *NOV, default_config())
    assert {r.sha for r in rows} == {first, last}


def test_empty_date_range(repo: GitRepo) -> None:
    repo.commit("old", date="2025-01-01T00:00:00+00:00")
    assert read_commits(repo.path, *NOV, default_config()) == []


def test_repository_without_commits(repo: GitRepo) -> None:
    assert read_commits(repo.path, *NOV, default_config()) == []


def test_merges_excluded_by_default(repo: GitRepo) -> None:
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "topic")
    repo.commit("topic work")
    repo.git("checkout", "-q", "main")
    repo.commit("main work")
    env = {
        **repo.env,
        "GIT_AUTHOR_NAME": "A",
        "GIT_AUTHOR_EMAIL": "a@x",
        "GIT_COMMITTER_NAME": "A",
        "GIT_COMMITTER_EMAIL": "a@x",
        "GIT_AUTHOR_DATE": "2026-11-11T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-11-11T00:00:00Z",
    }
    repo.git("merge", "-q", "--no-ff", "-m", "Merge topic", "topic", env=env)
    assert len(read_commits(repo.path, *NOV, default_config())) == 3
    repo.write_config("include_merges = true\n")
    assert len(read_commits(repo.path, *NOV, load_config(repo.path))) == 4


def test_git_notes_namespace(repo: GitRepo) -> None:
    repo.write_config('[notes]\nref = "refs/notes/ai"\npattern = "(?i)ai-assisted"\n')
    noted = repo.commit("Feature")
    other = repo.commit("Other")
    repo.add_note(noted, "ai-assisted: cursor")
    repo.add_note(other, "reviewed manually")
    rows = {r.sha: r for r in read_commits(repo.path, *NOV, load_config(repo.path))}
    assert rows[noted].matched_rule == "notes:refs/notes/ai"
    assert rows[other].ai_assisted is False
    assert read_notes(repo.path, "refs/notes/ai") == {
        noted: "ai-assisted: cursor\n",
        other: "reviewed manually\n",
    }


def test_absent_notes_namespace_is_skipped_silently(
    repo: GitRepo, capfd: pytest.CaptureFixture[str]
) -> None:
    repo.write_config('[notes]\nref = "ai"\n')
    repo.commit("Feature")
    rows = read_commits(repo.path, *NOV, load_config(repo.path))
    assert len(rows) == 1 and rows[0].ai_assisted is False
    assert read_notes(repo.path, "refs/notes/ai") == {}
    out, err = capfd.readouterr()
    assert out == "" and err == ""


def test_not_a_git_repo(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(InputError, match="not a git repository"):
        resolve_repo(plain)


def test_missing_path(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="does not exist"):
        resolve_repo(tmp_path / "missing")


def test_resolve_from_subdirectory(repo: GitRepo) -> None:
    sub = repo.path / "sub"
    sub.mkdir()
    assert resolve_repo(sub) == repo.path.resolve()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/acme/widgets.git", ("acme", "widgets")),
        ("https://x-access-token:SECRET@github.com/acme/widgets", ("acme", "widgets")),
        ("git@github.com:acme/my.repo.git", ("acme", "my.repo")),
        ("ssh://git@github.com/acme/widgets.git", ("acme", "widgets")),
        ("https://gitlab.com/acme/widgets.git", None),
    ],
)
def test_github_remote(repo: GitRepo, url: str, expected: tuple[str, str] | None) -> None:
    repo.git("remote", "add", "origin", url)
    assert github_remote(repo.path) == expected


def test_date_filter_without_since_as_filter(
    repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Older git (< 2.37) has no --since-as-filter; Python-side filtering must still be exact."""
    monkeypatch.setattr("provex.gitlog._git_version", lambda _repo: (2, 30))
    inside = repo.commit("inside", date="2026-11-05T00:00:00+00:00")
    repo.commit("out of order, older", date="2026-10-01T00:00:00+00:00")
    assert [r.sha for r in read_commits(repo.path, *NOV, default_config())] == [inside]
