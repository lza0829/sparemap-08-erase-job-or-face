from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS media (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          data_count INTEGER NOT NULL,
          spare_count INTEGER NOT NULL,
          active TEXT NOT NULL DEFAULT '否',
          frozen TEXT NOT NULL DEFAULT '否'
        );
        CREATE TABLE IF NOT EXISTS blocks (
          id INTEGER PRIMARY KEY,
          media_id INTEGER NOT NULL,
          phys_no INTEGER NOT NULL,
          kind TEXT NOT NULL,
          payload TEXT NOT NULL DEFAULT '',
          wear INTEGER NOT NULL DEFAULT 0,
          soft_hits INTEGER NOT NULL DEFAULT 0,
          UNIQUE(media_id, phys_no)
        );
        CREATE TABLE IF NOT EXISTS map_rows (
          id INTEGER PRIMARY KEY,
          media_id INTEGER NOT NULL,
          lba INTEGER NOT NULL,
          phys_no INTEGER NOT NULL,
          generation INTEGER NOT NULL,
          align TEXT NOT NULL,
          UNIQUE(media_id, lba)
        );
        CREATE TABLE IF NOT EXISTS io_log (
          id INTEGER PRIMARY KEY,
          media_id INTEGER NOT NULL,
          op TEXT NOT NULL,
          lba INTEGER NOT NULL,
          phys_no INTEGER,
          payload TEXT NOT NULL DEFAULT '',
          result TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS trail_events (
          id INTEGER PRIMARY KEY,
          media_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          lba INTEGER,
          from_phys INTEGER,
          to_phys INTEGER,
          detail TEXT NOT NULL DEFAULT '',
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS erase_jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          media_id INTEGER NOT NULL,
          phys_no INTEGER NOT NULL,
          state TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS erase_cancels (
          id INTEGER PRIMARY KEY,
          media_id INTEGER NOT NULL,
          job_id INTEGER NOT NULL,
          phys_no INTEGER NOT NULL,
          kind TEXT NOT NULL DEFAULT '待擦取消',
          authority TEXT NOT NULL,
          row_state_pre TEXT NOT NULL,
          block_kind_pre TEXT NOT NULL,
          block_payload_pre TEXT NOT NULL,
          block_wear_pre INTEGER NOT NULL,
          spare_free_pre INTEGER NOT NULL,
          spare_pre_marks TEXT NOT NULL DEFAULT '',
          queue_pre_has INTEGER NOT NULL,
          row_state_post TEXT NOT NULL,
          queue_post_has INTEGER NOT NULL,
          block_kind_post TEXT NOT NULL,
          block_payload_post TEXT NOT NULL,
          block_wear_post INTEGER NOT NULL,
          spare_free_post INTEGER NOT NULL,
          spare_post_marks TEXT NOT NULL DEFAULT '',
          spare_free_delta INTEGER NOT NULL,
          verdict TEXT NOT NULL,
          receipt TEXT NOT NULL,
          mis_target_check TEXT NOT NULL DEFAULT '',
          same_side TEXT NOT NULL DEFAULT '',
          note TEXT NOT NULL DEFAULT '',
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS verify_proj (
          id INTEGER PRIMARY KEY,
          media_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          ref_id INTEGER,
          projection TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS block_rules (
          id INTEGER PRIMARY KEY,
          pick TEXT NOT NULL,
          exhausted TEXT NOT NULL,
          soft_limit INTEGER NOT NULL,
          scrub TEXT NOT NULL,
          wear_limit INTEGER NOT NULL
        );
        """
    )
    # 擦除行 id 必须永不复用：取消会删行，若 id 被复用，取消后再点执行可能
    # 对新行假成功。旧库建表没带 AUTOINCREMENT，这里一次性重建该表。
    _migrate_erase_jobs_autoincrement(conn)


def _migrate_erase_jobs_autoincrement(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='erase_jobs'"
    ).fetchone()
    if row is None or "AUTOINCREMENT" in (row["sql"] or ""):
        return
    conn.executescript(
        """
        ALTER TABLE erase_jobs RENAME TO erase_jobs_old;
        CREATE TABLE erase_jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          media_id INTEGER NOT NULL,
          phys_no INTEGER NOT NULL,
          state TEXT NOT NULL,
          at TEXT NOT NULL
        );
        INSERT INTO erase_jobs(id, media_id, phys_no, state, at)
          SELECT id, media_id, phys_no, state, at FROM erase_jobs_old;
        DROP TABLE erase_jobs_old;
        """
    )
    # 显式把序号顶到现值，确保刚迁移完也不会立刻复用被删过的最大 id。
    conn.execute(
        "UPDATE sqlite_sequence SET seq=(SELECT COALESCE(MAX(id),0) FROM erase_jobs) "
        "WHERE name='erase_jobs'"
    )
