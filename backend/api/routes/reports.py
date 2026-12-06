"""Day 10: 条款对照、范围内片段枚举与 HTML/JSON 核查报告快照接口。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import get_db
from db.models import EvidenceSpan, ReportSnapshot
from schemas.comparison_report import (
    ClauseCompareRequest,
    ClauseComparisonOut,
    ReportCreateRequest,
    ReportSnapshotOut,
    ReportSnapshotSummaryOut,
)
from services.access import Principal, get_principal, require_case_access
from services.cases import load_scope_entries
from services.clause_comparison import compare_case_clause_spans
from services.errors import ForbiddenError, NotFoundError
from services.report_exporter import (
    create_report_snapshot,
    load_report_snapshot,
    render_report_html,
    summarize_report_snapshot,
)

router = APIRouter()


@router.get("/cases/{case_id}/scope-spans", tags=["条款对照与报告"])
def list_case_scope_spans(
    case_id: str,
    limit: int = Query(120, ge=1, le=300),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> Dict[str, Any]:
    """列出当前 Case 固定范围内所有活跃文档的证据片段，供条款对照面板选择左右条款。"""
    case = require_case_access(db, case_id, principal)
    entries = load_scope_entries(db, case.id, principal_id=principal.id)
    active_by_ver = {
        e.version.id: e
        for e in entries
        if e.source_state == "active"
        and e.version is not None
        and e.version.parse_status == "success"
    }
    if not active_by_ver:
        return {"case_id": case.id, "spans": []}

    rows = db.scalars(
        select(EvidenceSpan)
        .where(EvidenceSpan.document_version_id.in_(list(active_by_ver.keys())))
        .order_by(
            EvidenceSpan.document_version_id,
            EvidenceSpan.page,
            EvidenceSpan.block_index,
        )
        .limit(limit)
    ).all()

    items: List[Dict[str, Any]] = []
    for sp in rows:
        entry = active_by_ver.get(sp.document_version_id)
        if entry is None or entry.version is None:
            continue
        doc_name = (
            (entry.document.display_name if entry.document else None)
            or entry.version.file_name
        )
        ws_name = entry.workspace.name if entry.workspace else entry.item.workspace_id
        items.append(
            {
                "id": sp.id,
                "document_version_id": entry.version.id,
                "document_id": entry.version.document_id,
                "document_name": doc_name,
                "file_name": entry.version.file_name,
                "file_version": entry.version.version,
                "workspace_id": entry.item.workspace_id,
                "workspace_name": ws_name,
                "page": sp.page,
                "kind": sp.kind,
                "text": sp.text,
            }
        )
    return {"case_id": case.id, "spans": items}


@router.post(
    "/cases/{case_id}/compare",
    response_model=ClauseComparisonOut,
    tags=["条款对照与报告"],
)
def compare_case_clauses(
    case_id: str,
    payload: ClauseCompareRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> ClauseComparisonOut:
    """针对同一事项比较两处条款，输出各自版本、适用对象、动作、前提与差异状态。"""
    case = require_case_access(db, case_id, principal)
    return compare_case_clause_spans(
        db,
        case_id=case.id,
        principal_id=principal.id,
        left_span_id=payload.left_span_id,
        right_span_id=payload.right_span_id,
        topic=payload.topic,
    )


@router.post(
    "/cases/{case_id}/reports",
    response_model=ReportSnapshotOut,
    status_code=201,
    tags=["条款对照与报告"],
)
def export_case_report_snapshot(
    case_id: str,
    payload: ReportCreateRequest = ReportCreateRequest(),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> ReportSnapshotOut:
    """生成并持久化自包含核查报告快照（冻结证据摘录、来源空间、导出时状态与待确认事项）。"""
    case = require_case_access(db, case_id, principal)
    return create_report_snapshot(
        db, case=case, principal=principal, payload=payload
    )


@router.get(
    "/cases/{case_id}/reports",
    response_model=List[ReportSnapshotSummaryOut],
    tags=["条款对照与报告"],
)
def list_case_report_snapshots(
    case_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> List[ReportSnapshotSummaryOut]:
    case = require_case_access(db, case_id, principal)
    rows = db.scalars(
        select(ReportSnapshot)
        .where(
            ReportSnapshot.case_id == case.id,
            ReportSnapshot.owner_id == principal.id,
        )
        .order_by(ReportSnapshot.created_at.desc())
        .limit(30)
    ).all()
    return [summarize_report_snapshot(r) for r in rows]


@router.get("/reports/{report_id}", tags=["条款对照与报告"])
def get_report_snapshot(
    report_id: str,
    format: Literal["json", "html"] = Query("json"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """按 JSON 或可打印自包含 HTML 读取已导出的报告快照；原文档删除后仍保留摘录并标注状态。"""
    report = db.get(ReportSnapshot, report_id)
    if report is None:
        raise NotFoundError("报告快照不存在", code="REPORT_NOT_FOUND")
    if report.owner_id != principal.id:
        raise ForbiddenError("无权访问该报告快照", code="REPORT_FORBIDDEN")

    snapshot = load_report_snapshot(db, report=report)
    if format == "html":
        return HTMLResponse(
            content=render_report_html(snapshot),
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'inline; filename="evidence-desk-{report.id}.html"'
            },
        )
    return JSONResponse(content=snapshot.model_dump())
