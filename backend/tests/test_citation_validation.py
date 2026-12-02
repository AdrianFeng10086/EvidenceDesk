"""Day 7 验收测试：程序引用校验、支持性检查、人工纠正与 8 类失败样例覆盖。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from core.database import SessionLocal
from db.models import Claim, DocumentPage, EvidenceSpan, Workspace, utcnow
from schemas.answer import AnswerWithEvidenceOutput, ClaimSchema
from services.citation_validator import revalidate_claim_citations, validate_span_citation
from services.grounded_answer import verify_and_persist_claims
from services.support_checker import check_claim_support_deterministic
from tests.conftest import DEMO_WORKSPACE_ID
from tests.test_grounded_answer import _create_case, upload_and_wait


def _first_span_id(version_id: str) -> str:
    with SessionLocal() as db:
        span = db.scalars(
            select(EvidenceSpan)
            .where(EvidenceSpan.document_version_id == version_id)
            .order_by(EvidenceSpan.page, EvidenceSpan.block_index)
        ).first()
        assert span is not None
        return span.id


def test_day7_failure_dataset_covers_all_required_scenarios():
    dataset_path = (
        Path(__file__).resolve().parents[2]
        / "data"
        / "eval"
        / "day7-citation-failure-cases.json"
    )
    assert dataset_path.exists()
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    assert data["labeling_policy"] == "human_verified_ground_truth"

    categories = {item["category"] for item in data["cases"]}
    required = {
        "nonexistent_span",
        "stale_version_mismatch",
        "excerpt_exists_not_supporting",
        "omitted_exception_condition",
        "partially_supported",
        "multi_span_combination",
        "source_deleted",
        "out_of_case_scope",
    }
    assert required <= categories

    # 用确定性支持性核查器验证数据集中“原文存在”的 4 类语义场景与人工标签一致
    for item in data["cases"]:
        label = item["human_label"]
        assert label["reviewer"]
        assert label["review_note"]
        if label["expected_citation_valid"]:
            result = check_claim_support_deterministic(
                item["claim_text"], item["evidence_texts"]
            )
            assert result.support_status == label["expected_support_status"], item["id"]
            assert result.support_reason


def test_validator_catches_nonexistent_stale_version_out_of_scope_and_position_mismatch(
    client,
):
    """覆盖：不存在的片段、旧版本错引、来源不在当前 Case 范围、摘录/位置不一致。"""
    # 同一文件上传 v1 和 v2
    v1 = upload_and_wait(
        client,
        "差旅制度.txt",
        "一线城市住宿标准为每人每天不超过 500 元。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    v2 = upload_and_wait(
        client,
        "差旅制度.txt",
        "一线城市住宿标准为每人每天不超过 600 元。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    # 另一份不在当前 Case 范围内的文档
    v_other = upload_and_wait(
        client,
        "无关制度.txt",
        "设备延保服务需单独支付年费。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )

    # Case 仅固定引用 v2
    case = _create_case(
        client,
        "差旅新版核查",
        [{"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v2["id"]}],
    )

    span_v1 = _first_span_id(v1["id"])
    span_v2 = _first_span_id(v2["id"])
    span_other = _first_span_id(v_other["id"])

    with SessionLocal() as db:
        # 1. 不存在的片段
        chk_missing, _ = validate_span_citation(
            db,
            ref_id="span_does_not_exist",
            span_id="span_does_not_exist",
            case_id=case["id"],
            principal_id="demo_user",
        )
        assert chk_missing.valid is False
        assert chk_missing.reason_code == "SPAN_NOT_FOUND"

        # 2. 旧版本错引（同文档 v1，但 Case 固定的是 v2）
        chk_old, _ = validate_span_citation(
            db,
            ref_id=span_v1,
            span_id=span_v1,
            case_id=case["id"],
            principal_id="demo_user",
        )
        assert chk_old.valid is False
        assert chk_old.reason_code == "VERSION_MISMATCH"

        # 3. 来源不在当前 Case 范围
        chk_scope, _ = validate_span_citation(
            db,
            ref_id=span_other,
            span_id=span_other,
            case_id=case["id"],
            principal_id="demo_user",
        )
        assert chk_scope.valid is False
        assert chk_scope.reason_code == "OUT_OF_CASE_SCOPE"

        # 4. 合法 v2 片段校验通过
        chk_ok, _ = validate_span_citation(
            db,
            ref_id=span_v2,
            span_id=span_v2,
            case_id=case["id"],
            principal_id="demo_user",
        )
        assert chk_ok.valid is True
        assert chk_ok.reason_code == "VALID"

        # 5. 篡改页面文本制造摘录与位置不一致 -> EXCERPT_POSITION_MISMATCH
        page = db.scalars(
            select(DocumentPage).where(DocumentPage.document_version_id == v2["id"])
        ).first()
        assert page is not None
        page.text = "完全被替换掉的页面文本内容，与原摘录不一致。"
        db.flush()

        chk_pos, _ = validate_span_citation(
            db,
            ref_id=span_v2,
            span_id=span_v2,
            case_id=case["id"],
            principal_id="demo_user",
        )
        assert chk_pos.valid is False
        assert chk_pos.reason_code == "EXCERPT_POSITION_MISMATCH"
        db.rollback()


def test_support_check_separates_excerpt_existence_from_reliability(client):
    """覆盖：原文存在但不支持结论、忽略例外条件、部分支持、多段证据组合。"""
    v1 = upload_and_wait(
        client,
        "综合规则.txt",
        (
            "主机整机质保期为自签收之日起 24 个月。\n\n"
            "员工因公差旅住宿费可按标准报销，但私自绕道及无合规发票的费用除外。\n\n"
            "重点项目申请人须为副教授及以上职称。\n"
        ),
        workspace_id=DEMO_WORKSPACE_ID,
    )
    v2 = upload_and_wait(
        client,
        "配套规定.txt",
        "重点项目立项后需由依托单位按 1:1 比例提供配套经费支持。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    case = _create_case(
        client,
        "支持性核验测试",
        [
            {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]},
            {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v2["id"]},
        ],
    )

    with SessionLocal() as db:
        spans_v1 = db.scalars(
            select(EvidenceSpan)
            .where(EvidenceSpan.document_version_id == v1["id"])
            .order_by(EvidenceSpan.block_index)
        ).all()
        spans_v2 = db.scalars(
            select(EvidenceSpan)
            .where(EvidenceSpan.document_version_id == v2["id"])
            .order_by(EvidenceSpan.block_index)
        ).all()
        span_warranty = next(s for s in spans_v1 if "24 个月" in s.text)
        span_exception = next(s for s in spans_v1 if "除外" in s.text)
        span_title = next(s for s in spans_v1 if "副教授" in s.text)
        span_fund = next(s for s in spans_v2 if "1:1" in s.text)

        raw = AnswerWithEvidenceOutput(
            claims=[
                # 1. 原文存在但不支持结论（24个月 vs 36个月）
                ClaimSchema(
                    text="主机整机质保期为 36 个月。",
                    evidence_span_ids=[span_warranty.id],
                ),
                # 2. 忽略例外条件（“但私自绕道及无合规发票的费用除外”）
                ClaimSchema(
                    text="员工因公差旅住宿费均可按标准报销。",
                    evidence_span_ids=[span_exception.id],
                ),
                # 3. 部分支持（多出了未在原文中出现的条件）
                ClaimSchema(
                    text="重点项目申请人须为副教授及以上职称，并须具备海外博士后经历和两项国家专利。",
                    evidence_span_ids=[span_title.id],
                ),
                # 4. 多段证据组合支持（推断）
                ClaimSchema(
                    text="重点项目既要求申请人具备副教授及以上职称，也要求依托单位按 1:1 比例提供配套经费。",
                    evidence_span_ids=[span_title.id, span_fund.id],
                ),
            ],
            has_insufficient_evidence=False,
        )

        verified = asyncio.run(
            verify_and_persist_claims(
                db,
                run_id=None,
                case_id=case["id"],
                principal_id="demo_user",
                query="核对各项规则",
                raw_output=raw,
                retrieval={"results": [], "sentence_map": {}},
                use_llm_support_check=False,
            )
        )

    c_contradict, c_exception, c_partial, c_multi = verified["claims"]

    # 原文存在（validation_status == validated），但支持性为 unsupported（不能自动显示为结论可靠）
    assert c_contradict["validation_status"] == "validated"
    assert c_contradict["support_status"] == "unsupported"

    # 忽略例外条件 -> partially_supported 且列出被忽略条件
    assert c_exception["validation_status"] == "validated"
    assert c_exception["support_status"] == "partially_supported"
    assert len(c_exception["omitted_conditions"]) >= 1

    # 部分支持
    assert c_partial["validation_status"] == "validated"
    assert c_partial["support_status"] == "partially_supported"

    # 多段证据组合 -> supported 且标记为模型推断（inferred）
    assert c_multi["validation_status"] == "validated"
    assert c_multi["support_status"] == "supported"
    assert c_multi["statement_type"] == "inferred"
    assert c_multi["source_count"] == 2


def test_deleted_source_and_removed_scope_invalidate_old_support_and_human_override(
    client,
):
    """覆盖：人工纠正入口、来源已删除、移出 Case 范围与空间不可用后不能沿用旧的支持状态。"""
    v1 = upload_and_wait(
        client,
        "截止日期.txt",
        "项目申报截止时间为 2026 年 12 月 31 日。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    case = _create_case(
        client,
        "截止时间核查",
        [{"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]}],
    )
    span_id = _first_span_id(v1["id"])

    with SessionLocal() as db:
        verified = asyncio.run(
            verify_and_persist_claims(
                db,
                run_id=None,
                case_id=case["id"],
                principal_id="demo_user",
                query="截止时间",
                raw_output=AnswerWithEvidenceOutput(
                    claims=[
                        ClaimSchema(
                            text="项目申报截止时间为 2026 年 12 月 31 日。",
                            evidence_span_ids=[span_id],
                            statement_type="direct",
                        )
                    ]
                ),
                retrieval={"results": [], "sentence_map": {}},
                use_llm_support_check=False,
            )
        )

    run_id = verified["run_id"]
    claim_id = verified["claims"][0]["id"]
    assert verified["claims"][0]["support_status"] == "supported"
    assert verified["claims"][0]["statement_type"] == "direct"

    # 1. 人工纠正支持状态（支持 -> 待人工判断）
    patch_resp = client.patch(
        f"/api/claims/{claim_id}/support",
        json={"support_status": "needs_human_review", "reason": "需确认是否有延期补充通知"},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    patched = patch_resp.json()
    assert patched["human_override_status"] == "needs_human_review"
    assert patched["effective_support_status"] == "needs_human_review"
    assert patched["human_override_reason"] == "需确认是否有延期补充通知"

    # 2. 软删除来源文档 -> 重验后引用失效，不能沿用旧的支持状态或旧的人工覆盖
    del_resp = client.delete(
        f"/api/workspaces/{DEMO_WORKSPACE_ID}/documents/{v1['document_id']}"
    )
    assert del_resp.status_code == 200, del_resp.text

    list_resp = client.get(f"/api/runs/{run_id}/claims")
    assert list_resp.status_code == 200, list_resp.text
    refreshed = list_resp.json()["claims"][0]
    assert refreshed["validation_status"] == "invalid"
    assert refreshed["support_status"] == "unsupported"
    assert refreshed["effective_support_status"] == "unsupported"
    assert refreshed["human_override_status"] is None
    assert refreshed["evidence_span_ids"] == []
    assert any(c["reason_code"] == "SOURCE_DELETED" for c in refreshed["citation_checks"])

    # 3. 无有效引用时，不允许人工强行改成 supported
    bad_override = client.patch(
        f"/api/claims/{claim_id}/support",
        json={"support_status": "supported"},
    )
    assert bad_override.status_code == 400
    assert bad_override.json()["error"]["code"] == "INVALID_CITATION_OVERRIDE"


def test_workspace_deleted_invalidates_claim_citations(client):
    """覆盖：所属资料空间不可用/已删除时标为无效引用并作废旧支持状态。"""
    ws2 = client.post("/api/workspaces", json={"name": "临时空间"}).json()
    v1 = upload_and_wait(
        client,
        "条款.txt",
        "合同有效期为 12 个月。\n",
        workspace_id=ws2["id"],
    )
    case = _create_case(
        client,
        "空间删除测试",
        [{"workspace_id": ws2["id"], "document_version_id": v1["id"]}],
    )
    span_id = _first_span_id(v1["id"])

    with SessionLocal() as db:
        verified = asyncio.run(
            verify_and_persist_claims(
                db,
                run_id=None,
                case_id=case["id"],
                principal_id="demo_user",
                query="合同有效期",
                raw_output=AnswerWithEvidenceOutput(
                    claims=[
                        ClaimSchema(
                            text="合同有效期为 12 个月。",
                            evidence_span_ids=[span_id],
                        )
                    ]
                ),
                retrieval={"results": [], "sentence_map": {}},
                use_llm_support_check=False,
            )
        )
        claim_id = verified["claims"][0]["id"]
        assert verified["claims"][0]["support_status"] == "supported"

        # 软删除空间
        ws_row = db.get(Workspace, ws2["id"])
        assert ws_row is not None
        ws_row.deleted_at = utcnow()
        db.commit()

    reval = client.post(f"/api/claims/{claim_id}/revalidate")
    assert reval.status_code == 200, reval.text
    body = reval.json()
    assert body["validation_status"] == "invalid"
    assert body["support_status"] == "unsupported"
    assert any(c["reason_code"] == "WORKSPACE_DELETED" for c in body["citation_checks"])
