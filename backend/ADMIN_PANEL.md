# 管理面板开发记录

## 第一版开发交接

第一版以 `1cf1b91`（接入时本机记录的 `PaperPulse/develop`）为基线，保存在
`feature/admin-panel` 的本地提交 `72638e5`。本地 `develop`（`21fab1b`）落后该基线 12 个提交。

### 已有功能

- **总览和采集任务**展示近期任务、模块状态、文章同步、图片回填和 LLM 批次。调度支持暂停与继续，暂停状态可跨重启保留。
- **内容和用户管理**支持期刊增删改、CSV 预览与批量导入、抓取启停、文章和图片缓存查询、用户角色与封禁、操作审计。
- **安装和设置**支持首次安装向导、管理员会话、LLM 凭据切换、SMTP 及抓取和并发参数维护。

### 本地开发

从 `backend` 目录安装依赖并使用统一入口。先准备独立的 PostgreSQL、Redis 和
`PAPERPULSE_DATA_DIR`，本地启动用 `--no-scheduler` 关闭定时任务。

```powershell
python -m pip install -r requirements.txt
python run.py --host 127.0.0.1 --port 8012 --no-scheduler
```

本工作区的管理预览为 `http://127.0.0.1:8010/admin`。单独的首次安装预览位于
`http://127.0.0.1:8011/setup`，两个端口使用各自的测试数据库和启动目录。
新开进程时选择空闲端口。安装码见启动输出，已初始化的实例访问 `/setup` 返回 404。
连接配置、备份与参数生效规则见 [首次配置与近期任务](INITIAL_SETUP.md)。

页面由 FastAPI 和 Jinja2 渲染，Bootstrap 与原生 JavaScript 随后端本地加载。
`app/routers/admin_web.py` 负责页面路由和渲染，管理数据写操作走 `/admin/api`，登录和登出走 `/admin/session`。
业务规则放在 `services/`，数据库事务放在 `db/`，页面文件在 `app/admin_templates/`。
继续沿用单进程调度、直白的函数和分支、关键处的中文注释，以及每个里程碑的独立复核。

### 迁移与验证

统一入口自动执行 Alembic 迁移。面板新增六个迁移，从 `f6a8c0d2e415` 接到唯一 head
`f60718293a4b`。开发时从 `backend` 运行：

```powershell
python -m alembic -c alembic.ini heads
python -m unittest discover -s tests -q
```

需要验证 PostgreSQL 和 Redis 时，使用下文的[隔离集成测试](#集成测试)。
第一版验收跑完 261 项测试，其中 249 项通过，12 项跳过（真实源站及已有的 ACS 测试）。已启用隔离的
PostgreSQL、Redis 集成测试，覆盖首次安装、同端口切换及重启登录。
`.env`、启动状态、缓存图片、虚拟环境和预览日志由 Git 忽略，测试账号只用于本地预览。

### 后续事项

- **日常运维**可后续加入任务和审计分页、日期与状态筛选、长表单字段级报错。

## 生产接入

### 现有部署

1. 在切换窗口前备份 PostgreSQL 和已使用的启动数据目录。保留原 Compose 项目名、数据库卷、图片卷和 JWT 根密钥。
   为 Compose 设置 `PAPERPULSE_POSTGRES_PASSWORD` 和 `PAPERPULSE_REDIS_PASSWORD`。
   已有 PostgreSQL 卷的账号密码由数据库角色决定，更改 Compose 配置不会修改角色密码。
   检查旧的 `.env` 是否包含原先被 Compose 忽略的连接地址。由 Compose 生成地址时删去旧值，
   保留自定义地址时在 `DATABASE_URL` 和 `REDIS_URL` 中填写完整连接，密码部分按 URL 编码。
2. 源码发布运行 `docker compose build backend`，使用已构建镜像时设置 `BACKEND_IMAGE` 并先拉取对应镜像。
   用 `docker compose config --quiet` 校验配置，然后在切换窗口运行 `docker compose up -d --no-build`。
   本次更新涉及 Redis 认证和网络，首次切换需要让 Compose 更新整组服务。若原实例已有
   `bootstrap.json`，先按下方步骤更新持久化连接。原有数据卷继续使用。
3. 首次以 `ADMIN_PANEL_ENABLED=0` 启动，确认 `GET /status`、普通 App 登录、期刊及文章接口、定时任务可用。
   只有通过反代提供公网访问时，才将原公开端口切换到默认回环绑定。先确认原业务域名能够访问新端口。
   启动检查仍要求 PostgreSQL、Redis 和 Alembic 迁移成功。旧镜像可能无法识别新 Alembic 版本，
   恢复旧版本前同时准备数据库和启动目录备份。
   直接降级 Alembic 会被仍等待结果的 LLM 批次阻止。切回旧镜像时使用切换前经验证的备份。
4. 沿用环境连接的旧部署没有管理员时，可在服务器执行
   `docker compose exec backend python -m scripts.grant_admin 已验证的现有用户名`。
   本地直接运行时从 `backend` 执行 `python -m scripts.grant_admin 已验证的现有用户名`。
   授权会写入审计，封禁账号无法通过此命令提升。

此前经首次向导安装的实例会优先读取持久化连接。新增 Redis 密码或修改数据库密码时，
先停机并备份，在原 Compose 项目中执行以下命令。更新工具会探测新连接并核对数据库里的安装身份与根密钥。

```powershell
docker compose stop backend
docker compose up -d --no-build --wait postgres redis
docker compose run --rm --no-deps backend python -m scripts.update_bootstrap_connections
docker compose up -d --no-build
```

### HTTPS 与逐步开放

后端默认发布于宿主机 `127.0.0.1:8000`，数据库和 Redis 只在 Compose 内网。
需要让同机反代访问时保留此绑定。配置反代覆盖转发头并保留原始 Host 及端口。以下片段用于
Nginx 的 TLS 虚拟主机。

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    client_max_body_size 10m;
}
```

代理使用独占入口时，将 `FORWARDED_ALLOW_IPS` 设为 Uvicorn 实际看到的可信代理 IP 或专用网段。
用浏览器确认登录 Cookie 带 `Secure`，并在 HTTPS 下完成
登录和同源保存。新安装使用 `/setup`，可通过服务器日志读取安装码，完成后该路径返回 404。

当普通 API 与 TLS 代理共用后端端口，且应用收到的 TCP 来源无法区分代理和直连时，
在后端环境文件设置 `ADMIN_PUBLIC_ORIGIN=https://api.example.com`，按实际域名和端口填写。
面板使用同站路径加载样式和脚本。管理 Cookie 的请求校验使用该 HTTPS 来源，
并要求公网写请求带同源 `Origin`。保留 Uvicorn 的默认代理信任范围，避免信任共享的 Docker 网关。
Nginx 或其他边缘代理继续负责终止 TLS 和保留原 Host。配置后，基于 Cookie 的管理登录使用
指定的 HTTPS 域名，普通 API 和 Bearer 管理 API 继续使用已有地址。

