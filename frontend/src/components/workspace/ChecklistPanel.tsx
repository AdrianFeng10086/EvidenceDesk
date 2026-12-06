'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Clock,
  Crosshair,
  Download,
  FolderOpen,
  HelpCircle,
  Loader2,
  Plus,
  RefreshCw,
  Settings2,
  Trash2,
  UserCheck,
  XCircle,
} from 'lucide-react';

import {
  confirmCheckItem,
  deleteFact,
  evaluateChecklist,
  getCaseDetail,
  getChecklistState,
  listCaseTemplates,
  upsertFacts,
} from '@/lib/api/checklist';
import {
  locateInputFromEvidenceSpan,
  useEvidenceLocator,
} from '@/lib/stores/evidence-locator';
import type {
  CaseDetail,
  CaseTemplate,
  CheckItem,
  ChecklistState,
  CheckStatus,
  ClarificationItem,
  FactFieldTemplate,
  FactSource,
} from '@/lib/types/checklist';
import type { EvidenceSpanSample } from '@/lib/types/stream-events';
import { cn } from '@/lib/utils';

interface ChecklistPanelProps {
  caseId: string | null;
  onEditScope: (detail: CaseDetail) => void;
  onCreateCase: () => void;
  refreshTrigger?: number;
}

const FACT_SOURCE_LABELS: Record<FactSource, { label: string; cls: string }> = {
  user_input: {
    label: '表单录入',
    cls: 'border-sky-200 bg-sky-50 text-sky-700',
  },
  clarified: {
    label: '补问澄清',
    cls: 'border-violet-200 bg-violet-50 text-violet-700',
  },
  document_extracted: {
    label: '文档提取',
    cls: 'border-emerald-200 bg-emerald-50 text-emerald-700',
  },
};

const CHECK_STATUS_OPTIONS: { value: CheckStatus; label: string }[] = [
  { value: 'met', label: '满足' },
  { value: 'not_met', label: '不满足' },
  { value: 'insufficient_info', label: '待补充事实' },
  { value: 'needs_human', label: '待人工判断' },
];

