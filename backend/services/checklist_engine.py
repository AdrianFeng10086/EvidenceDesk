"""Day 8: 条件核对清单、带前提规则提取、程序化比较、针对性补问与事实/范围失效引擎。

设计要点：
- 使用统一的 Fact / CheckItem 模型同时服务项目申报、费用报销、服务保修及通用场景；
  领域名称仅作为案例模板（推荐表单字段）和列表过滤条件。
- 缺少负责人角色（applicant_role）、费用类型（expense_type）、购买时间（purchase_date）等
  必需事实时，绝不擅自判定 met/not_met，一律标记 insufficient_info 并生成针对性补问卡。
- 明确数值、日期窗口、枚举/职级序列条件由程序确定性比较；含糊条款保留 needs_human 人工判断。
- 补充或修改事实后，旧的 Run/Claim 与受影响结论立即失效，并按新事实重新核对 CheckItem。
- 修改 Case 检索范围后，旧 Claim 和 CheckItem 统一标记 stale，必须重新执行提取核对。
"""

from __future__ import annotations

import calendar
import json
import os
import re
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import (
    Case,
    CheckItem,
    Claim,
    Document,
    DocumentVersion,
    EvidenceSpan,
    Fact,
    Run,
    Workspace,
    new_id,
    utcnow,
)
from schemas.checklist import (
    CaseTemplateOut,
    CheckItemOut,
    ChecklistStateOut,
    CheckStatus,
    ClarificationOut,
    EvaluationMode,
    ExtractChecklistRulesOutput,
    ExtractedRuleItem,
    FactFieldTemplate,
    FactOut,
    RuleSpecSchema,
    UsedFactRef,
    extract_checklist_rules_tool,
)
from services.access import Principal
from services.cases import compute_scope_hash, load_scope_entries
from services.citation_validator import load_case_scope_sets, validate_span_citation
from services.llm import default_params, get_async_llm_client, llm_model

# ---------------------------------------------------------------------------
# 案例模板与事实字典（仅作引导模板与补问文案，不绑定专用模型）
# ---------------------------------------------------------------------------

FACT_METADATA: Dict[str, Dict[str, Any]] = {
    "applicant_role": {
        "label": "负责人角色/职称",
        "input_type": "select",
        "options": ["助教", "讲师", "工程师", "副教授", "高级工程师", "教授", "研究员"],
        "question": "请问项目负责人（申请人）当前的职称或角色是什么？",
    },
    "project_type": {
        "label": "申报项目类别",
        "input_type": "select",
        "options": ["一般项目", "重点项目", "青年项目"],
        "question": "请问本次拟申报的项目类别是什么？",
    },
    "recent_projects_count": {
        "label": "近三年省级及以上项目数",
        "input_type": "number",
        "unit": "项",
        "question": "请问申请人近三年主持或参与的省级及以上项目有几项？",
    },
    "matching_fund_ratio": {
        "label": "单位配套经费比例",
        "input_type": "number",
        "unit": "倍",
        "question": "请问依托单位承诺提供的配套经费与资助经费比例是多少（如 1 表示 1:1）？",
    },
    "expense_type": {
        "label": "费用类型",
        "input_type": "select",
        "options": ["差旅住宿费", "市内交通费", "餐费补贴", "业务招待费", "办公采购费", "私自绕道费用"],
        "question": "请问本次报销的具体费用类型是什么？",
    },
    "city_tier": {
        "label": "出差城市级别",
        "input_type": "select",
        "options": ["一线城市", "二线城市", "其他城市"],
        "question": "请问本次差旅住宿所在的城市级别是什么？",
    },
    "daily_amount": {
        "label": "单日金额",
        "input_type": "number",
        "unit": "元",
        "question": "请问每人每天的实际费用金额是多少（元）？",
    },
    "has_invoice": {
        "label": "是否具备合规发票",
        "input_type": "boolean",
        "options": ["是", "否"],
        "question": "请问是否已取得真实合规的增值税发票？",
    },
    "component_type": {
        "label": "报修部件类型",
        "input_type": "select",
        "options": ["主机整机", "核心部件", "易损件/耗材", "外观件"],
        "question": "请问本次申请保修或服务的部件属于哪一类？",
    },
    "purchase_date": {
        "label": "购买/签收日期",
        "input_type": "date",
        "question": "请问设备的购买或签收日期是哪一天（YYYY-MM-DD）？",
    },
    "claim_date": {
        "label": "申请服务日期",
        "input_type": "date",
        "question": "请问提出保修或退换申请的日期是哪一天（YYYY-MM-DD）？",
    },
    "damage_cause": {
        "label": "故障原因",
        "input_type": "select",
        "options": ["正常使用故障", "人为损坏", "私自拆修", "不可抗力"],
        "question": "请问设备故障的产生原因属于哪一种情况？",
    },
}

