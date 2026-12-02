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

export type EvidenceToolArgs = { query: string; case_id?: string; workspace_id?: string };
export type EvidenceToolResult = {
  is_sample: boolean;
  case_id?: string | null;
  status?: string | null;
  empty_reason?: string | null;
  note?: string | null;
  evidence_spans: EvidenceSpanSample[];
  page_anchors?: PageAnchor[];
  claim_text?: string;
};

export type AnswerWithEvidenceToolArgs = { query: string; case_id?: string };
export type AnswerWithEvidenceToolResult = AnswerWithEvidenceResult;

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
 * Day 6：先接收 retrieve_evidence 工具结果，再接收 answer_with_evidence 逐条待核验/已核验结论。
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
      let retrievalToolName: 'retrieve_evidence' | 'search_evidence' = 'retrieve_evidence';
      let retrievalArgs: EvidenceToolArgs | null = null;
      let retrievalResult: EvidenceToolResult | null = null;

      let answerArgs: AnswerWithEvidenceToolArgs | null = null;
      let answerResult: AnswerWithEvidenceToolResult | null = null;
      let pendingClaims: ClaimReady[] = [];

      function buildResult(): ChatModelRunResult {
        const content: ChatModelRunResult['content'] = [];
        if (text) {
          content.push({ type: 'text', text });
        }
        if (retrievalArgs) {
          content.push({
            type: 'tool-call',
            toolCallId: 'evidence-retrieve',
            toolName: retrievalToolName,
            args: retrievalArgs,
            argsText: JSON.stringify(retrievalArgs),
            result: retrievalResult ?? undefined,
          });
        }
        if (answerArgs) {
          const effectiveAnswerResult: AnswerWithEvidenceToolResult | undefined =
            answerResult ??
            (pendingClaims.length > 0
              ? {
                  claims: pendingClaims,
                  evidence_spans: retrievalResult?.evidence_spans ?? [],
                  has_insufficient_evidence: false,
                  is_sample: false,
                }
              : undefined);

          content.push({
            type: 'tool-call',
            toolCallId: 'answer-with-evidence',
            toolName: 'answer_with_evidence',
            args: answerArgs,
            argsText: JSON.stringify(answerArgs),
            result: effectiveAnswerResult,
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
            case 'tool_started':
              if (
                event.tool_name === 'retrieve_evidence' ||
                event.tool_name === 'search_evidence'
              ) {
                retrievalToolName = event.tool_name;
                retrievalArgs = event.arguments as EvidenceToolArgs;
                yield buildResult();
              } else if (event.tool_name === 'answer_with_evidence') {
                answerArgs = event.arguments as AnswerWithEvidenceToolArgs;
                yield buildResult();
              }
              break;
            case 'tool_finished':
              if (
                event.tool_name === 'retrieve_evidence' ||
                event.tool_name === 'search_evidence'
              ) {
                const result = event.result as SearchEvidenceResult;
                retrievalResult = {
                  is_sample: result.is_sample,
                  case_id: result.case_id,
                  status: result.status,
                  empty_reason: result.empty_reason,
                  note: result.note,
                  evidence_spans: result.evidence_spans ?? [],
                  page_anchors: result.page_anchors ?? [],
                };
                yield buildResult();
              } else if (event.tool_name === 'answer_with_evidence') {
                const result = event.result as AnswerWithEvidenceResult;
                answerResult = {
                  run_id: result.run_id,
                  claims: result.claims ?? [],
                  evidence_spans: result.evidence_spans ?? [],
                  has_insufficient_evidence: Boolean(result.has_insufficient_evidence),
                  insufficient_reason: result.insufficient_reason,
                  summary: result.summary,
                  is_sample: Boolean(result.is_sample),
                };
                pendingClaims = answerResult.claims;
                yield buildResult();
              }
              break;
            case 'claim_ready':
              pendingClaims = upsertClaim(pendingClaims, event.claim);
              if (answerResult !== null) {
                const currentAnswer: AnswerWithEvidenceToolResult = answerResult;
                answerResult = {
                  ...currentAnswer,
                  claims: upsertClaim(currentAnswer.claims, event.claim),
                };
              }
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
