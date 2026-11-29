# provex

**provex** produces an evidence report for the code changes in a Git repository. For every
change in a date range, it records whether the change was **AI-assisted** and whether it was
**reviewed properly**: approved by someone other than its author, on the commit that was
merged, with passing checks.

It runs locally and in GitHub Actions. It has no accounts, no servers and no telemetry, and it
makes no LLM calls. Local analysis is fully offline. The only network traffic is to the GitHub
REST API, and only when you supply a token.

> provex output is **supporting evidence, not a compliance certification**. Detection is
> heuristic. See [Limitations](#limitations).

**Free** for personal use and for any use on public repositories. **$20/month per
organization** for commercial use on private repositories. See [Pricing](#pricing).

## Pricing

| | Free | Team |
|---|---|---|
| For | Individuals, non-commercial use, and any use on public repositories | Companies using provex on private repositories |
| Price | $0 | **$20 per month, per organization**, first month free |
| Repositories, users, CI runners | Unlimited | Unlimited |
| Updates | Yes | Yes, while subscribed |
| Email support | No | Yes |
| Reports without the license notice | No | Yes |

**[Start a free month of provex Team](https://buy.polar.sh/polar_cl_CJGf5duNoSmqD6yL1qZpYVBytqwDiVt4NcHiV2Xcahf)** · Full terms:
[COMMERCIAL.md](COMMERCIAL.md) · Questions: plamen.p.nedyalkov@gmail.com

Not sure which applies? If a company runs provex on its own private code, it needs Team. After
subscribing, set the key from your purchase as `PROVEX_LICENSE_KEY` (CLI) or the
`license-key` input (GitHub Action) to remove the license notice from reports.

## Installation

Requires Python 3.11+ and `git` on `PATH`.

```bash
git clone https://github.com/plamen-nedyalkov/provex.git
cd provex
python -m pip install .
provex --version
```

For development: `python -m pip install -e ".[dev]"`.

## Quick start

```bash
# Local commits only (offline)
provex report --repo . --since 2026-11-01 --until 2026-11-30 --format md --out report.md

# The same report as a self-contained web page, to open in a browser or send to an auditor
provex report --repo . --since 2026-11-01 --until 2026-11-30 --format html --out report.html

# GitHub pull requests merged in the period (token read from the environment only)
export GITHUB_TOKEN=...            # fine-grained, read-only; see "Token permissions"
provex report --repo . --since 2026-11-01 --until 2026-11-30 --format json --out report.json \
  --fail-on not-approved ai-unreviewed
```

### Options

| Option | Meaning |
|---|---|
| `--repo PATH` | Repository to analyse (default `.`). |
| `--since`, `--until` | First and last day, `YYYY-MM-DD`, **inclusive, in UTC**. |
| `--format md\|csv\|json\|html` | Output format (default `md`). `html` is a single self-contained page: no JavaScript, and it loads nothing from the network. |
| `--out FILE` | Output file (default: standard output). |
| `--fail-on FLAG ...` | Exit 1 if any row raises a flag. Repeatable or comma-separated. |
| `--mode auto\|local\|github` | `auto` (default) uses GitHub PRs when `GITHUB_TOKEN` is set and the repository is known, otherwise local commits. `github` requires a token. |
| `--github-repo OWNER/NAME` | Defaults to `$GITHUB_REPOSITORY`, then the `origin` remote. |
| `--base BRANCH` | PR mode only: include only pull requests merged into `BRANCH` (e.g. `main`). Default: every target branch. Auditors usually ask about the production branch. |
| `--config FILE` | Rules file (default `REPO/.provex.toml`). |

`GITHUB_API_URL` is honoured for GitHub Enterprise Server (it is set automatically in Actions).

### `--fail-on` flags

| Flag | Raised by a row when | Mode |
|---|---|---|
| `ai-assisted` | the change is AI-assisted | both |
| `not-approved` | no independent approval (see below) on the final head commit | PR |
| `stale-approval` | an approval targets a commit other than the final head | PR |
| `changed-after-approval` | an approval on an older commit covers different changes than were merged, or could not be compared; a pure rebase does not raise it | PR |
| `self-approved` | one of the change's authors approved it | PR |
| `self-merged-unapproved` | one of the change's authors merged it without an independent approval | PR |
| `checks-not-passed` | head-commit checks failed or are still pending | PR |
| `no-checks` | the head commit has no statuses or check runs at all | PR |
| `ai-unreviewed` | AI-assisted **and** `not-approved` | PR |

PR-only flags are an **input error** in local mode. A review gate never passes silently
without review data.

### Exit codes

`0` success · `1` a `--fail-on` flag was raised (the report is still written) · `2` invalid
input (bad date, not a git repository, missing token in PR mode, bad config) · `3` git or
GitHub API failure.

## What it detects

**AI assistance**: a change is flagged when any rule matches. The first matching rule is
reported as `matched_rule`.

- **Commit trailers.** `Co-Authored-By:`, `Assisted-By:` or `Generated-By:` trailers naming
  Claude, Copilot, Cursor, Codex or Gemini. Matching is deliberately specific: the Claude rule
  keys on `@anthropic.com` or a Claude product/model name, so a human colleague named Claude
  is not flagged. Only the final trailer paragraph counts, as in git. A "Co-authored-by" quoted
  mid-message does not.
- **Author identity.** Known agent accounts (e.g. `copilot-swe-agent[bot]`,
  `devin-ai-integration[bot]`). In PR mode the GitHub login is checked too. Generic `[bot]`
  accounts such as Dependabot are *not* flagged.
- **Git notes** (optional). Any note, or one matching a pattern, under a configured notes ref.
  An absent ref is skipped silently.

In PR mode a PR is AI-assisted if any of its commits is.

**Review evidence** (PR mode only):

| Field | Meaning |
|---|---|
| `approvals` | Each reviewer's latest decisive review (approve / request changes / dismissed) that is an approval, with the commit it approved. |
| `stale_approval` | Some approval is on a commit other than the PR's final head. |
| `rebased_same_changes` (CSV, JSON) | Every approval on an older commit covers exactly the changes that were merged, typically because the branch was rebased after review. See [Rebased pull requests](#rebased-pull-requests). |
| `approvals[].same_changes` (JSON) | For an approval on an older commit: `true` if that commit makes the same changes as the merged code, `false` if not, empty if it could not be compared. |
| `commit_authors` | GitHub logins of commit authors other than the PR opener. |
| `self_approved` | An approval came from one of the change's authors. |
| `self_merged` | The merger is one of the change's authors. Merging is not approving, so this alone is not a finding; it matters together with `approved_by_other`. |
| `approved_by_other` | An independent approval exists on the final head commit. |
| `approvals[].association` (JSON) | GitHub's author association of the reviewer, e.g. `MEMBER`, `COLLABORATOR`, `CONTRIBUTOR`. |
| `approvals[].submitted_at`, `approvals[].after_merge` (JSON) | When the approval was submitted, and whether that was after the merge. An approval given after the merge never counts as independent. |
| `base_ref` (CSV, JSON) | The branch the PR was merged into. |
| `url` (CSV, JSON) | The PR's page on GitHub. In Markdown and HTML reports the PR number links there, and in HTML the commit IDs link to the commits, so every row can be checked at its source. |
| `checks_passed` | `true` if every commit status and latest check run on the head commit succeeded; `false` if any failed or is pending; empty if none were reported (counted separately as "No checks reported"). |

Review follows the **four-eyes principle**: a change's *authors* are the PR opener plus every
commit author, and an approval is *independent* only if it comes from a human (not a bot) who
authored no part of the change **and belongs to the repository**: its owner, a member of the
owning organization, or an invited collaborator (GitHub's `author_association`). On a public
repository anyone can leave an "approved" review; those approvals are listed but never count. So a maintainer who pushes a fix-up commit to a contributor's PR
and then approves it is not an independent reviewer, while an author who merges after a proper
independent approval is fine.

### Rebased pull requests

Rebasing a branch after review replays the same edits as new commits, so every approval is
on an "older commit" even though nothing changed. provex tells the two cases apart. For each
older approved commit it asks GitHub for the change that commit makes and for the merged
change, both measured from where the PR's final version branched off, and compares them file
by file: same files, same status (added, renamed, ...), and identical file contents or
identical added and removed lines. Line numbers and unchanged context are ignored, so edits
that moved because the base branch grew still match.

- Same changes: the PR is labelled **Rebased after approval, same changes** and the approval
  line reads "same changes, new commit".
- Different changes: "Approval on an older commit", with "changes differ" on the approval.
- Cannot tell (GitHub no longer has the commit, the comparison lists 300 or more files, or a
  binary file differs): reported as an approval on an older commit, with no claim either way.

A rebased approval is still **not** counted as an approval of the final commit: the label
helps a reviewer decide where to look, the rule stays strict. To gate CI only on code that
really changed after review, use `--fail-on changed-after-approval` instead of
`stale-approval`. The check costs one API call per older approved commit plus one per PR,
and only for PRs that have such approvals.

### Configuration: `.provex.toml`

```toml
use_default_rules = true    # keep built-in rules (default true)
include_merges = false      # include merge commits in local mode (default false)

[notes]
ref = "ai"                  # refs/notes/ai; skipped silently if absent
pattern = "(?i)assisted"    # optional; default: any note counts

[[rules]]
name = "agent-account"
type = "author"             # matched against "Name <email>" (and GitHub login in PR mode)
pattern = "(?i)acme-agent"

[[rules]]
name = "internal-assistant"
type = "trailer"
keys = ["Assisted-By"]      # optional; default Co-Authored-By, Assisted-By, Generated-By
pattern = "(?i)acme-assistant"
```

Patterns are Python regular expressions. Unknown keys, invalid regexes and duplicate rule
names are rejected with an error rather than ignored.

## What it does NOT detect

- AI use that leaves no trace: pasted chat output, IDE autocomplete, or agents configured not
  to add trailers. **No flag does not mean no AI.**
- Whether a review was *meaningful*. An approval is recorded, not judged.
- Review outside GitHub pull requests (pair programming, other platforms, meetings).
- Commits pushed directly to a branch, in PR mode. Use local mode to see those.
- Historical check state. Checks are read when the report runs, not as they were at merge.
- Code quality, security or licence issues.

## Privacy

All analysis runs on your machine or your CI runner. **Data stays local except for the GitHub
API calls you explicitly enable** by setting `GITHUB_TOKEN`. Those go only to the configured
GitHub API host (pagination links to any other host are refused). provex sends no telemetry and
makes no LLM or other network calls.

The token is read only from the environment, never from the command line (that would leak it
into shell history and process lists). It is never printed or logged, including in error
messages. Remote URLs, which can embed credentials, are never printed either. Reports name
the repository by `owner/name` or directory name, not by absolute local path.

### Token permissions

Read-only is enough. In GitHub Actions:

```yaml
permissions:
  contents: read
  pull-requests: read
  checks: read
  statuses: read
```

A fine-grained personal token needs read access to *Contents*, *Pull requests*, *Commit
statuses* and *Checks* on the repository. PR mode makes about five API calls per merged PR.

## GitHub Action

```yaml
name: provex
on:
  schedule: [{cron: "17 6 1 * *"}]   # monthly
  workflow_dispatch:
permissions:
  contents: read
  pull-requests: read
  checks: read
  statuses: read
jobs:
  evidence:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0              # full history; shallow clones miss commits
      - uses: plamen-nedyalkov/provex@v0.7.0
        with:
          since: "2026-11-01"         # default: 30 days before today
          until: "2026-11-30"         # default: today (UTC)
          format: md
          base: main                  # only PRs merged into main; omit for all branches
          fail-on: not-approved,ai-unreviewed
          license-key: ${{ secrets.PROVEX_LICENSE_KEY }}   # Team plan; omit on Free
```

The report is uploaded as the workflow artifact `provex-report`, even when a `--fail-on` flag
fails the job. With `format: md` it is also shown in the job summary; use `format: html` for a
report to download and open in a browser. Inputs: `since`, `until`, `format`, `fail-on`, `token` (default
`github.token`), plus optional `base`, `mode`, `artifact-name` and `license-key`.

### Verifying a report

Every report written to a file gets a `FILE.sha256` file next to it, in the format
`sha256sum` uses, and the hash is printed (`provex: sha256 ...`). The GitHub Action uploads both
files and writes the hash to the job log and summary, which GitHub keeps with the workflow run.
To check that a report you were given is the one that run produced:

```bash
sha256sum -c provex-report.html.sha256              # Linux, macOS: shasum -a 256 -c
```

```powershell
(Get-FileHash provex-report.html -Algorithm SHA256).Hash   # Windows; compare with the run
```

A hash proves a file is unchanged only when compared with a copy kept somewhere the sender
cannot edit, such as the workflow run's log. It is not a signature.

## Limitations

- **Detection is heuristic.** It depends on tools and people leaving machine-readable traces,
  and on rules matching them. Expect both false negatives (untraced AI use) and occasional
  false positives (a pattern matching an unrelated name).
- **Commit metadata is not authenticated.** Trailers, author names and notes can be added,
  removed or forged by anyone with push access. provex does not verify signatures.
- **Commit authors are known only by GitHub login.** A commit whose email is not linked to a
  GitHub account cannot be attributed, so its author is not excluded from "independent"
  approvals. Humans credited only via `Co-authored-by` trailers are not treated as authors.
- **Check results are current, not historical**, and the dates are UTC days.
- **The GitHub API caps PR commit listings at 250.** Larger PRs get a warning, and AI
  detection for them may be incomplete.
- The report is **supporting evidence, not a compliance certification**.

## Development

```bash
python -m pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

Tests build throwaway git repositories and mock the GitHub API with `respx`. They make no
network calls.

## Changelog

**0.7.0**: tells rebases apart from code that changed after review.
- For each approval on an older commit, provex compares that commit's changes with the merged
  changes. A match is labelled **Rebased after approval, same changes**; otherwise the approval
  says "changes differ". A rebased approval still does not count as an approval of the final
  commit. See [Rebased pull requests](#rebased-pull-requests).
- New `--fail-on changed-after-approval`: fail only when the code really changed after an
  approval (or cannot be compared). `stale-approval` is unchanged.
- CSV and JSON gain `rebased_same_changes`; JSON approvals gain `same_changes`; the summary
  counts rebased PRs.

**0.6.0**: stricter, checkable review evidence. Existing command lines and workflows keep
working; JSON and CSV only gain fields.
- An approval counts as independent only if the reviewer belongs to the repository (owner,
  organization member or collaborator). On public repositories anyone can submit an approving
  review; those are now listed as "no repository access" and not counted.
- Approvals record when they were submitted. An approval given after the merge is not counted.
- `--base BRANCH` (Action input `base`) limits the report to pull requests merged into one
  branch, e.g. `main`.
- PR numbers, titles and commit IDs link to GitHub in Markdown and HTML reports.
- Every report file gets a `.sha256` file; the Action writes the hash to the job summary.
- HTML report colours meet WCAG AA contrast in the light and dark themes.
- Team plan: the first month is free; support email in [COMMERCIAL.md](COMMERCIAL.md).

**0.5.1**: the project moved to `plamen-nedyalkov/provex`. Use
`uses: plamen-nedyalkov/provex@v0.5.1` in workflows; links in reports point to the new address.

**0.5.0**
- Redesigned HTML report. A one-line verdict ("7 of 11 pull requests need attention") with a
  coverage bar, then pull requests split into *Needs attention* and *Clean*. Each row has five
  columns (status, pull request, review, checks, AI) instead of fifteen, so nothing scrolls
  sideways; every field is still shown. Reviews say who approved and whether it was on the final
  commit. On phones each row becomes a card. Markdown, CSV and JSON output is unchanged.

**0.4.0**
- New `--format html`: a self-contained, printable web report with summary cards and colour-coded
  findings. It contains no JavaScript and its Content-Security-Policy blocks all network loads.

**0.3.1**: shorter action description for the GitHub Marketplace listing.

**0.3.0**: first source-available release.
- Licensing: free for personal use and public repositories; provex Team ($20/month per
  organization) for commercial use on private repositories. Reports show a short license notice
  unless a license key is set.
- Four-eyes review evidence: the PR opener and every commit author count as authors; only an
  approval on the final head commit by a human who authored none of the change is independent.
- `self_approved` (approved by an author) is reported separately from `self_merged` (merged by
  an author), with the `self-merged-unapproved` flag.
- PRs with no checks are counted as "No checks reported" (`no-checks` flag), not as failed.

## License

provex is **source-available, not open source**. It is licensed under the
[PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0)
with an additional permission for any use on public repositories. Commercial use on private
repositories requires a [provex Team](#pricing) license. Selling or redistributing provex
commercially is not permitted. See [LICENSE](LICENSE) and [COMMERCIAL.md](COMMERCIAL.md).
