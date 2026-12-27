# Deployment

## 1. 架构

```text
Browser
   │
   ▼
Streamlit UI（Docker / Streamlit Community Cloud）
   │  HTTP + X-Access-Code
   ▼
FastAPI（Docker）
   │
   ├── PostgreSQL：metadata、runs、plans、approvals、rules、artifacts、checkpoints
   ├── LangGraph PostgresSaver：interrupt / resume
   └── LLM API（后端环境变量）
```

部署约束：

- UI 与 API 分离部署；UI 不持有 LLM Key。
- 清洗结果最终 Parquet 字节写入 PostgreSQL `artifacts` 表，实例重启后可预览/下载。
- 上传文件、diff、report 位于运行目录本地盘；生产环境建议替换为对象存储。
- `data/runs` 目录在云实例重启后可能丢失，元数据、history、checkpoint 和最终 artifact 仍在数据库。

## 2. 环境变量

### FastAPI

| 变量 | 说明 |
|---|---|
| `DATABASE_URL` | PostgreSQL 连接串；支持 `postgres://` / `postgresql://` |
| `LLM_BASE_URL` | OpenAI-compatible endpoint |
| `LLM_API_KEY` | 仅后端；不进入仓库或前端 |
| `LLM_MODEL` | 默认 `qwen-plus` |
| `BETA_ACCESS_CODE` | 访问码；部署时使用长随机串 |
| `ALLOW_AUTO_APPROVE` | 部署建议 `0` |
| `RATE_LIMIT_ENABLED` | 部署建议 `1` |
| `RATE_LIMIT_RUNS_PER_HOUR` / `RATE_LIMIT_UPLOADS_PER_HOUR` | 默认 20 / 20 |
| `MAX_UPLOAD_BYTES` | 示例 3145728（3 MB） |
| `MAX_ROWS` / `MAX_COLS` | 示例 2000 / 50 |
| `MAX_REPAIR_ROUNDS` / `MAX_PLAN_CALLS` | 2 / 3 |
| `MAX_CONTEXT_CHARS` | 8000 |
| `PAGED_PLANNING` / `PLAN_PAGE_COLUMNS` / `MAX_PLAN_PAGES` | 1 / 20 / 2 |
| `MAX_PREVIEW_ROWS` | 500 |
| `CORS_ORIGINS` | 仅浏览器直连 API 时需要 |
| `PERSIST_DB` | 1 |
| `USE_MOCK_LLM` | 0 |

### UI

| 变量 / Secret | 说明 |
|---|---|
| `API_URL` | FastAPI 公网 URL |
| `BETA_ACCESS_CODE` | 不需要放在前端；页面侧栏输入后通过 `X-Access-Code` 传给后端 |

Streamlit Cloud 的 Secrets：

```toml
API_URL = "https://<api-service-url>"
```

Render Blueprint 中由 `fromService` 注入。

## 3. 方案 A：Render Blueprint

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/xudawn89-hue/dataops-copilot)

`render.yaml` 定义：

- `dataops-db`：Render PostgreSQL；
- `dataops-api`：FastAPI Docker 服务；
- `dataops-ui`：Streamlit Docker 服务；
- UI 的 `API_URL` 从 API 服务地址注入。

步骤：

1. 在 Render Dashboard 选择 **New → Blueprint**，连接该 GitHub 仓库。
2. 应用 Blueprint。
3. 填写 `sync: false` 变量：
   - `LLM_BASE_URL`
   - `LLM_API_KEY`
   - `BETA_ACCESS_CODE`（长随机串）
4. 等待 API 与 UI 服务部署完成。
5. 打开 UI，输入访问码，上传测试表。
6. 调用 `GET /health`，确认 `beta_gate=true`、`auto_approve_allowed=false`。

Render 免费实例可能休眠；PostgreSQL 免费实例的配额与有效期以平台当前规则为准。

## 4. 方案 B：Render API + Streamlit Community Cloud

1. 在 Render 部署 FastAPI 与 PostgreSQL。
2. 在 Streamlit Community Cloud 部署 `ui/streamlit_app.py`。
3. 在 Streamlit Secrets 设置 `API_URL` 为 FastAPI 公网地址。
4. 在 FastAPI 设置 `BETA_ACCESS_CODE`、`ALLOW_AUTO_APPROVE=0`、`RATE_LIMIT_ENABLED=1`。

## 5. Docker 本地验证

```powershell
docker build -f Dockerfile.api -t dataops-api .
docker build -f Dockerfile.ui -t dataops-ui .
```

`Dockerfile.api` 与 `Dockerfile.ui` 分别只包含后端/前端依赖；数据库由外部 PostgreSQL 提供。

## 6. 部署后验证清单

```text
GET  /health                         → beta_gate=true, auto_approve_allowed=false
GET  /docs                           → Swagger 可访问
POST /datasets/upload                → 无访问码 401；带访问码成功
POST /runs                           → auto_approve=true 被拒绝
POST /runs/{id}/approve              → 人工批准恢复
GET  /runs/{id}/preview              → 清洗结果
GET  /runs/{id}/cleaned?format=xlsx  → xlsx 下载
```

## 7. 生产化边界

尚未包含：

- 真正登录、多租户、RBAC；
- 对象存储；
- 异步 worker、取消、幂等、SLA；
- 公式注入防护、病毒扫描、PII 合规脱敏；
- 多表 join / 数据仓库调度。

发布前应至少补充：正式认证、对象存储、审计保留策略、上传文件类型/内容进一步校验。
