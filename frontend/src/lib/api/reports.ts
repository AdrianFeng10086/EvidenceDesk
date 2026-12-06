import type { BBox } from '@/lib/types/documents';

export type ComparisonStatus =
  | 'different_stage_or_scope'
  | 'possible_supersession'
  | 'conflict_needs_review'
  | 'consistent';

export interface ScopeSpanOption {
  id: string;
  document_version_id: string;
  document_id: string;
  document_name: string;
  file_name: string;
  file_version: number;
  workspace_id: string;
  workspace_name: string;
  page: number;
  kind: string;
  text: string;
}

export interface ClauseProfile {
  span_id: string;
  document_id: string;
  document_version_id: string;
  document_name: string;
  file_name: string;
  file_version: number;
  workspace_id: string;
  workspace_name: string;
  page: number;
  applicable_scope?: string | null;
  subject: string;
  action: string;
  premise?: string | null;
  polarity: string;
  extracted_dates: string[];
  extracted_numbers: string[];
  text: string;
  bboxes: BBox[];
}

export interface ClauseComparison {
  topic: string;
  comparison_kind: string;
  comparison_status: ComparisonStatus;
  status_label: string;
  auto_overwrite_disabled: boolean;
  rationale: string;
  differences: string[];
  left: ClauseProfile;
  right: ClauseProfile;
}

export interface ReportEvidenceEntry {
  span_id: string;
  workspace_id: string;
  workspace_name: string;
  document_id: string;
  document_version_id: string;
  document_name: string;
  file_name: string;
  file_version: number;
  page: number;
  text: string;
  source_status_at_export: string;
  current_source_status: string;
  source_deleted_after_export: boolean;
  in_system_link: string;
}

export interface ReportSnapshotSummary {
  id: string;
  case_id?: string | null;
  title: string;
  is_demo_data: boolean;
  scope_hash?: string | null;
  created_at: string;
  claims_count: number;
  evidence_count: number;
  check_items_count: number;
  pending_count: number;
  comparisons_count: number;
}

export interface ReportSnapshot {
  id: string;
  case_id?: string | null;
  owner_id: string;
  title: string;
  is_demo_data: boolean;
  demo_notice?: string | null;
  scope_hash?: string | null;
  exported_at: string;
  case_meta: Record<string, unknown>;
  scope_snapshot: Record<string, unknown>;
  run_snapshot?: Record<string, unknown> | null;
  claims: Record<string, unknown>[];
  evidences: ReportEvidenceEntry[];
  facts: Record<string, unknown>[];
  check_items: Record<string, unknown>[];
  pending_confirmations: { kind: string; title: string; detail: string }[];
  comparisons: ClauseComparison[];
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const msg =
      (data as { error?: { message?: string } })?.error?.message ??
      `请求失败 (HTTP ${resp.status})`;
    throw new Error(msg);
  }
  return data as T;
}

export function listCaseScopeSpans(
  caseId: string
): Promise<{ case_id: string; spans: ScopeSpanOption[] }> {
  return requestJson(`/api/cases/${encodeURIComponent(caseId)}/scope-spans`);
}

export function compareCaseClauses(
  caseId: string,
  payload: { left_span_id: string; right_span_id: string; topic?: string }
): Promise<ClauseComparison> {
  return requestJson(`/api/cases/${encodeURIComponent(caseId)}/compare`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function createCaseReportSnapshot(
  caseId: string,
  payload: {
    title?: string;
    is_demo_data?: boolean;
    demo_notice?: string;
    comparisons?: ClauseComparison[];
  }
): Promise<ReportSnapshot> {
  return requestJson(`/api/cases/${encodeURIComponent(caseId)}/reports`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function listCaseReportSnapshots(
  caseId: string
): Promise<ReportSnapshotSummary[]> {
  return requestJson(`/api/cases/${encodeURIComponent(caseId)}/reports`);
}

export function getReportSnapshotJson(reportId: string): Promise<ReportSnapshot> {
  return requestJson(`/api/reports/${encodeURIComponent(reportId)}?format=json`);
}

export function reportHtmlUrl(reportId: string): string {
  return `/api/reports/${encodeURIComponent(reportId)}?format=html`;
}
