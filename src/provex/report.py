"""Turn collected records into Markdown, CSV, JSON or HTML reports; evaluate --fail-on flags."""

import csv
import io
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from provex import __version__
from provex.errors import InputError
from provex.models import CommitRecord, PullRequestRecord

Mode = Literal["commits", "prs"]
Format = Literal["md", "csv", "json", "html"]
FORMATS: tuple[Format, ...] = ("md", "csv", "json", "html")
Value = str | int | bool | None | list[str] | list[dict[str, str | bool | None]]
Record = CommitRecord | PullRequestRecord

COMMIT_FIELDS: tuple[str, ...] = ("sha", "author", "date", "subject", "ai_assisted", "matched_rule")
# The Markdown table keeps the v0.5 columns; CSV and JSON carry every field, new ones at the end.
PR_MD_FIELDS: tuple[str, ...] = (
    "number",
    "title",
    "author",
    "commit_authors",
    "merged_at",
    "merged_by",
    "head_sha",
    "ai_assisted",
    "matched_rule",
    "approvals",
    "approved_by_other",
    "stale_approval",
    "self_approved",
    "self_merged",
    "checks_passed",
)
PR_FIELDS: tuple[str, ...] = (*PR_MD_FIELDS, "base_ref", "url", "rebased_same_changes")

_MD_HEADERS: dict[str, str] = {
    "sha": "Commit",
    "author": "Author",
    "date": "Date (UTC)",
    "subject": "Subject",
    "ai_assisted": "AI-assisted",
    "matched_rule": "Matched rule",
    "number": "PR",
    "title": "Title",
    "merged_at": "Merged (UTC)",
    "merged_by": "Merged by",
    "head_sha": "Head",
    "approvals": "Approvals (reviewer @ commit)",
    "approved_by_other": "Approved by other",
    "stale_approval": "Stale approval",
    "self_approved": "Self-approved",
    "self_merged": "Self-merged",
    "commit_authors": "Other commit authors",
    "checks_passed": "Checks passed",
}

PRICING_URL = "https://github.com/plamen-nedyalkov/provex#pricing"
LICENSE_NOTICE = (
    "provex is free for personal use and public repositories. Commercial use on private "
    f"repositories requires a provex Team license: {PRICING_URL}"
)

DISCLAIMER = (
    "Detection is heuristic and this report is supporting evidence, not a compliance certification."
)


# --------------------------------------------------------------------------- fail-on flags


@dataclass(frozen=True)
class FailFlag:
    description: str
    pr_only: bool
    test: Callable[[Record], bool]


def _pr(test: Callable[[PullRequestRecord], bool]) -> Callable[[Record], bool]:
    return lambda r: isinstance(r, PullRequestRecord) and test(r)


FAIL_FLAGS: dict[str, FailFlag] = {
    "ai-assisted": FailFlag("any change is AI-assisted", False, lambda r: r.ai_assisted),
    "not-approved": FailFlag(
        "a PR has no independent approval (by someone who authored none of it) on its head",
        True,
        _pr(lambda r: not r.approved_by_other),
    ),
    "stale-approval": FailFlag(
        "a PR has an approval on a commit other than its final head",
        True,
        _pr(lambda r: r.stale_approval),
    ),
    "changed-after-approval": FailFlag(
        "a PR has an approval on an older commit whose changes differ from what was merged, "
        "or could not be compared (a pure rebase does not raise it)",
        True,
        _pr(lambda r: r.changed_after_approval),
    ),
    "self-approved": FailFlag(
        "a PR was approved by one of its authors (opener or commit author)",
        True,
        _pr(lambda r: r.self_approved),
    ),
    "self-merged-unapproved": FailFlag(
        "a PR was merged by one of its authors without an independent approval",
        True,
        _pr(lambda r: r.self_merged and not r.approved_by_other),
    ),
    "checks-not-passed": FailFlag(
        "a PR's head commit has failed or pending checks",
        True,
        _pr(lambda r: r.checks_passed is False),
    ),
    "no-checks": FailFlag(
        "a PR's head commit has no statuses or check runs at all",
        True,
        _pr(lambda r: r.checks_passed is None),
    ),
    "ai-unreviewed": FailFlag(
        "an AI-assisted PR has no non-author approval on its final head commit",
        True,
        _pr(lambda r: r.ai_assisted and not r.approved_by_other),
    ),
}


