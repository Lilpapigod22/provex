from pathlib import Path

import pytest

from provex.config import default_config, load_config, parse_config
from provex.detect import CommitInfo, match_commit, parse_trailers
from provex.errors import InputError


def info(message: str, name: str = "Alice", email: str = "alice@example.com") -> CommitInfo:
    return CommitInfo(sha="0" * 40, author_name=name, author_email=email, message=message)


class TestParseTrailers:
    def test_trailer_block(self) -> None:
        msg = "Fix bug\n\nLonger body.\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
        assert parse_trailers(msg) == [("Co-Authored-By", "Claude <noreply@anthropic.com>")]

    def test_subject_only_has_no_trailers(self) -> None:
        assert parse_trailers("Co-authored-by: Copilot <x@y>") == []

    def test_mid_body_mention_is_not_a_trailer(self) -> None:
        msg = "Docs\n\nCo-authored-by: Copilot <c@github.com> is how to credit.\n\nMore prose."
        assert parse_trailers(msg) == []

    def test_mostly_prose_last_paragraph_is_rejected(self) -> None:
        msg = "S\n\none\ntwo\nthree\nfour\nfive\nKey: value"
        assert parse_trailers(msg) == []

    def test_continuation_line(self) -> None:
        msg = "S\n\nCo-authored-by: Claude\n  Opus <noreply@anthropic.com>"
        assert parse_trailers(msg) == [("Co-authored-by", "Claude Opus <noreply@anthropic.com>")]

    def test_crlf(self) -> None:
        msg = "S\r\n\r\nCo-authored-by: Copilot <c@users.noreply.github.com>\r\n"
        assert parse_trailers(msg) == [("Co-authored-by", "Copilot <c@users.noreply.github.com>")]


class TestDefaultRules:
    @pytest.mark.parametrize(
        ("trailer", "rule"),
        [
            ("Co-Authored-By: Claude <noreply@anthropic.com>", "trailer:claude"),
            ("Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>", "trailer:claude"),
            (
                "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>",
                "trailer:copilot",
            ),
            ("Co-authored-by: Cursor Agent <cursoragent@cursor.com>", "trailer:cursor"),
            ("Co-authored-by: Codex <codex@openai.com>", "trailer:codex"),
            (
                "Co-authored-by: gemini-code-assist[bot] <x@users.noreply.github.com>",
                "trailer:gemini",
            ),
            ("Assisted-by: Claude Code", "trailer:claude"),
        ],
    )
    def test_ai_trailers_detected(self, trailer: str, rule: str) -> None:
        assert match_commit(info(f"Change\n\n{trailer}"), default_config()) == rule

    def test_human_coauthor_named_claude_not_flagged(self) -> None:
        msg = "Change\n\nCo-authored-by: Claude Dupont <claude.dupont@example.fr>"
        assert match_commit(info(msg), default_config()) is None

    def test_human_coauthor_not_flagged(self) -> None:
        msg = "Change\n\nCo-authored-by: Bob <bob@example.com>"
        assert match_commit(info(msg), default_config()) is None

    def test_other_trailer_keys_ignored(self) -> None:
        msg = "Change\n\nReviewed-by: Copilot fan <fan@example.com>"
        assert match_commit(info(msg), default_config()) is None

    def test_agent_author_account(self) -> None:
        cfg = default_config()
        got = match_commit(
            info("x", name="Copilot", email="198982749+Copilot@users.noreply.github.com"), cfg
        )
        assert got == "author:ai-agent-account"

    def test_dependabot_not_flagged(self) -> None:
        msg = info(
            "bump",
            name="dependabot[bot]",
            email="49699333+dependabot[bot]@users.noreply.github.com",
        )
        assert match_commit(msg, default_config()) is None

    def test_github_login_checked(self) -> None:
        c = CommitInfo(
            sha="1" * 40,
            author_name="Some Name",
            author_email="x@y",
            message="m",
            logins=("copilot-swe-agent[bot]",),
        )
        assert match_commit(c, default_config()) == "author:ai-agent-account"


class TestConfig:
    def test_missing_file_gives_defaults(self, tmp_path: Path) -> None:
        cfg = load_config(tmp_path)
        assert cfg.source is None
        assert cfg.notes_ref is None
        assert any(r.name == "trailer:claude" for r in cfg.rules)

    def test_custom_rules_first_and_notes_last(self, tmp_path: Path) -> None:
        (tmp_path / ".provex.toml").write_text(
            '[notes]\nref = "ai"\n\n'
            '[[rules]]\nname = "bots"\ntype = "author"\npattern = "(?i)agent-bot"\n'
        )
        cfg = load_config(tmp_path)
        assert cfg.rules[0].name == "bots"
        assert cfg.rules[-1].name == "notes:refs/notes/ai"
        assert cfg.notes_ref == "refs/notes/ai"

    def test_disable_defaults(self, tmp_path: Path) -> None:
        data = {
            "use_default_rules": False,
            "rules": [{"name": "t", "type": "trailer", "keys": ["X-AI"], "pattern": "yes"}],
        }
        cfg = parse_config(data, tmp_path / ".provex.toml")
        assert [r.name for r in cfg.rules] == ["t"]
        assert match_commit(info("S\n\nX-AI: yes"), cfg) == "t"
        assert (
            match_commit(info("S\n\nCo-authored-by: Claude <noreply@anthropic.com>"), cfg) is None
        )

    @pytest.mark.parametrize(
        ("data", "message"),
        [
            ({"bogus": 1}, "unknown key"),
            (
                {"rules": [{"name": "x", "type": "author", "pattern": "("}]},
                "invalid regular expression",
            ),
            ({"rules": [{"name": "x", "type": "magic", "pattern": "a"}]}, "'type' must be"),
            ({"rules": [{"type": "author", "pattern": "a"}]}, "'name'"),
            (
                {"rules": [{"name": "trailer:claude", "type": "author", "pattern": "a"}]},
                "duplicate rule name",
            ),
            ({"notes": {"pattern": "x"}}, "requires 'ref'"),
            ({"use_default_rules": False}, "no detection rules"),
            ({"include_merges": "yes"}, "must be true or false"),
        ],
    )
    def test_invalid_config(self, tmp_path: Path, data: dict[str, object], message: str) -> None:
        with pytest.raises(InputError, match=message):
            parse_config(data, tmp_path / ".provex.toml")

    def test_invalid_toml(self, tmp_path: Path) -> None:
        (tmp_path / ".provex.toml").write_text("rules = [")
        with pytest.raises(InputError, match="invalid TOML"):
            load_config(tmp_path)

    def test_explicit_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(InputError, match="config file not found"):
            load_config(tmp_path, tmp_path / "nope.toml")
