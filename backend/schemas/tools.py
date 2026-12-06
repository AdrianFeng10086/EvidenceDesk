"""Day 9: 工具调用工作流 Schema 与安全白名单定义。

核心约束：
- 所有工具入参均设置 `extra="forbid"`，模型传入未声明参数（如 workspace_id、
  document_version_id、include_deleted、deletion_status）会在服务端直接被拒绝。
- `search_evidence` 只接受 `case_id` + `query` (+ `top_k`)，绝不接受模型传入任意空间或版本范围。
- 导出等敏感操作不注册为模型工具，由用户在界面显式触发。
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from schemas.answer import answer_with_evidence_tool
from schemas.checklist import RuleSpecSchema


class SearchEvidenceArgs(BaseModel):
    """按当前 Case 固定范围检索证据片段（严禁传入空间或版本范围参数）。"""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(..., min_length=1, max_length=64, description="当前任务 Case ID")
    query: str = Field(..., min_length=1, max_length=500, description="检索关键词或问题")
    top_k: int = Field(6, ge=1, le=10, description="返回片段数量上限（1~10）")


class ReadSpanArgs(BaseModel):
    """读取当前 Case 范围内单个真实 EvidenceSpan 的全文与前后上下文。"""

    model_config = ConfigDict(extra="forbid")

    span_id: str = Field(..., min_length=1, max_length=64, description="检索返回的真实证据片段 ID")
    include_neighbors: bool = Field(True, description="是否附带同页前后相邻片段")


class RequestFactArgs(BaseModel):
    """当关键事实缺失且无法从原文确定时，向用户发起有针对性的补问。"""

    model_config = ConfigDict(extra="forbid")

    fact_key: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="事实键，如 applicant_role / expense_type / purchase_date",
    )
    question: str = Field(..., min_length=1, max_length=500, description="向用户提出的具体问题")
    reason: str = Field(..., min_length=1, max_length=500, description="为什么需要这项事实")
    input_type: Literal["text", "number", "date", "select", "boolean"] = Field(
        "text", description="建议输入控件类型"
    )
    options: List[str] = Field(default_factory=list, description="可选枚举值列表")
    unit: Optional[str] = Field(None, max_length=32, description="数值单位，如 元/项")


class CompareRequirementsArgs(BaseModel):
    """对当前 Case 范围内的两处证据片段进行结构化条款/数值/前提对比。"""

    model_config = ConfigDict(extra="forbid")

    left_span_id: str = Field(..., min_length=1, max_length=64, description="第一处证据片段 ID")
    right_span_id: str = Field(..., min_length=1, max_length=64, description="第二处证据片段 ID")
    topic: Optional[str] = Field(None, max_length=200, description="对比主题，如 住宿费标准/质保期")


class UpdateChecklistItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement: str = Field(..., min_length=1, max_length=500)
    premise: Optional[str] = Field(None, max_length=500)
    required_facts: List[str] = Field(default_factory=list)
    evidence_span_ids: List[str] = Field(..., min_length=1)
    rule_spec: RuleSpecSchema = Field(default_factory=RuleSpecSchema)


class UpdateChecklistArgs(BaseModel):
    """将从当前 Case 范围内识别出的条件要求写入/更新核对清单（服务端重新校验与评估）。"""

    model_config = ConfigDict(extra="forbid")

    items: List[UpdateChecklistItemArgs] = Field(..., min_length=1, max_length=20)


def _fn_tool(name: str, description: str, model_cls: type[BaseModel]) -> Dict[str, Any]:
    schema = model_cls.model_json_schema()
    schema["additionalProperties"] = False
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": schema,
        },
    }


search_evidence_tool = _fn_tool(
    "search_evidence",
    "按当前 Case 固定范围检索真实证据片段。只接受 case_id、query 与 top_k，不允许指定空间、版本或已删除文档。",
    SearchEvidenceArgs,
)

read_span_tool = _fn_tool(
    "read_span",
    "读取当前 Case 范围内指定 EvidenceSpan 的完整原文及同页前后文，用于确认细节与例外条件。",
    ReadSpanArgs,
)

request_fact_tool = _fn_tool(
    "request_fact",
    "当回答或条件核对缺少用户事实（如负责人角色、费用类型、购买时间）时，向用户发起有针对性的补问并暂停等待补充。",
    RequestFactArgs,
)

compare_requirements_tool = _fn_tool(
    "compare_requirements",
    "对照当前 Case 范围内的两处证据片段（如不同文件、跨空间制度或不同版本条款），提取数值、期限、前提与例外差异。",
    CompareRequirementsArgs,
)

update_checklist_tool = _fn_tool(
    "update_checklist",
    "将已定位到真实证据片段的条件要求写入当前 Case 的核对清单，服务端会结合用户事实自动完成程序比较或标记待补充/待人工判断。",
    UpdateChecklistArgs,
)

WORKFLOW_TOOLS: List[Dict[str, Any]] = [
    search_evidence_tool,
    read_span_tool,
    request_fact_tool,
    compare_requirements_tool,
    update_checklist_tool,
    answer_with_evidence_tool,
]

ALLOWED_AGENT_TOOL_NAMES = frozenset(
    {
        "search_evidence",
        "read_span",
        "request_fact",
        "compare_requirements",
        "update_checklist",
        "answer_with_evidence",
    }
)


class ToolEventRecord(BaseModel):
    """落库的可追溯工具调用事件记录。"""

    seq: int
    step: int
    tool_name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    status: Literal["ok", "blocked", "error"] = "ok"
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    result_summary: Dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = 0
    timestamp: str


class RunTraceOut(BaseModel):
    """单次执行的可追溯完整记录（供审计与排障）。"""

    id: str
    case_id: str
    status: str
    stop_reason: Optional[str] = None
    query: Optional[str] = None
    model_name: Optional[str] = None
    scope_hash: Optional[str] = None
    index_version: Optional[str] = None
    retrieval_log_id: Optional[str] = None
    steps_used: int = 0
    tool_calls_count: int = 0
    tokens_used: int = 0
    duration_ms: int = 0
    stale_reason: Optional[str] = None
    stale_at: Optional[str] = None
    created_at: str
    finished_at: Optional[str] = None
    tool_events: List[ToolEventRecord] = Field(default_factory=list)
    claims: List[Dict[str, Any]] = Field(default_factory=list)
