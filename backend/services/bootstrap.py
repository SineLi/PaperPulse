"""数据库就绪前也能使用的首次安装服务；不导入正常应用和调度器。"""

import hmac
import hashlib
import json
import os
import secrets
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import redis
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from utils.auth import hash_password

BACKEND = Path(__file__).resolve().parents[1]
STARTUP_KEYS = ("DATABASE_URL", "REDIS_URL", "JWT_SECRET")


class BootstrapStore:
    def __init__(self, directory=None):
        self.directory = Path(directory or os.getenv("PAPERPULSE_DATA_DIR") or BACKEND / "data")
        self.path = self.directory / "bootstrap.json"
        self.state = {}

    @contextmanager
    def process_lock(self):
        """一个数据目录只允许一个进程启动；操作系统在进程退出时自动释放锁。"""
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = open(self.directory / "bootstrap.lock", "a+b")
        try:
            handle.write(b"0")
            handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            handle.close()

    def save(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, filename = tempfile.mkstemp(prefix="bootstrap-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(self.state, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(filename, self.path)
        finally:
            if os.path.exists(filename):
                os.unlink(filename)

    def prepare(self, persist: bool = True):
        if self.path.exists():
            try:
                self.state = json.loads(self.path.read_text(encoding="utf-8"))
                if self.state.get("version") != 1 or not self.state.get("JWT_SECRET"):
                    raise ValueError("invalid bootstrap state")
            except (ValueError, AttributeError):
                raise RuntimeError("启动配置文件损坏，请从备份恢复；不会重新生成根密钥") from None
        else:
            self.state = {"version": 1, "completed": False}
        for key in STARTUP_KEYS:
            value = os.getenv(key)
            if not value:
                continue
            if key == "JWT_SECRET" and self.state.get(key) and self.state[key] != value:
                raise RuntimeError("环境根密钥与持久化根密钥不一致，请检查部署配置")
            if key != "JWT_SECRET" and self.state.get(key):
                # 向导保存的连接为准，Compose 的默认连接不能在重启后覆盖用户选择。
                continue
            self.state[key] = value
            if key == "JWT_SECRET":
                self.state["generated_secret"] = False
        if not self.state.get("JWT_SECRET"):
            self.state["JWT_SECRET"] = secrets.token_urlsafe(48)
            self.state["generated_secret"] = True
        self.state.setdefault("installation_id", secrets.token_hex(16))
        if not self.state.get("completed"):
            self.state.setdefault("setup_code", secrets.token_urlsafe(24))
        if persist:
            self.save()
        self.apply()

    def apply(self):
        for key in STARTUP_KEYS:
            if self.state.get(key):
                os.environ[key] = self.state[key]

    def complete(self):
        self.state["completed"] = True
        self.state.pop("setup_code", None)
        self.save()


def validate_connections(database_url: str, redis_url: str):
    """这里只接受现有 PostgreSQL/Redis，URL 不会写进错误响应或日志。"""
    try:
        database = make_url(database_url)
        cache = make_url(redis_url)
        if database.drivername != "postgresql+psycopg" or not database.host or not database.database:
            raise ValueError()
        if cache.drivername not in ("redis", "rediss") or not cache.host:
            raise ValueError()
    except Exception:
        raise ValueError("请输入有效的 PostgreSQL 和 Redis 连接地址") from None


def connection_engine(database_url: str):
    options = make_url(database_url).query.get("options", "")
    return create_engine(database_url, connect_args={"connect_timeout": 5,
        "options": options + " -c statement_timeout=60000 -c lock_timeout=10000"}, pool_size=1, max_overflow=0)


def migrate(conn):
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "db/alembic"))
    # 传连接给 Alembic，不临时改写进程环境，测试/失败也不会污染正常配置。
    cfg.attributes["connection"] = conn
    command.upgrade(cfg, "head")


def installation_complete(conn) -> bool:
    initialized = conn.execute(text("SELECT initialized_at FROM admin_installation WHERE id = 1")).scalar()
    has_admin = conn.execute(text("SELECT COUNT(*) FROM users WHERE role = 3")).scalar()
    return initialized is not None or has_admin > 0


