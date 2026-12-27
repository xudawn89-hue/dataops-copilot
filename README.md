# DataOps Copilot

可控的表格数据清洗 Agent。LLM 从白名单动作中选择计划与参数；Python 负责全表诊断、执行与独立校验；人工批准后执行，校验失败进入有限修复循环。运行状态、审批、校验、规则、审计和最终结果 artifact 持久化到 PostgreSQL。

当前版本：**v0.3**。测试：**22 passed**。CI：GitHub Actions。

仓库：<https://github.com/xudawn89-hue/dataops-copilot>

---

## 功能

- 单表清洗：CSV / Parquet / XLSX 上传，CSV / XLSX / Parquet 导出。
- 9 节点主流程 + 可选 semantic_review：ingest → profile → diagnose → semantic_review(可选) → plan → approve → execute → validate → repair → report。
- 白名单动作：10 个受控清洗动作，动作名、参数和风险等级由注册表校验。
- 人在回路：计划执行前需人工批准；修复后的计划再次审批。
- 独立校验与修复：validator 重新检查完整数据；失败最多修复 2 轮。
- 可观测：trace 记录上下文截断、issue 覆盖数、prompt 字符数、LLM token usage 与估算成本。
- 有界分页规划：prompt 截断时按列分页给 LLM 机会，最多 2 页；其余 issue 由 fallback 覆盖。
- 可选语义抽样：默认关闭；小表抽样只读检查；PII 样式列默认排除。
- 结果交付：在线预览、结果下载、多轮清洗历史、report / trace 查询。
- 工程化：PostgreSQL 持久化、PostgresSaver checkpoint、Beta 访问码、限流、上传限制、Docker、Render Blueprint、CI。

## 设计原则

1. **LLM 不执行数据操作**：只输出 `{"name", "params", "reason"}`；执行由 Python 完成。
2. **全量处理，压缩规划输入**：profile / diagnose / execute / validate 读取完整 DataFrame；LLM 只接收压缩后的表画像和 issue。
3. **默认拒绝**：未知动作、非法参数、越权列名会被拒绝。
4. **独立校验**：validator 不依赖 LLM 自评。
5. **有限回环**：修复有轮数和调用预算；无法修复时进入 `needs_review`。
6. **可恢复**：checkpoint 与业务表持久化；审批可中断与恢复。

## 架构

```text
Streamlit UI
   │  HTTP + X-Access-Code
   ▼
FastAPI
   ├─ /datasets/upload              → 上传与数据集元数据
   ├─ /runs                         → LangGraph StateGraph
   │     ingest → profile → diagnose → semantic_review(可选)
   │       → plan → approve → execute → validate → repair → report
   ├─ /runs/{id}/approve            → Command(resume=...) + PostgresSaver
   ├─ /runs/{id}/preview            → 清洗结果分页 JSON
   ├─ /runs/{id}/cleaned            → CSV / XLSX / Parquet
   ├─ /runs/{id}/trace              → 节点级 trace
   └─ /rules                        → 规则记忆
          │
          ├─ PostgreSQL：datasets / runs / plans / approvals / validations /
          │              rules / audit_logs / artifacts / checkpoints
          ├─ Parquet：original / cleaned / diff（运行目录本地盘）
          └─ qwen-plus（后端 LLM API）
```

关键点：

- 业务数据在 Parquet；元数据、历史、状态、审计和最终 artifact 在 PostgreSQL。
- 原始数据只读，每轮输出独立 Parquet 文件，report 记录最终 `cleaned_path`。
- 最终 cleaned Parquet 字节写入 `artifacts` 表，实例重启后仍可预览和下载。
- 支持 10 万行、50 列以内的单表；默认上传大小 5 MB，可配置。

## 白名单动作

| 动作 | 作用 | 风险 |
|---|---|---|
| `standardize_missing` | 统一空值/占位符 | low |
| `trim_whitespace` | 去除首尾空白 | low |
| `drop_duplicates` | 删除完全重复行 | medium |
| `fill_missing` | 中位数/均值/众数/常量填充 | medium |
| `cast_type` | 类型转换 | medium |
| `parse_date` | 混合日期解析为 YYYY-MM-DD | low |
| `normalize_category` | 类目别名归一 | low |
| `clip_outliers` | IQR 裁剪异常值 | medium |
| `rename_columns` | 列重命名 | low |
| `drop_column` | 删除列 | high |

## 上下文与规划

- `_compact_profile()` 只发送列统计，不发送样本行。
- `MAX_CONTEXT_CHARS=8000` 分块预算；rules / profile / issues 独立限额。
- issue 按完整对象截断，不在 JSON 中间切割。
- trace 记录：
  - `context_truncated`、`issue_count_sent`、`issue_count_total`、`prompt_chars`；
  - `llm_usage`、`estimated_cost`、`plan_source`、`fallback_reason`。
