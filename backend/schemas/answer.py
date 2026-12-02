"""带证据回答（Day 6）结构化输出与工具 Schema 定义。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class EvidenceQuoteRef(BaseModel):
    """需要更小范围时，模型提出的原文子串引用，需经程序验证后才建立 EvidenceSpan。"""

    evidence_span_id: str = Field(
        ...,
        description="检索返回的父级证据片段 ID（必须是真实存在的检索结果 ID）",
    )
    quote: str = Field(
        ...,
        min_length=1,
        description="从父级证据片段中逐字摘录的原文子串，用于定位更精确的句子或条款",
    )


class ClaimSchema(BaseModel):
    """模型返回的单条结论。"""

    text: str = Field(..., min_length=1, description="结论陈述，必须严格依据检索原文")
    evidence_span_ids: List[str] = Field(
        default_factory=list,
        description="支持该结论的证据片段 ID 或句子 ID，必须是检索返回的真实 ID",
    )
    evidence_quotes: List[EvidenceQuoteRef] = Field(
        default_factory=list,
        description="可选：需要更小范围时，从已检索片段中逐字摘录的原文子串",
    )
    confidence: Optional[str] = Field(
        None,
        description="仅当原文有明确限定词时填写，如'仅适用于重点项目'",
    )


class AnswerWithEvidenceOutput(BaseModel):
    """answer_with_evidence 工具返回值。"""

    claims: List[ClaimSchema] = Field(
        default_factory=list,
        description="逐条带证据的结论；当现有证据不足以支持任何结论时应为空列表",
    )
    has_insufficient_evidence: bool = Field(
        False,
        description="是否因检索资料不足或未覆盖问题而无法给出完整依据",
    )
    insufficient_reason: Optional[str] = Field(
        None,
        description="证据不足时的具体说明，指出缺少哪类依据",
    )
    summary: Optional[str] = Field(
        None,
        description="面向用户的简明总结（不得包含未被 claims 证据支持的事实）",
    )


answer_with_evidence_tool: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "answer_with_evidence",
        "description": (
            "基于检索工具返回的真实证据片段，返回逐条关联证据 ID 的结构化结论列表。"
            "若现有证据不足以回答问题，必须设置 has_insufficient_evidence=true，"
            "并在 insufficient_reason 中说明缺口，禁止编造结论或虚构 ID。"
        ),
        "parameters": AnswerWithEvidenceOutput.model_json_schema(),
    },
}


class VerifiedClaimOut(BaseModel):
    """经过后端引用校验后的单条结论（供 SSE 与前端展示）。"""

    id: str
    text: str
    evidence_span_ids: List[str] = Field(default_factory=list)
    invalid_evidence_ids: List[str] = Field(default_factory=list)
    confidence: Optional[str] = None
    validation_status: Literal["pending", "validated", "invalid"] = "pending"
    support_status: Literal["supported", "insufficient", "unsupported"] = "supported"
    support_reason: Optional[str] = None
    source_count: int = 0
    is_sample: bool = False
