/**
 * 后端 SSE 流式事件类型。
 * 与 docs/architecture.md 「三、流式事件协议」保持一致。
 */

import type { BBox } from './documents';

export interface RunStartedEvent {
  type: 'run_started';
  run_id: string;
  model: string;
  timestamp: string;
}

export interface TextDeltaEvent {
  type: 'text_delta';
  delta: string;
  timestamp: string;
}

export interface ToolStartedEvent {
  type: 'tool_started';
  tool_name: string;
  arguments: Record<string, unknown>;
  timestamp: string;
}

export interface PageAnchor {
  document_version_id: string;
  document_name?: string | null;
  workspace_name?: string | null;
  page: number;
  quote: string;
}

/**
 * 检索或核验返回的真实证据片段。
 */
export interface EvidenceSpanSample {
  id: string;
  evidence_span_id?: string;
  document_version_id?: string;
  document_id?: string;
  workspace_id?: string;
  workspace_name?: string | null;
  source_label?: string | null;
  document_name: string;
  file_name?: string;
  file_suffix?: string;
  page: number;
  page_count?: number;
  support_level?: string;
  block_index?: number;
  kind?: string;
  section_title?: string | null;
  text: string;
  char_start?: number;
  char_end?: number;
  bboxes?: BBox[];
  context_before?: string | null;
  context_after?: string | null;
  is_sample?: boolean;
}

export interface SearchEvidenceResult {
  is_sample: boolean;
  case_id?: string | null;
  status?: string | null;
  empty_reason?: string | null;
  note?: string | null;
  evidence_spans: EvidenceSpanSample[];
  page_anchors?: PageAnchor[];
}

export type SupportStatus =
  | 'supported'
  | 'partially_supported'
  | 'unsupported'
  | 'needs_human_review';

export type StatementType = 'direct' | 'inferred';

export interface CitationCheckItem {
  ref_id: string;
  resolved_span_id?: string | null;
  valid: boolean;
  reason_code: string;
  detail: string;
  document_version_id?: string | null;
  document_name?: string | null;
  workspace_name?: string | null;
  page?: number | null;
}

export interface ClaimReady {
  id: string;
  text: string;
  evidence_span_ids: string[];
  invalid_evidence_ids?: string[];
  citation_checks?: CitationCheckItem[];
  confidence?: string | null;
  validation_status: 'pending' | 'validated' | 'invalid';
  support_status?: SupportStatus;
  effective_support_status?: SupportStatus;
  support_reason?: string | null;
  statement_type?: StatementType;
  omitted_conditions?: string[];
  human_override_status?: SupportStatus | null;
  human_override_reason?: string | null;
  human_override_by?: string | null;
  human_override_at?: string | null;
  stale?: boolean;
  stale_reason?: string | null;
  stale_at?: string | null;
  source_count?: number;
  is_sample?: boolean;
}

export interface AnswerWithEvidenceResult {
  run_id?: string | null;
  claims: ClaimReady[];
  evidence_spans: EvidenceSpanSample[];
  has_insufficient_evidence: boolean;
  insufficient_reason?: string | null;
  summary?: string | null;
  is_sample: boolean;
}

export interface ToolFinishedEvent {
  type: 'tool_finished';
  tool_name: string;
  result: SearchEvidenceResult | AnswerWithEvidenceResult | Record<string, unknown>;
  duration_ms: number;
  timestamp: string;
}

export interface ClaimReadyEvent {
  type: 'claim_ready';
  claim: ClaimReady;
  timestamp: string;
}

export interface VisualEvidenceBox {
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  description: string;
  supports_claim_ids: string[];
}

export interface VisualEvidenceReadyEvent {
  type: 'visual_evidence_ready';
  visual_evidence: {
    id: string;
    image_id: string;
    page: number;
    boxes: VisualEvidenceBox[];
    validation_status: string;
  };
  timestamp: string;
}

export interface ClarificationRequiredEvent {
  type: 'clarification_required';
  case_id?: string;
  question: string;
  fact_key: string;
  label?: string;
  reason: string;
  input_type?: 'text' | 'number' | 'date' | 'select' | 'boolean';
  options?: string[];
  unit?: string | null;
  timestamp: string;
}

export interface RunFinishedEvent {
  type: 'run_finished';
  run_id: string;
  status?: 'completed' | 'incomplete' | 'cancelled' | 'failed';
  stop_reason?: string;
  incomplete_reason?: string | null;
  steps_used?: number;
  tool_calls_count?: number;
  tokens_used?: number;
  duration_ms?: number;
  summary: {
    claims_count: number;
    evidence_spans_count: number;
    visual_evidences_count: number;
    clarifications_count: number;
  };
  timestamp: string;
}

export interface ErrorEvent {
  type: 'error';
  error_code: string;
  message: string;
  recoverable: boolean;
  timestamp: string;
}

export type StreamEvent =
  | RunStartedEvent
  | TextDeltaEvent
  | ToolStartedEvent
  | ToolFinishedEvent
  | ClaimReadyEvent
  | VisualEvidenceReadyEvent
  | ClarificationRequiredEvent
  | RunFinishedEvent
  | ErrorEvent;