export function ChecklistPanel({
  caseId,
  onEditScope,
  onCreateCase,
  refreshTrigger = 0,
}: ChecklistPanelProps) {
  const [caseDetail, setCaseDetail] = useState<CaseDetail | null>(null);
  const [state, setState] = useState<ChecklistState | null>(null);
  const [templates, setTemplates] = useState<CaseTemplate[]>([]);
  const [loading, setLoading] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 补问卡片输入值：fact_key -> value
  const [clarifyDrafts, setClarifyDrafts] = useState<Record<string, string>>({});
  // 模板推荐表单输入值：fact_key -> value
  const [formDrafts, setFormDrafts] = useState<Record<string, string>>({});
  // 自定义事实录入
  const [customKey, setCustomKey] = useState('');
  const [customLabel, setCustomLabel] = useState('');
  const [customValue, setCustomValue] = useState('');
  const [savingFactKey, setSavingFactKey] = useState<string | null>(null);

  // 单项人工确认编辑
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [confirmStatus, setConfirmStatus] = useState<CheckStatus>('met');
  const [confirmNote, setConfirmNote] = useState('');

  const locate = useEvidenceLocator((s) => s.locate);

  const loadData = useCallback(async () => {
    if (!caseId) return;
    setLoading(true);
    setError(null);
    try {
      const [detail, checklist, tpls] = await Promise.all([
        getCaseDetail(caseId),
        getChecklistState(caseId),
        listCaseTemplates(),
      ]);
      setCaseDetail(detail);
      setState(checklist);
      setTemplates(tpls);

      const nextDrafts: Record<string, string> = {};
      for (const f of checklist.facts) {
        nextDrafts[f.key] = f.value;
      }
      setFormDrafts(nextDrafts);
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取核对清单失败');
    } finally {
      setLoading(false);
    }
  }, [caseId]);

  useEffect(() => {
    void loadData();
  }, [loadData, refreshTrigger]);

  const activeTemplate = useMemo(
    () =>
      templates.find(
        (t) => t.key === (state?.template_key ?? caseDetail?.template_key)
      ) ?? null,
    [templates, state?.template_key, caseDetail?.template_key]
  );

  const handleEvaluate = async () => {
    if (!caseId) return;
    setEvaluating(true);
    setError(null);
    try {
      const updated = await evaluateChecklist(caseId, true);
      setState(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : '执行条件核对失败');
    } finally {
      setEvaluating(false);
    }
  };

  const handleSubmitClarification = async (item: ClarificationItem) => {
    if (!caseId) return;
    const val = (clarifyDrafts[item.fact_key] ?? '').trim();
    if (!val) return;
    setSavingFactKey(item.fact_key);
    setError(null);
    try {
      const updated = await upsertFacts(
        caseId,
        [
          {
            key: item.fact_key,
            label: item.label,
            value: val,
            unit: item.unit ?? undefined,
            source: 'clarified',
            confirmed: true,
          },
        ],
        true
      );
      setState(updated);
      setFormDrafts((prev) => ({ ...prev, [item.fact_key]: val }));
      setClarifyDrafts((prev) => {
        const copy = { ...prev };
        delete copy[item.fact_key];
        return copy;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存补问信息失败');
    } finally {
      setSavingFactKey(null);
    }
  };

  const handleSaveTemplateForm = async () => {
    if (!caseId || !activeTemplate) return;
    const toSave = activeTemplate.suggested_facts
      .map((field) => ({
        key: field.key,
        label: field.label,
        value: (formDrafts[field.key] ?? '').trim(),
        unit: field.unit ?? undefined,
        source: 'user_input' as FactSource,
        confirmed: true,
      }))
      .filter((item) => item.value.length > 0);

    if (toSave.length === 0) return;
    setSavingFactKey('__template_form__');
    setError(null);
    try {
      const updated = await upsertFacts(caseId, toSave, true);
      setState(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存事实表单失败');
    } finally {
      setSavingFactKey(null);
    }
  };

  const handleAddCustomFact = async () => {
    if (!caseId || !customKey.trim() || !customValue.trim()) return;
    setSavingFactKey('__custom__');
    setError(null);
    try {
      const updated = await upsertFacts(
        caseId,
        [
          {
            key: customKey.trim(),
            label: customLabel.trim() || customKey.trim(),
            value: customValue.trim(),
            source: 'user_input',
            confirmed: true,
          },
        ],
        true
      );
      setState(updated);
      setCustomKey('');
      setCustomLabel('');
      setCustomValue('');
    } catch (err) {
      setError(err instanceof Error ? err.message : '添加自定义事实失败');
    } finally {
      setSavingFactKey(null);
    }
  };

  const handleDeleteFact = async (factId: string, key: string) => {
    if (!caseId) return;
    setSavingFactKey(factId);
    setError(null);
    try {
      const updated = await deleteFact(caseId, factId, true);
      setState(updated);
      setFormDrafts((prev) => {
        const copy = { ...prev };
        delete copy[key];
        return copy;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除事实失败');
    } finally {
      setSavingFactKey(null);
    }
  };

  const handleConfirmItem = async (itemId: string) => {
    if (!caseId) return;
    setSavingFactKey(itemId);
    setError(null);
    try {
      const updatedItem = await confirmCheckItem(caseId, itemId, {
        status: confirmStatus,
        human_confirmed: true,
        confirmation_note: confirmNote.trim() || undefined,
      });
      setState((prev) =>
        prev
          ? {
              ...prev,
              check_items: prev.check_items.map((it) =>
                it.id === itemId ? updatedItem : it
              ),
            }
          : prev
      );
      setConfirmingId(null);
      setConfirmNote('');
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存人工确认失败');
    } finally {
      setSavingFactKey(null);
    }
  };

  const handleLocateSpan = (span: EvidenceSpanSample) => {
    const input = locateInputFromEvidenceSpan(span);
    if (input) locate(input);
  };

  /** 用户显式点击触发导出（非模型工具控制），仅导出当前已授权事项的核查快照 */
  const handleExportMarkdown = () => {
    if (!caseDetail || !state) return;
    const lines: string[] = [
      `# 核查记录：${caseDetail.title}`,
      '',
      `- 事项 ID：\`${caseDetail.id}\``,
      `- 范围快照指纹：\`${state.scope_hash}\``,
      '',
      '## 固定引用范围',
      ...(caseDetail.scope_items.length > 0
        ? caseDetail.scope_items.map(
            (it) =>
              `- ${it.workspace_name ?? it.workspace_id} / ${it.document_name ?? it.file_name} (v${it.file_version ?? 1})`
          )
        : ['- （空）']),
      '',
      '## 用户事实',
      ...(state.facts.length > 0
        ? state.facts.map(
            (f) => `- ${f.label || f.key}：${f.value}${f.unit ?? ''}（来源：${f.source}）`
          )
        : ['- （暂无）']),
      '',
      '## 条件核对清单',
      ...(state.check_items.length > 0
        ? state.check_items.map(
            (it, idx) =>
              `${idx + 1}. [${it.stale ? '已过期' : it.status}] ${it.requirement}${
                it.premise ? `（前提：${it.premise}）` : ''
              }\n   - 核对说明：${it.evaluation_reason ?? ''}`
          )
        : ['- （暂无）']),
    ];
    const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `evidence-desk-${caseDetail.id}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  if (!caseId) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-6 py-12 text-center">
        <ClipboardCheck className="mb-3 h-12 w-12 text-slate-300" />
        <h3 className="text-base font-medium text-slate-800">尚未创建或选择决策事项</h3>
        <p className="mt-1 max-w-md text-xs leading-relaxed text-slate-500">
          创建一个决策事项并固定引用资料空间中的文档版本，即可提取带前提的条件核对清单、填写用户事实并接收缺失信息补问。
        </p>
        <button
          type="button"
          onClick={onCreateCase}
          className="mt-4 inline-flex items-center gap-1.5 rounded-xl bg-sky-600 px-4 py-2 text-xs font-medium text-white hover:bg-sky-700"
        >
          <Plus className="h-4 w-4" />
          新建决策事项
        </button>
      </div>
    );
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 2xl:max-w-4xl">
        {error && (
          <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
            <AlertCircle className="mt-0.5 h-4 w-4 flex-shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* 1. 范围快照与重新核对控制条 */}
        <section className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-medium text-slate-900">
                  {caseDetail?.title ?? '加载中…'}
                </h2>
                {activeTemplate && (
                  <span className="rounded-full border border-sky-200 bg-sky-50 px-2 py-0.5 text-[10px] font-medium text-sky-700">
                    模板：{activeTemplate.name}
                  </span>
                )}
                {state?.scope_hash && (
                  <span className="font-mono text-[10px] text-slate-400">
                    范围快照 #{state.scope_hash.slice(0, 10)}
                  </span>
                )}
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-slate-600">
                <span className="text-slate-400">固定引用范围：</span>
                {(caseDetail?.scope_items ?? []).length === 0 ? (
                  <span className="text-amber-700">未选择任何文档版本</span>
                ) : (
                  caseDetail?.scope_items.map((item) => (
                    <span
                      key={item.id}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px]"
                    >
                      <FolderOpen className="h-3 w-3 text-sky-600" />
                      {item.workspace_name ?? item.workspace_id} /{' '}
                      {item.document_name ?? item.file_name} · v
                      {item.file_version ?? 1}
                    </span>
                  ))
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {caseDetail && state && (
                <button
                  type="button"
                  onClick={handleExportMarkdown}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700 hover:border-sky-300 hover:text-sky-700"
                  title="由用户直接点击触发导出当前事项核查记录"
                >
                  <Download className="h-3.5 w-3.5" />
                  导出核查记录
                </button>
              )}
              {caseDetail && (
                <button
                  type="button"
                  onClick={() => onEditScope(caseDetail)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700 hover:border-sky-300 hover:text-sky-700"
                >
                  <Settings2 className="h-3.5 w-3.5" />
                  调整范围
                </button>
              )}
              <button
                type="button"
                disabled={evaluating || loading}
                onClick={() => void handleEvaluate()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-sky-700 disabled:opacity-50"
              >
                {evaluating ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" />
                )}
                提取并核对条件
              </button>
            </div>
          </div>

          {(state?.has_stale_items || state?.has_stale_claims) && (
            <div className="mt-3 flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
              <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0 text-amber-600" />
              <div>
                <span className="font-medium">旧结论已标记过期：</span>
                {state?.has_stale_items
                  ? '当前事项检索范围或来源发生变更，旧核对项已失效，请点击右侧「提取并核对条件」重新执行。'
                  : '用户事实或范围已变更，历史对话结论已标记过期，重新提问可获取最新结论。'}
              </div>
            </div>
          )}
        </section>

        {/* 2. 针对性补问卡片（Clarification Cards） */}
        {state && state.clarifications.length > 0 && (
          <section className="rounded-xl border border-violet-200 bg-violet-50/40 p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-medium text-violet-950">
                待补充关键事实（{state.clarifications.length} 项）
              </h3>
              <span className="text-[11px] text-violet-700">
                未填写前系统不会擅自判定满足与否
              </span>
            </div>

            <div className="mt-3 space-y-2.5">
              {state.clarifications.map((clar) => (
                <div
                  key={clar.fact_key}
                  className="rounded-lg border border-violet-200 bg-white p-3"
                >
                  <div className="text-xs font-medium text-slate-900">
                    {clar.question}
                  </div>
                  <div className="mt-0.5 text-[11px] text-slate-500">
                    {clar.reason}
                  </div>

                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <FactInputControl
                      inputType={clar.input_type}
                      options={clar.options}
                      value={clarifyDrafts[clar.fact_key] ?? ''}
                      unit={clar.unit ?? undefined}
                      onChange={(val) =>
                        setClarifyDrafts((prev) => ({
                          ...prev,
                          [clar.fact_key]: val,
                        }))
                      }
                    />
                    <button
                      type="button"
                      disabled={
                        savingFactKey === clar.fact_key ||
                        !(clarifyDrafts[clar.fact_key] ?? '').trim()
                      }
                      onClick={() => void handleSubmitClarification(clar)}
                      className="inline-flex items-center gap-1 rounded-lg bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-50"
                    >
                      {savingFactKey === clar.fact_key && (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      )}
                      提交并重算
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* 3. 用户事实表单与已录入事实来源 */}
        <section className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-medium text-slate-900">
                用户事实表单与事实来源
              </h3>
              <p className="mt-0.5 text-xs text-slate-500">
                补充或修改任意事实后，相关旧结论会自动失效并立即重新核对
              </p>
            </div>
            {activeTemplate && activeTemplate.suggested_facts.length > 0 && (
              <button
                type="button"
                disabled={savingFactKey === '__template_form__'}
                onClick={() => void handleSaveTemplateForm()}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {savingFactKey === '__template_form__' && (
                  <Loader2 className="h-3 w-3 animate-spin" />
                )}
                保存表单并重算
              </button>
            )}
          </div>

          {activeTemplate && activeTemplate.suggested_facts.length > 0 && (
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              {activeTemplate.suggested_facts.map((field: FactFieldTemplate) => (
                <div key={field.key}>
                  <label className="block text-xs font-medium text-slate-700">
                    {field.label}
                    {field.unit ? `（${field.unit}）` : ''}
                  </label>
                  <div className="mt-1">
                    <FactInputControl
                      inputType={field.input_type}
                      options={field.options}
                      placeholder={field.placeholder ?? undefined}
                      value={formDrafts[field.key] ?? ''}
                      onChange={(val) =>
                        setFormDrafts((prev) => ({ ...prev, [field.key]: val }))
                      }
                      fullWidth
                    />
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* 自定义事实输入 */}
          <div className="mt-3 flex flex-wrap items-end gap-2 border-t border-slate-100 pt-3">
            <div className="min-w-[130px] flex-1">
              <label className="block text-[11px] text-slate-500">自定义事实键</label>
              <input
                type="text"
                value={customKey}
                onChange={(e) => setCustomKey(e.target.value)}
                placeholder="如 applicant_age"
                className="mt-0.5 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
              />
            </div>
            <div className="min-w-[130px] flex-1">
              <label className="block text-[11px] text-slate-500">显示名称</label>
              <input
                type="text"
                value={customLabel}
                onChange={(e) => setCustomLabel(e.target.value)}
                placeholder="如 申请人年龄"
                className="mt-0.5 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
              />
            </div>
            <div className="min-w-[150px] flex-1">
              <label className="block text-[11px] text-slate-500">事实值</label>
              <input
                type="text"
                value={customValue}
                onChange={(e) => setCustomValue(e.target.value)}
                placeholder="输入具体值…"
                className="mt-0.5 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
              />
            </div>
            <button
              type="button"
              disabled={
                savingFactKey === '__custom__' ||
                !customKey.trim() ||
                !customValue.trim()
              }
              onClick={() => void handleAddCustomFact()}
              className="rounded-lg border border-slate-300 bg-slate-50 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100 disabled:opacity-50"
            >
              添加事实
            </button>
          </div>

          {/* 已保存事实列表 */}
          {state && state.facts.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2 border-t border-slate-100 pt-3">
              {state.facts.map((fact) => {
                const srcInfo =
                  FACT_SOURCE_LABELS[fact.source] ?? FACT_SOURCE_LABELS.user_input;
                return (
                  <div
                    key={fact.id}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs"
                  >
                    <span className="font-medium text-slate-700">
                      {fact.label || fact.key}：
                    </span>
                    <span className="text-slate-900">
                      {fact.value}
                      {fact.unit ?? ''}
                    </span>
                    <span
                      className={cn(
                        'rounded-full border px-1.5 py-0.5 text-[10px]',
                        srcInfo.cls
                      )}
                    >
                      {srcInfo.label}
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleDeleteFact(fact.id, fact.key)}
                      className="text-slate-400 hover:text-red-600"
                      title="删除该事实并重新核对"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* 4. 条件核对清单（Checklist） */}
        <section className="rounded-xl border border-slate-200 bg-white">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-medium text-slate-900">条件核对清单</h3>
              {state && (
                <span className="text-xs text-slate-500">
                  共 {state.summary.total ?? 0} 项 · 满足 {state.summary.met ?? 0} ·
                  不满足 {state.summary.not_met ?? 0} · 待补充{' '}
                  {state.summary.insufficient_info ?? 0} · 待人工{' '}
                  {state.summary.needs_human ?? 0}
                </span>
              )}
            </div>
          </div>

          {loading ? (
            <div className="flex items-center gap-2 px-4 py-6 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在加载核对清单…
            </div>
          ) : !state || state.check_items.length === 0 ? (
            <div className="px-4 py-8 text-center text-xs text-slate-500">
              尚未生成核对项。请确认固定范围后点击上方「提取并核对条件」。
            </div>
          ) : (
            <div className="divide-y divide-slate-100">
              {state.check_items.map((item, idx) => (
                <CheckItemRow
                  key={item.id}
                  index={idx + 1}
                  item={item}
                  isConfirming={confirmingId === item.id}
                  confirmStatus={confirmStatus}
                  confirmNote={confirmNote}
                  saving={savingFactKey === item.id}
                  onStartConfirm={() => {
                    setConfirmingId(item.id);
                    setConfirmStatus(item.status);
                    setConfirmNote(item.confirmation_note ?? '');
                  }}
                  onCancelConfirm={() => setConfirmingId(null)}
                  onChangeStatus={setConfirmStatus}
                  onChangeNote={setConfirmNote}
                  onSaveConfirm={() => void handleConfirmItem(item.id)}
                  onLocateSpan={handleLocateSpan}
                />
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function FactInputControl({
  inputType,
  options,
  value,
  placeholder,
  unit,
  fullWidth,
  onChange,
}: {
  inputType: 'text' | 'number' | 'date' | 'select' | 'boolean';
  options: string[];
  value: string;
  placeholder?: string;
  unit?: string;
  fullWidth?: boolean;
  onChange: (val: string) => void;
}) {
  const cls = cn(
    'rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-sky-400 focus:outline-none',
    fullWidth ? 'w-full' : 'min-w-[180px]'
  );

  if ((inputType === 'select' || inputType === 'boolean') && options.length > 0) {
    return (
      <select value={value} onChange={(e) => onChange(e.target.value)} className={cls}>
        <option value="">请选择…</option>
        {options.map((opt) => (
          <option key={opt} value={opt}>
            {opt}
          </option>
        ))}
      </select>
    );
  }
  if (inputType === 'date') {
    return (
      <input
        type="date"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className={cls}
      />
    );
  }
  return (
    <input
      type={inputType === 'number' ? 'number' : 'text'}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder ?? (unit ? `输入数值（${unit}）` : '请输入…')}
      className={cls}
    />
  );
}

function CheckItemRow({
  index,
  item,
  isConfirming,
  confirmStatus,
  confirmNote,
  saving,
  onStartConfirm,
  onCancelConfirm,
  onChangeStatus,
  onChangeNote,
  onSaveConfirm,
  onLocateSpan,
}: {
  index: number;
  item: CheckItem;
  isConfirming: boolean;
  confirmStatus: CheckStatus;
  confirmNote: string;
  saving: boolean;
  onStartConfirm: () => void;
  onCancelConfirm: () => void;
  onChangeStatus: (s: CheckStatus) => void;
  onChangeNote: (n: string) => void;
  onSaveConfirm: () => void;
  onLocateSpan: (span: EvidenceSpanSample) => void;
}) {
  const usedFactEntries = Object.values(item.used_facts ?? {});

  return (
    <div className={cn('p-4', item.stale && 'bg-amber-50/30')}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-slate-100 text-[11px] font-medium text-slate-600">
            {index}
          </span>
          {item.stale ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-900">
              <Clock className="h-3 w-3" />
              已过期（需重新核对）
            </span>
          ) : (
            <CheckStatusBadge status={item.status} />
          )}
          <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] text-slate-600">
            {item.evaluation_mode === 'ambiguous_human'
              ? '含糊条款 · 人工判断'
              : '明确条件 · 程序比较'}
          </span>
          {item.premise && (
            <span className="rounded-full border border-sky-200 bg-sky-50 px-2 py-0.5 text-[10px] text-sky-800">
              前提：{item.premise}
            </span>
          )}
          {item.human_confirmed && !item.stale && (
            <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-700">
              <UserCheck className="h-3 w-3" />
              人工已确认
            </span>
          )}
        </div>

        {!item.stale && (
          <button
            type="button"
            onClick={isConfirming ? onCancelConfirm : onStartConfirm}
            className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-600 hover:border-indigo-300 hover:text-indigo-700"
          >
            {isConfirming ? '取消' : item.human_confirmed ? '修改确认' : '人工确认'}
          </button>
        )}
      </div>

      <p className="mt-2 text-sm leading-relaxed text-slate-900">{item.requirement}</p>

      {item.evaluation_reason && (
        <p className="mt-1 text-xs text-slate-500">{item.evaluation_reason}</p>
      )}

      {item.confirmation_note && !item.stale && (
        <p className="mt-1 text-xs text-indigo-700">
          人工确认记录：{item.confirmation_note}
        </p>
      )}

      {/* 追溯：使用的事实 + 规则证据来源 */}
      <div className="mt-2.5 flex flex-wrap items-center gap-2 text-[11px]">
        {usedFactEntries.length > 0 && (
          <div className="flex flex-wrap items-center gap-1">
            <span className="text-slate-400">使用事实：</span>
            {usedFactEntries.map((uf) => (
              <span
                key={uf.id}
                className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-slate-700"
              >
                {uf.label || uf.key}={uf.value}
                {uf.unit ?? ''}
              </span>
            ))}
          </div>
        )}

        {item.evidence_spans.length > 0 && (
          <div className="flex flex-wrap items-center gap-1">
            <span className="text-slate-400">规则依据：</span>
            {item.evidence_spans.map((sp) => (
              <button
                key={sp.id}
                type="button"
                onClick={() => onLocateSpan(sp)}
                className="inline-flex items-center gap-1 rounded border border-sky-200 bg-sky-50 px-2 py-0.5 text-sky-700 hover:bg-sky-100"
                title={sp.text}
              >
                <Crosshair className="h-3 w-3" />
                {sp.workspace_name ? `${sp.workspace_name} / ` : ''}
                {sp.document_name} 第{sp.page}页
              </button>
            ))}
          </div>
        )}
      </div>

      {isConfirming && !item.stale && (
        <div className="mt-3 rounded-lg border border-indigo-200 bg-indigo-50/40 p-3 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            {CHECK_STATUS_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                onClick={() => onChangeStatus(opt.value)}
                className={cn(
                  'rounded-full border px-2.5 py-0.5 text-[11px]',
                  confirmStatus === opt.value
                    ? 'border-indigo-600 bg-indigo-600 text-white'
                    : 'border-slate-300 bg-white text-slate-600'
                )}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <input
            type="text"
            value={confirmNote}
            onChange={(e) => onChangeNote(e.target.value)}
            placeholder="可选：记录人工复核判断依据…"
            className="mt-2 w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
          />
          <div className="mt-2 flex items-center gap-2">
            <button
              type="button"
              disabled={saving}
              onClick={onSaveConfirm}
              className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-3 py-1 text-[11px] font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              {saving && <Loader2 className="h-3 w-3 animate-spin" />}
              保存确认记录
            </button>
            <button
              type="button"
              onClick={onCancelConfirm}
              className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-600"
            >
              取消
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function CheckStatusBadge({ status }: { status: CheckStatus }) {
  switch (status) {
    case 'met':
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
          <CheckCircle2 className="h-3 w-3" />
          满足
        </span>
      );
    case 'not_met':
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-[10px] font-medium text-red-700">
          <XCircle className="h-3 w-3" />
          不满足
        </span>
      );
    case 'insufficient_info':
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-violet-200 bg-violet-50 px-2 py-0.5 text-[10px] font-medium text-violet-700">
          <HelpCircle className="h-3 w-3" />
          待补充事实
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-800">
          <AlertTriangle className="h-3 w-3" />
          待人工判断
        </span>
      );
  }
}
