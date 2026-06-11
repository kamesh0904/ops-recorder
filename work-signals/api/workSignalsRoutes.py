"""Work Signals API routes.

Exposes the full WorkSignal pipeline — sync, detect, store, and handoff —
as a clean REST API via FastAPI.

Mount this router in main.py:
    from api.workSignalsRoutes import router
    app.include_router(router, prefix="/work-signals")
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from detectors import githubSignalDetector, linearSignalDetector
from handoff.handoffPromptGenerator import generate_handoff
from integrations.githubClient import GitHubClient
from integrations.linearClient import LinearClient
from normalizers import githubNormalizer, linearNormalizer
from storage.workSignalStore import store
from models.workSignal import WorkSignal

router = APIRouter(tags=["work-signals"])


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------

class StatusUpdate(BaseModel):
    resolved: bool


class SyncResponse(BaseModel):
    status: str
    message: str


class HandoffResponse(BaseModel):
    id: str
    agent_handoff_prompt: str


# ---------------------------------------------------------------------------
# Background sync tasks
# ---------------------------------------------------------------------------

async def _sync_github() -> None:
    """Full GitHub sync pipeline: fetch → enrich → detect → normalize → store."""
    repo = os.getenv("GITHUB_REPO", "")
    if not repo:
        return

    client = GitHubClient()

    # ── Pull requests ───────────────────────────────────────────────────────
    prs = await client.fetch_pull_requests(repo)
    for pr in prs:
        head_sha = (pr.get("head") or {}).get("sha", "")
        pr_number = pr.get("number")

        # Enrich with review and check data the detector needs
        pr["_reviews"] = await client.fetch_pr_reviews(repo, pr_number) if pr_number else []
        pr["_check_runs"] = await client.fetch_pr_checks(repo, head_sha) if head_sha else {}

        result = githubSignalDetector.detect_pr(pr)
        if result:
            reason, priority = result
            signal = githubNormalizer.normalize_pr(pr, reason, priority)
            signal = generate_handoff(signal)
            store.save(signal)

    # ── Issues ──────────────────────────────────────────────────────────────
    issues = await client.fetch_issues(repo)
    for issue in issues:
        result = githubSignalDetector.detect_issue(issue)
        if result:
            reason, priority = result
            signal = githubNormalizer.normalize_issue(issue, reason, priority)
            signal = generate_handoff(signal)
            store.save(signal)


async def _sync_linear() -> None:
    """Full Linear sync pipeline: fetch → detect → normalize → store."""
    team_id = os.getenv("LINEAR_TEAM_ID", "")
    if not team_id:
        return

    client = LinearClient()
    issues = await client.fetch_issues(team_id)

    for issue in issues:
        result = linearSignalDetector.detect(issue)
        if result:
            reason, priority = result
            signal = linearNormalizer.normalize(issue, reason, priority)
            signal = generate_handoff(signal)
            store.save(signal)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("", response_model=list[WorkSignal])
async def get_all_signals() -> list[WorkSignal]:
    """Return all detected WorkSignals, sorted by priority then detection time."""
    return store.get_all()


@router.get("/{signal_id}", response_model=WorkSignal)
async def get_signal(signal_id: str) -> WorkSignal:
    """Return a single WorkSignal by its ID."""
    signal = store.get(signal_id)
    if signal is None:
        raise HTTPException(status_code=404, detail=f"Signal '{signal_id}' not found.")
    return signal


@router.post("/sync/github", response_model=SyncResponse)
async def sync_github(background_tasks: BackgroundTasks) -> SyncResponse:
    """Trigger a GitHub sync in the background.

    Fetches open PRs and issues from the configured repo, runs detectors,
    normalizes results, generates handoff prompts, and stores signals.
    Returns immediately — check ``GET /work-signals`` after a few seconds.
    """
    repo = os.getenv("GITHUB_REPO", "")
    if not repo:
        raise HTTPException(
            status_code=422,
            detail="GITHUB_REPO environment variable is not set.",
        )
    background_tasks.add_task(_sync_github)
    return SyncResponse(
        status="accepted",
        message=f"GitHub sync started for repo '{repo}'. Poll GET /work-signals for results.",
    )


@router.post("/sync/linear", response_model=SyncResponse)
async def sync_linear(background_tasks: BackgroundTasks) -> SyncResponse:
    """Trigger a Linear sync in the background.

    Fetches open issues for the configured team, runs detectors, normalizes
    results, generates handoff prompts, and stores signals.
    Returns immediately — check ``GET /work-signals`` after a few seconds.
    """
    team_id = os.getenv("LINEAR_TEAM_ID", "")
    if not team_id:
        raise HTTPException(
            status_code=422,
            detail="LINEAR_TEAM_ID environment variable is not set.",
        )
    background_tasks.add_task(_sync_linear)
    return SyncResponse(
        status="accepted",
        message=f"Linear sync started for team '{team_id}'. Poll GET /work-signals for results.",
    )


@router.post("/{signal_id}/generate-handoff", response_model=HandoffResponse)
async def generate_signal_handoff(signal_id: str) -> HandoffResponse:
    """(Re-)generate the agent handoff prompt for a specific signal.

    Useful for regenerating after a signal is updated, or for testing
    the prompt output without running a full sync.
    """
    signal = store.get(signal_id)
    if signal is None:
        raise HTTPException(status_code=404, detail=f"Signal '{signal_id}' not found.")

    updated = generate_handoff(signal)
    store.save(updated)

    return HandoffResponse(id=updated.id, agent_handoff_prompt=updated.agent_handoff_prompt)


@router.patch("/{signal_id}/status", response_model=dict[str, Any])
async def update_signal_status(signal_id: str, body: StatusUpdate) -> dict[str, Any]:
    """Mark a WorkSignal as resolved or re-open it.

    Args:
        signal_id: The signal ID to update.
        body:      JSON body with ``{ "resolved": true | false }``.
    """
    updated = store.update_resolved(signal_id, body.resolved)
    if not updated:
        raise HTTPException(status_code=404, detail=f"Signal '{signal_id}' not found.")
    return {"id": signal_id, "resolved": body.resolved, "status": "updated"}
