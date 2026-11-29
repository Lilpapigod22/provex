"""HTML report: self-contained, escaped, compact, and still showing every field."""

import dataclasses
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest

from provex.cli import main
from provex.html_report import pr_findings, render_html, severity
from provex.models import Approval
from provex.report import DISCLAIMER, LICENSE_NOTICE, PRICING_URL, render
from tests.conftest import GitRepo
from tests.test_report import HEAD, OLD, commit, commit_report, pr, pr_report, sample_prs

VOID = {"meta", "br", "hr", "img", "link", "input"}


class Collector(HTMLParser):
    """Records tag balance, table headers, hrefs and anything that would load a resource."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.headers: list[str] = []
        self.hrefs: list[str] = []
        self.loaders: list[str] = []
        self._in_th = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = dict(attrs)
        if tag in ("script", "link", "iframe", "object", "embed", "img"):
            self.loaders.append(tag)
        if "src" in names:
            self.loaders.append(f"{tag}[src]")
        if tag == "a" and names.get("href"):
            self.hrefs.append(str(names["href"]))
        if tag == "th":
            self._in_th = True
            self.headers.append("")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "th":
            self._in_th = False
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}> (open: {self.stack[-3:]})")
            return
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self._in_th:
            self.headers[-1] += data


def parse(html: str) -> Collector:
    c = Collector()
    c.feed(html)
    c.close()
    return c


class TestStructure:
    def test_self_contained_and_well_formed(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert html.startswith("<!DOCTYPE html>")
        # Attribute values are entity-encoded; browsers decode them before applying the CSP.
        assert "Content-Security-Policy" in html and "default-src 'none'" in unescape(html)
        doc = parse(html)
        assert doc.errors == [] and doc.stack == []
        assert doc.loaders == []  # nothing that could fetch a resource
        assert "@import" not in html and "url(" not in html
        assert set(doc.hrefs) <= {PRICING_URL}

    def test_compact_columns(self) -> None:
        doc = parse(render_html(pr_report(*sample_prs())))
        cols = ["Status", "Pull request", "Review", "Checks", "AI"]
        assert doc.headers == cols * 2  # "Needs attention" and "Clean" tables

    def test_commit_columns(self) -> None:
        doc = parse(render_html(commit_report(commit(HEAD, True))))
        assert doc.headers == ["Commit", "Change", "AI"]

    def test_every_cell_is_labelled_for_mobile(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert html.count("<td ") == html.count('data-label="') == 4 * 5

    def test_dates_are_short_with_full_value_on_hover(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert '<time title="2026-11-12T09:00:00Z">2026-11-12 09:00</time>' in html

    def test_render_dispatches_html(self) -> None:
        report = pr_report(*sample_prs())
        assert render(report, "html") == render_html(report)


class TestFindings:
    def test_clean_pr_has_no_findings(self) -> None:
        assert pr_findings(pr(1)) == []
        assert severity([]) == "good"

    def test_findings_worst_first(self) -> None:
        third = sample_prs()[2]
        assert [text for text, _ in pr_findings(third)] == [
            "No independent approval",
            "Approved by its author",
            "Checks failed or pending",
            "Approval on an older commit",
        ]
        assert severity(pr_findings(third)) == "bad"

    def test_warning_only(self) -> None:
        stale = pr(5, stale_approval=True, approvals=(Approval("bob", HEAD), Approval("eve", OLD)))
        assert pr_findings(stale) == [("Approval on an older commit", "warn")]
        assert severity(pr_findings(pr(6, checks_passed=None))) == "warn"


class TestContent:
    def test_verdict_and_summary(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert '<span class="n v-bad">2</span> of 4 pull requests need attention.' in html
        assert "2 of 4 (50%) were approved on their final commit" in html
        assert '<div class="n">1</div><div class="l">Checks failed or pending</div>' in html
        assert 'class="chip k-bad">✕ Failed / pending<' in html  # PR #3
        assert 'class="chip k-warn">None reported<' in html  # PR #4
        assert 'class="chip k-warn">Approval on an older commit<' in html
        assert DISCLAIMER in html

    def test_attention_rows_listed_before_clean_rows(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        order = [html.index(f'class="num">#{n}<') for n in (3, 4, 1, 2)]
        assert order == sorted(order)
        assert html.index("Needs attention") < html.index(">Clean <")

    def test_every_field_is_shown(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert "also committed: <b>veselin</b>" in html  # commit author
        assert "merged by <b>alice</b> (an author)" in html  # self-merged
        assert f"head <code>{HEAD[:12]}</code>" in html
        assert "<code>trailer:copilot</code>" in html  # matched rule
        assert "on older <code>bbbbbbb</code>" not in html  # bob authored a commit of #3 ...
        assert '✕ <span class="who">bob</span> · an author of this PR' in html  # ... so flagged
        assert '✓ <span class="who">bob</span> · on final commit' in html
        assert "No approvals" in html

    def test_reviewer_without_access_is_explained(self) -> None:
        outsider = pr(
            5,
            approvals=(Approval("mallory", HEAD, association="FIRST_TIME_CONTRIBUTOR"),),
            approved_by_other=False,
        )
        html = render_html(pr_report(outsider))
        assert "mallory</span> · no repository access (first time contributor), not counted" in html
        assert "No independent approval" in html

    def test_approval_time_and_late_approval(self) -> None:
        on_time = Approval("bob", HEAD, submitted_at="2026-11-12T08:30:00Z")
        late = Approval("carol", HEAD, submitted_at="2026-11-12T10:00:00Z", after_merge=True)
        html = render_html(pr_report(pr(7, approvals=(on_time, late))))
        assert (
            'on final commit · <time title="2026-11-12T08:30:00Z">2026-11-12 08:30</time>' in html
        )
        assert 'carol</span> · approved after merge <time title="2026-11-12T10:00:00Z">' in html

    def test_target_branch_shown(self) -> None:
        html = render_html(pr_report(pr(8, base_ref="main")))
        assert "into <b>main</b>" in html

    def test_links_to_pull_request_and_commits(self) -> None:
        url = "https://github.com/acme/widgets/pull/12"
        stale = pr(12, url=url, approvals=(Approval("bob", OLD),), stale_approval=True)
        html = render_html(pr_report(stale))
        assert f'<a href="{url}" rel="noopener noreferrer"><span class="num">#12</span>' in html
        assert f'href="https://github.com/acme/widgets/commit/{HEAD}"' in html
        assert f'href="https://github.com/acme/widgets/commit/{OLD}"' in html
        assert parse(html).loaders == []  # links navigate; nothing is loaded

    def test_no_link_without_a_url(self) -> None:
        html = render_html(pr_report(pr(13)))
        assert '<div class="t"><span class="num">#13</span>' in html
        assert "/commit/" not in html

    def test_rebased_after_approval(self) -> None:
        rebased = pr(
            14,
            url="https://github.com/acme/widgets/pull/14",
            approvals=(Approval("bob", OLD, same_changes=True),),
            stale_approval=True,
            approved_by_other=False,
        )
        html = render_html(pr_report(rebased))
        assert 'class="chip k-info">Rebased after approval, same changes<' in html
        assert "Approval on an older commit<" not in html.split("How to read")[1].split("</dl>")[1]
        assert (
            '<div class="v-info">↻ <span class="who">bob</span> · same changes, new commit '
            f'<a href="https://github.com/acme/widgets/commit/{OLD}"' in html
        )
        assert '<div class="l">...of which rebased, same changes</div>' in html
        assert "No independent approval" in html  # the rule stays strict

    def test_changed_after_approval_says_so(self) -> None:
        changed = pr(15, approvals=(Approval("eve", OLD, same_changes=False),), stale_approval=True)
        html = render_html(pr_report(changed))
        assert ", changes differ</div>" in html
        assert 'class="chip k-warn">Approval on an older commit<' in html

    def test_all_clean(self) -> None:
        html = render_html(pr_report(pr(1), pr(2)))
        assert 'All <span class="n">2</span> pull requests have a clean review record.' in html
        assert "Needs attention" not in html

    def test_untrusted_text_is_escaped(self) -> None:
        evil = pr(9, title='<script>alert(1)</script> & "quoted" <img src=x onerror=y>')
        html = render_html(pr_report(evil))
        assert "<script>" not in html and "<img" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;quoted&quot;" in html
        assert parse(html).loaders == []

    def test_flagged_rows_are_marked(self) -> None:
        html = render_html(pr_report(*sample_prs(), fail_on=("stale-approval",)))
        assert "Fail-on (stale-approval): FAILED" in html
        assert html.count(' flagged"') == 1
        assert "fails gate: stale-approval" in html

    def test_license_notice_links_to_pricing(self) -> None:
        report = pr_report(*sample_prs())
        html = render_html(report)
        assert f'<a href="{PRICING_URL}"' in html and "provex Team license" in html
        licensed = render_html(dataclasses.replace(report, licensed=True))
        assert LICENSE_NOTICE not in licensed and PRICING_URL not in licensed

    def test_local_mode_and_empty(self) -> None:
        html = render_html(commit_report(commit(HEAD, True), commit(OLD, False)))
        assert '<span class="n">1</span> of 2 commits are marked AI-assisted.' in html
        assert "Local commit mode has no review data" in html
        assert "<code>trailer:claude</code>" in html
        empty = render_html(commit_report())
        assert "No changes found in this period." in empty
        assert "No commits found in this period." in empty
        no_prs = render_html(pr_report())
        assert "No pull requests were merged in this period." in no_prs
        assert parse(no_prs).errors == []


def test_cli_writes_html(repo: GitRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_API_URL", "PROVEX_LICENSE_KEY"):
        monkeypatch.delenv(var, raising=False)
    repo.commit("Add x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    out = tmp_path / "report.html"
    code = main(
        [
            "report",
            "--repo",
            str(repo.path),
            "--since",
            "2026-11-01",
            "--until",
            "2026-11-30",
            "--format",
            "html",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>") and "AI-assisted" in html
    assert parse(html).errors == []
