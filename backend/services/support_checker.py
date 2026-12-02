"""Day 7: 支持性检查服务（独立受约束模型调用 + 确定性规则核查）。

核心原则：
1. “原文存在（引用校验通过）” != “结论可靠（支持性通过）”。
2. 输出四种明确状态：supported / partially_supported / unsupported / needs_human_review，
   并附带可核对理由（support_reason）与陈述性质标记（direct=原文直接陈述 / inferred=模型推断）。
3. 显式检测“忽略例外/前提条件”与数值冲突；若原文存在限定或例外条件而结论省略，
   绝不判定为 supported。
4. 支持性检查可通过一次独立的受约束模型调用执行，但评估标签必须由人工核对，
   不能用模型自评证明模型正确。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Sequence

from schemas.answer import StatementType, SupportCheckOutput, support_check_tool
from services.llm import default_params, get_async_llm_client, llm_model
from services.tokenizer import query_terms

# 原文中的例外、前提、限定条件触发词
_CONDITION_CLAUSE_RE = re.compile(
    r"((?:除非|但|但是|除外|不包括|不含|不适用|不得|仅适用于|仅限|前提是?|须同时|需同时|例外|特例)[^。！？；;\n]{2,60})"
)
_NUMBER_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(%|％|元|万元|个月|月|年|天|日|小时|分钟|次|项|人|倍|km|公里|米|ghz|mhz|gbps|mbps|ms)"
)
_NEGATION_RE = re.compile(r"(不得|不能|不可|不予|禁止|无须|无需|免于|不适用|不含|不包括|没有|未)")


def _extract_condition_clauses(texts: Sequence[str]) -> List[str]:
    clauses: List[str] = []
    seen: set[str] = set()
    for text in texts:
        for match in _CONDITION_CLAUSE_RE.finditer(text or ""):
            clause = match.group(1).strip(" ，,;；。")
            if clause and clause not in seen:
                seen.add(clause)
                clauses.append(clause)
    return clauses


def _condition_is_reflected(clause: str, claim_text: str, confidence: Optional[str]) -> bool:
    combined = f"{claim_text} {confidence or ''}"
    clause_terms = [t for t in query_terms(clause) if len(t) >= 2]
    if not clause_terms:
        return True
    matched = sum(1 for t in clause_terms if t in combined)
    return (matched / len(clause_terms)) >= 0.4


def _extract_number_units(text: str) -> List[tuple[str, str]]:
    return [(m.group(1), m.group(2).lower()) for m in _NUMBER_UNIT_RE.finditer(text or "")]


def check_claim_support_deterministic(
    claim_text: str,
    evidence_texts: Sequence[str],
    *,
    claim_confidence: Optional[str] = None,
    claim_statement_type: StatementType = "inferred",
) -> SupportCheckOutput:
    """确定性支持性核查（离线可复现，亦用于模型不可用时的兜底与护栏）。"""
    clean_evidences = [t.strip() for t in evidence_texts if (t or "").strip()]
    if not clean_evidences:
        return SupportCheckOutput(
            support_status="unsupported",
            statement_type="inferred",
            support_reason="没有通过程序校验的有效原文引用，未找到支持依据。",
            omitted_conditions=[],
        )

    combined_evidence = "\n".join(clean_evidences)
    claim_terms = [t for t in query_terms(claim_text) if len(t) >= 2]
    evidence_term_set = set(query_terms(combined_evidence))

    # 1. 数值/单位冲突检测（如原文 24 个月，结论说 36 个月）
    claim_nums = _extract_number_units(claim_text)
    ev_nums = _extract_number_units(combined_evidence)
    if claim_nums and ev_nums:
        ev_by_unit: Dict[str, set[str]] = {}
        for val, unit in ev_nums:
            ev_by_unit.setdefault(unit, set()).add(val)
        conflicts: List[str] = []
        for val, unit in claim_nums:
            if unit in ev_by_unit and val not in ev_by_unit[unit]:
                conflicts.append(
                    f"结论为 {val}{unit}，原文为 {'/'.join(sorted(ev_by_unit[unit]))}{unit}"
                )
        if conflicts:
            return SupportCheckOutput(
                support_status="unsupported",
                statement_type="inferred",
                support_reason=f"原文存在但与结论数值冲突（{'；'.join(conflicts)}），不支持该结论。",
                omitted_conditions=[],
            )

    # 2. 极性/否定冲突检测（单句明显正反相反）
    claim_neg = bool(_NEGATION_RE.search(claim_text))
    ev_neg = bool(_NEGATION_RE.search(combined_evidence))

    # 3. 词项覆盖度（判断原文是否真的涉及结论核心陈述）
    matched_terms = [t for t in claim_terms if t in evidence_term_set]
    coverage = (len(matched_terms) / len(claim_terms)) if claim_terms else 0.0

    if coverage < 0.25:
        return SupportCheckOutput(
            support_status="unsupported",
            statement_type="inferred",
            support_reason=(
                f"原文片段存在，但与结论核心内容重合度过低（仅命中 {len(matched_terms)}/{len(claim_terms)} 个关键项），未找到支持。"
            ),
            omitted_conditions=[],
        )

    # 4. 检测原文中的例外/前提/限定条件是否被结论遗漏
    clauses = _extract_condition_clauses(clean_evidences)
    omitted = [
        clause
        for clause in clauses
        if not _condition_is_reflected(clause, claim_text, claim_confidence)
    ]

    # 5. 判断“原文直接陈述” vs “模型推断”
    direct_hit = any(
        len(claim_text.strip()) >= 4 and claim_text.strip("。.;； ") in ev
        for ev in clean_evidences
    )
    if len(clean_evidences) >= 2:
        # 多段证据各自贡献不同信息，属于综合推断
        distinct_spans = sum(
            1
            for ev in clean_evidences
            if any(t in ev for t in matched_terms)
        )
        statement_type: StatementType = (
            "inferred" if distinct_spans >= 2 else ("direct" if direct_hit else claim_statement_type)
        )
    else:
        statement_type = "direct" if (direct_hit or coverage >= 0.72) else "inferred"

    if omitted:
        return SupportCheckOutput(
            support_status="partially_supported",
            statement_type=statement_type,
            support_reason=(
                f"原文支持主体陈述，但结论忽略了原文中的限定或例外条件（{'；'.join(omitted[:3])}），判定为部分支持。"
            ),
            omitted_conditions=omitted[:5],
        )

    if claim_neg != ev_neg and coverage >= 0.35:
        return SupportCheckOutput(
            support_status="needs_human_review",
            statement_type="inferred",
            support_reason="结论与原文的否定/限定表述存在差异，建议人工核对原文语境。",
            omitted_conditions=[],
        )

    if coverage >= 0.55:
        if len(clean_evidences) >= 2:
            return SupportCheckOutput(
                support_status="supported",
                statement_type=statement_type,
                support_reason=(
                    f"由 {len(clean_evidences)} 处已校验原文组合支持（命中 {len(matched_terms)}/{len(claim_terms)} 个关键项）。"
                ),
                omitted_conditions=[],
            )
        return SupportCheckOutput(
            support_status="supported",
            statement_type=statement_type,
            support_reason=(
                f"原文直接包含结论要点（命中 {len(matched_terms)}/{len(claim_terms)} 个关键项），未发现遗漏例外条件。"
            ),
            omitted_conditions=[],
        )

    if coverage >= 0.35:
        return SupportCheckOutput(
            support_status="partially_supported",
            statement_type="inferred",
            support_reason=(
                f"原文仅覆盖结论部分要点（命中 {len(matched_terms)}/{len(claim_terms)} 个关键项），其余内容缺乏直接依据，判定为部分支持。"
            ),
            omitted_conditions=[],
        )

    return SupportCheckOutput(
        support_status="needs_human_review",
        statement_type="inferred",
        support_reason=(
            f"原文与结论存在一定关联（命中 {len(matched_terms)}/{len(claim_terms)} 个关键项），但不足以自动确认为充分支持，请人工判断。"
        ),
        omitted_conditions=[],
    )


_SUPPORT_CHECK_SYSTEM_PROMPT = """你是一名严格的证据核验员（独立于回答生成模型）。
你的唯一任务是核对单条结论（claim）是否得到所给原文片段（evidence_spans）的真实支持，并通过 `report_support_check` 工具返回结果。

