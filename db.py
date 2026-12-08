"""SQLite storage: message timing history, checks, ignore list."""
from __future__ import annotations

import json
import sqlite3
import time

from detector import Msg

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    guild INTEGER, uid INTEGER, ts REAL, channel INTEGER, digest TEXT,
    forwarded INTEGER, link INTEGER, offline INTEGER, ts_nonce INTEGER
);
CREATE INDEX IF NOT EXISTS messages_by_user ON messages(guild, uid, ts);
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild INTEGER, uid INTEGER, status TEXT, reason TEXT,
    code TEXT, created REAL, deadline REAL, solved_at REAL,
    attempts INTEGER DEFAULT 0, new_images INTEGER DEFAULT 0,
    delivered TEXT, msg_channel INTEGER, msg_id INTEGER, private_channel INTEGER,
    log_channel INTEGER, log_msg INTEGER,
    report TEXT, action TEXT, action_line TEXT, mod_note TEXT, quiet_until REAL
);
CREATE INDEX IF NOT EXISTS checks_by_user ON checks(guild, uid, created);
CREATE TABLE IF NOT EXISTS ignored (guild INTEGER, uid INTEGER, by INTEGER, at REAL, PRIMARY KEY (guild, uid));
CREATE TABLE IF NOT EXISTS watched (guild INTEGER, uid INTEGER, at REAL, PRIMARY KEY (guild, uid));
"""


class DB:
    def __init__(self, path: str):
        self.c = sqlite3.connect(path, isolation_level=None)
        self.c.row_factory = sqlite3.Row
        if path != ":memory:":
            self.c.execute("PRAGMA journal_mode=WAL")
        self.c.executescript(SCHEMA)

    # ---- messages

    def add_message(self, guild: int, uid: int, m: Msg):
        self.c.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
                       (guild, uid, m.ts, m.channel, m.digest, int(m.forwarded), int(m.link),
                        None if m.offline is None else int(m.offline), int(m.ts_nonce)))

    def messages(self, guild: int, uid: int, since: float) -> list[Msg]:
        rows = self.c.execute("SELECT * FROM messages WHERE guild=? AND uid=? AND ts>=? ORDER BY ts",
                              (guild, uid, since)).fetchall()
        return [Msg(ts=r["ts"], channel=r["channel"], digest=r["digest"], forwarded=bool(r["forwarded"]),
                    link=bool(r["link"]), offline=None if r["offline"] is None else bool(r["offline"]),
                    ts_nonce=bool(r["ts_nonce"])) for r in rows]

    def prune(self, older_than: float):
        self.c.execute("DELETE FROM messages WHERE ts<?", (older_than,))

    # ---- checks

    def new_check(self, guild: int, uid: int, code: str, deadline: float, report: dict) -> int:
        cur = self.c.execute(
            "INSERT INTO checks (guild, uid, status, code, created, deadline, report) VALUES (?,?,?,?,?,?,?)",
            (guild, uid, "pending", code, time.time(), deadline, json.dumps(report)))
        return cur.lastrowid

    def check(self, check_id: int) -> dict | None:
        r = self.c.execute("SELECT * FROM checks WHERE id=?", (check_id,)).fetchone()
        return self._row(r)

    def update(self, check_id: int, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = [json.dumps(v) if k == "report" else v for k, v in fields.items()]
        self.c.execute(f"UPDATE checks SET {cols} WHERE id=?", (*vals, check_id))

    def close_check(self, check_id: int, status: str, reason: str, **fields) -> bool:
        """Move a pending check to a final state. False if someone else got there first."""
        cols = "".join(f", {k}=?" for k in fields)
        cur = self.c.execute(f"UPDATE checks SET status=?, reason=?{cols} WHERE id=? AND status='pending'",
                             (status, reason, *fields.values(), check_id))
        return cur.rowcount == 1

    def pending(self, guild: int | None = None, uid: int | None = None) -> list[dict]:
        q, args = "SELECT * FROM checks WHERE status='pending'", []
        if guild is not None:
            q += " AND guild=?"
            args.append(guild)
        if uid is not None:
            q += " AND uid=?"
            args.append(uid)
        return [self._row(r) for r in self.c.execute(q, args).fetchall()]

    def history(self, guild: int, uid: int, limit: int = 20) -> list[dict]:
        rows = self.c.execute("SELECT * FROM checks WHERE guild=? AND uid=? ORDER BY created DESC LIMIT ?",
                              (guild, uid, limit)).fetchall()
        return [self._row(r) for r in rows]

    def recent(self, guild: int, limit: int = 10) -> list[dict]:
        rows = self.c.execute("SELECT * FROM checks WHERE guild=? ORDER BY created DESC LIMIT ?",
                              (guild, limit)).fetchall()
        return [self._row(r) for r in rows]

    def quiet_until(self, guild: int, uid: int) -> float:
        r = self.c.execute("SELECT MAX(quiet_until) FROM checks WHERE guild=? AND uid=?", (guild, uid)).fetchone()
        return r[0] or 0

    @staticmethod
    def _row(r) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        d["report"] = json.loads(d["report"] or "{}")
        return d

    # ---- ignore list / watch notes

    def ignore(self, guild: int, uid: int, by: int, on: bool = True):
        if on:
            self.c.execute("INSERT OR REPLACE INTO ignored VALUES (?,?,?,?)", (guild, uid, by, time.time()))
        else:
            self.c.execute("DELETE FROM ignored WHERE guild=? AND uid=?", (guild, uid))

    def is_ignored(self, guild: int, uid: int) -> bool:
        return self.c.execute("SELECT 1 FROM ignored WHERE guild=? AND uid=?", (guild, uid)).fetchone() is not None

    def watched_at(self, guild: int, uid: int) -> float:
        r = self.c.execute("SELECT at FROM watched WHERE guild=? AND uid=?", (guild, uid)).fetchone()
        return r[0] if r else 0

    def mark_watched(self, guild: int, uid: int):
        self.c.execute("INSERT OR REPLACE INTO watched VALUES (?,?,?)", (guild, uid, time.time()))
