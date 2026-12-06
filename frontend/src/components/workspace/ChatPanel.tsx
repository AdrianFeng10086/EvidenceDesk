'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  ContentPartPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useContentPartText,
  useLocalRuntime,
  useMessage,
  useMessageRuntime,
  useThread,
  useThreadRuntime,
} from '@assistant-ui/react';
import {
  AlertCircle,
  ClipboardCheck,
  GitCompare,
  Loader2,
  MessagesSquare,
  Plus,
  RefreshCw,
  Send,
  Sparkles,
  Square,
} from 'lucide-react';

import { MarkdownContent } from '@/components/markdown/MarkdownContent';
import { listCases, listCaseTemplates } from '@/lib/api/checklist';
import { createEvidenceDeskAdapter } from '@/lib/chat-adapter';
import type {
  CaseDetail,
  CaseSummary,
  CaseTemplate,
} from '@/lib/types/checklist';
import { cn } from '@/lib/utils';
import { AnswerWithEvidenceCard } from './AnswerWithEvidenceCard';
import { CaseScopeModal } from './CaseScopeModal';
import { ChecklistPanel } from './ChecklistPanel';
import { ComparisonReportPanel } from './ComparisonReportPanel';
import { EvidenceCard, RetrieveEvidenceCard } from './EvidenceCard';
import {
  CompareRequirementsCard,
  ReadSpanCard,
  RequestFactCard,
  UpdateChecklistCard,
} from './WorkflowToolCards';

interface ChatPanelProps {
  workspaceId: string;
}

const SUGGESTIONS = [
  '这个项目的申报条件有哪些？',
  '我们公司符合申报资格吗？',
  '需要准备哪些证明材料？',
];

/**
 * 中间面板：对话与清单。
 *
 * 通过 assistant-ui 的 LocalRuntime 承载 FastAPI SSE 文本流：
 * - 适配器见 lib/chat-adapter.ts
 * - 证据卡通过 makeAssistantToolUI 注册（见 EvidenceCard.tsx）
 * - 运行状态、停止生成、失败重试均由运行时状态驱动
 */
export function ChatPanel({ workspaceId }: ChatPanelProps) {
  const [activeTab, setActiveTab] = useState<'chat' | 'checklist' | 'compare'>('chat');
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [templates, setTemplates] = useState<CaseTemplate[]>([]);
  const [templateFilter, setTemplateFilter] = useState('');
  const [activeCaseId, setActiveCaseId] = useState<string | null>(null);

  const [modalMode, setModalMode] = useState<'create' | 'edit-scope' | null>(null);
  const [editingCase, setEditingCase] = useState<CaseDetail | null>(null);
  const [checklistRefreshTick, setChecklistRefreshTick] = useState(0);

  const refreshCases = useCallback(async () => {
    try {
      const [caseList, tplList] = await Promise.all([
        listCases({
          template_key: templateFilter || undefined,
        }),
        listCaseTemplates(),
      ]);
      setCases(caseList);
      setTemplates(tplList);
      setActiveCaseId((prev) => {
        if (prev && caseList.some((c) => c.id === prev)) return prev;
        return caseList[0]?.id ?? null;
      });
    } catch {
      // 后端未就绪时保持默认空间对话可用
    }
  }, [templateFilter]);

  useEffect(() => {
    void refreshCases();
  }, [refreshCases, workspaceId]);

  const adapter = useMemo(
    () => createEvidenceDeskAdapter(workspaceId, activeCaseId ?? undefined),
    [workspaceId, activeCaseId]
  );
  const runtime = useLocalRuntime(adapter);

  const handleSavedCase = (saved: CaseDetail) => {
    setActiveCaseId(saved.id);
    setChecklistRefreshTick((v) => v + 1);
    void refreshCases();
  };

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <RetrieveEvidenceCard />
      <EvidenceCard />
      <ReadSpanCard />
      <CompareRequirementsCard />
      <RequestFactCard />
      <UpdateChecklistCard />
      <AnswerWithEvidenceCard />

      <div className="flex h-full min-h-0 flex-col">
        {/* 顶部栏：工作台标题 + 事项选择/模板过滤/新建事项 + 对话/核对标签切换 */}
        <header className="flex flex-shrink-0 flex-col gap-2.5 border-b border-slate-200 bg-white px-4 py-3 sm:px-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-base font-medium text-slate-900">有据工作台</h1>
              <p className="text-xs text-slate-500">
                问题—结论—证据—条件核查—人工确认
              </p>
            </div>

            <div className="flex items-center gap-1 rounded-xl border border-slate-200 bg-slate-50 p-1 text-xs">
              <button
                type="button"
                onClick={() => setActiveTab('chat')}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition-colors',
                  activeTab === 'chat'
                    ? 'bg-white text-sky-700 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                )}
              >
                <MessagesSquare className="h-3.5 w-3.5" />
                对话问答
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('checklist')}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition-colors',
                  activeTab === 'checklist'
                    ? 'bg-white text-sky-700 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                )}
              >
                <ClipboardCheck className="h-3.5 w-3.5" />
                条件核对与事实
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('compare')}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition-colors',
                  activeTab === 'compare'
                    ? 'bg-white text-sky-700 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                )}
              >
                <GitCompare className="h-3.5 w-3.5" />
                对照与报告
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-slate-500">决策事项：</span>
            <select
              aria-label="选择决策事项"
              value={activeCaseId ?? ''}
              onChange={(e) => setActiveCaseId(e.target.value || null)}
              className="max-w-[240px] rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-800 focus:border-sky-400 focus:outline-none"
            >
              <option value="">默认空间范围（{workspaceId}）</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.title}（{c.scope_item_count} 份）
                </option>
              ))}
            </select>

            <select
              aria-label="按模板过滤事项"
              value={templateFilter}
              onChange={(e) => setTemplateFilter(e.target.value)}
              className="rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 text-xs text-slate-600 focus:border-sky-400 focus:outline-none"
            >
              <option value="">全部领域模板</option>
              {templates.map((tpl) => (
                <option key={tpl.key} value={tpl.key}>
                  {tpl.name}
                </option>
              ))}
            </select>

            <button
              type="button"
              onClick={() => {
                setEditingCase(null);
                setModalMode('create');
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700 hover:bg-sky-100"
            >
              <Plus className="h-3.5 w-3.5" />
              新建事项
            </button>
          </div>
        </header>

        {activeTab === 'chat' ? (
          <ThreadView workspaceId={workspaceId} />
        ) : activeTab === 'checklist' ? (
          <ChecklistPanel
            caseId={activeCaseId}
            refreshTrigger={checklistRefreshTick}
            onCreateCase={() => {
              setEditingCase(null);
              setModalMode('create');
            }}
            onEditScope={(detail) => {
              setEditingCase(detail);
              setModalMode('edit-scope');
            }}
          />
        ) : (
          <ComparisonReportPanel
            caseId={activeCaseId}
            onCreateCase={() => {
              setEditingCase(null);
              setModalMode('create');
            }}
          />
        )}
      </div>

      <CaseScopeModal
        open={modalMode !== null}
        mode={modalMode ?? 'create'}
        currentWorkspaceId={workspaceId}
        editingCase={editingCase}
        onClose={() => setModalMode(null)}
        onSaved={handleSavedCase}
      />
    </AssistantRuntimeProvider>
  );
}

