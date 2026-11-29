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


# GitHub author associations that imply the reviewer belongs to the repository: an owner, a
# member of the owning organization, or an invited collaborator. Anyone else (CONTRIBUTOR,
# FIRST_TIME_CONTRIBUTOR, NONE, ...) can leave an "approved" review on a public repository.
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


@dataclass(frozen=True)
class Approval:
    reviewer: str
    commit_id: str
    is_bot: bool = False
    # GitHub's author_association for the review. None means "not recorded" (records built
    # by code rather than from the API); it is treated as trusted for backward compatibility.
    association: str | None = None
    submitted_at: str | None = None  # ISO 8601 in UTC, when the review was submitted
    after_merge: bool = False  # submitted after the PR was merged: not a pre-merge review
    # For an approval on an older commit: did that commit carry exactly the changes that were
    # merged (True, e.g. a rebase), different changes (False), or could GitHub not tell (None)?
    same_changes: bool | None = None

    @property
    def has_access(self) -> bool:
        """The reviewer is an owner, organization member or collaborator of the repository."""
        return self.association is None or self.association in TRUSTED_ASSOCIATIONS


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
    base_ref: str | None = None  # branch the PR was merged into, e.g. "main"
    url: str | None = None  # the PR's web page (https only)

    @property
    def older_approvals(self) -> tuple[Approval, ...]:
        """Approvals given on a commit other than the final head."""
        return tuple(a for a in self.approvals if a.commit_id != self.head_sha)

    @property
    def rebased_same_changes(self) -> bool:
        """Every approval on an older commit covered exactly the merged changes (a rebase)."""
        older = self.older_approvals
        return bool(older) and all(a.same_changes is True for a in older)

    @property
    def changed_after_approval(self) -> bool:
        """Some approval on an older commit covered different changes, or could not be checked."""
        return any(a.same_changes is not True for a in self.older_approvals)

    @property
    def repo_url(self) -> str | None:
        """Web address of the repository, derived from the PR's address."""
        if self.url and "/pull/" in self.url:
            return self.url.rsplit("/pull/", 1)[0]
        return None
