'use client';

import { useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ClipboardCheck,
  Crosshair,
  GitCompare,
  HelpCircle,
  Loader2,
  Send,
  ShieldAlert,
} from 'lucide-react';

import { makeAssistantToolUI, useThreadRuntime } from '@assistant-ui/react';

import { upsertFacts } from '@/lib/api/checklist';
import {
  locateInputFromEvidenceSpan,
  useEvidenceLocator,
} from '@/lib/stores/evidence-locator';
import type { EvidenceSpanSample } from '@/lib/types/stream-events';

interface BlockedResult {
  blocked?: boolean;
  error_code?: string;
  message?: string;
}

interface ReadSpanResult extends BlockedResult {
  span?: EvidenceSpanSample;
  neighbors?: { evidence_span_id: string; page: number; text: string }[];
}

interface CompareResult extends BlockedResult {
  topic?: string;
  comparison_kind?: string;
  left?: EvidenceSpanSample & { file_version?: number };
  right?: EvidenceSpanSample & { file_version?: number };
  differences?: string[];
}

interface RequestFactResult extends BlockedResult {
  case_id?: string;
  fact_key?: string;
  label?: string;
  question?: string;
  reason?: string;
  input_type?: 'text' | 'number' | 'date' | 'select' | 'boolean';
  options?: string[];
  unit?: string | null;
}

interface UpdateChecklistResult extends BlockedResult {
  case_id?: string;
  updated_count?: number;
  rejected_count?: number;
  items?: {
    id: string;
    requirement: string;
    premise?: string | null;
    status: string;
    evaluation_reason?: string | null;
  }[];
}

function BlockedNotice({ result }: { result: BlockedResult }) {
  return (
    <div className="my-2 flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-700">
      <ShieldAlert className="mt-0.5 h-4 w-4 flex-shrink-0" />
      <div>
        <div className="font-medium">
          安全策略已拦截（{result.error_code ?? 'BLOCKED'}）
        </div>
        <p className="mt-0.5">{result.message}</p>
      </div>
    </div>
  );
}

export const ReadSpanCard = makeAssistantToolUI<
  { span_id: string; include_neighbors?: boolean },
  ReadSpanResult
>({
  toolName: 'read_span',
  render: function ReadSpanCardImpl({ args, result, status }) {
    const locate = useEvidenceLocator((s) => s.locate);
    if (result?.blocked) return <BlockedNotice result={result} />;
    const span = result?.span;
    return (
      <div className="my-2 max-w-[90%] rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs shadow-sm">
        <div className="flex items-center justify-between gap-2 text-slate-600">
          <div className="flex items-center gap-1.5 font-medium">
            <BookOpen className="h-3.5 w-3.5 text-sky-600" />
            <span>
              精读原文片段：
              {span
                ? `${span.workspace_name ? `${span.workspace_name} / ` : ''}${span.document_name} 第 ${span.page} 页`
                : args?.span_id}
            </span>
          </div>
          {span && (
            <button
              type="button"
              onClick={() => {
                const input = locateInputFromEvidenceSpan(span);
                if (input) locate(input);
              }}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2 py-0.5 text-[11px] text-slate-600 hover:border-red-300 hover:text-red-700"
            >
              <Crosshair className="h-3 w-3" />
              定位
            </button>
          )}
        </div>
        {status.type === 'running' && !result ? (
          <div className="mt-2 flex items-center gap-1.5 text-slate-400">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            正在校验权限并读取原文…
          </div>
        ) : span ? (
          <blockquote className="mt-2 border-l-2 border-sky-300 pl-2.5 leading-relaxed text-slate-700">
            {span.text}
          </blockquote>
        ) : null}
      </div>
    );
  },
});

export const CompareRequirementsCard = makeAssistantToolUI<
  { left_span_id: string; right_span_id: string; topic?: string },
  CompareResult