function ThreadView({ workspaceId }: ChatPanelProps) {
  const isEmpty = useThread((s) => s.messages.length === 0);
  const isRunning = useThread((s) => s.isRunning);
  const threadRuntime = useThreadRuntime();

  const handleSuggestion = (question: string) => {
    void threadRuntime.append({
      role: 'user',
      content: [{ type: 'text', text: question }],
    });
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {isRunning && (
        <div className="flex justify-end border-b border-slate-100 bg-slate-50/60 px-4 py-1.5 sm:px-6">
          <RunStatus isRunning={isRunning} />
        </div>
      )}

      {isEmpty ? (
        <EmptyState workspaceId={workspaceId} onPick={handleSuggestion} />
      ) : (
        <ThreadPrimitive.Root className="min-h-0 flex-1">
          <ThreadPrimitive.Viewport className="h-full overflow-y-auto px-4 py-6 sm:px-6">
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 2xl:max-w-4xl">
              <ThreadPrimitive.Messages
                components={{
                  UserMessage,
                  AssistantMessage,
                }}
              />
            </div>
          </ThreadPrimitive.Viewport>
        </ThreadPrimitive.Root>
      )}

      <ComposerBar isRunning={isRunning} />
    </div>
  );
}

function RunStatus({ isRunning }: { isRunning: boolean }) {
  if (!isRunning) return null;

  return (
    <div className="flex items-center gap-2 rounded-full border border-sky-200 bg-sky-50 px-3 py-1 text-xs text-sky-700">
      <Loader2 className="h-3.5 w-3.5 animate-spin" />
      正在生成
    </div>
  );
}

