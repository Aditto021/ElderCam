"""SQLite storage for events, per-minute activity, and login sessions."""
from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import DATA_DIR, MEDIA_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    track_id INTEGER,
    zone TEXT,
    snapshot TEXT,
    clip TEXT,
    status TEXT NOT NULL DEFAULT 'open',      -- open | acknowledged | resolved | false_alarm
    handled_by TEXT,
    handled_ts REAL,
    escalated INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS activity (
    minute INTEGER PRIMARY KEY,                -- unix time // 60
    seconds REAL, present REAL, people INTEGER,
    standing REAL, sitting REAL, lying REAL, in_bed REAL, movement REAL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, username TEXT NOT NULL, expires REAL NOT NULL
);
"""

EVENT_FIELDS = ["id", "ts", "type", "severity", "title", "message", "track_id", "zone", "snapshot", "clip",
                "status", "handled_by", "handled_ts", "escalated", "notes"]


class Store:
    def __init__(self, path: Path = DATA_DIR / "eldercam.db"):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def _exec(self, sql: str, args=()):
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _query(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ------------------------------------------------------------------ events
    def add_event(self, ts, type_, severity, title, message, track_id=None, zone=None) -> int:
        cur = self._exec("INSERT INTO events (ts, type, severity, title, message, track_id, zone) "
                         "VALUES (?,?,?,?,?,?,?)", (ts, type_, severity, title, message, track_id, zone))
        return int(cur.lastrowid)

    def update_event(self, event_id: int, **fields) -> None:
        fields = {k: v for k, v in fields.items() if k in EVENT_FIELDS and k != "id"}
        if fields:
            cols = ", ".join(f"{k} = ?" for k in fields)
            self._exec(f"UPDATE events SET {cols} WHERE id = ?", (*fields.values(), event_id))

    def get_event(self, event_id: int) -> dict | None:
        rows = self._query("SELECT * FROM events WHERE id = ?", (event_id,))
        return rows[0] if rows else None

    def list_events(self, day: str | None = None, severity: str | None = None, type_: str | None = None,
                    status: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
        where, args = [], []
        if day:
            start = datetime.fromisoformat(day).timestamp()
            where.append("ts >= ? AND ts < ?")
            args += [start, start + 86400]
        for col, val in (("severity", severity), ("type", type_), ("status", status)):
            if val:
                where.append(f"{col} = ?")
                args.append(val)
        sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
        return self._query(sql, (*args, limit, offset))

    def open_critical(self) -> list[dict]:
        return self._query("SELECT * FROM events WHERE severity = 'critical' AND status = 'open' ORDER BY ts DESC")

    # ------------------------------------------------------------------ activity
    def add_activity(self, minute: int, stats: dict) -> None:
        self._exec("INSERT OR REPLACE INTO activity VALUES (?,?,?,?,?,?,?,?,?)", (
            minute, stats.get("seconds", 0), stats.get("present", 0), stats.get("people", 0),
            stats.get("standing", 0), stats.get("sitting", 0), stats.get("lying", 0),
            stats.get("in_bed", 0), stats.get("movement", 0)))

    def daily_report(self, day: str) -> dict:
        start = datetime.fromisoformat(day)
        t0 = int(start.timestamp())
        rows = self._query("SELECT * FROM activity WHERE minute >= ? AND minute < ?", (t0 // 60, (t0 + 86400) // 60))
        hours = [{"hour": h, "present": 0.0, "movement": 0.0, "standing": 0.0, "sitting": 0.0,
                  "lying": 0.0, "in_bed": 0.0, "seconds": 0.0} for h in range(24)]
        for r in rows:
            h = datetime.fromtimestamp(r["minute"] * 60).hour
            for key in ("present", "movement", "standing", "sitting", "lying", "in_bed", "seconds"):
                hours[h][key] += r[key] or 0
        totals = {k: round(sum(h[k] for h in hours) / 60, 1)
                  for k in ("present", "standing", "sitting", "lying", "in_bed", "seconds")}
        for h in hours:
            h["movement"] = round(h["movement"] / h["present"], 4) if h["present"] else 0
            for k in ("present", "standing", "sitting", "lying", "in_bed", "seconds"):
                h[k] = round(h[k] / 60, 1)  # minutes
        events = self._query("SELECT type, severity, COUNT(*) AS n FROM events WHERE ts >= ? AND ts < ? "
                             "AND status != 'false_alarm' AND type != 'manual_test' GROUP BY type, severity",
                             (t0, t0 + 86400))
        lying_floor = round(max(totals["lying"] - totals["in_bed"], 0), 1)
        night_rows = [r for r in rows if datetime.fromtimestamp(r["minute"] * 60).hour < 7
                      or datetime.fromtimestamp(r["minute"] * 60).hour >= 22]
        active_hours = [h["hour"] for h in hours if h["present"] and h["movement"] > 0.02]
        return {
            "date": day,
            "minutes": totals,
            "lying_outside_bed": lying_floor,
            "night_in_bed": round(sum(r["in_bed"] or 0 for r in night_rows) / 60, 1),
            "hours": hours,
            "events": events,
            "falls": sum(e["n"] for e in events if e["type"] in ("fall", "on_floor")),
            "alerts": sum(e["n"] for e in events if e["severity"] in ("critical", "warning")),
            "first_active": f"{active_hours[0]:02d}:00" if active_hours else None,
            "last_active": f"{active_hours[-1]:02d}:00" if active_hours else None,
            "monitored_minutes": totals["seconds"],
        }

    def range_report(self, days: int = 7) -> list[dict]:
        today = date.today()
        out = []
        for i in range(days - 1, -1, -1):
            d = (today - timedelta(days=i)).isoformat()
            r = self.daily_report(d)
            out.append({k: r[k] for k in ("date", "minutes", "falls", "alerts", "lying_outside_bed", "night_in_bed")})
        return out

    # ------------------------------------------------------------------ sessions
    def add_session(self, token: str, username: str, ttl: float) -> None:
        self._exec("INSERT INTO sessions VALUES (?,?,?)", (token, username, time.time() + ttl))

    def get_session(self, token: str) -> str | None:
        rows = self._query("SELECT username, expires FROM sessions WHERE token = ?", (token,))
        if rows and rows[0]["expires"] > time.time():
            return rows[0]["username"]
        return None

    def delete_session(self, token: str) -> None:
        self._exec("DELETE FROM sessions WHERE token = ?", (token,))

    def delete_user_sessions(self, username: str) -> None:
        self._exec("DELETE FROM sessions WHERE username = ?", (username,))

    # ------------------------------------------------------------------ housekeeping
    def cleanup(self, retention_days: int) -> None:
        cutoff = time.time() - retention_days * 86400
        self._exec("UPDATE events SET snapshot = NULL, clip = NULL WHERE ts < ?", (cutoff,))
        self._exec("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        self._exec("DELETE FROM activity WHERE minute < ?", (int(time.time() - 365 * 86400) // 60,))
        if MEDIA_DIR.exists():
            cutoff_day = (date.today() - timedelta(days=retention_days)).isoformat()
            for folder in MEDIA_DIR.iterdir():
                if folder.is_dir() and folder.name < cutoff_day:
                    shutil.rmtree(folder, ignore_errors=True)
