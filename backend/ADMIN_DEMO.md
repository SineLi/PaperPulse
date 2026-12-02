# 管理面板最小示例

使用 FastAPI + Jinja2 + Bootstrap 5.3.8 + 少量原生 JavaScript。
独立入口，不修改生产应用，不依赖 PostgreSQL、Redis、环境变量或调度器。

从仓库根目录启动：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/admin_demo_requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.admin_demo:app --app-dir backend --host 127.0.0.1 --port 8010
```

打开 http://127.0.0.1:8010/admin 。

- 运行概览：统计卡片、异常期刊入口和近期操作。
- 期刊管理：名称/域名搜索、出版商/状态筛选、服务端分页。
- 当前页多选、批量启用/停用、单项开关、模拟抓取和操作反馈。
- 抓取已停用的期刊会拒绝模拟抓取，提示先启用。
- 空列表提示、窄屏横向表格和基础键盘操作支持。
- “重置演示数据”恢复预置状态；重启也会恢复。

所有数据为单进程共享的内存样例；抓取仅更新状态并记录操作，不抓取论文，
不增加文章数量。示例未实现登录和管理员授权，仅用于本机预览，不要作为生产入口部署。
正式集成时再接入管理员鉴权、写操作 CSRF 防护、现有服务及任务状态存储。

Bootstrap 静态 CSS 随示例托管，无需 CDN 或 Node/npm 构建。
来源：https://getbootstrap.com/ ，保留文件顶部的 MIT 许可声明。