启用 `ADMIN_PANEL_ENABLED=1` 后，按下列顺序为 `ADMIN_WRITE_MODULES` 累加模块。修改启动配置后
执行 `docker compose up -d --no-deps --force-recreate backend`。每次放开一个模块后，
确认其 API、对应页面和审计，再开放下一项。
Compose 从 `backend/.env` 或 `BACKEND_ENV_FILE` 指定的文件读取这些应用设置及代理地址。

| 阶段 | 新增配置 | 验收 |
| --- | --- | --- |
| 只读 | `ADMIN_WRITE_MODULES=` | 管理员可登录，能查询近期状态、期刊、文章、图片缓存、用户和任务，写请求返回 409 |
| 期刊 | `journals` | 新增、编辑和删除测试期刊，验证 CSV 预览、确认和审计 |
| 采集 | `crawler` | 受控期刊手动抓取，确认暂停等待当前步骤收尾，恢复后核对下一轮图片、摘要和文章记录 |
| 用户 | `users` | 调整专用测试账号角色或封禁，核对原客户端权限及审计 |
| 摘要 | `llm` | 验证配置保存、新旧批次的连接隔离及部分输出，确认后才使用批次重新排队 |
| 邮件 | `mail` | 配置受控 SMTP，先用面板认证检查，再用测试账号验证 App 验证码发送 |

### 故障隔离与回退

- 面板使用独立的路由、模板和静态文件入口。加载或请求失败时管理路径返回 503，业务健康检查继续响应。
  同时仅接收四条管理请求，JSON 请求限 1 MiB，CSV 限 10 MiB。管理请求使用独立的两连接数据库池。
  业务和面板共用一个容器、进程和数据库，健康探针使用 `/status`。
- 任务记录不可用时采集继续。运行配置短时读取失败时，业务使用当前进程最后确认的快照。
  冷启动无法确认 LLM、SMTP 或 Elsevier 目的地时暂停相应外部调用。部署人员显式配置
  `ADMIN_CONFIG_FALLBACK_TO_ENV=1` 后允许回退环境值。
- 调度启动时恢复已保存的暂停状态。冷启动读不到控制表时按内存初始值运行，
  之后在任务准入时最多每 30 秒尝试一次恢复。状态页读成功也会恢复，运行时已生效的暂停保留在内存。
- 可移除有问题的写入模块，或设置 `ADMIN_PANEL_ENABLED=0` 关闭入口后重建后端容器。
  已提交配置、封禁、期刊规则和暂停状态继续生效。需要撤销时执行对应恢复操作。
- 普通登录与面板登录共用限流，每个登录名每 15 分钟最多尝试 10 次，用户名和邮箱分别计数。
  已登录的 App 刷新令牌走独立流程。
- 当前自动 LLM 重试没有退避或次数限制。供应商已不可用的旧批次，确认业务允许重提后再重新排队。

### 本地演练

- 隔离 Compose 验证了 HTTPS 首次安装、同源校验和 Secure Cookie。按顺序启用五个写入模块，
  每次检查普通客户端登录、期刊和文章请求，关闭面板再复测业务接口。
- 使用旧版 Alembic 基线和普通账号验证升级。面板关闭时业务照常启动，定时任务完成首轮运行，
  通过服务器命令授权账号后可登录只读面板并查询授权审计。
- 在已安装实例演练启用新 Redis 密码，停机更新启动目录后正常登录，安装身份和根密钥保持一致。
  同一个镜像注入面板加载故障时，管理入口返回 503，业务健康接口返回 200。
- 摘要和邮件连接使用可控测试数据，演练中未连接真实供应商。真实提供方验收在目标部署中执行。

### 本机准生产

本机 Compose 项目为 `paperpulse-admin-staging`。从本机旧 PostgreSQL 库只读导出后，
恢复至独立数据卷并由统一入口自动迁移。复制前源库有 31120 条期刊和 2928 篇文章，
升级后的副本保留相同记录，再加入专用测试账号、期刊和文章。

- 本机反代提供 `http://127.0.0.1:8000/admin` 和 `https://localhost:8443/admin`，HTTPS 使用测试证书。
  后端、PostgreSQL、Redis 和测试服务都位于内部网络。准生产使用独立 JWT 根密钥、数据库和缓存凭据。
- 实际走过面板关闭、只读和五个写入阶段。普通客户端登录、刷新、期刊和文章接口在切换后仍可用。
  也验证了旧刷新令牌重放被拒绝，以及封禁解除后已有的 App 会话可以恢复使用。
