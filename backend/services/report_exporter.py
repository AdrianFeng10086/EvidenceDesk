"""Day 10: 自包含 HTML/JSON 核查报告导出与持久化快照服务。

核心保证：
1. 导出时将结论、证据摘录（含文件名、来源空间、版本、页码、导出时来源状态）、用户事实、
   核对清单、待确认事项、条款对照与运行快照完整冻结到 ReportSnapshot.snapshot_json。
2. 导出后若原文档或资料空间被删除，读取/再次导出该报告仍完整保留已有摘录，同时动态标注
   `current_source_status` 与 `source_deleted_after_export=True`。
3. 脱离系统打开导出的 HTML/JSON 仍具备完整可核查信息；系统内跳转链接指向受访问控制的路由。
4. 清晰标注演示数据（is_demo_data / demo_notice），不将演示材料伪装为真实客户规则。
"""

from __future__ import annotations

import html
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import (
    Case,
    Claim,
    Document,
    DocumentVersion,
    EvidenceSpan,
    ReportSnapshot,
    Run,
    Workspace,
    new_id,
    utcnow,
)
from schemas.comparison_report import (
    ClauseComparisonOut,
    ReportCreateRequest,
    ReportEvidenceEntry,
    ReportSnapshotOut,
    ReportSnapshotSummaryOut,
)
from services.access import Principal
from services.cases import build_scope_snapshot, compute_scope_hash, load_scope_entries
from services.checklist_engine import get_checklist_state
from services.citation_validator import serialize_claim
from services.tool_workflow import serialize_run_trace

SOURCE_STATUS_LABELS = {
    "active": "有效",
    "document_deleted": "来源文档已删除（报告保留导出时摘录）",
    "workspace_deleted": "所属资料空间已删除（报告保留导出时摘录）",
    "unavailable": "来源不可用（报告保留导出时摘录）",
}

SUPPORT_STATUS_LABELS = {
    "supported": "支持",
    "partially_supported": "部分支持",
    "unsupported": "未找到支持",
    "needs_human_review": "待人工判断",
}

CHECK_STATUS_LABELS = {
    "met": "满足",
    "not_met": "不满足",
    "insufficient_info": "待补充事实",
    "needs_human": "待人工判断",
}


def _current_source_status(
    db: Session, *, document_id: str, workspace_id: str
) -> str:
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        return "unavailable"
    if ws.deleted_at is not None:
        return "workspace_deleted"
    doc = db.get(Document, document_id)
    if doc is None:
        return "unavailable"
    if doc.deleted_at is not None:
        return "document_deleted"
    return "active"


def _build_evidence_entry(
    span: EvidenceSpan,
    version: DocumentVersion,
    document: Document,
    workspace: Workspace,
) -> ReportEvidenceEntry:
    doc_name = document.display_name or version.file_name
    if workspace.deleted_at is not None:
        status_now = "workspace_deleted"
    elif document.deleted_at is not None:
        status_now = "document_deleted"
    else:
        status_now = "active"
    return ReportEvidenceEntry(
        span_id=span.id,
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        document_id=document.id,
        document_version_id=version.id,
        document_name=doc_name,
        file_name=version.file_name,
        file_version=version.version,
        page=span.page,
        text=span.text,
        source_status_at_export=status_now,
        current_source_status=status_now,
        source_deleted_after_export=False,
        in_system_link=f"/workspace/{workspace.id}?version={version.id}&page={span.page}&span={span.id}",
    )


