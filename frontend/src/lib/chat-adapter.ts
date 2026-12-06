import type { ChatModelAdapter, ChatModelRunResult, ThreadMessage } from '@assistant-ui/react';

import { parseSseStream } from './sse';
import type {
  AnswerWithEvidenceResult,
  ClaimReady,
  EvidenceSpanSample,
  PageAnchor,
  SearchEvidenceResult,
  StreamEvent,
} from './types/stream-events';

export type EvidenceToolArgs = { query: string; case_id?: string; workspace_id?: string; top_k?: number };
export type EvidenceToolResult = {
  is_sample: boolean;
  case_id?: string | null;
  status?: string | null;
  empty_reason?: string | null;
  note?: string | null;
  evidence_spans: EvidenceSpanSample[];
  page_anchors?: PageAnchor[];
  claim_text?: string;
  blocked?: boolean;
  error_code?: string;
  message?: string;
};

export type AnswerWithEvidenceToolArgs = { query: string; case_id?: string };
export type AnswerWithEvidenceToolResult = AnswerWithEvidenceResult;

interface TrackedToolCall {
  toolCallId: string;
  toolName: string;
  args: Record<string, unknown>;
  result?: unknown;
  finished: boolean;
}

function extractText(message: ThreadMessage): string {
  return message.content
    .filter((part): part is { type: 'text'; text: string } => part.type === 'text')
    .map((part) => part.text)
    .join('\n');
}

function toBackendRole(role: ThreadMessage['role']): 'user' | 'assistant' | 'system' {
  return role;
}

/**
 * fetch / stream 取消时抛出的是 DOMException，assistant-ui 的运行时只把
 * `Error && name === "AbortError"` 识别为“已取消”。这里统一转换为真正的
 * Error，确保点击“停止生成”后消息状态是 cancelled 而不是 error。
 */
function createAbortError(): Error {
  const error = new Error('已停止生成');
  error.name = 'AbortError';
  return error;
}

function upsertClaim(claims: ClaimReady[], next: ClaimReady): ClaimReady[] {
  const index = claims.findIndex((item) => item.id === next.id);
  if (index === -1) {
    return [...claims, next];
  }
  const updated = claims.slice();
  updated[index] = next;
  return updated;
}

/**
 * 将 FastAPI 的 SSE 事件流转换为 assistant-ui 的 ChatModelAdapter。
 * Day 9：支持多步工具调用链按真实执行顺序呈现（retrieve_evidence / search_evidence /
 * read_span / compare_requirements / update_checklist / request_fact / answer_with_evidence）。
 */
