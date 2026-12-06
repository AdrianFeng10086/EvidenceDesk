'use client';

import { useMemo, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Clock,
  Crosshair,
  Edit3,
  FileText,
  FolderOpen,
  HelpCircle,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  UserCheck,
} from 'lucide-react';

import { makeAssistantToolUI } from '@assistant-ui/react';

import type {
  AnswerWithEvidenceToolArgs,
  AnswerWithEvidenceToolResult,
} from '@/lib/chat-adapter';
import {
  isTextFileName,
  locateInputFromEvidenceSpan,
  useEvidenceLocator,
} from '@/lib/stores/evidence-locator';
import type {
  ClaimReady,
  EvidenceSpanSample,
  StatementType,
  SupportStatus,
} from '@/lib/types/stream-events';
import { cn } from '@/lib/utils';

const SUPPORT_OPTIONS: { value: SupportStatus; label: string }[] = [
  { value: 'supported', label: '支持' },
  { value: 'partially_supported', label: '部分支持' },
  { value: 'unsupported', label: '未找到支持' },
  { value: 'needs_human_review', label: '待人工判断' },
];

/**
 * answer_with_evidence 工具调用的自定义 Tool UI（Day 6 + Day 7）。
 *
 * - 严格区分“原文已定位（程序引用校验）”与“支持/部分支持/未找到支持/待人工判断（支持性检查）”，
 *   绝不把“原文存在”自动显示为“结论可靠”。
 * - 区分“原文直接陈述”与“模型推断”，展示可核对理由与被忽略的例外条件。
 * - 提供人工纠正支持状态与重新校验来源入口。
 * - 点击“定位”直接调用 evidence-locator，不改造 DocumentReference/Sources 承载坐标。
 */
export const AnswerWithEvidenceCard = makeAssistantToolUI<
  AnswerWithEvidenceToolArgs,
  AnswerWithEvidenceToolResult
