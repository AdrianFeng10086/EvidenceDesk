'use client';

import { useMemo, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Clock,
  Crosshair,
  FileText,
  FolderOpen,
  Loader2,
  ShieldCheck,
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
import type { ClaimReady, EvidenceSpanSample } from '@/lib/types/stream-events';
import { cn } from '@/lib/utils';

/**
 * answer_with_evidence 工具调用的自定义 Tool UI。
 *
 * - 生成过程中显示“待核验”结论；引用校验通过后才显示“已核验”标记
 * - 逐条结论显示关联来源数量，支持展开每条结论对应的多文件/跨空间来源卡片
 * - 展示来源文件、来源空间、页码、摘录与支持的结论
 * - 无依据回答状态单独呈现，不伪装为有依据的结论
 * - 点击“定位”直接调用 evidence-locator，不改造 DocumentReference/Sources 承载坐标
 */
export const AnswerWithEvidenceCard = makeAssistantToolUI<
  AnswerWithEvidenceToolArgs,
  AnswerWithEvidenceToolResult
>({
  toolName: 'answer_with_evidence',
  render: function AnswerWithEvidenceCardImpl({ result, status }) {
    const isRunning = status.type === 'running';
    const claims = useMemo(() => result?.claims ?? [], [result]);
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
    const [inlineError, setInlineError] = useState<string | null>(null);

    const validatedCount = claims.filter(
      (claim) => claim.validation_status === 'validated'
    ).length;
    const pendingCount = claims.filter(
      (claim) => claim.validation_status === 'pending'
    ).length;
    const hasInsufficient = Boolean(result?.has_insufficient_evidence);
    const isNoEvidenceState =
      !isRunning &&
      Boolean(result) &&
      (validatedCount === 0 || (claims.length === 0 && hasInsufficient));

    const toggleClaim = (claimId: string) => {
      setExpandedClaims((prev) => ({ ...prev, [claimId]: !prev[claimId] }));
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
      <div className="my-2 max-w-[92%] overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/80 px-4 py-2.5 text-xs">
          <div className="flex items-center gap-2 font-medium text-slate-700">
            <ShieldCheck className="h-4 w-4 text-sky-700" />
            <span>结构化结论与证据核验</span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {pendingCount > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] text-amber-700">
                <Loader2 className="h-3 w-3 animate-spin" />
                {pendingCount} 条待核验
              </span>
            )}
            {validatedCount > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                <CheckCircle2 className="h-3 w-3" />
                {validatedCount} 条已核验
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
            正在基于检索片段生成并核验结论…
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
                    '未检索到可核验的原文依据，系统不会在无依据时给出肯定性结论。'}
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
              const invalidCount = claim.invalid_evidence_ids?.length ?? 0;

              return (
                <div key={claim.id} className="px-4 py-3">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-slate-100 text-[11px] font-medium text-slate-600">
                          {index + 1}
                        </span>
                        <ValidationBadge status={claim.validation_status} />
                        {claim.confidence && (
                          <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] text-slate-600">
                            限定：{claim.confidence}
                          </span>
                        )}
                      </div>

                      <p className="mt-1.5 text-sm leading-relaxed text-slate-800">
                        {claim.text}
                      </p>

                      {invalidCount > 0 && (
                        <p className="mt-1 text-[11px] text-amber-700">
                          已拦截 {invalidCount} 处无效或不存在的证据引用，未生成跳转链接。
                        </p>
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
                              支持结论：{claim.text}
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

function ValidationBadge({ status }: { status: ClaimReady['validation_status'] }) {
  if (status === 'validated') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
        <CheckCircle2 className="h-3 w-3" />
        已核验
      </span>
    );
  }
  if (status === 'invalid') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-[10px] font-medium text-red-700">
        <AlertTriangle className="h-3 w-3" />
        引用未核验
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
