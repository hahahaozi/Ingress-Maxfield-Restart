# AI 主导的 Maxfield 规划闭环：可行性与改进方案

> 分支：`maxfield-AI`　｜　基于版本：v1.6.10（`main` 的 `d313c6a`）
> 范围：评估「大模型主导约束与策略、Maxfield 负责确定性运算」的闭环是否可行，
> 并诊断现有路线线性度与多人分配问题，给出可落地的演进路线。

## 1. 结论（TL;DR）

**可行，但必须采用「LLM 负责意图/约束/评审 + 确定性求解器负责计算与校验」的混合架构；
不建议把最终几何计算和施工顺序完全交给大模型。**

- 大模型擅长的部分：理解自然语言目标、把目标拆成约束与权重（区域、指定顶点、
  施工段数、线性优先、agent 数量与分工意图）、在多次求解结果之间比较取舍、
  解释结果、提出下一轮修改建议。
- 大模型不可靠的部分：精确几何判断（点是否在三角形内、link 是否合法、AP 计分）、
  组合优化（link 施工顺序、多 agent 路线）、数值可复现性、长上下文下的一致性。
- 因此闭环的形状应是：**LLM 产出结构化「行动」（改约束/改参数/选候选/提路线假设）
  → 服务端白名单校验 → Maxfield 确定性求解 → 返回指标与诊断 JSON
  → LLM 读取指标决定下一步 → 有预算/迭代上限与人工确认出口。**
- 现有代码不需要推倒重写：已有 FastAPI 任务接口、参数助手（单轮自然语言→参数）、
  `planbuild` 求解与指标、路由/线性化模块；主要工作是**把单轮助手升级成带工具调用与
  结果回读的编排层，并把路线/多人分配从启发式升级为可评估的优化器**。
- 现阶段最值得先修的两个用户痛点（线性路线不够线性、多人分配死板）**主要不是 LLM
  问题，而是路线/分配算法问题**；LLM 可以在第二阶段参与「选择目标与约束」，但先把
  确定性优化器做强、把指标暴露清楚，闭环才有可靠反馈信号。

## 2. 目标与边界

### 2.1 目标形态

1. 用户用自然语言给出任务意图（例如：「3 个探员，尽量少走路，优先保证完美多重 5 重，
   分两个片区从东向西建」）。
2. LLM 将意图转成结构化约束/参数/策略，并调用确定性工具求解。
3. 求解返回指标（AP、link/field 数、嵌套层数、总步行、回头路、跨区移动、各 agent
   路线与用时、约束违反项）。
4. LLM 阅读结果，判断是否达标；未达标则修改约束（放宽/收紧/换目标）或换求解策略
   （不同 seed、不同段数、不同分配方案、不同起点）再次求解。
5. 满足停止条件后输出方案，**最终结果必须经过确定性校验器复核**，且所有数字来自
   服务端计算，不允许 LLM 自报或修改数字。

### 2.2 本期不做

- 不让 LLM 直接输出最终的 link 施工顺序或几何三角形并跳过校验。
- 不让 LLM 修改服务端源码、删除任务数据或读取宿主环境密钥。
- 不把不可复现的自由文本当作求解输入；所有进入求解器的输入都是白名单 JSON 字段。

## 3. 现有系统盘点

### 3.1 模块与接口

- `server/app.py`：FastAPI 应用。已有
  `/api/health`、`/api/version`、`/api/config`、`/api/import`、`/api/plan`、
  `/api/jobs`、`/api/jobs/{id}`、`/api/jobs/{id}/result`、`/api/jobs/{id}/files`、
  `/api/assistant`（单轮自然语言→参数）及其配置读写。
- `server/planbuild.py`：求解主流程（`run`）。生成模式：
  `maximize`（随机搜索）、`single/dual/triple`（启发式多重）、`perfect`（完美多重，
  当前按 Nuullll/multi-field 完美划分重写）。负责区域约束、施工段、线性化、
  分配、统计与输出。
- `server/maxfield/`：核心几何与优化（`plan.py` 的 `route_agents`、
  `router.py` 的 OR-Tools VRP、`perfect.py` 的完美划分求解、`reorder.py` 等）。
