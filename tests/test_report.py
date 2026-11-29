import csv
import dataclasses
import io
import json
from datetime import UTC, date, datetime

import pytest

from provex.errors import InputError
from provex.models import Approval, CommitRecord, PullRequestRecord
from provex.report import (
    COMMIT_FIELDS,
    DISCLAIMER,
    LICENSE_NOTICE,
    PR_FIELDS,
    PR_MD_FIELDS,
    Report,
    render,
    render_csv,
    render_json,
    render_markdown,
    validate_fail_on,
)

NOW = datetime(2026, 11, 27, 1, 2, 3, tzinfo=UTC)
HEAD = "a" * 40
OLD = "b" * 40


def commit(sha: str, ai: bool, subject: str = "Do thing") -> CommitRecord:
    return CommitRecord(
        sha=sha,
        author="Alice",
        author_email="alice@example.com",
        date="2026-11-10T12:00:00Z",
        subject=subject,
        ai_assisted=ai,
        matched_rule="trailer:claude" if ai else None,
    )


def pr(number: int, **overrides: object) -> PullRequestRecord:
    base: dict[str, object] = {
        "number": number,
        "title": f"PR {number}",
        "author": "alice",
        "merged_at": "2026-11-12T09:00:00Z",
        "merged_by": "bob",
        "head_sha": HEAD,
        "approvals": (Approval("bob", HEAD),),
        "stale_approval": False,
        "self_approved": False,
        "approved_by_other": True,
        "checks_passed": True,
        "ai_assisted": False,
        "matched_rule": None,
    }
    base.update(overrides)
    return PullRequestRecord(**base)  # type: ignore[arg-type]


def commit_report(*commits: CommitRecord, fail_on: tuple[str, ...] = ()) -> Report:
    return Report(
        repo="acme/widgets",
        since=date(2026, 11, 1),
        until=date(2026, 11, 30),
        generated_at=NOW,
        mode="commits",
        rules_source="built-in defaults",
        commits=commits,
        fail_on=fail_on,
    )


def pr_report(*prs: PullRequestRecord, fail_on: tuple[str, ...] = ()) -> Report:
    return Report(
        repo="acme/widgets",
        since=date(2026, 11, 1),
        until=date(2026, 11, 30),
        generated_at=NOW,
        mode="prs",
        rules_source=".provex.toml",
        prs=prs,
        fail_on=fail_on,
    )


def sample_prs() -> tuple[PullRequestRecord, ...]:
    return (
        pr(1),
        pr(2, ai_assisted=True, matched_rule="trailer:copilot"),
        pr(
            3,
            approvals=(Approval("bob", OLD),),
            stale_approval=True,
            approved_by_other=False,
            checks_passed=False,
            commit_authors=("bob",),  # bob wrote a commit, then approved: not independent
            self_approved=True,
        ),
        pr(
            4,
            merged_by="alice",
            self_merged=True,  # the author merged with no approval at all
            commit_authors=("veselin",),
            approvals=(),
            approved_by_other=False,
            checks_passed=None,
            ai_assisted=True,
            matched_rule="trailer:claude",
        ),
    )


