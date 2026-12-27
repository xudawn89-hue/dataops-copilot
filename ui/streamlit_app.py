"""Streamlit front end for DataOps Copilot.

Local:
    python scripts/run_dev.py
    streamlit run ui/streamlit_app.py

Cloud (Render / Streamlit Community Cloud):
    set API_URL = https://your-fastapi-service
"""
from __future__ import annotations

from pathlib import Path

import os

import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="DataOps Copilot", page_icon="🧹", layout="wide")


def _normalize_api_url(value: str | None) -> str:
    value = (value or "http://127.0.0.1:8000").strip().rstrip("/")
    if not value.startswith(("http://", "https://")):
        value = "https://" + value
    return value


def _configured_api_url() -> str:
    env_url = os.getenv("API_URL")
    if env_url:
        return _normalize_api_url(env_url)
    try:
        secret_url = st.secrets.get("API_URL")
    except Exception:  # no secrets.toml locally
        secret_url = None
    return _normalize_api_url(secret_url)


API = _configured_api_url()


def _headers() -> dict[str, str]:
    code = st.session_state.get("access_code") or ""
    return {"X-Access-Code": code} if code else {}


def api(method: str, path: str, **kwargs):
    headers = {**_headers(), **(kwargs.pop("headers", {}) or {})}
    try:
        response = requests.request(
            method, f"{API}{path}", timeout=120, headers=headers, **kwargs
        )
    except requests.RequestException as exc:
        st.error(
            f"连不上 API（{API}）：{exc}\n\n"
            "本地请先在另一个终端运行：`.venv\\Scripts\\python.exe scripts\\run_dev.py`"
        )
        return None
    if not response.ok:
        st.error(f"{method} {path} -> {response.status_code}: {response.text[:500]}")
        return None
    return response.json()


def api_bytes(path: str) -> bytes | None:
    try:
        response = requests.get(f"{API}{path}", timeout=120, headers=_headers())
    except requests.RequestException as exc:
        st.error(f"下载失败：{exc}")
        return None
    if not response.ok:
        st.error(f"下载失败：{response.status_code} {response.text[:300]}")
        return None
    return response.content


st.title("DataOps Copilot")
health = api("GET", "/health") or {}

with st.sidebar:
    st.header("访问")
    code = st.text_input(
        "Beta 访问码（未启用可留空）",
        value=st.session_state.get("access_code", ""),
        type="password",
        key="beta_code_input",
    )
    if code:
        st.session_state.access_code = code
    elif "access_code" in st.session_state:
        del st.session_state["access_code"]
    if health.get("beta_gate") and not code:
        st.caption("此部署启用了 Beta 访问码，请填写。")

    st.divider()
    st.header("1. 上传脏表")
    uploaded = st.file_uploader("CSV / Parquet / Excel (.xlsx)", type=["csv", "parquet", "xlsx"])
    auto_approve = False
    if health.get("auto_approve_allowed", True):
        auto_approve = st.checkbox("自动批准（仅本地演示）", value=False)
    else:
        st.caption("此部署关闭了自动批准，计划需要人工确认。")

    if uploaded and st.button("上传并开始", type="primary"):
        files = {"file": (uploaded.name, uploaded.getvalue(), "application/octet-stream")}
        dataset = api("POST", "/datasets/upload", files=files)
        if dataset:
            st.session_state.dataset_id = dataset["id"]
            run = api(
                "POST",
                "/runs",
                json={"dataset_id": dataset["id"], "auto_approve": auto_approve},
            )
            if run:
                st.session_state.run_id = run["id"]
                st.session_state.run = run
                st.rerun()

run_id = st.session_state.get("run_id")
if not run_id:
    st.info("在左侧上传一个 CSV / Parquet / Excel 表开始。")
    st.stop()

run = api("GET", f"/runs/{run_id}")
if not run:
    st.stop()

st.subheader(f"Run `{run_id}` · 状态：`{run['status']}`")
cols = st.columns(4)
cols[0].metric("当前动作数", len(run.get("plan", [])))
cols[1].metric("当前问题数", len(run.get("issues", [])))
cols[2].metric("修复轮数", run.get("repair_count", 0))
cols[3].metric("校验", "通过" if (run.get("validation") or {}).get("passed") else "未通过")

