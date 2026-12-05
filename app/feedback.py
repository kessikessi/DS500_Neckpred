"""Feedback form logic: checks, spam protection and saving (no Dash imports).

What is stored in ``ops.feedback``
* category, comment and an optional e-mail address for questions
* context: the forecast shown at that moment (issue time, source, level)
* client_hash: a salted SHA-256 hash of the IP address, only to limit how
  many messages one client can send per hour. The IP itself is not stored.

Spam protection
* a hidden field ("website") that people never see but simple bots fill in.
  Such messages are acknowledged but not saved.
* at most ``PER_CLIENT_PER_HOUR`` messages per client and ``TOTAL_PER_HOUR``
  messages in total per hour

The dashboard's database user may only insert into ``ops.feedback`` and read
``client_hash`` and ``created_at`` for the rate limit. It cannot read the
messages. A pipeline job (``neckar notify-feedback``) forwards them to the team.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass

from app import config

logger = logging.getLogger(__name__)

CATEGORIES = {
    "forecast_wrong": "Die Vorhersage stimmt nicht",
    "page_broken": "Die Seite funktioniert nicht richtig",
    "other": "Sonstiges",
}
MIN_COMMENT, MAX_COMMENT, MAX_EMAIL = 3, 2000, 254
PER_CLIENT_PER_HOUR, TOTAL_PER_HOUR = 5, 50
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Result:
    ok: bool
    message: str


def validate(category: str | None, comment: str | None, email: str | None) -> str | None:
    """Return a German error message, or None if the input is fine."""
    if category not in CATEGORIES:
        return "Bitte eine Kategorie wählen."
    text = (comment or "").strip()
    if len(text) < MIN_COMMENT:
        return "Bitte beschreibt kurz, was nicht stimmt."
    if len(text) > MAX_COMMENT:
        return f"Der Kommentar ist zu lang (höchstens {MAX_COMMENT} Zeichen)."
    address = (email or "").strip()
    if address and (len(address) > MAX_EMAIL or not _EMAIL.match(address)):
        return "Die E-Mail-Adresse sieht nicht gültig aus. Sie ist freiwillig und kann auch leer bleiben."
    return None


def client_hash(ip: str) -> str:
    """Salted hash of the client's IP. The salt keeps the hash from being reversed by trying all IPs."""
    salt = os.getenv("NECKAR_FEEDBACK_SALT") or os.getenv("NECKAR_DB_PASSWORD", "neckar")
    return hashlib.sha256(f"{salt}|{ip}".encode()).hexdigest()


def submit(category: str | None, comment: str | None, email: str | None, honeypot: str | None,
           ip: str, context: dict | None) -> Result:
    """Check and save one message. Never raises: the page shows the returned message."""
    thanks = Result(True, "Danke! Die Meldung ist beim Projektteam angekommen.")
    if honeypot:
        return thanks  # a bot filled in the hidden field: pretend success, store nothing
    error = validate(category, comment, email)
    if error:
        return Result(False, error)

    import psycopg

    who = client_hash(ip)
    try:
        with psycopg.connect(**config.db_conninfo()) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FILTER (WHERE client_hash = %s), count(*)
                  FROM ops.feedback WHERE created_at > now() - interval '1 hour'
                """,
                (who,),
            )
            mine, total = cur.fetchone()
            if mine >= PER_CLIENT_PER_HOUR or total >= TOTAL_PER_HOUR:
                return Result(False, "Gerade sind schon viele Meldungen eingegangen. Bitte später erneut versuchen.")
            cur.execute(
                """
                INSERT INTO ops.feedback (category, comment, contact_email, context, client_hash)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (category, comment.strip(), (email or "").strip() or None, json.dumps(context or {}), who),
            )
    except Exception:  # noqa: BLE001  (the UI must never crash)
        logger.exception("Could not save feedback")
        return Result(False, "Die Meldung konnte gerade nicht gespeichert werden. Bitte später erneut versuchen.")
    return thanks
