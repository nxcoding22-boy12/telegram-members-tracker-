import csv
import io
import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = "tracker.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_iso_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tracked_chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                default_days INTEGER DEFAULT 30,
                added_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS members (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                username TEXT DEFAULT '',
                joined_at TEXT NOT NULL,
                expires_at TEXT,
                status TEXT DEFAULT 'active',
                PRIMARY KEY (chat_id, user_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS invite_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                invite_link TEXT NOT NULL UNIQUE,
                label TEXT DEFAULT '',
                duration_days INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def register_chat(chat_id: int, title: str, default_days: int = 30):
    now = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO tracked_chats (chat_id, title, default_days, added_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title
            """,
            (chat_id, title, default_days, now),
        )
        conn.commit()


def update_chat_default_days(chat_id: int, default_days: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE tracked_chats SET default_days = ? WHERE chat_id = ?",
            (int(default_days), chat_id),
        )
        conn.commit()


def list_chats():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tracked_chats ORDER BY title").fetchall()]


def get_chat(chat_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tracked_chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return dict(row) if row else None


def save_invite_link(chat_id: int, invite_link: str, duration_days: int, label: str = ""):
    now = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO invite_links (chat_id, invite_link, label, duration_days, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(invite_link) DO UPDATE SET
                label = excluded.label,
                duration_days = excluded.duration_days
            """,
            (chat_id, invite_link, label, duration_days, now),
        )
        conn.commit()


def get_invite_link_days(invite_link: str):
    if not invite_link:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT duration_days FROM invite_links WHERE invite_link = ?",
            (invite_link,),
        ).fetchone()
        return int(row["duration_days"]) if row else None


def upsert_member_join(
    chat_id: int,
    user_id: int,
    full_name: str,
    username: str = "",
    custom_days=None,
):
    now_dt = datetime.now(timezone.utc)
    if custom_days is not None:
        days = int(custom_days)
    else:
        chat = get_chat(chat_id)
        days = chat["default_days"] if chat else 30

    exp_str = None if days <= 0 else (now_dt + timedelta(days=days)).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO members (chat_id, user_id, full_name, username, joined_at, expires_at, status)
            VALUES (?, ?, ?, ?, ?, ?, 'active')
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                full_name = excluded.full_name,
                username = excluded.username,
                joined_at = excluded.joined_at,
                expires_at = excluded.expires_at,
                status = 'active'
            """,
            (chat_id, user_id, full_name, username, now_dt.isoformat(), exp_str),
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
    now_dt = datetime.now(timezone.utc)
    soon_dt = now_dt + timedelta(days=7)
    with get_conn() as conn:
        all_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM members WHERE chat_id = ? ORDER BY joined_at DESC",
                (chat_id,),
            ).fetchall()
        ]

    active_count = 0
    lifetime_count = 0
    expired_count = 0
    left_count = 0
    expiring_soon = []
    all_active = []
    pending_list = []

    for m in all_rows:
        status = m.get("status") or "active"
        if status != "active":
            left_count += 1
            pending_list.append({**m, "reason": "Left"})
            continue

        if not m["expires_at"]:
            lifetime_count += 1
            all_active.append(m)
        else:
            exp_dt = _parse_iso_utc(m["expires_at"])
            if exp_dt > now_dt:
                active_count += 1
                all_active.append(m)
                if exp_dt <= soon_dt:
                    expiring_soon.append(m)
            else:
                expired_count += 1
                pending_list.append({**m, "reason": "Expired"})

    return {
        "total": len(all_rows),
        "active": active_count,
        "lifetime": lifetime_count,
        "expired": expired_count,
        "left": left_count,
        "expiring_7d": expiring_soon,
        "all_active": all_active,
        "pending": pending_list,
    }


def export_members_csv(chat_id: int) -> bytes:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT user_id, full_name, username, joined_at, expires_at, status FROM members WHERE chat_id = ?",
            (chat_id,),
        ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["user_id", "full_name", "username", "joined_at", "expires_at", "status"])
    for r in rows:
        writer.writerow(
            [
                r["user_id"],
                r["full_name"],
                r["username"],
                r["joined_at"],
                r["expires_at"] or "LIFETIME",
                r["status"],
            ]
        )
    return buf.getvalue().encode("utf-8")
    
