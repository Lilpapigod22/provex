"""End-to-end CLI behaviour: exit codes, error messages, outputs, and token hygiene."""

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import respx

from provex.cli import main, normalize_flags
from tests.conftest import GitRepo

TOKEN = "ghp_CLItoken_DO_NOT_LEAK_0987654321"
CLAUDE = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
NOV = ["--since", "2026-11-01", "--until", "2026-11-30"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_API_URL", "PROVEX_LICENSE_KEY"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def populated(repo: GitRepo) -> Iterator[GitRepo]:
    repo.commit("Human change")
    repo.commit(f"AI change\n\n{CLAUDE}", date="2026-11-12T08:00:00+00:00")
    repo.commit("Too old", date="2026-10-01T00:00:00+00:00")
    yield repo


def run(*args: str | Path) -> int:
    return main(["report", *(str(a) for a in args)])


class TestLocalReports:
    def test_markdown_file(self, populated: GitRepo, tmp_path: Path) -> None:
        out = tmp_path / "r.md"
        assert run("--repo", populated.path, *NOV, "--out", out) == 0
        text = out.read_text()
        assert text.startswith("# provex evidence report")
        assert "| Total changes | 2 |" in text
        assert "| AI-assisted | 1 |" in text
        assert "`trailer:claude`" in text
        assert "## Limitations" in text and "not a compliance certification" in text

    def test_sha256_sidecar_matches_the_report(
        self, populated: GitRepo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = tmp_path / "r.html"
        assert run("--repo", populated.path, *NOV, "--format", "html", "--out", out) == 0
        digest = hashlib.sha256(out.read_bytes()).hexdigest()
        assert (tmp_path / "r.html.sha256").read_text() == f"{digest}  r.html\n"
        assert f"provex: sha256 {digest}" in capsys.readouterr().err

    def test_sha256_printed_for_stdout(
        self, populated: GitRepo, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert run("--repo", populated.path, *NOV) == 0
        captured = capsys.readouterr()
        digest = hashlib.sha256(captured.out.encode("utf-8")).hexdigest()
        assert f"provex: sha256 {digest}" in captured.err

    def test_json_and_csv(self, populated: GitRepo, tmp_path: Path) -> None:
        assert (
            run("--repo", populated.path, *NOV, "--format", "json", "--out", tmp_path / "r.json")
            == 0
        )
        doc = json.loads((tmp_path / "r.json").read_text())
        assert doc["mode"] == "commits" and doc["summary"]["total_changes"] == 2
        assert (
            run("--repo", populated.path, *NOV, "--format", "csv", "--out", tmp_path / "r.csv") == 0
        )
        header = (tmp_path / "r.csv").read_text().splitlines()[0]
        assert header == "sha,author,date,subject,ai_assisted,matched_rule"

    def test_stdout_default(self, populated: GitRepo, capsys: pytest.CaptureFixture[str]) -> None:
        assert run("--repo", populated.path, *NOV, "--format", "json") == 0
        captured = capsys.readouterr()
        assert json.loads(captured.out)["summary"]["ai_assisted"] == 1
        assert "2 commits (1 AI-assisted) -> stdout" in captured.err

    def test_empty_date_range(self, populated: GitRepo, tmp_path: Path) -> None:
        out = tmp_path / "r.md"
        assert (
            run(
                "--repo",
                populated.path,
                "--since",
                "2025-01-01",
                "--until",
                "2025-01-31",
                "--out",
                out,
            )
            == 0
        )
        assert "_No changes found in this period._" in out.read_text()

    def test_repo_with_no_commits(self, repo: GitRepo, tmp_path: Path) -> None:
        assert run("--repo", repo.path, *NOV, "--out", tmp_path / "r.md") == 0


class TestLicenseKey:
    def test_key_removes_notice_and_is_never_printed(
        self,
        populated: GitRepo,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        out = tmp_path / "r.md"
        assert run("--repo", populated.path, *NOV, "--out", out) == 0
        assert "provex Team license" in out.read_text()

        key = "pvx_live_SECRET_123"
        monkeypatch.setenv("PROVEX_LICENSE_KEY", key)
        assert run("--repo", populated.path, *NOV, "--out", out) == 0
        text = out.read_text()
        captured = capsys.readouterr()
        assert "provex Team license" not in text
        assert key not in text + captured.out + captured.err


class TestFailOn:
    def test_flag_raised_exits_1_and_still_writes(
        self, populated: GitRepo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = tmp_path / "r.md"
        assert run("--repo", populated.path, *NOV, "--out", out, "--fail-on", "ai-assisted") == 1
        assert "FAILED" in out.read_text()
        assert "fail-on:" in capsys.readouterr().err

    def test_flag_not_raised(self, repo: GitRepo, tmp_path: Path) -> None:
        repo.commit("Human only")
        assert (
            run("--repo", repo.path, *NOV, "--out", tmp_path / "r.md", "--fail-on", "ai_assisted")
            == 0
        )

    def test_pr_only_flag_in_local_mode_is_input_error(
        self, populated: GitRepo, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert run("--repo", populated.path, *NOV, "--fail-on", "stale-approval") == 2
        assert "needs GitHub PR evidence" in capsys.readouterr().err

    def test_base_in_local_mode_is_input_error(
        self, populated: GitRepo, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert run("--repo", populated.path, *NOV, "--base", "main") == 2
        assert "--base needs GitHub PR evidence" in capsys.readouterr().err

    @pytest.mark.parametrize("bad", ["two words", "a..b", "x\ny"])
    def test_invalid_base_branch(
        self, populated: GitRepo, capsys: pytest.CaptureFixture[str], bad: str
    ) -> None:
        assert run("--repo", populated.path, *NOV, "--base", bad) == 2
        assert "--base must be a branch name" in capsys.readouterr().err

    def test_unknown_flag(self, populated: GitRepo, capsys: pytest.CaptureFixture[str]) -> None:
        assert run("--repo", populated.path, *NOV, "--fail-on", "bogus") == 2
        assert "unknown --fail-on flag" in capsys.readouterr().err

    def test_normalize(self) -> None:
        assert normalize_flags(["ai_assisted,Stale-Approval", "ai-assisted"]) == [
            "ai-assisted",
            "stale-approval",
        ]


class TestInputErrors:
    @pytest.mark.parametrize(
        ("value", "message"),
        [
            ("2026/11/01", "expected YYYY-MM-DD"),
            ("20261101", "expected YYYY-MM-DD"),
            ("2026-02-30", "no such calendar day"),
        ],
    )
    def test_invalid_date(
        self, populated: GitRepo, value: str, message: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc:
            run("--repo", populated.path, "--since", value, "--until", "2026-11-30")
        assert exc.value.code == 2
        assert message in capsys.readouterr().err

    def test_since_after_until(
        self, populated: GitRepo, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert run("--repo", populated.path, "--since", "2026-12-01", "--until", "2026-11-01") == 2
        assert "is after --until" in capsys.readouterr().err

    def test_not_a_git_repo(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        plain = tmp_path / "plain"
        plain.mkdir()
        assert run("--repo", plain, *NOV) == 2
        assert "not a git repository" in capsys.readouterr().err

    def test_missing_path(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert run("--repo", tmp_path / "nope", *NOV) == 2
        assert "does not exist" in capsys.readouterr().err

    def test_bad_config(self, populated: GitRepo, capsys: pytest.CaptureFixture[str]) -> None:
        populated.write_config("[[rules]]\nname = 'x'\ntype = 'trailer'\npattern = '('\n")
        assert run("--repo", populated.path, *NOV) == 2
        assert "invalid regular expression" in capsys.readouterr().err

    def test_missing_output_dir(self, populated: GitRepo, tmp_path: Path) -> None:
        assert run("--repo", populated.path, *NOV, "--out", tmp_path / "no" / "r.md") == 2


class TestGitHubMode:
    def test_missing_token_in_pr_mode(
        self, populated: GitRepo, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert run("--repo", populated.path, *NOV, "--mode", "github", "--github-repo", "a/b") == 2
        assert "set the GITHUB_TOKEN environment variable" in capsys.readouterr().err

    def test_pr_mode_without_repo_slug(
        self,
        populated: GitRepo,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        assert run("--repo", populated.path, *NOV, "--mode", "github") == 2
        assert "--github-repo" in capsys.readouterr().err

    def test_auto_with_token_but_no_github_remote_falls_back(
        self,
        populated: GitRepo,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        out = tmp_path / "r.md"
        assert run("--repo", populated.path, *NOV, "--out", out) == 0
        assert "reporting local commits only" in capsys.readouterr().err
        assert "Local git commits" in out.read_text()

    def test_auto_mode_uses_github_with_slug_from_remote(
        self,
        populated: GitRepo,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        populated.git(
            "remote", "add", "origin", f"https://x-access-token:{TOKEN}@github.com/acme/widgets.git"
        )
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        out = tmp_path / "r.json"
        with respx.mock() as router:
            router.get("https://api.github.com/repos/acme/widgets/pulls").respond(json=[])
            code = run(
                "--repo",
                populated.path,
                *NOV,
                "--format",
                "json",
                "--out",
                out,
                "--fail-on",
                "not-approved",
            )
        assert code == 0
        doc = json.loads(out.read_text())
        assert doc["mode"] == "prs" and doc["repo"] == "acme/widgets"
        captured = capsys.readouterr()
        assert TOKEN not in out.read_text() + captured.out + captured.err

    def test_base_branch_is_sent_and_reported(
        self, populated: GitRepo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPOSITORY", "acme/widgets")
        out = tmp_path / "r.json"
        with respx.mock() as router:
            route = router.get(
                "https://api.github.com/repos/acme/widgets/pulls", params={"base": "release/1.x"}
            ).respond(json=[])
            code = run(
                "--repo",
                populated.path,
                *NOV,
                "--base",
                "release/1.x",
                "--format",
                "json",
                "--out",
                out,
            )
        assert code == 0 and route.called
        doc = json.loads(out.read_text())
        assert doc["base_branch"] == "release/1.x"

    def test_api_error_exit_code_and_no_token_leak(
        self,
        populated: GitRepo,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPOSITORY", "acme/widgets")
        with respx.mock() as router:
            router.get("https://api.github.com/repos/acme/widgets/pulls").respond(
                401, json={"message": f"Bad credentials for {TOKEN}"}
            )
            assert run("--repo", populated.path, *NOV, "--mode", "github") == 3
        captured = capsys.readouterr()
        assert "401" in captured.err
        assert TOKEN not in captured.out + captured.err

    def test_github_enterprise_api_url(
        self, populated: GitRepo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_API_URL", "https://ghe.example.com/api/v3")
        with respx.mock() as router:
            route = router.get("https://ghe.example.com/api/v3/repos/acme/w/pulls").respond(json=[])
            assert (
                run(
                    "--repo",
                    populated.path,
                    *NOV,
                    "--github-repo",
                    "acme/w",
                    "--out",
                    tmp_path / "r.md",
                )
                == 0
            )
        assert route.called