- 采集复用正常调度器和浏览器，RSS、文章和图片由内网测试服务提供。
  LLM 使用内网 Models 测试服务，SMTP 经验证证书的 STARTTLS 向内网接收端实际投递。
  本次只启用内网测试期刊，新 LLM 批次提交关闭。
- 本机测试账号及反代配置放在被 Git 忽略的 `.venv/admin-staging/`。原库、原 Docker 项目和原预览可继续独立使用。

以下为各阶段的实施和验收记录。当前启动方式和功能范围见本节及 [首次配置与近期任务](INITIAL_SETUP.md)。

## 实施顺序

1. 信息整理和只读查询接口（完成，独立 review 通过）。
2. 期刊与抓取器操作（完成，独立 review 通过）。
3. 管理员登录与会话（完成，review 发现的一项问题已修复并复核通过）。
4. 最后接入 UI（完成，独立 review 通过，浏览器验收通过）。
5. 图片缓存监视与用户管理后端（完成，独立 review 及修复复核通过）。
6. 图片缓存与用户管理页面（完成，独立 review 和浏览器验收通过）。
7. 期刊元数据增删改（完成，独立 review、真实 PostgreSQL 验证通过）。
8. LLM API 配置后端（完成，独立 review 及修复复核通过）。
9. 期刊维护、LLM 与配置页面（完成，独立 review 和浏览器验收通过）。
10. CSV 批量导入（完成后端及 UI 独立 review，支持整份期刊目录）。
11. 邮件、抓取与性能运行配置，及五个主菜单整理（独立后端/UI review 通过）。
12. 首次安装向导、近期任务记录、LLM 配置切换与调度暂停（均已通过独立复核）。
13. 宽窄屏布局、首页状态栏和图片回填记录（独立复核和浏览器验收通过）。

## 里程碑 1：只读信息接口

接口由生产 FastAPI 应用注册，路径为 `/admin/api`。
本里程碑不增加写操作，也不修改数据库结构。

### 数据访问路径

`FastAPI 管理路由 → AdminService → AdminRepository → PostgreSQL`

后续 Jinja2 页面可以直接调用同一个 `AdminService`，无需 HTTP 请求自身 API。
模板不执行 SQL，数据访问层不依赖 HTTP 或页面。

### 权限

先通过现有 `/auth/login` 获取 Bearer access token，在请求头传入：

```text
Authorization: Bearer <access_token>
```

管理接口复用现有签名与 Redis 会话校验，然后每次查询数据库中的用户角色。
只有 `users.role = 3` 可以访问；普通、VIP、封禁用户均返回 403。
已删除用户、无效或过期令牌、已撤销会话返回 401；身份服务不可用时拒绝访问。
首个里程碑未提供角色变更入口。现已由受保护的用户管理接口提供角色调整，仍不自动创建生产管理员账号。

### 接口

| 方法与路径 | 用途与参数 |
| --- | --- |
| `GET /admin/api/me` | 当前管理员 ID、用户名、角色，不含密码或令牌 |
| `GET /admin/api/overview` | 期刊抓取开关、文章摘要状态、用户数量汇总 |
| `GET /admin/api/publishers` | 出版商分组、期刊数、已启用期刊数，含未填写出版商的分组 |
| `GET /admin/api/journals` | `q`、`publisher`、`crawler_enabled`、`limit`、`offset` |
| `GET /admin/api/journals/{id}` | 期刊资料、文章数、订阅数、最新文章日期 |
| `GET /admin/api/articles` | `q`、`journal_id`、`summary_state`、`limit`、`offset` |
| `GET /admin/api/articles/{id}` | 文章元数据、原始摘要、结构化摘要和 LLM 摘要 |

分页返回 `items`、`total`、`limit`、`offset`；默认每页 50 条，最多 100 条。
期刊按 ID 升序，文章按 ID 降序。详情不存在返回 404，参数错误返回 422。
查询成功响应带 `Cache-Control: no-store`。

期刊搜索覆盖名称、缩写、官网及 RSS 地址；文章搜索覆盖标题与 DOI。
搜索忽略大小写，去除首尾空格；`%`、`_` 和反斜杠按普通字符处理。
出版商按原始名称精确筛选。管理列表包含未配置 URL、已停用和未关联期刊的记录，
不沿用普通用户客户端的可用期刊/摘要已完成过滤。

### 统计口径

- `summary_ready` / `ready`：`llm_summary IS NOT NULL`。
- `summary_pending` / `pending`：摘要和 `llm_status` 都为 NULL。
- `summary_submitted` / `submitted`：摘要为 NULL，但 `llm_status` 非 NULL。
- `summary_state=all`：不按摘要状态筛选。

`submitted` 只代表数据库保留了提交标记，不保证远端任务仍在运行。
本阶段不返回“抓取成功率”“最近抓取时间”等缺少持久数据支持的指标。
`latest_article_date` 是文章发布日期，不能解释为抓取时间。

### 本地检查

从 `backend` 目录执行（使用已安装后端依赖的 Python）：

```powershell
python -m unittest tests.test_admin_service tests.test_admin_api -v
python -m unittest discover -s tests -v
python -c "from app.main import app; print(len(app.routes))"
```

管理员测试使用独立 SQLite 内存数据库验证实际查询和 HTTP 合约，
不会读取项目 `.env` 或连接已有 PostgreSQL/Redis。真实令牌校验使用测试签名密钥，
Redis 会话读取替换为测试桩。PostgreSQL 实机查询另行验证，不能以 SQLite 测试替代。

### 本轮验证与独立 review

- 新增管理员 Service/API 测试 19 项通过。
- 全后端测试 111 项完成、12 项既有跳过、无失败；未开启真实外网站点测试。
- Python 语法编译、`app.main` 导入和管理路由注册检查通过。
- 独立子代理 `review_admin_read_api` 已完成 review，并独立重跑上述测试。
  未发现需要阻止本里程碑交付的明确缺陷；分层、浅嵌套及注释符合可读性要求。
