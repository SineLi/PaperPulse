"""五个主入口加页面内页签，减少侧边栏中平铺的菜单数量。"""

PRIMARY_NAV = [
    ("overview", "总览", "/admin"), ("content", "内容管理", "/admin/journals"),
    ("users", "用户管理", "/admin/users"), ("tasks", "采集任务", "/admin/runs"),
    ("system", "系统设置", "/admin/settings"),
]
NAV_GROUPS = {
    "journals": "content", "articles": "content", "image-cache": "content",
    "fetchers": "tasks", "runs": "tasks", "llm": "tasks",
    "settings": "system", "settings-mail": "system", "settings-crawler": "system",
    "settings-environment": "system", "audit": "system",
}
SECTION_TABS = {
    "content": [("journals", "期刊", "/admin/journals"), ("articles", "文章", "/admin/articles"),
                ("image-cache", "图片缓存", "/admin/image-cache")],
    "tasks": [("runs", "运行记录", "/admin/runs"), ("fetchers", "抓取器", "/admin/fetchers"), ("llm", "LLM 任务", "/admin/llm")],
    "system": [("settings", "摘要服务", "/admin/settings"), ("settings-mail", "邮件", "/admin/settings/mail"),
               ("settings-crawler", "抓取与性能", "/admin/settings/crawler"),
               ("settings-environment", "配置范围", "/admin/settings/environment"), ("audit", "操作记录", "/admin/audit")],
}
