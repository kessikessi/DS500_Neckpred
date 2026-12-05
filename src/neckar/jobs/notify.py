"""Job ``neckar notify-feedback``: forward new feedback to the team as GitHub issues.

Runs every 15 minutes. Needs two settings in ``.env``

* ``NECKAR_GITHUB_REPO``, a PRIVATE repository only for feedback, for
  example ``kessikessi/DS500_Neckpred-feedback``
* ``NECKAR_GITHUB_TOKEN``, a fine-grained token for that one repository with
  the permission "Issues: Read and write" and nothing else

Without them the job does nothing and says so in ``ops.job_run``. The
messages stay in ``ops.feedback`` and can be read there.

Use a private repository: the dashboard promises that messages are not
published. As a second safeguard the issue never contains the e-mail address,
only whether one was given.
"""

from __future__ import annotations

import json
import os

import psycopg
import requests

from neckar.jobs.runs import job_run
from neckar.sources.base import USER_AGENT

CATEGORY_TITLES = {
    "forecast_wrong": "Vorhersage stimmt nicht",
    "page_broken": "Seite funktioniert nicht",
    "other": "Sonstiges",
}
MAX_PER_RUN = 20


def issue_for(row: tuple) -> dict:
    feedback_id, created_at, category, comment, has_email, context = row
    first_line = " ".join(comment.split())[:60]
    lines = [
        f"**Kategorie:** {CATEGORY_TITLES.get(category, category)}",
        f"**Eingegangen:** {created_at:%d.%m.%Y %H:%M} UTC",
        f"**E-Mail für Rückfragen angegeben:** {'ja (siehe ops.feedback)' if has_email else 'nein'}",
        "",
        "> " + comment.strip().replace("\n", "\n> "),
        "",
        "<details><summary>Angezeigte Vorhersage</summary>",
        "",
        "```json",
        json.dumps(context, ensure_ascii=False, indent=2),
        "```",
        "</details>",
        "",
        f"`ops.feedback.feedback_id = {feedback_id}`",
    ]
    return {"title": f"Feedback: {CATEGORY_TITLES.get(category, category)}: {first_line}", "body": "\n".join(lines)}


def post_issue(repo: str, token: str, issue: dict) -> str:
    response = requests.post(
        f"https://api.github.com/repos/{repo}/issues",
        json=issue,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": USER_AGENT, "X-GitHub-Api-Version": "2022-11-28"},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()["html_url"]


def run(conn: psycopg.Connection, poster=post_issue) -> int:
    repo, token = os.getenv("NECKAR_GITHUB_REPO", ""), os.getenv("NECKAR_GITHUB_TOKEN", "")
    with job_run(conn, "notify_feedback") as run_entry:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT feedback_id, created_at, category, comment, contact_email IS NOT NULL, context
                  FROM ops.feedback WHERE notified_at IS NULL ORDER BY feedback_id LIMIT %s
                """,
                (MAX_PER_RUN,),
            )
            pending = cur.fetchall()
        if not pending:
            run_entry.rows_written = 0
            return 0
        if not (repo and token):
            run_entry.rows_written = 0
            run_entry.message = f"{len(pending)} new message(s), not forwarded: NECKAR_GITHUB_REPO/TOKEN not set"
            return 0
        links = []
        for row in pending:
            links.append(poster(repo, token, issue_for(row)))
            with conn.cursor() as cur:
                cur.execute("UPDATE ops.feedback SET notified_at = now() WHERE feedback_id = %s", (row[0],))
            conn.commit()  # each forwarded message is marked at once, so a later failure never sends it twice
        run_entry.rows_written = len(links)
        run_entry.details = {"issues": links}
    return len(links)
