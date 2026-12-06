'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Crosshair,
  Download,
  FileCode2,
  FolderOpen,
  GitCompare,
  Loader2,
  Plus,
  Printer,
  Trash2,
} from 'lucide-react';

import {
  compareCaseClauses,
  createCaseReportSnapshot,
  getReportSnapshotJson,
  listCaseReportSnapshots,
  listCaseScopeSpans,
  reportHtmlUrl,
  type ClauseComparison,
  type ClauseProfile,
  type ComparisonStatus,
  type ReportSnapshot,
  type ReportSnapshotSummary,
  type ScopeSpanOption,
} from '@/lib/api/reports';
import { useEvidenceLocator } from '@/lib/stores/evidence-locator';
import { cn } from '@/lib/utils';

interface ComparisonReportPanelProps {
  caseId: string | null;
  onCreateCase: () => void;
}

const STATUS_STYLE: Record<ComparisonStatus, string> = {
  different_stage_or_scope: 'border-sky-200 bg-sky-50 text-sky-800',
  possible_supersession: 'border-amber-300 bg-amber-50 text-amber-900',
  conflict_needs_review: 'border-red-300 bg-red-50 text-red-800',
  consistent: 'border-emerald-200 bg-emerald-50 text-emerald-800',
};

const SOURCE_STATUS_TEXT: Record<string, string> = {
  active: '有效',
  document_deleted: '原文档已删除（保留导出摘录）',
  workspace_deleted: '所属空间已删除（保留导出摘录）',
  unavailable: '来源不可用（保留导出摘录）',
};