- `server/worker.py`、`server/jobs.py`、`server/iterpool.py`：任务执行、常驻
  worker 池、进度与取消。
- `server/llm.py`：OpenAI 兼容 chat 调用、设置管理、参数白名单
  （`ALLOWED_PARAMS`）、`extract_params` 单轮抽取。
- `server/static/`：原生 JS 前端（参数、地图、步骤、结果概况/任务清单/Key/输出/JSON/调试）。

### 3.2 已存在、可直接复用的能力

- 参数白名单校验（`server/llm.py`）与前端"AI 参数助手"入口。
- 任务异步执行与结果 JSON、进度、取消、历史任务。
- 结果指标：总 AP、link/field 数量、field 下超长 link、跨区统计、嵌套层数、
  建场段数、回头路、agent 总长、模拟建造耗时等（`to_dict`）。
- 完美多重求解器支持目标嵌套层数（3–6）的多解择优，失败会降级并警告
  （v1.6.10）。

### 3.3 现有不足（与本次需求直接相关）

1. **线性化是启发式贪心，不是全局最优**：
   - `_build_segments`（`server/planbuild.py:527`）按 field 质心用经纬度欧氏距离做
     k-means；经纬度单位不统一（经度随纬度收缩），高纬度地区会偏向南北方向。
   - `_linearize_build_order`（`server/planbuild.py:968`）把每条 link 按"起点 portal
     所在建场段"归类，再用段序+原始序的拓扑堆排序。依赖边的约束可能把后面段的
     link 提前拉进来，形成跨段折返；段内也不是 TSP，只是保持原始生成顺序。
   - 起步段固定为"最西端的段"，不一定会选到总步行最短的起点；没有 2-opt/Or-opt
     优化；段与段之间允许跳回。
   - 距离用直线欧氏/平面近似（`portals_dists`），不考虑真实路网/单行路/步行可达性。
   - 线性指标缺少"必须满足的约束"：当前 `backtrack_links` 只捕捉相邻 link 的
     连续反向，无法衡量整条路线的折返/交叉/总步行浪费。
2. **多人分配不是按路线分**：
   - 线性模式下 `_linear_assignments`（`server/planbuild.py:1078`）直接按
     `index % count` 轮流分配，并且所有人共享同一时间轴、一起走完整条路线。
     结果是"一人一步"轮流投 link，每个探员都在全程来回跑，路线连续性差。
   - 多人模式如果走了非线性的 `route_agents`（`server/maxfield/router.py:187`），
     是带先后访问顺序的 OR-Tools VRP，最小化总时间；它会把 link 切分成可能不连续
     的片段，且没有针对每个探员做地理连续性/负载均衡偏好，也没有 LLM 可用的
     方案对比。
   - 没有真正的并行调度建模（各 agent 同时行动、等待、key/时间窗口），也没有
     "按片区/按路线连续段"来划分任务。
3. **完美多重与约束工具化不足**：
   - 完美模式不使用指定顶点/区域约束（会忽略并警告）；目标层数只是多解尝试，
     不是可解释的约束求解。
   - 没有"修改某个约束后增量重算"的会话语义：每次都是全量任务。
4. **AI 助手只有单轮**：`extract_params` 只把一句话转成参数，不能调用求解、
   不能读取结果、不能多轮修改；也没有预算、日志、回滚与人工确认机制。
5. **服务端安全/部署**：无用户认证；LLM API key 存本地 `data/llm_settings.json`
   （提示用户保护）；若公网部署，需要反向代理认证与速率限制。AI 循环会放大
   调用成本与并发压力，必须有预算上限。

## 4. 可行性分析

### 4.1 LLM 能可靠承担的职责

| 职责 | 说明 | 可靠性 |
| --- | --- | --- |
| 意图解析 | 自然语言 → 目标、约束、参数 | 高 |
| 约束/参数编辑 | 修改区域、层数、段数、agent 数、权重、seed | 高（白名单校验后） |
| 策略选择 | 比较 2–3 个候选结果，选择更优或提出调整 | 中高（需结构化指标） |
| 结果解释 | 解释为何某方案步行多/AP 低/层数不足 | 中高 |
| 路线假设 | 提出起终点、片区划分、agent 分工方向 | 中（需确定性校验/优化器补全） |
| 精确几何/最优排序 | 直接决定 link 顺序、三角形合法性、AP | **不可靠，禁止作为最终依据** |