- 本机 Docker daemon 未运行，本轮未验证真实 PostgreSQL 查询和真实 Redis 会话。
  后续接入实际环境时补充联调，不能把本轮结果理解为已完成生产环境验证。

以上为第一个里程碑当时的验证记录。后续真实数据库与会话联调结果见下文。

## 里程碑 2：期刊与抓取器操作

- `POST /admin/api/journals/crawler-mode`：`{"ids": [1, 2], "mode": "auto"}`。
  `mode` 支持 `auto`、`enabled`、`disabled`；一次最多 100 本，重复 ID 合并。
- `GET /admin/api/fetchers`：登记的出版商/抓取器及当前期刊数量，不推测源站可访问性。
- `POST /admin/api/fetch-runs`：`{"ids": [1, 2]}`，返回 202 和 `run_id`，后台执行所选抓取。
- `GET /admin/api/fetch-runs`：最近的手动抓取运行记录，`limit` 最多 100。
- `GET /admin/api/audit`：最近的管理员操作记录，`limit` 最多 100。

迁移 `a1b2c3d4e506` 增加 `journals.crawler_override` 和审计/手动抓取记录表。
NULL 表示跟随原有订阅自动开关；TRUE/FALSE 强制启用/停用。
抓取流程使用 `COALESCE(crawler_override, crawler_enabled)`；原有关注/取关行为不必改变。
管理查询返回有效 `crawler_enabled`、原自动状态 `automatic_enabled` 和 `crawler_mode`。

批量更改和审计记录在同一事务内提交，找不到任一 ID 时整批失败。
手动抓取拒绝已停用、无地址或未登记抓取器的期刊，且与定时任务共用现有工作锁。
抓取执行时再次按有效开关筛选；接受请求后停用的期刊可以被跳过。
本阶段手动抓取只执行文章抓取，不启动 LLM 摘要提交。

运行状态为 `queued`、`running`、`finished`、`failed`、`interrupted`。
`finished` 表示抓取函数返回，不等于每篇文章或每本期刊均成功；具体诊断仍查服务日志。
服务重启把遗留的 queued/running 记录标为 interrupted，不自动重试，以免重复访问源站。

部署沿用 `run.py` 的**单进程**模式。调度锁为进程内锁，当前不支持多 worker/多副本调度。
后台操作不是外部持久任务队列，服务被终止时不能保证完成。

独立子代理 `review_admin_operations` 已检查并独立重跑 31 项管理测试、2 项 PostgreSQL 测试，
均通过，无阻塞发现。

## 里程碑 3：管理登录与会话

- `GET /admin/session/csrf`：获取登录 nonce，同时设置临时 HttpOnly cookie。
- `POST /admin/session/login`：JSON 包含 `username`、`password`、`csrf_token`。
- `GET /admin/session`：当前管理员身份与写操作用的 CSRF token。
- `POST /admin/session/logout`：撤销 Redis 会话并清除 cookie。

复用现有账号密码校验，只有数据库 role=3 的账号能登录。
会话固定 1 小时过期，随机令牌放在 HttpOnly、SameSite=Strict、Path=/admin 的 cookie 中，
Redis 以令牌哈希为键，不向 localStorage 保存令牌。非本机回环部署必须使用 HTTPS。
每次管理请求重新读取数据库角色，降权或删除立即影响后续访问。

Cookie 写请求携带 `X-Admin-CSRF`；包括只读在内的 Cookie 管理请求拒绝不同 Origin。
这也防止原有宽松 CORS 被用来跨站读取管理员数据。
登录有账号与来源双重次数限制；Redis 不可用时拒绝登录/访问，不绕过鉴权。
App 原有的 Bearer 登录、刷新和客户端接口保持原有调用方式。

独立子代理 `review_admin_sessions` 发现非 ASCII CSRF 输入会触发 TypeError，
已改为字节比较并补充回归测试；子代理复核 10 项会话测试通过。
真实 PostgreSQL + Redis 的密码登录、cookie 查询、CSRF 写操作、注销撤销已独立验证通过。
HTTPS 反向代理下的跨站浏览器测试尚未执行。

## 里程碑 4：真实数据 UI

入口 `/admin`，未登录跳到 `/admin/login`。页面包括运行概览、期刊筛选/详情、
文章筛选/详情、抓取器映射、手动抓取记录与审计记录。
采用已确认的 FastAPI + Jinja2 + Bootstrap + 少量原生 JS，无 Node/npm 构建。
Bootstrap 随后端本地托管，保留 MIT 许可头；原模拟示例继续通过独立模块运行。

页面直接调用 Service；写操作走受保护的管理 API。
页面时间以香港时间 UTC+8 展示，API 保留原始时间及时区。
长摘要以转义纯文本展示，原文地址只允许 HTTP(S)，不会直接执行数据库中的 HTML。
抓取前会提示访问源站；执行状态未完成时，记录页每 10 秒刷新。

独立子代理 `review_admin_ui` 已复核 UI/接口连接与时间显示，独立运行 6 项页面测试通过。
浏览器已验收真实登录、概览、批量强制停用、恢复自动、审计记录、文章摘要详情与注销。

## 启动与环境

正式环境先安装更新后的 `requirements.txt`，沿用后端 README 的 PostgreSQL/Redis 配置：

```powershell
cd backend
python -m pip install -r requirements.txt
python run.py
```

`run.py` 自动执行 Alembic 迁移。直接用 uvicorn 启动前需自行执行 `alembic upgrade head`
并初始化 Redis，故推荐统一入口。容器部署需要构建本分支镜像，默认的远端旧镜像不包含本地改动。
不要将 `--workers` 或多副本用于当前调度模式。

