# Engineering Checklist

当前实现：v0.3。范围：单表清洗 Agent，LLM 规划 + 确定性执行 + 独立校验 + 人工审批。

## 1. 范围与边界

已实现：

- CSV / Parquet / XLSX 单表清洗；
- 10 个白名单动作；
- LangGraph 工作流（9 节点主流程 + 可选 semantic_review）。
- 人工审批、checkpoint、修复循环；
- PostgreSQL 元数据/状态/审计/artifact；
- 结果预览与 CSV / XLSX / Parquet 下载；
- 上下文压缩、trace、token usage、成本估算；
- 有界分页规划；
- 可选语义抽样；
- Beta 访问码、限流、上传限制；
- Docker、Render Blueprint、GitHub Actions。

不包含：

- 多表 join、数仓调度、流批任务；
- 多租户/登录/RBAC；
- 通用数据分析或聊天式查询；
- 自动生成并执行任意 pandas/SQL 代码；
- 多 Agent 协作；
- 模型训练。

## 2. 编排

- [x] 显式状态机：ingest → profile → diagnose → semantic_review(optional) → plan → approve → execute → validate → repair → report。
- [x] 条件边：审批通过/拒绝；校验通过/失败；修复轮数与 plan 调用预算。
- [x] `interrupt` / `Command(resume=...)`；`thread_id=run_id`。
- [x] PostgresSaver 持久化；MemorySaver 用于测试。
- [x] 修复后必须再次审批，不能绕过人工。
- [x] 超出修复轮数或 plan 预算 → `needs_review`。
- [ ] 取消/暂停 API、幂等键、异步 worker。
- [ ] 多表任务编排。

## 3. 上下文与规划

当前策略：

- profile 仅包含列统计，不发送原始样本行。
- rules 最多 12 条，issue 最多 80 条，按字符预算分块。
- issue 按完整 JSON 对象截断，不切断对象。
- trace 记录 `context_truncated`、`issue_count_sent`、`issue_count_total`、`prompt_chars`、`truncated_blocks`。
- 记录 `llm_usage`、`estimated_cost`；价格通过 `LLM_PRICE_INPUT_PER_1M` / `LLM_PRICE_OUTPUT_PER_1M` 配置。
- LLM API 不可用、返回非法 JSON、空计划、未知动作时使用 deterministic fallback。

有界分页：

- 触发条件：完整 prompt 被截断，且 `PAGED_PLANNING=1`。
- 默认：`PLAN_PAGE_COLUMNS=20`、`MAX_PLAN_PAGES=2`（初始页计入）。
- page 0 给 LLM 规划；page 1 用于 repair；fallback 始终合并覆盖全部 issue。
- 达到页数上限后不再翻页，转一次全量 fallback；`fallback_exhausted` 阻止继续循环。
- 页面 issue 使用 compact JSON（去掉 `suggested_action`）控制上下文。
- 分页只影响 LLM 看到的规划输入；执行与校验仍读取全表。

未完成：

- [ ] tokenizer 级 token 估算（当前为字符预算）。
- [ ] 按主题/依赖关系做列分组，而非固定列顺序。
- [ ] prompt prefix 缓存。
- [ ] benchmark 聚合 token/cost。
- [ ] 跨页动作冲突的显式检测（当前依靠去重、排序、人工审批和 validator）。

## 4. 记忆与状态

- [x] 运行状态：LangGraph checkpoint。
- [x] 业务历史：runs / plans / approvals / validations / audit_logs。
- [x] 规则记忆：成功校验后才写入；作为 prompt hint，不是硬约束。
- [x] 高风险动作风险由动作注册表决定，不采信 issue 中的默认 risk。
- [x] 规则保存前重新做动作校验。
- [ ] 规则检索/版本化/回滚。
- [ ] 跨 run 的语义记忆与用户偏好。
- [ ] 硬规则匹配与软提示的消融。

## 5. 安全

- [x] 10 个白名单动作；默认拒绝未知动作。
- [x] 参数校验；列存在性校验。
- [x] 高风险动作 `drop_column` 需人工批准。
- [x] `X-Access-Code` Beta 门禁。
- [x] 单实例滑动窗口限流。
- [x] 上传扩展名 / 大小 / 行数 / 列数限制。
- [x] 部署环境关闭自动批准。
- [x] 表内容、列名、规则文本作为 untrusted data。
- [x] 下载响应 `nosniff`。
- [x] API Key 不进入前端和仓库。
- [ ] 真正认证与 RBAC。
- [ ] 对象级授权。
- [ ] 公式注入防护。
- [ ] 病毒/恶意文件扫描。
- [ ] PII 合规识别与脱敏。
- [ ] 审计日志不可篡改与外部汇聚。

