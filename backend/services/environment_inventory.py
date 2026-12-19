"""静态环境变量梳理；只展示名称和生效方式，绝不读取或回显 .env 的秘密值。"""

ENVIRONMENT_INVENTORY = [
    {"names": "LLM_BASE_URL / LM_API_KEY / LLM_MODEL / LLM_HTTP_TIMEOUT_SECS / LLM_SUBMISSION_LIMIT",
     "status": "已接入面板", "effect": "保存后下次提交读取；旧批次加密绑定原连接，不阻止切换 API"},
    {"names": "SMTP_SERVER / SMTP_PORT / SMTP_USERNAME / SMTP_KEY / SOURCE_EMAIL / SMTP_SECURITY / SMTP_TIMEOUT_SECS",
     "status": "已接入面板", "effect": "每次发信读取；密钥加密保存；支持 STARTTLS/SSL，连接检查只认证不发信"},
    {"names": "Elsevier_KEY / FETCHER_USER_AGENT / RSC_POST_NAVIGATION_WAIT_MS / RSS_FETCH_TIMEOUT_SECS / PLAYWRIGHT_GOTO_TIMEOUT_MS / PLAYWRIGHT_ATTEMPTS / PLAYWRIGHT_IDLE_WAIT_MS",
     "status": "已接入面板", "effect": "每轮抓取读取固定快照，应用于 RSS、页面导航/重试及 RSC 等待；Elsevier 密钥仅需要时解密"},
    {"names": "ARTICLE_FETCH_EXECUTOR_WORKERS / ARTICLE_FETCH_EXECUTOR_TIMEOUT_SECS / IMAGE_CACHE_EXECUTOR_WORKERS / IMAGE_CACHE_EXECUTOR_TIMEOUT_SECS",
     "status": "已接入面板", "effect": "先暂停并等待收尾后保存；下一批文章/图片任务使用新并发数和预算"},
    {"names": "BROWSER_POOL_SIZE / BROWSER_MAX_PAGES",
     "status": "已接入面板", "effect": "先暂停并等待收尾后保存；继续后的新批次按新容量重建空闲池"},
    {"names": "DATABASE_URL / REDIS_URL / JWT_SECRET / PAPERPULSE_DATA_DIR",
     "status": "首次配置与持久化目录", "effect": "连接可由首次配置向导保存；根密钥自动生成或沿用旧值；重启复用 bootstrap.json，已有安装不会重新开放向导"},
    {"names": "DB_CONNECT_TIMEOUT_SECS / DB_POOL_TIMEOUT_SECS / DB_STATEMENT_TIMEOUT_MS / DB_LOCK_TIMEOUT_MS",
     "status": "保留部署环境", "effect": "可选的数据库超时保护，默认值可直接使用；修改需重启"},
    {"names": "BROWSER_CHANNEL / BROWSER_HEADLESS / PAPERPULSE_VERSION",
     "status": "保留部署环境", "effect": "依赖宿主机浏览器、显示环境或构建版本，修改后需重新部署/重启"},
    {"names": "CORS_ORIGINS",
     "status": "声明但未接入", "effect": ".env.example 中有声明，但现有中间件使用固定通配配置；当前修改此变量不会生效"},
    {"names": "EASYSCHOLAR_SECRET_KEY",
     "status": "离线工具用途", "effect": "环境示例有声明；当前后端 API/调度没有读取，不能把面板保存解释为已接入期刊评级更新"},
]