def has_business_data(conn) -> bool:
    return bool(conn.execute(text(
        "SELECT EXISTS (SELECT 1 FROM users) OR EXISTS (SELECT 1 FROM articles)"
    )).scalar())


def inspect_database(database: str):
    """先识别正在使用的库，避免把向导迁移执行到误填的业务数据库。"""
    engine = connection_engine(database)
    try:
        with engine.connect() as conn:
            tables = conn.execute(text("""SELECT to_regclass('users') IS NOT NULL AS users,
                to_regclass('articles') IS NOT NULL AS articles,
                to_regclass('admin_installation') IS NOT NULL AS installation""")).mappings().one()
            marker = None
            if tables["installation"]:
                marker = conn.execute(text("""SELECT installation_id, root_fingerprint
                    FROM admin_installation WHERE id = 1 AND initialized_at IS NOT NULL""")).mappings().first()
            has_users = False
            has_admin = False
            if tables["users"]:
                has_users = conn.execute(text("SELECT EXISTS (SELECT 1 FROM users)")).scalar()
                has_admin = conn.execute(text("SELECT EXISTS (SELECT 1 FROM users WHERE role = 3)")).scalar()
            has_articles = False
            if tables["articles"]:
                has_articles = conn.execute(text("SELECT EXISTS (SELECT 1 FROM articles)")).scalar()
            return marker, bool(has_users or has_articles), bool(has_admin)
    finally:
        engine.dispose()


def root_fingerprint(store) -> str:
    return hashlib.sha256(store.state["JWT_SECRET"].encode()).hexdigest()