CASE_TEMPLATES: List[CaseTemplateOut] = [
    CaseTemplateOut(
        key="project_application",
        name="项目申报核对",
        description="核对项目负责人职称/角色、近三年课题经历、配套经费比例及限项条件。",
        suggested_facts=[
            FactFieldTemplate(
                key="project_type",
                label="申报项目类别",
                input_type="select",
                options=FACT_METADATA["project_type"]["options"],
            ),
            FactFieldTemplate(
                key="applicant_role",
                label="负责人角色/职称",
                input_type="select",
                options=FACT_METADATA["applicant_role"]["options"],
            ),
            FactFieldTemplate(
                key="recent_projects_count",
                label="近三年省级及以上项目数",
                input_type="number",
                unit="项",
                placeholder="例如：1",
            ),
            FactFieldTemplate(
                key="matching_fund_ratio",
                label="单位配套经费比例",
                input_type="number",
                unit="倍",
                placeholder="例如：1.0（代表 1:1）",
            ),
        ],
    ),
    CaseTemplateOut(
        key="expense_reimbursement",
        name="费用报销核对",
        description="核对费用类型、城市级别、每日住宿/餐补上限、发票合规性与除外条款。",
        suggested_facts=[
            FactFieldTemplate(
                key="expense_type",
                label="费用类型",
                input_type="select",
                options=FACT_METADATA["expense_type"]["options"],
            ),
            FactFieldTemplate(
                key="city_tier",
                label="出差城市级别",
                input_type="select",
                options=FACT_METADATA["city_tier"]["options"],
            ),
            FactFieldTemplate(
                key="daily_amount",
                label="单日金额",
                input_type="number",
                unit="元",
                placeholder="例如：550",
            ),
            FactFieldTemplate(
                key="has_invoice",
                label="是否具备合规发票",
                input_type="select",
                options=["是", "否"],
            ),
        ],
    ),
    CaseTemplateOut(
        key="warranty_service",
        name="服务与保修核对",
        description="核对购买/签收时间、申请日期、部件类别与免责情形是否在保修期内。",
        suggested_facts=[
            FactFieldTemplate(
                key="component_type",
                label="报修部件类型",
                input_type="select",
                options=FACT_METADATA["component_type"]["options"],
            ),
            FactFieldTemplate(
                key="purchase_date",
                label="购买/签收日期",
                input_type="date",
            ),
            FactFieldTemplate(
                key="claim_date",
                label="申请服务日期",
                input_type="date",
            ),
            FactFieldTemplate(
                key="damage_cause",
                label="故障原因",
                input_type="select",
                options=FACT_METADATA["damage_cause"]["options"],
            ),
        ],
    ),
    CaseTemplateOut(
        key="general",
        name="通用规则核查",
        description="适用于任意制度、合同或规范文件的条件提取与事实核对。",
        suggested_facts=[],
    ),
]


def list_case_templates() -> List[CaseTemplateOut]:
    return CASE_TEMPLATES


# ---------------------------------------------------------------------------
# 含糊条款识别与确定性规则抽取
# ---------------------------------------------------------------------------

_AMBIGUOUS_RE = re.compile(
    r"(合理|原则上|视情况|视具体情况|重大|适当|特殊情况|情节严重|必要时|酌情|另行商议|从严|从宽)"
)
_SENTENCE_RE = re.compile(r"[^。！？；;\n]+[。！？；;\n]*")

_TITLE_RANK_ORDER = [
    "助教",
    "讲师",
    "工程师",
    "副教授",
    "高级工程师",
    "副研究员",
    "教授",
    "研究员",
]


def is_ambiguous_clause(text: str) -> bool:
    return bool(_AMBIGUOUS_RE.search(text or ""))


def _detect_premise(sentence: str, section_title: Optional[str] = None) -> Optional[str]:
    context = f"{section_title or ''} {sentence}"
    if "重点项目" in context:
        return "仅适用于重点项目"
    if "青年项目" in context:
        return "仅适用于青年项目"
    if "一般项目" in context:
        return "仅适用于一般项目"
    if "一线城市" in sentence:
        return "适用于一线城市差旅住宿"
    if "二线城市" in sentence:
        return "适用于二线城市差旅住宿"
    if "易损件" in sentence or "耗材" in sentence:
        return "适用于易损件/耗材"
    if "主机" in sentence or "整机" in sentence:
        return "适用于主机整机"
    m = re.search(r"((?:仅适用于|仅限|对?于[^，,。]{2,18}的?情况))", sentence)
    if m:
        return m.group(1).strip()
    return None


def _ensure_mandatory_domain_facts(requirement: str, premise: Optional[str], facts: List[str]) -> List[str]:
    """防擅自判定护栏：凡涉及职称/负责人、费用报销、保修期限的规则，必须声明对应核心事实键。"""
    combined = f"{premise or ''} {requirement}"
    ordered = list(dict.fromkeys(facts))

    if any(k in combined for k in ("职称", "负责人", "申请人", "副教授", "教授", "讲师", "研究员")):
        if "applicant_role" not in ordered and not any(
            k in combined for k in ("项目经历", "科研项目", "省级")
        ):
            ordered.insert(0, "applicant_role")
    if "重点项目" in combined and "project_type" not in ordered:
        ordered.insert(0, "project_type")

    if any(k in combined for k in ("报销", "住宿", "差旅", "餐费", "交通费", "招待费", "发票")):
        if "expense_type" not in ordered:
            ordered.insert(0, "expense_type")
    if any(k in combined for k in ("一线城市", "二线城市")) and "city_tier" not in ordered:
        ordered.append("city_tier")

    if any(k in combined for k in ("质保", "保修", "包修", "退换", "签收之日起", "购买之日起")):
        if "purchase_date" not in ordered:
            ordered.insert(0, "purchase_date")
    return ordered