class TestMarkdown:
    def test_header_summary_table_limitations(self) -> None:
        md = render_markdown(pr_report(*sample_prs()))
        assert md.startswith("# provex evidence report\n")
        assert "| Repository | `acme/widgets` |" in md
        assert "| Period | 2026-11-01 to 2026-11-30 (UTC, inclusive) |" in md
        assert "| Generated | 2026-11-27T01:02:03Z |" in md
        for line in (
            "| Total changes | 4 |",
            "| AI-assisted | 2 |",
            "| Approved by another person | 2 |",
            "| Stale approvals | 1 |",
            "| Self-approved (approved by an author) | 1 |",
            "| Merged by an author without independent approval | 1 |",
            "| Checks failed or pending | 1 |",
            "| No checks reported | 1 |",
            "| AI-assisted without independent approval | 1 |",
        ):
            assert line in md
        assert "## Limitations" in md
        assert DISCLAIMER in md
        table = [ln for ln in md.splitlines() if ln.startswith("| #")]
        assert len(table) == 4
        assert "bob @ `bbbbbbb`" in table[2]
        assert "none reported" in table[3]
        assert "| veselin |" in table[3]  # other commit authors column

    def test_reviewer_without_access_is_marked(self) -> None:
        outsider = pr(5, approvals=(Approval("mallory", HEAD, association="NONE"),))
        md = render_markdown(pr_report(outsider))
        assert "mallory (no repo access) @ `aaaaaaa`" in md

    def test_late_approval_is_marked(self) -> None:
        late = pr(6, approvals=(Approval("bob", HEAD, after_merge=True),), approved_by_other=False)
        assert "bob (after merge) @ `aaaaaaa`" in render_markdown(pr_report(late))

    def test_scope_names_the_target_branch(self) -> None:
        all_branches = render_markdown(pr_report(pr(1)))
        assert "merged in the period (all target branches)" in all_branches
        only_main = dataclasses.replace(pr_report(pr(1, base_ref="main")), base_branch="main")
        md = render_markdown(only_main)
        assert "| Source | GitHub pull requests merged into main in the period |" in md
        assert json.loads(render_json(only_main))["rows"][0]["base_ref"] == "main"
        # The Markdown table keeps its v0.5 columns.
        header = next(ln for ln in md.splitlines() if ln.startswith("| PR |"))
        assert header.count(" | ") == len(PR_MD_FIELDS) - 1

    def test_pr_number_links_to_github(self) -> None:
        linked = pr(9, url="https://github.com/acme/widgets/pull/9")
        md = render_markdown(pr_report(linked, pr(10)))
        assert "| [#9](https://github.com/acme/widgets/pull/9) |" in md
        assert "| #10 |" in md  # no URL, no link
        row = next(iter(csv.DictReader(io.StringIO(render_csv(pr_report(linked))))))
        assert row["url"] == "https://github.com/acme/widgets/pull/9"

    def test_rebased_approval_is_labelled(self) -> None:
        rebased = pr(11, approvals=(Approval("bob", OLD, same_changes=True),), stale_approval=True)
        changed = pr(12, approvals=(Approval("eve", OLD, same_changes=False),), stale_approval=True)
        report = pr_report(rebased, changed)
        md = render_markdown(report)
        assert "bob (same changes) @ `bbbbbbb`" in md
        assert "eve (changes differ) @ `bbbbbbb`" in md
        assert "| ...of which rebased with the same changes | 1 |" in md
        doc = json.loads(render_json(report))
        assert doc["summary"]["rebased_same_changes"] == 1
        assert [r["rebased_same_changes"] for r in doc["rows"]] == [True, False]
        assert doc["rows"][0]["approvals"][0]["same_changes"] is True
        rows = list(csv.DictReader(io.StringIO(render_csv(report))))
        assert [r["rebased_same_changes"] for r in rows] == ["true", "false"]

    def test_commit_mode(self) -> None:
        md = render_markdown(commit_report(commit(HEAD, True), commit(OLD, False)))
        assert "| Approved by another person | n/a (local mode) |" in md
        assert "| Total changes | 2 | " not in md and "| Total changes | 2 |" in md
        assert "`aaaaaaaaaaaa`" in md and "`trailer:claude`" in md
        assert DISCLAIMER in md
        assert "Local commit mode has no review data" in md

    def test_empty_report_still_has_limitations(self) -> None:
        md = render_markdown(commit_report())
        assert "_No changes found in this period._" in md
        assert "| Total changes | 0 |" in md
        assert DISCLAIMER in md

    def test_cells_are_escaped(self) -> None:
        md = render_markdown(commit_report(commit(HEAD, False, subject="a | b <script>\nnext")))
        row = next(ln for ln in md.splitlines() if "`aaaaaaaaaaaa`" in ln)
        assert "a \\| b &lt;script&gt; next" in row
        assert row.count(" | ") == len(COMMIT_FIELDS) - 1

    def test_fail_on_summary_line(self) -> None:
        md = render_markdown(pr_report(*sample_prs(), fail_on=("stale-approval",)))
        assert "**Fail-on (`stale-approval`): FAILED** — 1 row(s): #3" in md
        md = render_markdown(pr_report(pr(1), fail_on=("stale-approval",)))
        assert "passed" in md


class TestLicenseNotice:
    def test_notice_shown_without_license(self) -> None:
        report = pr_report(*sample_prs())
        md = render_markdown(report)
        assert md.rstrip().endswith(f"_{LICENSE_NOTICE}_")
        assert json.loads(render_json(report))["license_notice"] == LICENSE_NOTICE
        assert LICENSE_NOTICE not in render_csv(report)  # CSV stays pure data

    def test_notice_hidden_with_license(self) -> None:
        report = dataclasses.replace(pr_report(*sample_prs()), licensed=True)
        assert LICENSE_NOTICE not in render_markdown(report)
        assert json.loads(render_json(report))["license_notice"] is None


