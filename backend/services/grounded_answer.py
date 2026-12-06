"""Day 6: 检索先于生成、CRAG 纠错重试、answer_with_evidence 工具调用与引用校验服务。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import (
    Case,
    Claim,
    Document,
    DocumentVersion,
    EvidenceSpan,
    RetrievalChunk,
    RetrievalScopeItem,
    Run,
    Workspace,
    new_id,
    utcnow,
)
from schemas.answer import (
    AnswerWithEvidenceOutput,
    CitationCheckItem,
    ClaimSchema,
    VerifiedClaimOut,
    answer_with_evidence_tool,
)
from services.access import Principal, require_case_access, require_workspace_access
from services.chunking import overlapping_bboxes
from services.citation_validator import (
    load_case_scope_sets,
    serialize_claim,
    validate_span_citation,
)
from services.llm import default_params, get_async_llm_client, llm_model
from services.retrieval import EMPTY_NO_MATCH, retrieve_evidence
from services.support_checker import check_claim_support

_SENTENCE_SPLIT_RE = re.compile(r"[^。！？；;\n]+[。！？；;\n]*")
_QUERY_NOISE_RE = re.compile(r"(请问|一下|有哪些|是什么|怎么|如何|是否|可以吗|吗|呢|？|\?)")


@dataclass
class SentenceCandidate:
    id: str
    parent_span_id: str
    text: str
    offset_start: int
    offset_end: int


def split_span_sentences(span_id: str, text: str) -> List[SentenceCandidate]:
    """将长片段按句切分为带精确偏移的候选子句，供模型直接引用或缩小范围。"""
    if not text:
        return []
    candidates: List[SentenceCandidate] = []
    for match in _SENTENCE_SPLIT_RE.finditer(text):
        raw = match.group(0)
        stripped = raw.strip()
        if not stripped:
            continue
        leading = len(raw) - len(raw.lstrip())
        start = match.start() + leading
        end = start + len(stripped)
        candidates.append(
            SentenceCandidate(
                id=f"{span_id}#s{len(candidates)}",
                parent_span_id=span_id,
                text=stripped,
                offset_start=start,
                offset_end=end,
            )
        )
    return candidates


def resolve_case_for_chat(
    db: Session,
    *,
    workspace_id: str,
    case_id: Optional[str],
    principal: Principal,
) -> Case:
    """解析对话使用的 Case；未显式传入时，自动维护该资料空间的默认 Case。"""
    if case_id:
        return require_case_access(db, case_id, principal)

    workspace = require_workspace_access(db, workspace_id, principal)
    default_id = f"case_ws_{workspace_id}"[:64]
    case = db.get(Case, default_id)
    if case is None:
        case = Case(
            id=default_id,
            owner_id=principal.id,
            title=f"默认事项 · {workspace.name}",
            description="自动同步当前资料空间内已解析文档的检索范围。",
            primary_workspace_id=workspace_id,
        )
        db.add(case)
        db.flush()

    # 同步该空间内所有未删除文档的最新已解析版本
    active_versions = db.execute(
        select(DocumentVersion.id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
            DocumentVersion.parse_status == "success",
            DocumentVersion.id == Document.latest_version_id,
        )
    ).scalars().all()
    desired_ids = set(active_versions)

    existing_items = db.scalars(
        select(RetrievalScopeItem).where(RetrievalScopeItem.case_id == case.id)
    ).all()
    existing_by_ver = {item.document_version_id: item for item in existing_items}

    for ver_id, item in existing_by_ver.items():
        if ver_id not in desired_ids:
            db.delete(item)
    for ver_id in sorted(desired_ids - set(existing_by_ver)):
        db.add(
            RetrievalScopeItem(
                case_id=case.id,
                workspace_id=workspace_id,
                document_version_id=ver_id,
            )
        )
    db.commit()
    db.refresh(case)
    return case


def _rewrite_query_for_crag(query: str) -> Optional[str]:
    """CRAG 纠错检索：去除口语虚词以放大核心关键词召回。"""
    cleaned = _QUERY_NOISE_RE.sub(" ", query or "")
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned or cleaned == (query or "").strip():
        return None
    return cleaned


def build_page_anchors(results: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """生成页级 anchors（仅含页码与摘录，不含未经校验的坐标）。"""
    anchors: List[Dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for item in results:
        ver_id = item.get("document_version_id")
        page = item.get("page")
        if not ver_id or page is None:
            continue
        key = (str(ver_id), int(page))
        if key in seen:
            continue
        seen.add(key)
        anchors.append(
            {
                "document_version_id": ver_id,
                "document_name": item.get("document_name"),
                "workspace_name": item.get("workspace_name"),
                "page": int(page),
                "quote": (item.get("text") or "")[:140],
            }
        )
    return anchors


def retrieve_for_chat(
    db: Session,
    *,
    case: Case,
    principal: Principal,
    query: str,
    top_k: int = 6,
    record_run: bool = True,
) -> Dict[str, Any]:
    """在生成前执行 Case 级检索（含 CRAG 弱信号/无匹配纠错重试）。"""
    retrieval = retrieve_evidence(
        db,
        case_id=case.id,
        principal=principal,
        query=query,
        top_k=top_k,
        record_run=record_run,
    )

    # CRAG 纠错：若初次检索无匹配或信号较弱，尝试精简口语词后二次检索并合并
    should_retry = (
        retrieval["status"] == "empty" and retrieval["empty_reason"] == EMPTY_NO_MATCH
    ) or retrieval["status"] == "insufficient"

    if should_retry:
        rewritten = _rewrite_query_for_crag(query)
        if rewritten:
            retry = retrieve_evidence(
                db,
                case_id=case.id,
                principal=principal,
                query=rewritten,
                top_k=top_k,
                record_run=False,
            )
            if retry["results"]:
                merged: List[Dict[str, Any]] = list(retrieval["results"])
                seen_ids = {r["id"] for r in merged}
                for item in retry["results"]:
                    if item["id"] not in seen_ids:
                        merged.append(item)
                        seen_ids.add(item["id"])
                retrieval["results"] = merged[:top_k]
                if retrieval["status"] == "empty" and merged:
                    retrieval["status"] = retry["status"]
                    retrieval["empty_reason"] = retry["empty_reason"]
                    retrieval["note"] = retry["note"]

    # 同题/同条款相邻块补全：当首位命中包含二级条目路径（chapter > item）时，
    # 顺手补全同文档、同 section_title 的相邻块，避免多段或跨页答案漏掉后半段。
    if retrieval["results"]:
        top = retrieval["results"][0]
        top_section = top.get("section_title") or ""
        top_ver_id = top.get("document_version_id")
        if " > " in top_section and top_ver_id:
            sibling_chunks = db.scalars(
                select(RetrievalChunk)
                .where(
                    RetrievalChunk.document_version_id == top_ver_id,
                    RetrievalChunk.status == "active",
                    RetrievalChunk.section_title == top_section,
                )
                .order_by(
                    RetrievalChunk.page,
                    RetrievalChunk.block_index,
                    RetrievalChunk.chunk_index,
                )
                .limit(8)
            ).all()
            existing_span_ids = {r["id"] for r in retrieval["results"]}
            missing_span_ids = [
                c.evidence_span_id
                for c in sibling_chunks
                if c.evidence_span_id not in existing_span_ids
            ]
            if missing_span_ids:
                span_rows = {
                    s.id: s
                    for s in db.scalars(
                        select(EvidenceSpan).where(EvidenceSpan.id.in_(missing_span_ids))
                    ).all()
                }
                added = 0
                for c in sibling_chunks:
                    if c.evidence_span_id in existing_span_ids or added >= 4:
                        continue
                    sp = span_rows.get(c.evidence_span_id)
                    if sp is None:
                        continue
                    existing_span_ids.add(sp.id)
                    retrieval["results"].append(
                        {
                            "id": sp.id,
                            "stable_id": c.id,
                            "chunk_id": c.id,
                            "evidence_span_id": sp.id,
                            "document_version_id": c.document_version_id,
                            "document_id": c.document_id,
                            "workspace_id": c.workspace_id,
                            "workspace_name": top.get("workspace_name"),
                            "source_label": top.get("source_label"),
                            "document_name": c.document_name,
                            "file_name": c.file_name,
                            "file_suffix": c.file_suffix,
                            "file_version": c.file_version,
                            "page": c.page,
                            "page_count": top.get("page_count", 1),
                            "support_level": top.get("support_level", "full"),
                            "block_index": c.block_index,
                            "chunk_index": c.chunk_index,
                            "kind": c.chunk_type,
                            "chunk_type": c.chunk_type,
                            "section_title": c.section_title,
                            "text": c.text,
                            "span_text": sp.text,
                            "char_start": c.char_start,
                            "char_end": c.char_end,
                            "span_char_start": c.span_char_start,
                            "span_char_end": c.span_char_end,
                            "bboxes": overlapping_bboxes(
                                sp.bboxes or [], c.char_start, c.char_end
                            ),
                            "context_before": sp.context_before,
                            "context_after": sp.context_after,
                            "matched_terms": [],
                            "scores": top.get("scores", {}),
                            "source_status": "active",
                            "source_available": True,
                            "is_sample": False,
                        }
                    )
                    added += 1

    sentence_map: Dict[str, SentenceCandidate] = {}
    for item in retrieval["results"]:
        span_id = item["id"]
        candidates = split_span_sentences(span_id, item.get("text") or "")
        for cand in candidates:
            sentence_map[cand.id] = cand
        item["sentence_candidates"] = [
            {"id": c.id, "text": c.text} for c in candidates
        ]

    retrieval["page_anchors"] = build_page_anchors(retrieval["results"])
    retrieval["sentence_map"] = sentence_map
    return retrieval


def _format_retrieval_tool_payload(retrieval: Dict[str, Any]) -> Dict[str, Any]:
    """构造交给模型的工具结果：包含真实片段与页级 anchors，不含未经校验的 bboxes 坐标。"""
    snippets = []
    for item in retrieval["results"]:
        snippets.append(
            {
                "evidence_span_id": item["id"],
                "workspace_name": item.get("workspace_name"),
                "document_name": item.get("document_name"),
                "file_name": item.get("file_name"),
                "page": item.get("page"),
                "section_title": item.get("section_title"),
                "text": item.get("text"),
                "sentence_candidates": item.get("sentence_candidates", []),
            }
        )
    return {
        "case_id": retrieval["case_id"],
        "status": retrieval["status"],
        "empty_reason": retrieval.get("empty_reason"),
        "note": retrieval.get("note"),
        "evidence_snippets": snippets,
        "page_anchors": retrieval.get("page_anchors", []),
    }


_SYSTEM_PROMPT = """你是有据工作台（EvidenceDesk）的证据核验助手。
你必须严格遵守以下规则：
1. 你在生成任何结论前，必须只依据工具 `retrieve_evidence` 返回的 `evidence_snippets` 作答，严禁使用外部常识或自行编造内容。
2. 你必须通过调用 `answer_with_evidence` 工具返回结构化结论列表 `claims`。
3. 每条 `claim` 必须在 `evidence_span_ids` 中填写 `retrieve_evidence` 返回的真实 `evidence_span_id`（或 `sentence_candidates` 中的句子 ID）；禁止编造或修改 ID。
4. 需要更精确地定位到局部句子或条款时，优先选择 `sentence_candidates` 中的句子 ID，或在 `evidence_quotes` 中提供来自对应父级片段的逐字原文子串 `quote`。
5. 若一条结论由多处证据共同支持，请在 `evidence_span_ids` 中同时列出多个证据 ID。
6. 若检索结果为空、不相关或不足以回答用户问题，必须将 `has_insufficient_evidence` 设为 true，在 `insufficient_reason` 中说明缺少什么依据，且不得编造无依据的结论（`claims` 应为空列表，或只保留确实有检索原文支持的条目）。"""


def _extract_tool_output(message: Any) -> AnswerWithEvidenceOutput:
    tool_calls = getattr(message, "tool_calls", None) or []
    for tc in tool_calls:
        fn = getattr(tc, "function", None)
        if fn and getattr(fn, "name", None) == "answer_with_evidence":
            raw_args = getattr(fn, "arguments", "{}") or "{}"
            data = json.loads(raw_args)
            return AnswerWithEvidenceOutput.model_validate(data)

    content = (getattr(message, "content", None) or "").strip()
    if content:
        match = re.search(r"\{[\s\S]*\}", content)
        if match:
            data = json.loads(match.group(0))
            return AnswerWithEvidenceOutput.model_validate(data)

    return AnswerWithEvidenceOutput(
        claims=[],
        has_insufficient_evidence=True,
        insufficient_reason="模型未能按结构化证据格式返回结果，已拦截未核验内容。",
    )


async def generate_grounded_answer(
    *,
    messages: Sequence[Dict[str, str]],
    retrieval: Dict[str, Any],
    query: str,
) -> AnswerWithEvidenceOutput:
    """把检索到的真实片段作为工具结果交给模型，并要求模型通过 answer_with_evidence 返回结构化结论。"""
    if not retrieval["results"]:
        return AnswerWithEvidenceOutput(
            claims=[],
            has_insufficient_evidence=True,
            insufficient_reason=retrieval.get("note")
            or "当前 Case 范围内没有检索到可支持该问题的原文证据片段。",
            summary="当前资料范围内暂无足够证据回答该问题。",
        )

    client = get_async_llm_client()
    model = llm_model()
    params = default_params()

    tool_call_id = "call_retrieve_evidence_1"
    tool_payload = _format_retrieval_tool_payload(retrieval)

    llm_messages: List[Dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        *[{"role": m["role"], "content": m["content"]} for m in messages],
        {
            "role": "assistant",
            "content": "",
            # 思考模式（DeepSeek/Kimi 等）要求带 tool_calls 的 assistant 消息必须回传 reasoning_content
            "reasoning_content": "先按当前 Case 范围调用 retrieve_evidence 检索真实证据片段，再依据检索结果调用 answer_with_evidence 输出结构化结论。",
            "tool_calls": [
                {
                    "id": tool_call_id,
                    "type": "function",
                    "function": {
                        "name": "retrieve_evidence",
                        "arguments": json.dumps(
                            {"case_id": retrieval["case_id"], "query": query},
                            ensure_ascii=False,
                        ),
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": json.dumps(tool_payload, ensure_ascii=False),
        },
    ]

    try:
        resp = await client.chat.completions.create(
            model=model,
            messages=llm_messages,
            tools=[answer_with_evidence_tool],
            tool_choice={
                "type": "function",
                "function": {"name": "answer_with_evidence"},
            },
            **params,
        )
    except Exception:
        # 部分 OpenAI 兼容端点不支持对象形式的 tool_choice，降级为 auto
        resp = await client.chat.completions.create(
            model=model,
            messages=llm_messages,
            tools=[answer_with_evidence_tool],
            tool_choice="auto",
            **params,
        )

    return _extract_tool_output(resp.choices[0].message)


def _find_verified_substring(parent_text: str, quote: str) -> Optional[Tuple[int, int]]:
    """在父级片段原文中验证子串，返回精确的 (start, end) 字符偏移；未命中返回 None。"""
    cleaned = (quote or "").strip().strip("「」『』\"'“”‘’").strip()
    if not cleaned:
        return None
    idx = parent_text.find(cleaned)
    if idx != -1:
        return idx, idx + len(cleaned)

    # 容忍空白字符差异（如换行/多空格），但必须逐字匹配非空白字符序列
    tokens = [re.escape(part) for part in cleaned.split() if part]
    if not tokens:
        return None
    pattern = re.compile(r"\s*".join(tokens))
    match = pattern.search(parent_text)
    if match:
        return match.start(), match.end()
    return None


def _get_or_create_subspan(
    db: Session,
    *,
    parent_span: EvidenceSpan,
    offset_start: int,
    offset_end: int,
    kind: str,
) -> EvidenceSpan:
    """在子串/句子通过程序验证后，才建立或复用对应的 EvidenceSpan。"""
    new_char_start = parent_span.char_start + offset_start
    new_char_end = parent_span.char_start + offset_end
    sub_text = parent_span.text[offset_start:offset_end]

    existing = db.scalar(
        select(EvidenceSpan).where(
            EvidenceSpan.document_version_id == parent_span.document_version_id,
            EvidenceSpan.page == parent_span.page,
            EvidenceSpan.char_start == new_char_start,
            EvidenceSpan.char_end == new_char_end,
            EvidenceSpan.kind == kind,
        )
    )
    if existing is not None:
        return existing

    bboxes = overlapping_bboxes(
        parent_span.bboxes or [], new_char_start, new_char_end
    )
    sub_span = EvidenceSpan(
        id=new_id("span"),
        document_version_id=parent_span.document_version_id,
        page=parent_span.page,
        block_index=parent_span.block_index,
        kind=kind,
        text=sub_text,
        char_start=new_char_start,
        char_end=new_char_end,
        bboxes=bboxes,
        context_before=parent_span.context_before,
        context_after=parent_span.context_after,
    )
    db.add(sub_span)
    db.flush()
    return sub_span


def _span_payload(
    span: EvidenceSpan,
    *,
    version: DocumentVersion,
    document: Document,
    workspace: Workspace,
) -> Dict[str, Any]:
    doc_name = document.display_name or version.file_name
    return {
        "id": span.id,
        "evidence_span_id": span.id,
        "document_version_id": version.id,
        "document_id": document.id,
        "workspace_id": workspace.id,
        "workspace_name": workspace.name,
        "source_label": f"{workspace.name} / {doc_name}",
        "document_name": doc_name,
        "file_name": version.file_name,
        "file_suffix": version.file_suffix,
        "page": span.page,
        "page_count": version.page_count or 1,
        "support_level": version.support_level,
        "block_index": span.block_index,
        "kind": span.kind,
        "text": span.text,
        "char_start": span.char_start,
        "char_end": span.char_end,
        "bboxes": span.bboxes or [],
        "context_before": span.context_before,
        "context_after": span.context_after,
        "is_sample": False,
    }


async def verify_and_persist_claims(
    db: Session,
    *,
    run_id: Optional[str],
    case_id: str,
    principal_id: str,
    query: str,
    raw_output: AnswerWithEvidenceOutput,
    retrieval: Dict[str, Any],
    claim_ids: Optional[Sequence[str]] = None,
    use_llm_support_check: bool = True,
) -> Dict[str, Any]:
    """Day 6 + Day 7：程序校验版本/片段 ID/摘录/位置/删除/范围，再做独立支持性检查并持久化。"""
    retrieved_by_id: Dict[str, Dict[str, Any]] = {
        item["id"]: item for item in retrieval.get("results", [])
    }
    sentence_map: Dict[str, SentenceCandidate] = retrieval.get("sentence_map", {})
    allowed_version_ids, allowed_doc_ids = load_case_scope_sets(db, case_id)

    # 确保存在可关联的 Run 记录
    run = db.get(Run, run_id) if run_id else None
    if run is None:
        run = Run(
            id=run_id or new_id("run"),
            case_id=case_id,
            status="completed",
            query=query,
            scope_snapshot=retrieval.get("scope_snapshot", {}),
            scope_hash=retrieval.get("scope_hash"),
            retrieval_log_id=retrieval.get("retrieval_log_id"),
            finished_at=utcnow(),
        )
        db.add(run)
        db.flush()

    verified_claims: List[VerifiedClaimOut] = []
    verified_spans_by_id: Dict[str, Dict[str, Any]] = {}

    for idx, raw_claim in enumerate(raw_output.claims):
        cid = (
            claim_ids[idx]
            if claim_ids and idx < len(claim_ids)
            else new_id("claim")
        )
        verified_ids: List[str] = []
        invalid_ids: List[str] = []
        citation_checks: List[CitationCheckItem] = []
        claim_valid_spans: List[Dict[str, Any]] = []
        seen_verified: set[str] = set()

        def _append_verified(span_id: str, payload: Dict[str, Any]) -> None:
            if span_id not in seen_verified:
                seen_verified.add(span_id)
                verified_ids.append(span_id)
                claim_valid_spans.append(payload)
            verified_spans_by_id[span_id] = payload

        # 1) 校验 evidence_span_ids（含整段 ID、预切分句子 ID，及版本/范围/删除/摘录位置校验）
        for ref_id in raw_claim.evidence_span_ids:
            if ref_id in sentence_map:
                cand = sentence_map[ref_id]
                check, loaded = validate_span_citation(
                    db,
                    ref_id=ref_id,
                    span_id=cand.parent_span_id,
                    case_id=case_id,
                    principal_id=principal_id,
                    allowed_version_ids=allowed_version_ids,
                    allowed_doc_ids=allowed_doc_ids,
                )
                if not check.valid or loaded is None:
                    citation_checks.append(check)
                    invalid_ids.append(ref_id)
                    continue
                parent_span, version, document, workspace = loaded
                sub_span = _get_or_create_subspan(
                    db,
                    parent_span=parent_span,
                    offset_start=cand.offset_start,
                    offset_end=cand.offset_end,
                    kind="sentence",
                )
                sub_check, _ = validate_span_citation(
                    db,
                    ref_id=ref_id,
                    span_id=sub_span.id,
                    case_id=case_id,
                    principal_id=principal_id,
                    allowed_version_ids=allowed_version_ids,
                    allowed_doc_ids=allowed_doc_ids,
                )
                citation_checks.append(sub_check)
                if not sub_check.valid:
                    invalid_ids.append(ref_id)
                    continue
                _append_verified(
                    sub_span.id,
                    _span_payload(
                        sub_span, version=version, document=document, workspace=workspace
                    ),
                )
                continue

            check, loaded = validate_span_citation(
                db,
                ref_id=ref_id,
                span_id=ref_id,
                case_id=case_id,
                principal_id=principal_id,
                allowed_version_ids=allowed_version_ids,
                allowed_doc_ids=allowed_doc_ids,
            )
            citation_checks.append(check)
            if not check.valid or loaded is None:
                invalid_ids.append(ref_id)
                continue
            span, version, document, workspace = loaded
            base_payload = dict(retrieved_by_id.get(ref_id, {}))
            base_payload.update(
                _span_payload(span, version=version, document=document, workspace=workspace)
            )
            _append_verified(span.id, base_payload)

        # 2) 校验模型提出的原文子串；仅在父级校验 + 子串验证双通过后建立 EvidenceSpan
        for qref in raw_claim.evidence_quotes:
            check, loaded = validate_span_citation(
                db,
                ref_id=qref.evidence_span_id,
                span_id=qref.evidence_span_id,
                case_id=case_id,
                principal_id=principal_id,
                allowed_version_ids=allowed_version_ids,
                allowed_doc_ids=allowed_doc_ids,
            )
            if not check.valid or loaded is None:
                citation_checks.append(check)
                invalid_ids.append(f"{qref.evidence_span_id}:{check.reason_code.lower()}")
                continue
            parent_span, version, document, workspace = loaded
            offsets = _find_verified_substring(parent_span.text, qref.quote)
            if offsets is None:
                citation_checks.append(
                    CitationCheckItem(
                        ref_id=qref.evidence_span_id,
                        resolved_span_id=parent_span.id,
                        valid=False,
                        reason_code="QUOTE_MISMATCH",
                        detail="模型提出的原文子串未在父级片段中找到",
                        document_version_id=version.id,
                        document_name=document.display_name or version.file_name,
                        workspace_name=workspace.name,
                        page=parent_span.page,
                    )
                )
                invalid_ids.append(f"{qref.evidence_span_id}:quote_mismatch")
                continue
            sub_span = _get_or_create_subspan(
                db,
                parent_span=parent_span,
                offset_start=offsets[0],
                offset_end=offsets[1],
                kind="quote",
            )
            sub_check, _ = validate_span_citation(
                db,
                ref_id=qref.evidence_span_id,
                span_id=sub_span.id,
                case_id=case_id,
                principal_id=principal_id,
                allowed_version_ids=allowed_version_ids,
                allowed_doc_ids=allowed_doc_ids,
            )
            citation_checks.append(sub_check)
            if not sub_check.valid:
                invalid_ids.append(f"{qref.evidence_span_id}:{sub_check.reason_code.lower()}")
                continue
            _append_verified(
                sub_span.id,
                _span_payload(
                    sub_span, version=version, document=document, workspace=workspace
                ),
            )

        is_citation_valid = len(verified_ids) > 0
        validation_status = "validated" if is_citation_valid else "invalid"

        # 3) Day 7 支持性检查：严格独立于“原文存在”校验
        support_result = await check_claim_support(
            raw_claim.text,
            claim_valid_spans,
            claim_confidence=raw_claim.confidence,
            claim_statement_type=raw_claim.statement_type,
            use_llm=use_llm_support_check,
        )

        claim_row = Claim(
            id=cid,
            run_id=run.id,
            text=raw_claim.text,
            evidence_span_ids=verified_ids,
            invalid_evidence_ids=invalid_ids,
            citation_checks=[c.model_dump() for c in citation_checks],
            confidence=raw_claim.confidence,
            validation_status=validation_status,
            support_status=support_result.support_status,
            support_reason=support_result.support_reason,
            statement_type=support_result.statement_type,
            omitted_conditions=support_result.omitted_conditions,
        )
        db.add(claim_row)
        verified_claims.append(serialize_claim(claim_row))

    run.status = "completed"
    run.finished_at = utcnow()
    db.commit()

    has_supported_claim = any(
        c.validation_status == "validated"
        and c.support_status in ("supported", "partially_supported")
        for c in verified_claims
    )
    has_insufficient = raw_output.has_insufficient_evidence or not has_supported_claim
    insufficient_reason = raw_output.insufficient_reason
    if has_insufficient and not insufficient_reason:
        insufficient_reason = (
            "未找到通过引用校验与支持性检查的证据片段，无法给出有依据的结论。"
            if not verified_claims
            else "结论缺少有效引用或原文未支持结论，请查看核验理由并人工复核。"
        )

    return {
        "run_id": run.id,
        "claims": [c.model_dump() for c in verified_claims],
        "evidence_spans": list(verified_spans_by_id.values()),
        "has_insufficient_evidence": has_insufficient,
        "insufficient_reason": insufficient_reason,
        "summary": raw_output.summary,
        "is_sample": False,
    }


_SUPPORT_LABELS = {
    "supported": "支持",
    "partially_supported": "部分支持",
    "unsupported": "未找到支持",
    "needs_human_review": "待人工判断",
}


def format_grounded_summary_text(verified_result: Dict[str, Any]) -> str:
    """基于已核验结论或无依据状态生成简洁的对话文本总结（不把‘原文存在’等同于‘结论可靠’）。"""
    claims = [
        c
        for c in verified_result.get("claims", [])
        if c.get("validation_status") == "validated"
        and c.get("effective_support_status", c.get("support_status"))
        in ("supported", "partially_supported", "needs_human_review")
    ]
    if not claims:
        reason = (
            verified_result.get("insufficient_reason")
            or "当前资料范围内没有找到足够支持该问题的证据。"
        )
        return f"**无依据回答提示**：{reason}"

    lines = []
    if verified_result.get("summary"):
        lines.append(verified_result["summary"])
        lines.append("")
    for idx, claim in enumerate(claims, start=1):
        suffix = f"（{claim['confidence']}）" if claim.get("confidence") else ""
        st = claim.get("effective_support_status") or claim.get("support_status") or "needs_human_review"
        st_label = _SUPPORT_LABELS.get(st, st)
        lines.append(
            f"{idx}. {claim['text']}{suffix} `[{st_label} · {claim['source_count']} 处原文]`"
        )
    if verified_result.get("has_insufficient_evidence") and verified_result.get(
        "insufficient_reason"
    ):
        lines.append("")
        lines.append(f"> 补充说明（证据不足）：{verified_result['insufficient_reason']}")
    return "\n".join(lines)
