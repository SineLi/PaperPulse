"""管理写操作短暂占用现有工作锁，避免改名/换配置打断正在执行的任务。"""

from contextlib import contextmanager


@contextmanager
def exclusive_admin_work(require_paused: bool = False):
    import scheduler
    from services.scheduler_control import admission_lock, pause_requested
    with admission_lock:
        if require_paused and scheduler.runtime_status()["enabled"] and not pause_requested():
            raise ValueError("请先在采集任务中暂停调度，等待当前任务结束后再保存抓取参数")
        if not scheduler.reserve_admin_work():
            raise ValueError("抓取或摘要任务正在运行/等待，请等待收尾后保存")
    try:
        yield
    finally:
        scheduler.release_manual_fetch()