tab_plan, tab_result, tab_report, tab_trace = st.tabs(
    ["清洗计划 / 审批", "清洗结果", "报告", "Trace"]
)

with tab_plan:
    context = run.get("plan_context") or {}
    if context:
        page_info = ""
        if context.get("page_mode"):
            columns = context.get("page_columns", [])
            page_info = (
                f"；分页 {int(context.get('page_index', 0)) + 1}/{context.get('pages_allowed', '?')}"
                f"（{columns[0] if columns else '?'}..{columns[-1] if columns else '?'}，"
                f"剩余 {context.get('remaining_columns', '?')} 列）"
            )
        st.caption(
            "LLM 上下文："
            f"issues {context.get('issue_count_sent', '?')}/{context.get('issue_count_total', '?')}，"
            f"prompt {context.get('prompt_chars', '?')} 字符，"
            f"截断={'是' if context.get('context_truncated') else '否'}"
            + (
                f"（{', '.join(context.get('truncated_blocks', []))}）"
                if context.get("truncated_blocks")
                else ""
            )
            + page_info
        )
    semantic = run.get("semantic_context") or {}
    if semantic.get("enabled"):
        with st.expander(
            "语义抽样检查（只读，不自动执行）",
            expanded=bool(run.get("semantic_findings")),
        ):
            st.caption(
                f"抽样 {semantic.get('rows_sampled', 0)} 行；列：{', '.join(semantic.get('sampled_columns', [])) or '无'}；"
                f"排除列：{', '.join(semantic.get('excluded_columns', [])) or '无'}"
            )
            if semantic.get("skipped_reason"):
                st.info(f"跳过原因：{semantic.get('skipped_reason')}")
            findings = run.get("semantic_findings", [])
            if findings:
                st.warning("语义发现仅供人工参考，不会自动加入清洗动作。")
                st.dataframe(pd.DataFrame(findings), width="stretch")
            elif not semantic.get("skipped_reason"):
                st.success("抽样检查未发现额外语义问题。")
    history = run.get("plan_history", [])
    validations = run.get("validation_history", [])
    if history:
        with st.expander(f"清洗历史（共 {len(history)} 轮）", expanded=len(history) > 1):
            for idx, item in enumerate(history, start=1):
                st.markdown(
                    f"**第 {idx} 轮** · source=`{item['source']}` · risk=`{item['risk']}` · "
                    f"{item['created_at'] or ''}"
                )
                issue_types = [
                    f"{i.get('type')}:{i.get('column') or '-'}" for i in item.get("issues", [])
                ]
                st.caption("问题：" + ("、".join(issue_types) if issue_types else "无"))
                if item.get("actions"):
                    st.dataframe(pd.DataFrame(item["actions"]), width="stretch")
                else:
                    st.caption("本轮没有动作。")
                if idx - 1 < len(validations):
                    v = validations[idx - 1]
                    failed = [c["name"] for c in v.get("checks", []) if not c.get("passed")]
                    st.caption(
                        f"执行后校验：{'通过' if v.get('passed') else '未通过'}"
                        + (f"；未通过项：{', '.join(failed)}" if failed else "")
                    )
                st.divider()
    if run.get("repair_count", 0) > 0:
        st.info(
            "当前下方显示的是修复后的最终状态；上面的「清洗历史」保留了每一轮的初始问题、动作和校验结果。"
        )
    st.markdown("**Detected issues（当前/修复后）**")
    issues = run.get("issues", [])
    if issues:
        st.dataframe(pd.DataFrame(issues), width="stretch")
    else:
        st.success("没有检测到问题。")
    st.markdown("**Proposed actions（当前/修复后）**")
    plan = run.get("plan", [])
    if plan:
        st.dataframe(pd.DataFrame(plan), width="stretch")
    if run["status"] == "awaiting_approval":
        st.warning("等待人工审批：请在下方确认计划。")
        comment = st.text_input("审批备注", value="")
        c1, c2 = st.columns(2)
        if c1.button("批准并执行", type="primary"):
            result = api(
                "POST",
                f"/runs/{run_id}/approve",
                json={"decision": "approve", "actor": "streamlit", "comment": comment},
            )
            if result:
                st.session_state.run = result
                st.rerun()
        if c2.button("拒绝"):
            result = api(
                "POST",
                f"/runs/{run_id}/approve",
                json={"decision": "reject", "actor": "streamlit", "comment": comment},
            )
            if result:
                st.session_state.run = result
                st.rerun()