>({
  toolName: 'answer_with_evidence',
  render: function AnswerWithEvidenceCardImpl({ result, status }) {
    const isRunning = status.type === 'running';
    const baseClaims = useMemo(() => result?.claims ?? [], [result]);
    const [claimOverrides, setClaimOverrides] = useState<Record<string, ClaimReady>>({});

    const claims = useMemo(
      () => baseClaims.map((claim) => claimOverrides[claim.id] ?? claim),
      [baseClaims, claimOverrides]
    );

    const spansById = useMemo(() => {
      const map = new Map<string, EvidenceSpanSample>();
      for (const span of result?.evidence_spans ?? []) {
        map.set(span.id, span);
      }
      return map;
    }, [result]);

    const target = useEvidenceLocator((state) => state.target);
    const locate = useEvidenceLocator((state) => state.locate);

    const [expandedClaims, setExpandedClaims] = useState<Record<string, boolean>>({});
    const [editingClaimId, setEditingClaimId] = useState<string | null>(null);
    const [draftStatus, setDraftStatus] = useState<SupportStatus>('needs_human_review');
    const [draftReason, setDraftReason] = useState('');
    const [savingClaimId, setSavingClaimId] = useState<string | null>(null);
    const [revalidatingClaimId, setRevalidatingClaimId] = useState<string | null>(null);
    const [inlineError, setInlineError] = useState<string | null>(null);

    const supportedCount = claims.filter((claim) => {
      const eff = claim.effective_support_status ?? claim.support_status;
      return (
        claim.validation_status === 'validated' &&
        (eff === 'supported' || eff === 'partially_supported')
      );
    }).length;
    const pendingCount = claims.filter(
      (claim) => claim.validation_status === 'pending'
    ).length;
    const hasInsufficient = Boolean(result?.has_insufficient_evidence);
    const isNoEvidenceState =
      !isRunning &&
      Boolean(result) &&
      (claims.length === 0 || (supportedCount === 0 && hasInsufficient));

    const toggleClaim = (claimId: string) => {
      setExpandedClaims((prev) => ({ ...prev, [claimId]: !prev[claimId] }));
    };

    const openEditor = (claim: ClaimReady) => {
      const current =
        claim.human_override_status ??
        claim.effective_support_status ??
        claim.support_status ??
        'needs_human_review';
      setEditingClaimId(claim.id);
      setDraftStatus(current);
      setDraftReason(claim.human_override_reason ?? '');
      setInlineError(null);
    };

    const handleSaveOverride = async (claimId: string) => {
      setSavingClaimId(claimId);
      setInlineError(null);
      try {
        const resp = await fetch(`/api/claims/${encodeURIComponent(claimId)}/support`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            support_status: draftStatus,
            reason: draftReason.trim() || null,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) {
          throw new Error(data?.error?.message ?? `修改失败: HTTP ${resp.status}`);
        }
        setClaimOverrides((prev) => ({ ...prev, [claimId]: data as ClaimReady }));
        setEditingClaimId(null);
      } catch (err) {
        setInlineError(err instanceof Error ? err.message : '保存人工修正失败');
      } finally {
        setSavingClaimId(null);
      }
    };

    const handleRevalidate = async (claimId: string) => {
      setRevalidatingClaimId(claimId);
      setInlineError(null);
      try {
        const resp = await fetch(
          `/api/claims/${encodeURIComponent(claimId)}/revalidate`,
          { method: 'POST' }
        );
        const data = await resp.json();
        if (!resp.ok) {
          throw new Error(data?.error?.message ?? `重验失败: HTTP ${resp.status}`);
        }
        setClaimOverrides((prev) => ({ ...prev, [claimId]: data as ClaimReady }));
      } catch (err) {
        setInlineError(err instanceof Error ? err.message : '重新校验来源失败');
      } finally {
        setRevalidatingClaimId(null);
      }
    };

    const handleLocate = (span: EvidenceSpanSample) => {
      const input = locateInputFromEvidenceSpan(span);
      if (!input) {
        setInlineError('该证据缺少文档版本信息，无法定位到原文。');
        return;
      }
      setInlineError(null);
      locate(input);
    };

    return (
      <div className="my-2 max-w-[95%] overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/80 px-4 py-2.5 text-xs">
          <div className="flex items-center gap-2 font-medium text-slate-700">
            <ShieldCheck className="h-4 w-4 text-sky-700" />
            <span>结构化结论、引用校验与支持性检查</span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {pendingCount > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] text-amber-700">
                <Loader2 className="h-3 w-3 animate-spin" />
                {pendingCount} 条待核验
              </span>
            )}
            {supportedCount > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                <CheckCircle2 className="h-3 w-3" />
                {supportedCount} 条有原文支持
              </span>
            )}
            {isNoEvidenceState && (
              <span className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                <AlertTriangle className="h-3 w-3" />
                无依据回答状态
              </span>
            )}
          </div>
        </div>

        {inlineError && (
          <div className="flex items-start gap-2 border-b border-red-200 bg-red-50 px-4 py-2 text-xs text-red-700">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
            <span className="min-w-0 flex-1 break-words">{inlineError}</span>
          </div>
        )}

        {/* Loading without claims yet */}
        {isRunning && claims.length === 0 && (
          <div className="flex items-center gap-2 px-4 py-3 text-sm text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin text-sky-600" />
            正在基于检索片段生成并执行引用与支持性核验…
          </div>
        )}

        {/* 无依据回答状态 */}
        {isNoEvidenceState && (
          <div className="border-b border-amber-200 bg-amber-50/70 px-4 py-3 text-xs leading-relaxed text-amber-900">
            <div className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0 text-amber-600" />
              <div>
                <p className="font-medium">当前检索范围内没有足够证据支持该问题</p>
                <p className="mt-1 text-amber-800">
                  {result?.insufficient_reason ||
                    '未检索到可核验且支持结论的原文依据，系统不会在无依据时给出肯定性结论。'}
                </p>
              </div>
            </div>
          </div>
        )}

        {/* 逐条结论列表 */}
        {claims.length > 0 && (
          <div className="divide-y divide-slate-100">
            {claims.map((claim, index) => {
              const linkedSpans = claim.evidence_span_ids
                .map((id) => spansById.get(id))
                .filter((item): item is EvidenceSpanSample => Boolean(item));
              const sourceCount =
                claim.validation_status === 'validated'
                  ? linkedSpans.length || claim.source_count || claim.evidence_span_ids.length
                  : 0;
              const isExpanded = Boolean(expandedClaims[claim.id]);
              const invalidChecks = (claim.citation_checks ?? []).filter((c) => !c.valid);
              const invalidCount = Math.max(
                claim.invalid_evidence_ids?.length ?? 0,
                invalidChecks.length
              );
              const effectiveSupport: SupportStatus =
                claim.human_override_status ??
                claim.effective_support_status ??
                claim.support_status ??
                'needs_human_review';
              const isEditing = editingClaimId === claim.id;

              return (
                <div key={claim.id} className="px-4 py-3">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      {/* 徽标栏：严格分离“引用存在”与“支持性结果”，并区分“原文直接陈述/模型推断” */}
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="inline-flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-slate-100 text-[11px] font-medium text-slate-600">
                          {index + 1}
                        </span>
                        <CitationBadge status={claim.validation_status} />
                        {claim.validation_status !== 'pending' && (
                          <SupportStatusBadge status={effectiveSupport} />
                        )}
                        <StatementTypeBadge type={claim.statement_type ?? 'inferred'} />
                        {claim.human_override_status && (
                          <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-700">
                            <UserCheck className="h-3 w-3" />
                            人工已修正
                          </span>
                        )}
                        {claim.stale && (
                          <span className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-900">
                            <Clock className="h-3 w-3" />
                            已过期（范围或事实已变更）
                          </span>
                        )}
                        {claim.confidence && (
                          <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] text-slate-600">
                            限定：{claim.confidence}
                          </span>
                        )}
                      </div>

                      <p className="mt-1.5 text-sm leading-relaxed text-slate-800">
                        {claim.text}
                      </p>

                      {/* 可核对的支持性理由 */}
                      {claim.validation_status !== 'pending' && claim.support_reason && (
                        <p className="mt-1 text-xs leading-relaxed text-slate-500">
                          核验理由：{claim.support_reason}
                        </p>
                      )}

                      {/* 人工修正理由 */}
                      {claim.human_override_reason && (
                        <p className="mt-1 text-xs leading-relaxed text-indigo-700">
                          人工备注：{claim.human_override_reason}
                        </p>
                      )}

                      {/* 忽略的例外/前提条件提示 */}
                      {claim.omitted_conditions && claim.omitted_conditions.length > 0 && (
                        <div className="mt-1.5 rounded-md border border-amber-200 bg-amber-50/80 px-2.5 py-1.5 text-[11px] text-amber-800">
                          <span className="font-medium">原文存在未体现在结论中的限定/例外条件：</span>
                          {claim.omitted_conditions.join('；')}
                        </div>
                      )}

                      {/* 无效引用明细（不存在、旧版本错引、已删除、越界、空间不可用） */}
                      {invalidCount > 0 && (
                        <div className="mt-1.5 rounded-md border border-red-200 bg-red-50/70 px-2.5 py-1.5 text-[11px] text-red-700">
                          <span className="font-medium">
                            已拦截 {invalidCount} 处无效引用（未生成有效链接）：
                          </span>
                          {invalidChecks.length > 0
                            ? invalidChecks.map((c) => c.detail).join('；')
                            : '证据 ID 不存在或未通过程序校验'}
                        </div>
                      )}

                      {/* 人工纠正与重验操作栏 */}
                      {claim.validation_status !== 'pending' && (
                        <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
                          <button
                            type="button"
                            onClick={() =>
                              isEditing ? setEditingClaimId(null) : openEditor(claim)
                            }
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-slate-600 transition-colors hover:border-indigo-300 hover:text-indigo-700"
                          >
                            <Edit3 className="h-3 w-3" />
                            {isEditing ? '取消修正' : '修正支持状态'}
                          </button>
                          <button
                            type="button"
                            disabled={revalidatingClaimId === claim.id}
                            onClick={() => void handleRevalidate(claim.id)}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-slate-600 transition-colors hover:border-sky-300 hover:text-sky-700 disabled:opacity-50"
                          >
                            <RefreshCw
                              className={cn(
                                'h-3 w-3',
                                revalidatingClaimId === claim.id && 'animate-spin'
                              )}
                            />
                            重新校验来源
                          </button>
                        </div>
                      )}

                      {/* 人工纠正表单 */}
                      {isEditing && (
                        <div className="mt-2 rounded-lg border border-indigo-200 bg-indigo-50/40 p-2.5 text-xs">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {SUPPORT_OPTIONS.map((opt) => (
                              <button
                                key={opt.value}
                                type="button"
                                onClick={() => setDraftStatus(opt.value)}
                                className={cn(
                                  'rounded-full border px-2.5 py-0.5 text-[11px] transition-colors',
                                  draftStatus === opt.value
                                    ? 'border-indigo-500 bg-indigo-600 text-white'
                                    : 'border-slate-300 bg-white text-slate-600 hover:border-indigo-300'
                                )}
                              >
                                {opt.label}
                              </button>
                            ))}
                          </div>
                          <input
                            type="text"
                            value={draftReason}
                            onChange={(e) => setDraftReason(e.target.value)}
                            placeholder="可选：填写人工核对理由…"
                            className="mt-2 w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 placeholder:text-slate-400 focus:border-indigo-400 focus:outline-none"
                          />
                          <div className="mt-2 flex items-center gap-2">
                            <button
                              type="button"
                              disabled={savingClaimId === claim.id}
                              onClick={() => void handleSaveOverride(claim.id)}
                              className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
                            >
                              {savingClaimId === claim.id && (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              )}
                              保存人工修正
                            </button>
                            <button
                              type="button"
                              onClick={() => setEditingClaimId(null)}
                              className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      )}
                    </div>

                    {sourceCount > 0 ? (
                      <button
                        type="button"
                        onClick={() => toggleClaim(claim.id)}
                        aria-expanded={isExpanded}
                        className="mt-0.5 inline-flex flex-shrink-0 items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:border-sky-300 hover:bg-sky-50 hover:text-sky-700"
                      >
                        <span>{sourceCount} 处来源</span>
                        <ChevronDown
                          className={cn(
                            'h-3.5 w-3.5 transition-transform',
                            isExpanded && 'rotate-180'
                          )}
                        />
                      </button>
                    ) : (
                      <span className="mt-0.5 flex-shrink-0 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] text-slate-400">
                        0 处来源
                      </span>
                    )}
                  </div>

                  {/* 展开该条结论关联的真实证据来源（支持多文件、跨空间） */}
                  {isExpanded && linkedSpans.length > 0 && (
                    <div className="mt-2.5 space-y-2 rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
                      {linkedSpans.map((span) => {
                        const isText = isTextFileName(
                          span.file_name ?? span.document_name
                        );
                        const isActive =
                          !!target &&
                          target.documentVersionId === span.document_version_id &&
                          (target.spanId === span.id ||
                            (!target.spanId && target.page === span.page));

                        return (
                          <div
                            key={`${claim.id}-${span.id}`}
                            className={cn(
                              'rounded-lg border bg-white p-2.5 text-xs transition-colors',
                              isActive
                                ? 'border-red-300 bg-red-50/40'
                                : 'border-slate-200 hover:border-slate-300'
                            )}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                                {span.workspace_name && (
                                  <span className="inline-flex items-center gap-1 rounded-full border border-sky-200 bg-sky-50 px-2 py-0.5 text-[10px] font-medium text-sky-700">
                                    <FolderOpen className="h-3 w-3" />
                                    {span.workspace_name}
                                  </span>
                                )}
                                <span
                                  className="inline-flex items-center gap-1 font-medium text-slate-700"
                                  title={span.document_name}
                                >
                                  <FileText className="h-3 w-3 text-slate-400" />
                                  <span className="max-w-[220px] truncate">
                                    {span.document_name}
                                  </span>
                                </span>
                                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-500">
                                  {isText ? '纯文本段落' : `第 ${span.page} 页`}
                                </span>
                              </div>

                              <button
                                type="button"
                                onClick={() => handleLocate(span)}
                                className="inline-flex flex-shrink-0 items-center gap-1 rounded-md border border-slate-300 bg-white px-2 py-0.5 text-[11px] text-slate-600 transition-colors hover:border-red-300 hover:text-red-700"
                                title="在右侧原文中定位并高亮"
                              >
                                <Crosshair className="h-3 w-3" />
                                定位
                              </button>
                            </div>

                            <blockquote className="mt-1.5 border-l-2 border-sky-300 pl-2.5 leading-relaxed text-slate-700">
                              {span.text}
                            </blockquote>

                            <div className="mt-1.5 text-[10px] text-slate-400">
                              关联结论：{claim.text}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* 部分有依据、部分无依据时的补充提示 */}
        {!isNoEvidenceState && hasInsufficient && result?.insufficient_reason && (
          <div className="border-t border-amber-200 bg-amber-50/70 px-4 py-2.5 text-xs text-amber-800">
            <span className="font-medium">证据不足提示：</span>
            {result.insufficient_reason}
          </div>
        )}
      </div>
    );
  },
});

/** 程序引用校验徽标：只代表“原文片段/版本/位置存在”，不代表“结论可靠”。 */
function CitationBadge({ status }: { status: ClaimReady['validation_status'] }) {
  if (status === 'validated') {
    return (
      <span
        title="仅表示原文版本、片段 ID 与位置通过程序校验，不等同于结论可靠"
        className="inline-flex items-center gap-1 rounded-full border border-sky-200 bg-sky-50 px-2 py-0.5 text-[10px] font-medium text-sky-700"
      >
        <FileText className="h-3 w-3" />
        原文已定位
      </span>
    );
  }
  if (status === 'invalid') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-[10px] font-medium text-red-700">
        <AlertTriangle className="h-3 w-3" />
        引用无效
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-700">
      <Clock className="h-3 w-3" />
      待核验
    </span>
  );
}

/** 支持性检查徽标：明确区分 支持 / 部分支持 / 未找到支持 / 待人工判断。 */
function SupportStatusBadge({ status }: { status: SupportStatus }) {
  switch (status) {
    case 'supported':
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
          <CheckCircle2 className="h-3 w-3" />
          支持
        </span>
      );
    case 'partially_supported':
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-800">
          <AlertTriangle className="h-3 w-3" />
          部分支持
        </span>
      );
    case 'unsupported':
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-[10px] font-medium text-red-700">
          <AlertCircle className="h-3 w-3" />
          未找到支持
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-violet-200 bg-violet-50 px-2 py-0.5 text-[10px] font-medium text-violet-700">
          <HelpCircle className="h-3 w-3" />
          待人工判断
        </span>
      );
  }
}

/** 陈述性质徽标：区分“原文直接陈述”与“模型推断”。 */
function StatementTypeBadge({ type }: { type: StatementType }) {
  if (type === 'direct') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-100 px-2 py-0.5 text-[10px] text-slate-600">
        原文直接陈述
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[10px] text-slate-600">
      <Sparkles className="h-3 w-3 text-slate-400" />
      模型推断
    </span>
  );
}
