"""后端停机时用部署环境中的新 URL 更新已安装实例的连接。"""

import argparse
import os

from sqlalchemy.exc import SQLAlchemyError

from run import load_env
from services.bootstrap import BootstrapService, BootstrapStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    load_env()
    # prepare() 会将保存的旧连接写回环境，先取出本次由部署人员传入的新连接。
    database = os.getenv("DATABASE_URL", "")
    cache = os.getenv("REDIS_URL", "")
    store = BootstrapStore()
    try:
        with store.process_lock():
            if not store.path.is_file():
                parser.exit(1, "没有已安装的启动配置文件。\n")
            store.prepare(persist=False)
            BootstrapService(store).replace_saved_connections(database, cache)
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
    except (OSError, RuntimeError, SQLAlchemyError):
        parser.exit(1, "连接更新失败，请确认后端已停机、启动目录权限和新连接。\n")
    print("已更新持久化连接，安装身份和根密钥保持不变。")


if __name__ == "__main__":
    main()