def validate_fail_on(flags: list[str], mode: Mode) -> None:
    for flag in flags:
        spec = FAIL_FLAGS.get(flag)
        if spec is None:
            raise InputError(
                f"unknown --fail-on flag {flag!r}; choose from {', '.join(FAIL_FLAGS)}"
            )
        if spec.pr_only and mode != "prs":
            # Fail closed: silently passing a review gate without review data would be worse.
            raise InputError(
                f"--fail-on {flag} needs GitHub PR evidence, but the report is in local commit "
                "mode; set GITHUB_TOKEN (and use --mode github) or drop this flag"
            )


# --------------------------------------------------------------------------- report model


@dataclass(frozen=True)
class Summary:
    total: int
    ai_assisted: int
    approved_by_other: int | None
    stale_approval: int | None
    self_approved: int | None
    self_merged_unapproved: int | None
    checks_not_passed: int | None
    checks_not_reported: int | None
    ai_unreviewed: int | None
    rebased_same_changes: int | None = None  # PRs whose older approvals all match (rebases)


@dataclass(frozen=True)
class Report:
    repo: str
    since: date
    until: date
    generated_at: datetime
    mode: Mode
    rules_source: str
    commits: tuple[CommitRecord, ...] = ()
    prs: tuple[PullRequestRecord, ...] = ()
    fail_on: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default=())
    licensed: bool = False  # a license key was supplied; suppresses the license notice
    base_branch: str | None = None  # --base: only PRs merged into this branch

    @property
    def records(self) -> tuple[Record, ...]:
        return self.prs if self.mode == "prs" else self.commits

    @property
    def fields(self) -> tuple[str, ...]:
        return PR_FIELDS if self.mode == "prs" else COMMIT_FIELDS

    @property
    def md_fields(self) -> tuple[str, ...]:
        return PR_MD_FIELDS if self.mode == "prs" else COMMIT_FIELDS

    @property
    def scope(self) -> str:
        """Which changes the report covers, in words."""
        if self.mode != "prs":
            return "Local git commits reachable from HEAD"
        if self.base_branch:
            return f"GitHub pull requests merged into {self.base_branch} in the period"
        return "GitHub pull requests merged in the period (all target branches)"

    def summary(self) -> Summary:
        recs = self.records
        ai = sum(r.ai_assisted for r in recs)
        if self.mode != "prs":
            return Summary(len(recs), ai, None, None, None, None, None, None, None)
        prs = self.prs
        return Summary(
            total=len(prs),
            ai_assisted=ai,
            approved_by_other=sum(p.approved_by_other for p in prs),
            stale_approval=sum(p.stale_approval for p in prs),
            self_approved=sum(p.self_approved for p in prs),
            self_merged_unapproved=sum(p.self_merged and not p.approved_by_other for p in prs),
            checks_not_passed=sum(p.checks_passed is False for p in prs),
            checks_not_reported=sum(p.checks_passed is None for p in prs),
            ai_unreviewed=sum(p.ai_assisted and not p.approved_by_other for p in prs),
            rebased_same_changes=sum(p.rebased_same_changes for p in prs),
        )

    def flagged(self) -> list[tuple[str, list[str]]]:
        """Rows raising any requested --fail-on flag, as ``(row label, [flags])``."""
        out: list[tuple[str, list[str]]] = []
        for rec in self.records:
            hits = [f for f in self.fail_on if FAIL_FLAGS[f].test(rec)]
            if hits:
                out.append((row_label(rec), hits))
        return out


def row_label(rec: Record) -> str:
    return f"#{rec.number}" if isinstance(rec, PullRequestRecord) else rec.sha[:12]


def row_values(rec: Record) -> dict[str, Value]:
    if isinstance(rec, CommitRecord):
        return {
            "sha": rec.sha,
            "author": rec.author,
            "date": rec.date,
            "subject": rec.subject,
            "ai_assisted": rec.ai_assisted,
            "matched_rule": rec.matched_rule,
        }
    approvals: list[dict[str, str | bool | None]] = [
        {
            "reviewer": a.reviewer,
            "commit_id": a.commit_id,
            "bot": a.is_bot,
            "association": a.association,
            "has_access": a.has_access,
            "submitted_at": a.submitted_at,
            "after_merge": a.after_merge,
            "same_changes": a.same_changes,
        }
        for a in rec.approvals
    ]
    return {
        "number": rec.number,
        "title": rec.title,
        "author": rec.author,
        "commit_authors": list(rec.commit_authors),
        "merged_at": rec.merged_at,
        "merged_by": rec.merged_by,
        "head_sha": rec.head_sha,
        "ai_assisted": rec.ai_assisted,
        "matched_rule": rec.matched_rule,
        "approvals": approvals,
        "approved_by_other": rec.approved_by_other,
        "stale_approval": rec.stale_approval,
        "self_approved": rec.self_approved,
        "self_merged": rec.self_merged,
        "checks_passed": rec.checks_passed,
        "base_ref": rec.base_ref,
        "url": rec.url,
        "rebased_same_changes": rec.rebased_same_changes,
    }


