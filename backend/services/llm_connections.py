"""批次只保存领取结果需要的连接快照；整份加密，不对管理 API 返回。"""
import json


def encrypt_connection(config: dict) -> str:
    from services.runtime_settings import secret_cipher
    values = {key: config.get(key) for key in ("base_url", "api_key", "http_timeout_secs")}
    return secret_cipher().encrypt(json.dumps(values).encode()).decode()


def decrypt_connection(value: str) -> dict:
    from services.runtime_settings import secret_cipher
    try:
        return json.loads(secret_cipher().decrypt(value.encode()).decode())
    except Exception:
        raise RuntimeError("无法读取批次的原 API 连接，请检查原根密钥") from None