全新实例通过首次安装向导创建首位管理员。已有管理员的部署沿用原账号和 JWT 根密钥。

### 本轮独立本机预览

预览只连接以下可丢弃测试容器，无持久卷，不连接现有应用数据库：

- PostgreSQL：`paperpulse-admin-pg-fb6a`，仅绑定 `127.0.0.1:55432`。
- Redis：`paperpulse-admin-redis-fb6a`，仅绑定 `127.0.0.1:56379`。
- 浏览器：`http://127.0.0.1:8010/admin`。
- 测试账号：`admin_preview` / `Preview-PaperPulse-2026`，只存在于独立测试库。

`scripts/seed_admin_preview.py` 只允许固定本机端口和 `paperpulse_admin_test` 数据库。
它添加测试数据但不覆盖现有用户密码；期刊地址为 `example.invalid`，不能用来验证真实源站抓取。
`ADMIN_PREVIEW_MODE=1` 只控制“独立测试数据库”提示，不会跳过鉴权或切换数据源。
本轮预览使用 `--no-scheduler`，防止示例期刊自动发起抓取；手动抓取接口仍可用。

### 集成测试

默认单元测试不连接真实数据库；显式设置两个测试 URL 后执行：

```powershell
python -m unittest tests.test_admin_postgres -v
```

变量为 `ADMIN_TEST_DATABASE_URL`（PostgreSQL URL）和 `ADMIN_TEST_REDIS_URL`（Redis URL）。
PostgreSQL 每次使用随机新 schema，Redis 使用相同随机前缀；测试结束只清理该范围，
不会使用 `.env`、删除 public schema 或执行 FLUSHDB。
真实源站抓取、实际 LLM 和生产环境部署不在本轮验证范围内。

## 初版收尾验证

- 全量 142 项测试：130 项通过，12 项既有跳过，无失败。
  此次显式开启 PostgreSQL 与 Redis 集成测试，三个集成测试均真实运行。
- Python 编译、两个生产 JS 文件语法、版本一致性、Git diff 格式检查通过。
- 四个里程碑均完成独立子代理 review，唯一发现的 CSRF 输入问题已修复并复核通过。
- 浏览器预览连接真实独立测试数据库；操作后数据和审计记录持久化，退出后重新登录可用。
- `feature/admin-panel` 的改动保持未提交、未推送；未部署到现有生产环境。

## 图片缓存监视与用户管理增补（2026-11-06 收尾）

继续使用现有数据库字段，无新增迁移、无新技术栈；新增代码采用直白分支并在关键处配中文注释。

### 图片缓存监视

- 页面：`/admin/image-cache`。
- `GET /admin/api/image-cache/summary`：数据库状态数量、到期失败数、缓存目录所在磁盘可用空间。
- `GET /admin/api/image-cache`：支持 `q`、`state`、`limit`、`offset`。
  `state` 为 `all/cached/pending/failed/unknown/no_source/retry_due`。
- 记录返回原始缓存状态、失败次数、下次重试时间及当前页文件状态/大小。
- 数据库有缓存标记的记录仍检查文件；普通非空文件需能读取一个字节才显示存在，
  文件不存在、空文件、不可读取分别显示。检查不解析整张图片，不保证内容可以解码。
- 每页最多检查 100 个文件，不遍历整个缓存目录，不下载或重试图片，不修改失败冷却时间。
  页面“本页文件合计”和“本页缺失”不能解释为全局缓存大小或全局缺失数量。
- 失败重试口径与回填器一致，并排除没有有效图片源的文章；NULL/未识别状态单独列为未知。

独立 `review_admin_operations` 发现元数据可读但内容不可读时会误报文件存在，已增加一字节读取检查，
并由子代理独立复跑 6 项缓存测试确认修复。新页面已通过 `review_admin_ui` 审查。

### 用户管理

- 页面：`/admin/users`、`/admin/users/{id}`。
- `GET /admin/api/users/summary`：按角色统计用户数。
- `GET /admin/api/users`：用户名/邮箱搜索、角色筛选、分页。
- `GET /admin/api/users/{id}`：账号资料与订阅、收藏、已读数量，不读取密码哈希。
- `PATCH /admin/api/users/{id}/role`：`{"role": 0, "expected_role": 1}`。
  角色为 0=封禁、1=普通用户、2=VIP、3=管理员；解封时选择普通用户或 VIP。
  expected_role 必须与当前记录一致，避免旧页面覆盖他人的更改。
- 角色变更与审计同事务；按固定顺序锁定管理员记录，保护最后一个管理员，禁止修改自己的角色。
  事务内重新确认操作者仍是管理员，并发互相降权场景已在真实 PostgreSQL 上验证。
- 封禁用户不能密码登录、刷新令牌或用已有令牌继续访问 App 业务接口。
  解封后，尚未过期的访问令牌可恢复使用；没有声称永久撤销全部令牌。
- 当前不提供用户删除、密码重置或邮箱编辑。

`review_admin_operations` 独立检查后端与封禁路径；`review_admin_ui` 独立检查角色确认、
PATCH/CSRF、分页和不可信文本转义，均已通过。浏览器验证测试用户封禁、解封与两条审计记录。

### 增补验证

- 全量 162 项：150 项通过，12 项既有跳过，无失败。
- 五项真实 PostgreSQL/Redis 集成测试通过，包括管理员并发降权、角色审计回滚和缓存查询。
- 页面测试 9 项通过；浏览器验证到期失败筛选与文件存在记录，未访问图片源站。
- 预览脚本补充普通/VIP/封禁测试用户及缓存样例；图像由本地生成的小 WebP 充当，
  所有数据仍只写入固定本机隔离测试库，不覆盖已有账号密码。
