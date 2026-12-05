import csv
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_PATH = Path("tracker.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                default_days INTEGER NOT NULL DEFAULT 30
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS members (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                joined_at TEXT NOT NULL,
                expires_at TEXT,
                PRIMARY KEY (chat_id, user_id)
            )
            """
        )
        conn.commit()


def register_chat(chat_id: int, title: str, default_days: int = 30):
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT default_days FROM chats WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        days_to_use = existing["default_days"] if existing else default_days
        conn.execute(
            """
            INSERT INTO chats (chat_id, title, default_days)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = excluded.title
            """,
            (chat_id, title, days_to_use),
        )
        conn.commit()


def get_chat(chat_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return dict(row) if row else None


def list_chats():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM chats ORDER BY title ASC").fetchall()
        return [dict(r) for r in rows]


def upsert_member_join(chat_id: int, user_id: int, full_name: str, username: str = ""):
    chat = get_chat(chat_id)
    default_days = chat["default_days"] if chat else 30
    now = datetime.now(timezone.utc)
    expires_at = None if default_days <= 0 else (now + timedelta(days=default_days)).isoformat()

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO members (chat_id, user_id, full_name, username, status, joined_at, expires_at)
            VALUES (?, ?, ?, ?, 'active', ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                full_name = excluded.full_name,
                username = excluded.username,
                status = 'active',
                joined_at = excluded.joined_at,
                expires_at = excluded.expires_at
            """,
            (chat_id, user_id, full_name, username, now.isoformat(), expires_at),
        )
        conn.commit()


def mark_member_left(chat_id: int, user_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE members SET status = 'left' WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        conn.commit()


def get_stats(chat_id: int):
    now = datetime.now(timezone.utc)
    soon = now + timedelta(days=7)

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM members
            WHERE chat_id = ? AND status = 'active'
            ORDER BY joined_at DESC
            """,
            (chat_id,),
        ).fetchall()

    all_active = [dict(r) for r in rows]
    lifetime = [m for m in all_active if not m["expires_at"]]
    timed = [m for m in all_active if m["expires_at"]]

    expiring_7d = []
    for m in timed:
        try:
            exp_dt = datetime.fromisoformat(m["expires_at"])
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if now <= exp_dt <= soon:
                expiring_7d.append(m)
        except ValueError:
            continue

    return {
        "active": len(all_active),
        "lifetime": len(lifetime),
        "expiring_7d": expiring_7d,
        "all_active": all_active,
    }


def export_members_csv(chat_id: int) -> bytes:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT user_id, full_name, username, status, joined_at, expires_at
            FROM members
            WHERE chat_id = ?
            ORDER BY joined_at DESC
            """,
            (chat_id,),
        ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["user_id", "full_name", "username", "status", "joined_at", "expires_at"])
    for r in rows:
        writer.writerow([r["user_id"], r["full_name"], r["username"], r["status"], r["joined_at"], r["expires_at"] or ""])

    return buf.getvalue().encode("utf-8")
    