class TestCsvJson:
    def test_csv_and_json_carry_markdown_fields(self) -> None:
        report = pr_report(*sample_prs())
        rows = list(csv.DictReader(io.StringIO(render_csv(report))))
        doc = json.loads(render_json(report))
        assert tuple(rows[0].keys()) == PR_FIELDS
        assert doc["fields"] == list(PR_FIELDS)
        assert all(tuple(r.keys()) == PR_FIELDS for r in doc["rows"])
        assert len(rows) == len(doc["rows"]) == 4

    def test_csv_values(self) -> None:
        rows = list(csv.DictReader(io.StringIO(render_csv(pr_report(*sample_prs())))))
        assert rows[2]["stale_approval"] == "true"
        assert rows[2]["approvals"] == f"bob@{OLD}"
        assert rows[3]["checks_passed"] == ""
        assert rows[3]["approvals"] == ""
        assert rows[3]["commit_authors"] == "veselin"
        assert rows[3]["self_merged"] == "true"

    def test_csv_formula_injection_neutralised(self) -> None:
        out = render_csv(commit_report(commit(HEAD, False, subject='=HYPERLINK("x")')))
        rows = list(csv.DictReader(io.StringIO(out)))
        assert rows[0]["subject"].startswith("'=")

    def test_json_document(self) -> None:
        doc = json.loads(render_json(pr_report(*sample_prs(), fail_on=("ai-unreviewed",))))
        assert doc["summary"]["stale_approval"] == 1
        assert doc["period"] == {
            "since": "2026-11-01",
            "until": "2026-11-30",
            "timezone": "UTC",
            "inclusive": True,
        }
        assert doc["rows"][3]["checks_passed"] is None
        # v0.5 keys keep their values; later versions only add keys.
        assert doc["rows"][0]["approvals"] == [
            {
                "reviewer": "bob",
                "commit_id": HEAD,
                "bot": False,
                "association": None,
                "has_access": True,
                "submitted_at": None,
                "after_merge": False,
                "same_changes": None,
            }
        ]
        assert doc["fail_on"]["flagged"] == [{"row": "#4", "flags": ["ai-unreviewed"]}]
        assert DISCLAIMER in doc["limitations"]

    def test_commit_mode_fields(self) -> None:
        report = commit_report(commit(HEAD, True))
        assert next(iter(csv.DictReader(io.StringIO(render_csv(report))))) == {
            "sha": HEAD,
            "author": "Alice",
            "date": "2026-11-10T12:00:00Z",
            "subject": "Do thing",
            "ai_assisted": "true",
            "matched_rule": "trailer:claude",
        }
        assert json.loads(render(report, "json"))["summary"]["approved_by_other"] is None


class TestFailOn:
    @pytest.mark.parametrize(
        ("flag", "expected"),
        [
            ("ai-assisted", ["#2", "#4"]),
            ("not-approved", ["#3", "#4"]),
            ("stale-approval", ["#3"]),
            ("changed-after-approval", ["#3"]),  # not compared, so not cleared
            ("self-approved", ["#3"]),
            ("self-merged-unapproved", ["#4"]),
            ("checks-not-passed", ["#3"]),
            ("no-checks", ["#4"]),
            ("ai-unreviewed", ["#4"]),
        ],
    )
    def test_each_flag(self, flag: str, expected: list[str]) -> None:
        flagged = pr_report(*sample_prs(), fail_on=(flag,)).flagged()
        assert [label for label, _ in flagged] == expected

    def test_rebase_does_not_raise_changed_after_approval(self) -> None:
        def stale(n: int, same: bool | None) -> PullRequestRecord:
            return pr(n, approvals=(Approval("bob", OLD, same_changes=same),), stale_approval=True)

        report = pr_report(
            stale(1, True), stale(2, False), stale(3, None), fail_on=("changed-after-approval",)
        )
        assert [label for label, _ in report.flagged()] == ["#2", "#3"]
        stale_too = dataclasses.replace(report, fail_on=("stale-approval",))
        assert [label for label, _ in stale_too.flagged()] == ["#1", "#2", "#3"]  # unchanged

    def test_ai_assisted_in_commit_mode(self) -> None:
        report = commit_report(commit(HEAD, True), commit(OLD, False), fail_on=("ai-assisted",))
        assert report.flagged() == [("aaaaaaaaaaaa", ["ai-assisted"])]

    def test_pr_only_flag_rejected_in_commit_mode(self) -> None:
        with pytest.raises(InputError, match="needs GitHub PR evidence"):
            validate_fail_on(["stale-approval"], "commits")
        validate_fail_on(["stale-approval", "ai-assisted"], "prs")
        validate_fail_on(["ai-assisted"], "commits")

    def test_unknown_flag(self) -> None:
        with pytest.raises(InputError, match="unknown --fail-on flag"):
            validate_fail_on(["nope"], "prs")
