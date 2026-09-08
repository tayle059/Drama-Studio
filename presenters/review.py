"""Review workspace presentation without persistence or Gradio dependencies."""

from __future__ import annotations

import html
from typing import Any, Mapping, Sequence


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def render_review_issue_queue(
    issues: Sequence[Mapping[str, Any]] | None,
    *,
    approval: Mapping[str, Any] | None = None,
    approved: bool = False,
    empty: bool = False,
) -> str:
    """Render the exception-first Review surface and cut approval state."""
    if empty:
        return '<section class="story-package-card is-empty"><div><span>REVIEW QUEUE</span><h3>Create an episode first</h3><p>Finished shots and AI-found exceptions will appear here.</p></div></section>'
    approval = _mapping(approval)
    issue_rows = [item for item in (issues or []) if isinstance(item, Mapping)]
    if not issue_rows and approved:
        return '<section class="story-package-card is-approved"><div><span>CUT APPROVED</span><h3>No open review issues</h3><p>The current included shots match your approval. You can deliver the episode from Export.</p></div></section>'
    if not issue_rows and approval.get("approved_at") and not approved:
        return '<section class="story-package-card is-review"><div><span>REVIEW QUEUE · CHANGED</span><h3>Approve the cut again</h3><p>The included shots changed after the last approval. Review the current screening room, then approve the cut again.</p></div></section>'
    if not issue_rows:
        return '<section class="story-package-card is-review"><div><span>REVIEW QUEUE · READY</span><h3>Approve the cut when ready</h3><p>All included shots have finished takes and no saved exceptions. Review the screening room, then approve the cut.</p></div></section>'
    rows = []
    for item in issue_rows[:24]:
        severity = html.escape(str(item.get("severity", "medium")).upper())
        shot = html.escape(str(item.get("shot_id") or "Episode"))
        scene = html.escape(str(item.get("scene") or ""))
        issue = html.escape(str(item.get("issue") or "Needs attention"))
        fix = html.escape(str(item.get("fix") or "Review this item before approving the cut."))
        rows.append(
            f'<li><div><strong>{shot}</strong><span class="review-issue-scene">{scene}</span>'
            f'<span class="review-issue-severity">{severity}</span></div><p>{issue}</p><small>{fix}</small></li>'
        )
    approval_note = (
        "Resolve these items, then approve the cut."
        if not approved
        else "The cut changed after approval; resolve the current items and approve it again."
    )
    return (
        '<section class="review-issue-queue">'
        '<div class="review-issue-heading"><div><span>REVIEW BY EXCEPTION</span>'
        f'<h3>{len(issue_rows)} open issue(s)</h3><p>{html.escape(approval_note)}</p></div>'
        '<span class="review-issue-count">NEXT ACTION</span></div>'
        '<ol>' + "".join(rows) + "</ol></section>"
    )