### 4.2 关键风险

- **幻觉/错误结论**：LLM 可能把不可行方案说成可行。对策：所有结果以
  `/api/jobs/{id}/result` 的 `stats`/`validation` 为准；LLM 只读这些字段；
  最终输出必须通过确定性 validator，否则拒绝。
- **迭代成本与延迟**：每轮求解可能是秒到分钟级（完美多重 47 Po 约 20–25 秒，
  大任务更久）。对策：工具支持快速评估模式（减少迭代次数/采样）、缓存、
  时间预算（每轮上限/总预算）、早停条件；SSE 或轮询进度。
- **不收敛/循环**：对策：最大轮数（例如 6）、最大 token/费用预算、结果哈希去重、
  无改进即停、必须人工确认。
- **可复现性**：同一请求多次求解可能不同（随机搜索/seed）。对策：每次任务记录
  完整参数（含 seed/目标层数/求解时限），AI 报告中引用 job id；模型不用负责复现。
- **安全**：公网部署需鉴权与 CORS/限流；LLM 工具接口仅暴露白名单操作，
  不暴露任意 shell/文件读写；密钥不出服务端、不回显浏览器。

### 4.3 成本/性能量级（估算，需实测）

- 单次 LLM 请求（几 k token 上下文 + JSON 工具结果）延迟约 1–5 秒；
  每轮求解再叠加数秒到数十秒；4–6 轮闭环总耗时约 1–5 分钟量级。
- 对交互式使用可接受；可在后台任务中异步执行，前端展示"AI 迭代轨迹"。

## 5. 目标架构

### 5.1 分层

```
用户意图
   │
   ▼
[LLM Orchestrator]  ── 工具调用（JSON only，白名单）
   │  plan_requirements / patch_constraints / run_plan /
   │  get_result / compare_candidates / propose_route_plan /
   │  validate_candidate / export_solution
   ▼
[Tool Gateway + Policy]  ← 鉴权、预算、参数校验、任务队列
   │
   ├── Maxfield 求解器（maximize / multi / perfect）
   ├── 路线与分配优化器（新增，确定性）
   └── 验证器 Validator（几何合法性、AP、依赖、约束、指标）
   │
   ▼
结果 JSON + 诊断指标 → 回到 LLM 评审 → 停止 or 下一轮
   │
   ▼
人工确认最终方案 / 导出
```

### 5.2 闭环状态机

1. `parse_intent`：LLM 产出 `Goal`（目标、硬约束、软约束、权重、预算）。
2. `solve`：调用 `run_plan`（可并行候选：不同 seed/段数/模式）。
3. `evaluate`：读取结构化指标 + 约束违反项；由确定性 `score` 或 LLM 按用户偏好
   排序（但数值以指标为准）。
4. `reflect`：若未达标，LLM 只能在工具白名单内提出修改（`patch_constraints`），
   由策略层检查是否合法、是否超出预算。
5. `accept`：达标或达到预算上限，生成报告与最佳方案；用户确认后 `export`。
6. 全程记录迭代树（每轮 params、job id、指标、LLM 理由），支持回滚与对比。

### 5.3 工具（函数调用）契约草案

所有工具返回统一信封：`{ok, error_code?, data, metrics?, warnings[]}`。

- `import_portals(text | csv)` → `{portals: [{name, lat, lon, keys?, sbul?}]}`
- `get_example()` / `get_config()`
- `run_plan(params, note?)` → `{job_id}`（异步；参数走现有 `/api/plan` 的校验）
- `get_job(job_id)` → `{state, progress, error?}`
- `get_result(job_id, include?)` → `{stats, links?, fields?, assignments, warnings,
  validation, files[]}`（LLM 默认只读精简结果，避免 token 爆炸）