## 6. 可靠性

- [x] validator 独立于 LLM，读取完整 cleaned 数据。
- [x] 修复轮数上限 2；plan 调用上限 3。
- [x] 校验失败时重新 profile / detect / plan。
- [x] 修复 prompt 携带上次 failed checks。
- [x] 无 plan 时不再 repair。
- [x] 全量 fallback 的最后安全阀。
- [x] 页数上限后的停止条件。
- [ ] 超时、重试分类、熔断。
- [ ] worker 崩溃恢复与任务重放。
- [ ] 大表流式处理/内存上限。
- [ ] 一键回滚 API（原始数据保留，可重跑）。

## 7. 观测与成本

- [x] 节点 trace。
- [x] plan / repair 的上下文统计。
- [x] LLM usage 与估算成本。
- [x] plan_source / fallback_reason。
- [x] 每轮历史与 validation 明细。
- [x] run 级耗时。
- [ ] 结构化日志与 trace ID 关联。
- [ ] Prometheus/OpenTelemetry 指标。
- [ ] 成本预算与告警。
- [ ] 失败率、fallback 率、截断率 dashboard。

## 8. 评测

当前评测：

- 30 张合成脏表，120 行/表，26,040 dirty 单元格，1,350 注入。
- full / single-LLM-code baseline / no-op 三组。
- 指标：end-to-end、recoverable、missing、placeholders、outliers、duplicate tables、unsafe change。
- full 100% (30/30)，baseline 10% (3/30)，no-op 0%。
- 30 张表中 24 张走 fallback；结果主要验证闭环，不代表真实业务或纯 LLM 规划效果。

不足：

- 合成注入与动作库高度对应。
- 缺少公开脏表、holdout、置信区间。
- 缺少跨表/跨列语义问题的评测。
- 缺少分页/截断场景的专门评测集。

后续：

- [ ] 公开脏表与独立 holdout。
- [ ] bootstrap 置信区间。
- [ ] 分页规划与 fallback 的消融。
- [ ] 语义抽样 findings 的人工评估。
- [ ] 成本/延迟/成功率对比。

## 9. 多 Agent 决策

当前不引入多 Agent。

原因：

- 流程强顺序；
- 已有独立 validator 和人工审批；
- 多 Agent 会增加状态、消息协议、重复调用、成本和评测复杂度；
- 逻辑角色已经区分：Planner、Executor、Validator、Approver，但仍是单 Agent 流程。

重新评估条件：

- 需要跨多数据源或并行诊断；
- 需要独立 critic 对计划做语义审查；
- 消融显示多 Agent 的 end-to-end 收益高于成本、延迟和失败率代价。

不建议 Planner / Coder / Reviewer 三方 LLM 互聊，除非有明确评测收益。

## 10. 部署与运维

- [x] 本地嵌入式 PostgreSQL（pgserver）。
- [x] Dockerfile.api / Dockerfile.ui。
- [x] Render Blueprint（API + PostgreSQL + UI）。
- [x] GitHub Actions CI。
- [x] Beta 访问码、限流、关闭自动批准。
- [x] artifact 入库，支持重启后下载。
- [ ] 对象存储。
- [ ] 生产 PostgreSQL、备份与恢复演练。
- [ ] 密钥管理服务。
- [ ] 发布/回滚流程。
- [ ] 监控、告警、日志留存。

部署步骤与验证清单见 [DEPLOYMENT.md](DEPLOYMENT.md)。

## 11. 测试

当前 22 项：

- 动作白名单与参数校验；
- profiler / issue 检测；
- validator；
- LangGraph 自动批准；
- FastAPI HITL；
- CSV / XLSX 上传；
- preview；
- CSV / XLSX / Parquet 下载；
- Beta gate / 限流；
- 上下文截断与 token；
- 语义抽样；
- 分页规划、页数上限、45 列图流程。

后续：

- [ ] 失败注入测试（LLM 超时、非法 JSON、空计划）。
- [ ] 并发审批与重复 resume。
- [ ] 大数据量/宽表性能测试。
- [ ] 安全测试与依赖扫描。
- [ ] 前端端到端测试。

## 12. 优先级

P0：

1. 真认证与租户隔离；
2. 对象存储；
3. 审计与密钥管理；
4. 公开/holdout 评测。

P1：

1. 规则硬匹配与消融；
2. 分页与列分组；
3. token/成本 dashboard；
4. worker 与取消/幂等。

P2：

1. 多 Agent critic（仅在收益明确时）；
2. 多表任务编排；
3. 语义 findings 的闭环修复。
