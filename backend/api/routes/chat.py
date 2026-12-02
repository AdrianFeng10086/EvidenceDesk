"""
对话流式接口 (SSE)

Day 6 范围：
- 生成前先按 Case 范围执行混合检索（CRAG 纠错重试），把命中的真实片段作为工具结果交给模型
- 模型通过 answer_with_evidence tool call 返回结构化 Claim 列表（可引用整段/句子 ID 或原文子串）
- 程序校验所有证据 ID 与原文子串，通过后才建立子级 EvidenceSpan 并标记为已核验
- 生成过程中先输出待核验结论（pending），校验通过后再输出已核验结论（validated）
- 无资料支持的问题进入无依据回答状态，不伪装为有依据结论

事件协议定义见 docs/architecture.md 「三、流式事件协议」。
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.database import SessionLocal, get_db
from db.models import new_id
from services.access import (
    Principal,
    get_principal,
    require_case_access,
    require_workspace_access,
)
from services.grounded_answer import (
    format_grounded_summary_text,
    generate_grounded_answer,
    resolve_case_for_chat,
    retrieve_for_chat,
    verify_and_persist_claims,
)
from services.llm import llm_model

router = APIRouter()


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatStreamRequest(BaseModel):
    workspace_id: str
    # 提供 case_id 时使用指定 Case 固定范围检索；否则自动同步并使用当前资料空间的默认 Case
    case_id: Optional[str] = None
    messages: List[ChatMessage]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _strip_internal_fields(retrieval: Dict[str, Any]) -> Dict[str, Any]:
    """去掉仅后端内部使用的非序列化对象（如 sentence_map）。"""
    spans = []
    for item in retrieval.get("results", []):
        copied = dict(item)
        copied.pop("sentence_candidates", None)
        spans.append(copied)
    return {
        "is_sample": False,
        "case_id": retrieval.get("case_id"),
        "status": retrieval.get("status"),
        "empty_reason": retrieval.get("empty_reason"),
        "note": retrieval.get("note"),
        "retrieval_log_id": retrieval.get("retrieval_log_id"),
        "run_id": retrieval.get("run_id"),
        "evidence_spans": spans,
        "page_anchors": retrieval.get("page_anchors", []),
    }


async def _stream_chat(
    req: ChatStreamRequest, request: Request, principal: Principal
) -> AsyncIterator[str]:
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    model = llm_model()

    yield _sse(
        "run_started",
        {"type": "run_started", "run_id": run_id, "model": model, "timestamp": _now_iso()},
    )

    claims_count = 0
    evidence_count = 0

    try:
        last_user_message = next(
            (m.content for m in reversed(req.messages) if m.role == "user"), ""
        )

        # 1. 解析 Case 范围（始终按 Case 范围检索）
        with SessionLocal() as db:
            case = resolve_case_for_chat(
                db,
                workspace_id=req.workspace_id,
                case_id=req.case_id,
                principal=principal,
            )

        if await request.is_disconnected():
            return

        # 2. 检索先于生成：先执行 retrieve_evidence 并向前端发送工具状态
        retrieve_args = {"case_id": case.id, "query": last_user_message}
        yield _sse(
            "tool_started",
            {
                "type": "tool_started",
                "tool_name": "retrieve_evidence",
                "arguments": retrieve_args,
                "timestamp": _now_iso(),
            },
        )

        retrieve_t0 = time.perf_counter()
        with SessionLocal() as db:
            retrieval = retrieve_for_chat(
                db,
                case=case,
                principal=principal,
                query=last_user_message,
                top_k=6,
            )
        retrieve_ms = max(1, int((time.perf_counter() - retrieve_t0) * 1000))
        effective_run_id = retrieval.get("run_id") or run_id
        public_retrieval = _strip_internal_fields(retrieval)
        evidence_count = len(public_retrieval["evidence_spans"])

        yield _sse(
            "tool_finished",
            {
                "type": "tool_finished",
                "tool_name": "retrieve_evidence",
                "result": public_retrieval,
                "duration_ms": retrieve_ms,
                "timestamp": _now_iso(),
            },
        )

        if await request.is_disconnected():
            return

        # 3. 将检索到的真实片段作为工具结果交给模型，由模型通过 answer_with_evidence 返回结构化结论
        answer_args = {"case_id": case.id, "query": last_user_message}
        yield _sse(
            "tool_started",
            {
                "type": "tool_started",
                "tool_name": "answer_with_evidence",
                "arguments": answer_args,
                "timestamp": _now_iso(),
            },
        )

        gen_t0 = time.perf_counter()
        raw_output = await generate_grounded_answer(
            messages=[{"role": m.role, "content": m.content} for m in req.messages],
            retrieval=retrieval,
            query=last_user_message,
        )

        if await request.is_disconnected():
            return

        # 4. 校验前先输出待核验结论（pending），供前端在核验过程中展示
        claim_ids = [new_id("claim") for _ in raw_output.claims]
        for cid, raw_claim in zip(claim_ids, raw_output.claims):
            yield _sse(
                "claim_ready",
                {
                    "type": "claim_ready",
                    "claim": {
                        "id": cid,
                        "text": raw_claim.text,
                        "evidence_span_ids": [],
                        "invalid_evidence_ids": [],
                        "citation_checks": [],
                        "confidence": raw_claim.confidence,
                        "validation_status": "pending",
                        "support_status": "needs_human_review",
                        "effective_support_status": "needs_human_review",
                        "statement_type": raw_claim.statement_type,
                        "omitted_conditions": [],
                        "source_count": 0,
                        "is_sample": False,
                    },
                    "timestamp": _now_iso(),
                },
            )

        # 5. 程序校验版本/片段 ID/摘录/位置/删除/范围，再做独立支持性检查并持久化 Claim
        with SessionLocal() as db:
            verified = await verify_and_persist_claims(
                db,
                run_id=effective_run_id,
                case_id=case.id,
                principal_id=principal.id,
                query=last_user_message,
                raw_output=raw_output,
                retrieval=retrieval,
                claim_ids=claim_ids,
            )
        gen_ms = max(1, int((time.perf_counter() - gen_t0) * 1000))

        # 6. 校验完成后，逐条推送核验结果（validated / invalid）
        for verified_claim in verified["claims"]:
            yield _sse(
                "claim_ready",
                {
                    "type": "claim_ready",
                    "claim": verified_claim,
                    "timestamp": _now_iso(),
                },
            )

        claims_count = len(verified["claims"])
        if verified.get("evidence_spans"):
            evidence_count = max(evidence_count, len(verified["evidence_spans"]))

        yield _sse(
            "tool_finished",
            {
                "type": "tool_finished",
                "tool_name": "answer_with_evidence",
                "result": verified,
                "duration_ms": gen_ms,
                "timestamp": _now_iso(),
            },
        )

        # 7. 输出基于已核验结论的简明正文总结（或无依据提示）
        summary_text = format_grounded_summary_text(verified)
        if summary_text:
            yield _sse(
                "text_delta",
                {
                    "type": "text_delta",
                    "delta": summary_text,
                    "timestamp": _now_iso(),
                },
            )

        yield _sse(
            "run_finished",
            {
                "type": "run_finished",
                "run_id": effective_run_id,
                "summary": {
                    "claims_count": claims_count,
                    "evidence_spans_count": evidence_count,
                    "visual_evidences_count": 0,
                    "clarifications_count": 0,
                },
                "timestamp": _now_iso(),
            },
        )

    except Exception as exc:  # noqa: BLE001 — 需要把任意异常转为 error 事件
        yield _sse(
            "error",
            {
                "type": "error",
                "error_code": type(exc).__name__,
                "message": str(exc),
                "recoverable": True,
                "timestamp": _now_iso(),
            },
        )


@router.post("/stream")
async def chat_stream(
    req: ChatStreamRequest,
    request: Request,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> StreamingResponse:
    # 所有权校验入口：即使首版只有演示账户，也不允许跨资料空间或越权访问 Case
    require_workspace_access(db, req.workspace_id, principal)
    if req.case_id:
        require_case_access(db, req.case_id, principal)

    return StreamingResponse(
        _stream_chat(req, request, principal),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