export function createEvidenceDeskAdapter(
  workspaceId: string,
  caseId?: string
): ChatModelAdapter {
  return {
    async *run({ messages, abortSignal }) {
      const backendMessages = messages.map((m) => ({
        role: toBackendRole(m.role),
        content: extractText(m),
      }));

      let text = '';
      let toolSeq = 0;
      const toolCalls: TrackedToolCall[] = [];
      let latestRetrievalSpans: EvidenceSpanSample[] = [];
      let pendingClaims: ClaimReady[] = [];

      function findLatestOpenTool(toolName: string): TrackedToolCall | undefined {
        for (let i = toolCalls.length - 1; i >= 0; i -= 1) {
          if (toolCalls[i].toolName === toolName && !toolCalls[i].finished) {
            return toolCalls[i];
          }
        }
        for (let i = toolCalls.length - 1; i >= 0; i -= 1) {
          if (toolCalls[i].toolName === toolName) {
            return toolCalls[i];
          }
        }
        return undefined;
      }

      function buildResult(): ChatModelRunResult {
        const content: ChatModelRunResult['content'] = [];
        if (text) {
          content.push({ type: 'text', text });
        }
        for (const call of toolCalls) {
          let effectiveResult = call.result;
          if (
            call.toolName === 'answer_with_evidence' &&
            effectiveResult === undefined &&
            pendingClaims.length > 0
          ) {
            effectiveResult = {
              claims: pendingClaims,
              evidence_spans: latestRetrievalSpans,
              has_insufficient_evidence: false,
              is_sample: false,
            } satisfies AnswerWithEvidenceToolResult;
          }
          content.push({
            type: 'tool-call',
            toolCallId: call.toolCallId,
            toolName: call.toolName,
            args: call.args as never,
            argsText: JSON.stringify(call.args),
            result: effectiveResult,
          });
        }
        if (content.length === 0) {
          content.push({ type: 'text', text: '' });
        }
        return { content };
      }

      try {
        const response = await fetch('/api/chat/stream', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: workspaceId,
            ...(caseId ? { case_id: caseId } : {}),
            messages: backendMessages,
          }),
          signal: abortSignal,
        });

        if (!response.ok || !response.body) {
          throw new Error(`对话请求失败: HTTP ${response.status}`);
        }

        for await (const event of parseSseStream(
          response.body,
          abortSignal
        ) as AsyncGenerator<StreamEvent, void>) {
          switch (event.type) {
            case 'run_started':
              break;
            case 'text_delta':
              text += event.delta;
              yield buildResult();
              break;
            case 'tool_started': {
              toolSeq += 1;
              toolCalls.push({
                toolCallId: `${event.tool_name}-${toolSeq}`,
                toolName: event.tool_name,
                args: (event.arguments ?? {}) as Record<string, unknown>,
                finished: false,
              });
              yield buildResult();
              break;
            }
            case 'tool_finished': {
              const target = findLatestOpenTool(event.tool_name);
              if (
                event.tool_name === 'retrieve_evidence' ||
                event.tool_name === 'search_evidence'
              ) {
                const raw = event.result as SearchEvidenceResult & {
                  blocked?: boolean;
                  error_code?: string;
                  message?: string;
                };
                const mapped: EvidenceToolResult = {
                  is_sample: Boolean(raw.is_sample),
                  case_id: raw.case_id,
                  status: raw.status,
                  empty_reason: raw.empty_reason,
                  note: raw.blocked ? raw.message : raw.note,
                  evidence_spans: raw.evidence_spans ?? [],
                  page_anchors: raw.page_anchors ?? [],
                  blocked: raw.blocked,
                  error_code: raw.error_code,
                  message: raw.message,
                };
                if (mapped.evidence_spans.length > 0) {
                  latestRetrievalSpans = mapped.evidence_spans;
                }
                if (target) {
                  target.result = mapped;
                  target.finished = true;
                }
              } else if (event.tool_name === 'answer_with_evidence') {
                const raw = event.result as AnswerWithEvidenceResult;
                const mapped: AnswerWithEvidenceToolResult = {
                  run_id: raw.run_id,
                  claims: raw.claims ?? [],
                  evidence_spans: raw.evidence_spans ?? [],
                  has_insufficient_evidence: Boolean(raw.has_insufficient_evidence),
                  insufficient_reason: raw.insufficient_reason,
                  summary: raw.summary,
                  is_sample: Boolean(raw.is_sample),
                };
                pendingClaims = mapped.claims;
                if (target) {
                  target.result = mapped;
                  target.finished = true;
                }
              } else if (target) {
                target.result = event.result;
                target.finished = true;
              }
              yield buildResult();
              break;
            }
            case 'claim_ready': {
              pendingClaims = upsertClaim(pendingClaims, event.claim);
              const ansTarget = findLatestOpenTool('answer_with_evidence');
              if (ansTarget && ansTarget.result) {
                const current = ansTarget.result as AnswerWithEvidenceToolResult;
                ansTarget.result = {
                  ...current,
                  claims: upsertClaim(current.claims, event.claim),
                };
              }
              yield buildResult();
              break;
            }
            case 'clarification_required':
              yield buildResult();
              break;
            case 'run_finished':
              yield buildResult();
              return;
            case 'error':
              yield {
                ...buildResult(),
                status: {
                  type: 'incomplete',
                  reason: 'error',
                  error: event.message,
                },
              };
              return;
            default:
              break;
          }
        }

        // 流被提前取消时（reader.cancel 可能让循环正常结束），同样视为已取消。
        if (abortSignal.aborted) {
          throw createAbortError();
        }
      } catch (error) {
        if (abortSignal.aborted) {
          throw createAbortError();
        }
        throw error;
      }
    },
  };
}
