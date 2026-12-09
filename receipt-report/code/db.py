from hashlib import sha256
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def connection():
    path = Path(os.getenv("RECEIPT_DB", Path(__file__).parent / "data" / "receipts.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize():
    with connection() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS ledger_users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS receipts (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                image BLOB NOT NULL,
                media_type TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                status TEXT NOT NULL,
                ocr_text TEXT,
                suggestion TEXT,
                error TEXT,
                merchant TEXT,
                receipt_date TEXT,
                amount_cents INTEGER,
                category TEXT
            );
            CREATE INDEX IF NOT EXISTS receipts_owner_date
                ON receipts(user_id, receipt_date);
        """)
        conn.execute("BEGIN IMMEDIATE")
        for identity in ("user1", "user2", "user3"):
            conn.execute(
                "INSERT OR IGNORE INTO ledger_users(id, name, name_key) VALUES (?, ?, ?)",
                (identity, identity, identity),
            )
        legacy = conn.execute("""
            SELECT DISTINCT receipts.user_id FROM receipts
            LEFT JOIN ledger_users ON ledger_users.id=receipts.user_id
            WHERE ledger_users.id IS NULL ORDER BY receipts.user_id
        """).fetchall()
        for row in legacy:
            identity = row["user_id"]
            name = identity
            while conn.execute("SELECT 1 FROM ledger_users WHERE name_key=?", (name.casefold(),)).fetchone():
                name += "（旧）"
            conn.execute("INSERT INTO ledger_users(id, name, name_key) VALUES (?, ?, ?)",
                         (identity, name, name.casefold()))
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(receipts)")}
        for name, definition in (
            ("currency", "TEXT NOT NULL DEFAULT 'CNY'"),
            ("image_hash", "TEXT"),
            ("duplicate_of", "TEXT"),
            ("ocr_confidence", "REAL"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE receipts ADD COLUMN {name} {definition}")
        for row in conn.execute("SELECT id, image FROM receipts WHERE image_hash IS NULL"):
            conn.execute("UPDATE receipts SET image_hash=? WHERE id=?",
                         (sha256(row["image"]).hexdigest(), row["id"]))
        conn.execute("CREATE INDEX IF NOT EXISTS receipts_owner_hash ON receipts(user_id, image_hash)")
        conn.execute("""
            UPDATE receipts SET status='failed', error='服务中断，请重新上传或手动录入'
            WHERE status='running'
        """)
