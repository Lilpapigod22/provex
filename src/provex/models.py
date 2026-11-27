"""Record types shared by the collectors and the report renderers."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CommitRecord:
    sha: str
    author: str
    author_email: str
    date: str  # committer date, ISO 8601 in UTC
    subject: str
    ai_assisted: bool
    matched_rule: str | None


@dataclass(frozen=True)
class Approval:
    reviewer: str
    commit_id: str
    is_bot: bool = False


@dataclass(frozen=True)
class PullRequestRecord:
    number: int
    title: str
    author: str
    merged_at: str  # ISO 8601 in UTC
    merged_by: str | None
    head_sha: str
    approvals: tuple[Approval, ...]
    stale_approval: bool
    self_approved: bool  # an approval came from a change author (PR opener or commit author)
    approved_by_other: bool
    checks_passed: bool | None  # None: no statuses or check runs reported for the head commit
    ai_assisted: bool
    matched_rule: str | None
    # GitHub logins of commit authors other than the PR opener (commits whose author email
    # is not linked to a GitHub account cannot be attributed and are not listed).
    commit_authors: tuple[str, ...] = ()
    self_merged: bool = False  # the merger is a change author