def limitations(mode: Mode) -> list[str]:
    items = [
        DISCLAIMER,
        "AI assistance is detected only when it leaves a trace that a configured rule matches "
        "(commit trailers, author identity, git notes). Absence of a flag does not mean a "
        "change was written without AI.",
        "Trailers, author names and notes are ordinary, unsigned commit metadata: anyone with "
        "push access can add, remove or forge them.",
    ]
    if mode == "prs":
        items += [
            "Check status is read from the GitHub API when the report runs, not snapshotted at "
            "merge time; re-runs after merge can change it. 'Checks passed' requires every "
            "reported status and check run to have succeeded; a PR with no reported checks is "
            "counted separately, not as failed.",
            "Review follows the four-eyes principle: a change's authors are the PR opener and "
            "every commit author, and only an approval on the final head commit by a human who "
            "authored none of it and belongs to the repository (owner, organization member or "
            "collaborator, per GitHub's author association) counts as independent. Commit "
            "authors are known only when their commit email is linked to a GitHub account.",
            "Approvals use each reviewer's latest decisive review (approve, request changes, "
            "dismissed). Bot approvals, and approvals submitted after the merge, are listed but "
            "never count as approval by another person. "
            "Merging is not approving: a merge by an author is reported as self-merged.",
            "For an approval on an older commit, provex compares the change that commit makes "
            "with the merged change, both measured from where the PR's final version branched "
            "off: same files, same status, and identical file contents or identical added and "
            "removed lines (line numbers and context ignored). A match is labelled 'same "
            "changes' (typically a rebase) but still does not count as an approval of the final "
            "commit. When GitHub no longer has the older commit, lists 300+ files, or a binary "
            "file differs, no claim is made.",
            "Only pull requests merged on GitHub are included; commits pushed directly to a "
            "branch are not covered in PR mode.",
        ]
    else:
        items.append(
            "Local commit mode has no review data: approvals, self-approval, stale approvals and "
            "checks are not evaluated. Run with GITHUB_TOKEN for PR evidence."
        )
    return items