def extract_rules_deterministic(
    spans: Sequence[Tuple[EvidenceSpan, Optional[str]]]
) -> List[ExtractedRuleItem]:
    """从范围内片段确定性提取带前提的核对项（离线可用，并作为模型提取的补充/回退）。"""
    extracted: List[ExtractedRuleItem] = []
    seen_req: set[str] = set()

    for span, section_title in spans:
        for m in _SENTENCE_RE.finditer(span.text or ""):
            sent = m.group(0).strip()
            if len(sent) < 6:
                continue
            # 跳过纯章节标题
            if re.match(r"^(?:[一二三四五六七八九十]+、|第[一二三四五六七八九十\d]+[章节])\s*\S+$", sent) and len(sent) < 28:
                continue

            premise = _detect_premise(sent, section_title)
            norm_key = re.sub(r"\s+", "", sent)
            if norm_key in seen_req:
                continue

            # 1) 含糊/主观条款 -> 保留人工判断，但仍要求对应领域基础事实已填写
            if is_ambiguous_clause(sent):
                req_facts = _ensure_mandatory_domain_facts(sent, premise, [])
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(comparator_type="ambiguous"),
                    )
                )
                seen_req.add(norm_key)
                continue

            # 2) 职称/角色序列条件（如“副教授及以上职称”）
            m_role = re.search(r"(助教|讲师|工程师|副教授|高级工程师|副研究员|教授|研究员)及以上", sent)
            if m_role:
                min_role = m_role.group(1)
                req_facts = _ensure_mandatory_domain_facts(
                    sent, premise, ["applicant_role"]
                )
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(
                            comparator_type="rank_enum",
                            fact_key="applicant_role",
                            operator=">=",
                            rank_order=_TITLE_RANK_ORDER,
                            min_rank_value=min_role,
                        ),
                    )
                )
                seen_req.add(norm_key)
                continue

            # 3) 保修期/有效期限（月/天/年，如“24 个月”“30 天”）
            if any(k in sent for k in ("质保", "保修", "包修", "退换", "有效期")):
                m_dur = re.search(r"(\d+)\s*(个月|月|年|天|日)", sent)
                if m_dur:
                    val = int(m_dur.group(1))
                    unit = m_dur.group(2)
                    max_months = val * 12 if unit == "年" else (val if unit in ("个月", "月") else None)
                    max_days = val if unit in ("天", "日") else None
                    req_facts = ["purchase_date", "claim_date"]
                    if any(k in sent for k in ("主机", "整机", "易损件", "核心部件")):
                        req_facts.insert(0, "component_type")
                    req_facts = _ensure_mandatory_domain_facts(sent, premise, req_facts)
                    extracted.append(
                        ExtractedRuleItem(
                            requirement=sent,
                            premise=premise,
                            required_facts=req_facts,
                            evidence_span_ids=[span.id],
                            rule_spec=RuleSpecSchema(
                                comparator_type="date_window",
                                fact_key="purchase_date",
                                reference_date_key="claim_date",
                                operator="<=",
                                max_months=max_months,
                                max_days=max_days,
                                unit=unit,
                            ),
                        )
                    )
                    seen_req.add(norm_key)
                    continue

            # 4) 金额/标准上限（如“不超过 600 元”“上限 500 元”）
            m_amt = re.search(
                r"(?:不超过|上限为?|最高不超过|不高于|限额为?|标准为?(?:每人每天)?)\s*(\d+(?:\.\d+)?)\s*元",
                sent,
            )
            if m_amt:
                limit_val = float(m_amt.group(1))
                req_facts = _ensure_mandatory_domain_facts(
                    sent, premise, ["expense_type", "daily_amount"]
                )
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(
                            comparator_type="numeric",
                            fact_key="daily_amount",
                            operator="<=",
                            threshold_number=limit_val,
                            unit="元",
                        ),
                    )
                )
                seen_req.add(norm_key)
                continue

            # 5) 配套经费比例（如“1:1 比例提供配套经费”）
            m_ratio = re.search(r"(\d+(?:\.\d+)?)\s*[:：]\s*(\d+(?:\.\d+)?)\s*.*配套经费", sent)
            if m_ratio:
                num = float(m_ratio.group(1))
                den = float(m_ratio.group(2)) or 1.0
                ratio = round(num / den, 4)
                req_facts = _ensure_mandatory_domain_facts(
                    sent, premise, ["matching_fund_ratio"]
                )
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(
                            comparator_type="numeric",
                            fact_key="matching_fund_ratio",
                            operator=">=",
                            threshold_number=ratio,
                            unit="倍",
                        ),
                    )
                )
                seen_req.add(norm_key)
                continue

            # 6) 近三年项目数量（如“近三年须主持省级科研项目” / “至少 1 项”）
            if "近三年" in sent and "项目" in sent:
                m_cnt = re.search(r"(\d+)\s*项", sent)
                min_cnt = float(m_cnt.group(1)) if m_cnt else 1.0
                req_facts = _ensure_mandatory_domain_facts(
                    sent, premise, ["recent_projects_count"]
                )
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(
                            comparator_type="numeric",
                            fact_key="recent_projects_count",
                            operator=">=",
                            threshold_number=min_cnt,
                            unit="项",
                        ),
                    )
                )
                seen_req.add(norm_key)
                continue

            # 7) 发票/凭证要求
            if "发票" in sent and any(k in sent for k in ("须", "需", "必须", "凭", "无合规发票")):
                req_facts = _ensure_mandatory_domain_facts(
                    sent, premise, ["expense_type", "has_invoice"]
                )
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(
                            comparator_type="boolean",
                            fact_key="has_invoice",
                            operator="==",
                            expected_bool=True,
                        ),
                    )
                )
                seen_req.add(norm_key)
                continue

            # 8) 免责/人为损坏除外要求
            if any(k in sent for k in ("人为损坏", "私自拆修", "不在保修范围", "不予保修")):
                req_facts = _ensure_mandatory_domain_facts(
                    sent, premise, ["purchase_date", "damage_cause"]
                )
                extracted.append(
                    ExtractedRuleItem(
                        requirement=sent,
                        premise=premise,
                        required_facts=req_facts,
                        evidence_span_ids=[span.id],
                        rule_spec=RuleSpecSchema(
                            comparator_type="enum",
                            fact_key="damage_cause",
                            operator="in",
                            allowed_values=["正常使用故障"],
                        ),
                    )
                )
                seen_req.add(norm_key)
                continue

    return extracted


