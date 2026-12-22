"""Almacenamiento persistente SQLite con upsert por ID de Gmail (sin duplicados)."""

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from config import BASE_DIR

DB_FILE = BASE_DIR / "emails.db"


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_FILE), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Crea las tablas si no existen."""
    with _get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS emails (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL DEFAULT '',
                from_raw TEXT NOT NULL DEFAULT '',
                from_name TEXT NOT NULL DEFAULT '',
                from_email TEXT NOT NULL DEFAULT '',
                to_raw TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL DEFAULT '(Sin asunto)',
                snippet TEXT NOT NULL DEFAULT '',
                body_text TEXT NOT NULL DEFAULT '',
                body_html TEXT NOT NULL DEFAULT '',
                date TEXT NOT NULL DEFAULT '',
                internal_date_ms INTEGER NOT NULL DEFAULT 0,
                is_read INTEGER NOT NULL DEFAULT 1,
                labels_json TEXT NOT NULL DEFAULT '[]',
                category TEXT NOT NULL DEFAULT '',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                message_id_header TEXT NOT NULL DEFAULT '',
                sales_category TEXT NOT NULL DEFAULT '',
                sales_priority INTEGER NOT NULL DEFAULT 9,
                sales_reason TEXT NOT NULL DEFAULT '',
                sales_label_id TEXT NOT NULL DEFAULT '',
                sales_label_name TEXT NOT NULL DEFAULT '',
                draft_reply TEXT NOT NULL DEFAULT '',
                draft_status TEXT NOT NULL DEFAULT 'none',
                parse_error TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_emails_date ON emails(internal_date_ms DESC)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.commit()


def upsert_emails(records: list[dict[str, Any]]) -> dict[str, int]:
    """Inserta o actualiza correos por id único de Gmail. Devuelve conteo de nuevos y actualizados."""
    init_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    added = 0
    updated = 0

    with _get_conn() as conn:
        existing_ids = {
            row["id"] for row in conn.execute("SELECT id FROM emails").fetchall()
        }

        for r in records:
            is_new = r["id"] not in existing_ids
            if is_new:
                added += 1
            else:
                updated += 1

            conn.execute(
                """
                INSERT INTO emails (
                    id, thread_id, from_raw, from_name, from_email, to_raw,
                    subject, snippet, body_text, body_html, date, internal_date_ms,
                    is_read, labels_json, category, attachments_json, message_id_header,
                    sales_category, sales_priority, sales_reason, sales_label_id,
                    sales_label_name, draft_reply, draft_status, parse_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    thread_id = excluded.thread_id,
                    from_raw = excluded.from_raw,
                    from_name = excluded.from_name,
                    from_email = excluded.from_email,
                    to_raw = excluded.to_raw,
                    subject = excluded.subject,
                    snippet = excluded.snippet,
                    body_text = CASE WHEN excluded.body_text != '' THEN excluded.body_text ELSE emails.body_text END,
                    body_html = CASE WHEN excluded.body_html != '' THEN excluded.body_html ELSE emails.body_html END,
                    date = excluded.date,
                    internal_date_ms = excluded.internal_date_ms,
                    is_read = excluded.is_read,
                    labels_json = excluded.labels_json,
                    category = excluded.category,
                    attachments_json = excluded.attachments_json,
                    message_id_header = excluded.message_id_header,
                    sales_category = CASE WHEN excluded.sales_category != '' THEN excluded.sales_category ELSE emails.sales_category END,
                    sales_priority = CASE WHEN excluded.sales_category != '' THEN excluded.sales_priority ELSE emails.sales_priority END,
                    sales_reason = CASE WHEN excluded.sales_reason != '' THEN excluded.sales_reason ELSE emails.sales_reason END,
                    sales_label_id = CASE WHEN excluded.sales_label_id != '' THEN excluded.sales_label_id ELSE emails.sales_label_id END,
                    sales_label_name = CASE WHEN excluded.sales_label_name != '' THEN excluded.sales_label_name ELSE emails.sales_label_name END,
                    parse_error = excluded.parse_error,
                    updated_at = excluded.updated_at
                """,
                (
                    r["id"],
                    r.get("threadId", ""),
                    r.get("from", ""),
                    r.get("from_name", ""),
                    r.get("from_email", ""),
                    r.get("to", ""),
                    r.get("subject", "(Sin asunto)"),
                    r.get("snippet", ""),
                    r.get("body_text", ""),
                    r.get("body_html", ""),
                    r.get("date", ""),
                    int(r.get("internal_date_ms", 0) or 0),
                    1 if r.get("is_read", True) else 0,
                    json.dumps(r.get("labels", []), ensure_ascii=False),
                    r.get("category", ""),
                    json.dumps(r.get("attachments", []), ensure_ascii=False),
                    r.get("message_id_header", ""),
                    r.get("sales_category", ""),
                    int(r.get("sales_priority", 9) or 9),
                    r.get("sales_reason", ""),
                    r.get("sales_label_id", ""),
                    r.get("sales_label_name", ""),
                    r.get("draft_reply", ""),
                    r.get("draft_status", "none"),
                    r.get("parse_error", ""),
                    now_iso,
                ),
            )
        conn.commit()
    return {"nuevos_agregados": added, "actualizados": updated}


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "threadId": row["thread_id"],
        "from": row["from_raw"],
        "from_name": row["from_name"],
        "from_email": row["from_email"],
        "to": row["to_raw"],
        "subject": row["subject"],
        "snippet": row["snippet"],
        "body_text": row["body_text"],
        "body_html": row["body_html"],
        "date": row["date"],
        "internal_date_ms": row["internal_date_ms"],
        "is_read": bool(row["is_read"]),
        "labels": json.loads(row["labels_json"] or "[]"),
        "category": row["category"],
        "attachments": json.loads(row["attachments_json"] or "[]"),
        "message_id_header": row["message_id_header"],
        "sales_category": row["sales_category"],
        "sales_priority": row["sales_priority"],
        "sales_reason": row["sales_reason"],
        "sales_label_id": row["sales_label_id"],
        "sales_label_name": row["sales_label_name"],
        "draft_reply": row["draft_reply"],
        "draft_status": row["draft_status"],
        "parse_error": row["parse_error"],
        "updated_at": row["updated_at"],
    }


def query_emails(
    search: str = "",
    is_read: bool | None = None,
    category: str = "",
    sales_category: str = "",
    page: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Devuelve correos sincronizados ordenados por date DESC (por defecto TODOS)."""
    init_db()
    clauses = []
    params: list[Any] = []

    if is_read is not None:
        clauses.append("is_read = ?")
        params.append(1 if is_read else 0)
    if category:
        clauses.append("LOWER(category) = LOWER(?)")
        params.append(category)
    if sales_category:
        clauses.append("UPPER(sales_category) = UPPER(?)")
        params.append(sales_category)
    if search:
        like = f"%{search}%"
        clauses.append(
            "(from_raw LIKE ? OR to_raw LIKE ? OR subject LIKE ? OR snippet LIKE ? OR body_text LIKE ?)"
        )
        params.extend([like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with _get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM emails {where_sql}", params
        ).fetchone()["c"]

        sql = f"SELECT * FROM emails {where_sql} ORDER BY internal_date_ms DESC, date DESC"
        q_params = list(params)
        if limit is not None and limit > 0:
            offset = ((page or 1) - 1) * limit
            sql += " LIMIT ? OFFSET ?"
            q_params.extend([limit, max(0, offset)])

        rows = conn.execute(sql, q_params).fetchall()
    return {
        "total": total,
        "emails": [_row_to_dict(r) for r in rows],
    }


def get_email_by_id(message_id: str) -> dict[str, Any] | None:
    init_db()
    with _get_conn() as conn:
        row = conn.execute("SELECT * FROM emails WHERE id = ?", (message_id,)).fetchone()
    return _row_to_dict(row) if row else None


def update_email_draft(message_id: str, draft_reply: str, draft_status: str) -> None:
    init_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    with _get_conn() as conn:
        conn.execute(
            "UPDATE emails SET draft_reply = ?, draft_status = ?, updated_at = ? WHERE id = ?",
            (draft_reply, draft_status, now_iso, message_id),
        )
        conn.commit()


def set_sync_meta(key: str, value: Any) -> None:
    init_db()
    raw = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    with _get_conn() as conn:
        conn.execute(
            "INSERT INTO sync_meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, raw),
        )
        conn.commit()


def get_sync_meta(key: str, default: Any = None) -> Any:
    init_db()
    with _get_conn() as conn:
        row = conn.execute("SELECT value FROM sync_meta WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return row["value"]


def count_emails() -> int:
    init_db()
    with _get_conn() as conn:
        return conn.execute("SELECT COUNT(*) AS c FROM emails").fetchone()["c"]
