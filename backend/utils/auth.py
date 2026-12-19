import hashlib

import bcrypt


def limit_account_login_attempts(redis_client, username: str) -> None:
    # 普通登录也能签发管理员 Bearer，两个入口必须共用账号配额。
    account = hashlib.sha256(username.strip().casefold().encode()).hexdigest()
    count = redis_client.incr_or_raise("login_user:" + account, ttl=15 * 60)
    if count > 10:
        raise PermissionError("Too many login attempts")


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())