function EmptyState({
  workspaceId,
  onPick,
}: {
  workspaceId: string;
  onPick: (question: string) => void;
}) {
  return (
    <div className="flex flex-1 items-center justify-center overflow-y-auto px-6 py-10">
      <div className="max-w-md text-center">
        <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-sky-200 bg-sky-50">
          <MessagesSquare className="h-6 w-6 text-sky-600" />
        </div>
        <h2 className="mb-3 text-xl font-medium text-slate-900">开始提问</h2>
        <p className="text-sm leading-relaxed text-slate-500">
          您可以询问关于资料空间
          <span className="mx-1 font-mono text-slate-700">{workspaceId}</span>
          中已上传文档的问题。回答会附上具体证据引用，并标注数据来源。
        </p>
        <div className="mt-6 space-y-2">
          {SUGGESTIONS.map((question) => (
            <button
              key={question}
              type="button"
              onClick={() => onPick(question)}
              className="w-full rounded-lg border border-slate-200 bg-white px-4 py-2.5 text-left text-sm text-slate-700 transition-colors hover:border-sky-300 hover:bg-sky-50"
            >
              {question}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

function UserMessage() {
  return (
    <MessagePrimitive.Root className="flex justify-end">
      <div className="max-w-[85%] rounded-2xl border border-sky-200 bg-sky-50 px-4 py-3 text-sm leading-relaxed text-slate-900">
        <MessagePrimitive.Content components={{ Text: UserText }} />
      </div>
    </MessagePrimitive.Root>
  );
}

function UserText() {
  return (
    <p className="whitespace-pre-wrap">
      <ContentPartPrimitive.Text />
    </p>
  );
}

function AssistantMessage() {
  const status = useMessage((m) => m.status);
  const messageRuntime = useMessageRuntime();

  const isRunning = status?.type === 'running';
  const isCancelled =
    status?.type === 'incomplete' && status.reason === 'cancelled';
  const isError = status?.type === 'incomplete' && status.reason === 'error';

  const errorText = isError
    ? status.error instanceof Error
      ? status.error.message
      : typeof status.error === 'string'
        ? status.error
        : '生成失败，请稍后重试'
    : null;

  return (
    <MessagePrimitive.Root className="flex gap-4">
      <div className="mt-0.5 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg border border-sky-200 bg-sky-50">
        <Sparkles className="h-4 w-4 text-sky-600" />
      </div>

      <div className="min-w-0 flex-1">
        <div className="text-sm leading-relaxed text-slate-800">
          <MessagePrimitive.Content components={{ Text: AssistantText }} />
        </div>

        {isRunning && (
          <div className="mt-2 flex items-center gap-2 text-xs text-slate-500">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            正在生成…
          </div>
        )}

        {isCancelled && (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <span className="inline-flex items-center gap-1.5">
              <Square className="h-3 w-3" />
              已停止生成
            </span>
            <RetryButton onRetry={() => messageRuntime.reload()} />
          </div>
        )}

        {isError && (
          <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <span className="inline-flex min-w-0 items-center gap-1.5">
              <AlertCircle className="h-3.5 w-3.5 flex-shrink-0" />
              <span className="truncate" title={errorText ?? undefined}>
                {errorText}
              </span>
            </span>
            <RetryButton onRetry={() => messageRuntime.reload()} />
          </div>
        )}
      </div>
    </MessagePrimitive.Root>
  );
}

function RetryButton({ onRetry }: { onRetry: () => void }) {
  return (
    <button
      type="button"
      onClick={onRetry}
      className="inline-flex items-center gap-1 rounded-md border border-slate-300 px-2 py-1 text-xs text-slate-600 transition-colors hover:border-sky-400 hover:text-sky-700 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-sky-300"
    >
      <RefreshCw className="h-3 w-3" />
      重试
    </button>
  );
}

function AssistantText() {
  const { text, status } = useContentPartText();

  return (
    <div className="min-w-0">
      <MarkdownContent content={text} />
      {status.type === 'running' && (
        <span className="ml-0.5 inline-block h-3.5 w-1.5 translate-y-0.5 animate-pulse rounded-sm bg-sky-500" />
      )}
    </div>
  );
}

function ComposerBar({ isRunning }: { isRunning: boolean }) {
  return (
    <div className="flex-shrink-0 border-t border-slate-200 bg-white px-3 py-3 sm:px-6 sm:py-4">
      <ComposerPrimitive.Root className="mx-auto flex w-full max-w-3xl items-end gap-2 2xl:max-w-4xl">
        <ComposerPrimitive.Input
          rows={1}
          minRows={1}
          maxRows={8}
          submitOnEnter
          cancelOnEscape
          placeholder={
            isRunning
              ? '正在生成，可点击右侧按钮停止…'
              : '输入您的问题…（Enter 发送，Shift+Enter 换行）'
          }
          className="max-h-[40vh] min-h-[48px] w-full flex-1 resize-none rounded-xl border border-slate-300 bg-white px-4 py-3 text-slate-900 placeholder:text-slate-400 focus:border-sky-400 focus:outline-none focus:ring-1 focus:ring-sky-100"
        />

        {isRunning ? (
          <ComposerPrimitive.Cancel
            title="停止生成"
            aria-label="停止生成"
            className="flex flex-shrink-0 items-center gap-2 rounded-xl border border-slate-200 bg-slate-100 px-4 py-3 text-slate-700 transition-colors hover:bg-slate-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-300 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Square className="h-4 w-4 fill-current" />
          </ComposerPrimitive.Cancel>
        ) : (
          <ComposerPrimitive.Send
            title="发送"
            aria-label="发送"
            className={cn(
              'flex flex-shrink-0 items-center gap-2 rounded-xl bg-sky-600 px-4 py-3 text-white transition-colors',
              'hover:bg-sky-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-300',
              'disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400'
            )}
          >
            <Send className="h-4 w-4" />
          </ComposerPrimitive.Send>
        )}
      </ComposerPrimitive.Root>
    </div>
  );
}
