# Ingress Maxfield · Web 服务

> 当前版本：服务端 **1.24.2** · Maxfield 算法 **5.12.1**（服务端版本号按语义化规则从初始提交 0.0.0 重算；
> Maxfield 版本号按同一规则从原 4.1.0 起重算；仓库初始化之前的早期版本不再单独编号）。

把 [tvwenger/maxfield](https://github.com/tvwenger/maxfield)（v4.0，GPL-3.0）的核心算法包进一个小型
Web 服务：一个 FastAPI 后端 + 一个纯原生 JS 前端（无 CDN、无构建步骤），浏览器里粘贴 portal
列表，点一下就能得到多层面（maxfield）施工计划，并在地图上按建造顺序看 link 与 field。

- 上游算法：随机生成大量 fielding 方案 → 按 AP 最大 / key 最少 / 总施工时间最短挑最优
- 本仓库另外完成了若干上游 bug 修复、结果 JSON 化、单任务进程隔离、任务历史持久化
- 自己的前端：Canvas 地图（OSM 底图、离线网格兜底）、任务清单、key 准备表、输出文件下载

> 许可证：GPL-3.0（与上游一致）。上游原始 README 保留在 `README.upstream.md`。

---

'声明：本网站的产生全靠deepseel-V4.1-Flash蹬的猛，让我们谢谢梁圣！'

[![](https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white)](https://github.com/deepseek-ai/deepseek-harness)

---

## 1. 目录结构

```
serve.py                 # 入口：python serve.py（uvicorn server.app:app）
requirements.txt
Dockerfile               # python:3.12-slim + gifsicle
docker-compose.yml
server/
  app.py                 # FastAPI：JSON API + 静态前端
  jobs.py                # 文件持久化的任务管理器（子进程隔离、取消、超时）
  worker.py              # 子进程入口：python -m server.worker <jobdir>
  planbuild.py           # 调度 maxfield 核心 → 统一 JSON 结果 + 输出文件
  maxfield/              # 上游算法包（v4.0 + 本仓库修复）
    maxfield.py          # portal 文件解析、总入口
    plan.py              # 生成候选方案、选最优、调度路由
    generator.py         # 随机选择起点/顺序
    fielder.py           # 逐步建 link/field（启发式）
    field.py             # 三角形有效性、几何、时间代价
    reorder.py           # 依赖图重排（让互不依赖的 link 们并行）
    router.py            # OR-Tools 车辆路由：N 个探员分摊 link
    results.py           # txt/csv/PNG/GIF 输出
    validate.py          # 面下方 link 超长、link 交叉检测
  static/                # index.html / app.js / style.css
examples/                # 上游示例（Charlottesville, VA 的 18 个 portal）
tests/test_core.py       # 离线单测（解析、计划、JSON、校验）
```

### 如何运行（快速开始）

环境要求：Python 3.12+（本项目实测 3.13 正常），或直接使用 Docker。

**本地运行（Windows / Linux / macOS）**

```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python serve.py
```

也可以不激活虚拟环境，Windows 直接运行：

```powershell
.\.venv\Scripts\python.exe serve.py
```

默认监听 `0.0.0.0:8000`。启动后浏览器打开 `http://localhost:8000`。要换端口：

```bash
# Linux / macOS
PORT=8010 python serve.py

# Windows PowerShell
$env:PORT=8010; .\.venv\Scripts\python.exe serve.py
```

**Docker 运行**

```bash
docker compose up -d --build
```

同样打开 `http://localhost:8000`。任务与输出文件写在 `./data/`（Docker 下是数据卷），
首次部署后只需粘贴 portal 列表并点击「开始计算」。前端没有登录鉴权，放到公网前请加
Nginx Basic Auth / Cloudflare Access 等保护；完整环境变量与部署说明见第 4、5 节。

---

## 2. 算法逻辑（从 portal 到施工计划）

Maxfield 的目标：**AP 最大、单 portal 需要的 key 最少、总施工时间最短**，且两条铁律：

1. 两点一线，三点闭合三角形（field = 3 条 link 围成的三角形）；
2. 任意两条 link 不能交叉（共享端点的除外）。

整体是「近似最优」而不是精确最优，因为最优施工顺序是 NP 难问题。流程：

### 2.1 读取 portal 与几何

`server/maxfield/maxfield.py` 解析 portal 文件（`;` 分隔，`名字; intel URL; [keys]; [SBUL]; [mk]`），
把经纬度投影成平面米制坐标（gnomonic 投影，`geometry.py`），并算出任意两点的球面距离矩阵。
link 距离上限 `_LINK_RANGE = 2000m`，link 必须满足「不交叉、不穿过已有 link」。

### 2.2 生成候选方案（Plan）

`plan.py` 的 `Plan.optimize()` 跑 `num_field_iterations` 次随机试验：每次由 `Generator` 随机挑
起点和 link 顺序，`Fielder` 贪心地向外打 link、闭合 field。每次尝试得到一份完整方案，按
目标函数打分，保留最优的若干份（`MAX_PLANS = 30`），最后取 AP 最高（同 AP 取 key 更少、时间更短）的那份。

关键目标函数（`plan.py`）：

- `max_keys_needed`：单个 portal 最多要多少 key（越小越好，这是硬性 key 经济）
- `total_time`：贪心模拟的施工总时间
- AP = `num_portals*1750 + num_links*313 + num_fields*1250`

### 2.3 依赖重排（reorder.py）

一次贪心生成会得到一个「建链顺序」：每条 link 可能依赖之前某条 link（比如必须等某条 link 先建好
才能闭合三角形）。`reorder.py` 把顺序重排成有向无环的依赖图：互不依赖的 link 可以「同时」开始建造，
这是多探员并行施工的基础。重排的代价函数是「步行距离 + 跨禁止串区边界惩罚」，
所以带区域约束时会优先按区域远近成块施工（见第 15 节）。

### 2.4 探员路由（router.py，OR-Tools）

把每个「切点」（连续多个 link 共用同一个出发点）看成一个节点，用 OR-Tools 车辆路由
（`RoutingModel`）把节点按依赖顺序分给 N 个探员，最小化：

- 总行走时间（`origins_dists / _WALKSPEED`，`_WALKSPEED = 1 m/s`）
- 每个节点的切 link 时间（`_LINKTIME = 30s`；`_COMMTIME = 30s` 通讯/准备）

单探员直接走 trivial 顺序，不调 OR-Tools。产出的 `assignments` 是「第几号探员、何时到、何时走、
抛哪条 link」的完整清单；`key_prep` 计算每个 portal 需要多少 key、手里已有多少、还缺多少；
`agent_keys` 按探员拆分要携带的 key。portal 带 `mk`（MoreKeys）时视为多人共享 key 池：
该 portal 的 key 视为已备足，不计入 `key_prep.remaining` 和 `agent_keys`。

当开启「路径优先」（`path_first`，默认开）时，改用 `_linear_assignments`：队伍沿同一条线性路线一起走，
link 按 0,1,2,0,1,2… 轮流分给各探员（**不是**把路线切成 N 段各走一段）；时间轴按全局进度推进
（步行 1 m/s、每条 link 30 s），`walk_m` 按上一条 link 终点到本条起点的距离计算。

**同时行动（`agent_strategy=simultaneous`，v1.3.0 起默认）**：先按所选生成模式得到完整计划
（AP 不变），再由调度器把全部 link 按依赖 DAG 并行分给 N 个探员，最小化总工期：每条 link 耗时
30 s，探员从上一处走到下一处起点，按「步行配速」（`walk_pace`，分钟/公里，默认 15、范围 5–60，
对应 1 km / 15–20 分钟）；依赖未满足时允许显式等待并计入 `wait_s`。调度器先跑确定性最早完工贪心，
再在 `min(8s, max_route_runtime)` 预算内做随机多起点改进；结果里 `single_agent_length_m` 保留
单探员线性参考，`total_walk_m`/`total_wait_s` 为多人同时行动统计。旧 `route`（OR-Tools 分段）
与 `round_robin`（线性轮流）仍可在「多人分工」里手动选择。

### 2.5 输出（planbuild.py / results.py）

`planbuild.py` 把整个计划整理成一份 JSON（portal 坐标、link 顺序/长度/是否面内超长、field 顶点/面积、
施工清单、key 准备、ownership、validation 报告），并按参数生成上游的
`key_preparation.txt/csv`、`agent_assignments.txt/csv`、`agent_N_assignment.txt`、
`portal_map.png`、`link_map.png`、`frames/` + `plan_movie.gif`（后两者需要 matplotlib/imageio/gifsicle）。

### 2.6 校验（validate.py）

生成后只做**检测、不修改方案**：

- **Field 下 link 长度上限（硬性）**：只有「发射时起点 portal 已经位于某个 field 内」的
  link（即 field 下 link）不能超过上限；不在任何 field 下的 link（包括凸包外圈的长 link）
  不受限制，已有 link 也不做长度校验。超过的候选在构建时直接淘汰，最终校验再兜底，
  存在违反的方案无效。历史上这条规则变过：2022-04 起上限 500 m，2024-01-18 起放宽到
  2000 m。UI 默认 2000 m，可选 500 m（旧规则）或 0 关闭限制。
- **link 交叉**：任意两条 link 是否在内部相交（共享端点不算）。
  生成器会在每个候选方案构建完成后统计交叉；**只要存在一条交叉 link，该方案整体丢弃、
  重新采样**。原因：maxfield 的经典分解只保证“按顶点集合递归铺场”，深层嵌套时跨兄弟场的
  “jet” link 可能穿过更深层的 link；而 Ingress 中 link 交叉是硬性非法。因此
  `stats.crossings` 正常应恒为 0，非 0 说明生成器有回归。
  这也意味着多层计划的 AP 上限受**平面 link 图**约束（n 个 Po 至多 3n−6 条 link），
  不能靠无限嵌套刷 AP。
- **指定顶点与交叉冲突**：最大化/竹笋的指定顶点会作为外层起始三角形的顶点；如果以这些
  顶点开场的方案全部会交叉（常见于「指定顶点里有一个远离密集区的 outlier」），则**不再
  整单失败**——程序会自动改用其它起始三角形，并在结果提醒里写明「指定顶点与 link 不能
  交叉冲突」。单/双/三顶点的指定顶点作为主顶点（见 §16），其中单顶点指定凸包内点时会
  自动切换为扇区多重。

> 注意：Field 下 Link 长度上限是硬约束。生成器在定向/排序后会重新检查，超出即淘汰该
> 候选方案；无法满足时会直接失败并说明原因，不会输出带红虚线的违规方案。

---

## 3. 相对上游的修复 / 改进

| 位置 | 问题 | 处理 |
| --- | --- | --- |
| `maxfield.py` | portal 解析只认 `&pll=` 形式（裸 `pll=lat,lon`/裸坐标报错）；无注释、重复行、错误行号 | 重写解析，支持裸坐标/Intel URL/注释/`undefined`，统一抛 `PortalParseError` |
| `plan.py` | 无进度回调；`num_agents<1`/`num_field_iterations<1` 不报错；`multiprocessing` 传闭包，Windows/macOS spawn 平台不可用；全失败方案时静默取到空图 | 进度回调、参数校验、顶层 `_generate_one` 支持 spawn、过滤失败方案并明确报错 |
| `router.py` | OR-Tools 回调返回 `numpy.float64`，pybind11 转 int64 失败 → `OverflowError`/`SystemError`（多探员必崩） | 回调全部转成 Python `int`，多探员（2/3 实测通过） |
| `results.py` | 分帧图的 label 用错索引；gifsicle 不存在时崩溃；`matplotlib.image` 在 matplotlib 3.10+ 被删 | label 用 `this_origin`；matplotlib/imageio/pygifsicle 全部可选；`imread` 兼容 |
| 新增 `planbuild.py` | 计划直接塞进 `json.dump` 会因 numpy 标量失败 | `_jsonable()` 深度转换 + 统一输出文件生成 |
| 新增 `jobs.py`/`worker.py` | 多任务并发/取消/超时/重启后恢复无人负责 | 子进程隔离、文件持久化、worker 写独立 `worker_status.json` 避免与 manager 抢写 `status.json` |
| 前端 `app.js` | 刷新页面后 portal 列表恢复了但地图没数据；统计卡片单位/样式丢失 | `restoreForm` 同步 `map.setData`；`renderStats` 改为结构化卡片 |

---

## 4. 本地运行（Windows / Linux / macOS）

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python serve.py               # 默认 0.0.0.0:8000
```

然后打开 `http://localhost:8000`。也可以直接 `uvicorn server.app:app --port 8000`。

环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8000` | 端口 |
| `MAXFIELD_DATA` | `./data` | 任务与输出文件目录 |
| `MAXFIELD_MAX_JOBS` | `1` | 同时运行的计算任务数（CPU 密集，建议 ≤ 核数-1） |
| `MAXFIELD_JOB_TIMEOUT` | `0` | 单任务超时秒数；`0`（默认）表示不限制，需要上限时设为正数（如 7200） |

> Windows 上用老版 Python 时，OR-Tools 可能只支持较新的 CPython；实测 3.13 + ortools 9.15 正常。

## 5. Docker 部署

直接从 Docker Hub 拉取（无需克隆仓库）：

```bash
docker pull hahahaozi/ingress-maxfield:latest
docker run -d --name ingress-maxfield -p 8000:8000 \
  -v maxfield-data:/app/data \
  --restart unless-stopped \
  hahahaozi/ingress-maxfield:latest
```

打开 `http://localhost:8000`。镜像支持 `linux/amd64` 与 `linux/arm64`，内嵌
`MAXFIELD_MAX_JOBS=1`、数据卷 `/app/data` 和自动健康检查。

从源码构建 / 使用 Compose：

```bash
docker compose up -d --build
# 或
docker build -t hahahaozi/ingress-maxfield:latest .
docker run -d -p 8000:8000 -v maxfield-data:/app/data hahahaozi/ingress-maxfield:latest
```

`docker-compose.yml` 默认 `MAXFIELD_MAX_JOBS=1`、不限制单任务时长、数据卷持久化。前端没有登录，
放到公网时请在前面加 Nginx + Basic Auth / Cloudflare Access，或只绑定 127.0.0.1 走 SSH 隧道。

构建镜像时 `.dockerignore` 已排除 `.venv/`、`data/`、`examples/`（示例 GIF 有 20MB，别进镜像）。

---

## 6. HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 存活探针 |
| GET | `/api/config` | 默认参数、上下限、under-field 预设、版本 |
| GET | `/api/version` | 服务端 / 算法版本 |
| POST | `/api/import` | 上传 CSV（multipart，字段 `file`；`?min_portals=1` 用于替换 1 个 Po）→ `{portals_text, count, warnings, names}` |
| POST | `/api/plan` | 创建任务：`{"portals": "...", "params": {...}}` → `{"job_id": "..."}` |
| GET | `/api/jobs?limit=50` | 最近任务 |
| GET | `/api/jobs/{id}?log=1` | 任务状态 + 日志 |
| GET | `/api/jobs/{id}/request` | 任务提交时的门户原始文本与参数（供前端「引用」继续修改） |
| POST | `/api/jobs/{id}/cancel` | 取消排队/运行中的任务 |
| DELETE | `/api/jobs/{id}` | 删除已结束任务 |
| GET | `/api/jobs/{id}/result` | 计划 JSON |
| GET | `/api/jobs/{id}/files` | 输出文件列表 |
| GET | `/api/jobs/{id}/files/{name}` | 下载单个文件 |
| POST | `/api/assistant` | 自然语言 → 计算参数：`{"text": "用竹笋 4 重，3 个探员一起建"}` → `{params, explain, model}`；未配置模型返回 503 |
| GET | `/api/assistant/config` | 当前大模型配置（不含 Key，只含 `configured` / `has_key` / `source` 等） |
| POST | `/api/assistant/config` | 保存大模型配置（右上角 ⚙ 设置使用）：`{base_url, api_key, model, timeout}` |
| DELETE | `/api/assistant/config` | 清除已保存的大模型配置（环境变量仍生效） |
| POST | `/api/report-error` | 设置 → 汇报错误：保存当前 Po 列表、计算参数、错误信息、任务日志/结果等到 `data/reports/<report_id>.json`，返回 `{ok, report_id, file, bytes}` |
| POST | `/api/iitc/import` | IITC 插件上传：`{"portals": [{name, lat, lon, keys, guid}], "shape": {...}}` → `{ok, id, count, rejected, created_at, portals_text}`；只接受 `/api/iitc/*` 的跨域请求（`Access-Control-Allow-Origin: *`） |
| GET | `/api/iitc/import/latest?after=N` | 最新一次 IITC 上传；传 `after` 且没有更新时只返回 `{id}`（供 Maxfield 页面轮询，自动回填 portal 列表） |
| GET | `/api/iitc/import/{id}` | 按编号读取单次 IITC 上传（`?iitc=<id>` 打开页面时使用） |


请求参数（`params`，全部可选）：

```json
{
  "num_agents": 1,               // 探员数量
  "num_field_iterations": 1000,  // 随机方案数（越大越好，越慢）
  "num_cpus": 1,                 // 并行进程数（1 = 单进程；填核数可加速）
  "max_sbul": 0,                 // 可使用 SBUL 总数上限（0/留空 = 不使用任何 SBUL；默认 0）
  "max_route_solutions": 1000,   // 路由搜索解数
  "max_route_runtime": 60,       // 路由搜索时限（秒）
  "under_field_limit": 2000,     // Field 下 link 长度上限（米，仅起点在 field 内的 link 生效；0=关闭限制）
  "mode": "maximize",            // maximize / single / sector / dual / triple / bamboo
  "layers": 3,                   // 仅 bamboo：竹笋层数 3–7 或 "max"
  "bamboo_time_limit": 120,      // 仅 bamboo：几何求解时限（秒）；0 = 不设时间上限
  "zones_text": "",              // 可选「允许串区」：每行「区域名: portal 名, …」（软偏好，允许跨区）
  "zones_blocked_text": "",      // 可选「禁止串区」：每行「区域名: portal 名, …」（软提醒：施工顺序跨区计数）
  "start_vertices": "",          // 可选指定顶点：按模式 1–3 个已知 portal 名（单顶点 1 / 扇区 1 个锚点 / 双顶点 1–2 / 三顶点 1–3 / 最大化 3；竹笋 3 个外层顶点）
    "output_csv": true,            // 生成 txt/csv
  "images": false,               // 生成 PNG 地图
  "step_plots": false            // 生成分帧图 + GIF（慢）
}
```

portal 文本每行一个，推荐 `pll=纬度,经度`（也支持 `名字; intel URL; keys; SBUL; mk` 的完整格式，
见 `README.upstream.md`）：

```
pll=38.031796,-78.479439; keys=3; sbul
pll=38.031745,-78.478592
```

### CSV 导入

前端「上传 CSV」按钮（或把文件拖到 portal 输入框）会调用 `POST /api/import`，
后端把文件规范化成上面的 portal 文本后回填。导入器很宽容：

- 表头不区分大小写，忽略空格/下划线/连字符：`name` / `Portal Name` / `名称`；
  日文 `ポータル名` / `ポータル` / `名前`；`lat` / `latitude` / `纬度` / `緯度`；
  `lon` / `lng` / `long` / `longitude` / `经度` / `経度`；
  `coordinates` / `latlon` / `坐标` / `座標`（单列存 `lat,lon`）；
  `intel url` / `url` / `link` / `リンク`（含 `pll=...`）；
  `keys` / `キー` / `鍵`；`sbul`；`mk` / `more_keys` / `マルチキー`（MoreKeys 共享 key 标记）。
- 无表头的 `名称,纬度,经度` 三列文件也能识别；更宽的导出（如 `guid,name,lat,lon`，
  带引号名称、经纬度在任意两列）会按数据自动嗅探；`name; lat,lon; keys` 这种
  分号格式也支持；分隔符自动判断（逗号/分号/制表符/竖线）；
  UTF-8（含 BOM）/ GBK / GB18030 / 日文 CP932（Shift_JIS）/ EUC-JP 自动解码；
  纯汉字的 Shift_JIS 文件也能靠表头/常用字识别，不会被误判成 GBK 乱码。
- 注意：`portals-list.csv` 这类**门户统计导出**（列为 `#、Guid、Portal Name、Level、Team、Health、...`）
  **不含经纬度**，导入会返回 422 并提示原因——这种文件需要先导出带坐标的版本
  （或补一列 `lat,lon`），否则无法规划。
- 上限：文件 2 MB、5000 个 portal。

---

## 7. 已知限制

- 没有账号/登录；公网部署请自行加反向代理认证。
- 一个任务在独立子进程里跑，`MAXFIELD_MAX_JOBS` 默认 1，多人并发时排队。
- Field 下 link 距离上限（默认 2000 m，`under_field_limit=0` 可关闭）是硬性条件：发射时起点在 field 内的 link 超限整方案无效（见 2.6）。
- Field 下 link 上限按 2000 m 建模；没有按 portal 等级（L1~L8 的 link range 差异）建模。
- OSM 底图需要外网；前端内置多个免 key 瓦片源（OSM 官方 / OSM 德国 / OpenTopoMap / Esri 街道），
  连续失败会自动切换，全部失败才退回离线网格（不影响 link/field 绘制）。
- `step_plots=true` 很慢（逐帧画图），且依赖 ImageMagick/gifsicle 才会压 GIF；没有也能跑，只是文件大。

## 8. 测试

```bash
python -m unittest discover -s tests -v
```

测试里的 HTTP 端点用 Starlette `TestClient`，需要额外装一个仅测试用的依赖：

```bash
pip install httpx2   # starlette 1.10 的 TestClient 依赖 httpx2
```

## 9. 致谢与许可

算法与 `server/maxfield/` 来自 [tvwenger/maxfield](https://github.com/tvwenger/maxfield)
（原作者 T. Wenger，基于 J. Peter Baker 的工作），GPL-3.0-or-later。本仓库对上游的修改同上表。

本仓库以 GNU General Public License v3.0-or-later 发布，见 `LICENSE.md`；
作为衍生作品，本仓库（含前端与后端）不能改为 MIT 等更宽松的协议。

## 10. 生成模式（单/扇区/双/三顶点、竹笋）

左侧「生成模式」下拉在提交计划前选择，默认「当前定位最大化」（与原算法一致）。
其余模式是对递归分裂（`Field.split`）加**分裂点选择策略**：

| 模式 | 策略 | 效果 |
| --- | --- | --- |
| 单顶点多重 | 分裂点从「距三角形一个顶点最近的 3 个内部 portal」中随机选 | 嵌套 field 沿该顶点共享顶点，形成顶点链（可递归多层） |
| 扇区多重（单锚点） | 指定 1 个锚点 portal（或自动取靠近凸包中心者），沿凸包边把外围分成若干独立扇区；每个扇区用单顶点嵌套由内向外构建 | 每个扇区一个根 field，扇区之间只共享锚点径向 link；最终统一做定向/顺序优化，保持 field 下 link 与 SBUL 约束 |
| 双顶点多重 | 分裂点从「距对边中点最近的 3 个内部 portal」中随机选 | 子 field 共享一条边，形成边链（可递归多层，实际层数由几何与随机分裂决定） |
| 三顶点多重 | 分裂点从「距质心最近的 3 个内部 portal」中随机选 | 近似同构、嵌套方向居中（可递归多层） |
| 竹笋（完全多重） | 递归中心点细分（HCF，参考 Konano/Ingress-Field-Design） | 外层三角形内均匀覆盖 N 层 field（N=3–7 或 max）；按 40 出度定向，并通过施工顺序让 field 下 link 为 0 |

> 单/双/三顶点模式取「最近 3 个之一随机」而不是固定取最近的一个：固定选择在高密度
> Po 群（如 60 个随机点）下会因个别 splitter 收尾冲突触发大量全量重建，实测 dual 模式
> 超过 60 s 仍未完成（早期版本修复，详见 ROADMAP 目标 13）；随机池保留"靠近目标点切分"
> 的语义，同时把单轮时间稳定在 0.2–4 s 量级。

**竹笋（完全多重 / Homogeneous fields）的定义与实现**（v1.0.0）：

- 结构：外层三角形 ABC 内取中心 portal P，连 PA/PB/PC 得到三个子三角形，按同法递归
  细分到 N 层，使外层三角形内每处被 N 层 field 均匀覆盖；完全竹笋所需数量：
  `portal = 3 + (3^(N-1)-1)/2`，`link = 3*(3^(N-1)+1)/2`，`field = (3^N-1)/2`
  （3 重 7/15/13，4 重 16/42/40，5 重 43/123/121，6 重 124/366/364，7 重 367/1095/1093）；
- 实现位于 `server/maxfield/bamboo.py`：从实际 portal 中搜索合法外层三角形与递归中心
（中心必须严格在子三角形内部），并用最大流为每条边选择施工起点，使每个 portal 起点
  link ≤ 40；几何与定向不再预先限制「起点必须在 field 外」，而是由施工顺序保证：
  任何起点严格位于某 field 内的 link 都排在该 field 三条边之前，因此施工时不会产生
  field 下 link（v1.4.0，同时行动/并行调度也通过依赖闭包保持该顺序）；
- 校验器把恰好落在三角形边或顶点上的 portal 视为外部（带相对容差），避免浮点误差误判；
- 竹笋是确定性几何求解，不使用 `num_field_iterations`、区域约束；默认优先尝试面积较小的可行外层
  三角形，也可以在「指定顶点」填 3 个 portal 名锁定外层三角形（v1.5.0）；
  找不到满足层数的结构时任务报错并说明原因（不降级）；`bamboo_time_limit` 默认 120 秒，
  传 0 表示不设时间上限；
- 单/双/三顶点模式仍是启发式模板：改变嵌套形状、共享顶点/边、link 顺序与 key 需求。

**设计阶段理论模型（v1.2.0）**：所有模式统一按每个 portal 最多 4 个 SBUL 计算，
即出站 link 上限 40（基础 8，每 1 个 SBUL +8）；输入里的 `sbul` 仍可解析但不再改变上限。
结果按 portal 输出 `out_degree` 与 `sbul_used`（0–4），`stats.sbul_total` 为全队理论
SBUL 总数；`key_preparation.txt / .csv` 增加 `SBUL` 列，页面「钥匙与准备」表也显示
每个 portal 的 SBUL 需求。
- 参数 `max_sbul`（v1.20.0）：方案允许使用的 SBUL 总数上限，`0` 表示完全不使用 SBUL。
  前端「可使用 SBUL」默认 0，留空也按 0 处理；非竹笋模式在生成候选时按最终 link 方向
  重新统计 SBUL 总需求并淘汰超限候选，竹笋模式在几何求解完成后检查并拒绝超限方案，
  所有模式都只接受 `stats.sbul_total <= max_sbul` 的方案。
  非竹笋模式（v1.21.0 起）会在场生成后重新选择新 link 的方向：可逆 link 可按需要翻转，
  已有 link 与不可逆 link 保持原方向；有向无环约束只限制起点出度（每 portal 前 8 条免费，
  之后每 8 条 1 个 SBUL，最多 40 条），入度不设上限。单/双/三顶点模式下主顶点优先作为
  终点接收 link；当多个 link 指向同一 portal 导致需要的 key 过多，或路线明显不合理时，
  才在 SBUL 预算内改由主顶点出 link。方向选择同时避开「起点已在既有 field 内时 link 超过
  Field 下 Link 上限」的情况。
  「指定顶点」在单/双/三顶点模式下作为主顶点使用（优先作为 link 终点）：
  - 单顶点多重：指定点不在凸包（最外层边界）上时，会自动切换为扇区多重，
    以该点为公共锚点（单顶点几何需要外层三角形顶点）；
  - 双/三顶点多重：指定点可为凸包内点；外层起始三角形自动从凸包选取，
    指定点仍作为主顶点参与 link 方向优化，几何仍按双/三顶点多重生成；
  - 最大化/竹笋：3 个指定顶点必须位于凸包上（它们就是外层三角形顶点）。
- 「预计 MUs」按每个 field 分别计算 MU 后累加（多层/重叠 field 会叠加），估算公式为
  `Σ field 面积(m²) ÷ 1e6 × 2000`（按 2000 人/km² 粗估），不是游戏官方精确值。

**进度与 ETA**：任务运行中「概况」页显示状态、进度、已用时，以及按当前进度线性外推的
「预计剩余时间」和「预计完成时间（本机时间）」，进度超过 1% 后才估算；进度按阶段映射（解析→场生成→路线→校验），ETA 仅供参考。
「预计剩余时间」按首次得到的预计完成时刻单调递减（只会变少，不会因为某次轮询时进度暂时不动
而回升）；到点后显示「即将完成 / 预计完成时间已到，正在收尾」。若超过 20 秒没有新进度，
保留倒计时并提示「进度超过 20 秒未更新，等待计算进程…」（v1.20.2 修正了每次轮询按
`elapsed/frac` 重算导致剩余时间上涨的问题）。
field 生成进度统一显示为 `generating field plans (已完成迭代次数/总迭代次数)`（例如 `8/1000`），
不再显示多进程 chunk 内部的 `generating fields ~8/16`；多方案时显示
`candidate i/4 (target 2 solutions, found k/2)`——候选尝试数最多为
`min(10, max(请求方案数, 2×请求方案数))`，不等于最终方案编号，也不会把 2 个方案的请求标成「方案 4」。

**运行保障、多方案与界面工具（v1.7.0）**：

- 参数 `no_time_limit: true`（前端「无时间上限」）为大型任务关闭 JobManager 的强制超时；
  worker 每 3 秒向主进程发送 `@@H <epoch>` 心跳，任务快照返回 `heartbeat_at` 与 `timeout`，
  运行中概况页显示「活跃心跳」（最近 15 秒内为活跃，超过后提示仍在计算或等待），防止用户
  误以为死机而手动中断，也避免主程序误杀长任务。
- 参数 `num_solutions: 1–5`（前端「方案数量」）由 `planbuild.run_multi()` 用不同确定性
  seed 与候选洗牌生成多套方案；优先尝试不同的 portal 集合。当方案已经用上全部 portal
  （例如「当前定位最大化」「单顶点多重」等使用全部输入 portal 的模式）时，会继续用不同
  seed 生成 **portal 集合相同但 link/field 结构不同** 的方案；按「portal 集合 + link/field
  结构」去重，结构完全相同的只保留 `stats.build_time_s` 最短的一套（`_dedupe_solutions`）。
  结果顶层保留最快一套并附带 `solutions` 列表，每套可独立查看，额外方案输出文件保存在
  `solutions/solN/`，前端地图上方出现「方案 1/2/…」切换条；`stats.used_portals` 记录实际使用数，
  竹笋方案的 portal AP 只按实际使用的 portal 计算，切换方案时地图立即重绘。
- 多人步骤支持按探员筛选（步骤条「全部探员/探员 N」下拉），播放/上一步/下一步在筛选后的
  步骤序列内运行，并保留全局步骤说明。
- 地图右上「隐藏未使用 portal」默认开启：结果加载后仅显示参与 link/field 的 portal，
  适配视图也按已用 portal 计算；可随时在左侧取消勾选恢复全部。
- 地图工具栏新增「绘制」：点击两个 portal 即画一条自定 link（自动吸附，仅 portal↔portal），
  支持撤销/清空/退出；绘制的 link 作为「已有 link」传给后端（`params.existing_links`），
  会真正参与规划：maximize 等模式优先围绕已有 link 选起始三角形与分割点、复用其作为 field 的边，
  竹笋模式会固定其方向并计入出度。已有 link 不重复计入新建 link 数/AP/钥匙，也不参与交叉校验；
  结果回显 `existing_links` 与 `stats.existing_links/existing_links_reused`，左侧概况显示「已有 link」，
  未全部复用时给出提示。绘制状态随表单保存在本机浏览器。
- 地图全屏化：左侧「参数与任务」与右侧「规划结果」改为浮在地图上的可隐藏侧栏，可分别收起/展开
  （窄屏默认收起，展开一侧自动收起另一侧），打开或收起侧栏都不会挤压地图范围。
- 工具栏文案改为 `Field / Links / Portals`；「钥匙与准备」支持按 portal / SBUL / 需要 key /
  现有 key / 待准备 key 排序与正倒序切换；「现有」列可直接输入 key 数量并保存在本机浏览器，
  「待准备」实时重算（MoreKeys 不显示在表中，仍固定为 0）；表头 po名 列紧凑固定布局，
  过长 po 名单行截断显示省略号，鼠标悬停通过 title 浮窗显示完整名称。
- 「概况」里「按 portal 的 key 需求（缺口）」表的「现有」列同样可直接编辑，并与「钥匙与准备」
  的现有 key 双向联动；输入后实时重算缺口并重新排序，缺口清零的 portal 自动移出缺口表。

**引用历史任务（v1.11.0）**：「最近任务」每条右侧新增「引用」按钮，读取该任务的
`request.json`（portal 列表、全部参数与已绘制的已有 link）到表单，可只修改参数重新计算
（例如把探员数量改大拆成多人任务，或改生成模式/竹笋层数）；也可选择「载入并框选替换 Po」，
用地图选区工具圈选要更换的 portal（可配合矩形/多边形/圆形选区），再点选区面板的
「替换选中 Po…」粘贴或上传新 Po 列表替换这些点，其余 Po 与参数保持不变。替换后索引变化会清空
已绘制的已有 link并提示重画。

API：`params.mode` ∈ `maximize` / `single` / `sector` / `dual` / `triple` / `bamboo`；
`bamboo` 必选 `params.layers`（3–7 的整数或 `"max"`），可选 `params.bamboo_time_limit`
（秒，默认 120；0 或负数表示不设时间上限）。
结果 `stats.mode`、`stats.layers`（嵌套层数）与 `warnings` 回显实际模式与忽略项提示。

## 11. 路线图

后继开发目标见 [ROADMAP.md](ROADMAP.md)：

- 多重覆盖：单顶点多重、扇区多重（单锚点）、双顶点多重、三顶点多重、竹笋（3–7 重或 max）；
- 大模型接入：用自然语言描述需求（模式、key 约束、探员数等）生成计划；
- 分步可视化 + GIF：按施工步骤播放（当前步只高亮 A-B / 当前三角形，未到的不显示），
  高对比离散配色、无渐变；支持导出按步 GIF。

## 12. 底图与 OSM 403

底图在页面右上角工具栏的「底图」旁边下拉切换，一共四个**免 key** 来源：

| 来源 | 说明 |
| --- | --- |
| OSM 官方 | `tile.openstreetmap.org`，默认；只允许交互式显示、禁止批量抓取 |
| OSM 德国 | `tile.openstreetmap.de`，OSM 德国协会提供的同款底图 |
| OpenTopoMap | 地形风格，CC-BY-SA |
| Esri 街道 | World Street Map，非商用可作底图，需署名 |

**OSM 没有“开发者权限”可以申请**。官方瓦片返回 403 的常见原因：

1. 请求缺少/异常的 `Referer`（本程序早期版本显式设置了 `referrerPolicy=no-referrer`，
   部分网络下会被 OSM 以 403 拒绝——现已去掉该设置）；
2. 请求频率/并发过高，违反 [OSM 瓦片使用政策](https://operations.osmfoundation.org/policies/tiles/)
   （只允许交互式地图用途，禁止批量下载/离线切片）；
3. 所在网络/CDN 被限流或屏蔽（同样表现为 403/超时）。

程序的处理：某源连续失败 3 次会自动切到下一个源并提示；全部失败才退回离线网格。
如果要在生产环境大规模使用，正确做法是自建瓦片服务（tile server）或使用
MapTiler / Mapbox / Thunderforest 等商用 key 方案，而不是申请 OSM“开发者权限”。

如需改默认底图：编辑 `server/static/app.js` 里的 `TILE_PROVIDERS` 数组顺序即可
（第一个为默认），或在页面下拉框选择后会自动记住（localStorage）。

## 13. AI 参数助手（可选）

左侧「AI 参数助手」把一句自然语言需求翻译成计算参数（模式、层数、探员数、CPU 数、迭代次数、
under-field 上限、输出开关等），**不会生成 portal 坐标**——坐标仍由你自己粘贴/上传，
避免模型编造位置。

### 配置方式一：页面右上角「⚙ 设置」（推荐）

点击右上角齿轮 → 填接口地址 / API Key / 模型 / 超时 → 保存，**立即生效，无需重启服务**。

- 配置保存在服务端 `data/llm_settings.json`（与任务数据同目录，可用 `MAXFIELD_DATA` 改位置）；
- Key **只存服务端**：任何接口/页面都不会返回 Key（最多返回 `has_key: true`）；
- 地址必须是 `http(s)://` 开头，否则返回 400；Key 留空 = 保留已保存的 Key；
- 「清除已保存配置」会删除该文件，之后回退到环境变量；
- 与下面的环境变量可共存：**已保存的字段覆盖环境变量，未保存的字段回退环境变量**。

### 配置方式二：环境变量（适合容器 / 无人值守部署）

在启动服务的环境里设置（缺任何一项助手即视为未配置，界面按钮置灰）：

```bash
export MAXFIELD_LLM_BASE_URL="https://api.deepseek.com/v1"   # 任意 OpenAI 兼容网关
export MAXFIELD_LLM_API_KEY="sk-..."                          # 只存在服务端，不进前端
export MAXFIELD_LLM_MODEL="deepseek-chat"                     # 默认 gpt-4o-mini
export MAXFIELD_LLM_TIMEOUT="30"                              # 可选，秒
```

- 兼容 OpenAI、DeepSeek、Moonshot、自建网关等 `POST {base}/chat/completions` 接口；
- 也兼容 **Anthropic Messages 接口**：接口地址以 `/anthropic` 结尾时（如
  `https://api.deepseek.com/anthropic`），改用 `POST {base}/v1/messages`（`x-api-key` +
  `anthropic-version`），模型名照填（如 `deepseek-chat`）；
- 密钥只在服务端使用，前端只拿到 `configured`、模型名与 `has_key`；
- 未配置时 `POST /api/assistant` 返回 503，前端按钮禁用并提示去右上角 ⚙ 设置；
- 模型输出要经过白名单校验：未知键丢弃，越界值返回 400，`mode != bamboo` 时忽略 `layers`；
- 相关接口：`GET /api/assistant/config`、`POST /api/assistant/config`、`DELETE /api/assistant/config`。

### 设计取舍

- 只翻译参数，不生成坐标/方案，风险与幻觉面小，且用户随时可手改；
- 接口无状态，不保存对话；失败原因以中文返回在助手框下方；
- 模型选择与计费由你配置的供应商负责。

## 14. 高对比配色与分步播放

**离散配色**：地图上的 field / link 不再用渐变，而是按建造顺序分成 10 档，每档一个固定
高对比颜色（红→黄→绿→青→蓝→紫）。同一个档位颜色一致，打印或色弱场景都能区分；图例
用同款 10 个色块表示「左早 → 右晚」。

**步骤模式**：点地图工具栏「步骤」（或按 ←/→ 切换、空格播放/暂停）。进入后只显示已经
完成的 link/field，当前一步的 link 加粗高亮、两端 portal 加白色圆环，并标出执行该步的
探员（A1/A2…）及从哪个 portal 出发。底部工具条可选播放速度（慢/正常/快）、单步前后和
退出；每一步的 `A几：起点 → 终点 · 长度` 显示在工具条上方。

**按步 GIF（任务完成后可随时重生成）**：点工具栏「GIF」先弹参数框——帧数（10–400，
默认 120）、画面宽度（360/480/640（默认）/900/1200 px）、每帧时长（0.2–0.8 秒），框内实时显示
「共 N 步 → 采样 M 帧」。确认后在浏览器里逐帧截图并编码（纯前端，不需要后端/ffmpeg，
也不会上传任何数据），完成后自动下载 `maxfield_steps_*.gif`。任务完成或打开历史任务后
都可以重新生成，不会触发重新计算。注意：

- 导出前会自动把整张方案缩放到画面内（不沿用你当前的缩放/平移），并把矢量层按目标
  像素直接绘制，避免 GIF 显示不全或文字发虚；
- 导出时会用 `crossOrigin="anonymous"` 以比屏幕瓦片高一级的分辨率预载当前视口的 OSM
  官方瓦片，GIF 因此带底图，并在右下角烧入 `© OpenStreetMap contributors` 署名；
  如果瓦片预载失败（离线或网络慢），自动退回以网格为底；
- 颜色用量化后的 256 色自适应调色板（中位切分），比固定 web-safe 色板保留更多地图和
  文字细节；
- 帧数超过总步数时自动按全部步骤各出一帧，低于总步数时按施工顺序等间隔抽样。

## 15. 区域约束（允许串区 / 禁止串区）

左栏有两个区域输入框，格式都是每行一个区域：`区域名: portal 名1, portal 名2 …`
（也接受全角冒号/逗号）。两者互相独立，可以只填一个：

- **允许串区**（`zones_text`）：软偏好——同一个 field 的三角形顶点优先落在同一区域；
  跨区 link 允许存在，只在「概况 → 跨区 link」里单独计数，并在提醒里提示；
- **禁止串区**（`zones_blocked_text`）：施工顺序的软约束——重排（reorder）会把跨禁止串区
  边界的移动按 20 km 惩罚计入步行代价，因此默认按区域远近成块施工、尽量一次走完一个区域；
  若依赖关系/几何限制导致仍有跨区移动，会按探员施工顺序统计次数写进「概况 → 禁止串区移动」
  卡片并提示「未强制，仅提示」。只统计**禁止串区**区域的跨区移动，允许串区的跨区不在此列。

- portal 名按“已知名称最长前缀”匹配，所以名字里带冒号/逗号（如
  `Early Hotels: Dining, Dancing, and the Mail`）也不会被拆错；
- 名字不存在、空区域、同一 portal / 区域名同时出现在两个列表里都会返回 400 并给出中文原因；
- 区域信息写进结果的 `meta.zones`（禁止串区的区域带 `"strict": true`），
  `stats.cross_zone_links`（所有区域间 link）与 `stats.zone_crossings`
  （禁止串区方向的施工顺序移动数）是统计值。


## 16. 指定顶点

**指定顶点**（左栏「指定顶点」，所有模式生效）：按模式填入 **1–3 个已知 portal 名**（逗号/
顿号/分号分隔均可，留空 = 自动选）：

- 单顶点多重：恰好 1 个（在凸包内时自动切换为扇区多重，以该点为公共锚点）；
  扇区多重：恰好 1 个（公共锚点）；双顶点多重：1–2 个；三顶点多重：1–3 个
  （双/三顶点的指定点可为凸包内点，作为主顶点；
  外层起始三角形自动从凸包选取）；
- 最大化/竹笋：恰好 3 个（或留空自动；竹笋的 3 个即外层三角形）。

不足 3 个且该模式需要外层起始三角形时，会在「离给定顶点质心最近的 40 个 portal」中
按**面积最大**补全出剩余顶点，结果提醒里会写明自动补全了哪些 portal。单顶点模式以指定点
为外层三角形顶点；竹笋把给定的 3 个顶点作为外层三角形，内部中心点再按均衡评分递归生成。

- 名字匹配按“精确名 → 唯一前缀”的顺序；重名时提示「有多个匹配的 portal，请写更完整的
  名字」，写不对会 400 并说明原因（数量不符合当前模式 / 未知名字 / 顶点重复 / 三点共线）；
- 竹笋填 3 个指定顶点：作为外层三角形；留空时优先自动选面积较小且可支撑目标层数的外层三角形
  （v1.5.1 起；需要更大的外层时用指定顶点锁定）；
- 指定顶点会写进结果的 `meta.start_vertices`，并出现在提醒里；
- 也可以 **Alt+点击地图上的 portal** 快速填入/取消（最多 3 个，鼠标移到 portal 上会有名称提示）。

**几何均衡度预估（v1.2.0 恢复）**：导入 portal 后即时用凸包最大面积三角形，从三顶点
质心引三条射线把点分成三区，统计三区 Po 数量与标准差（标准差越小越均衡），给出
「几何均衡度 %」和模式推荐（≥80% 且 ≥7 个 Po 推荐竹笋；≥60% 三顶点；≥40% 双顶点；
否则单顶点），并按 portal 数显示竹笋可支撑的最高层数。仅作提示，不自动改下拉框。

## 17. 回头路软校验（路线图目标 5）

**回头路检测**（软提醒）：同一探员连续两条 link 互为反向（A→B 后立即 B→A）时，
`stats.backtrack_links` 计数，概况卡片「回头路」显示，并在提醒里给出总数，便于人工调整
施工顺序。它只统计、不阻止生成。

~~出入口软校验~~：已按用户要求移除（早期版本），不再有该输入框与统计；以下仅作历史记录。原实现：填写区域出入口的 portal 名（≤10 个，
逗号/顿号/分号分隔）。区域可以是小区、校区、公园、商业街区等任意范围，
只描述「从哪进出」，不涉及校区概念。生成后检查每个探员的起点与终点：距最近出入口
>50 m 的计入 `stats.gate_failures`，概况卡片「出入口提醒」显示，并逐条提醒「探员 N
的起点/终点 portal「X」距最近出入口「Y」约 M m」。

- 这是**软校验**，不是“必须经过出入口”的硬约束：不会强制路线绕行，也不会改变 AP/施工顺序；
- 名字要能在左侧 portal 列表里找到（支持唯一前缀），未知名字会 400；出入口 portal 本身
  不强制进入方案，只在核对起终点时使用；
- 真正的方向性路线规划（按出入口/区域排行驶顺序）仍未实现，属于后续工作。

**关于 OSRM 路线**：按用户判断删除——逐 link 路网与按探员行程无法完成“跨区域/校门自动取最短路径”的目标，
相关接口（`/api/routes`、`/api/itinerary`、`/api/jobs/{id}/itinerary`）、前端「路线」「行程」按钮与后端
`routing.py` 均已移除。回头路仍是纯统计软校验，不依赖 OSRM；出入口功能已删除。

## 18. 地图分区（目标 7）

- 工具栏「分区」→ 侧边面板：选**形状**（矩形 / 多边形 / 圆形），填**分区名**（默认 `分区A`）；
  - 矩形：按住拖出矩形；**单击**单个 portal 也可选/取消（再点取消）；
  - 多边形：逐点单击加顶点，**回到起点或双击**闭合；闭合后**双击某条边**插入顶点，
    **Alt+点击顶点**删除顶点（至少保留 3 个）；
  - 圆形：按住拖拽，圆心到光标距离为半径；
  - 选区内以约 **40% 透明度**紫色填充，描边不透明；闭合后拖动白色顶点手柄可**编辑形状**
    （矩形四角、多边形各顶点、圆的半径点/圆心），**按住选区内部拖动可整体平移**；
    编辑后计数实时刷新，`撤销`（或 Ctrl+Z）逐步回退；
- 面板显示已选数量与**命中名单**（最多列出 40 个）。操作按钮：
  - **加入分区**：把当前选中的 portal 写进左侧「允许串区」的同名分区行
    （`分区名: 名字, 名字`）；一个 Po 只属于一个分区，加入新分区会自动从其他分区移出；
  - **从分区移除**：从同名分区行删掉这些 Po，行空则删除；
  - **反选 / 清空**：只改当前选择，不改分区文本；
- 写入的「允许串区」是**软约束**：同区域优先、允许跨区，计算后概况里的「跨区 link」
  卡片会显示跨区数量（区域名重复 / 名字无法识别 / 一个 Po 出现在多个分区时，提交会 400
  并在提示里说明）；
- **持久化与分享**：选区几何存进 `localStorage`，也用 `#sel=…` 编码进网址；「分享链接」
  复制带 `#sel=` 的网址，刷新/发给队友即可恢复选区（分区文本本身在输入框里，不自动分享）；
- **层数着色开关**：结果页工具栏「层数」→ 按 field 嵌套深度离散配色（1 层蓝、2 层紫、
  3 层橙…），质心标注层数数字并显示图例；关闭后恢复按建造顺序着色。鼠标悬停 portal 时，
  提示里还会显示该 portal 的 `field 层数`；
- 分区只影响本次提交（`zones_text`），不写服务器；与「指定顶点 / CSV 导入 / 示例/清空」互不影响。

## 19. 行程显示、输出与手动修正（目标 8）——已移除

按用户判断（2026-12-11）：OSRM 行程/路网“达不到设想目标”，整体删除。相关接口
（`/api/routes`、`/api/itinerary`、`/api/jobs/{id}/itinerary`）、前端「路线」「行程」按钮与面板、
后端 `server/routing.py`、对应测试与文档全部移除；历史任务里旧生成的 `itinerary.*` 文件不再显示/下载。
施工顺序与 AP 优化不依赖 OSRM。



## 20. 性能：常驻 worker 池（目标 10）

早期实现里 `plan.optimize` 每轮迭代都把整个 `Plan`（含 networkx 图与各矩阵）腌给子进程，
多核几乎不加速（1→4 核仅 1.2×）。现在改为两层常驻池：

- **迭代池（`server/iterpool.py`）**：worker 进程常驻，每个 worker 只接收一次 `Plan`，
  之后只传迭代序号（no.），省掉每轮的大对象序列化；结果经共享队列回收；
- **守护进程（`server/worker.py --serve`）**：每个任务仍跑在独立 worker 进程里（隔离、
  崩溃不影响服务），但进程与池跨任务复用，`jobs.py` 把任务目录经 stdin 投递给空闲守护；
  守护进程启动时打印 `@@READY <池大小>`，池创建失败则打印 `@@READY 0` 并降级为
  每任务 `mp.Pool`（正确的兜底，不是 panic）；任务结束时打印 `@@DONE`；
- **预热**：服务启动后在后台线程预热一个守护进程（`MAXFIELD_PREWARM=0` 可关闭），
  第一个任务不再承担建池开销；
- **崩溃重建 / 空闲回收**：守护进程死掉 → 当前任务 `failed`，下一个任务自动新建；
  应用关闭（含 TestClient 退出）时 `JobManager.close()` 杀掉空闲守护，避免进程泄漏；
- **超时仍生效**：任务超时由 `JobManager` 的计时器 kill 整个守护进程树（`taskkill /T`），
  语义与旧版一致。

实测（Windows 11、41 portal、20 轮、4 核）：

| 场景 | 耗时 |
| --- | --- |
| 旧串行 | 49.0 s |
| 旧 `mp.Pool(4)` | 40.5 s |
| 新常驻池（4 worker，含建池） | 10.7 s |
| 新常驻池（复用，暖） | 7.4 s |

即约 **5–6×** 提升；小任务首跑含建池约 10 s，第二个任务约 4.6 s（4 portal、5 轮）。
可用 `MAXFIELD_POOL_SIZE` 固定池大小（默认 `os.cpu_count()`）。


## 21. 显示与调试（早期版本）

- 「任务清单」「钥匙与准备」以及输出文件（`key_preparation.txt/.csv`、`ownership_preparation.txt`、
  `agent_key_preparation.txt/.csv`、`agent_assignments.txt/.csv`、`agent_N_assignment.txt`）
  一律显示 **portal 名**，不再显示 portal 编号；
- 「调试」页签位于 **JSON 右侧**：显示该任务的后端 stdout / stderr（计算中每 1.5 s 实时刷新），
  不再放在「概况」页末尾；任务失败时也在这里查看完整报错；
- 迭代**提前收敛**：连续 `max(64, 迭代次数/5)` 轮没有更好的 AP 时自动停止，并在日志里打印
  `Early stop after N iterations`，避免 1000→2000 轮纯重复；
- 服务端版本号显示（当前 `1.24.2`）。

**线性施工顺序**（`linear_order`，默认开）：生成后按 field 质心把场分成最多
`build_segments`（默认 10，3–20）段，段按最西端起步的最近邻（NN）顺序排成一条线；
link 严格按「段块」顺序施工（不再让 field 完成依赖把顺序打乱，依赖只影响原优化目标），
块内用最近邻减少回头路；单 agent 的路线直接按施工顺序走（不再二次重排）。
概况可查看「建场段数」。早期版本 70 Po 实测：link 段切换 126→8（共 197 条），
步行段切换 110→3（共 98 步），步行总里程 21.0→12.5 km，AP 不变。

## 22. 路径优先与交互完善（早期版本）

- `path_first`（默认开）：计划选择先最小化单探员步行路径，再最大化 AP；可在左栏取消勾选回到 AP 优先。
- 层数点选：点「层数」后，在地图上任意位置单击即可显示该点被多少层 field 覆盖。
- portal 悬停新增 `links in / links out`；- 概况删除「交叉 link / 出入口提醒」卡，新增「预计 MUs」= field 总面积 ÷ 1e6 × 2000（按 2000 人/km² 粗估）。
- JSON 页签：复制 / 导出 JSON / 导入 JSON（导入仅本页展示）。
- 设置 → 主题：白色 / 黑色 / 跟随浏览器本地时间（默认；按浏览器所在时区与本地时间，8–18 点白，18–8 点黑，每分钟自动检查）。浅色主题有独立的画布调色板（底色/网格/portal/link/field/层数色）与组件配色；「钥匙与准备」按探员分列显示每人每 portal 需要的 key。
- 设置 → 错误汇报：一键上传当前 Po 列表、计算参数、页面错误、最近/当前任务的请求、日志、状态与结果（`plan.json`）等诊断信息到服务器 `data/reports/`，不会发送大模型 API Key。
- 深链搜索做了进程内缓存；`[plan]` 过程行会出现在「后端输出」里。

## 23. 同时行动多人调度（v1.3.0）

- 生成改为「先定计划、再排人」：所选模式（单/双/三顶点、竹笋等）先完整生成 link/field 与依赖，
  调度器只重排合法施工顺序和探员分配，不丢 AP；同一计划 route 与 simultaneous 实测 AP、link、field
  完全一致。
- `agent_strategy` 选项：`simultaneous`（默认，同时行动最短工期）、`route`（旧，OR-Tools 按切点分配）、
  `round_robin`（线性轮流）；旧浏览器 localStorage 里的 `route` 首次加载自动迁移到 `simultaneous`。
- `walk_pace`（分钟/公里，默认 15、范围 5–60）：走路速度 = 1000 / (walk_pace × 60) m/s；结果与
  任务清单显示 `walk_m`、`wait_s`、`total_walk_m`、`total_wait_s`。
- 「最近任务」列表每行都显示生成模式（如「单顶点多重」「竹笋」），不再依赖旧任务是否带模式字段。
- 概况在同时行动下显示「全员步行」「总等待」「SBUL 总数」，并保留单探员线性参考供对照。
- 验证：81 单测通过；18 Po / 45 link / 3 探员同计划对比，route 工期 2000.0 s → simultaneous
  743.4 s（AP 95,585 不变），并出现 27.6 s 显式等待。

## 24. 竹笋施工顺序与 field 下 link（v1.4.0）

- 用户要求竹笋的 field 下 link 越少越好：不再靠删除候选来「规避」，几何、定向、AP、link/field
  数量保持不变，改为在施工顺序上保证「起点在已有 field 内的 link」不出现：
  对所有 field，其三条边都排在所有起点位于该 field 内部的 link 之后；树形结构下必无环。
- 同步调度（simultaneous）会按最早完工重排全队施工顺序，因此把「起点在 field f 内的 link」
  加入 f 闭合边的依赖，使依赖 DAG 在任何并行/线性重排下都保持 field 下 link = 0。
- 实测（默认 simultaneous，2 探员）：合成 3 层 15 link/13 field/AP 33,195/0 field下；
  4 层 42/40/91,146；5 层 123/121/264,999；6 层 366/364/786,558；真实 4 层例 42/40/91,146，
  全部 `under_field_links=0`、`under_field_violations=0`、`crossings=0`。
- 校验器 `_point_in_triangle` 增加相对容差，修复边界/顶点 portal 被误判为严格内部的问题。

## 25. 大点群竹笋快速搜索与进度/ETA（v1.5.2）

- 全量位集 DP 是 O(n³)/层：678 Po 点群下仅第 2 层枚举就会超过 120 秒默认上限
  （任务卡在 8% 进度、ETA 随已用时间不断上涨）。现在 portal 数超过 200 时自动切换到
  「快速几何回溯搜索」：在候选外层三角形内按均衡度递归选取中心点、失败记忆剪枝，
  仍保持「优先面积较小且可行的外层三角形」的默认策略；指定 3 个外层顶点时只搜该三角形。
  小点群（≤200）继续使用原有的逐层 DP，`layers=max` 仍按 7→3 从高到低求解。
- 实测 678 portal 点群（`bamboo_time_limit=60`，1 探员）：5 层 123 link / 121 field 方案
  在约 15 秒内完成（几何求解约 6.7 秒），
  `under_field_links=0`、`under_field_violations=0`、`crossings=0`。
- 竹笋求解会向任务进度回报阶段分数（解析→几何搜索/DP→排序校验），不再长时间停在 8%；
  若进度超过 20 秒没有变化，前端的 ETA 不再按已用时继续增长，而是提示等待计算进程。

## 26. 竹笋大点群「先粗后细」搜索（v1.6.0）

- 大点群（>200 portal）的快速几何搜索加入两级粗化，所有最终 link 仍只使用真实 portal：
  1) 全局外层选择：先按空间网格把点群分成若干小区，每格取靠近格内均值的真实 portal 作为
     代表，用代表点抽样外层三角形；随后仍补充全体真实 portal 的抽样并合并按面积排序。
  2) 递归中心选择：在候选中心较多的三角形内，按重心坐标把候选 portal 分格；每格用格内
     坐标均值作为「虚拟粗点」评估均衡度并排序，先尝试最靠近该粗点的真实 portal；格子代表
     都失败后仍回退尝试格内其余真实 portal，保证搜索完整。
- 实测 678 portal 点群单次几何求解（time_limit=30，无指定外层）：5 层约 3.8 秒、6 层约
  6.4 秒，5 层仍输出 123 link / 121 field / 0 field 下 link；7 层在 30 秒内仍未找到方案。
  85 项单测全部通过。

## 27. 多语言界面与日文输入支持

- 右上角「⚙ 设置」顶部新增「语言」选择：简体中文 / 繁體中文 / English / 日本語，
  选择后立即生效并保存在浏览器 `localStorage`（`maxfield.lang`）；静态文案、按钮、
  提示、占位符、动态结果与任务列表都会随语言切换。
- 词条由构建脚本生成静态 `server/static/i18n.js`（不增加后端依赖，也不改 JSON API
  的数据结构），运行时用浏览器端词典 + DOM 观察器处理动态渲染的文本与属性；
  页面加载时按 `localStorage` 恢复语言；没有保存过选择时自动读取浏览器语言：
  简体中文（zh、zh-CN、zh-Hans*、zh-SG 等）→ 简体中文，繁体中文（zh-TW、zh-HK、zh-MO、zh-Hant*）→ 繁體中文，
  日文（ja*）→ 日本語，其他语言 → English。手动选择后会记住，不再跟随浏览器变化。
- CSV 导入新增日文表头别名（`ポータル名`、`緯度`、`経度`、`キー` 等）与日文编码
  自动识别：UTF-8 / CP932(Shift_JIS) / EUC-JP / GBK / GB18030；纯汉字 Shift_JIS
  通过表头词和常用汉字打分避免被同字节的 GBK 抢占。

## 28. IITC 插件：Update to Maxfield（v1.18.0）

浏览器用户脚本：`server/static/iitc-maxfield.user.js`（页面地址
`/static/iitc-maxfield.user.js`，支持 Tampermonkey / Violentmonkey，IITC 页面为
`https://intel.ingress.com/*`）。它给 IITC 右侧工具箱追加 **Update to Maxfield**。
用户脚本版本 1.3.2：界面文案跟随浏览器语言（简体中文 / 繁體中文 / English / 日本語），
也可在弹窗顶部「界面语言」下拉框手动切换（保存到
`localStorage['iitc-maxfield.lang']`），切换语言只即时更新界面文案，不重建弹窗，
已找到的 portal 列表和填写的数据不会丢失；在真实 IITC 中通过原生
`window.dialog` 打开，整体为 IITC 深色 + 金色强调的经典插件风格。

### 安装与使用

1. 在管理器中新建用户脚本，把 `iitc-maxfield.user.js` 全文粘贴进去并保存；或让管理器
   直接安装 `http(s)://<你的 Maxfield 地址>/static/iitc-maxfield.user.js`。
2. 打开/刷新 `https://intel.ingress.com/intel`，启用 IITC 的 **Draw tools**，
   并确保当前视野内的 portal 已经加载完成（本插件读取的是页面已加载的
   `window.portals` 与 `plugin.keys`，不依赖特定第三方插件）。
3. 用 Draw tools 绘制一个 **Polygon** 或 **Circle**（可画多个，取最后绘制的那个）。
   地图缩放过小时，IITC 默认只会按较低细节拉取 portal；点弹窗里的「刷新区域」
   会临时强制按高细节（数据缩放 17）重新请求当前视野，并等待地图数据刷新完成后再收集。
4. 点右侧工具箱 **Update to Maxfield**：弹窗显示区域类型/半径（或多边形顶点数）与
   找到的 portal 数、可编辑的 Maxfield 列表（原生格式，含 keys）。可点「复制 Maxfield 列表」
   或「复制 Multi Export 格式」手动粘贴，也可直接「上传到 Maxfield」。
   弹窗打开后再绘制/编辑/删除 Draw tools 图形，或地图数据刷新完成（`mapDataRefreshEnd`），
   会自动重读当前图形和已加载 portal（读取 `pluginDrawTools` 事件与地图的
   `draw:created/edited/deleted` 事件）；也可手动点「刷新区域」主动重新请求数据。
5. 上传前可在弹窗「Maxfield 地址与选项」里修改 Maxfield 地址（默认
   `http://127.0.0.1:8010`，保存在浏览器 `localStorage` 的 `iitc-maxfield.baseUrl`）；
   勾选「上传后打开 Maxfield」会新开 `?iitc=<id>` 页面。
6. 已打开的 Maxfield 页面每 2 秒轮询一次 `/api/iitc/import/latest`，有新上传会**自动把
   portal 列表填入左侧表单，并清空右侧上一次任务的旧结果视图**（不会启动计算，仍需选参数
   后点「开始计算」）。用 `?iitc=<id>` 新打开的页面同样只展示新导入的 portal，不会自动恢复
   上一次任务的结果。

### 说明与限制

- 区域判定：Polygon 用外环射线法（边界 0.5 m 容差），Circle 用球面距离
  （`radius + 0.5 m` 容差）；收集当前 `window.portals` 中已加载的 portal。
  portal 名称里的 `;` 换成 `,`、`#` 换成全角 `＃`，避免破坏原生列表格式。
- 读取与导出：本插件只调用 IITC Draw Tools 的绘图数据，读取 portal 列表与导出
  Maxfield 列表均为插件内置实现，不依赖 Show All Portals、Multi Export 等其他插件。
  多个绘制图形中只使用最后绘制的 Polygon / Circle。「刷新区域」会仿照 Show All Portals
  暂时把 IITC 的 `getDataZoomForMapZoom` 设为 17 并调用 `mapDataRequest.refresh()`
  （对应当前视野；完成后恢复原设置）。高细节会请求更多瓦片，IITC 默认重试/排队延迟较长，
  因此等待上限为 90 秒：等待期间每秒用当前已加载的 portal 刷新列表并显示已等待秒数与数量；
  超时后直接读取当前已加载的数据，之后收到 `mapDataRefreshEnd` 仍会自动更新列表。
  它仍只加载**当前地图视野**内的 portal：如果形状超出视野，请缩小/移动地图让区域进入视野后再刷新；
  不点刷新时不会额外请求或显示视野之外的 portal。
- 形状读取兼容：优先读 Draw tools 内存中的 `drawnItems`（圆的 `getRadius/getLatLng`、
  多边形的 `getLatLngs`），内存为空时回退扫描 `plugin-draw-tools-layer` 等本地存储
  中含 `draw-tools` 的 key（兼容 MPE 项目和旧版存储格式）。
- keys 取自 IITC 的 `plugin.keys.keys[guid]`；没有 key 时写 0 并省略。
- 多语言支持：`zh-CN` / `zh-TW` / `en` / `ja` 四套文案随浏览器语言自动选择，
  也可在弹窗内手动切换（`iitc-maxfield.lang` 可覆盖为 `zh-CN`、`zh-TW`、`en` 或 `ja`）。
- 弹窗样式：IITC 内优先使用 `window.dialog` 原生对话框（标题栏与拖动由 IITC 提供）；
  无 `window.dialog` 的环境（如本地预览）使用同风格的回退弹窗。
- 上传走 `POST /api/iitc/import`，后端统一把 `lat/lon` 规范成 7 位小数并生成
  `name; lat,lon; keys=N` 文本存入 `data/iitc_imports.json`（最新 50 条，重启保留）。
  最多 5000 个 portal（与 Maxfield 计算上限一致），非法项会被忽略并计数。
- **部署注意**：IITC 是 HTTPS 页面。把 Maxfield 部署到公网时请用 HTTPS（同一反代
  同时对外提供页面与 API），否则浏览器会拦截 `https → http` 的混合内容；
  若 Maxfield 地址填 `127.0.0.1/localhost`，新版 Chrome 会要求用户在弹窗中允许
  「访问本地网络」，拒绝后会上传失败（可直接改用复制粘贴）。API 无鉴权且
  `/api/iitc/*` 带 `Access-Control-Allow-Origin: *`，公网部署请自行为整个站点加访问控制。
