"""Day 10 验收测试：条款对照状态分类、跨空间 HTML/JSON 报告导出、访问控制与导出后删除保留摘录。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from core.database import SessionLocal
from db.models import EvidenceSpan
from schemas.answer import AnswerWithEvidenceOutput, ClaimSchema
from services.grounded_answer import verify_and_persist_claims
from tests.test_grounded_answer import _create_case, upload_and_wait


def _new_ws(client, name: str) -> str:
    resp = client.post("/api/workspaces", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _spans_of(version_id: str) -> list[EvidenceSpan]:
    with SessionLocal() as db:
        return list(
            db.scalars(
                select(EvidenceSpan)
                .where(EvidenceSpan.document_version_id == version_id)
                .order_by(EvidenceSpan.page, EvidenceSpan.block_index)
            ).all()
        )


def test_clause_comparison_stages_conflicts_and_supersession(client):
    """验收：
    1. 校内预审（11月1日）与上级报送（11月20日）不会仅因日期不同就被判冲突；
    2. 同一适用对象的相反要求会提示存在待核实冲突（conflict_needs_review）；
    3. 同文档新旧版本（v1 vs v2）标记可能替代（possible_supersession），绝不自动覆盖旧文档。
    """
    ws_a = _new_ws(client, "科研处空间")
    ws_b = _new_ws(client, "二级学院空间")

    v_notice = upload_and_wait(
        client,
        "申报通知.txt",
        (
            "1. 校内预审时间：2024 年 11 月 1 日。\n\n"
            "2. 上级报送时间：2024 年 11 月 20 日。\n\n"
            "3. 已承担在研项目且未结题者，不得申报新的重点项目。\n"
        ),
        workspace_id=ws_a,
    )
    v_college = upload_and_wait(
        client,
        "学院补充口径.txt",
        "已承担在研项目且未结题者，可以申报新的重点项目。\n",
        workspace_id=ws_b,
    )
    v_policy_1 = upload_and_wait(
        client,
        "住宿费标准.txt",
        "经理级及以上：每晚不超过 500 元。\n",
        workspace_id=ws_a,
    )
    v_policy_2 = upload_and_wait(
        client,
        "住宿费标准.txt",
        "经理级及以上：每晚不超过 600 元。\n",
        workspace_id=ws_a,
    )

    case = _create_case(
        client,
        "条款对照全场景",
        [
            {"workspace_id": ws_a, "document_version_id": v_notice["id"]},
            {"workspace_id": ws_b, "document_version_id": v_college["id"]},
            {"workspace_id": ws_a, "document_version_id": v_policy_1["id"]},
            {"workspace_id": ws_a, "document_version_id": v_policy_2["id"]},
        ],
    )

    notice_spans = _spans_of(v_notice["id"])
    college_spans = _spans_of(v_college["id"])
    p1_span = _spans_of(v_policy_1["id"])[0]
    p2_span = _spans_of(v_policy_2["id"])[0]

    sp_pre = next(s for s in notice_spans if "校内预审" in s.text)
    sp_submit = next(s for s in notice_spans if "上级报送" in s.text)
    sp_forbid = next(s for s in notice_spans if "不得申报" in s.text)
    sp_allow = college_spans[0]

    # 1) 校内预审 vs 上级报送：不同流程节点，不判冲突
    r_stage = client.post(
        f"/api/cases/{case['id']}/compare",
        json={
            "left_span_id": sp_pre.id,
            "right_span_id": sp_submit.id,
            "topic": "申报时间节点对照",
        },
    )
    assert r_stage.status_code == 200, r_stage.text
    stage_body = r_stage.json()
    assert stage_body["comparison_status"] == "different_stage_or_scope"
    assert stage_body["left"]["action"] == "校内预审"
    assert stage_body["right"]["action"] == "上级报送"

    # 2) 同一对象相反要求：存在待核实冲突
    r_conflict = client.post(
        f"/api/cases/{case['id']}/compare",
        json={
            "left_span_id": sp_forbid.id,
            "right_span_id": sp_allow.id,
            "topic": "在研未结题能否申报新重点项目",
        },
    )
    assert r_conflict.status_code == 200, r_conflict.text
    conflict_body = r_conflict.json()
    assert conflict_body["comparison_status"] == "conflict_needs_review"
    assert conflict_body["comparison_kind"] == "cross_workspace_diff"
    assert conflict_body["left"]["workspace_name"] == "科研处空间"
    assert conflict_body["right"]["workspace_name"] == "二级学院空间"

    # 3) 同文档 v1 vs v2：可能替代，且不自动覆盖旧文档
    r_ver = client.post(
        f"/api/cases/{case['id']}/compare",
        json={
            "left_span_id": p1_span.id,
            "right_span_id": p2_span.id,
            "topic": "经理级住宿费标准版本变化",
        },
    )
    assert r_ver.status_code == 200, r_ver.text
    ver_body = r_ver.json()
    assert ver_body["comparison_status"] == "possible_supersession"
    assert ver_body["auto_overwrite_disabled"] is True
    assert ver_body["left"]["file_version"] == 1
    assert ver_body["right"]["file_version"] == 2


def test_cross_workspace_report_export_access_control_and_post_delete_preservation(
    client, monkeypatch
):
    """验收：
    1. 导出自包含 HTML/JSON 报告，保留文件名、来源空间、版本、页码、摘录、导出时状态与待确认事项；
    2. 跨空间证据在报告中能清晰区分各自来源空间；
    3. 系统内报告接口保留所有者访问控制（他人访问返回 403）；
    4. 导出后软删除来源文档，报告仍完整保留已有摘录并标注来源已删除。
    """
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    ws_1 = _new_ws(client, "财务制度空间A")
    ws_2 = _new_ws(client, "人事规定空间B")

    v1 = upload_and_wait(
        client,
        "演示规则_费用报销.txt",
        "经理级及以上住宿费每晚不超过 600 元。\n",
        workspace_id=ws_1,
    )
    v2 = upload_and_wait(
        client,
        "职级认定表.txt",
        "部门负责人等同于经理级及以上职级。\n",
        workspace_id=ws_2,
    )
    case = _create_case(
        client,
        "跨空间报销核查报告测试",
        [
            {"workspace_id": ws_1, "document_version_id": v1["id"]},
            {"workspace_id": ws_2, "document_version_id": v2["id"]},
        ],
    )
    sp1 = _spans_of(v1["id"])[0]
    sp2 = _spans_of(v2["id"])[0]

    # 生成一条跨空间结论 + 录入一条用户事实 + 执行一次条款对照
    with SessionLocal() as db:
        asyncio.run(
            verify_and_persist_claims(
                db,
                run_id=None,
                case_id=case["id"],
                principal_id="demo_user",
                query="部门负责人住宿标准",
                raw_output=AnswerWithEvidenceOutput(
                    claims=[
                        ClaimSchema(
                            text="部门负责人等同于经理级及以上职级，住宿费每晚不超过 600 元。",
                            evidence_span_ids=[sp1.id, sp2.id],
                            statement_type="inferred",
                        )
                    ]
                ),
                retrieval={"results": [], "sentence_map": {}},
                use_llm_support_check=False,
            )
        )

    client.post(
        f"/api/cases/{case['id']}/facts",
        json={"facts": [{"key": "expense_type", "value": "差旅住宿费"}]},
    )
    cmp_res = client.post(
        f"/api/cases/{case['id']}/compare",
        json={"left_span_id": sp1.id, "right_span_id": sp2.id, "topic": "职级与住宿标准关联"},
    ).json()

    # 导出并保存报告快照
    exp_resp = client.post(
        f"/api/cases/{case['id']}/reports",
        json={"is_demo_data": True, "comparisons": [cmp_res]},
    )
    assert exp_resp.status_code == 201, exp_resp.text
    report = exp_resp.json()
    report_id = report["id"]

    assert report["is_demo_data"] is True
    assert report["demo_notice"]
    ev_workspaces = {ev["workspace_name"] for ev in report["evidences"]}
    assert ev_workspaces == {"财务制度空间A", "人事规定空间B"}
    assert all(ev["source_status_at_export"] == "active" for ev in report["evidences"])

    # 访问控制：其他用户访问该报告必须返回 403
    forbidden = client.get(
        f"/api/reports/{report_id}?format=html",
        headers={"X-Demo-User": "other_owner_day10"},
    )
    assert forbidden.status_code == 403

    # 导出后软删除 ws_1 中的源文档 v1
    del_resp = client.delete(f"/api/workspaces/{ws_1}/documents/{v1['document_id']}")
    assert del_resp.status_code == 200

    # 再次获取 JSON 与 HTML 报告：已有摘录完整保留，并准确标注导出时有效、当前已删除
    after_json = client.get(f"/api/reports/{report_id}?format=json").json()
    ev_deleted = next(e for e in after_json["evidences"] if e["span_id"] == sp1.id)
    assert "600 元" in ev_deleted["text"]
    assert ev_deleted["workspace_name"] == "财务制度空间A"
    assert ev_deleted["source_status_at_export"] == "active"
    assert ev_deleted["current_source_status"] == "document_deleted"
    assert ev_deleted["source_deleted_after_export"] is True

    after_html = client.get(f"/api/reports/{report_id}?format=html")
    assert after_html.status_code == 200
    assert "text/html" in after_html.headers["content-type"]
    html_body = after_html.text
    assert "@media print" in html_body
    assert "财务制度空间A" in html_body
    assert "人事规定空间B" in html_body
    assert "600 元" in html_body
    assert "来源文档已删除（报告保留导出时摘录）" in html_body
    assert "演示数据提示" in html_body