_EXTRACT_PROMPT = """你是有据工作台的规则核对提取器。
请从提供的文档片段中提取需要核对的规则要求，并通过调用 `extract_checklist_rules` 工具输出：
1. 每条规则必须绑定真实的 `evidence_span_ids`（严禁虚构 ID），并提取适用前提 `premise`（如“仅适用于重点项目”“适用于一线城市差旅住宿”）。
2. `required_facts` 优先使用标准事实键：
   - 申报类：project_type, applicant_role, recent_projects_count, matching_fund_ratio
   - 报销类：expense_type, city_tier, daily_amount, has_invoice
   - 保修类：component_type, purchase_date, claim_date, damage_cause
   - 其他自定义键请用清晰的英文 snake_case，并在 rule_spec.clarification_question 中给出中文补问句。
3. 明确数值（<=/>=/==）、日期期限（max_months/max_days/deadline_date）、职级序列（rank_enum）、枚举（enum）、布尔（boolean）条件请填写对应的 `rule_spec`。
4. 凡含糊、主观或需人工裁量的条款（如“合理范围”“视情况而定”“情节严重”“原则上”），`comparator_type` 必须设为 `ambiguous` 保留人工判断。"""


async def extract_rules_from_scope(
    db: Session,
    *,
    case: Case,
    principal: Principal,
    use_llm: bool = True,
) -> List[ExtractedRuleItem]:
    """从当前 Case 固定范围内的活跃文档片段提取核对项，并强制校验证据引用。"""
    entries = load_scope_entries(db, case.id, principal_id=principal.id)
    active_version_ids = [
        e.version.id
        for e in entries
        if e.source_state == "active"
        and e.version is not None
        and e.version.parse_status == "success"
    ]
    if not active_version_ids:
        return []

    spans = db.scalars(
        select(EvidenceSpan)
        .where(EvidenceSpan.document_version_id.in_(active_version_ids))
        .order_by(
            EvidenceSpan.document_version_id,
            EvidenceSpan.page,
            EvidenceSpan.block_index,
        )
        .limit(80)
    ).all()
    if not spans:
        return []

    span_pairs = [(s, None) for s in spans]
    det_rules = extract_rules_deterministic(span_pairs)

    raw_rules: List[ExtractedRuleItem] = det_rules
    if use_llm and os.getenv("LLM_API_KEY"):
        try:
            client = get_async_llm_client()
            model = llm_model()
            params = {**default_params(), "temperature": 0.0}
            payload = [
                {
                    "evidence_span_id": s.id,
                    "page": s.page,
                    "text": s.text,
                }
                for s in spans[:30]
            ]
            messages = [
                {"role": "system", "content": _EXTRACT_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ]
            try:
                resp = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    tools=[extract_checklist_rules_tool],
                    tool_choice={
                        "type": "function",
                        "function": {"name": "extract_checklist_rules"},
                    },
                    **params,
                )
            except Exception:
                resp = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    tools=[extract_checklist_rules_tool],
                    tool_choice="auto",
                    **params,
                )
            msg = resp.choices[0].message
            for tc in getattr(msg, "tool_calls", None) or []:
                fn = getattr(tc, "function", None)
                if fn and getattr(fn, "name", None) == "extract_checklist_rules":
                    parsed = ExtractChecklistRulesOutput.model_validate(
                        json.loads(getattr(fn, "arguments", "{}") or "{}")
                    )
                    if parsed.rules:
                        raw_rules = parsed.rules
                    break
        except Exception:
            raw_rules = det_rules

    # 严格校验每条规则引用的 evidence_span_id 属于当前 Case 范围且有效，并补齐必选事实键护栏
    allowed_version_ids, allowed_doc_ids = load_case_scope_sets(db, case.id)
    verified_rules: List[ExtractedRuleItem] = []
    for rule in raw_rules:
        valid_span_ids: List[str] = []
        for sid in rule.evidence_span_ids:
            chk, _ = validate_span_citation(
                db,
                ref_id=sid,
                span_id=sid,
                case_id=case.id,
                principal_id=principal.id,
                allowed_version_ids=allowed_version_ids,
                allowed_doc_ids=allowed_doc_ids,
            )
            if chk.valid and sid not in valid_span_ids:
                valid_span_ids.append(sid)
        if not valid_span_ids:
            continue

        spec = rule.rule_spec
        if is_ambiguous_clause(rule.requirement):
            spec = spec.model_copy(update={"comparator_type": "ambiguous"})
        ensured_facts = _ensure_mandatory_domain_facts(
            rule.requirement, rule.premise, rule.required_facts
        )
        if not ensured_facts:
            if case.template_key == "project_application":
                ensured_facts = ["applicant_role"]
            elif case.template_key == "expense_reimbursement":
                ensured_facts = ["expense_type"]
            elif case.template_key == "warranty_service":
                ensured_facts = ["purchase_date"]
        if spec.fact_key and spec.fact_key not in ensured_facts:
            ensured_facts.append(spec.fact_key)
        if spec.reference_date_key and spec.reference_date_key not in ensured_facts:
            ensured_facts.append(spec.reference_date_key)

        verified_rules.append(
            ExtractedRuleItem(
                requirement=rule.requirement,
                premise=rule.premise,
                required_facts=ensured_facts,
                evidence_span_ids=valid_span_ids,
                rule_spec=spec,
            )
        )
    return verified_rules


# ---------------------------------------------------------------------------
# 程序化比较器与评估逻辑
# ---------------------------------------------------------------------------


def _parse_number(raw: str) -> Optional[float]:
    m = re.search(r"-?\d+(?:\.\d+)?", raw or "")
    return float(m.group(0)) if m else None