- LLM 不可用或返回非法 JSON 时，使用基于 `Issue.suggested_action` 的确定性 fallback。
- 上下文截断时的策略：
  - 开启 `PAGED_PLANNING=1`：按列分页，page 0 先给 LLM 规划，再与全量 issue fallback 合并；repair 可用 page 1；最多 `MAX_PLAN_PAGES=2` 页；达到上限后不再翻页。
  - 关闭分页且 `FALLBACK_ON_TRUNCATION=1`：直接使用全量 issue fallback。
  - 两种策略都不会让未覆盖的 issue 静默丢失。

相关配置：

```text
PAGED_PLANNING=1
PLAN_PAGE_COLUMNS=20
MAX_PLAN_PAGES=2
FALLBACK_ON_TRUNCATION=1
MAX_CONTEXT_CHARS=8000
```

## 校验与修复

validator 在每次 execute 后读取完整 cleaned 数据，检查：

- 行数安全；
- 缺失值、占位符、空白；
- 重复行；
- 日期 ISO 格式；
- 数值转换；
- 类目变体；
- 异常值；
- 空列、重复列名。

修复流程：

```text
validate 失败
  → 重新 profile / detect 当前数据
  → 重新规划（LLM 或 fallback）
  → 人工批准
  → execute
  → validate
```

约束：

- `MAX_REPAIR_ROUNDS=2`
- `MAX_PLAN_CALLS=3`
- 达到分页或修复上限后进入 `needs_review`，不继续循环。
- 修复 prompt 会带上上次失败的 validation checks。

## 可选语义抽样

默认关闭：

```text
ENABLE_SEMANTIC_SAMPLING=0
SEMANTIC_SAMPLE_ROWS=5
SEMANTIC_MAX_ROWS=2000
SEMANTIC_COLUMN_ALLOWLIST=
```

启用后：

- 仅对小表（≤ `SEMANTIC_MAX_ROWS`）生效；
- 默认采样数值、日期、布尔列；
- 字符串列必须显式加入 allowlist；
- PII 样式列名（id/name/email/phone/address/notes/remark/备注/姓名/电话等）强制排除；
- 抽样原始行不写入 state/report/API；
- LLM 返回的 findings 只读展示，不自动加入清洗计划；
- findings 不等于合规级 PII 识别或脱敏。

## 版本迭代

| 版本 | 主要内容 |
|---|---|
| **v0.1** | LangGraph 清洗工作流、10 个白名单动作、人工审批、validator + repair、PostgreSQL 持久化、单表 CSV/Parquet 处理、30 张合成脏表评测。 |
| **v0.2** | 结果在线预览、CSV/XLSX/Parquet 下载、`.xlsx` 上传、最终 artifact 入库、Beta 访问码、限流、上传限制、清洗历史与结果页签、Docker / Render / CI 配置。 |
| **v0.3** | trace 记录 `context_truncated` / issue 覆盖数 / prompt 字符数 / token usage / 成本估算；有界分页规划与全量 fallback 合并；可选语义抽样检查；跨页与修复预算收紧；测试扩展到 22 项。 |

## 快速开始

```powershell
cd dataops-copilot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-local.txt
copy .env.example .env
```

配置 `.env`：

```text
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_API_KEY=...
LLM_MODEL=qwen-plus
```

启动：

```powershell
.\.venv\Scripts\python.exe scripts\run_dev.py
```

另开终端启动 UI：

```powershell
.\.venv\Scripts\python.exe -m streamlit run ui\streamlit_app.py
```

- API：<http://127.0.0.1:8000>
- Swagger：<http://127.0.0.1:8000/docs>
- UI：<http://localhost:8501>
- 测试：`.\.venv\Scripts\python.exe -m pytest`

依赖说明：

- `requirements.txt`：API + UI 通用依赖；
- `requirements-local.txt`：本地开发依赖，额外包含 `pgserver`、`pytest`、`httpx`。

本地默认：

- PostgreSQL：`127.0.0.1:55432`，数据库 `dataops`，用户 `postgres`；
- 数据目录：`data/pgdata`；
- 开发环境默认 `BETA_ACCESS_CODE` 为空、`ALLOW_AUTO_APPROVE=1`；
- 部署环境应关闭自动批准并启用访问码。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查、Beta gate、上传限制 |
| POST | `/datasets/upload` | 上传 CSV / Parquet / XLSX |
| POST | `/runs` | 创建 run |
| GET | `/runs` | 最近 runs |
| GET | `/runs/{id}` | 状态、计划、校验、历史 |
| POST | `/runs/{id}/approve` | 批准/拒绝/修改动作并恢复执行 |
| GET | `/runs/{id}/report` | 报告 |
| GET | `/runs/{id}/trace` | 节点 trace |
| GET | `/runs/{id}/preview` | 清洗结果分页 |
| GET | `/runs/{id}/cleaned?format=csv\|xlsx\|parquet` | 结果下载 |
| GET | `/rules` | 规则记忆 |

