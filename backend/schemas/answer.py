"""带证据回答（Day 6）与引用校验/支持性检查（Day 7）Schema 定义。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

SupportStatus = Literal[
    "supported",
    "partially_supported",
    "unsupported",
    "needs_human_review",
]
StatementType = Literal["direct", "inferred"]
CitationReasonCode = Literal[
    "VALID",
    "SPAN_NOT_FOUND",
    "VERSION_MISMATCH",
    "OUT_OF_CASE_SCOPE",
    "SOURCE_DELETED",
    "WORKSPACE_DELETED",
    "WORKSPACE_UNAVAILABLE",
    "WORKSPACE_FORBIDDEN",
    "EXCERPT_POSITION_MISMATCH",
    "QUOTE_MISMATCH",
]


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
    statement_type: StatementType = Field(
        "inferred",
        description="direct=原文直接陈述；inferred=模型基于原文综合推断",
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


class SupportCheckOutput(BaseModel):
    """独立受约束支持性检查工具输出。"""

    support_status: SupportStatus = Field(
        ...,
        description=(
            "supported=原文充分支持；partially_supported=仅支持部分内容或忽略了关键前提/例外；"
            "unsupported=原文与结论矛盾或未提及；needs_human_review=存在歧义或需人工判断"
        ),
    )
    statement_type: StatementType = Field(
        ...,
        description="direct=原文直接陈述；inferred=模型综合多处或推理得出",
    )
    support_reason: str = Field(
        ...,
        min_length=1,
        description="可核对的判断理由，必须指出匹配点、缺失点或被忽略的例外条件",
    )
    omitted_conditions: List[str] = Field(
        default_factory=list,
        description="原文存在但结论未提及的前提、限定或例外条件",
    )


support_check_tool: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "report_support_check",
        "description": (
            "严格核对单条结论是否得到所引用原文片段的语义支持。"
            "注意：原文存在不等于结论可靠；若原文包含例外/前提条件而结论遗漏，"
            "不得判定为 supported，应判为 partially_supported 或 needs_human_review。"
        ),
        "parameters": SupportCheckOutput.model_json_schema(),
    },
}


class CitationCheckItem(BaseModel):
    """单条引用的程序校验结果（校验版本、片段 ID、摘录、位置、删除状态与 Case 范围）。"""

    ref_id: str
    resolved_span_id: Optional[str] = None
    valid: bool
    reason_code: CitationReasonCode
    detail: str
    document_version_id: Optional[str] = None
    document_name: Optional[str] = None
    workspace_name: Optional[str] = None
    page: Optional[int] = None


class ClaimSupportOverrideRequest(BaseModel):
    """用户人工修正支持状态的请求体。"""

    support_status: SupportStatus
    reason: Optional[str] = Field(None, max_length=1000)


class VerifiedClaimOut(BaseModel):
    """经过后端引用校验 + 支持性检查后的单条结论（供 SSE 与 API 展示）。"""

    id: str
    text: str
    evidence_span_ids: List[str] = Field(default_factory=list)
    invalid_evidence_ids: List[str] = Field(default_factory=list)
    citation_checks: List[CitationCheckItem] = Field(default_factory=list)
    confidence: Optional[str] = None
    validation_status: Literal["pending", "validated", "invalid"] = "pending"
    support_status: SupportStatus = "needs_human_review"
    effective_support_status: SupportStatus = "needs_human_review"
    support_reason: Optional[str] = None
    statement_type: StatementType = "inferred"
    omitted_conditions: List[str] = Field(default_factory=list)
    human_override_status: Optional[SupportStatus] = None
    human_override_reason: Optional[str] = None
    human_override_by: Optional[str] = None
    human_override_at: Optional[str] = None
    stale: bool = False
    stale_reason: Optional[str] = None
    stale_at: Optional[str] = None
    source_count: int = 0
    is_sample: bool = False