- `compare_candidates(job_ids, weights?)` → 排序表 + 各指标差值
- `patch_constraints(base_params, patch)` → 新参数 + 变更说明（白名单字段）
- `propose_route_plan(portals, constraints)` → 结构化路线假设（LLM 可选；
  仅作为给优化器的提示/种子候选，不直接作为最终方案）
- `plan_routes(params or seed_plan)` → 调用确定性路线优化器
- `validate_solution(job_id | solution)` → pass/fail + 违规列表
- `export_solution(job_id, formats)` → 文件清单（TXT/CSV/PNG/JSON/GIF）

LLM 侧只允许这些工具 + 只读；写入源码/任意文件/执行命令不开放。

### 5.4 提示词与安全护栏

- 系统提示：明确"你只能提出参数/约束/候选，数值与合法性由工具计算"；
  告知指标单位与停止条件；限制每轮只做少量工具调用。
- 工具层校验：所有 `run_plan` 复用现有 `normalize_params`/`_parse_zones` 校验；
  未知字段拒绝而非忽略；对 `time_limit`、`iterations`、候选数设上限。
- 预算：按任务统计 LLM 调用次数/token 与求解总时长；默认上限如 6 轮、
  4 次求解、单次求解 60s（用户可调），超限进入"需要人工决策"。
- 结果引用：最终回答附每轮 job id 与关键指标，便于复现。

## 6. 路线线性度与多人分配改进（核心算法）

### 6.1 路线线性度

把当前问题形式化为**带先决约束的路径优化（Precedence-Constrained TSP / min-cost
linear extension）**：

- 节点：link（每 link 有起点/终点 portal）。
- 先决约束：field 施工依赖（来自 `graph.edges[e]['depends']`）；field 必须在其
  包含的 link 之后形成；同一 link 的依赖边必须先完成。
- 目标：最小化总步行距离（真实路网或 `portals_dists`）+ 惩罚（折返/跨区/回头路/
  段间跳转）。
- 约束：可指定起点/终点；可选施工段数与片区迁移惩罚；可加时间窗/并行 agent
  （多路线 cobot 调度）。

实现路径（由简到繁）：

1. **修好度量**：把经纬度距离改为米（项目已有球面/平面距离函数），统一使用
   `portals_dists`；路段距离如有路网数据则接入（可配置；无路网时用米制直线+
   步行系数）。
2. **双层优化**：
   - 外层：在依赖图的拓扑序上，用「几何近邻贪心 + 2-opt/Or-opt/ relocate」局部
     搜索优化行走距离；每次移动/交换都做依赖可行性检查。
   - 内层：把"段"从聚类改为**路线切片**：先求整条路线，再按行走距离/field 边界
     切成连续段；段序即路线顺序，避免跨段跳回。
3. **可选用 OR-Tools/CP-SAT**：把 link 作为任务、portal 作为节点、依赖作为
   precedence，构建小规模 PC-TSP；设置时间上限，超时回退到局部搜索解。
   对 50–300 link 规模，启发式 + 2-opt 通常已够。
4. **指标**：新增 `route_metrics`：
   - `walk_total_m`（全部 agent 步行合计）、`walk_switch_count`（link 间换起点
     距离/次数）、`segment_jumps`（段间跳回次数）、`backtrack_links`、
     `turn_back_edges`（>X m 的反向/交叉）、`route_order_violations`（应为 0）。
5. **对比验收**：对样例集（18 Po、42 Po、70 Po 等）比较修改前后：AP 不降
   （AP 由 field 决定，重排不应改 AP）、约束违反 0、总步行显著下降、回头路/段间
   跳转显著下降。

### 6.2 多人分配

不再按 `index % count` 轮流，也不把整个任务简单切三段。按目标选择以下策略之一：

1. **连续路线切分（默认）**：先得到一条全局线性路线，再按工作量（link 数 × 30 s
   + 步行）把路线切成 num_agents 段**连续区间**，每个 agent 从自己区间的起点出发，
   负责连续一段路线；可选重叠交接/接应点。这样每个人路线连续、少折返。