def _parse_date(raw: str) -> Optional[date]:
    s = (raw or "").strip()
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _add_months(d: date, months: int) -> date:
    total_month = d.month - 1 + months
    year = d.year + total_month // 12
    month = total_month % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _parse_bool(raw: str) -> Optional[bool]:
    s = (raw or "").strip().lower()
    if s in {"是", "有", "true", "1", "yes", "已取得", "已提供", "具备"}:
        return True
    if s in {"否", "无", "false", "0", "no", "未取得", "未提供", "不具备"}:
        return False
    return None


def _fact_label(fact_key: str) -> str:
    meta = FACT_METADATA.get(fact_key)
    return str(meta["label"]) if meta else fact_key


def _premise_mismatch_reason(
    premise: Optional[str], facts_by_key: Dict[str, Fact]
) -> Optional[str]:
    """检查已填写的前提类事实是否与当前规则的适用前提不匹配（或违反限定范围）。"""
    if not premise:
        return None
    if "重点项目" in premise and "project_type" in facts_by_key:
        val = facts_by_key["project_type"].value.strip()
        if val and "重点" not in val:
            return f"当前申报类别为「{val}」，本条规则前提（{premise}）不适用"
    if "一线城市" in premise and "city_tier" in facts_by_key:
        val = facts_by_key["city_tier"].value.strip()
        if val and "一线" not in val:
            return f"当前出差城市为「{val}」，本条规则前提（{premise}）不适用"
    if "二线城市" in premise and "city_tier" in facts_by_key:
        val = facts_by_key["city_tier"].value.strip()
        if val and "二线" not in val:
            return f"当前出差城市为「{val}」，本条规则前提（{premise}）不适用"
    if "易损件" in premise and "component_type" in facts_by_key:
        val = facts_by_key["component_type"].value.strip()
        if val and "易损" not in val and "耗材" not in val:
            return f"当前部件类型为「{val}」，本条规则前提（{premise}）不适用"
    if "主机" in premise and "component_type" in facts_by_key:
        val = facts_by_key["component_type"].value.strip()
        if val and "主机" not in val and "整机" not in val:
            return f"当前部件类型为「{val}」，本条规则前提（{premise}）不适用"
    return None


def evaluate_rule_against_facts(
    *,
    requirement: str,
    premise: Optional[str],
    required_facts: Sequence[str],
    rule_spec_dict: Dict[str, Any],
    facts_by_key: Dict[str, Fact],
) -> Tuple[CheckStatus, EvaluationMode, str, Dict[str, Dict[str, Any]]]:
    """根据用户事实评估单条规则，返回 (status, evaluation_mode, reason, used_facts_dict)。"""
    spec = RuleSpecSchema.model_validate(rule_spec_dict or {})
    mode: EvaluationMode = (
        "ambiguous_human"
        if (spec.comparator_type == "ambiguous" or is_ambiguous_clause(requirement))
        else "programmatic"
    )

    used_facts: Dict[str, Dict[str, Any]] = {}
    missing_keys: List[str] = []

    for key in required_facts:
        fact = facts_by_key.get(key)
        if fact is None or not (fact.value or "").strip():
            # 对保修期比较：若仅缺 claim_date 且未显式要求，仍应向用户确认申请日期或提示补齐
            missing_keys.append(key)
        else:
            used_facts[key] = UsedFactRef(
                id=fact.id,
                key=fact.key,
                label=fact.label or _fact_label(fact.key),
                value=fact.value,
                unit=fact.unit,
                source=fact.source,  # type: ignore[arg-type]
                confirmed=bool(fact.confirmed),
            ).model_dump()

    # 核心验收要求：缺少任何必需事实（如负责人角色、费用类型、购买时间）绝不擅自判定！
    if missing_keys:
        missing_labels = "、".join(_fact_label(k) for k in missing_keys)
        return (
            "insufficient_info",
            mode,
            f"缺少关键事实（{missing_labels}），系统不会擅自判定，请补充后再核对。",
            used_facts,
        )

    # 检查费用类型为违规类型（如私自绕道费用）
    if "expense_type" in facts_by_key:
        exp_val = facts_by_key["expense_type"].value.strip()
        if "私自绕道" in exp_val:
            return (
                "not_met",
                "programmatic",
                f"费用类型为「{exp_val}」，属于不予报销情形，判定不满足。",
                used_facts,
            )

    # 含糊条款保留人工判断
    if mode == "ambiguous_human":
        return (
            "needs_human",
            "ambiguous_human",
            "条款包含主观或含糊表述，已保留人工判断，请结合原文与已填事实确认。",
            used_facts,
        )

    mismatch = _premise_mismatch_reason(premise, facts_by_key)
    if mismatch:
        return (
            "needs_human",
            "programmatic",
            f"{mismatch}；如需豁免或归入其他条款请人工确认。",
            used_facts,
        )

    target_key = spec.fact_key or (required_facts[-1] if required_facts else None)
    target_fact = facts_by_key.get(target_key) if target_key else None

    if spec.comparator_type == "numeric" and target_fact is not None and spec.threshold_number is not None:
        val = _parse_number(target_fact.value)
        if val is None:
            return (
                "needs_human",
                "programmatic",
                f"事实「{_fact_label(target_fact.key)}={target_fact.value}」无法解析为数值，请人工核对。",
                used_facts,
            )
        op = spec.operator or "<="
        ok = (
            (val <= spec.threshold_number) if op == "<="
            else (val >= spec.threshold_number) if op == ">="
            else (val < spec.threshold_number) if op == "<"
            else (val > spec.threshold_number) if op == ">"
            else (val == spec.threshold_number)
        )
        unit = spec.unit or target_fact.unit or ""
        return (
            "met" if ok else "not_met",
            "programmatic",
            f"程序数值比较：{val:g}{unit} {op} 规则阈值 {spec.threshold_number:g}{unit} → {'满足' if ok else '不满足'}。",
            used_facts,
        )

    if spec.comparator_type == "date_window" and target_fact is not None:
        start_d = _parse_date(target_fact.value)
        ref_key = spec.reference_date_key or "claim_date"
        ref_fact = facts_by_key.get(ref_key)
        end_d = _parse_date(ref_fact.value) if ref_fact else date.today()
        if start_d is None or end_d is None:
            return (
                "needs_human",
                "programmatic",
                "日期格式无法解析（需为 YYYY-MM-DD），保留人工判断。",
                used_facts,
            )
        if end_d < start_d:
            return (
                "needs_human",
                "programmatic",
                f"申请日期（{end_d.isoformat()}）早于购买日期（{start_d.isoformat()}），请核对日期是否正确。",
                used_facts,
            )
        if spec.max_months is not None:
            expiry_d = _add_months(start_d, spec.max_months)
            ok = end_d <= expiry_d
            return (
                "met" if ok else "not_met",
                "programmatic",
                (
                    f"程序日期比较：购买日期 {start_d.isoformat()} + {spec.max_months} 个月到期日为 "
                    f"{expiry_d.isoformat()}，申请日期 {end_d.isoformat()} → {'在有效期内（满足）' if ok else '已超期（不满足）'}。"
                ),
                used_facts,
            )
        if spec.max_days is not None:
            elapsed = (end_d - start_d).days
            ok = elapsed <= spec.max_days
            return (
                "met" if ok else "not_met",
                "programmatic",
                f"程序日期比较：间隔 {elapsed} 天 <= 规则上限 {spec.max_days} 天 → {'满足' if ok else '不满足'}。",
                used_facts,
            )

    if spec.comparator_type == "rank_enum" and target_fact is not None:
        order = spec.rank_order or _TITLE_RANK_ORDER
        val = target_fact.value.strip()
        min_val = (spec.min_rank_value or "").strip()
        if val in order and min_val in order:
            ok = order.index(val) >= order.index(min_val)
            return (
                "met" if ok else "not_met",
                "programmatic",
                f"程序职级/序列比较：当前为「{val}」，规则要求至少「{min_val}」 → {'满足' if ok else '不满足'}。",
                used_facts,
            )
        return (
            "needs_human",
            "programmatic",
            f"当前填写的「{val}」不在标准职级序列内，保留人工判断。",
            used_facts,
        )

    if spec.comparator_type == "enum" and target_fact is not None and spec.allowed_values:
        val = target_fact.value.strip()
        ok = val in spec.allowed_values
        return (
            "met" if ok else "not_met",
            "programmatic",
            f"程序枚举比较：当前为「{val}」，允许范围为 {spec.allowed_values} → {'满足' if ok else '不满足'}。",
            used_facts,
        )

    if spec.comparator_type == "boolean" and target_fact is not None and spec.expected_bool is not None:
        parsed = _parse_bool(target_fact.value)
        if parsed is None:
            return (
                "needs_human",
                "programmatic",
                f"布尔事实「{target_fact.value}」表述不明确，保留人工判断。",
                used_facts,
            )
        ok = parsed == spec.expected_bool
        return (
            "met" if ok else "not_met",
            "programmatic",
            f"程序条件比较：{_fact_label(target_fact.key)}={'是' if parsed else '否'} → {'满足' if ok else '不满足'}。",
            used_facts,
        )

    return (
        "needs_human",
        "ambiguous_human",
        "该条款无确定性数值/日期/枚举比较公式，保留人工判断。",
        used_facts,
    )


