import type { EvidenceSpanSample } from './stream-events';

export type FactSource = 'user_input' | 'clarified' | 'document_extracted';
export type CheckStatus = 'met' | 'not_met' | 'insufficient_info' | 'needs_human';
export type EvaluationMode = 'programmatic' | 'ambiguous_human';

export interface WorkspaceSummary {
  id: string;
  name: string;
  description?: string | null;
  owner_id: string;
  document_count?: number;
}

export interface ScopeItem {
  id: string;
  workspace_id: string;
  workspace_name?: string | null;
  document_id?: string | null;
  document_version_id: string;
  document_name?: string | null;
  file_name?: string | null;
  file_suffix?: string | null;
  file_version?: number | null;
  applicable_scope?: string | null;
  source_state: string;
  parse_status?: string | null;
  index_status?: string | null;
}

export interface CaseSummary {
  id: string;
  owner_id: string;
  title: string;
  description?: string | null;
  template_key?: string | null;
  primary_workspace_id?: string | null;
  scope_item_count: number;
  scope_hash?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CaseDetail extends CaseSummary {
  scope_items: ScopeItem[];
  scope_snapshot: Record<string, unknown>;
}

export interface FactFieldTemplate {
  key: string;
  label: string;
  input_type: 'text' | 'number' | 'date' | 'select' | 'boolean';
  placeholder?: string | null;
  unit?: string | null;
  options: string[];
  description?: string | null;
}

export interface CaseTemplate {
  key: string;
  name: string;
  description: string;
  suggested_facts: FactFieldTemplate[];
}

export interface FactItem {
  id: string;
  case_id: string;
  key: string;
  label?: string | null;
  value: string;
  unit?: string | null;
  source: FactSource;
  evidence_span_id?: string | null;
  confirmed: boolean;
  created_at: string;
  updated_at: string;
}

export interface UsedFactRef {
  id: string;
  key: string;
  label?: string | null;
  value: string;
  unit?: string | null;
  source: FactSource;
  confirmed: boolean;
}

export interface ClarificationItem {
  fact_key: string;
  label: string;
  question: string;
  reason: string;
  input_type: 'text' | 'number' | 'date' | 'select' | 'boolean';
  unit?: string | null;
  options: string[];
  related_check_item_ids: string[];
}

export interface CheckItem {
  id: string;
  case_id: string;
  requirement: string;
  premise?: string | null;
  status: CheckStatus;
  evaluation_mode: EvaluationMode;
  evaluation_reason?: string | null;
  required_facts: string[];
  used_facts: Record<string, UsedFactRef>;
  evidence_span_ids: string[];
  evidence_spans: EvidenceSpanSample[];
  rule_spec: Record<string, unknown>;
  scope_hash?: string | null;
  stale: boolean;
  stale_reason?: string | null;
  stale_at?: string | null;
  human_confirmed?: boolean | null;
  confirmation_note?: string | null;
  confirmed_by?: string | null;
  confirmed_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChecklistState {
  case_id: string;
  template_key?: string | null;
  scope_hash: string;
  has_stale_items: boolean;
  has_stale_claims: boolean;
  facts: FactItem[];
  check_items: CheckItem[];
  clarifications: ClarificationItem[];
  summary: Record<string, number>;
}
