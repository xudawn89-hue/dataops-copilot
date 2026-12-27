# Changelog

## v0.3

- Trace：plan / repair 节点记录 `context_truncated`、`issue_count_sent`、`issue_count_total`、`prompt_chars`、`llm_usage`、`estimated_cost`、`fallback_reason`。
- 上下文：profile 去样本值；rules / profile / issues 分块预算；issue 按完整对象截断。
- 有界分页规划：`PAGED_PLANNING=1`、`PLAN_PAGE_COLUMNS=20`、`MAX_PLAN_PAGES=2`；截断时 page 0 先规划，再与全量 issue fallback 合并；repair 可用 page 1；达到页数上限后停止翻页。
- 修复：上次 validator failed checks 进入 repair prompt；达到页数/修复上限后转全量 fallback 并停止循环。
- 可选语义抽样：默认关闭；小表；默认结构化列；字符串 allowlist；PII 样式列排除；只读 findings。
- 测试：22 项，新增分页图流程、页数上限、compact issue、上下文测试。

## v0.2

- 结果预览：`GET /runs/{id}/preview`。
- 结果下载：`GET /runs/{id}/cleaned?format=csv|xlsx|parquet`；UI 提供 CSV / XLSX / Parquet 下载。
- 上传：支持 `.xlsx`；`.xls` 明确不支持。
- Artifact：最终 cleaned Parquet 字节写入 `artifacts` 表，实例重启后可预览/下载。
- UI：清洗历史、结果页签、报告可读化。
- 访问控制：Beta 访问码、滑动窗口限流、上传大小/行列限制、部署关闭自动批准。
- 部署与 CI：Dockerfile、Render Blueprint、GitHub Actions。
- 测试：覆盖下载、预览、Excel、访问控制。

## v0.1

- 9 节点 LangGraph 工作流：ingest → profile → diagnose → plan → approve → execute → validate → repair → report。
- 10 个白名单清洗动作与风险注册表。
- 人工审批与 `interrupt` / `Command(resume=...)`。
- 独立 validator、有限修复循环。
- PostgreSQL 持久化 run / plan / approval / validation / rule / audit。
- 30 张合成脏表评测：full / baseline / no-op。