def create_report_snapshot(
    db: Session,
    *,
    case: Case,
    principal: Principal,
    payload: ReportCreateRequest,
) -> ReportSnapshotOut:
    """采集当前事项的运行快照、结论、证据摘录、事实、核对项与对照记录，生成自包含报告快照。"""
    entries = load_scope_entries(db, case.id, principal_id=principal.id)
    scope_hash = compute_scope_hash(entries)
    scope_snapshot = build_scope_snapshot(case, entries, principal_id=principal.id)

    checklist = get_checklist_state(db, case=case, principal=principal)

    # 读取最新一次执行记录与核验后的结论
    latest_run = db.scalars(
        select(Run)
        .where(Run.case_id == case.id)
        .order_by(Run.created_at.desc())
        .limit(1)
    ).first()
    run_snapshot: Optional[Dict[str, Any]] = None
    claims_data: List[Dict[str, Any]] = []
    if latest_run is not None:
        trace = serialize_run_trace(db, latest_run, principal_id=principal.id)
        run_snapshot = trace.model_dump()
        claims_data = trace.claims
    else:
        # 若有挂在其他 run 的 claims 也兜底读取
        claim_rows = db.scalars(
            select(Claim)
            .join(Run, Run.id == Claim.run_id)
            .where(Run.case_id == case.id)
            .order_by(Claim.created_at.desc())
            .limit(30)
        ).all()
        claims_data = [serialize_claim(c).model_dump() for c in claim_rows]

    # 汇总所有引用到的 EvidenceSpan ID
    referenced_span_ids: List[str] = []
    seen_spans: set[str] = set()

    def _add_span(sid: str) -> None:
        if sid and sid not in seen_spans:
            seen_spans.add(sid)
            referenced_span_ids.append(sid)

    for c in claims_data:
        for sid in c.get("evidence_span_ids") or []:
            _add_span(sid)
    for item in checklist.check_items:
        for sid in item.evidence_span_ids:
            _add_span(sid)
    for cmp_item in payload.comparisons:
        _add_span(cmp_item.left.span_id)
        _add_span(cmp_item.right.span_id)

    evidences: List[ReportEvidenceEntry] = []
    if referenced_span_ids:
        rows = db.execute(
            select(EvidenceSpan, DocumentVersion, Document, Workspace)
            .join(DocumentVersion, DocumentVersion.id == EvidenceSpan.document_version_id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .join(Workspace, Workspace.id == DocumentVersion.workspace_id)
            .where(EvidenceSpan.id.in_(referenced_span_ids))
        ).all()
        by_id = {
            row[0].id: _build_evidence_entry(row[0], row[1], row[2], row[3])
            for row in rows
        }
        for sid in referenced_span_ids:
            if sid in by_id:
                evidences.append(by_id[sid])

    # 汇总待确认事项（缺失事实补问、待人工判断/未确认的核对项、待人工复核/部分支持的结论、冲突对照）
    pending_confirmations: List[Dict[str, Any]] = []
    for clar in checklist.clarifications:
        pending_confirmations.append(
            {
                "kind": "missing_fact",
                "title": f"待补充事实：{clar.label}",
                "detail": f"{clar.question}（{clar.reason}）",
            }
        )
    for item in checklist.check_items:
        if item.stale:
            pending_confirmations.append(
                {
                    "kind": "stale_check_item",
                    "title": f"核对项已过期：{item.requirement[:50]}",
                    "detail": "检索范围或来源发生变更，需要重新执行条件核对。",
                }
            )
        elif item.status in ("needs_human", "insufficient_info") or item.human_confirmed is not True:
            pending_confirmations.append(
                {
                    "kind": "check_item_confirm",
                    "title": f"待人工确认核对项：{item.requirement[:50]}",
                    "detail": item.evaluation_reason or f"当前状态：{item.status}",
                }
            )
    for c in claims_data:
        eff = c.get("effective_support_status") or c.get("support_status")
        if eff in ("needs_human_review", "partially_supported", "unsupported") or c.get("stale"):
            pending_confirmations.append(
                {
                    "kind": "claim_review",
                    "title": f"待人工复核结论：{str(c.get('text') or '')[:50]}",
                    "detail": c.get("support_reason") or f"支持性状态：{eff}",
                }
            )
    for cmp_item in payload.comparisons:
        if cmp_item.comparison_status in ("conflict_needs_review", "possible_supersession"):
            pending_confirmations.append(
                {
                    "kind": "clause_comparison",
                    "title": f"条款对照需确认（{cmp_item.status_label}）：{cmp_item.topic}",
                    "detail": cmp_item.rationale,
                }
            )

    # 自动识别演示材料并清晰标注
    auto_demo = any(
        "演示规则" in (ev.document_name or "") or "自建演示材料" in (ev.text or "")
        for ev in evidences
    ) or any("演示" in (it.get("document_name") or "") for it in scope_snapshot.get("items", []))
    is_demo = bool(payload.is_demo_data or auto_demo)
    demo_notice = payload.demo_notice or (
        "本报告包含自建演示数据，仅用于验证有据工作台功能，不代表任何真实机构的正式规定。"
        if is_demo
        else None
    )

    exported_at = utcnow().isoformat() + "Z"
    report_id = new_id("rpt")
    title = (payload.title or "").strip() or f"核查报告：{case.title}"

    snapshot_out = ReportSnapshotOut(
        id=report_id,
        case_id=case.id,
        owner_id=principal.id,
        title=title,
        is_demo_data=is_demo,
        demo_notice=demo_notice,
        scope_hash=scope_hash,
        exported_at=exported_at,
        case_meta={
            "id": case.id,
            "title": case.title,
            "description": case.description,
            "template_key": case.template_key,
            "owner_id": case.owner_id,
        },
        scope_snapshot=scope_snapshot,
        run_snapshot=run_snapshot,
        claims=claims_data,
        evidences=evidences,
        facts=[f.model_dump() for f in checklist.facts],
        check_items=[i.model_dump() for i in checklist.check_items],
        pending_confirmations=pending_confirmations,
        comparisons=list(payload.comparisons),
    )

    row = ReportSnapshot(
        id=report_id,
        case_id=case.id,
        owner_id=principal.id,
        title=title,
        is_demo_data=is_demo,
        scope_hash=scope_hash,
        snapshot_json=snapshot_out.model_dump(),
    )
    db.add(row)
    db.commit()
    return snapshot_out


def load_report_snapshot(
    db: Session, *, report: ReportSnapshot
) -> ReportSnapshotOut:
    """加载已保存的报告快照：永远保留冻结摘录，同时动态刷新每条证据当前的系统来源状态。"""
    snap = ReportSnapshotOut.model_validate(report.snapshot_json)
    refreshed_evidences: List[ReportEvidenceEntry] = []
    for ev in snap.evidences:
        curr_status = _current_source_status(
            db, document_id=ev.document_id, workspace_id=ev.workspace_id
        )
        deleted_after = (
            ev.source_status_at_export == "active" and curr_status != "active"
        )
        refreshed_evidences.append(
            ev.model_copy(
                update={
                    "current_source_status": curr_status,
                    "source_deleted_after_export": deleted_after,
                }
            )
        )
    return snap.model_copy(update={"evidences": refreshed_evidences})


def summarize_report_snapshot(report: ReportSnapshot) -> ReportSnapshotSummaryOut:
    data = report.snapshot_json or {}
    return ReportSnapshotSummaryOut(
        id=report.id,
        case_id=report.case_id,
        title=report.title,
        is_demo_data=bool(report.is_demo_data),
        scope_hash=report.scope_hash,
        created_at=report.created_at.isoformat() + "Z",
        claims_count=len(data.get("claims") or []),
        evidence_count=len(data.get("evidences") or []),
        check_items_count=len(data.get("check_items") or []),
        pending_count=len(data.get("pending_confirmations") or []),
        comparisons_count=len(data.get("comparisons") or []),
    )


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def render_report_html(snapshot: ReportSnapshotOut) -> str:
    """渲染脱离系统仍完整可读、支持浏览器直接打印的自包含 HTML5 报告。"""
    demo_banner = (
        f'<div class="banner demo"><strong>演示数据提示：</strong>{_e(snapshot.demo_notice)}</div>'
        if snapshot.is_demo_data and snapshot.demo_notice
        else ""
    )

    claims_html = "".join(
        f"""
        <div class="card">
          <div class="meta">
            <span class="badge">{_e(SUPPORT_STATUS_LABELS.get(c.get('effective_support_status') or c.get('support_status') or '', c.get('support_status') or '待核验'))}</span>
            <span class="badge subtle">{'原文直接陈述' if c.get('statement_type') == 'direct' else '模型推断'}</span>
            <span class="badge subtle">{len(c.get('evidence_span_ids') or [])} 处证据</span>
            {'<span class="badge warn">已过期</span>' if c.get('stale') else ''}
          </div>
          <p class="claim-text">{_e(c.get('text'))}</p>
          {f'<p class="sub">核验理由：{_e(c.get("support_reason"))}</p>' if c.get("support_reason") else ''}
        </div>
        """
        for c in snapshot.claims
    ) or '<p class="empty">暂无已记录的问答结论。</p>'

    evidences_html = "".join(
        f"""
        <div class="card {'deleted-card' if ev.current_source_status != 'active' else ''}">
          <div class="meta">
            <span class="badge ws">来源空间：{_e(ev.workspace_name)}</span>
            <span class="badge">{_e(ev.document_name)} · v{_e(ev.file_version)}</span>
            <span class="badge subtle">第 {_e(ev.page)} 页</span>
            <span class="badge subtle">导出时状态：{_e(SOURCE_STATUS_LABELS.get(ev.source_status_at_export, ev.source_status_at_export))}</span>
            <span class="badge {'warn' if ev.current_source_status != 'active' else 'ok'}">当前状态：{_e(SOURCE_STATUS_LABELS.get(ev.current_source_status, ev.current_source_status))}</span>
          </div>
          <blockquote>{_e(ev.text)}</blockquote>
          <div class="sub">
            文件名：{_e(ev.file_name)} ｜ 片段 ID：<code>{_e(ev.span_id)}</code> ｜ 系统内链接（受访问控制）：<code>{_e(ev.in_system_link)}</code>
          </div>
        </div>
        """
        for ev in snapshot.evidences
    ) or '<p class="empty">暂无关联证据摘录。</p>'

    facts_rows = "".join(
        f"<tr><td>{_e(f.get('label') or f.get('key'))}</td><td>{_e(f.get('value'))}{_e(f.get('unit') or '')}</td><td>{_e(f.get('source'))}</td><td>{'已确认' if f.get('confirmed') else '未确认'}</td></tr>"
        for f in snapshot.facts
    )
    facts_html = (
        f"<table><thead><tr><th>事实项</th><th>填写值</th><th>来源</th><th>状态</th></tr></thead><tbody>{facts_rows}</tbody></table>"
        if facts_rows
        else '<p class="empty">暂无用户事实记录。</p>'
    )

    check_rows = "".join(
        f"""
        <tr>
          <td>{_e(it.get('requirement'))}{f'<div class="sub">前提：{_e(it.get("premise"))}</div>' if it.get('premise') else ''}</td>
          <td>{_e('已过期' if it.get('stale') else CHECK_STATUS_LABELS.get(it.get('status') or '', it.get('status')))}</td>
          <td>{_e(it.get('evaluation_reason') or '')}</td>
          <td>{'已确认' + (f'（{_e(it.get("confirmation_note"))}）' if it.get('confirmation_note') else '') if it.get('human_confirmed') else '待确认'}</td>
        </tr>
        """
        for it in snapshot.check_items
    )
    checklist_html = (
        f"<table><thead><tr><th>核对要求与前提</th><th>状态</th><th>核对依据</th><th>人工确认</th></tr></thead><tbody>{check_rows}</tbody></table>"
        if check_rows
        else '<p class="empty">暂无条件核对清单项。</p>'
    )

    pending_html = "".join(
        f"<li><strong>{_e(p.get('title'))}</strong>：{_e(p.get('detail'))}</li>"
        for p in snapshot.pending_confirmations
    )
    pending_section = (
        f"<ul>{pending_html}</ul>"
        if pending_html
        else '<p class="empty">暂无待确认事项。</p>'
    )

    comparisons_html = "".join(
        f"""
        <div class="card">
          <div class="meta">
            <span class="badge {'warn' if cmp_i.comparison_status in ('conflict_needs_review', 'possible_supersession') else 'ws'}">{_e(cmp_i.status_label)}</span>
            <strong>{_e(cmp_i.topic)}</strong>
          </div>
          <p class="sub">{_e(cmp_i.rationale)}</p>
          <div class="grid2">
            <div class="subcard">
              <div><strong>来源 A：</strong>{_e(cmp_i.left.workspace_name)} / {_e(cmp_i.left.document_name)} v{_e(cmp_i.left.file_version)} · 第 {_e(cmp_i.left.page)} 页</div>
              <div class="sub">适用对象：{_e(cmp_i.left.subject)} ｜ 动作：{_e(cmp_i.left.action)} ｜ 前提：{_e(cmp_i.left.premise or '无')}</div>
              <blockquote>{_e(cmp_i.left.text)}</blockquote>
            </div>
            <div class="subcard">
              <div><strong>来源 B：</strong>{_e(cmp_i.right.workspace_name)} / {_e(cmp_i.right.document_name)} v{_e(cmp_i.right.file_version)} · 第 {_e(cmp_i.right.page)} 页</div>
              <div class="sub">适用对象：{_e(cmp_i.right.subject)} ｜ 动作：{_e(cmp_i.right.action)} ｜ 前提：{_e(cmp_i.right.premise or '无')}</div>
              <blockquote>{_e(cmp_i.right.text)}</blockquote>
            </div>
          </div>
        </div>
        """
        for cmp_i in snapshot.comparisons
    ) or '<p class="empty">暂无条款对照记录。</p>'

    run_info = ""
    if snapshot.run_snapshot:
        rs = snapshot.run_snapshot
        run_info = (
            f"最近运行 ID：<code>{_e(rs.get('id'))}</code> ｜ 状态：{_e(rs.get('status'))} "
            f"（{_e(rs.get('stop_reason') or '')}） ｜ 步骤：{_e(rs.get('steps_used'))} ｜ "
            f"工具调用：{_e(rs.get('tool_calls_count'))} ｜ Tokens：{_e(rs.get('tokens_used'))}"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{_e(snapshot.title)} - 有据 EvidenceDesk 核查报告</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #0f172a; background: #f8fafc; margin: 0; padding: 24px; line-height: 1.6; }}
    .container {{ max-width: 960px; margin: 0 auto; background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 28px 32px; }}
    .toolbar {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }}
    .print-btn {{ background: #0284c7; color: #fff; border: none; border-radius: 8px; padding: 8px 14px; font-size: 13px; cursor: pointer; }}
    h1 {{ font-size: 22px; margin: 0 0 8px; }}
    h2 {{ font-size: 16px; margin: 24px 0 10px; padding-bottom: 6px; border-bottom: 1px solid #e2e8f0; }}
    .meta-bar {{ font-size: 12px; color: #475569; margin-bottom: 14px; }}
    .banner.demo {{ background: #fffbeb; border: 1px solid #fcd34d; color: #92400e; padding: 10px 14px; border-radius: 8px; font-size: 13px; margin-bottom: 16px; }}
    .card {{ border: 1px solid #e2e8f0; border-radius: 10px; padding: 12px 14px; margin-bottom: 10px; page-break-inside: avoid; }}
    .deleted-card {{ border-color: #fdba74; background: #fff7ed; }}
    .subcard {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; background: #f8fafc; }}
    .grid2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 8px; }}
    .meta {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 6px; font-size: 12px; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; border: 1px solid #cbd5e1; background: #f1f5f9; color: #334155; }}
    .badge.ws {{ border-color: #bae6fd; background: #f0f9ff; color: #0369a1; }}
    .badge.ok {{ border-color: #a7f3d0; background: #ecfdf5; color: #047857; }}
    .badge.warn {{ border-color: #fcd34d; background: #fffbeb; color: #b45309; }}
    .badge.subtle {{ background: #fff; color: #64748b; }}
    blockquote {{ margin: 6px 0; padding: 6px 10px; border-left: 3px solid #38bdf8; background: #f8fafc; font-size: 13px; white-space: pre-wrap; }}
    .claim-text {{ margin: 4px 0; font-size: 14px; font-weight: 500; }}
    .sub {{ font-size: 12px; color: #64748b; margin-top: 4px; }}
    .empty {{ font-size: 13px; color: #94a3b8; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ border: 1px solid #e2e8f0; padding: 8px 10px; text-align: left; vertical-align: top; }}
    th {{ background: #f8fafc; font-weight: 600; }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; background: #f1f5f9; padding: 1px 4px; border-radius: 4px; }}
    @media print {{
      body {{ background: #fff; padding: 0; }}
      .container {{ border: none; padding: 0; max-width: none; }}
      .no-print {{ display: none !important; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <div class="toolbar">
      <div>
        <h1>{_e(snapshot.title)}</h1>
        <div class="meta-bar">
          报告快照：<code>{_e(snapshot.id)}</code> ｜ 事项：{_e(snapshot.case_meta.get('title'))} ｜
          范围指纹：<code>{_e((snapshot.scope_hash or '')[:12])}</code> ｜ 导出时间：{_e(snapshot.exported_at)}
        </div>
        {f'<div class="meta-bar">{run_info}</div>' if run_info else ''}
      </div>
      <button class="print-btn no-print" onclick="window.print()">打印 / 另存为 PDF</button>
    </div>

    {demo_banner}

    <h2>一、结构化结论与支持性核验（{len(snapshot.claims)} 条）</h2>
    {claims_html}

    <h2>二、证据摘录与来源状态（{len(snapshot.evidences)} 处）</h2>
    {evidences_html}

    <h2>三、用户事实与来源（{len(snapshot.facts)} 项）</h2>
    {facts_html}

    <h2>四、条件核对清单与人工确认（{len(snapshot.check_items)} 项）</h2>
    {checklist_html}

    <h2>五、待确认事项（{len(snapshot.pending_confirmations)} 项）</h2>
    {pending_section}

    <h2>六、条款对照与差异标注（{len(snapshot.comparisons)} 组）</h2>
    {comparisons_html}
  </div>
</body>
</html>
"""
