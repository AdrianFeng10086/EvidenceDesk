"""Day 8 验收测试：事项与事实表单、固定范围、带前提规则提取、程序比较 vs 含糊条款、针对性补问、事实/范围变更失效与跨空间所有权校验。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from core.database import SessionLocal
from db.models import Claim, EvidenceSpan
from schemas.answer import AnswerWithEvidenceOutput, ClaimSchema
from services.grounded_answer import verify_and_persist_claims
from tests.conftest import DEMO_WORKSPACE_ID
from tests.helpers import upload_text
from tests.test_grounded_answer import upload_and_wait


def _first_span_id(version_id: str) -> str:
    with SessionLocal() as db:
        span = db.scalars(
            select(EvidenceSpan)
            .where(EvidenceSpan.document_version_id == version_id)
            .order_by(EvidenceSpan.page, EvidenceSpan.block_index)
        ).first()
        assert span is not None
        return span.id


def test_unified_check_item_across_three_domains_and_no_premature_judgment(
    client, monkeypatch
):
    """验收：
    1. 同一 CheckItem 模型服务申报、报销、保修三个案例，领域名称只作模板与过滤条件；
    2. 未填写负责人角色、费用类型、购买时间时绝不擅自判定（均为 insufficient_info），并生成对应补问卡；
    3. 明确数值、日期、职级枚举由程序比较；含糊条款保留人工判断（needs_human）；
    4. 每个清单项均可追溯到规则证据（evidence_span_ids）与实际使用的事实（used_facts）。
    """
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    templates = client.get("/api/case-templates").json()
    tpl_keys = {t["key"] for t in templates}
    assert {
        "project_application",
        "expense_reimbursement",
        "warranty_service",
    } <= tpl_keys

    # 上传三份不同领域的规则文件（甚至可跨空间）
    ws_finance = client.post("/api/workspaces", json={"name": "报销制度空间"}).json()
    ws_service = client.post("/api/workspaces", json={"name": "售后条款空间"}).json()

    v_proj = upload_and_wait(
        client,
        "重点项目申报指南.txt",
        "重点项目申请人须为副教授及以上职称。特殊紧缺人才可视具体情况在合理范围内酌情放宽。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    v_exp = upload_and_wait(
        client,
        "差旅报销办法.txt",
        "一线城市住宿标准为每人每天不超过 600 元。\n",
        workspace_id=ws_finance["id"],
    )
    v_war = upload_and_wait(
        client,
        "设备保修协议.txt",
        "主机整机质保期为自购买签收之日起 24 个月。\n",
        workspace_id=ws_service["id"],
    )

    c_proj = client.post(
        "/api/cases",
        json={
            "title": "申报资格核对",
            "template_key": "project_application",
            "scope_items": [
                {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v_proj["id"]}
            ],
        },
    ).json()
    c_exp = client.post(
        "/api/cases",
        json={
            "title": "北京差旅报销核对",
            "template_key": "expense_reimbursement",
            "scope_items": [
                {"workspace_id": ws_finance["id"], "document_version_id": v_exp["id"]}
            ],
        },
    ).json()
    c_war = client.post(
        "/api/cases",
        json={
            "title": "主机返修核对",
            "template_key": "warranty_service",
            "scope_items": [
                {"workspace_id": ws_service["id"], "document_version_id": v_war["id"]}
            ],
        },
    ).json()

    # 验证模板过滤条件
    filtered = client.get("/api/cases?template_key=expense_reimbursement").json()
    assert [c["id"] for c in filtered] == [c_exp["id"]]

    # 未填写任何事实时执行核对：绝不擅自判定 met / not_met，且生成针对性补问
    eval_proj = client.post(
        f"/api/cases/{c_proj['id']}/checklist/evaluate", json={"use_llm": False}
    ).json()
    assert all(i["status"] == "insufficient_info" for i in eval_proj["check_items"])
    assert "applicant_role" in {c["fact_key"] for c in eval_proj["clarifications"]}

    eval_exp = client.post(
        f"/api/cases/{c_exp['id']}/checklist/evaluate", json={"use_llm": False}
    ).json()
    assert all(i["status"] == "insufficient_info" for i in eval_exp["check_items"])
    assert "expense_type" in {c["fact_key"] for c in eval_exp["clarifications"]}

    eval_war = client.post(
        f"/api/cases/{c_war['id']}/checklist/evaluate", json={"use_llm": False}
    ).json()
    assert all(i["status"] == "insufficient_info" for i in eval_war["check_items"])
    assert "purchase_date" in {c["fact_key"] for c in eval_war["clarifications"]}

    # 1) 补充申报事实：职级枚举比较 + 含糊条款保留人工判断 + 前提追溯
    after_proj = client.post(
        f"/api/cases/{c_proj['id']}/facts",
        json={
            "facts": [
                {"key": "project_type", "value": "重点项目", "source": "user_input"},
                {"key": "applicant_role", "value": "副教授", "source": "clarified"},
            ]
        },
    ).json()
    role_item = next(
        i for i in after_proj["check_items"] if "副教授及以上" in i["requirement"]
    )
    ambig_item = next(
        i for i in after_proj["check_items"] if "合理范围" in i["requirement"]
    )
    assert role_item["premise"] == "仅适用于重点项目"
    assert role_item["status"] == "met"
    assert role_item["evaluation_mode"] == "programmatic"
    assert role_item["evidence_span_ids"]
    assert role_item["used_facts"]["applicant_role"]["value"] == "副教授"
    assert role_item["used_facts"]["applicant_role"]["source"] == "clarified"

    # 含糊条款不能被程序判为 met/not_met，必须保留人工判断
    assert ambig_item["evaluation_mode"] == "ambiguous_human"
    assert ambig_item["status"] == "needs_human"

    # 2) 补充报销事实：数值比较（550 <= 600 满足；改为 680 不满足）
    after_exp_ok = client.post(
        f"/api/cases/{c_exp['id']}/facts",
        json={
            "facts": [
                {"key": "expense_type", "value": "差旅住宿费"},
                {"key": "city_tier", "value": "一线城市"},
                {"key": "daily_amount", "value": "550", "unit": "元"},
            ]
        },
    ).json()
    assert after_exp_ok["check_items"][0]["status"] == "met"
    assert after_exp_ok["check_items"][0]["premise"] == "适用于一线城市差旅住宿"

    after_exp_over = client.post(
        f"/api/cases/{c_exp['id']}/facts",
        json={"facts": [{"key": "daily_amount", "value": "680", "unit": "元"}]},
    ).json()
    assert after_exp_over["check_items"][0]["status"] == "not_met"

    # 3) 补充保修事实：日期窗口比较（24 个月内满足；超 24 个月不满足）
    after_war_ok = client.post(
        f"/api/cases/{c_war['id']}/facts",
        json={
            "facts": [
                {"key": "component_type", "value": "主机整机"},
                {"key": "purchase_date", "value": "2025-05-01"},
                {"key": "claim_date", "value": "2026-10-01"},
            ]
        },
    ).json()
    assert after_war_ok["check_items"][0]["status"] == "met"

    after_war_expired = client.post(
        f"/api/cases/{c_war['id']}/facts",
        json={"facts": [{"key": "purchase_date", "value": "2023-01-01"}]},
    ).json()
    assert after_war_expired["check_items"][0]["status"] == "not_met"


def test_fact_modification_and_scope_change_invalidate_old_claims_and_check_items(
    client, monkeypatch
):
    """验收：
    1. 人工确认记录可写入；
    2. 修改事实后，旧 Claim 失效（stale=True），旧人工确认清空，CheckItem 按新事实重新核对；
    3. 修改 Case 范围后，旧 Claim 与 CheckItem 均标记过期（stale=True），未重新执行前禁止直接人工确认。
    """
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    v1 = upload_and_wait(
        client,
        "申报细则.txt",
        "重点项目申请人须为副教授及以上职称。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    v2 = upload_and_wait(
        client,
        "补充规定.txt",
        "重点项目立项后需由依托单位按 1:1 比例提供配套经费支持。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )

    case = client.post(
        "/api/cases",
        json={
            "title": "范围与事实变更测试",
            "template_key": "project_application",
            "scope_items": [
                {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]}
            ],
        },
    ).json()

    # 生成一条已核验的对话 Claim
    span_id = _first_span_id(v1["id"])
    with SessionLocal() as db:
        verified = asyncio.run(
            verify_and_persist_claims(
                db,
                run_id=None,
                case_id=case["id"],
                principal_id="demo_user",
                query="重点项目条件",
                raw_output=AnswerWithEvidenceOutput(
                    claims=[
                        ClaimSchema(
                            text="重点项目申请人须为副教授及以上职称。",
                            evidence_span_ids=[span_id],
                            statement_type="direct",
                        )
                    ]
                ),
                retrieval={"results": [], "sentence_map": {}},
                use_llm_support_check=False,
            )
        )
        claim_id = verified["claims"][0]["id"]

    # 提取核对清单并录入事实 -> 满足 -> 人工确认
    client.post(
        f"/api/cases/{case['id']}/checklist/evaluate", json={"use_llm": False}
    )
    state = client.post(
        f"/api/cases/{case['id']}/facts",
        json={
            "facts": [
                {"key": "project_type", "value": "重点项目"},
                {"key": "applicant_role", "value": "教授"},
            ]
        },
    ).json()
    item_id = state["check_items"][0]["id"]
    assert state["check_items"][0]["status"] == "met"

    confirm_resp = client.patch(
        f"/api/cases/{case['id']}/checklist/{item_id}",
        json={"human_confirmed": True, "confirmation_note": "职称证书原件已核验"},
    )
    assert confirm_resp.status_code == 200
    assert confirm_resp.json()["human_confirmed"] is True
    assert confirm_resp.json()["confirmed_by"] == "demo_user"

    # 修改事实（教授 -> 讲师）：旧 Claim 变为 stale，旧人工确认清空，核对项重算为 not_met
    updated_state = client.post(
        f"/api/cases/{case['id']}/facts",
        json={"facts": [{"key": "applicant_role", "value": "讲师"}]},
    ).json()
    assert updated_state["has_stale_claims"] is True
    assert updated_state["check_items"][0]["status"] == "not_met"
    assert updated_state["check_items"][0]["human_confirmed"] is None

    with SessionLocal() as db:
        claim_row = db.get(Claim, claim_id)
        assert claim_row is not None
        assert claim_row.stale is True
        assert "fact_changed" in (claim_row.stale_reason or "")
        # 重置 claim.stale 以便单独验证下一步的 scope_changed 过期标记
        claim_row.stale = False
        claim_row.stale_reason = None
        db.commit()

    # 修改 Case 范围（新增 v2）：旧 Claim 和 CheckItem 都必须被标记为 stale='scope_changed'
    scope_resp = client.put(
        f"/api/cases/{case['id']}/scope",
        json=[
            {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]},
            {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v2["id"]},
        ],
    )
    assert scope_resp.status_code == 200

    stale_state = client.get(f"/api/cases/{case['id']}/checklist").json()
    assert stale_state["has_stale_items"] is True
    assert stale_state["has_stale_claims"] is True
    assert all(i["stale"] is True for i in stale_state["check_items"])
    assert all(i["stale_reason"] == "scope_changed" for i in stale_state["check_items"])

    with SessionLocal() as db:
        claim_after_scope = db.get(Claim, claim_id)
        assert claim_after_scope is not None
        assert claim_after_scope.stale is True
        assert claim_after_scope.stale_reason == "scope_changed"

    # 过期清单项在重新执行前不允许人工确认
    blocked = client.patch(
        f"/api/cases/{case['id']}/checklist/{item_id}",
        json={"human_confirmed": True},
    )
    assert blocked.status_code == 400
    assert blocked.json()["error"]["code"] == "STALE_CHECK_ITEM"

    # 重新执行核对后，过期解除且新文档规则（1:1 配套经费）加入清单
    re_eval = client.post(
        f"/api/cases/{case['id']}/checklist/evaluate", json={"use_llm": False}
    ).json()
    assert re_eval["has_stale_items"] is False
    assert len(re_eval["check_items"]) == 2
    assert any("配套经费" in i["requirement"] for i in re_eval["check_items"])


def test_cross_workspace_scope_only_allows_same_owner(client):
    """验收：跨空间引用只允许同一所有者；引用他人空间的文档版本返回 403。"""
    other_headers = {"X-Demo-User": "other_owner_day8"}
    # 同一所有者自己的第二个空间：允许跨空间组合
    own_ws2 = client.post("/api/workspaces", json={"name": "自有第二空间"}).json()
    own_ver = upload_and_wait(
        client,
        "自有文件.txt",
        "自有跨空间文档内容。\n",
        workspace_id=own_ws2["id"],
    )

    ok_case = client.post(
        "/api/cases",
        json={
            "title": "合法跨空间事项",
            "scope_items": [
                {"workspace_id": own_ws2["id"], "document_version_id": own_ver["id"]}
            ],
        },
    )
    assert ok_case.status_code == 201
    case_id = ok_case.json()["id"]

    # 另一所有者创建的空间与文档版本：demo_user 跨主体引用必须被 403 拦截
    other_ws = client.post(
        "/api/workspaces", json={"name": "他人空间"}, headers=other_headers
    ).json()
    other_upload = upload_text(
        client,
        other_ws["id"],
        "他人机密.txt",
        "他人空间文档内容。\n",
        headers=other_headers,
    )
    assert other_upload.status_code == 201
    other_ver_id = other_upload.json()["version"]["id"]

    forbidden_create = client.post(
        "/api/cases",
        json={
            "title": "越权跨空间事项",
            "scope_items": [
                {"workspace_id": other_ws["id"], "document_version_id": other_ver_id}
            ],
        },
    )
    assert forbidden_create.status_code == 403

    forbidden_replace = client.put(
        f"/api/cases/{case_id}/scope",
        json=[{"workspace_id": other_ws["id"], "document_version_id": other_ver_id}],
    )
    assert forbidden_replace.status_code == 403
