"""Day 10: 条款对照与自包含 HTML/JSON 报告导出 Schema。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

ComparisonStatus = Literal[
    "different_stage_or_scope",
    "possible_supersession",
    "conflict_needs_review",
    "consistent",
]
ClausePolarity = Literal["positive", "negative", "mandatory", "neutral"]


class ClauseProfileOut(BaseModel):
    """单侧条款的结构化画像：版本、来源空间、适用对象、动作/节点、前提、极性与摘录。"""

    span_id: str
    document_id: str
    document_version_id: str
    document_name: str
    file_name: str
    file_version: int
    workspace_id: str
    workspace_name: str
    page: int
    applicable_scope: Optional[str] = None
    subject: str
    action: str
    premise: Optional[str] = None
    polarity: ClausePolarity = "neutral"
    extracted_dates: List[str] = Field(default_factory=list)
    extracted_numbers: List[str] = Field(default_factory=list)
    text: str
    bboxes: List[Dict[str, Any]] = Field(default_factory=list)


class ClauseCompareRequest(BaseModel):
    left_span_id: str = Field(..., min_length=1, max_length=64)
    right_span_id: str = Field(..., min_length=1, max_length=64)
    topic: Optional[str] = Field(None, max_length=200)


class ClauseComparisonOut(BaseModel):
    topic: str
    comparison_kind: Literal[
        "version_diff", "cross_workspace_diff", "cross_document_diff", "same_document_diff"
    ]
    comparison_status: ComparisonStatus
    status_label: str
    auto_overwrite_disabled: bool = True
    rationale: str
    differences: List[str] = Field(default_factory=list)
    left: ClauseProfileOut
    right: ClauseProfileOut


class ReportCreateRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=240)
    is_demo_data: bool = False
    demo_notice: Optional[str] = Field(None, max_length=500)
    comparisons: List[ClauseComparisonOut] = Field(default_factory=list)


class ReportEvidenceEntry(BaseModel):
    """自包含报告证据条目：脱离系统仍保留文件名、来源空间、版本、页码、摘录与导出时/当前状态。"""

    span_id: str
    workspace_id: str
    workspace_name: str
    document_id: str
    document_version_id: str
    document_name: str
    file_name: str
    file_version: int
    page: int
    text: str
    source_status_at_export: str
    current_source_status: str
    source_deleted_after_export: bool = False
    in_system_link: str


class ReportSnapshotSummaryOut(BaseModel):
    id: str
    case_id: Optional[str] = None
    title: str
    is_demo_data: bool = False
    scope_hash: Optional[str] = None
    created_at: str
    claims_count: int = 0
    evidence_count: int = 0
    check_items_count: int = 0
    pending_count: int = 0
    comparisons_count: int = 0


class ReportSnapshotOut(BaseModel):
    id: str
    case_id: Optional[str] = None
    owner_id: str
    title: str
    is_demo_data: bool = False
    demo_notice: Optional[str] = None
    scope_hash: Optional[str] = None
    exported_at: str
    case_meta: Dict[str, Any] = Field(default_factory=dict)
    scope_snapshot: Dict[str, Any] = Field(default_factory=dict)
    run_snapshot: Optional[Dict[str, Any]] = None
    claims: List[Dict[str, Any]] = Field(default_factory=list)
    evidences: List[ReportEvidenceEntry] = Field(default_factory=list)
    facts: List[Dict[str, Any]] = Field(default_factory=list)
    check_items: List[Dict[str, Any]] = Field(default_factory=list)
    pending_confirmations: List[Dict[str, Any]] = Field(default_factory=list)
    comparisons: List[ClauseComparisonOut] = Field(default_factory=list)
