'use client';

import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Check,
  FileText,
  FolderOpen,
  Loader2,
  X,
} from 'lucide-react';

import {
  createCase,
  listCaseTemplates,
  listWorkspaces,
  replaceCaseScope,
} from '@/lib/api/checklist';
import { listDocuments } from '@/lib/api/documents';
import type {
  CaseDetail,
  CaseTemplate,
  WorkspaceSummary,
} from '@/lib/types/checklist';
import type { DocumentSummary } from '@/lib/types/documents';
import { cn } from '@/lib/utils';

interface CaseScopeModalProps {
  open: boolean;
  mode: 'create' | 'edit-scope';
  currentWorkspaceId: string;
  editingCase?: CaseDetail | null;
  onClose: () => void;
  onSaved: (saved: CaseDetail) => void;
}

interface WorkspaceDocs {
  workspace: WorkspaceSummary;
  documents: DocumentSummary[];
}

export function CaseScopeModal({
  open,
  mode,
  currentWorkspaceId,
  editingCase,
  onClose,
  onSaved,
}: CaseScopeModalProps) {
  const [templates, setTemplates] = useState<CaseTemplate[]>([]);
  const [workspaceDocs, setWorkspaceDocs] = useState<WorkspaceDocs[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [templateKey, setTemplateKey] = useState('project_application');
  // key: versionId -> workspaceId
  const [selectedVersions, setSelectedVersions] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setError(null);
    setLoading(true);

    const loadAll = async () => {
      try {
        const [tpls, workspaces] = await Promise.all([
          listCaseTemplates(),
          listWorkspaces(),
        ]);
        const docsPerWs = await Promise.all(
          workspaces.map(async (ws) => {
            const res = await listDocuments(ws.id);
            return { workspace: ws, documents: res.documents };
          })
        );
        if (cancelled) return;
        setTemplates(tpls);
        setWorkspaceDocs(docsPerWs);

        if (mode === 'edit-scope' && editingCase) {
          setTitle(editingCase.title);
          setDescription(editingCase.description ?? '');
          setTemplateKey(editingCase.template_key ?? 'general');
          const initial: Record<string, string> = {};
          for (const item of editingCase.scope_items) {
            initial[item.document_version_id] = item.workspace_id;
          }
          setSelectedVersions(initial);
        } else {
          setTitle('');
          setDescription('');
          setTemplateKey(tpls[0]?.key ?? 'project_application');
          // 默认勾选当前空间已解析成功的最新版本
          const initial: Record<string, string> = {};
          const currentGroup = docsPerWs.find(
            (g) => g.workspace.id === currentWorkspaceId
          );
          for (const doc of currentGroup?.documents ?? []) {
            if (
              doc.latest_version &&
              doc.latest_version.parse_status === 'success'
            ) {
              initial[doc.latest_version.id] = currentWorkspaceId;
            }
          }
          setSelectedVersions(initial);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : '读取空间与模板失败');
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void loadAll();
    return () => {
      cancelled = true;
    };
  }, [open, mode, editingCase, currentWorkspaceId]);

  if (!open) return null;

  const toggleVersion = (
    doc: DocumentSummary,
    versionId: string,
    workspaceId: string
  ) => {
    setSelectedVersions((prev) => {
      const next = { ...prev };
      if (next[versionId]) {
        delete next[versionId];
        return next;
      }
      // 同一文档一次只固定引用一个不可变版本，避免新旧版本混用冲突
      for (const ver of doc.versions) {
        delete next[ver.id];
      }
      next[versionId] = workspaceId;
      return next;
    });
  };

  const handleSubmit = async () => {
    const scopeItems = Object.entries(selectedVersions).map(
      ([document_version_id, workspace_id]) => ({
        workspace_id,
        document_version_id,
      })
    );

    if (mode === 'create' && !title.trim()) {
      setError('请填写决策事项名称');
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const result =
        mode === 'edit-scope' && editingCase
          ? await replaceCaseScope(editingCase.id, scopeItems)
          : await createCase({
              title: title.trim(),
              description: description.trim() || undefined,
              template_key: templateKey,
              primary_workspace_id: currentWorkspaceId,
              scope_items: scopeItems,
            });
      onSaved(result);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const selectedCount = Object.keys(selectedVersions).length;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4">
      <div className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <div>
            <h2 className="text-base font-medium text-slate-900">
              {mode === 'create' ? '新建决策事项与固定检索范围' : '调整事项固定检索范围'}
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              选择参与核对的资料空间、文档与固定版本（仅限当前账户名下空间）
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
            aria-label="关闭"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {error && (
            <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {error}
            </div>
          )}

          {mode === 'edit-scope' && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0 text-amber-600" />
              <span>
                变更检索范围后，该事项下原有的对话结论（Claim）与条件核对清单（CheckItem）会自动标记为<strong>已过期</strong>，必须重新执行核对。
              </span>
            </div>
          )}

          {mode === 'create' && (
            <>
              <div>
                <label className="block text-xs font-medium text-slate-700">
                  案例模板（仅决定推荐事实表单字段，底层共用同一核对模型）
                </label>
                <div className="mt-1.5 grid grid-cols-2 gap-2 sm:grid-cols-4">
                  {templates.map((tpl) => (
                    <button
                      key={tpl.key}
                      type="button"
                      onClick={() => setTemplateKey(tpl.key)}
                      className={cn(
                        'rounded-lg border px-3 py-2 text-left text-xs transition-colors',
                        templateKey === tpl.key
                          ? 'border-sky-500 bg-sky-50 text-sky-900'
                          : 'border-slate-200 bg-white text-slate-700 hover:border-slate-300'
                      )}
                    >
                      <div className="font-medium">{tpl.name}</div>
                      <div className="mt-0.5 line-clamp-2 text-[10px] text-slate-500">
                        {tpl.description}
                      </div>
                    </button>
                  ))}
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="block text-xs font-medium text-slate-700">
                    事项名称 *
                  </label>
                  <input
                    type="text"
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    placeholder="例如：2026 重点项目申报资格核查"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-sky-400 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700">
                    备注说明（可选）
                  </label>
                  <input
                    type="text"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="记录核对对象或业务背景…"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-sky-400 focus:outline-none"
                  />
                </div>
              </div>
            </>
          )}

          {/* 跨空间固定版本选择器 */}
          <div>
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-slate-700">
                选择固定引用的文档版本（已选 {selectedCount} 份）
              </span>
              <span className="text-[11px] text-slate-400">
                支持跨资料空间同时引用
              </span>
            </div>

            {loading ? (
              <div className="mt-3 flex items-center gap-2 text-xs text-slate-500">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在加载资料空间与文档版本…
              </div>
            ) : (
              <div className="mt-2 space-y-3">
                {workspaceDocs.map(({ workspace, documents }) => (
                  <div
                    key={workspace.id}
                    className="rounded-xl border border-slate-200 bg-slate-50/60 p-3"
                  >
                    <div className="flex items-center gap-1.5 text-xs font-medium text-slate-700">
                      <FolderOpen className="h-3.5 w-3.5 text-sky-600" />
                      <span>{workspace.name}</span>
                      <span className="font-mono text-[10px] text-slate-400">
                        ({workspace.id})
                      </span>
                    </div>

                    {documents.length === 0 ? (
                      <p className="mt-1.5 text-xs text-slate-400">
                        该空间暂无可用文档
                      </p>
                    ) : (
                      <div className="mt-2 space-y-2">
                        {documents.map((doc) => (
                          <div
                            key={doc.id}
                            className="rounded-lg border border-slate-200 bg-white px-3 py-2"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex min-w-0 items-center gap-1.5 text-xs text-slate-800">
                                <FileText className="h-3.5 w-3.5 flex-shrink-0 text-slate-400" />
                                <span className="truncate font-medium">
                                  {doc.display_name}
                                </span>
                              </div>

                              <div className="flex flex-wrap items-center gap-1.5">
                                {doc.versions.map((ver) => {
                                  const checked = Boolean(selectedVersions[ver.id]);
                                  const ready = ver.parse_status === 'success';
                                  return (
                                    <button
                                      key={ver.id}
                                      type="button"
                                      disabled={!ready}
                                      onClick={() =>
                                        toggleVersion(doc, ver.id, workspace.id)
                                      }
                                      className={cn(
                                        'inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] transition-colors',
                                        checked
                                          ? 'border-sky-500 bg-sky-600 text-white'
                                          : ready
                                            ? 'border-slate-300 bg-white text-slate-600 hover:border-sky-300'
                                            : 'cursor-not-allowed border-slate-200 bg-slate-100 text-slate-400'
                                      )}
                                      title={
                                        ready
                                          ? `固定引用 v${ver.version} (${ver.file_hash.slice(0, 8)})`
                                          : `状态 ${ver.parse_status}，暂不可选`
                                      }
                                    >
                                      {checked && <Check className="h-3 w-3" />}
                                      v{ver.version}
                                      {doc.latest_version?.id === ver.id ? ' (最新)' : ''}
                                    </button>
                                  );
                                })}
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 bg-white px-3.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50"
          >
            取消
          </button>
          <button
            type="button"
            disabled={saving || loading}
            onClick={() => void handleSubmit()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-sky-700 disabled:opacity-50"
          >
            {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {mode === 'create' ? '创建事项并固定范围' : '保存范围变更'}
          </button>
        </div>
      </div>
    </div>
  );
}