启用 `BETA_ACCESS_CODE` 后，业务接口需要 `X-Access-Code` 请求头。

## 评测

`eval/generate_dirty.py` 生成 30 张合成脏表：120 行/表，26,040 个 dirty 单元格，1,350 个注入。

| config | end-to-end | recoverable | missing | placeholders | outliers | duplicate tables | unsafe |
|---|---:|---:|---:|---:|---:|---:|---:|
| full | 100% (30/30) | 100% | 100% | 100% | 100% | 100% | 0.00% |
| baseline | 10% (3/30) | 67.5% | 60.0% | 56.7% | 60.0% | 60.0% | 1.09% |
| noop | 0% | 55.5% | 2.1% | 0% | 0% | 0% | 0% |

评测说明：

- full 平均 4.9 秒/表，平均修复 0.37 轮，平均规划 1.37 次。
- 30 张表中 `llm_planned_tables=6`、`fallback_planned_tables=24`（LLM API 连接失败时降级）。
- full 的 100% 主要验证白名单、校验和修复闭环；不能作为真实业务数据效果或纯 LLM 规划效果。
- baseline 的代码执行仅用于离线评测，不进入生产路径。
- 逐表结果：`eval/results/full.json`、`baseline.json`、`noop.json`；汇总：`summary.json` / `summary.csv`。

## 安全与边界

已实现：

- Beta 访问码；
- 单实例滑动窗口限流；
- 上传类型、大小、行数、列数限制；
- 关闭自动批准；
- 下载响应 `X-Content-Type-Options: nosniff`；
- API Key 仅在后端；
- prompt 将表内容、列名、规则文本标记为 untrusted data；
- 后端重启后最终 artifact 仍可预览/下载。

未实现：

- 真正登录、多租户、RBAC；
- 对象存储；
- 异步 worker、取消、幂等、SLA；
- 公式注入防护、病毒扫描、PII 合规脱敏；
- 多表 join / 数仓调度。

## 已知限制与后续方向

- 单表清洗，无多表关联与调度能力。
- 合成评测与动作库一一对应，需补充公开脏表与 holdout。
- 规则记忆目前是 prompt hint，不是硬约束；后续做规则硬匹配与消融。
- 分页规划上限默认 2 页；更宽表需要主题/依赖列分组，而不是继续增加页数。
- token 成本仅单次 run/plan 可见，聚合评测尚未汇总 cost。
- 上传文件与中间 diff 在当前实例本地盘，最终 artifact 与历史在 PostgreSQL。
- 无多 Agent；当前任务强顺序，已有独立 validator 和人工审批，多 Agent 收益需通过消融验证。
- 远程部署与运维手册见 [DEPLOYMENT.md](DEPLOYMENT.md)；工程化检查清单见 [ENGINEERING_CHECKLIST.md](ENGINEERING_CHECKLIST.md)。

## 项目结构

```text
app/
  main.py           FastAPI：上传、审批、历史、预览、下载
  graph.py          LangGraph 状态机、interrupt、repair、artifact
  actions.py        白名单动作、风险、diff
  profiler.py       读取、画像、issue 检测
  planner.py        LLM planner、上下文预算、分页、fallback、usage
  semantic.py       可选语义抽样（默认关闭、PII 过滤、只读）
  validator.py      独立校验
  security.py       Beta gate、限流
  artifacts.py      CSV/XLSX/Parquet 导出、preview
  models.py         SQLAlchemy models
  db.py             session / audit
  schemas.py        Pydantic
  config.py         环境变量
  static/swagger/   本地 Swagger 资源
ui/streamlit_app.py 前端
scripts/            run_dev.py、start_pg.py
eval/               generate_dirty.py、run_eval.py、merge_summary.py、results/
tests/              pytest（22 项）
Dockerfile.api / Dockerfile.ui / render.yaml / .github/workflows/ci.yml
DEPLOYMENT.md / ENGINEERING_CHECKLIST.md / docs/CHANGELOG.md
```

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```

覆盖：

- 白名单动作与参数校验；
- issue 检测；
- validator；
- LangGraph 自动批准流程；
- FastAPI HITL；
- CSV / XLSX 上传；
- preview；
- CSV / XLSX / Parquet 下载；
- Beta gate；
- 限流；
- 上下文截断、token usage、语义抽样；
- 有界分页规划与页数上限。