# ---------------------------------------------------------------------------
# 补问生成、序列化与状态持久化
# ---------------------------------------------------------------------------


def build_clarifications(
    check_items: Sequence[CheckItem],
    facts_by_key: Dict[str, Fact],
) -> List[ClarificationOut]:
    """针对所有处于 insufficient_info 的清单项，汇总去重生成有针对性的补问卡。"""
    grouped: Dict[str, List[CheckItem]] = {}
    specs_by_key: Dict[str, RuleSpecSchema] = {}

    for item in check_items:
        if item.stale:
            continue
        spec = RuleSpecSchema.model_validate(item.rule_spec or {})
        for key in item.required_facts or []:
            fact = facts_by_key.get(key)
            if fact is None or not (fact.value or "").strip():
                grouped.setdefault(key, []).append(item)
                if key not in specs_by_key:
                    specs_by_key[key] = spec

    clarifications: List[ClarificationOut] = []
    for key, items in grouped.items():
        meta = FACT_METADATA.get(key, {})
        spec = specs_by_key.get(key)
        label = str(meta.get("label") or key)
        question = (
            (spec.clarification_question if spec and spec.clarification_question else None)
            or meta.get("question")
            or f"请补充「{label}」的具体信息："
        )
        options = list(
            (spec.clarification_options if spec and spec.clarification_options else None)
            or meta.get("options")
            or []
        )
        input_type = meta.get("input_type") or ("select" if options else "text")
        sample_reqs = "；".join(i.requirement[:42] for i in items[:2])
        reason = f"用于核对 {len(items)} 项要求（如：{sample_reqs}）"
        clarifications.append(
            ClarificationOut(
                fact_key=key,
                label=label,
                question=question,
                reason=reason,
                input_type=input_type,  # type: ignore[arg-type]
                unit=meta.get("unit") or (spec.unit if spec else None),
                options=options,
                related_check_item_ids=[i.id for i in items],
            )
        )
    return clarifications


