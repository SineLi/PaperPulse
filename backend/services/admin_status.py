"""由调度状态和已落库的任务结果生成首页状态。"""

MODULES = (
    ("article_fetch", "文章同步", "/admin/runs"),
    ("image_cache", "图片回填", "/admin/runs?kind=image_cache"),
    ("llm_submission", "LLM 提交", "/admin/llm"),
    ("llm_update", "LLM 结果领取", "/admin/llm"),
)
OUTCOME_LABELS = {
    "finished": ("success", "正常"),
    "partial": ("warning", "部分未完成"),
    "failed": ("danger", "失败"),
    "interrupted": ("danger", "已中断"),
}
SCHEDULER_LABELS = {
    "idle": ("success", "已启用"),
    "running": ("success", "执行中"),
    "paused": ("secondary", "已暂停"),
    "pausing": ("secondary", "暂停中"),
}


def overview_status(outcomes: dict, scheduler: dict, llm_config: dict) -> dict:
    """状态来自最近任务，保留暂停、未配置和暂无结果的区别。"""
    scheduler_tone, scheduler_label = SCHEDULER_LABELS[scheduler["state"]]
    if not scheduler["enabled"]:
        scheduler_tone, scheduler_label = "secondary", "未启用"
    modules = [_module("调度器", "/admin/runs", scheduler_tone, scheduler_label)]

    for kind, name, url in MODULES:
        tone, label = OUTCOME_LABELS.get(outcomes.get(kind), ("secondary", "暂无近期结果"))
        if kind == "llm_submission" and tone in ("success", "secondary"):
            if not llm_config["enabled"]:
                tone, label = "secondary", "已暂停新提交"
            elif not llm_config["has_api_key"]:
                tone, label = "secondary", "待配置"
        modules.append(_module(name, url, tone, label))

    tones = {module["tone"] for module in modules}
    if "danger" in tones or "warning" in tones:
        tone, headline = "warning", "部分模块需要关注"
    elif scheduler_tone == "secondary":
        tone, headline = "secondary", "调度器" + scheduler_label
    elif tones == {"success"}:
        tone, headline = "success", "近期运行正常"
    else:
        tone, headline = "secondary", "部分模块待确认"
    return {"tone": tone, "headline": headline, "modules": modules}


def _module(name, url, tone, label):
    return {"name": name, "url": url, "tone": tone, "label": label}