# --------------------------------------------------------------------------- renderers


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _md_escape(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def _md_bool(value: bool | None, none: str = "—") -> str:
    if value is None:
        return none
    return "yes" if value else "no"


def _md_cell(name: str, value: Value) -> str:
    if name in ("sha", "head_sha") and isinstance(value, str):
        return f"`{value[:12]}`"
    if name == "number":
        return f"#{value}"
    if name == "approvals" and isinstance(value, list):
        if not value:
            return "none"
        return ", ".join(
            f"{_md_escape(str(a['reviewer']))}{' (bot)' if a['bot'] else ''}"
            f"{'' if a.get('has_access', True) else ' (no repo access)'}"
            f"{' (after merge)' if a.get('after_merge') else ''}"
            f"{' (same changes)' if a.get('same_changes') is True else ''}"
            f"{' (changes differ)' if a.get('same_changes') is False else ''} "
            f"@ `{str(a['commit_id'])[:7]}`"
            for a in value
            if isinstance(a, dict)
        )
    if name == "commit_authors" and isinstance(value, list):
        return ", ".join(_md_escape(str(v)) for v in value) if value else "—"
    if name == "checks_passed":
        return _md_bool(value if isinstance(value, bool) else None, none="none reported")
    if isinstance(value, bool) or value is None:
        return _md_bool(value)
    if name == "matched_rule":
        return f"`{value}`"
    return _md_escape(str(value))


def render_markdown(report: Report) -> str:
    s = report.summary()
    na = "n/a (local mode)"

    def count(v: int | None) -> str:
        return na if v is None else str(v)

    source = report.scope
    lines = [
        "# provex evidence report",
        "",
        "| | |",
        "|---|---|",
        f"| Repository | `{_md_escape(report.repo)}` |",
        f"| Period | {report.since.isoformat()} to {report.until.isoformat()} (UTC, inclusive) |",
        f"| Generated | {_iso(report.generated_at)} |",
        f"| Source | {source} |",
        f"| Detection rules | {_md_escape(report.rules_source)} |",
        f"| Tool | provex {__version__} |",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Total changes | {s.total} |",
        f"| AI-assisted | {s.ai_assisted} |",
        f"| Approved by another person | {count(s.approved_by_other)} |",
        f"| Stale approvals | {count(s.stale_approval)} |",
        f"| ...of which rebased with the same changes | {count(s.rebased_same_changes)} |",
        f"| Self-approved (approved by an author) | {count(s.self_approved)} |",
        f"| Merged by an author without independent approval | {count(s.self_merged_unapproved)} |",
        f"| Checks failed or pending | {count(s.checks_not_passed)} |",
        f"| No checks reported | {count(s.checks_not_reported)} |",
        f"| AI-assisted without independent approval | {count(s.ai_unreviewed)} |",
        "",
    ]
    if report.fail_on:
        flagged = report.flagged()
        flags = ", ".join(f"`{f}`" for f in report.fail_on)
        if flagged:
            labels = ", ".join(label for label, _ in flagged[:20])
            more = f" and {len(flagged) - 20} more" if len(flagged) > 20 else ""
            lines.append(f"**Fail-on ({flags}): FAILED** — {len(flagged)} row(s): {labels}{more}")
        else:
            lines.append(f"**Fail-on ({flags}): passed** — no rows raised these flags.")
        lines.append("")
    for warning in report.warnings:
        lines += [f"> **Warning:** {_md_escape(warning, limit=500)}", ""]

    lines += ["## Changes", ""]
    if not report.records:
        lines += ["_No changes found in this period._", ""]
    else:
        lines.append("| " + " | ".join(_MD_HEADERS[f] for f in report.md_fields) + " |")
        lines.append("|" + "|".join("---" for _ in report.md_fields) + "|")
        for rec in report.records:
            values = row_values(rec)
            cells = [_md_cell(f, values[f]) for f in report.md_fields]
            url = values.get("url")
            if isinstance(url, str) and url.startswith("https://") and cells:
                cells[0] = f"[{cells[0]}]({url.replace(')', '%29')})"
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    lines += ["## Limitations", ""]
    lines += [f"- {item}" for item in limitations(report.mode)]
    if not report.licensed:
        lines += ["", "---", "", f"_{LICENSE_NOTICE}_"]
    return "\n".join(lines) + "\n"


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: Value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        # GitHub bot logins already end in "[bot]", so they stay recognisable here.
        return ";".join(
            v if isinstance(v, str) else f"{v['reviewer']}@{v['commit_id']}" for v in value
        )
    # PR titles are attacker-controlled on public repos; neutralise spreadsheet formulas.
    return f"'{value}" if value.startswith(_CSV_FORMULA_PREFIXES) else value


def render_csv(report: Report) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(report.fields)
    for rec in report.records:
        values = row_values(rec)
        writer.writerow([_csv_cell(values[f]) for f in report.fields])
    return buf.getvalue()


def render_json(report: Report) -> str:
    s = report.summary()
    doc = {
        "tool": "provex",
        "version": __version__,
        "repo": report.repo,
        "period": {
            "since": report.since.isoformat(),
            "until": report.until.isoformat(),
            "timezone": "UTC",
            "inclusive": True,
        },
        "generated_at": _iso(report.generated_at),
        "mode": report.mode,
        "base_branch": report.base_branch,
        "rules_source": report.rules_source,
        "summary": {
            "total_changes": s.total,
            "ai_assisted": s.ai_assisted,
            "approved_by_other": s.approved_by_other,
            "stale_approval": s.stale_approval,
            "self_approved": s.self_approved,
            "self_merged_unapproved": s.self_merged_unapproved,
            "checks_not_passed": s.checks_not_passed,
            "checks_not_reported": s.checks_not_reported,
            "ai_unreviewed": s.ai_unreviewed,
            "rebased_same_changes": s.rebased_same_changes,
        },
        "fail_on": {
            "flags": list(report.fail_on),
            "flagged": [{"row": label, "flags": flags} for label, flags in report.flagged()],
        },
        "warnings": list(report.warnings),
        "fields": list(report.fields),
        "rows": [row_values(r) for r in report.records],
        "limitations": limitations(report.mode),
        "license_notice": None if report.licensed else LICENSE_NOTICE,
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render(report: Report, fmt: Format) -> str:
    if fmt == "md":
        return render_markdown(report)
    if fmt == "csv":
        return render_csv(report)
    if fmt == "html":
        from provex.html_report import render_html  # imported lazily: it depends on this module

        return render_html(report)
    return render_json(report)
