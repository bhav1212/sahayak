from __future__ import annotations

import csv
import imaplib
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from xml.etree.ElementTree import ParseError

import httpx
from defusedxml.common import DefusedXmlException

from .actions import Action, DeskError
from .services import destination, execute


def action_summary(history):
    """Export only the three public fields from the local action log."""
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["Created (UTC)", "Action", "Decision"])
    for row in history:
        if row["state"] != "pending":
            writer.writerow([row["created"], row["kind"], row["state"]])
    return stream.getvalue()


class Desk:
    def __init__(self, home: Path):
        self.home = home
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = home / "desk.sqlite3"
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS actions (
                id TEXT PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                kind TEXT NOT NULL, fields TEXT NOT NULL, reason TEXT NOT NULL,
                target TEXT NOT NULL, state TEXT DEFAULT 'pending', result TEXT DEFAULT '')""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def propose(self, action: Action) -> str:
        key = uuid4().hex
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO actions(id,kind,fields,reason,target) VALUES (?,?,?,?,?)",
                (
                    key,
                    action.kind,
                    json.dumps(action.fields),
                    action.reason,
                    destination(action.kind),
                ),
            )
        return key

    def rows(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute("SELECT * FROM actions ORDER BY rowid DESC")
            ]

    def decide(self, key: str, approve: bool) -> str:
        with closing(self.connect()) as db, db:
            changed = db.execute(
                "UPDATE actions SET state=? WHERE id=? AND state='pending'",
                ("executing" if approve else "declined", key),
            )
            if changed.rowcount != 1:
                raise DeskError("Already decided or not found. Refresh the action log.")
            row = db.execute("SELECT * FROM actions WHERE id=?", (key,)).fetchone()
        if not approve:
            return "Declined; nothing was executed."
        action = Action(row["kind"], json.loads(row["fields"]), row["reason"])
        try:
            if destination(action.kind) != row["target"]:
                raise DeskError(
                    "Destination changed. Submit a new request to review it."
                )
            result = execute(self.home, action, key)
        except (
            DeskError,
            httpx.HTTPError,
            imaplib.IMAP4.error,
            OSError,
            ValueError,
            KeyError,
            ParseError,
            DefusedXmlException,
        ) as exc:
            detail = (
                str(exc)
                if isinstance(exc, DeskError)
                else (
                    f"{type(exc).__name__}: check service configuration and destination before retrying."
                )
            )
            with closing(self.connect()) as db, db:
                db.execute(
                    "UPDATE actions SET state='failed',result=? WHERE id=?",
                    (detail, key),
                )
            raise DeskError(detail) from exc
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE actions SET state='done',result=? WHERE id=?", (result, key)
            )
        return result