def fact_out(fact: Fact) -> FactOut:
    return FactOut(
        id=fact.id,
        case_id=fact.case_id,
        key=fact.key,
        label=fact.label or _fact_label(fact.key),
        value=fact.value,
        unit=fact.unit,
        source=fact.source,  # type: ignore[arg-type]
        evidence_span_id=fact.evidence_span_id,
        confirmed=bool(fact.confirmed),
        created_at=fact.created_at.isoformat() + "Z",
        updated_at=fact.updated_at.isoformat() + "Z",
    )


def _load_span_payloads(db: Session, span_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    if not span_ids:
        return {}
    rows = db.execute(
        select(EvidenceSpan, DocumentVersion, Document, Workspace)
        .join(DocumentVersion, DocumentVersion.id == EvidenceSpan.document_version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(Workspace, Workspace.id == DocumentVersion.workspace_id)
        .where(EvidenceSpan.id.in_(list(span_ids)))
    ).all()
    out: Dict[str, Dict[str, Any]] = {}
    for span, version, document, workspace in rows:
        doc_name = document.display_name or version.file_name
        out[span.id] = {
            "id": span.id,
            "document_version_id": version.id,
            "document_id": document.id,
            "workspace_id": workspace.id,
            "workspace_name": workspace.name,
            "document_name": doc_name,
            "file_name": version.file_name,
            "file_suffix": version.file_suffix,
            "page": span.page,
            "page_count": version.page_count or 1,
            "support_level": version.support_level,
            "kind": span.kind,
            "text": span.text,
            "char_start": span.char_start,
            "char_end": span.char_end,
            "bboxes": span.bboxes or [],
            "context_before": span.context_before,
            "context_after": span.context_after,
            "source_deleted": document.deleted_at is not None or workspace.deleted_at is not None,
        }
    return out


def check_item_out(
    item: CheckItem, spans_by_id: Dict[str, Dict[str, Any]]
) -> CheckItemOut:
    used = {
        k: UsedFactRef.model_validate(v)
        for k, v in (item.used_facts or {}).items()
    }
    ev_list = [
        spans_by_id[sid]
        for sid in (item.evidence_span_ids or [])
        if sid in spans_by_id
    ]
    return CheckItemOut(
        id=item.id,
        case_id=item.case_id,
        requirement=item.requirement,
        premise=item.premise,
        status=item.status,  # type: ignore[arg-type]
        evaluation_mode=item.evaluation_mode,  # type: ignore[arg-type]
        evaluation_reason=item.evaluation_reason,
        required_facts=list(item.required_facts or []),
        used_facts=used,
        evidence_span_ids=list(item.evidence_span_ids or []),
        evidence_spans=ev_list,
        rule_spec=dict(item.rule_spec or {}),
        scope_hash=item.scope_hash,
        stale=bool(item.stale),
        stale_reason=item.stale_reason,
        stale_at=item.stale_at.isoformat() + "Z" if item.stale_at else None,
        human_confirmed=item.human_confirmed,
        confirmation_note=item.confirmation_note,
        confirmed_by=item.confirmed_by,
        confirmed_at=(
            item.confirmed_at.isoformat() + "Z" if item.confirmed_at else None
        ),
        created_at=item.created_at.isoformat() + "Z",
        updated_at=item.updated_at.isoformat() + "Z",
    )


async def evaluate_case_checklist(
    db: Session,
    *,
    case: Case,
    principal: Principal,
    use_llm: bool = True,
) -> ChecklistStateOut:
    """重新从当前 Case 固定范围提取规则并对照现有事实执行完整核对。"""
    entries = load_scope_entries(db, case.id, principal_id=principal.id)
    current_hash = compute_scope_hash(entries)

    facts = db.scalars(
        select(Fact).where(Fact.case_id == case.id).order_by(Fact.created_at, Fact.id)
    ).all()
    facts_by_key = {f.key: f for f in facts}

    rules = await extract_rules_from_scope(
        db, case=case, principal=principal, use_llm=use_llm
    )

    # 替换当前 Case 的旧核对清单
    old_items = db.scalars(
        select(CheckItem).where(CheckItem.case_id == case.id)
    ).all()
    for old in old_items:
        db.delete(old)
    db.flush()

    for rule in rules:
        status, mode, reason, used_facts = evaluate_rule_against_facts(
            requirement=rule.requirement,
            premise=rule.premise,
            required_facts=rule.required_facts,
            rule_spec_dict=rule.rule_spec.model_dump(),
            facts_by_key=facts_by_key,
        )
        db.add(
            CheckItem(
                id=new_id("check"),
                case_id=case.id,
                requirement=rule.requirement,
                premise=rule.premise,
                status=status,
                evaluation_mode=mode,
                evaluation_reason=reason,
                required_facts=rule.required_facts,
                used_facts=used_facts,
                evidence_span_ids=rule.evidence_span_ids,
                rule_spec=rule.rule_spec.model_dump(),
                scope_hash=current_hash,
                stale=False,
            )
        )

    db.commit()
    return get_checklist_state(db, case=case, principal=principal)


def handle_fact_mutation(
    db: Session,
    *,
    case: Case,
    changed_keys: Sequence[str],
    auto_recheck: bool = True,
) -> None:
    """当用户补充、修改或删除事实时：
    1. 将该 Case 下旧的对话 Run 与 Claim 标记为过期（stale_reason='fact_changed'）；
    2. 将受影响的 CheckItem 原结论与人工确认作废；
    3. 若 auto_recheck=True 且当前 CheckItem 范围未过期，立即按新事实重新计算核对结果。
    """
    now = utcnow()
    reason = f"fact_changed:{','.join(sorted(set(changed_keys)))}"[:120]

    # 1. 旧 Run / Claim 失效
    runs = db.scalars(select(Run).where(Run.case_id == case.id)).all()
    run_ids = [r.id for r in runs]
    for r in runs:
        if r.status != "stale":
            r.status = "stale"
            r.stale_reason = reason
            r.stale_at = now
    if run_ids:
        claims = db.scalars(
            select(Claim).where(Claim.run_id.in_(run_ids), Claim.stale.is_(False))
        ).all()
        for c in claims:
            c.stale = True
            c.stale_reason = reason
            c.stale_at = now

    # 2. 受影响的 CheckItem 失效或重算
    entries = load_scope_entries(db, case.id)
    current_hash = compute_scope_hash(entries)
    items = db.scalars(
        select(CheckItem)
        .where(CheckItem.case_id == case.id)
        .order_by(CheckItem.created_at, CheckItem.id)
    ).all()
    if not items:
        return

    facts = db.scalars(select(Fact).where(Fact.case_id == case.id)).all()
    facts_by_key = {f.key: f for f in facts}
    changed_set = set(changed_keys)

    # 前提类键变化会影响适用性判断
    premise_keys = {"project_type", "city_tier", "component_type", "expense_type"}
    broad_impact = bool(changed_set & premise_keys)

    for item in items:
        req_set = set(item.required_facts or [])
        if not broad_impact and not (req_set & changed_set):
            continue

        # 底层事实已变，清空旧的人工确认记录
        item.human_confirmed = None
        item.confirmation_note = None
        item.confirmed_by = None
        item.confirmed_at = None

        # 若该项本身因 Case 范围变更已过期，保持 scope_changed 过期状态，要求重新提取执行
        if item.scope_hash != current_hash or (
            item.stale and item.stale_reason == "scope_changed"
        ):
            item.stale = True
            item.stale_reason = item.stale_reason or "scope_changed"
            item.stale_at = item.stale_at or now
            continue

        if not auto_recheck:
            item.stale = True
            item.stale_reason = reason
            item.stale_at = now
            continue

        status, mode, eval_reason, used_facts = evaluate_rule_against_facts(
            requirement=item.requirement,
            premise=item.premise,
            required_facts=item.required_facts or [],
            rule_spec_dict=item.rule_spec or {},
            facts_by_key=facts_by_key,
        )
        item.status = status
        item.evaluation_mode = mode
        item.evaluation_reason = eval_reason
        item.used_facts = used_facts
        item.stale = False
        item.stale_reason = None
        item.stale_at = None
        item.updated_at = now


def get_checklist_state(
    db: Session,
    *,
    case: Case,
    principal: Principal,
) -> ChecklistStateOut:
    """获取 Case 当前的事实列表、核对清单、补问卡片与过期状态摘要。"""
    entries = load_scope_entries(db, case.id, principal_id=principal.id)
    current_hash = compute_scope_hash(entries)

    # 实时检查是否有因范围变更或来源删除而失效的 CheckItem
    allowed_version_ids, allowed_doc_ids = load_case_scope_sets(db, case.id)
    items = db.scalars(
        select(CheckItem)
        .where(CheckItem.case_id == case.id)
        .order_by(CheckItem.created_at, CheckItem.id)
    ).all()

    now = utcnow()
    dirty = False
    for item in items:
        if not item.stale and item.scope_hash and item.scope_hash != current_hash:
            item.stale = True
            item.stale_reason = "scope_changed"
            item.stale_at = now
            item.human_confirmed = None
            dirty = True
            continue
        # 检查规则引用的文档是否已被删除或移出范围
        if not item.stale and item.evidence_span_ids:
            valid_any = False
            for sid in item.evidence_span_ids:
                chk, _ = validate_span_citation(
                    db,
                    ref_id=sid,
                    span_id=sid,
                    case_id=case.id,
                    principal_id=principal.id,
                    allowed_version_ids=allowed_version_ids,
                    allowed_doc_ids=allowed_doc_ids,
                )
                if chk.valid:
                    valid_any = True
                    break
            if not valid_any:
                item.stale = True
                item.stale_reason = "source_invalidated"
                item.stale_at = now
                item.human_confirmed = None
                dirty = True
    if dirty:
        db.commit()

    facts = db.scalars(
        select(Fact).where(Fact.case_id == case.id).order_by(Fact.created_at, Fact.id)
    ).all()
    facts_by_key = {f.key: f for f in facts}

    all_span_ids: List[str] = []
    for item in items:
        for sid in item.evidence_span_ids or []:
            if sid not in all_span_ids:
                all_span_ids.append(sid)
    spans_by_id = _load_span_payloads(db, all_span_ids)

    clarifications = build_clarifications(items, facts_by_key)

    stale_claim_exists = (
        db.scalars(
            select(Claim.id)
            .join(Run, Run.id == Claim.run_id)
            .where(Run.case_id == case.id, Claim.stale.is_(True))
            .limit(1)
        ).first()
        is not None
    )

    summary = {
        "total": len(items),
        "met": sum(1 for i in items if not i.stale and i.status == "met"),
        "not_met": sum(1 for i in items if not i.stale and i.status == "not_met"),
        "insufficient_info": sum(
            1 for i in items if not i.stale and i.status == "insufficient_info"
        ),
        "needs_human": sum(
            1 for i in items if not i.stale and i.status == "needs_human"
        ),
        "stale": sum(1 for i in items if i.stale),
        "human_confirmed": sum(
            1 for i in items if not i.stale and i.human_confirmed is True
        ),
        "clarifications": len(clarifications),
    }

    return ChecklistStateOut(
        case_id=case.id,
        template_key=case.template_key,
        scope_hash=current_hash,
        has_stale_items=summary["stale"] > 0,
        has_stale_claims=stale_claim_exists,
        facts=[fact_out(f) for f in facts],
        check_items=[check_item_out(i, spans_by_id) for i in items],
        clarifications=clarifications,
        summary=summary,
    )
