"""
对话流式接口 (SSE)

Day 6–9：
- 生成前先按当前 Case 固定范围执行混合检索，把真实片段作为工具结果交给模型
- 模型可在受服务端白名单与安全边界约束的工具集（search_evidence / read_span /
  request_fact / compare_requirements / update_checklist / answer_with_evidence）中自主决定下一步
- 强制最大步骤、最大工具调用数、超时、取消与单次任务 Token 预算限制，达到上限后明确说明未完成
- 全程持久化可追溯 tool_events 与核验后的 Claim 到 Run 表

事件协议定义见 docs/architecture.md 「三、流式事件协议」。
"""

from __future__ import annotations

import json
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.database import SessionLocal, get_db
from services.access import (
    Principal,
    get_principal,
    require_case_access,
    require_workspace_access,
)
from services.grounded_answer import resolve_case_for_chat
from services.tool_workflow import WorkflowLimits, run_tool_workflow_events

router = APIRouter()


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatStreamRequest(BaseModel):
    workspace_id: str
    # 提供 case_id 时使用指定 Case 固定范围检索；否则自动同步并使用当前资料空间的默认 Case
    case_id: Optional[str] = None
    messages: List[ChatMessage]
    # 可选执行上限（服务端会钳制在全局最大配置以内，不能突破上限）
    max_steps: Optional[int] = Field(None, ge=1)
    max_tool_calls: Optional[int] = Field(None, ge=1)
    timeout_seconds: Optional[float] = Field(None, gt=0)
    max_tokens: Optional[int] = Field(None, ge=100)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _stream_chat(
    req: ChatStreamRequest, request: Request, principal: Principal
) -> AsyncIterator[str]:
    try:
        last_user_message = next(
            (m.content for m in reversed(req.messages) if m.role == "user"), ""
        )

        with SessionLocal() as db:
            case = resolve_case_for_chat(
                db,
                workspace_id=req.workspace_id,
                case_id=req.case_id,
                principal=principal,
            )

        if await request.is_disconnected():
            return

        limits = WorkflowLimits.from_request(
            max_steps=req.max_steps,
            max_tool_calls=req.max_tool_calls,
            timeout_seconds=req.timeout_seconds,
            max_tokens=req.max_tokens,
        )

        async for event in run_tool_workflow_events(
            case=case,
            principal=principal,
            messages=[{"role": m.role, "content": m.content} for m in req.messages],
            query=last_user_message,
            limits=limits,
            cancel_check=request.is_disconnected,
        ):
            yield _sse(event["type"], event)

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