- 所有改动继续未提交、未推送，未部署生产环境。

## 期刊维护、LLM API 与环境配置增补（2026-11-06）

### 期刊资料读写

- `/admin/journals/new` 新增期刊，详情页的“编辑资料与来源”进入完整编辑表单。
- 支持名称、缩写、出版商、官网/抓取地址、RSS、ISSN/eISSN、IF、5 年 IF、JCR 分区、
  中科院升级版/基础版分区。地址只接受不含登录凭据的 HTTP(S) URL。
- `POST /admin/api/journals` 创建，返回 201 和资料；新增默认跟随订阅启停。
- `PUT /admin/api/journals/{id}` 完整保存，携带 `expected_updated_at`；留空的可选字段清为 NULL。
- `DELETE /admin/api/journals/{id}` 携带 `name_confirmation` 和 `expected_updated_at`。
  只有没有文章、订阅和非文章记录引用的期刊才能删除；不级联删除业务数据。
- 版本冲突、重名、引用保护或任务忙时返回 409，记录不存在返回 404。
- 写操作与审计在同一事务，复用原目录版本触发器通知客户端刷新。
  复用单进程工作锁，避免抓取按旧名称建文章期间改名。
- RSS 优先；未配置 RSS 时，现有抓取流程使用官网地址。具体解析仍由出版商抓取器决定，
  维护地址不会自动增加新出版商支持，也不自动连接源站校验。

### LLM API 管理

页面 `/admin/settings` 管理一组正在使用的 OpenAI 兼容服务，不引入多供应商路由。

| 接口 | 用途 |
| --- | --- |
| `GET /admin/api/settings/llm` | 生效参数、来源、配置版本及是否有密钥，不返回密钥或密文 |
| `PUT /admin/api/settings/llm` | 保存完整参数，携带 `expected_revision` |
| `POST /admin/api/settings/llm/reset` | 按版本恢复环境默认值 |
| `POST /admin/api/settings/llm/test` | 请求已保存配置的 Models 接口，不提交模型调用 |
| `GET /admin/api/settings/environment` | 环境变量接入范围，仅包含名称、状态和说明 |

可控项包括 API 地址、模型、密钥、允许提交新批次、请求超时、每轮提交上限、Temperature 和 Top P。
数据库覆盖值优先于 `.env` 默认值，不修改 `.env` 文件；每次新提交读取快照，
在途请求期间参数固定。无效的环境数字回退代码默认值并记录字段名警告，不阻断面板修正。

密钥输入留空保留原值；“清除数据库密钥”回退环境中的 `LM_API_KEY`。
密钥通过 `cryptography` 的 Fernet 加密后入库，加密密钥由部署中的 `JWT_SECRET` 按用途派生。
备份时保留数据库和原 `JWT_SECRET`；更换该根密钥后，旧密文不能解密，需要重新保存 API 密钥
或恢复环境配置。JWT_SECRET 本身始终留在部署环境，不提供面板编辑入口。
校验错误不回显密钥输入，审计仅保存修改动作与配置版本。

迁移 `e5f60718293a` 为批次保存加密连接快照，保存与恢复仅使用配置版本和数据库行锁，
不占用整轮任务锁，也不要求远端批次全部结束。切换后新提交读取新配置，旧批次继续
使用原地址、原密钥和原超时；环境回退密钥也会固定到快照。旧版本的未完成批次在
第一次切换时，同事务固定当前已知的原连接；升级前不能先在部署环境中撤换旧凭据。
新提交使用独立本地引用，避免不同服务商返回相同 Batch ID 时串用连接。
快照与文章提交标记同事务保存，不返回管理 API，不写入审计。终态收尾后删除无引用快照。
暂停新提交仍回收已有批次；即使当前配置没有密钥，也能领取已绑定旧连接的结果。
单个旧连接失败仅记录该批次错误，不阻断其他批次。服务商撤销旧密钥后，快照无法
恢复其权限，因此应保留旧密钥有效，直到旧任务收尾。
完成、过期、取消或失败的批次会释放尚无有效摘要的文章，部分错误计为部分失败，
下一次提交会重试这些文章；当前没有次数或退避上限，持续性错误可先暂停新提交排查。
Models 检查有 20 秒超时上限、不自动重试；成功不代表服务商一定支持现有 Batch/JSON 参数。
本轮仅用 SDK 测试桩验证该检查，不调用真实服务商。

### .env 哪些适合迁入面板

当前工作树没有实际 `backend/.env`，清单依据 `.env.example` 和代码中的实际读取位置，
不读取其他工作树的秘密值。

| 范围 | 配置及说明 |
| --- | --- |
| 已完成 | LLM 地址、密钥、模型、摘要参数；SMTP 配置；Elsevier_KEY；HTTP/RSS 回退用户代理、超时、重试；文章/图片并发和批次预算 |
| 已完成，下一轮重建 | BROWSER_POOL_SIZE、BROWSER_MAX_PAGES；旧池关闭后按新容量建立浏览器池 |
| 保留部署环境 | DATABASE_URL、REDIS_URL、JWT_SECRET、DB_* 超时、浏览器通道/无头模式、构建版本 |
| 声明未生效 | CORS_ORIGINS 目前未被 CORS 中间件读取，修改该变量不会改变通配配置 |
| 离线工具 | EASYSCHOLAR_SECRET_KEY 没有接入当前后端 API/调度，不能把保存密钥解释为自动更新 IF/分区 |

上述运行项现均已接到实际消费代码。SMTP 按次读取，抓取和线程池按下一轮读取，
浏览器池在旧资源关闭后重建。详见文末运行配置增补。

### 本轮验证与独立 review

