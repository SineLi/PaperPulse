"""运行配置表单的标签与输入范围；业务验证仍由 Pydantic 白名单完成。"""

MAIL_FIELDS = [
    {"name": "server", "label": "SMTP 服务器", "type": "text", "maxlength": 255},
    {"name": "port", "label": "端口", "type": "number", "min": 1, "max": 65535, "step": 1},
    {"name": "username", "label": "SMTP 用户名", "type": "text", "maxlength": 320},
    {"name": "source_email", "label": "发件人邮箱（留空使用用户名）", "type": "email", "maxlength": 320},
    {"name": "timeout_secs", "label": "连接/读写超时（秒）", "type": "number", "min": 1, "max": 120, "step": "any"},
]
CRAWLER_FIELDS = [
    {"name": "user_agent", "label": "HTTP/RSS 回退请求 User-Agent（留空使用应用标识）", "type": "text", "maxlength": 300},
    {"name": "rss_timeout_secs", "label": "RSS 请求超时（秒）", "type": "number", "min": 1, "max": 180, "step": "any"},
    {"name": "goto_timeout_ms", "label": "浏览器导航超时（毫秒）", "type": "number", "min": 1000, "max": 180000, "step": 1},
    {"name": "attempts", "label": "浏览器尝试次数", "type": "number", "min": 1, "max": 5, "step": 1},
    {"name": "idle_wait_ms", "label": "页面默认等待（毫秒）", "type": "number", "min": 0, "max": 30000, "step": 1},
    {"name": "rsc_wait_ms", "label": "RSC 跳转等待（毫秒）", "type": "number", "min": 0, "max": 30000, "step": 1},
    {"name": "article_workers", "label": "文章详情并发数", "type": "number", "min": 1, "max": 32, "step": 1},
    {"name": "article_timeout_secs", "label": "文章批次预算（秒）", "type": "number", "min": 1, "max": 7200, "step": "any"},
    {"name": "image_workers", "label": "图片下载并发数", "type": "number", "min": 1, "max": 16, "step": 1},
    {"name": "image_timeout_secs", "label": "图片批次预算（秒）", "type": "number", "min": 1, "max": 3600, "step": "any"},
    {"name": "browser_pool_size", "label": "浏览器实例数", "type": "number", "min": 1, "max": 8, "step": 1},
    {"name": "browser_max_pages", "label": "每实例页面上限", "type": "number", "min": 1, "max": 16, "step": 1},
]
