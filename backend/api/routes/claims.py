"""Day 7: 结论引用重验与人工纠正支持状态接口。"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import get_db
from db.models import Case, Claim, Run, utcnow
from schemas.answer import ClaimSupportOverrideRequest, VerifiedClaimOut
from services.access import Principal, get_principal
from services.citation_validator import revalidate_claim_citations, serialize_claim
from services.errors import AppError, ForbiddenError, NotFoundError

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
