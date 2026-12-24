"""SQLite 数据库层：连接管理、建表、旧库自动升级。

整个项目只有两张表：
- ledger_users：账本用户（id、显示名 name、查重键 name_key）；
- receipts：票据（原图 BLOB + 识别结果 + 用户确认后的账目）。
数据库文件默认在 data/receipts.sqlite3，可用环境变量 RECEIPT_DB 改路径（测试时用临时目录）。
"""
from hashlib import sha256
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def connection():
    """提供一次数据库连接的上下文管理器。

    用法：with connection() as conn: ...
    - 每次调用新建连接，用完自动提交（with conn: 成功提交、异常回滚）并关闭；
    - row_factory 设为 sqlite3.Row，可以用 row["列名"] 取值；
    - timeout=10 表示遇到写锁时最多等 10 秒，避免并发上传直接报 database is locked。
    """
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
    """启动时调用：建表、迁移旧数据、补全新字段、恢复中断任务。

    全部用 IF NOT EXISTS / 查列是否存在的方式写成幂等的，重复启动不会出错。
    """
    with connection() as conn:
        # WAL 模式允许读写并发，比默认的日志模式更适合「一边识别写入、一边查询」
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
                ocr_text TEXT,          -- OCR 原始文本（换行拼接）
                suggestion TEXT,        -- JSON 字符串：OCR 提取的金额/日期/商户/类别/币种建议
                error TEXT,             -- 识别失败时的提示信息
                merchant TEXT,          -- 以下为用户确认后的正式账目
                receipt_date TEXT,
                amount_cents INTEGER,   -- 金额以「分」为单位存整数，避免浮点误差
                category TEXT
            );
            CREATE INDEX IF NOT EXISTS receipts_owner_date
                ON receipts(user_id, receipt_date);
        """)
        conn.execute("BEGIN IMMEDIATE")
        # 内置三个测试用户，方便课程演示；INSERT OR IGNORE 保证重复启动不会报错
        for identity in ("user1", "user2", "user3"):
            conn.execute(
                "INSERT OR IGNORE INTO ledger_users(id, name, name_key) VALUES (?, ?, ?)",
                (identity, identity, identity),
            )
        # 兼容旧库：如果 receipts 里出现了不在 ledger_users 中的 user_id，自动补建用户
        legacy = conn.execute("""
            SELECT DISTINCT receipts.user_id FROM receipts
            LEFT JOIN ledger_users ON ledger_users.id=receipts.user_id
            WHERE ledger_users.id IS NULL ORDER BY receipts.user_id
        """).fetchall()
        for row in legacy:
            identity = row["user_id"]
            name = identity
            # 显示名和已有用户重名时不断追加「（旧）」，保证 name_key 唯一
            while conn.execute("SELECT 1 FROM ledger_users WHERE name_key=?", (name.casefold(),)).fetchone():
                name += "（旧）"
            conn.execute("INSERT INTO ledger_users(id, name, name_key) VALUES (?, ?, ?)",
                         (identity, name, name.casefold()))
        # 逐列检查：旧库缺少后来新增的列就 ALTER TABLE 补上
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(receipts)")}
        for name, definition in (
            ("currency", "TEXT NOT NULL DEFAULT 'CNY'"),   # 旧账目默认人民币
            ("image_hash", "TEXT"),                        # 图片 SHA-256，用于查重
            ("duplicate_of", "TEXT"),                      # 指向同用户的较早重复票据
            ("ocr_confidence", "REAL"),                    # OCR 平均置信度
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE receipts ADD COLUMN {name} {definition}")
        # 旧记录没有图片摘要，这里补算一遍
        for row in conn.execute("SELECT id, image FROM receipts WHERE image_hash IS NULL"):
            conn.execute("UPDATE receipts SET image_hash=? WHERE id=?",
                         (sha256(row["image"]).hexdigest(), row["id"]))
        conn.execute("CREATE INDEX IF NOT EXISTS receipts_owner_hash ON receipts(user_id, image_hash)")
        # 上次进程异常退出时，可能留下 status='running' 的僵尸任务；
        # 新进程不会再为它们执行 OCR，所以标记为失败，让用户可以重新上传或手动录入
        conn.execute("""
            UPDATE receipts SET status='failed', error='服务中断，请重新上传或手动录入'
            WHERE status='running'
        """)