with tab_result:
    if run["status"] in {"completed", "needs_review"}:
        preview = api("GET", f"/runs/{run_id}/preview?limit=500")
        if preview:
            st.caption(
                f"清洗后数据：显示 {preview.get('returned')} / {preview.get('total')} 行；"
                "更多行可下载完整文件。"
            )
            df = pd.DataFrame(preview.get("records", []), columns=preview.get("columns", []))
            st.dataframe(df, width="stretch", height=460)

            st.markdown("**下载 / 另存为**")
            st.caption(
                "点击下载后，浏览器会弹出保存位置；可以在保存对话框中选择桌面。"
                "网页无法静默写入你的桌面路径。"
            )
            csv_bytes = api_bytes(f"/runs/{run_id}/cleaned?format=csv")
            xlsx_bytes = api_bytes(f"/runs/{run_id}/cleaned?format=xlsx")
            parquet_bytes = api_bytes(f"/runs/{run_id}/cleaned?format=parquet")
            c1, c2, c3 = st.columns(3)
            if csv_bytes is not None:
                c1.download_button(
                    "下载 CSV",
                    data=csv_bytes,
                    file_name=f"{run_id}.cleaned.csv",
                    mime="text/csv",
                    width="stretch",
                )
            if xlsx_bytes is not None:
                c2.download_button(
                    "下载 Excel (.xlsx)",
                    data=xlsx_bytes,
                    file_name=f"{run_id}.cleaned.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    width="stretch",
                )
            if parquet_bytes is not None:
                c3.download_button(
                    "下载 Parquet",
                    data=parquet_bytes,
                    file_name=f"{run_id}.cleaned.parquet",
                    mime="application/octet-stream",
                    width="stretch",
                )
        else:
            st.info("清洗结果尚未生成；如果是历史 run，请重新运行一次以生成预览。")
    else:
        st.info("清洗完成后在这里查看结果并下载。")

with tab_report:
    if run.get("report"):
        report = run["report"]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("行数", f"{report.get('rows_before')} → {report.get('rows_after')}")
        c2.metric("动作数", len(report.get("actions", [])))
        c3.metric("校验", "通过" if report.get("validation", {}).get("passed") else "未通过")
        c4.metric("来源", report.get("plan_source", "-"))

        st.markdown("**最终动作**")
        actions = report.get("actions", [])
        if actions:
            st.dataframe(pd.DataFrame(actions), width="stretch")

        st.markdown("**执行 diff（行数 / 改动单元格）**")
        execution = report.get("execution", [])
        if execution:
            rows = []
            for e in execution:
                rows.append(
                    {
                        "action": e.get("name"),
                        "rows_before": e.get("rows_before"),
                        "rows_after": e.get("rows_after"),
                        "rows_removed": e.get("rows_removed"),
                        "cells_changed": e.get("cells_changed"),
                        "sample_changes": len(e.get("sample_changes", [])),
                    }
                )
            st.dataframe(pd.DataFrame(rows), width="stretch")

        st.markdown("**校验结果**")
        checks = report.get("validation", {}).get("checks", [])
        if checks:
            st.dataframe(pd.DataFrame(checks), width="stretch")

        st.markdown("**产物位置**")
        cleaned_path = report.get("cleaned_path", "")
        original_path = (
            str(Path(cleaned_path).with_name("original.parquet")) if cleaned_path else ""
        )
        st.code(
            f"原始数据: {original_path}\n"
            f"清洗结果: {cleaned_path}\n"
            f"diff: {report.get('diff_path', '')}",
            language="text",
        )
        with st.expander("原始 JSON（审计记录，不是可执行代码）"):
            st.json(report)
    else:
        st.info("完成清洗后生成报告。")

with tab_trace:
    st.dataframe(pd.DataFrame(run.get("trace", [])), width="stretch")
