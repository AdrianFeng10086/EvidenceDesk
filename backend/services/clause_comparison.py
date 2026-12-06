"""Day 10: 条款对照与差异分类引擎。

核心原则：
1. 展示两处条款各自的版本、来源空间、适用对象（subject）、动作/节点（action）和前提（premise）。
2. 明确区分：
   - different_stage_or_scope（适用范围/流程节点不同）：如“校内预审时间”与“上级报送时间”
     是同一流程中的不同节点，绝不能仅因日期不同就被判冲突；“重点项目”与“一般项目”、“经理级”与“普通员工”
     属于适用范围不同。
   - possible_supersession（可能替代）：同文档新旧版本对同一对象/动作改变标准，提示可能替代，
     但绝不单纯按日期或版本号自动覆盖旧文档，须人工确认。
   - conflict_needs_review（存在待核实冲突）：针对同一适用对象存在相反要求（如允许 vs 不得、
     无需发票 vs 必须提供发票）或不同来源对同一对象/同一节点给出矛盾标准。
   - consistent（表述一致或互补）。
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from schemas.comparison_report import (
    ClauseComparisonOut,
    ClausePolarity,
    ClauseProfileOut,
    ComparisonStatus,
)
from services.citation_validator import load_case_scope_sets, validate_span_citation
from services.errors import AppError
from services.support_checker import _extract_number_units

_DATE_RE = re.compile(r"\d{4}\s*[年/-]\s*\d{1,2}\s*[月/-]\s*\d{1,2}\s*日?")

# 明确流程节点/动作词表：不同流程节点日期不同不构成冲突
_STAGE_ACTIONS: List[Tuple[str, Tuple[str, ...]]] = [
    ("校内预审", ("校内预审", "院内预审", "初审")),
    ("申报受理/截止", ("申报截止", "提交截止", "受理截止", "申请截止")),
    ("上级报送", ("上级报送", "向上级报送", "统一报送", "推荐报送")),
    ("形式审查", ("形式审查",)),
    ("专家评审", ("专家评审",)),
    ("部门审批", ("部门审批", "直属上级审核")),
    ("财务审核", ("财务审核",)),
    ("支付打款", ("工作日内支付", "支付")),
    ("响应时限", ("小时内响应", "响应时间")),
    ("维修时长", ("工作日内完成", "维修时长", "等待配件")),
    ("延保购买", ("延保",)),
    ("保修期限", ("质保期", "保修期", "免费维修", "包修")),
    ("住宿费标准", ("住宿费", "住宿标准", "每晚不超过", "每人每天")),
    ("餐补标准", ("餐补",)),
    ("通讯费补贴", ("通讯费", "手机补贴")),
    ("业务招待费", ("业务招待费", "招待费")),
    ("办公费审批", ("办公费",)),
    ("发票要求", ("发票",)),
    ("跨年报销", ("跨年报销", "上一年度费用")),
    ("申报资格", ("申请人", "职称", "年龄", "在编在岗", "主持", "申报新的", "不得申报")),
]

# 明确适用对象词表：对象不同时判定为适用范围不同
_SUBJECT_PATTERNS: List[Tuple[str, Tuple[str, ...]]] = [
    ("重点项目申请人", ("重点项目申请人", "重点项目")),
    ("一般项目申请人", ("一般项目",)),
    ("青年项目申请人", ("青年项目",)),
    ("经理级及以上员工", ("经理级及以上", "经理级")),
    ("普通员工", ("普通员工",)),
    ("一线城市差旅", ("一线城市",)),
    ("二线城市差旅", ("二线城市",)),
    ("企业客户", ("企业客户",)),
    ("普通客户", ("普通客户", "个人客户")),
    ("主机", ("主机", "整机")),
    ("电池", ("电池",)),
    ("屏幕", ("屏幕",)),
    ("易损件/配件", ("易损件", "耗材", "配件")),
    ("工作日服务", ("非工作日",)),  # 先匹配非工作日
    ("在研未结题人员", ("在研项目", "未结题")),
    ("有违规记录人员", ("违规记录",)),
    ("紧急采购", ("紧急采购",)),
    ("标准服务", ("标准服务",)),
    ("高级服务", ("高级服务",)),
]

_PREMISE_RE = re.compile(
    r"((?:仅适用于|仅限|适用于|不含|不包括|除外|在[^，,。]{2,14}时|超过[^，,。]{2,12}|低于[^，,。]{2,12}|(?:\d+\s*元(?:以内|以上|至\s*\d+\s*元)))[^。！？；;\n]{0,30})"
)

_NEGATIVE_RE = re.compile(
    r"(不得|禁止|不予|不可|不能|不承担|不在保修范围|不再受理|不可报销|不含|不包括|除外|不适用|不进入)"
)
_POSITIVE_RE = re.compile(
    r"(可以|允许|可事后|免费维修|免费更换|可报销|实报实销|无需发票|不设年龄限制|具有同等效力|享有|支持|覆盖)"
)
_MANDATORY_RE = re.compile(r"(必须|须为|须在|须提供|应当|应于|需事前审批|需提供)")

STATUS_LABELS: dict[ComparisonStatus, str] = {
    "different_stage_or_scope": "适用范围/流程节点不同",
    "possible_supersession": "可能替代（不自动覆盖，需人工确认）",
    "conflict_needs_review": "存在待核实冲突",
    "consistent": "表述一致或互补",
}


def _extract_action(text: str) -> str:
    for label, keywords in _STAGE_ACTIONS:
        if any(k in text for k in keywords):
            return label
    return "一般规定"


def _extract_subject(text: str) -> str:
    # 特殊区分“非工作日”与“工作日”
    if "非工作日" in text:
        return "非工作日服务"
    if "工作日" in text and "响应" in text:
        return "工作日服务"
    if "紧急问题" in text:
        return "紧急问题（企业客户）"
    if "简单问题" in text:
        return "简单问题维修"
    if "复杂问题" in text:
        return "复杂问题维修"

    for label, keywords in _SUBJECT_PATTERNS:
        if label == "工作日服务":
            continue
        if any(k in text for k in keywords):
            return label

    # 回退：取冒号前的主语短语（如“校内预审时间：...”）
    m = re.match(r"^\s*(?:\d+[.、．]\s*)?([^：:\n]{2,18})[：:]", text or "")
    if m:
        return m.group(1).strip()
    return "通用适用对象"


def _extract_premise(text: str, applicable_scope: Optional[str]) -> Optional[str]:
    matches = [m.group(1).strip("（）() ，,;；。") for m in _PREMISE_RE.finditer(text or "")]
    if matches:
        return "；".join(dict.fromkeys(matches[:2]))
    if applicable_scope:
        return applicable_scope
    return None


def _extract_polarity(text: str) -> ClausePolarity:
    has_neg = bool(_NEGATIVE_RE.search(text or ""))
    has_pos = bool(_POSITIVE_RE.search(text or ""))
    has_mand = bool(_MANDATORY_RE.search(text or ""))
    if has_neg and not has_pos:
        return "negative"
    if has_pos and not has_neg:
        return "positive"
    if has_mand and not has_neg:
        return "mandatory"
    if has_neg and has_pos:
        # 例如“无需发票” vs “必须提供发票” / “可报销，但除外”
        if "无需" in text or "不设" in text:
            return "positive"
        return "negative"
    return "neutral"


def _normalize_date_str(raw: str) -> str:
    return re.sub(r"\s+", "", raw)


def build_clause_profile(
    *,
    span_id: str,
    document_id: str,
    document_version_id: str,
    document_name: str,
    file_name: str,
    file_version: int,
    workspace_id: str,
    workspace_name: str,
    page: int,
    applicable_scope: Optional[str],
    text: str,
    bboxes: list,
) -> ClauseProfileOut:
    dates = [_normalize_date_str(m.group(0)) for m in _DATE_RE.finditer(text or "")]
    nums = [f"{v}{u}" for v, u in _extract_number_units(text or "")]
    return ClauseProfileOut(
        span_id=span_id,
        document_id=document_id,
        document_version_id=document_version_id,
        document_name=document_name,
        file_name=file_name,
        file_version=file_version,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        page=page,
        applicable_scope=applicable_scope,
        subject=_extract_subject(text),
        action=_extract_action(text),
        premise=_extract_premise(text, applicable_scope),
        polarity=_extract_polarity(text),
        extracted_dates=dates,
        extracted_numbers=nums,
        text=text,
        bboxes=bboxes or [],
    )


def _is_opposite_requirement(left: ClauseProfileOut, right: ClauseProfileOut) -> bool:
    """判断两处条款是否存在相反要求（允许/无需 vs 禁止/不得/必须）。"""
    pair = {left.polarity, right.polarity}
    if pair == {"positive", "negative"} or pair == {"mandatory", "negative"}:
        return True
    # 特殊互补反转：“无需发票” vs “必须提供发票”
    if ("无需" in left.text and _MANDATORY_RE.search(right.text)) or (
        "无需" in right.text and _MANDATORY_RE.search(left.text)
    ):
        return True
    if ("不设" in left.text and "不超过" in right.text) or (
        "不设" in right.text and "不超过" in left.text
    ):
        return True
    return False


def _distinct_workflow_stages(left_action: str, right_action: str) -> bool:
    stage_group = {
        "校内预审",
        "申报受理/截止",
        "上级报送",
        "形式审查",
        "专家评审",
        "部门审批",
        "财务审核",
        "支付打款",
    }
    return (
        left_action in stage_group
        and right_action in stage_group
        and left_action != right_action
    )


def classify_clause_comparison(
    left: ClauseProfileOut,
    right: ClauseProfileOut,
    *,
    topic: Optional[str] = None,
) -> ClauseComparisonOut:
    """对两处条款进行结构化对比与差异分类，绝不单纯按日期新旧覆盖旧文档。"""
    same_doc = left.document_id == right.document_id
    same_ver = left.document_version_id == right.document_version_id
    same_ws = left.workspace_id == right.workspace_id

    if same_doc and not same_ver:
        comparison_kind = "version_diff"
    elif not same_ws:
        comparison_kind = "cross_workspace_diff"
    elif same_doc and same_ver:
        comparison_kind = "same_document_diff"
    else:
        comparison_kind = "cross_document_diff"

    differences: List[str] = []
    if left.workspace_id != right.workspace_id:
        differences.append(
            f"来源空间不同：{left.workspace_name} vs {right.workspace_name}"
        )
    if same_doc and not same_ver:
        differences.append(
            f"版本不同：{left.document_name} v{left.file_version} vs v{right.file_version}"
        )
    if left.subject != right.subject:
        differences.append(f"适用对象不同：「{left.subject}」vs「{right.subject}」")
    if left.action != right.action:
        differences.append(f"动作/流程节点不同：「{left.action}」vs「{right.action}」")
    if (left.premise or "") != (right.premise or ""):
        differences.append(
            f"前提/限定条件不同：「{left.premise or '无'}」vs「{right.premise or '无'}」"
        )
    if set(left.extracted_dates) != set(right.extracted_dates):
        differences.append(
            f"日期差异：{left.extracted_dates or ['无']} vs {right.extracted_dates or ['无']}"
        )
    if set(left.extracted_numbers) != set(right.extracted_numbers):
        differences.append(
            f"数值/期限差异：{left.extracted_numbers or ['无']} vs {right.extracted_numbers or ['无']}"
        )

    status: ComparisonStatus
    rationale: str

    # 1. 同一流程中的不同时间节点（如“校内预审时间” vs “上级报送时间”）-> 绝不仅因日期不同判冲突！
    if _distinct_workflow_stages(left.action, right.action):
        status = "different_stage_or_scope"
        rationale = (
            f"两处条款分别对应流程中的不同节点（{left.action} vs {right.action}），"
            "属于顺序衔接的不同时间/审批节点，不会仅因日期不同判定为冲突。"
        )
    # 2. 适用对象明确不同（如重点项目 vs 一般项目、经理级 vs 普通员工、主机 vs 电池）-> 适用范围不同
    elif (
        left.subject != right.subject
        and left.subject != "通用适用对象"
        and right.subject != "通用适用对象"
    ):
        status = "different_stage_or_scope"
        rationale = (
            f"两处条款针对不同的适用对象（{left.subject} vs {right.subject}），"
            "属于适用范围不同，并行有效而非直接冲突。"
        )
    # 3. 同一适用对象存在相反要求 -> 存在待核实冲突
    elif _is_opposite_requirement(left, right):
        status = "conflict_needs_review"
        rationale = (
            f"针对适用对象「{left.subject}」，两处条款存在相反或互斥要求"
            f"（{left.document_name} v{left.file_version} 与 {right.document_name} v{right.file_version}），"
            "已标记为存在待核实冲突，请人工核实效力层级与适用例外。"
        )
    # 4. 同一文档不同版本对同一对象/动作改变数值或日期 -> 可能替代（禁止自动覆盖旧文档）
    elif same_doc and not same_ver and (
        set(left.extracted_numbers) != set(right.extracted_numbers)
        or set(left.extracted_dates) != set(right.extracted_dates)
        or left.text.strip() != right.text.strip()
    ):
        status = "possible_supersession"
        rationale = (
            f"属于同一文档《{left.document_name}》的不同版本（v{left.file_version} 与 v{right.file_version}），"
            "对同一适用对象与动作的标准发生变化，标记为「可能替代」；"
            "系统不会仅按日期或版本号自动覆盖旧文档，请人工确认实际生效版本。"
        )
    # 5. 不同文档对同一对象+同一动作给出矛盾数值/日期 -> 存在待核实冲突（不按日期自动覆盖）
    elif not same_doc and (
        set(left.extracted_numbers) != set(right.extracted_numbers)
        or set(left.extracted_dates) != set(right.extracted_dates)
    ):
        # 若前提明确不同（如企业客户 vs 普通客户、紧急采购 vs 常规采购），则仍为适用范围不同
        if left.premise and right.premise and left.premise != right.premise:
            status = "different_stage_or_scope"
            rationale = (
                f"虽然标准数值或日期不同，但两处条款的前提条件不同（{left.premise} vs {right.premise}），"
                "判定为适用范围不同。"
            )
        else:
            status = "conflict_needs_review"
            rationale = (
                f"不同文档（{left.document_name} 与 {right.document_name}）对同一适用对象「{left.subject}」"
                f"与动作「{left.action}」给出了不同数值或日期标准；系统不会单纯按日期新旧覆盖旧文档，请人工核实。"
            )
    else:
        status = "consistent"
        rationale = "两处条款在适用对象、动作与核心要求上一致或互补，未发现直接冲突。"

    return ClauseComparisonOut(
        topic=topic or f"{left.action}对照",
        comparison_kind=comparison_kind,
        comparison_status=status,
        status_label=STATUS_LABELS[status],
        auto_overwrite_disabled=True,
        rationale=rationale,
        differences=differences,
        left=left,
        right=right,
    )


def compare_case_clause_spans(
    db: Session,
    *,
    case_id: str,
    principal_id: str,
    left_span_id: str,
    right_span_id: str,
    topic: Optional[str] = None,
) -> ClauseComparisonOut:
    """校验两处片段均属于当前 Case 范围与同一所有者后，输出结构化条款对照结果。"""
    allowed_v, allowed_d = load_case_scope_sets(db, case_id)

    l_chk, l_loaded = validate_span_citation(
        db,
        ref_id=left_span_id,
        span_id=left_span_id,
        case_id=case_id,
        principal_id=principal_id,
        allowed_version_ids=allowed_v,
        allowed_doc_ids=allowed_d,
    )
    if not l_chk.valid or l_loaded is None:
        raise AppError(
            f"左侧条款片段无效：{l_chk.detail}",
            code=l_chk.reason_code,
            status_code=400,
        )

    r_chk, r_loaded = validate_span_citation(
        db,
        ref_id=right_span_id,
        span_id=right_span_id,
        case_id=case_id,
        principal_id=principal_id,
        allowed_version_ids=allowed_v,
        allowed_doc_ids=allowed_d,
    )
    if not r_chk.valid or r_loaded is None:
        raise AppError(
            f"右侧条款片段无效：{r_chk.detail}",
            code=r_chk.reason_code,
            status_code=400,
        )

    l_span, l_ver, l_doc, l_ws = l_loaded
    r_span, r_ver, r_doc, r_ws = r_loaded

    left_profile = build_clause_profile(
        span_id=l_span.id,
        document_id=l_doc.id,
        document_version_id=l_ver.id,
        document_name=l_doc.display_name or l_ver.file_name,
        file_name=l_ver.file_name,
        file_version=l_ver.version,
        workspace_id=l_ws.id,
        workspace_name=l_ws.name,
        page=l_span.page,
        applicable_scope=l_ver.applicable_scope,
        text=l_span.text,
        bboxes=l_span.bboxes or [],
    )
    right_profile = build_clause_profile(
        span_id=r_span.id,
        document_id=r_doc.id,
        document_version_id=r_ver.id,
        document_name=r_doc.display_name or r_ver.file_name,
        file_name=r_ver.file_name,
        file_version=r_ver.version,
        workspace_id=r_ws.id,
        workspace_name=r_ws.name,
        page=r_span.page,
        applicable_scope=r_ver.applicable_scope,
        text=r_span.text,
        bboxes=r_span.bboxes or [],
    )
    return classify_clause_comparison(left_profile, right_profile, topic=topic)
