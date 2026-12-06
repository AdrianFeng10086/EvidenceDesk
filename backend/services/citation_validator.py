"""Day 7: 程序化引用验证器。

严格区分“引用是否真实有效（原文存在、版本匹配、位置一致、未删除、在 Case 范围内）”
与“原文是否支持结论（支持性检查）”。

同时负责动态重验：当来源文档被删除、移出当前 Case 范围或所属空间不可用时，
立即将引用标为无效并作废旧的支持状态，绝不沿用历史支持结论。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import (
    Claim,
    Document,
    DocumentPage,
    DocumentVersion,
    EvidenceSpan,
    RetrievalScopeItem,
    Workspace,
)
from schemas.answer import CitationCheckItem, VerifiedClaimOut

_WS_RE = re.compile(r"\s+")

REASON_LABELS = {
    "VALID": "原文版本、片段 ID、摘录与位置校验通过",
    "SPAN_NOT_FOUND": "引用的证据片段 ID 不存在",
    "VERSION_MISMATCH": "引用了旧版本或非当前任务固定版本（版本错引）",
    "OUT_OF_CASE_SCOPE": "来源不在当前 Case 检索范围内",
    "SOURCE_DELETED": "来源文档已删除，引用失效",
    "WORKSPACE_DELETED": "所属资料空间已删除，引用失效",
    "WORKSPACE_UNAVAILABLE": "所属资料空间不存在或不可用，引用失效",
    "WORKSPACE_FORBIDDEN": "无权访问该来源所属资料空间",
    "EXCERPT_POSITION_MISMATCH": "摘录文本或字符位置/坐标与文档原文不一致",
    "QUOTE_MISMATCH": "模型提出的原文子串未在父级片段中找到",
}


def _normalize_ws(text: str) -> str:
    return _WS_RE.sub("", text or "").strip()


def _bboxes_are_valid(bboxes: Any) -> bool:
    if not bboxes:
        return True
    if not isinstance(bboxes, list):
        return False
    for box in bboxes:
        if not isinstance(box, dict):
            return False
        if {"x0", "y0", "x1", "y1"} <= set(box.keys()):
            try:
                x0, y0, x1, y1 = (
                    float(box["x0"]),
                    float(box["y0"]),
                    float(box["x1"]),
                    float(box["y1"]),
                )
            except (TypeError, ValueError):
                return False
            if x1 <= x0 or y1 <= y0:
                return False
        elif {"x", "y", "width", "height"} <= set(box.keys()):
            try:
                w, h = float(box["width"]), float(box["height"])
            except (TypeError, ValueError):
                return False
            if w <= 0 or h <= 0:
                return False
    return True


def load_case_scope_sets(
    db: Session, case_id: str
) -> Tuple[Set[str], Set[str]]:
    """返回当前 Case 固定引用的 (allowed_version_ids, allowed_document_ids)。"""
    rows = db.execute(
        select(RetrievalScopeItem.document_version_id, DocumentVersion.document_id)
        .outerjoin(
            DocumentVersion,
            DocumentVersion.id == RetrievalScopeItem.document_version_id,
        )
        .where(RetrievalScopeItem.case_id == case_id)
    ).all()
    version_ids = {r[0] for r in rows if r[0]}
    doc_ids = {r[1] for r in rows if r[1]}
    return version_ids, doc_ids


def validate_span_citation(
    db: Session,
    *,
    ref_id: str,
    span_id: str,
    case_id: str,
    principal_id: str,
    allowed_version_ids: Optional[Set[str]] = None,
    allowed_doc_ids: Optional[Set[str]] = None,
) -> Tuple[
    CitationCheckItem,
    Optional[Tuple[EvidenceSpan, DocumentVersion, Document, Workspace]],
]:
    """对单条 EvidenceSpan 引用执行完整程序校验：片段 ID、空间、删除状态、版本/范围、摘录与位置。"""
    if allowed_version_ids is None or allowed_doc_ids is None:
        allowed_version_ids, allowed_doc_ids = load_case_scope_sets(db, case_id)

    span = db.get(EvidenceSpan, span_id)
    if span is None:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=None,
                valid=False,
                reason_code="SPAN_NOT_FOUND",
                detail=REASON_LABELS["SPAN_NOT_FOUND"],
            ),
            None,
        )

    version = db.get(DocumentVersion, span.document_version_id)
    if version is None:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="VERSION_MISMATCH",
                detail="引用的文档版本不存在",
                document_version_id=span.document_version_id,
                page=span.page,
            ),
            None,
        )

    document = db.get(Document, version.document_id)
    workspace = db.get(Workspace, version.workspace_id)
    doc_name = (document.display_name if document else None) or version.file_name
    ws_name = workspace.name if workspace else None

    if workspace is None:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="WORKSPACE_UNAVAILABLE",
                detail=REASON_LABELS["WORKSPACE_UNAVAILABLE"],
                document_version_id=version.id,
                document_name=doc_name,
                page=span.page,
            ),
            None,
        )

    if workspace.owner_id != principal_id:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="WORKSPACE_FORBIDDEN",
                detail=REASON_LABELS["WORKSPACE_FORBIDDEN"],
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    if workspace.deleted_at is not None:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="WORKSPACE_DELETED",
                detail=REASON_LABELS["WORKSPACE_DELETED"],
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    if document is None or document.deleted_at is not None:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="SOURCE_DELETED",
                detail=REASON_LABELS["SOURCE_DELETED"],
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    # 校验文件版本与当前 Case 范围
    if version.id not in allowed_version_ids:
        if document.id in allowed_doc_ids:
            return (
                CitationCheckItem(
                    ref_id=ref_id,
                    resolved_span_id=span.id,
                    valid=False,
                    reason_code="VERSION_MISMATCH",
                    detail=(
                        f"引用了文档《{doc_name}》的 v{version.version}，但当前任务范围固定的是其他版本"
                    ),
                    document_version_id=version.id,
                    document_name=doc_name,
                    workspace_name=ws_name,
                    page=span.page,
                ),
                None,
            )
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="OUT_OF_CASE_SCOPE",
                detail=f"文档《{doc_name}》不在当前 Case 的固定检索范围内",
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    # 校验页码、摘录与字符位置/坐标
    page_row = db.scalar(
        select(DocumentPage).where(
            DocumentPage.document_version_id == version.id,
            DocumentPage.page_number == span.page,
        )
    )
    if page_row is None:
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="EXCERPT_POSITION_MISMATCH",
                detail=f"文档第 {span.page} 页解析记录不存在，无法校验位置",
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    page_text = page_row.text or ""
    if (
        span.char_start < 0
        or span.char_end <= span.char_start
        or span.char_end > len(page_text)
    ):
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="EXCERPT_POSITION_MISMATCH",
                detail=(
                    f"字符范围 [{span.char_start}, {span.char_end}] 超出第 {span.page} 页正文长度 {len(page_text)}"
                ),
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    sliced = page_text[span.char_start : span.char_end]
    if _normalize_ws(sliced) != _normalize_ws(span.text):
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="EXCERPT_POSITION_MISMATCH",
                detail="片段摘录与对应字符偏移处的文档原文不匹配",
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    if not _bboxes_are_valid(span.bboxes):
        return (
            CitationCheckItem(
                ref_id=ref_id,
                resolved_span_id=span.id,
                valid=False,
                reason_code="EXCERPT_POSITION_MISMATCH",
                detail="片段关联的文字框坐标非法",
                document_version_id=version.id,
                document_name=doc_name,
                workspace_name=ws_name,
                page=span.page,
            ),
            None,
        )

    return (
        CitationCheckItem(
            ref_id=ref_id,
            resolved_span_id=span.id,
            valid=True,
            reason_code="VALID",
            detail=REASON_LABELS["VALID"],
            document_version_id=version.id,
            document_name=doc_name,
            workspace_name=ws_name,
            page=span.page,
        ),
        (span, version, document, workspace),
    )


def revalidate_claim_citations(
    db: Session,
    *,
    claim: Claim,
    case_id: str,
    principal_id: str,
) -> bool:
    """按当前数据库状态重新校验 Claim 的所有引用。

    若原本有效的来源已被删除、移出当前 Case 范围或所属空间不可用：
    - 将对应引用标记为无效；
    - 作废旧的支持状态与旧的人工覆盖状态，绝不沿用失效结论。

    返回是否有状态变化。
    """
    allowed_version_ids, allowed_doc_ids = load_case_scope_sets(db, case_id)

    # 汇总该 Claim 曾经关联过的所有 span_id（包括当前有效与历史已失效）
    existing_checks: List[Dict[str, Any]] = list(claim.citation_checks or [])
    preserved_non_span_checks = [
        chk
        for chk in existing_checks
        if chk.get("reason_code") in {"SPAN_NOT_FOUND", "QUOTE_MISMATCH"}
    ]

    span_ids_to_check: List[str] = []
    seen: Set[str] = set()
    for sid in claim.evidence_span_ids or []:
        if sid not in seen:
            seen.add(sid)
            span_ids_to_check.append(sid)

    new_valid_ids: List[str] = []
    newly_invalid_reasons: List[str] = []
    new_invalid_ids: List[str] = list(claim.invalid_evidence_ids or [])
    new_checks: List[Dict[str, Any]] = list(preserved_non_span_checks)

    for sid in span_ids_to_check:
        check, _loaded = validate_span_citation(
            db,
            ref_id=sid,
            span_id=sid,
            case_id=case_id,
            principal_id=principal_id,
            allowed_version_ids=allowed_version_ids,
            allowed_doc_ids=allowed_doc_ids,
        )
        new_checks.append(check.model_dump())
        if check.valid:
            new_valid_ids.append(sid)
        else:
            if sid not in new_invalid_ids:
                new_invalid_ids.append(sid)
            newly_invalid_reasons.append(check.detail)

    if not newly_invalid_reasons:
        return False

    # 来源失效：更新引用列表，并强制作废旧的支持状态（不能沿用旧状态）
    claim.evidence_span_ids = new_valid_ids
    claim.invalid_evidence_ids = new_invalid_ids
    claim.citation_checks = new_checks
    reason_summary = "；".join(dict.fromkeys(newly_invalid_reasons))

    # 清除旧的人工覆盖，避免把基于已删除/越界来源的旧结论继续展示为有效
    claim.human_override_status = None
    claim.human_override_reason = None
    claim.human_override_by = None
    claim.human_override_at = None

    if not new_valid_ids:
        claim.validation_status = "invalid"
        claim.support_status = "unsupported"
        claim.support_reason = f"原引用来源已失效（{reason_summary}），不能沿用旧的支持状态。"
    else:
        claim.validation_status = "validated"
        claim.support_status = "needs_human_review"
        claim.support_reason = (
            f"部分原引用来源已失效（{reason_summary}），不能沿用旧的支持状态，请重新核对剩余来源。"
        )
    return True


def serialize_claim(claim: Claim) -> VerifiedClaimOut:
    """将数据库 Claim 序列化为前端/API 统一结构。"""
    effective_support = claim.human_override_status or claim.support_status
    checks = [
        CitationCheckItem.model_validate(item)
        for item in (claim.citation_checks or [])
    ]
    return VerifiedClaimOut(
        id=claim.id,
        text=claim.text,
        evidence_span_ids=list(claim.evidence_span_ids or []),
        invalid_evidence_ids=list(claim.invalid_evidence_ids or []),
        citation_checks=checks,
        confidence=claim.confidence,
        validation_status=claim.validation_status,  # type: ignore[arg-type]
        support_status=claim.support_status,  # type: ignore[arg-type]
        effective_support_status=effective_support,  # type: ignore[arg-type]
        support_reason=claim.support_reason,
        statement_type=claim.statement_type or "inferred",  # type: ignore[arg-type]
        omitted_conditions=list(claim.omitted_conditions or []),
        human_override_status=claim.human_override_status,  # type: ignore[arg-type]
        human_override_reason=claim.human_override_reason,
        human_override_by=claim.human_override_by,
        human_override_at=(
            claim.human_override_at.isoformat() + "Z"
            if claim.human_override_at
            else None
        ),
        stale=bool(claim.stale),
        stale_reason=claim.stale_reason,
        stale_at=(
            claim.stale_at.isoformat() + "Z" if claim.stale_at else None
        ),
        source_count=len(claim.evidence_span_ids or []),
        is_sample=False,
    )
