"""Day 8: 决策事项模板、用户事实、条件核对清单与针对性补问 Schema。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

FactSource = Literal["user_input", "clarified", "document_extracted"]
CheckStatus = Literal["met", "not_met", "insufficient_info", "needs_human"]
EvaluationMode = Literal["programmatic", "ambiguous_human"]
ComparatorType = Literal[
    "numeric",
    "date_window",
    "date_before",
    "enum",
    "rank_enum",
    "boolean",
    "ambiguous",
]


class FactFieldTemplate(BaseModel):
    """领域案例模板中的建议事实字段定义（底层仍存为统一的 Fact 模型）。"""

    key: str
    label: str
    input_type: Literal["text", "number", "date", "select", "boolean"] = "text"
    placeholder: Optional[str] = None
    unit: Optional[str] = None
    options: List[str] = Field(default_factory=list)
    description: Optional[str] = None


class CaseTemplateOut(BaseModel):
    """领域案例模板：仅用于引导事实表单与事项过滤，不绑定专用表结构。"""

    key: str
    name: str
    description: str
    suggested_facts: List[FactFieldTemplate] = Field(default_factory=list)


class FactUpsertIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=120)
    label: Optional[str] = Field(None, max_length=120)
    value: str = Field(..., min_length=1, max_length=1000)
    unit: Optional[str] = Field(None, max_length=32)
    source: FactSource = "user_input"
    evidence_span_id: Optional[str] = Field(None, max_length=64)
    confirmed: bool = True


class FactBatchUpsertIn(BaseModel):
    facts: List[FactUpsertIn] = Field(..., min_length=1, max_length=50)
    auto_recheck: bool = True


class FactOut(BaseModel):
    id: str
    case_id: str
    key: str
    label: Optional[str] = None
    value: str
    unit: Optional[str] = None
    source: FactSource
    evidence_span_id: Optional[str] = None
    confirmed: bool
    created_at: str
    updated_at: str


class UsedFactRef(BaseModel):
    id: str
    key: str
    label: Optional[str] = None
    value: str
    unit: Optional[str] = None
    source: FactSource
    confirmed: bool


class RuleSpecSchema(BaseModel):
    comparator_type: ComparatorType = "ambiguous"
    fact_key: Optional[str] = None
    operator: Optional[Literal["<=", ">=", "<", ">", "==", "!=", "in"]] = None
    threshold_number: Optional[float] = None
    unit: Optional[str] = None
    max_months: Optional[int] = None
    max_days: Optional[int] = None
    reference_date_key: Optional[str] = None
    deadline_date: Optional[str] = None
    allowed_values: List[str] = Field(default_factory=list)
    rank_order: List[str] = Field(default_factory=list)
    min_rank_value: Optional[str] = None
    expected_bool: Optional[bool] = None
    clarification_question: Optional[str] = None
    clarification_options: List[str] = Field(default_factory=list)


class ExtractedRuleItem(BaseModel):
    requirement: str = Field(..., min_length=1)
    premise: Optional[str] = Field(None, description="适用前提或条件范围，如'仅适用于重点项目'")
    required_facts: List[str] = Field(
        default_factory=list,
        description="判断该要求必需的事实键，如 applicant_role / expense_type / purchase_date",
    )
    evidence_span_ids: List[str] = Field(
        default_factory=list,
        description="该规则对应的真实检索片段 ID",
    )
    rule_spec: RuleSpecSchema = Field(default_factory=RuleSpecSchema)


class ExtractChecklistRulesOutput(BaseModel):
    rules: List[ExtractedRuleItem] = Field(default_factory=list)


extract_checklist_rules_tool: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "extract_checklist_rules",
        "description": (
            "从给定文档片段中提取带适用前提的核对要求，并标注所需事实键与比较规则。"
            "明确数值、日期、枚举条件设为对应比较类型；含糊或主观条款必须设为 ambiguous 保留人工判断。"
        ),
        "parameters": ExtractChecklistRulesOutput.model_json_schema(),
    },
}


class ClarificationOut(BaseModel):
    fact_key: str
    label: str
    question: str
    reason: str
    input_type: Literal["text", "number", "date", "select", "boolean"] = "text"
    unit: Optional[str] = None
    options: List[str] = Field(default_factory=list)
    related_check_item_ids: List[str] = Field(default_factory=list)


class CheckItemOut(BaseModel):
    id: str
    case_id: str
    requirement: str
    premise: Optional[str] = None
    status: CheckStatus
    evaluation_mode: EvaluationMode
    evaluation_reason: Optional[str] = None
    required_facts: List[str] = Field(default_factory=list)
    used_facts: Dict[str, UsedFactRef] = Field(default_factory=dict)
    evidence_span_ids: List[str] = Field(default_factory=list)
    evidence_spans: List[Dict[str, Any]] = Field(default_factory=list)
    rule_spec: Dict[str, Any] = Field(default_factory=dict)
    scope_hash: Optional[str] = None
    stale: bool = False
    stale_reason: Optional[str] = None
    stale_at: Optional[str] = None
    human_confirmed: Optional[bool] = None
    confirmation_note: Optional[str] = None
    confirmed_by: Optional[str] = None
    confirmed_at: Optional[str] = None
    created_at: str
    updated_at: str


class CheckItemConfirmIn(BaseModel):
    status: Optional[CheckStatus] = None
    human_confirmed: bool = True
    confirmation_note: Optional[str] = Field(None, max_length=1000)


class ChecklistEvaluateIn(BaseModel):
    focus_query: Optional[str] = Field(None, max_length=500)
    use_llm: bool = True


class ChecklistStateOut(BaseModel):
    case_id: str
    template_key: Optional[str] = None
    scope_hash: str
    has_stale_items: bool = False
    has_stale_claims: bool = False
    facts: List[FactOut] = Field(default_factory=list)
    check_items: List[CheckItemOut] = Field(default_factory=list)
    clarifications: List[ClarificationOut] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)