>({
  toolName: 'compare_requirements',
  render: function CompareRequirementsCardImpl({ args, result, status }) {
    const locate = useEvidenceLocator((s) => s.locate);
    if (result?.blocked) return <BlockedNotice result={result} />;

    const renderSide = (
      tag: string,
      side?: EvidenceSpanSample & { file_version?: number }
    ) => {
      if (!side) return null;
      return (
        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <span className="rounded bg-sky-100 px-1.5 py-0.5 text-[10px] font-medium text-sky-800">
                {tag}
              </span>
              <span className="ml-1.5 font-medium text-slate-800">
                {side.workspace_name ? `${side.workspace_name} / ` : ''}
                {side.document_name}
                {side.file_version ? ` v${side.file_version}` : ''} · 第 {side.page} 页
              </span>
            </div>
            <button
              type="button"
              onClick={() => {
                const input = locateInputFromEvidenceSpan(side);
                if (input) locate(input);
              }}
              className="inline-flex flex-shrink-0 items-center gap-1 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[10px] text-slate-600 hover:border-red-300 hover:text-red-700"
            >
              <Crosshair className="h-3 w-3" />
              定位
            </button>
          </div>
          <p className="mt-1.5 leading-relaxed text-slate-700">{side.text}</p>
        </div>
      );
    };

    return (
      <div className="my-2 max-w-[94%] rounded-xl border border-slate-200 bg-white p-3.5 text-xs shadow-sm">
        <div className="flex items-center gap-1.5 font-medium text-slate-800">
          <GitCompare className="h-4 w-4 text-sky-600" />
          <span>条款对照：{result?.topic ?? args?.topic ?? '两处材料比较'}</span>
        </div>

        {status.type === 'running' && !result ? (
          <div className="mt-2 flex items-center gap-1.5 text-slate-400">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            正在校验并比对两处原文条款…
          </div>
        ) : (
          <>
            <div className="mt-2.5 grid gap-2 sm:grid-cols-2">
              {renderSide('来源 A', result?.left)}
              {renderSide('来源 B', result?.right)}
            </div>
            {result?.differences && result.differences.length > 0 && (
              <div className="mt-2.5 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-amber-900">
                <div className="font-medium">程序识别的关键差异：</div>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {result.differences.map((diff, i) => (
                    <li key={i}>{diff}</li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </div>
    );
  },
});

export const RequestFactCard = makeAssistantToolUI<
  { fact_key: string; question: string; reason: string },
  RequestFactResult
>({
  toolName: 'request_fact',
  render: function RequestFactCardImpl({ args, result }) {
    const threadRuntime = useThreadRuntime();
    const [value, setValue] = useState('');
    const [submitting, setSubmitting] = useState(false);
    const [submitted, setSubmitted] = useState(false);
    const [error, setError] = useState<string | null>(null);

    if (result?.blocked) return <BlockedNotice result={result} />;

    const factKey = result?.fact_key ?? args?.fact_key ?? '';
    const label = result?.label ?? factKey;
    const question = result?.question ?? args?.question ?? '请补充关键事实';
    const reason = result?.reason ?? args?.reason ?? '';
    const options = result?.options ?? [];
    const inputType = result?.input_type ?? 'text';
    const caseId = result?.case_id;

    const handleSubmit = async () => {
      const trimmed = value.trim();
      if (!trimmed) return;
      setSubmitting(true);
      setError(null);
      try {
        if (caseId && factKey) {
          await upsertFacts(
            caseId,
            [
              {
                key: factKey,
                label,
                value: trimmed,
                unit: result?.unit ?? undefined,
                source: 'clarified',
                confirmed: true,
              },
            ],
            true
          );
        }
        setSubmitted(true);
        void threadRuntime.append({
          role: 'user',
          content: [
            {
              type: 'text',
              text: `补充事实：${label} = ${trimmed}${result?.unit ?? ''}，请基于最新事实继续核对并回答。`,
            },
          ],
        });
      } catch (err) {
        setError(err instanceof Error ? err.message : '提交事实失败');
      } finally {
        setSubmitting(false);
      }
    };

    return (
      <div className="my-2 max-w-[90%] rounded-xl border border-violet-200 bg-violet-50/50 p-3.5 text-xs shadow-sm">
        <div className="flex items-start gap-2">
          <HelpCircle className="mt-0.5 h-4 w-4 flex-shrink-0 text-violet-600" />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-violet-950">{question}</div>
            {reason && <p className="mt-0.5 text-violet-800/80">{reason}</p>}
          </div>
        </div>

        {error && (
          <p className="mt-2 text-red-600">{error}</p>
        )}

        {submitted ? (
          <div className="mt-2.5 inline-flex items-center gap-1 text-emerald-700">
            <CheckCircle2 className="h-3.5 w-3.5" />
            已补充事实「{label} = {value}」并继续核对
          </div>
        ) : (
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            {(inputType === 'select' || inputType === 'boolean') &&
            options.length > 0 ? (
              <select
                value={value}
                onChange={(e) => setValue(e.target.value)}
                className="min-w-[180px] rounded-lg border border-violet-300 bg-white px-2.5 py-1.5 text-xs text-slate-900"
              >
                <option value="">请选择…</option>
                {options.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            ) : (
              <input
                type={
                  inputType === 'date'
                    ? 'date'
                    : inputType === 'number'
                      ? 'number'
                      : 'text'
                }
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder={`输入${label}…`}
                className="min-w-[180px] flex-1 rounded-lg border border-violet-300 bg-white px-2.5 py-1.5 text-xs text-slate-900"
              />
            )}
            <button
              type="button"
              disabled={submitting || !value.trim()}
              onClick={() => void handleSubmit()}
              className="inline-flex items-center gap-1 rounded-lg bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-50"
            >
              {submitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Send className="h-3.5 w-3.5" />
              )}
              补充并继续
            </button>
          </div>
        )}
      </div>
    );
  },
});

export const UpdateChecklistCard = makeAssistantToolUI<
  { items: unknown[] },
  UpdateChecklistResult
>({
  toolName: 'update_checklist',
  render: function UpdateChecklistCardImpl({ result, status }) {
    if (result?.blocked) return <BlockedNotice result={result} />;
    return (
      <div className="my-2 max-w-[90%] rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs shadow-sm">
        <div className="flex items-center gap-1.5 font-medium text-slate-800">
          <ClipboardCheck className="h-4 w-4 text-sky-600" />
          <span>
            更新条件核对清单
            {result ? `（已更新 ${result.updated_count ?? 0} 项）` : ''}
          </span>
        </div>
        {status.type === 'running' && !result ? (
          <div className="mt-2 flex items-center gap-1.5 text-slate-400">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            正在校验规则证据并更新核对清单…
          </div>
        ) : (
          <div className="mt-2 space-y-1.5">
            {(result?.items ?? []).map((it) => (
              <div
                key={it.id}
                className="flex items-start justify-between gap-2 rounded-lg border border-slate-100 bg-slate-50 px-2.5 py-1.5"
              >
                <div className="min-w-0 flex-1">
                  <div className="text-slate-800">{it.requirement}</div>
                  {it.evaluation_reason && (
                    <div className="mt-0.5 text-[11px] text-slate-500">
                      {it.evaluation_reason}
                    </div>
                  )}
                </div>
                <span className="flex-shrink-0 rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[10px] text-slate-600">
                  {it.status}
                </span>
              </div>
            ))}
            {(result?.rejected_count ?? 0) > 0 && (
              <div className="flex items-center gap-1 text-amber-700">
                <AlertTriangle className="h-3.5 w-3.5" />
                已拦截 {result?.rejected_count} 项缺少有效证据引用的清单条目
              </div>
            )}
          </div>
        )}
      </div>
    );
  },
});