class BootstrapService:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.failed_attempts = 0

    def authorize(self, code: str):
        if self.store.state.get("completed"):
            raise LookupError("安装已完成，请使用管理员登录")
        # 安装码拥有足够熵；失败超过限制后必须重启才能继续，且不信任代理 IP。
        if self.failed_attempts >= 30:
            raise PermissionError("安装码尝试过多，请重启服务后重试")
        if not hmac.compare_digest(code.encode(), self.store.state["setup_code"].encode()):
            self.failed_attempts += 1
            raise PermissionError("安装码不正确")

    def connections(self, body):
        database = body.database_url.get_secret_value() or self.store.state.get("DATABASE_URL", "")
        cache = body.redis_url.get_secret_value() or self.store.state.get("REDIS_URL", "")
        validate_connections(database, cache)
        return database, cache

    def probe(self, database: str, cache: str):
        engine = connection_engine(database)
        client = None
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            client = redis.Redis.from_url(cache, socket_connect_timeout=5, socket_timeout=5)
            client.ping()
        except Exception:
            raise ValueError("数据库或 Redis 连接失败，请检查地址、凭据和服务状态") from None
        finally:
            engine.dispose()
            if client is not None:
                client.close()

    def replace_saved_connections(self, database: str, cache: str):
        if not self.store.state.get("completed"):
            raise ValueError("此启动目录尚未完成安装")
        validate_connections(database, cache)
        self.probe(database, cache)
        engine = connection_engine(database)
        try:
            with engine.connect() as conn:
                marker = conn.execute(text("""SELECT installation_id, root_fingerprint
                    FROM admin_installation WHERE id = 1 AND initialized_at IS NOT NULL""")).mappings().first()
                if marker is None or marker["installation_id"] != self.store.state["installation_id"]:
                    raise ValueError("新地址必须指向同一套已安装的数据库")
                if marker["root_fingerprint"] != root_fingerprint(self.store):
                    raise ValueError("数据库与当前根密钥不匹配")
        finally:
            engine.dispose()
        # 已验证安装身份与根密钥；只更新连接，保留其他启动状态。
        self.store.state.update(DATABASE_URL=database, REDIS_URL=cache)
        self.store.save()

    def finish(self, body):
        # 串行完成探测、迁移与建号；数据库行锁还会防止不同数据目录重复初始化。
        with self.lock:
            self.authorize(body.setup_code.get_secret_value())
            database, cache = self.connections(body)
            self.probe(database, cache)
            marker, occupied, _ = inspect_database(database)
            if marker is not None:
                raise LookupError("此数据库已完成初始化，请恢复原启动配置并登录")
            if occupied:
                raise LookupError("此数据库已有业务数据，请保留原启动配置并在服务器授权已有账号")
            engine = connection_engine(database)
            try:
                with engine.begin() as conn:
                    migrate(conn)
                    conn.execute(text("SELECT id FROM admin_installation WHERE id = 1 FOR UPDATE"))
                    if installation_complete(conn):
                        raise LookupError("此数据库已完成初始化，请恢复原启动配置并登录")
                    if has_business_data(conn):
                        raise LookupError("此数据库已有业务数据，请保留原启动配置并在服务器授权已有账号")
                    # 可安装后才保存连接，且早于建号提交，以便断电重启后识别本次安装。
                    self.store.state.update(DATABASE_URL=database, REDIS_URL=cache)
                    self.store.save()
                    password_hash = hash_password(body.password.get_secret_value())
                    actor = conn.execute(text("""INSERT INTO users (username, email, password_hash, role)
                        VALUES (:username, :email, :password, 3) RETURNING id"""),
                        {"username": body.username, "email": str(body.email), "password": password_hash}).scalar_one()
                    conn.execute(text("""UPDATE admin_installation SET initialized_at = CURRENT_TIMESTAMP,
                        installation_id = :installation_id, root_fingerprint = :fingerprint WHERE id = 1"""),
                        {"installation_id": self.store.state["installation_id"], "fingerprint": root_fingerprint(self.store)})
                    from db.admin_operations import add_audit
                    add_audit(conn, {"id": actor, "username": body.username}, "installation_complete", {})
            finally:
                engine.dispose()
            self.store.state["generated_secret"] = False
            self.store.complete()
            self.store.apply()

    def detect_existing(self) -> bool:
        database = self.store.state.get("DATABASE_URL")
        cache = self.store.state.get("REDIS_URL")
        if not database or not cache:
            if self.store.state.get("completed"):
                raise RuntimeError("已安装部署缺少连接配置，请恢复启动配置")
            return False
        validate_connections(database, cache)
        self.probe(database, cache)
        marker, occupied, has_admin = inspect_database(database)
        if marker is not None and (marker["installation_id"] or marker["root_fingerprint"]):
            if marker["installation_id"] != self.store.state["installation_id"] or marker["root_fingerprint"] != root_fingerprint(self.store):
                raise RuntimeError("数据库与当前安装目录不匹配，请恢复对应的启动配置")
        elif self.store.state.get("completed"):
            raise RuntimeError("已安装部署的数据库缺少安装记录，请检查数据卷和连接；不会重新开放安装")
        elif occupied and not (has_admin and not self.store.state.get("generated_secret")):
            raise RuntimeError("检测到已有业务数据，请恢复原启动配置；不会开放首次安装")
        engine = connection_engine(database)
        try:
            with engine.begin() as conn:
                migrate(conn)
                marker = conn.execute(text("SELECT * FROM admin_installation WHERE id = 1 FOR UPDATE")).mappings().one()
                installed = installation_complete(conn)
                if not installed and has_business_data(conn):
                    raise RuntimeError("检测到已有业务数据，请恢复原启动配置；不会开放首次安装")
                if installed:
                    if marker["installation_id"]:
                        if marker["installation_id"] != self.store.state["installation_id"] or marker["root_fingerprint"] != root_fingerprint(self.store):
                            raise RuntimeError("数据库与当前安装目录不匹配，请恢复对应的启动配置")
                    else:
                        # 升级旧部署：必须提供原根密钥，不能用新生成的根密钥接管。
                        if self.store.state.get("generated_secret"):
                            raise RuntimeError("检测到已有安装，请提供原 JWT_SECRET 或恢复原数据目录")
                        conn.execute(text("""UPDATE admin_installation SET initialized_at = CURRENT_TIMESTAMP,
                            installation_id = :installation_id, root_fingerprint = :fingerprint WHERE id = 1"""),
                            {"installation_id": self.store.state["installation_id"], "fingerprint": root_fingerprint(self.store)})
        finally:
            engine.dispose()
        if installed:
            self.store.complete()
        elif self.store.state.get("completed"):
            raise RuntimeError("已安装部署的数据库缺少安装记录，请检查数据卷和连接；不会重新开放安装")
        return installed