2. **片区划分 + 并行调度**：按区域/地理聚类分片区，每片区独立求路线；用依赖
   约束决定只能串行执行的跨区 link，其余并行。输出每个 agent 的时间轴
   （arrive/depart）与等待，模拟真实同时施工的并行 wall time（现在只是全局
   时间轴）。
3. **OR-Tools VRP/CP-SAT 精修**：在 1/2 的初始分配上做负载均衡与边界微调；
   目标是 max(agent 用时) 最小、总步行最小，同时满足 link 依赖。
4. **LLM 的角色**：给优化器提供偏好与约束（如"3 个 agent 按两片区，A 负责东区"、
   "每人不连续跨片区"），或从候选分配方案中选择；**不直接生成最终顺序**。
5. **验收**：每个 agent 的路线连续段数、跨区次数、总用时/最长用时、等待时间；
   对比轮流分配：总步行/最长用时降低，路线与时间轴合理。

## 7. 分阶段落地计划

| 阶段 | 内容 | 产出 | 风险/依赖 |
| --- | --- | --- | --- |
| P0（1–2 天） | 指标与诊断补全：路线指标、约束违反明细、结果精简视图；LLM 只读工具 | `route_metrics`、`get_result(compact)` | 低 |
| P1（2–4 天） | 路线引擎 v1：米制距离、连续段切片、拓扑约束 + 2-opt/Or-opt；多人连续切分 | 新 `route_optimizer`，参数 `route_strategy` | 需回归 AP 与约束 |
| P2（2–3 天） | AI 闭环 MVP：多轮 orchestrator + 工具白名单 + 预算/停止条件 + 迭代轨迹 UI | `/api/ai/plan`（异步）、前端面板 | 依赖 P0/P1 |
| P3（2–4 天） | 路线引擎 v2：CP-SAT/VRP、并行调度时间轴、路网距离可选 | 并行调度与方案对比 | 中 |
| P4（持续） | 评测集、提示词调优、回退人工、部署鉴权 | 评测报告、文档 | 中 |

每阶段都可独立交付；P0/P1 对现有用户痛点有直接收益，不依赖 LLM。

## 8. 验收标准（建议）

- AI 闭环：在「给定意图」下，LLM 能在 ≤6 轮/≤预算内产出方案，或明确报告失败并
  说明原因；所有最终数值与 `result.stats` 一致；validator 100% 通过。
- 线性路线：对固定样例集，AP 不变（允许因目标层数策略导致的显式变化），
  总步行距离较当前基线下降 ≥20%（可调目标），段间跳转/回头路显著下降。
- 多人：按连续路线/片区分配；最长 agent 用时与总步行不高于当前轮流方案，
  每个 agent 路线连续段数、跨区次数有指标记录。
- 安全：无 API key 泄露；LLM 不能调用白名单外操作；异常/超时不会留下悬挂任务。

## 9. 需要你确认的决策点

1. 部署环境：是否公网暴露？是否需要登录/令牌保护（影响 AI 工具接口安全设计）。
2. LLM 供应商与模型预算：OpenAI 兼容接口 or 其他；单任务可接受的最大轮数/时长/费用。
3. 路线距离：是否有真实步行路网数据（OSRM/自建），还是继续使用米制直线距离。
4. 多人语义：希望「每个 agent 负责连续一段路线（少走路）」还是「同一路线轮流
   投 link（当前行为）」，或「片区并行」作为默认。
5. 是否允许 LLM 改动请求参数之外的任何服务端状态（建议：不允许）。

## 10. 关联代码位置

- `server/app.py`：任务/助手 API
- `server/planbuild.py`：`_build_segments`(L527)、`_linearize_build_order`(L968)、
  `_linear_assignments`(L1078)、`run` 中线性/路由分支(L1404–1437)
- `server/maxfield/router.py`：`Router.route_agents`(L187)
- `server/maxfield/plan.py`：`Plan.route_agents`(L353)
- `server/maxfield/perfect.py`：`plan_perfect`(L567)、`build_perfect_plan`(L713)
- `server/llm.py`：`ALLOWED_PARAMS`、`extract_params`
- `server/static/app.js`：任务轮询、结果渲染、AI 参数助手、结果指标卡