- `review_journal_crud` 独立检查 CRUD、锁、删除引用、版本触发器与审计，无阻塞问题。
- `review_llm_settings` 发现环境数字在数据库覆盖前解析的问题，已修正并复核通过。
- `review_journal_settings_ui` 检查页面、CSRF、密钥保护、错误恢复和测试桩隔离；
  复核时发现登录表单原生 GET 回退会暴露密码，已改为 POST 并补回归测试。
- 浏览器发现旧脚本缓存阻止新表单监听，已加入静态脚本版本参数；所有写入表单显式 POST 回退，
  避免脚本失效时把密钥等内容写入 URL。UI 子代理复核通过。
- 独立测试库浏览器验收新增期刊、编辑 RSS/IF、保存 LLM 参数及三条审计记录。
  预览 LLM 地址为 `example.invalid`，无密钥并暂停新提交；没有发起真实抓取或 LLM 请求。
- 最终全量 182 项：170 项通过，12 项既有跳过；七项真实 PostgreSQL/Redis 集成测试全部运行。
  Python 编译、生产 JS 语法、项目版本一致性和 Git diff 格式检查通过。
  所有代码继续不提交、不推送，HEAD 仍为 develop 基线 `1cf1b91`。

## CSV 批量导入期刊

入口：期刊列表的“CSV 批量导入”，地址 `/admin/journals/import`。
选择 CSV 后点“上传并预览”，核对数量、错误和字段变更，再点“确认导入全部数据”。
可下载只有表头的模板，也可使用仓库 `journals.csv`。无需增加前端构建或文件解析依赖。

### 匹配与更新规则

- 必须包含 `name`。有 `id` 时按该 ID 更新；ID 不存在则按指定 ID 新增。
  `id` 留空或省略时，按完整期刊名称精确匹配；不存在则自动分配 ID 新增。
  ID 不会被重编号，名称与其他 ID 冲突时拒绝导入，不合并期刊、不交换期刊身份。
- 缺少整列时保留原值，存在但单元格为空时清除该可选字段。
  新增行缺少可选列时使用默认值。`name` 不可空，`sci` 列存在时不能留空。
- 兼容原表头 `if/if5/casup/casbase`，也接受 API 字段名
  `impact_factor/impact_factor_5year/cas_upper/cas_basic`；不能同时提供同一字段的两种别名。
- `sci` 在既有目录和客户端中表示 Q1–Q4：0=未标记、1–4=Q1–Q4。
  本轮修正之前管理表单把该字段当布尔值的问题，已有分区不会被编辑表单压成 0/1。
  缩写长度上限同时放宽到 300，覆盖既有目录中最长 135 字符的条目。
- 不接受抓取开关或其他未知列；不会删除未在 CSV 中出现的期刊，不修改订阅、文章或抓取模式。
  若需改名，提供现有 ID；省略 ID 并改变名称会被视为新增。

例如，只维护 IF 与 RSS：

```csv
id,name,if,rss_url
1,Nature,10.5,https://example.invalid/nature/rss
,新期刊,4.2,https://example.invalid/new/rss
```

### 验证、确认与原子性

- 文件最多 10 MiB、50000 条记录（中间空行也计入条数上限）；支持 UTF-8/BOM 和 GB18030/GBK。
- 完整校验所有行。错误返回实际 CSV 起始行号，最多显示前 100 条；任何错误都会阻止整批确认。
  重复 ID、重复名称、名称占用、无效数值/地址、列数错误均需修正后重新上传。
- 有效预览只显示前 100 条，包含变更前后值；最终处理整份文件，未变化行不执行 UPDATE。
- 预览计划暂存现有 Redis，15 分钟有效，每个管理员最多一份。
  生成新预览使旧令牌失效，换账号不能确认他人的预览；文件内容不落盘。
- CSV 预览期间调度可以继续。确认时使用任务工作锁并比较所有目标的资料/时间快照，
  任一目标在预览后变化或新增目标已被占用，则拒绝整批并要求重新预览。
- PostgreSQL 确认只锁待改的期刊，未涉及期刊的用户关注可以继续。同一期刊的写入可能短时等待，
  管理导入遇到锁竞争会尽快返回。每类批量写入用一条 SQL，更新、新增和数量审计同事务提交。
- 新增时显式 ID 最高为 2147000000，较大的已有 ID 仍可更新。显式 ID 导入的序列调整随事务回滚。
- 审计不保存 CSV 原文、密钥、来源 URL 或整份字段值。

| 方法与路径 | 用途 |
| --- | --- |
| `GET /admin/api/journal-import/template` | 下载带 UTF-8 BOM 的表头模板 |
| `POST /admin/api/journal-import/preview` | CSV 原始字节，Content-Type 为 text/csv，返回汇总、错误、前 100 条预览及确认令牌 |
| `POST /admin/api/journal-import/confirm` | JSON `{"token":"预览令牌"}`，只使用服务端原计划，不接受客户端改写行内容 |

所有接口沿用管理员权限；Cookie 写请求携带 CSRF。超限返回 413、不支持的格式返回 415，
预览过期/版本冲突/任务忙返回 409，Redis 暂不可用返回 503。

### 独立 review 与验证

- 后端由 `review_journal_crud` 独立 review，发现多行单元格后的错误位置偏移，已修正并复核通过。
- UI 由 `review_journal_settings_ui` 独立 review，上传、CSRF、转义、文件切换失效、确认和分区保值均通过。
- 真实 PostgreSQL/Redis 的随机隔离 schema 完成 31,120 行目录导入与相同文件重传：
  首次新增 31,119 行并更新一个 fixture，重传 31,120 行均判定无变化，不刷新目录版本。
  整份目录测试约 13 秒；此数字是本机测试用时，不作为生产性能承诺。
- 测试覆盖部分列保留/清空、跨管理员/过期令牌、陈旧快照、整批审计回滚、
  指定/自动 ID 混合及序列推进、文件与列表边界。
