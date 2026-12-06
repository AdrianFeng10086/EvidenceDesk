"""Day 7: 结论引用重验与人工纠正支持状态接口。"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import get_db
from db.models import Case, Claim, Run, utcnow
from schemas.answer import ClaimSupportOverrideRequest, VerifiedClaimOut
from schemas.tools import RunTraceOut
from services.access import Principal, get_principal, require_case_access
from services.citation_validator import revalidate_claim_citations, serialize_claim
from services.errors import AppError, ForbiddenError, NotFoundError
from services.tool_workflow import serialize_run_trace

router = APIRouter()


def _load_owned_claim(
    db: Session, claim_id: str, principal: Principal
) -> tuple[Claim, Run, Case]:
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise NotFoundError("结论不存在", code="CLAIM_NOT_FOUND")
    run = db.get(Run, claim.run_id)
    if run is None:
        raise NotFoundError("执行记录不存在", code="RUN_NOT_FOUND")
    case = db.get(Case, run.case_id)
    if case is None:
        raise NotFoundError("事项不存在", code="CASE_NOT_FOUND")
    if case.owner_id != principal.id:
        raise ForbiddenError("无权访问该结论", code="CLAIM_FORBIDDEN")
    return claim, run, case


@router.get("/runs/{run_id}/claims", tags=["引用校验"])
def list_run_claims(
    run_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> Dict[str, Any]:
    """查询一次执行的全部结论，并按当前来源状态实时重验引用有效性。"""
    run = db.get(Run, run_id)
    if run is None:
        raise NotFoundError("执行记录不存在", code="RUN_NOT_FOUND")
    case = db.get(Case, run.case_id)
    if case is None or case.owner_id != principal.id:
        raise ForbiddenError("无权访问该执行记录", code="RUN_FORBIDDEN")

    claims = db.scalars(
        select(Claim).where(Claim.run_id == run.id).order_by(Claim.created_at, Claim.id)
    ).all()

    changed = False
    for claim in claims:
        if revalidate_claim_citations(
            db, claim=claim, case_id=case.id, principal_id=principal.id
        ):
            changed = True
    if changed:
        db.commit()

    return {
        "run_id": run.id,
        "case_id": case.id,
        "claims": [serialize_claim(c).model_dump() for c in claims],
    }


@router.get("/runs/{run_id}", response_model=RunTraceOut, tags=["执行追踪"])
def get_run_trace(
    run_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> RunTraceOut:
    """获取单次任务的完整可追溯事件记录（tool_events、用量、停止原因与核验后结论）。"""
    run = db.get(Run, run_id)
    if run is None:
        raise NotFoundError("执行记录不存在", code="RUN_NOT_FOUND")
    case = db.get(Case, run.case_id)
    if case is None or case.owner_id != principal.id:
        raise ForbiddenError("无权访问该执行记录", code="RUN_FORBIDDEN")
    return serialize_run_trace(db, run, principal_id=principal.id)


@router.get("/cases/{case_id}/runs", response_model=List[RunTraceOut], tags=["执行追踪"])
def list_case_runs(
    case_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> List[RunTraceOut]:
    """列出某决策事项下的历史执行与工具调用轨迹。"""
    case = require_case_access(db, case_id, principal)
    runs = db.scalars(
        select(Run).where(Run.case_id == case.id).order_by(Run.created_at.desc()).limit(30)
    ).all()
    return [serialize_run_trace(db, r, principal_id=principal.id) for r in runs]


@router.post(
    "/claims/{claim_id}/revalidate",
    response_model=VerifiedClaimOut,
    tags=["引用校验"],
)
def revalidate_claim(
    claim_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> VerifiedClaimOut:
    """重新校验单条结论的来源版本、删除状态、空间可用性与 Case 范围。"""
    claim, _run, case = _load_owned_claim(db, claim_id, principal)
    if revalidate_claim_citations(
        db, claim=claim, case_id=case.id, principal_id=principal.id
    ):
        db.commit()
        db.refresh(claim)
    return serialize_claim(claim)


@router.patch(
    "/claims/{claim_id}/support",
    response_model=VerifiedClaimOut,
    tags=["引用校验"],
)
def override_claim_support(
    claim_id: str,
    payload: ClaimSupportOverrideRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> VerifiedClaimOut:
    """人工纠正结论的支持状态，并保留可追溯的人工修改记录。"""
    claim, _run, case = _load_owned_claim(db, claim_id, principal)

    # 先按当前状态重验：若来源已删除/越界，绝不允许被人工标记为 supported / partially_supported
    revalidate_claim_citations(
        db, claim=claim, case_id=case.id, principal_id=principal.id
    )
    if (
        not (claim.evidence_span_ids or [])
        and payload.support_status in ("supported", "partially_supported")
    ):
        db.commit()
        raise AppError(
            "该结论没有有效引用（来源不存在、已删除、超出范围或空间不可用），不能修改为支持或部分支持。",
            code="INVALID_CITATION_OVERRIDE",
            status_code=400,
        )

    claim.human_override_status = payload.support_status
    claim.human_override_reason = (payload.reason or "").strip() or None
    claim.human_override_by = principal.id
    claim.human_override_at = utcnow()
    db.commit()
    db.refresh(claim)
    return serialize_claim(claim)
