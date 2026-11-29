"""Self-contained HTML report.

One file, no JavaScript, no external fonts, images or stylesheets. A Content-Security-Policy
meta tag forbids the page from loading anything, so opening a report never makes a network
request. Every value is HTML-escaped: PR titles on public repositories are attacker-controlled.

The HTML view is for people: instead of one column per field (the Markdown/CSV/JSON layout),
each row answers "is this change OK, and if not, why?" in five columns, and rows that need
attention are listed first. Every field of the record is still shown.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from html import escape
from typing import Literal

from provex import __version__
from provex.models import CommitRecord, PullRequestRecord
from provex.report import (
    LICENSE_NOTICE,
    PRICING_URL,
    Report,
    _iso,
    limitations,
    row_label,
)

Tone = Literal["good", "warn", "bad", "info", "muted"]

_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'"
)

_CSS = """
:root{color-scheme:dark;--bg:#0a0e1a;--panel:#111729;--panel2:#0d1324;--line:#232c44;
--soft:#1a2238;--text:#e9edf5;--dim:#a9b4c8;--mute:#8a95ab;--good:#34d399;--warn:#fbbf24;
--bad:#f87171;--info:#8b93ff;--good-bg:rgba(52,211,153,.12);--warn-bg:rgba(251,191,36,.12);
--bad-bg:rgba(248,113,113,.12);--info-bg:rgba(139,147,255,.14);--mute-bg:rgba(124,135,158,.12)}
@media (prefers-color-scheme: light){:root{color-scheme:light;--bg:#f5f6fa;--panel:#ffffff;
--panel2:#f9fafc;--line:#e1e5ee;--soft:#eef1f6;--text:#101624;--dim:#4a5568;--mute:#636d7e;
--good:#047857;--warn:#8f5b07;--bad:#b91c1c;--info:#4f46e5;--good-bg:#e7f6ef;--warn-bg:#fdf3dc;
--bad-bg:#fdecec;--info-bg:#eceefe;--mute-bg:#f0f2f6}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);-webkit-font-smoothing:antialiased;
font:15px/1.55 system-ui,-apple-system,"Segoe UI",Inter,Roboto,Helvetica,Arial,sans-serif;
font-variant-numeric:tabular-nums}
.wrap{max-width:1200px;margin:0 auto;padding:40px 28px 64px}
code{font:12.5px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--dim)}
a{color:var(--info)}
.brand{display:flex;align-items:center;gap:10px;color:var(--dim);font-weight:700;font-size:15px;
letter-spacing:.2px}
.mark{width:28px;height:28px;border-radius:8px;display:grid;place-items:center;color:#0a0e1a;
font-weight:900;background:linear-gradient(135deg,#34d399,#6366f1)}
h1{margin:16px 0 2px;font-size:28px;line-height:1.2;letter-spacing:-.4px}
h2{font-size:17px;margin:40px 0 12px;display:flex;align-items:center;gap:10px}
h2 .count{font-size:12px;font-weight:700;color:var(--dim);background:var(--soft);
border-radius:999px;
padding:1px 9px}
.lead{color:var(--dim);margin:0}
.meta{display:flex;flex-wrap:wrap;gap:6px 22px;margin:14px 0 0;padding:0;font-size:13px}
.meta div{display:flex;gap:6px}.meta dt{color:var(--mute)}.meta dd{margin:0;color:var(--dim)}
.hero{margin-top:28px;background:var(--panel);border:1px solid var(--line);border-radius:16px;
padding:22px 24px}
.verdict{font-size:22px;font-weight:750;letter-spacing:-.2px;margin:0}
.verdict .n{font-size:30px}
.hero .sub{margin:4px 0 0}
.bar{display:flex;height:10px;border-radius:999px;overflow:hidden;background:var(--soft);
margin:18px 0 10px}
.bar span{display:block;height:100%}
.legend{display:flex;flex-wrap:wrap;gap:6px 20px;font-size:13px;color:var(--dim)}
.legend span::before{content:"";display:inline-block;width:9px;height:9px;border-radius:3px;
margin-right:7px;vertical-align:0;background:currentColor}
.legend b{color:var(--text)}
.s-good{background:var(--good)}.s-warn{background:var(--warn)}.s-bad{background:var(--bad)}
.l-good::before{color:var(--good)}.l-warn::before{color:var(--warn)}.l-bad::before{color:var(--bad)}
.legend .l-good::before{background:var(--good)}.legend .l-warn::before{background:var(--warn)}
.legend .l-bad::before{background:var(--bad)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;
margin-top:12px}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:11px 14px}
.tile .n{font-size:22px;font-weight:800;line-height:1.15}
.tile .l{font-size:12.5px;color:var(--dim);margin-top:2px;line-height:1.35}
.t-good .n{color:var(--good)}.t-warn .n{color:var(--warn)}.t-bad .n{color:var(--bad)}
.t-info .n{color:var(--info)}.t-muted .n{color:var(--mute)}
.banner{margin-top:14px;border-radius:12px;padding:12px 16px;border:1px solid var(--line);
background:var(--panel);font-size:14px}
.banner b{margin-right:6px}
.banner.bad{border-color:var(--bad);background:var(--bad-bg)}
.banner.good{border-color:var(--good);background:var(--good-bg)}
.banner.warn{border-color:var(--warn);background:var(--warn-bg)}
.note{color:var(--dim);font-size:14px}
table{width:100%;border-collapse:separate;border-spacing:0;background:var(--panel);
border:1px solid var(--line);border-radius:14px;font-size:14px}
th{position:sticky;top:0;z-index:1;background:var(--panel2);text-align:left;font-size:11.5px;
font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:var(--mute);padding:10px 14px;
border-bottom:1px solid var(--line);white-space:nowrap}
th:first-child{border-top-left-radius:14px}th:last-child{border-top-right-radius:14px}
td{padding:13px 14px;border-top:1px solid var(--soft);vertical-align:top}
tbody tr:first-child td{border-top:0}
tbody tr:hover td{background:var(--panel2)}
td:first-child{border-left:3px solid transparent}
tr.r-bad td:first-child{border-left-color:var(--bad)}
tr.r-warn td:first-child{border-left-color:var(--warn)}
tr.r-good td:first-child{border-left-color:var(--good)}
tr.r-info td:first-child{border-left-color:var(--info)}
.c-status{width:215px}.c-review{width:235px}.c-checks{width:150px}.c-ai{width:150px}
.c-sha{width:130px}
.t{font-weight:600;line-height:1.4;overflow-wrap:anywhere}
.t a,.sub a,.rev a{color:inherit;text-decoration:underline;text-decoration-color:var(--line);
text-underline-offset:3px}
.t a:hover,.sub a:hover,.rev a:hover{text-decoration-color:currentColor}
a:focus-visible{outline:2px solid var(--info);outline-offset:2px;border-radius:3px}
.num{color:var(--mute);font-weight:700;margin-right:6px}
.sub{color:var(--mute);font-size:12.5px;margin-top:3px;line-height:1.5}
.sub b{color:var(--dim);font-weight:600}time{white-space:nowrap}
.stack{display:flex;flex-direction:column;align-items:flex-start;gap:5px}
.chip{display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;
font-size:12px;font-weight:650;line-height:1.5;white-space:nowrap}
.k-good{color:var(--good);background:var(--good-bg)}.k-warn{color:var(--warn);background:var(--warn-bg)}
.k-bad{color:var(--bad);background:var(--bad-bg)}.k-info{color:var(--info);background:var(--info-bg)}
.k-muted{color:var(--mute);background:var(--mute-bg)}
.gate{font-size:11.5px;color:var(--bad);font-weight:700}
.rev{font-size:13px;line-height:1.45}
.rev .who{font-weight:600}
.v-info{color:var(--info)}.v-good{color:var(--good)}.v-warn{color:var(--warn)}.v-bad{color:var(--bad)}.v-muted{color:var(--mute)}
.dash{color:var(--mute)}
.empty{padding:28px;text-align:center;color:var(--mute);background:var(--panel);
border:1px solid var(--line);border-radius:14px}
details.help{margin-top:14px;background:var(--panel);border:1px solid var(--line);
border-radius:12px;
padding:10px 16px;font-size:14px;color:var(--dim)}
details.help summary{cursor:pointer;color:var(--text);font-weight:600}
details.help dl{display:grid;grid-template-columns:max-content 1fr;gap:6px 16px;margin:12px 0 4px}
details.help dt{white-space:nowrap}details.help dd{margin:0}
ul.lim{color:var(--dim);padding-left:20px;font-size:14px}ul.lim li{margin:5px 0}
footer{margin-top:36px;padding-top:16px;border-top:1px solid var(--line);color:var(--mute);
font-size:13px}
@media (max-width:760px){.wrap{padding:24px 14px 48px}h1{font-size:23px}
table,thead,tbody,tr,td{display:block;width:auto}thead{display:none}
table{background:none;border:0}
tbody tr{background:var(--panel);border:1px solid var(--line);border-radius:12px;margin-bottom:10px;
overflow:hidden}
tbody tr:hover td{background:none}
td{border-top:1px solid var(--soft);padding:10px 14px}td:first-child{border-top:0;border-left:0}
tr.r-bad{border-left:3px solid var(--bad)}tr.r-warn{border-left:3px solid var(--warn)}
tr.r-good{border-left:3px solid var(--good)}tr.r-info{border-left:3px solid var(--info)}
td::before{content:attr(data-label);display:block;font-size:11px;font-weight:700;letter-spacing:.6px;
text-transform:uppercase;color:var(--mute);margin-bottom:4px}
.c-status,.c-review,.c-checks,.c-ai,.c-sha{width:auto}td.none{display:none}}
@media print{:root{color-scheme:light;--bg:#fff;--panel:#fff;--panel2:#fff;--line:#cfd5df;
--soft:#e3e7ee;--text:#111;--dim:#374151;--mute:#5b6473;--good:#047857;--warn:#92400e;
--bad:#b91c1c;--info:#4338ca;--good-bg:#fff;--warn-bg:#fff;--bad-bg:#fff;--info-bg:#fff;
--mute-bg:#fff}
.wrap{max-width:none;padding:0}th{position:static}tr{break-inside:avoid}
.chip{border:1px solid currentColor}details.help{display:none}
.bar span{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""

_TONE_RANK: dict[Tone, int] = {"bad": 3, "warn": 2, "good": 1, "info": 0, "muted": 0}


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def _chip(text: str, tone: Tone) -> str:
    return f'<span class="chip k-{tone}">{_e(text)}</span>'


def _time(value: str) -> str:
    short = value[:16].replace("T", " ") if len(value) >= 16 else value
    return f'<time title="{_e(value)}">{_e(short)}</time>'


def _link(url: str | None, body: str) -> str:
    """Wrap already-escaped ``body`` in a link when ``url`` is a plain https address."""
    if not url or not url.startswith("https://"):
        return body
    return f'<a href="{_e(url)}" rel="noopener noreferrer">{body}</a>'


def _commit_url(p: PullRequestRecord, sha: str) -> str | None:
    return f"{p.repo_url}/commit/{sha}" if p.repo_url and sha else None


def _td(css: str, label: str, body: str) -> str:
    return f'<td class="{css}" data-label="{_e(label)}">{body}</td>'


def _pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "0%"


# --- pull requests --------------------------------------------------------------------------


def pr_findings(p: PullRequestRecord) -> list[tuple[str, Tone]]:
    """What is wrong with a PR, worst first. An empty list means a clean four-eyes record."""
    found: list[tuple[str, Tone]] = []
    if not p.approved_by_other:
        found.append(("No independent approval", "bad"))
    if p.self_approved:
        found.append(("Approved by its author", "bad"))
    if p.checks_passed is False:
        found.append(("Checks failed or pending", "bad"))
    if p.stale_approval and p.rebased_same_changes:
        found.append(("Rebased after approval, same changes", "info"))
    elif p.stale_approval:
        found.append(("Approval on an older commit", "warn"))
    if p.checks_passed is None:
        found.append(("No checks reported", "warn"))
    return found


def severity(findings: Iterable[tuple[str, Tone]]) -> Tone:
    worst: Tone = "good"
    for _, tone in findings:
        if _TONE_RANK[tone] > _TONE_RANK[worst]:
            worst = tone
    return worst


def _pr_status(findings: list[tuple[str, Tone]], gate_hits: list[str]) -> str:
    chips = [_chip(text, tone) for text, tone in findings] or [_chip("✓ Clean", "good")]
    if gate_hits:
        chips.append(f'<span class="gate">fails gate: {_e(", ".join(gate_hits))}</span>')
    return f'<div class="stack">{"".join(chips)}</div>'


def _pr_main(p: PullRequestRecord) -> str:
    merged_by = f"merged by <b>{_e(p.merged_by)}</b>" if p.merged_by else "merged by <b>unknown</b>"
    if p.self_merged:
        merged_by += " (an author)"
    parts = [f"by <b>{_e(p.author)}</b>", merged_by, _time(p.merged_at)]
    sub = " · ".join(parts)
    extra = []
    others = [c for c in p.commit_authors if c.lower() != p.author.lower()]
    if others:
        extra.append("also committed: " + ", ".join(f"<b>{_e(c)}</b>" for c in others))
    if p.base_ref:
        extra.append(f"into <b>{_e(p.base_ref)}</b>")
    head = _link(_commit_url(p, p.head_sha), f"<code>{_e(p.head_sha[:12])}</code>")
    extra.append(f"head {head}")
    title = f'<span class="num">#{_e(p.number)}</span>{_e(p.title)}'
    return (
        f'<div class="t">{_link(p.url, title)}</div>'
        f'<div class="sub">{sub}</div><div class="sub">{" · ".join(extra)}</div>'
    )


def _pr_review(p: PullRequestRecord) -> str:
    if not p.approvals:
        return '<span class="v-muted">No approvals</span>'
    authors = {a.lower() for a in (p.author, *p.commit_authors) if a}
    lines = []
    for a in p.approvals:
        who = f'<span class="who">{_e(a.reviewer)}</span>'
        if a.is_bot:
            lines.append(f'<div class="v-muted">{who} · bot, not counted</div>')
        elif a.reviewer.lower() in authors:
            lines.append(f'<div class="v-bad">✕ {who} · an author of this PR</div>')
        elif a.after_merge:
            when = f" {_time(a.submitted_at)}" if a.submitted_at else ""
            lines.append(f'<div class="v-bad">✕ {who} · approved after merge{when}</div>')
        elif not a.has_access:
            role = (a.association or "unknown").lower().replace("_", " ")
            lines.append(
                f'<div class="v-bad">✕ {who} · no repository access ({_e(role)}), not counted</div>'
            )
        elif a.commit_id == p.head_sha:
            when = f" · {_time(a.submitted_at)}" if a.submitted_at else ""
            lines.append(f'<div class="v-good">✓ {who} · on final commit{when}</div>')
        elif a.same_changes is True:
            lines.append(
                f'<div class="v-info">↻ {who} · same changes, new commit '
                f"{_link(_commit_url(p, a.commit_id), f'<code>{_e(a.commit_id[:7])}</code>')}</div>"
            )
        elif a.same_changes is False:
            lines.append(
                f'<div class="v-warn">◷ {who} · on older '
                f"{_link(_commit_url(p, a.commit_id), f'<code>{_e(a.commit_id[:7])}</code>')}"
                ", changes differ</div>"
            )
        else:
            lines.append(
                f'<div class="v-warn">◷ {who} · on older '
                f"{_link(_commit_url(p, a.commit_id), f'<code>{_e(a.commit_id[:7])}</code>')}</div>"
            )
    return f'<div class="rev">{"".join(lines)}</div>'


def _checks(value: bool | None) -> str:
    if value is True:
        return _chip("✓ Passed", "good")
    if value is False:
        return _chip("✕ Failed / pending", "bad")
    return _chip("None reported", "warn")


def _ai(ai: bool, rule: str | None) -> str:
    if not ai:
        return '<span class="dash">—</span>'
    rule_html = f'<div class="sub"><code>{_e(rule)}</code></div>' if rule else ""
    return _chip("AI-assisted", "info") + rule_html


_PR_HEAD = (
    '<table><thead><tr><th class="c-status">Status</th><th>Pull request</th>'
    '<th class="c-review">Review</th><th class="c-checks">Checks</th><th class="c-ai">AI</th>'
    "</tr></thead><tbody>"
)


def _pr_row(p: PullRequestRecord, gate_hits: list[str]) -> str:
    findings = pr_findings(p)
    cls = f"r-{severity(findings)}" + (" flagged" if gate_hits else "")
    return (
        f'<tr class="{cls}">'
        + _td("c-status", "Status", _pr_status(findings, gate_hits))
        + _td("c-pr", "Pull request", _pr_main(p))
        + _td("c-review", "Review", _pr_review(p))
        + _td("c-checks", "Checks", _checks(p.checks_passed))
        + _td("c-ai" if p.ai_assisted else "c-ai none", "AI", _ai(p.ai_assisted, p.matched_rule))
        + "</tr>"
    )


def _pr_section(title: str, rows: list[str]) -> list[str]:
    if not rows:
        return []
    return [
        f'<h2>{_e(title)} <span class="count">{len(rows)}</span></h2>',
        _PR_HEAD,
        *rows,
        "</tbody></table>",
    ]


# --- commits --------------------------------------------------------------------------------

_COMMIT_HEAD = (
    '<table><thead><tr><th class="c-sha">Commit</th><th>Change</th><th class="c-ai">AI</th>'
    "</tr></thead><tbody>"
)


def _commit_row(c: CommitRecord, gate_hits: list[str]) -> str:
    # Local mode has no review data, so no row is "clean": only AI and gate hits are marked.
    tone = "bad" if gate_hits else ("info" if c.ai_assisted else "plain")
    cls = f"r-{tone}" + (" flagged" if gate_hits else "")
    gate = f'<div class="gate">fails gate: {_e(", ".join(gate_hits))}</div>' if gate_hits else ""
    main = (
        f'<div class="t">{_e(c.subject)}</div>'
        f'<div class="sub">by <b>{_e(c.author)}</b> · {_time(c.date)}</div>{gate}'
    )
    return (
        f'<tr class="{cls}">'
        + _td("c-sha", "Commit", f"<code>{_e(c.sha[:12])}</code>")
        + _td("c-pr", "Change", main)
        + _td("c-ai" if c.ai_assisted else "c-ai none", "AI", _ai(c.ai_assisted, c.matched_rule))
        + "</tr>"
    )


# --- summary --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Tile:
    label: str
    value: int
    tone_if_nonzero: Tone


def _tile(t: _Tile) -> str:
    tone: Tone = t.tone_if_nonzero if t.value else "muted"
    return (
        f'<div class="tile t-{tone}"><div class="n">{t.value}</div>'
        f'<div class="l">{_e(t.label)}</div></div>'
    )


def _hero_prs(report: Report) -> list[str]:
    prs = report.prs
    tones = [severity(pr_findings(p)) for p in prs]
    bad, warn = tones.count("bad"), tones.count("warn")
    good = len(prs) - bad - warn
    attention = bad + warn
    s = report.summary()
    if not prs:
        verdict = "No pull requests were merged in this period."
    elif attention == 0:
        verdict = f'All <span class="n">{len(prs)}</span> pull requests have a clean review record.'
    else:
        noun = "pull request needs" if attention == 1 else "pull requests need"
        verdict = (
            f'<span class="n v-{"bad" if bad else "warn"}">{attention}</span> of {len(prs)} '
            f"{noun} attention."
        )
    approved = s.approved_by_other or 0
    sub = (
        f"{approved} of {len(prs)} ({_pct(approved, len(prs))}) were approved on their final "
        "commit by someone who wrote none of the change."
    )
    out = ['<section class="hero">', f'<p class="verdict">{verdict}</p>']
    if prs:
        out.append(f'<p class="sub note">{_e(sub)}</p>')
        out.append('<div class="bar">')
        for tone, n in (("bad", bad), ("warn", warn), ("good", good)):
            if n:
                out.append(f'<span class="s-{tone}" style="width:{_pct(n, len(prs))}"></span>')
        out.append("</div>")
        out.append(
            '<div class="legend">'
            f'<span class="l-bad"><b>{bad}</b> with problems</span>'
            f'<span class="l-warn"><b>{warn}</b> with warnings</span>'
            f'<span class="l-good"><b>{good}</b> clean</span></div>'
        )
    out.append("</section>")
    tiles = [
        _Tile("Self-merged without independent approval", s.self_merged_unapproved or 0, "bad"),
        _Tile("Approved by one of its authors", s.self_approved or 0, "bad"),
        _Tile("Approval on an older commit", s.stale_approval or 0, "warn"),
        _Tile("...of which rebased, same changes", s.rebased_same_changes or 0, "info"),
        _Tile("Checks failed or pending", s.checks_not_passed or 0, "bad"),
        _Tile("No checks reported", s.checks_not_reported or 0, "warn"),
        _Tile("AI-assisted", s.ai_assisted, "info"),
        _Tile("AI-assisted without independent approval", s.ai_unreviewed or 0, "bad"),
    ]
    out += ['<section class="tiles">', *(_tile(t) for t in tiles), "</section>"]
    return out


def _hero_commits(report: Report) -> list[str]:
    s = report.summary()
    if not s.total:
        verdict = "No commits found in this period."
    else:
        verdict = (
            f'<span class="n">{s.ai_assisted}</span> of {s.total} commits are marked AI-assisted.'
        )
    return [
        '<section class="hero">',
        f'<p class="verdict">{verdict}</p>',
        '<p class="sub note">Local commit mode has no review data. Run with GITHUB_TOKEN set to '
        "report approvals and checks for each merged pull request.</p>",
        "</section>",
    ]


_HELP_PRS = (
    ("✓ Clean", "Approved on its final commit by a person who authored none of it; checks passed."),
    (
        "No independent approval",
        "No human who isn't an author and who belongs to the repository (owner, organization "
        "member or collaborator) approved the final commit. Bot approvals never count.",
    ),
    ("Approved by its author", "The PR opener or one of its commit authors approved it."),
    (
        "Approval on an older commit",
        "An approval was given before the last push, and the code changed (or could not be "
        "compared) since, so the final code may not be the code reviewed.",
    ),
    (
        "Rebased after approval, same changes",
        "Every approval is on an older commit whose changes match the merged ones exactly, "
        "typically a rebase. Shown so it can be told apart from code that changed after "
        "review; it still does not count as an approval of the final commit.",
    ),
    (
        "Checks failed / pending",
        "At least one status or check run on the final commit isn't green.",
    ),
    ("No checks reported", "The final commit has no statuses or check runs at all."),
)


def _help() -> str:
    rows = "".join(f"<dt>{_chip(k, _help_tone(k))}</dt><dd>{_e(v)}</dd>" for k, v in _HELP_PRS)
    return (
        f'<details class="help"><summary>How to read this report</summary><dl>{rows}</dl></details>'
    )


def _help_tone(key: str) -> Tone:
    if key.startswith("✓"):
        return "good"
    if key in ("Approval on an older commit", "No checks reported"):
        return "warn"
    if key.startswith("Rebased"):
        return "info"
    return "bad"


# --- page -----------------------------------------------------------------------------------


def render_html(report: Report) -> str:
    is_prs = report.mode == "prs"
    source = report.scope
    period = f"{report.since.isoformat()} to {report.until.isoformat()} (UTC, inclusive)"

    out: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{_e(_CSP)}">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta name="referrer" content="no-referrer">',
        f"<title>provex evidence report · {_e(report.repo)} · {_e(report.since)} to "
        f"{_e(report.until)}</title>",
        f'<style>{_CSS}</style></head><body><div class="wrap">',
        "<header>",
        '<div class="brand"><div class="mark">p</div>provex evidence report</div>',
        f"<h1>{_e(report.repo)}</h1>",
        f'<p class="lead">{_e(period)}</p>',
        '<dl class="meta">',
        f"<div><dt>Source</dt><dd>{_e(source)}</dd></div>",
        f"<div><dt>Generated</dt><dd>{_e(_iso(report.generated_at))}</dd></div>",
        f"<div><dt>Detection rules</dt><dd>{_e(report.rules_source)}</dd></div>",
        f"<div><dt>Tool</dt><dd>provex {_e(__version__)}</dd></div>",
        "</dl></header>",
    ]
    out += _hero_prs(report) if is_prs else _hero_commits(report)

    flagged = report.flagged()
    if report.fail_on:
        flags = ", ".join(report.fail_on)
        if flagged:
            labels = ", ".join(label for label, _ in flagged[:20])
            more = f" and {len(flagged) - 20} more" if len(flagged) > 20 else ""
            out.append(
                f'<div class="banner bad"><b>Fail-on ({_e(flags)}): FAILED</b>'
                f"{len(flagged)} row(s): {_e(labels)}{_e(more)}</div>"
            )
        else:
            out.append(
                f'<div class="banner good"><b>Fail-on ({_e(flags)}): passed</b>'
                "no rows raised these flags.</div>"
            )
    for warning in report.warnings:
        out.append(f'<div class="banner warn"><b>Warning:</b>{_e(warning)}</div>')

    hits = dict(flagged)
    if is_prs:
        out.append(_help())
        attention: list[str] = []
        clean: list[str] = []
        for p in report.prs:
            row = _pr_row(p, hits.get(row_label(p), []))
            (attention if pr_findings(p) else clean).append(row)
        if not report.prs:
            out.append(
                '<h2>Pull requests</h2><div class="empty">No changes found in this period.</div>'
            )
        out += _pr_section("Needs attention", attention)
        out += _pr_section("Clean", clean)
    else:
        out.append(f'<h2>Commits <span class="count">{len(report.commits)}</span></h2>')
        if not report.commits:
            out.append('<div class="empty">No changes found in this period.</div>')
        else:
            out.append(_COMMIT_HEAD)
            out += [_commit_row(c, hits.get(row_label(c), [])) for c in report.commits]
            out.append("</tbody></table>")

    out.append('<h2>Limitations</h2><ul class="lim">')
    out.extend(f"<li>{_e(item)}</li>" for item in limitations(report.mode))
    out.append("</ul>")

    footer = f"Generated by provex {_e(__version__)}."
    if not report.licensed:
        link = f'<a href="{_e(PRICING_URL)}" rel="noopener noreferrer">{_e(PRICING_URL)}</a>'
        notice = _e(LICENSE_NOTICE).replace(_e(PRICING_URL), link)
        footer += f" {notice}"
    out.append(f"<footer>{footer}</footer></div></body></html>")
    return "\n".join(out) + "\n"


__all__ = ["pr_findings", "render_html", "severity"]