export function ComparisonReportPanel({
  caseId,
  onCreateCase,
}: ComparisonReportPanelProps) {
  const [spans, setSpans] = useState<ScopeSpanOption[]>([]);
  const [leftId, setLeftId] = useState('');
  const [rightId, setRightId] = useState('');
  const [topic, setTopic] = useState('');
  const [comparing, setComparing] = useState(false);
  const [comparisons, setComparisons] = useState<ClauseComparison[]>([]);

  const [reports, setReports] = useState<ReportSnapshotSummary[]>([]);
  const [activeReport, setActiveReport] = useState<ReportSnapshot | null>(null);
  const [exporting, setExporting] = useState(false);
  const [isDemoData, setIsDemoData] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const locate = useEvidenceLocator((s) => s.locate);

  const loadData = useCallback(async () => {
    if (!caseId) return;
    setLoading(true);
    setError(null);
    try {
      const [spanRes, reportList] = await Promise.all([
        listCaseScopeSpans(caseId),
        listCaseReportSnapshots(caseId),
      ]);
      setSpans(spanRes.spans);
      setReports(reportList);
      if (spanRes.spans.length >= 2) {
        setLeftId((prev) => prev || spanRes.spans[0].id);
        setRightId((prev) => prev || spanRes.spans[1].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载条款与报告快照失败');
    } finally {
      setLoading(false);
    }
  }, [caseId]);

  useEffect(() => {
    setComparisons([]);
    setActiveReport(null);
    setLeftId('');
    setRightId('');
    void loadData();
  }, [loadData]);

  const handleCompare = async () => {
    if (!caseId || !leftId || !rightId) return;
    setComparing(true);
    setError(null);
    try {
      const result = await compareCaseClauses(caseId, {
        left_span_id: leftId,
        right_span_id: rightId,
        topic: topic.trim() || undefined,
      });
      setComparisons((prev) => [result, ...prev]);
      setTopic('');
    } catch (err) {
      setError(err instanceof Error ? err.message : '条款对照失败');
    } finally {
      setComparing(false);
    }
  };

  const handleCreateReport = async () => {
    if (!caseId) return;
    setExporting(true);
    setError(null);
    try {
      const snap = await createCaseReportSnapshot(caseId, {
        is_demo_data: isDemoData,
        comparisons,
      });
      setActiveReport(snap);
      const list = await listCaseReportSnapshots(caseId);
      setReports(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : '生成报告快照失败');
    } finally {
      setExporting(false);
    }
  };

  const handleOpenSnapshot = async (reportId: string) => {
    setError(null);
    try {
      const snap = await getReportSnapshotJson(reportId);
      setActiveReport(snap);
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取报告快照失败');
    }
  };

  const handleDownloadJson = (snap: ReportSnapshot) => {
    const blob = new Blob([JSON.stringify(snap, null, 2)], {
      type: 'application/json;charset=utf-8',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `evidence-desk-${snap.id}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const locateProfile = (profile: ClauseProfile) => {
    locate({
      documentVersionId: profile.document_version_id,
      spanId: profile.span_id,
      page: profile.page,
      text: profile.text,
      bboxes: profile.bboxes,
      documentName: profile.document_name,
      fileName: profile.file_name,
      source: 'evidence-card',
    });
  };

  if (!caseId) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-6 py-12 text-center">
        <GitCompare className="mb-3 h-12 w-12 text-slate-300" />
        <h3 className="text-base font-medium text-slate-800">请先创建或选择决策事项</h3>
        <p className="mt-1 max-w-md text-xs text-slate-500">
          条款对照与自包含 HTML/JSON 核查报告基于当前决策事项的固定范围生成。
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

        {/* 1. 条款对照面板 */}
        <section className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="flex items-center gap-1.5 text-sm font-medium text-slate-900">
                <GitCompare className="h-4 w-4 text-sky-600" />
                条款对照面板
              </h2>
              <p className="mt-0.5 text-xs text-slate-500">
                比较同一事项内的两处条款，展示各自版本、适用对象、动作与前提，绝不单纯按日期新旧覆盖旧文档
              </p>
            </div>
          </div>

          {loading ? (
            <div className="mt-3 flex items-center gap-2 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在加载范围内的可对照条款…
            </div>
          ) : spans.length < 2 ? (
            <p className="mt-3 text-xs text-slate-500">
              当前事项固定范围内可用片段不足 2 条，请先添加更多已解析文档版本。
            </p>
          ) : (
            <div className="mt-3 space-y-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="block text-xs font-medium text-slate-700">
                    条款 A
                  </label>
                  <select
                    value={leftId}
                    onChange={(e) => setLeftId(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-800"
                  >
                    {spans.map((sp) => (
                      <option key={sp.id} value={sp.id}>
                        [{sp.workspace_name}] {sp.document_name} v{sp.file_version} · 第
                        {sp.page}页 — {sp.text.slice(0, 36)}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-medium text-slate-700">
                    条款 B
                  </label>
                  <select
                    value={rightId}
                    onChange={(e) => setRightId(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-800"
                  >
                    {spans.map((sp) => (
                      <option key={sp.id} value={sp.id}>
                        [{sp.workspace_name}] {sp.document_name} v{sp.file_version} · 第
                        {sp.page}页 — {sp.text.slice(0, 36)}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={topic}
                  onChange={(e) => setTopic(e.target.value)}
                  placeholder="可选：对照主题（如 申报时间节点 / 住宿费标准变化）"
                  className="min-w-[220px] flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs"
                />
                <button
                  type="button"
                  disabled={comparing || !leftId || !rightId}
                  onClick={() => void handleCompare()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-sky-700 disabled:opacity-50"
                >
                  {comparing ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <GitCompare className="h-3.5 w-3.5" />
                  )}
                  执行条款对照
                </button>
              </div>
            </div>
          )}

          {comparisons.length > 0 && (
            <div className="mt-4 space-y-3">
              {comparisons.map((cmp, idx) => (
                <div
                  key={`${cmp.left.span_id}-${cmp.right.span_id}-${idx}`}
                  className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={cn(
                          'rounded-full border px-2.5 py-0.5 text-[11px] font-medium',
                          STATUS_STYLE[cmp.comparison_status]
                        )}
                      >
                        {cmp.status_label}
                      </span>
                      <span className="font-medium text-slate-900">{cmp.topic}</span>
                    </div>
                    <button
                      type="button"
                      onClick={() =>
                        setComparisons((prev) => prev.filter((_, i) => i !== idx))
                      }
                      className="text-slate-400 hover:text-red-600"
                      title="移除此对照记录"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <p className="mt-1.5 leading-relaxed text-slate-600">
                    {cmp.rationale}
                  </p>

                  <div className="mt-2.5 grid gap-2.5 sm:grid-cols-2">
                    <ClauseSideCard
                      label="条款 A"
                      profile={cmp.left}
                      onLocate={() => locateProfile(cmp.left)}
                    />
                    <ClauseSideCard
                      label="条款 B"
                      profile={cmp.right}
                      onLocate={() => locateProfile(cmp.right)}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* 2. 自包含 HTML/JSON 核查报告快照与打印 */}
        <section className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-sm font-medium text-slate-900">
                可追溯报告快照（HTML 打印 / JSON 导出）
              </h2>
              <p className="mt-0.5 text-xs text-slate-500">
                冻结当前结论、带来源空间与导出时状态的证据摘录、事实、核对项与待确认事项；即使原文档后续删除，已导出报告仍保留摘录
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
                <input
                  type="checkbox"
                  checked={isDemoData}
                  onChange={(e) => setIsDemoData(e.target.checked)}
                />
                标注为演示数据
              </label>
              <button
                type="button"
                disabled={exporting}
                onClick={() => void handleCreateReport()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {exporting ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Download className="h-3.5 w-3.5" />
                )}
                生成报告快照
              </button>
            </div>
          </div>

          {reports.length > 0 && (
            <div className="mt-3 space-y-2">
              {reports.map((rpt) => (
                <div
                  key={rpt.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-xs"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => void handleOpenSnapshot(rpt.id)}
                        className="font-medium text-slate-800 hover:text-sky-700"
                      >
                        {rpt.title}
                      </button>
                      {rpt.is_demo_data && (
                        <span className="rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-[10px] text-amber-800">
                          演示数据
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 text-[11px] text-slate-500">
                      {rpt.claims_count} 结论 · {rpt.evidence_count} 证据 ·{' '}
                      {rpt.check_items_count} 核对项 · {rpt.pending_count} 待确认 ·{' '}
                      {rpt.comparisons_count} 对照
                    </div>
                  </div>

                  <div className="flex items-center gap-1.5">
                    <a
                      href={reportHtmlUrl(rpt.id)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 rounded-md border border-sky-200 bg-sky-50 px-2.5 py-1 text-[11px] font-medium text-sky-700 hover:bg-sky-100"
                    >
                      <Printer className="h-3 w-3" />
                      HTML / 打印
                    </a>
                    <button
                      type="button"
                      onClick={() => void handleOpenSnapshot(rpt.id)}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-700 hover:border-slate-400"
                    >
                      <FileCode2 className="h-3 w-3" />
                      查看快照
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* 展开预览当前快照，含跨空间证据与删除后保留摘录的状态标注 */}
          {activeReport && (
            <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50/40 p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-2.5">
                <div>
                  <div className="font-medium text-slate-900">
                    快照预览：{activeReport.title}
                  </div>
                  <div className="mt-0.5 font-mono text-[10px] text-slate-500">
                    {activeReport.id} · 导出于 {activeReport.exported_at}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <a
                    href={reportHtmlUrl(activeReport.id)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 rounded-md bg-sky-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-sky-700"
                  >
                    <Printer className="h-3 w-3" />
                    浏览器打印 HTML
                  </a>
                  <button
                    type="button"
                    onClick={() => handleDownloadJson(activeReport)}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
                  >
                    <Download className="h-3 w-3" />
                    下载 JSON
                  </button>
                </div>
              </div>

              {activeReport.is_demo_data && activeReport.demo_notice && (
                <div className="mt-2.5 flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-amber-900">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-amber-600" />
                  <span>{activeReport.demo_notice}</span>
                </div>
              )}

              <div className="mt-3 space-y-2">
                <div className="font-medium text-slate-700">
                  冻结证据摘录（{activeReport.evidences.length} 处）
                </div>
                {activeReport.evidences.length === 0 ? (
                  <p className="text-slate-400">暂无冻结证据摘录。</p>
                ) : (
                  activeReport.evidences.map((ev) => (
                    <div
                      key={ev.span_id}
                      className={cn(
                        'rounded-lg border p-2.5',
                        ev.current_source_status !== 'active'
                          ? 'border-amber-300 bg-amber-50/50'
                          : 'border-slate-200 bg-white'
                      )}
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="inline-flex items-center gap-1 rounded-full border border-sky-200 bg-sky-50 px-2 py-0.5 text-[10px] font-medium text-sky-700">
                          <FolderOpen className="h-3 w-3" />
                          {ev.workspace_name}
                        </span>
                        <span className="font-medium text-slate-800">
                          {ev.document_name} · v{ev.file_version} · 第 {ev.page} 页
                        </span>
                        <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] text-slate-600">
                          导出时：{SOURCE_STATUS_TEXT[ev.source_status_at_export] ?? ev.source_status_at_export}
                        </span>
                        <span
                          className={cn(
                            'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px]',
                            ev.current_source_status === 'active'
                              ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                              : 'border-amber-300 bg-amber-100 text-amber-900'
                          )}
                        >
                          {ev.current_source_status === 'active' ? (
                            <CheckCircle2 className="h-3 w-3" />
                          ) : (
                            <AlertTriangle className="h-3 w-3" />
                          )}
                          当前：{SOURCE_STATUS_TEXT[ev.current_source_status] ?? ev.current_source_status}
                        </span>
                      </div>
                      <blockquote className="mt-1.5 border-l-2 border-sky-300 pl-2 text-slate-700">
                        {ev.text}
                      </blockquote>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function ClauseSideCard({
  label,
  profile,
  onLocate,
}: {
  label: string;
  profile: ClauseProfile;
  onLocate: () => void;
}) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-2.5">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
            {label}
          </span>
          <span className="ml-1.5 font-medium text-slate-800">
            [{profile.workspace_name}] {profile.document_name} v{profile.file_version} · 第
            {profile.page}页
          </span>
        </div>
        <button
          type="button"
          onClick={onLocate}
          className="inline-flex flex-shrink-0 items-center gap-1 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[10px] text-slate-600 hover:border-red-300 hover:text-red-700"
        >
          <Crosshair className="h-3 w-3" />
          定位
        </button>
      </div>

      <div className="mt-1.5 flex flex-wrap gap-1.5 text-[10px] text-slate-600">
        <span className="rounded bg-slate-100 px-1.5 py-0.5">
          适用对象：{profile.subject}
        </span>
        <span className="rounded bg-slate-100 px-1.5 py-0.5">
          动作/节点：{profile.action}
        </span>
        <span className="rounded bg-slate-100 px-1.5 py-0.5">
          前提：{profile.premise || '无特别前提'}
        </span>
      </div>

      <blockquote className="mt-1.5 border-l-2 border-sky-300 pl-2 leading-relaxed text-slate-700">
        {profile.text}
      </blockquote>
    </div>
  );
}
