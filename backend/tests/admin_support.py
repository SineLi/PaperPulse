"""管理员查询测试用的小型数据库，不连接开发或生产数据库。"""

import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool


class AdminDatabaseTestCase(unittest.TestCase):
    def setUp(self):
        pause = patch.multiple("services.scheduler_control", _paused=False, _revision=None, _retry_at=None)
        pause.start()
        self.addCleanup(pause.stop)
        snapshots = patch("services.settings_snapshot._snapshots", {})
        snapshots.start()
        self.addCleanup(snapshots.stop)
        # API 测试会在线程中访问数据库，所有线程共享这一个内存连接。
        self.engine = create_engine(
            "sqlite://", poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        self.db_patch = patch("db.admin_repository.get_db_connection", self.connection)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.operations_patch = patch("db.admin_operations.get_db_connection", self.connection)
        self.operations_patch.start()
        self.addCleanup(self.operations_patch.stop)
        for module in ("db.admin_users", "db.admin_cache", "db.user_access", "db.admin_journals", "db.runtime_settings", "db.job_runs", "db.scheduler_control"):
            patcher = patch(module + ".get_db_connection", self.connection)
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.connection() as conn:
            conn.execute(text("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY, username TEXT, role INTEGER,
                    password_hash TEXT, email TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """))
            conn.execute(text("""
                CREATE TABLE journals (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, abbreviation TEXT,
                    publisher TEXT, official_url TEXT, rss_url TEXT,
                    crawler_enabled BOOLEAN DEFAULT FALSE, crawler_override BOOLEAN,
                    "if" FLOAT, if5 FLOAT, sci INTEGER DEFAULT 0, casup TEXT, casbase TEXT, issn TEXT, eissn TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """))
            conn.execute(text("""
                CREATE TABLE articles (
                    id INTEGER PRIMARY KEY, title TEXT, doi TEXT, date DATE,
                    journal_id INTEGER, status TEXT, llm_status TEXT,
                    link TEXT DEFAULT 'https://example.com/article', authors TEXT,
                    abstract TEXT, editor_summary TEXT, structured_abstract TEXT,
                    llm_summary TEXT, graphical_abstract TEXT,
                    ga_cache_status TEXT, ga_cache_attempts INTEGER DEFAULT 0,
                    ga_cache_next_retry_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    processed_at TIMESTAMP
                )
            """))
            conn.execute(text("""
                CREATE TABLE user_journal_subscriptions (
                    id INTEGER PRIMARY KEY, user_id INTEGER, journal_id INTEGER
                )
            """))
            conn.execute(text("""
                CREATE TABLE admin_audit_log (
                    id INTEGER PRIMARY KEY, actor_id INTEGER, actor_name TEXT,
                    action TEXT, details TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """))
            for name in ("user_article_favourites", "user_article_reads"):
                # 固定的测试表名，不接收外部输入。
                conn.execute(text("CREATE TABLE " + name + " (id INTEGER PRIMARY KEY, user_id INTEGER, article_id INTEGER)"))
            conn.execute(text("""
                CREATE TABLE admin_fetch_runs (
                    id TEXT PRIMARY KEY, actor_id INTEGER, actor_name TEXT,
                    journal_ids TEXT, state TEXT, error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    started_at TIMESTAMP, finished_at TIMESTAMP
                )
            """))
            conn.execute(text("CREATE TABLE non_article_entries (id INTEGER PRIMARY KEY, journal_id INTEGER)"))
            conn.execute(text("CREATE TABLE admin_scheduler_control (id INTEGER PRIMARY KEY, paused BOOLEAN NOT NULL, revision INTEGER NOT NULL)"))
            conn.execute(text("INSERT INTO admin_scheduler_control VALUES (1, FALSE, 0)"))
            conn.execute(text("""CREATE TABLE llm_batch_connections (id TEXT PRIMARY KEY,
                remote_batch_id TEXT NOT NULL, encrypted_connection TEXT NOT NULL)"""))
            conn.execute(text("""CREATE TABLE admin_job_runs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL, state TEXT NOT NULL,
                metrics_json TEXT NOT NULL DEFAULT '{}', message TEXT,
                started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, finished_at TIMESTAMP)"""))
            conn.execute(text("""
                CREATE TABLE admin_runtime_settings (
                    name TEXT PRIMARY KEY, settings_json TEXT NOT NULL, revision INTEGER NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """))
            conn.execute(text("INSERT INTO admin_runtime_settings (name, settings_json, revision) VALUES ('llm', '{}', 0)"))
            for name in ("mail", "crawler"):
                conn.execute(text("INSERT INTO admin_runtime_settings (name, settings_json, revision) VALUES (:name, '{}', 0)"), {"name": name})
            conn.execute(text("""
                INSERT INTO users (id, username, role, password_hash, email) VALUES
                    (1, 'admin', 3, 'must-not-leak', 'admin@example.com'),
                    (2, 'normal', 1, 'must-not-leak', 'normal@example.com'),
                    (3, 'vip', 2, 'must-not-leak', 'vip@example.com'),
                    (4, 'banned', 0, 'must-not-leak', 'banned@example.com')
            """))
            conn.execute(text("""
                INSERT INTO journals
                    (id, name, publisher, crawler_enabled, rss_url, "if") VALUES
                    (1, 'Nature', 'Springer Nature', TRUE, 'https://nature.com/rss', 10.5),
                    (2, 'Science', 'AAAS', FALSE, NULL, NULL),
                    (3, '100%_Test', NULL, FALSE, 'https://example.com/rss', NULL)
            """))
            conn.execute(text("""
                INSERT INTO articles
                    (id, title, doi, date, journal_id, llm_summary, llm_status) VALUES
                    (10, 'Ready paper', '10.1/READY', '2026-10-01', 1, '中文摘要', NULL),
                    (11, 'Pending paper', '10.1/pending', '2026-10-02', 1, NULL, NULL),
                    (12, 'Submitted paper', NULL, NULL, 2, NULL, 'batch-123'),
                    (13, 'Unlinked paper', NULL, NULL, NULL, NULL, NULL)
            """))
            conn.execute(text("""
                INSERT INTO user_journal_subscriptions (id, user_id, journal_id)
                VALUES (1, 1, 1), (2, 2, 1)
            """))

    @contextmanager
    def connection(self):
        with self.engine.begin() as conn:
            yield conn