必须遵守：
1. “原文存在”绝不等于“结论可靠”。若原文与结论无关或数值/事实矛盾，必须判 `unsupported`。
2. 若原文包含例外、前提或限定条件（如“除非”“除外”“仅适用于”“但……不适用”），而结论忽略了这些条件，绝不能判 `supported`，必须判 `partially_supported` 并把被遗漏的条件写入 `omitted_conditions`。
3. 若原文只覆盖结论的一部分内容，判 `partially_supported`。
4. 若多段原文组合起来完整支持结论，可判 `supported`，并将 `statement_type` 标为 `inferred`（模型综合推断）。
5. 若原文措辞模糊或存在解释歧义，判 `needs_human_review`（待人工判断）。
6. `statement_type`：`direct` 表示原文直接陈述；`inferred` 表示需要跨段综合或推理得出。
7. `support_reason` 必须简明、具体、可人工核对。"""


async def check_claim_support(
    claim_text: str,
    evidence_spans: Sequence[Dict[str, Any]],
    *,
    claim_confidence: Optional[str] = None,
    claim_statement_type: StatementType = "inferred",
    use_llm: bool = True,
) -> SupportCheckOutput:
    """执行支持性检查：优先调用一次独立的受约束模型核查，失败或无密钥时回退到确定性核查。"""
    evidence_texts = [str(span.get("text") or "") for span in evidence_spans]
    deterministic = check_claim_support_deterministic(
        claim_text,
        evidence_texts,
        claim_confidence=claim_confidence,
        claim_statement_type=claim_statement_type,
    )

    if not evidence_spans:
        return deterministic

    # 无 LLM 配置或显式关闭独立模型核查时，直接返回确定性结果
    if not use_llm or not os.getenv("LLM_API_KEY"):
        return deterministic

    # 若确定性护栏已发现明确数值冲突，直接拒绝，不给模型放水机会
    if deterministic.support_status == "unsupported" and "数值冲突" in deterministic.support_reason:
        return deterministic

    try:
        client = get_async_llm_client()
        model = llm_model()
        params = {**default_params(), "temperature": 0.0, "max_tokens": 512}
        user_payload = {
            "claim": claim_text,
            "claim_confidence": claim_confidence,
            "evidence_spans": [
                {
                    "id": s.get("id"),
                    "document_name": s.get("document_name"),
                    "workspace_name": s.get("workspace_name"),
                    "page": s.get("page"),
                    "text": s.get("text"),
                }
                for s in evidence_spans
            ],
        }
        messages = [
            {"role": "system", "content": _SUPPORT_CHECK_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        try:
            resp = await client.chat.completions.create(
                model=model,
                messages=messages,
                tools=[support_check_tool],
                tool_choice={
                    "type": "function",
                    "function": {"name": "report_support_check"},
                },
                **params,
            )
        except Exception:
            resp = await client.chat.completions.create(
                model=model,
                messages=messages,
                tools=[support_check_tool],
                tool_choice="auto",
                **params,
            )

        msg = resp.choices[0].message
        tool_calls = getattr(msg, "tool_calls", None) or []
        parsed: Optional[SupportCheckOutput] = None
        for tc in tool_calls:
            fn = getattr(tc, "function", None)
            if fn and getattr(fn, "name", None) == "report_support_check":
                parsed = SupportCheckOutput.model_validate(
                    json.loads(getattr(fn, "arguments", "{}") or "{}")
                )
                break
        if parsed is None:
            return deterministic

        # 护栏：若确定性检测到原文有明显被忽略的例外条件，但模型仍给 supported，则降级为 partially_supported
        if (
            parsed.support_status == "supported"
            and deterministic.omitted_conditions
        ):
            return SupportCheckOutput(
                support_status="partially_supported",
                statement_type=parsed.statement_type,
                support_reason=(
                    f"{parsed.support_reason}（护栏提示：结论可能遗漏了原文限定/例外条件："
                    f"{'；'.join(deterministic.omitted_conditions[:2])}）"
                ),
                omitted_conditions=list(
                    dict.fromkeys(
                        list(parsed.omitted_conditions)
                        + list(deterministic.omitted_conditions)
                    )
                ),
            )
        return parsed
    except Exception:
        return deterministic
