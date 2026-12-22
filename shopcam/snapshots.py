"""Persistent camera stills, independent of the recorder's capture and render loops."""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3
import unicodedata
from uuid import uuid4


def snapshot_name(value):
    if (not isinstance(value, str) or len(value) > 100
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)):
        raise ValueError("Enter a snapshot name of up to 100 characters.")
    return value.strip()


class Snapshots:
    def __init__(self, root):
        self.path = root / "snapshots.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA auto_vacuum = FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS snapshots (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, captured_at TEXT NOT NULL, jpeg BLOB NOT NULL
            )""")

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return closing(db)

    def add(self, name, jpeg):
        identifier = str(uuid4())
        captured = datetime.now(timezone.utc).isoformat()
        with self.connect() as db, db:
            db.execute("INSERT INTO snapshots VALUES (?, ?, ?, ?)", (identifier, name, captured, jpeg))
        return identifier

    def library(self):
        with self.connect() as db:
            rows = db.execute("""SELECT id, name, captured_at, length(jpeg) AS size
                FROM snapshots ORDER BY captured_at DESC, id DESC""")
            return [dict(row) for row in rows]

    def usage(self):
        with self.connect() as db:
            return db.execute("SELECT coalesce(sum(length(jpeg)), 0) FROM snapshots").fetchone()[0]

    def get(self, identifier):
        with self.connect() as db:
            return db.execute("SELECT * FROM snapshots WHERE id = ?", (identifier,)).fetchone()

    def rename(self, identifier, name):
        with self.connect() as db, db:
            return db.execute("UPDATE snapshots SET name = ? WHERE id = ?", (name, identifier)).rowcount

    def delete(self, identifier):
        with self.connect() as db, db:
            return db.execute("DELETE FROM snapshots WHERE id = ?", (identifier,)).rowcount