- 最终全量 199 项：187 项通过、12 项既有跳过；九项真实 PostgreSQL/Redis 集成测试运行通过。
  Python 编译、JS 语法和 Git diff 格式检查通过。
- 浏览器验证无效 IF 的行号提示和确认禁用、更换文件清空旧预览、字段变更前后值、
  最终新增 1 本/更新 1 本的成功提示及对应一条汇总审计。
- 继续未提交、未推送，未连接生产库或真实源站。

## 运行配置接入与菜单整理

主菜单收为五个入口，原页面路径全部保留，书签和 API 调用无需迁移：

| 主入口 | 页面内页签 |
| --- | --- |
| 总览 | 数据库统计与近期操作 |
| 内容管理 | 期刊（含编辑/CSV 导入）、文章、图片缓存 |
| 用户管理 | 用户查询、详情和角色调整 |
| 采集任务 | 抓取器、运行记录 |
| 系统设置 | 摘要服务、邮件、抓取与性能、配置范围、操作记录 |

新增迁移 `c3d4e5f60718` 在原运行配置表内建立 `mail`、`crawler` 两组独立版本记录，
不新增配置存储技术。两组与 LLM 一样，数据库覆盖环境默认值，恢复默认值只移除本组覆盖。
PUT 为完整表单保存，携带 `expected_revision`；陈旧版本返回 409。写入及审计同事务。
SMTP 和 Elsevier 密钥均只写、加密保存，留空保留，清除后回退环境密钥；读接口和验证错误不回显秘密值。
加密仍依赖部署中的 JWT_SECRET，备份和根密钥变更规则与 LLM 配置相同。

### 邮件

页面 `/admin/settings/mail`；API 为 `GET/PUT /admin/api/settings/mail`、
`POST /admin/api/settings/mail/reset`、`POST /admin/api/settings/mail/test`。
可设置服务器、端口、用户名、发件人、密钥、STARTTLS/SSL 和连接/读写超时。
新增可选默认环境项 `SMTP_SECURITY=starttls`、`SMTP_TIMEOUT_SECS=20`。

验证码每次发送前读取一份配置快照；保存不打断已经建立的 SMTP 连接。
两种 TLS 模式均校验证书。发件人留空时使用 SMTP 用户名。
连接检查只建立 TLS 并认证，不发邮件。面板不提供任意收件人的测试发信功能。
配置缺失、读取失败或服务商错误统一交给验证码路由的失败回滚路径，撤销预占验证码、间隔和配额。
服务商异常不记录原文，避免认证信息通过日志泄露。

### 抓取与性能

页面 `/admin/settings/crawler`；API 为 `GET/PUT /admin/api/settings/crawler`、
`POST /admin/api/settings/crawler/reset`。

- HTTP/RSS 回退请求标识、RSS 请求超时；浏览器导航超时、尝试次数、默认等待和 RSC 跳转等待。
- Elsevier API 密钥只在需要的抓取器中解密，普通抓取和图片任务只读非秘密参数。
- 文章详情并发/时间预算，图片下载并发/时间预算。
- 浏览器实例数及每实例页面上限。

管理抓取每轮读取一次非秘密配置，通过 ContextVar 传递给异步任务及 `to_thread`；
每个抓取器继续使用该轮快照，不在每个页面请求时查询数据库。
Elsevier 密钥在该轮第一次需要时读取并保留，管理工作锁保证轮内不能保存新的抓取配置。
图片回填在每批开始时读取并创建固定大小的线程池，已有批次不受中途保存影响。
旧浏览器池由原有 finally 流程关闭；下一轮容量变化时替换空闲管理器，活动池拒绝更换容量。
抓取配置的保存/恢复复用调度工作锁，运行或等待任务期间返回 409；邮件保存不占用该锁。
定时调度启用时，抓取参数还要求先暂停调度，待当前步骤和排队周期收尾后保存；
未启用定时调度时可在空闲状态保存。暂停/继续及其生效边界见 INITIAL_SETUP.md。

普通 HTTP 的 User-Agent 仅用于 requests 回退路径；curl_cffi 的浏览器指纹请求及真实浏览器保留原生标识。
各参数有输入范围；无效环境值使用代码默认值并仅记录字段名，合法数据库覆盖值优先。
独立离线解析工具在没有 DATABASE_URL 时仍可使用环境默认值；生产统一入口始终使用数据库配置。
数据库/Redis 地址、JWT 根密钥、DB_* 超时、浏览器通道/无头模式和构建版本仍由部署环境管理。
`CORS_ORIGINS` 未接入、EasyScholar 仍为离线用途，配置范围页如实展示。

### 验证与独立 review

- `review_llm_settings` 独立检查运行配置及消费路径，发现 SMTP 配置缺失时验证码配额未回滚，
  已修复并通过验证码 API 回归；未发现其他待修复问题。
- `review_journal_settings_ui` 独立检查五个主入口、旧深链接、页签、表单范围/类型、秘密值、
  POST 回退、缓存版本、CSRF 与错误恢复，通过。
- 全量 214 项：202 项通过、12 项既有跳过；十项真实 PostgreSQL/Redis 集成测试运行通过，
  包含新迁移、配置实际读取、并发版本冲突及审计回滚。
- SMTP/抓取/LLM 只使用模拟边界进行验证，不连接外部服务或发送真实邮件。
- 浏览器验收五个入口及内容/采集/系统页签，保存邮件超时与抓取/并发/浏览器容量，
  服务端重新渲染读取新版本，审计显示两组各自的版本 1；没有录入实际密钥。
- Python 编译、JS 语法、版本一致性、Git diff 格式和未跟踪源码行尾检查通过。
  继续不提交、不推送，HEAD 保持 `1cf1b91`。
