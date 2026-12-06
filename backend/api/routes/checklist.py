"""Day 8: 案例模板、用户事实表单、针对性补问与条件核对清单接口。"""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import get_db
from db.models import CheckItem, Fact, new_id, utcnow
from schemas.checklist import (
    CaseTemplateOut,
    CheckItemConfirmIn,
    CheckItemOut,
    ChecklistEvaluateIn,
    ChecklistStateOut,
    FactBatchUpsertIn,
)
from services.access import Principal, get_principal, require_case_access
from services.checklist_engine import (
    FACT_METADATA,
    _load_span_payloads,
    check_item_out,
    evaluate_case_checklist,
    get_checklist_state,
    handle_fact_mutation,
    list_case_templates,
)
from services.citation_validator import load_case_scope_sets, validate_span_citation
from services.errors import AppError, NotFoundError

router = APIRouter()


@router.get(
    "/case-templates",
    response_model=List[CaseTemplateOut],
    tags=["条件核对与事实"],
)
def get_case_templates() -> List[CaseTemplateOut]:
    """获取领域案例模板（项目申报 / 费用报销 / 服务保修 / 通用），底层统一使用同一 CheckItem 模型。"""
    return list_case_templates()


@router.get(
    "/cases/{case_id}/checklist",
    response_model=ChecklistStateOut,
    tags=["条件核对与事实"],
)
def read_case_checklist(
    case_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> ChecklistStateOut:
    case = require_case_access(db, case_id, principal)
    return get_checklist_state(db, case=case, principal=principal)


@router.post(
    "/cases/{case_id}/checklist/evaluate",
    response_model=ChecklistStateOut,
    tags=["条件核对与事实"],
)
async def run_case_checklist_evaluation(
    case_id: str,
    payload: ChecklistEvaluateIn = ChecklistEvaluateIn(),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> ChecklistStateOut:
    """从当前 Case 固定检索范围重新提取带前提要求并对照用户事实执行核对。"""
    case = require_case_access(db, case_id, principal)
    return await evaluate_case_checklist(
        db, case=case, principal=principal, use_llm=payload.use_llm
    )


@router.post(
    "/cases/{case_id}/facts",
    response_model=ChecklistStateOut,
    tags=["条件核对与事实"],
)
def upsert_case_facts(
    case_id: str,
    payload: FactBatchUpsertIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> ChecklistStateOut:
    """录入、修改或澄清用户事实；旧结论自动失效，并根据 auto_recheck 触发重新核对。"""
    case = require_case_access(db, case_id, principal)
    allowed_version_ids, allowed_doc_ids = load_case_scope_sets(db, case.id)

    changed_keys: List[str] = []
    now = utcnow()
    for item in payload.facts:
        key = item.key.strip()
        val = item.value.strip()
        if not key or not val:
            continue

        if item.evidence_span_id:
            chk, _ = validate_span_citation(
                db,
                ref_id=item.evidence_span_id,
                span_id=item.evidence_span_id,
                case_id=case.id,
                principal_id=principal.id,
                allowed_version_ids=allowed_version_ids,
                allowed_doc_ids=allowed_doc_ids,
            )
            if not chk.valid:
                raise AppError(
                    f"事实关联的证据片段无效：{chk.detail}",
                    code="INVALID_FACT_EVIDENCE",
                    status_code=400,
                )

        existing = db.scalars(
            select(Fact).where(Fact.case_id == case.id, Fact.key == key)
        ).first()
        default_label = FACT_METADATA.get(key, {}).get("label")
        label = (item.label or "").strip() or default_label or key
        unit = (item.unit or "").strip() or FACT_METADATA.get(key, {}).get("unit")

        if existing is None:
            db.add(
                Fact(
                    id=new_id("fact"),
                    case_id=case.id,
                    key=key,
                    label=label,
                    value=val,
                    unit=unit,
                    source=item.source,
                    evidence_span_id=item.evidence_span_id,
                    confirmed=item.confirmed,
                )
            )
            changed_keys.append(key)
        else:
            if (
                existing.value != val
                or existing.source != item.source
                or existing.confirmed != item.confirmed
                or existing.unit != unit
            ):
                existing.value = val
                existing.label = label
                existing.unit = unit
                existing.source = item.source
                existing.evidence_span_id = item.evidence_span_id
                existing.confirmed = item.confirmed
                existing.updated_at = now
                changed_keys.append(key)

    db.flush()
    if changed_keys:
        handle_fact_mutation(
            db,
            case=case,
            changed_keys=changed_keys,
            auto_recheck=payload.auto_recheck,
        )
        case.updated_at = now
    db.commit()
    return get_checklist_state(db, case=case, principal=principal)


@router.delete(
    "/cases/{case_id}/facts/{fact_id}",
    response_model=ChecklistStateOut,
    tags=["条件核对与事实"],
)
def delete_case_fact(
    case_id: str,
    fact_id: str,
    auto_recheck: bool = Query(True),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> ChecklistStateOut:
    """删除单条用户事实，作废关联旧结论并重新核对（缺少必需事实时回到待补充状态）。"""
    case = require_case_access(db, case_id, principal)
    fact = db.scalars(
        select(Fact).where(Fact.id == fact_id, Fact.case_id == case.id)
    ).first()
    if fact is None:
        raise NotFoundError("事实不存在", code="FACT_NOT_FOUND")
    deleted_key = fact.key
    db.delete(fact)
    db.flush()

    handle_fact_mutation(
        db,
        case=case,
        changed_keys=[deleted_key],
        auto_recheck=auto_recheck,
    )
    case.updated_at = utcnow()
    db.commit()
    return get_checklist_state(db, case=case, principal=principal)


@router.patch(
    "/cases/{case_id}/checklist/{item_id}",
    response_model=CheckItemOut,
    tags=["条件核对与事实"],
)
def confirm_or_update_check_item(
    case_id: str,
    item_id: str,
    payload: CheckItemConfirmIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> CheckItemOut:
    """人工确认核对项状态并写入确认人、时间与备注；已过期的清单项必须先重新执行核对。"""
    case = require_case_access(db, case_id, principal)
    # 先同步检查是否已因范围变更或来源删除过期
    get_checklist_state(db, case=case, principal=principal)

    item = db.scalars(
        select(CheckItem).where(CheckItem.id == item_id, CheckItem.case_id == case.id)
    ).first()
    if item is None:
        raise NotFoundError("核对项不存在", code="CHECK_ITEM_NOT_FOUND")

    if item.stale:
        raise AppError(
            "该核对项因检索范围或依赖变更已过期，请先重新执行条件核对。",
            code="STALE_CHECK_ITEM",
            status_code=400,
        )

    if payload.status is not None:
        item.status = payload.status
    item.human_confirmed = payload.human_confirmed
    item.confirmation_note = (payload.confirmation_note or "").strip() or None
    item.confirmed_by = principal.id if payload.human_confirmed else None
    item.confirmed_at = utcnow() if payload.human_confirmed else None
    item.updated_at = utcnow()
    db.commit()
    db.refresh(item)

    spans_by_id = _load_span_payloads(db, item.evidence_span_ids or [])
    return check_item_out(item, spans_by_id)
