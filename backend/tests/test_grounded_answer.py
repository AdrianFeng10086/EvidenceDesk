"""Day 6 验收测试：检索先于生成、answer_with_evidence、子串验证、跨空间多证据与无依据状态。"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any, Dict, List

from sqlalchemy import select

from core.database import SessionLocal
from db.models import Claim, EvidenceSpan
from schemas.answer import AnswerWithEvidenceOutput, ClaimSchema, answer_with_evidence_tool
from services import grounded_answer
from tests.conftest import DEMO_WORKSPACE_ID
from tests.helpers import upload_text


def upload_and_wait(
    client, filename: str, content: str, *, workspace_id: str
) -> Dict[str, Any]:
    resp = upload_text(client, workspace_id, filename, content)
    assert resp.status_code in (200, 201), resp.text
    version_id = resp.json()["version"]["id"]
    deadline = time.time() + 10.0
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        status_resp = client.get(f"/api/documents/{version_id}/status")
        assert status_resp.status_code == 200, status_resp.text
        last = status_resp.json()["version"]
        if last["parse_status"] == "failed":
            raise AssertionError(f"解析失败：{last}")
        if last["parse_status"] == "success" and last["index_status"] == "ready":
            return last
        time.sleep(0.02)
    raise AssertionError(f"等待索引超时：{last}")


def _parse_sse(raw_text: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for block in raw_text.strip().split("\n\n"):
        data_lines = [
            line[6:] for line in block.splitlines() if line.startswith("data: ")
        ]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


def _fake_llm_response(payload: Dict[str, Any]) -> Any:
    tc = SimpleNamespace(
        function=SimpleNamespace(
            name="answer_with_evidence",
            arguments=json.dumps(payload, ensure_ascii=False),
        )
    )
    msg = SimpleNamespace(tool_calls=[tc], content=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def _create_case(client, title: str, items: List[Dict[str, str]]) -> Dict[str, Any]:
    resp = client.post(
        "/api/cases",
        json={"title": title, "scope_items": items},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_schemas_export_valid_tool_definition():
    assert answer_with_evidence_tool["type"] == "function"
    fn = answer_with_evidence_tool["function"]
    assert fn["name"] == "answer_with_evidence"
    assert "claims" in fn["parameters"]["properties"]
    assert "has_insufficient_evidence" in fn["parameters"]["properties"]

    parsed = AnswerWithEvidenceOutput(
        claims=[ClaimSchema(text="测试结论", evidence_span_ids=["span_1"])],
        has_insufficient_evidence=False,
    )
    assert len(parsed.claims) == 1


def test_retrieval_before_generation_cross_workspace_and_multi_evidence(
    client, monkeypatch
):
    """验收：
    1. 检索先于生成，模型在生成前已收到当前 Case 范围内的真实检索片段与页级 anchors（无未经校验坐标）
    2. 多文件、跨空间回答可逐条展开正确来源（含来源空间、来源文件、页码、摘录）
    3. 同一结论可关联两处证据
    4. 生成过程先推送 pending 待核验，校验通过后才推送 validated 已核验
    """
    ws2 = client.post("/api/workspaces", json={"name": "财务制度空间"}).json()

    v1 = upload_and_wait(
        client,
        "申报办法.txt",
        "一、申报条件\n重点项目申请人须为副教授及以上职称。申请人近三年须主持省级科研项目。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    v2 = upload_and_wait(
        client,
        "经费配套.txt",
        "二、配套经费\n重点项目立项后需由依托单位按 1:1 比例提供配套经费支持。\n",
        workspace_id=ws2["id"],
    )

    case = _create_case(
        client,
        "跨空间重点项目核查",
        [
            {"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]},
            {"workspace_id": ws2["id"], "document_version_id": v2["id"]},
        ],
    )

    captured_calls: List[Dict[str, Any]] = []

    class FakeCompletions:
        async def create(self, **kwargs):
            captured_calls.append(kwargs)
            tool_msg = next(m for m in kwargs["messages"] if m["role"] == "tool")
            tool_data = json.loads(tool_msg["content"])
            snippets = tool_data["evidence_snippets"]
            assert len(snippets) >= 2
            # 确认交给模型的工具结果携带页级 anchors 且不含 bboxes 坐标
            assert len(tool_data["page_anchors"]) >= 2
            for s in snippets:
                assert "bboxes" not in s

            span_a = next(s for s in snippets if s["document_name"] == "申报办法.txt")
            span_b = next(s for s in snippets if s["document_name"] == "经费配套.txt")

            return _fake_llm_response(
                {
                    "claims": [
                        {
                            "text": "重点项目既要求申请人具备副教授及以上职称，也要求依托单位按 1:1 配套经费。",
                            "evidence_span_ids": [
                                span_a["evidence_span_id"],
                                span_b["evidence_span_id"],
                            ],
                            "confidence": "仅适用于重点项目",
                        }
                    ],
                    "has_insufficient_evidence": False,
                    "summary": "重点项目申报需同时满足职称与配套经费两项要求。",
                }
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(grounded_answer, "get_async_llm_client", lambda: fake_client)
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    resp = client.post(
        "/api/chat/stream",
        json={
            "workspace_id": DEMO_WORKSPACE_ID,
            "case_id": case["id"],
            "messages": [{"role": "user", "content": "重点项目申报职称和配套经费有什么要求？"}],
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)

    # 1. 验证执行顺序：retrieve_evidence 完成后才开始 answer_with_evidence
    event_sig = [
        (e["type"], e.get("tool_name") or e.get("claim", {}).get("validation_status"))
        for e in events
    ]
    idx_ret_start = event_sig.index(("tool_started", "retrieve_evidence"))
    idx_ret_done = event_sig.index(("tool_finished", "retrieve_evidence"))
    idx_ans_start = event_sig.index(("tool_started", "answer_with_evidence"))
    idx_pending = event_sig.index(("claim_ready", "pending"))
    idx_validated = event_sig.index(("claim_ready", "validated"))
    idx_ans_done = event_sig.index(("tool_finished", "answer_with_evidence"))

    assert idx_ret_start < idx_ret_done < idx_ans_start < idx_pending < idx_validated < idx_ans_done
    assert len(captured_calls) == 1

    # 2. 验证同一结论关联 2 处跨空间、多文件来源
    ans_finished = events[idx_ans_done]["result"]
    assert ans_finished["is_sample"] is False
    assert ans_finished["has_insufficient_evidence"] is False
    assert len(ans_finished["claims"]) == 1
    claim = ans_finished["claims"][0]
    assert claim["validation_status"] == "validated"
    assert claim["source_count"] == 2
    assert len(claim["evidence_span_ids"]) == 2

    spans_by_id = {s["id"]: s for s in ans_finished["evidence_spans"]}
    workspaces = {spans_by_id[sid]["workspace_name"] for sid in claim["evidence_span_ids"]}
    docs = {spans_by_id[sid]["document_name"] for sid in claim["evidence_span_ids"]}
    assert "财务制度空间" in workspaces
    assert len(workspaces) == 2
    assert docs == {"申报办法.txt", "经费配套.txt"}

    # 3. 验证 Claim 已持久化到数据库
    with SessionLocal() as db:
        saved = db.get(Claim, claim["id"])
        assert saved is not None
        assert saved.validation_status == "validated"
        assert len(saved.evidence_span_ids) == 2


def test_subspan_sentence_and_quote_verification(client, monkeypatch):
    """验收：模型选择句子 ID 或提出经程序验证的原文子串，通过验证后才建立 EvidenceSpan；未通过的不建立。"""
    v1 = upload_and_wait(
        client,
        "报销细则.txt",
        "一、差旅标准\n一线城市住宿标准为每人每天不超过600元。二线城市住宿标准为每人每天不超过450元。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    case = _create_case(
        client,
        "差旅标准核对",
        [{"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]}],
    )

    with SessionLocal() as db:
        before_count = len(db.scalars(select(EvidenceSpan)).all())

    class FakeCompletions:
        async def create(self, **kwargs):
            tool_msg = next(m for m in kwargs["messages"] if m["role"] == "tool")
            snippets = json.loads(tool_msg["content"])["evidence_snippets"]
            target = next(s for s in snippets if "600元" in s["text"])
            sentence_id = target["sentence_candidates"][0]["id"]

            return _fake_llm_response(
                {
                    "claims": [
                        {
                            "text": "一线城市住宿上限为每人每天600元。",
                            "evidence_span_ids": [sentence_id],
                            "evidence_quotes": [
                                {
                                    "evidence_span_id": target["evidence_span_id"],
                                    "quote": "每人每天不超过600元",
                                },
                                {
                                    "evidence_span_id": target["evidence_span_id"],
                                    "quote": "不存在的编造子串9999元",
                                },
                            ],
                        }
                    ],
                    "has_insufficient_evidence": False,
                }
            )

    monkeypatch.setattr(
        grounded_answer,
        "get_async_llm_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
    )
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    resp = client.post(
        "/api/chat/stream",
        json={
            "workspace_id": DEMO_WORKSPACE_ID,
            "case_id": case["id"],
            "messages": [{"role": "user", "content": "一线城市住宿标准是多少？"}],
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    ans_event = next(
        e for e in events if e["type"] == "tool_finished" and e["tool_name"] == "answer_with_evidence"
    )
    claim = ans_event["result"]["claims"][0]
    assert claim["validation_status"] == "validated"
    # 句子 ID + 合法子串都通过验证并建立 EvidenceSpan；编造子串被拦截
    assert claim["source_count"] == 2
    assert any("quote_mismatch" in x for x in claim["invalid_evidence_ids"])

    with SessionLocal() as db:
        all_spans = db.scalars(select(EvidenceSpan)).all()
        assert len(all_spans) == before_count + 2
        kinds = {s.kind for s in all_spans if s.id in claim["evidence_span_ids"]}
        assert kinds == {"sentence", "quote"}
        assert not any("9999元" in s.text for s in all_spans)


def test_nonexistent_id_does_not_create_valid_link(client, monkeypatch):
    """验收：模型返回不存在的 ID 时不会生成有效链接，且标记为 invalid / 无依据状态。"""
    v1 = upload_and_wait(
        client,
        "保修条款.txt",
        "主机质保期为自签收之日起 24 个月，易损件质保期为 6 个月。\n",
        workspace_id=DEMO_WORKSPACE_ID,
    )
    case = _create_case(
        client,
        "保修核查",
        [{"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": v1["id"]}],
    )

    class FakeCompletions:
        async def create(self, **kwargs):
            return _fake_llm_response(
                {
                    "claims": [
                        {
                            "text": "主机质保期为 36 个月。",
                            "evidence_span_ids": ["span_fake_nonexistent_123"],
                        }
                    ],
                    "has_insufficient_evidence": False,
                }
            )

    monkeypatch.setattr(
        grounded_answer,
        "get_async_llm_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
    )
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    resp = client.post(
        "/api/chat/stream",
        json={
            "workspace_id": DEMO_WORKSPACE_ID,
            "case_id": case["id"],
            "messages": [{"role": "user", "content": "主机质保期是多久？"}],
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    ans_event = next(
        e for e in events if e["type"] == "tool_finished" and e["tool_name"] == "answer_with_evidence"
    )
    result = ans_event["result"]
    claim = result["claims"][0]
    assert claim["validation_status"] == "invalid"
    assert claim["evidence_span_ids"] == []
    assert claim["source_count"] == 0
    assert "span_fake_nonexistent_123" in claim["invalid_evidence_ids"]
    assert result["has_insufficient_evidence"] is True
    assert result["evidence_spans"] == []


def test_ungrounded_question_enters_insufficient_evidence_state(client, monkeypatch):
    """验收：没有资料支持的问题不会被包装成有依据的答案，且不调用模型凭空作答。"""
    case = _create_case(client, "空范围事项", [])

    llm_called = False

    class FailIfCalled:
        async def create(self, **kwargs):
            nonlocal llm_called
            llm_called = True
            raise AssertionError("检索为空时不应让模型凭空作答")

    monkeypatch.setattr(
        grounded_answer,
        "get_async_llm_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=FailIfCalled())),
    )

    resp = client.post(
        "/api/chat/stream",
        json={
            "workspace_id": DEMO_WORKSPACE_ID,
            "case_id": case["id"],
            "messages": [{"role": "user", "content": "火星基地建设补贴标准是多少？"}],
        },
    )
    assert resp.status_code == 200
    assert llm_called is False

    events = _parse_sse(resp.text)
    ans_event = next(
        e for e in events if e["type"] == "tool_finished" and e["tool_name"] == "answer_with_evidence"
    )
    result = ans_event["result"]
    assert result["claims"] == []
    assert result["has_insufficient_evidence"] is True
    assert result["insufficient_reason"]

    text_deltas = "".join(e["delta"] for e in events if e["type"] == "text_delta")
    assert "无依据回答提示" in text_deltas


def test_ordinal_question_retrieval_and_two_level_chunking(client):
    """验收：两级标题栈 + 中文/阿拉伯序号归一化 + 同题补全。
    问“第七题的答案”精准命中第 7 题（含参考答案与后果），不误召回第 27 题或第 6 题；
    第 16 题答案内的 1. 2. 子步骤不会误覆写大题号。
    """
    content = (
        "二、无线通信和网络仿真技术基础（第 2 章，共 9 题）\n\n"
        "6. 电磁波在直线传输系统中存在哪些损伤？\n\n"
        "参考答案：电磁波在直线传输系统中的损伤包括衰减和自由空间损耗。\n\n"
        "7. 什么是多径传播？多径传播的形成机制有哪些？它在移动通信中会导致什么后果？\n\n"
        "参考答案：多径传播是指发射信号经反射、衍射、散射等多种途径到达接收端的现象。\n\n"
        "后果：多径传播导致接收信号幅度和相位随机变化，产生多径衰落，引起符号间干扰（ISI）。\n\n"
        "三、无线局域网（第 3 章，共 9 题）\n\n"
        "16. 请完整阐述 CSMA/CA 的工作流程。\n\n"
        "参考答案：CSMA/CA 工作流程：\n\n"
        "1. 信道侦听：站点检测信道是否空闲。\n\n"
        "2. DIFS 等待：若信道空闲，等待 DIFS 时间。\n\n"
        "四、无线城域网和蜂窝移动通信（第 4 章，共 7 题）\n\n"
        "27. 5G 核心网中 AMF 和 SMF 的功能分别是什么？\n\n"
        "参考答案：\n\n"
        "• AMF（接入和移动性管理功能）：负责接入认证、注册管理、移动性管理。\n\n"
        "• SMF（会话管理功能）：负责会话建立、IP 地址分配。\n"
    )
    ver = upload_and_wait(
        client,
        "移动通信作业.txt",
        content,
        workspace_id=DEMO_WORKSPACE_ID,
    )
    case = _create_case(
        client,
        "课后作业核查",
        [{"workspace_id": DEMO_WORKSPACE_ID, "document_version_id": ver["id"]}],
    )

    resp_q7 = client.post(
        f"/api/cases/{case['id']}/retrieve",
        json={"query": "第七题的答案", "top_k": 3},
    )
    assert resp_q7.status_code == 200, resp_q7.text
    hits_q7 = resp_q7.json()["results"]
    assert len(hits_q7) >= 2
    assert all("7. 什么是多径传播" in (h.get("section_title") or "") for h in hits_q7[:3])
    combined_q7 = "\n".join(h["text"] for h in hits_q7)
    assert "反射、衍射、散射" in combined_q7
    assert "符号间干扰" in combined_q7

    resp_q27 = client.post(
        f"/api/cases/{case['id']}/retrieve",
        json={"query": "第27题的答案", "top_k": 3},
    )
    assert resp_q27.status_code == 200, resp_q27.text
    hits_q27 = resp_q27.json()["results"]
    assert len(hits_q27) >= 2
    assert all("27. 5G 核心网" in (h.get("section_title") or "") for h in hits_q27[:3])

    # 验证第 16 题答案里的 “1. 信道侦听” 仍归属第 16 题，没有被误判成第 1 题
    resp_q16 = client.post(
        f"/api/cases/{case['id']}/retrieve",
        json={"query": "第十六题的答案", "top_k": 4},
    )
    assert resp_q16.status_code == 200, resp_q16.text
    hits_q16 = resp_q16.json()["results"]
    assert any("信道侦听" in h["text"] for h in hits_q16)
    assert all("16. 请完整阐述" in (h.get("section_title") or "") for h in hits_q16)

