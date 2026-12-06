import type {
  CaseDetail,
  CaseSummary,
  CaseTemplate,
  CheckItem,
  ChecklistState,
  CheckStatus,
  FactSource,
  WorkspaceSummary,
} from '@/lib/types/checklist';

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message =
      (data as { error?: { message?: string } })?.error?.message ??
      `请求失败 (HTTP ${response.status})`;
    throw new Error(message);
  }
  return data as T;
}

export function listWorkspaces(): Promise<WorkspaceSummary[]> {
  return requestJson<WorkspaceSummary[]>('/api/workspaces');
}

export function listCaseTemplates(): Promise<CaseTemplate[]> {
  return requestJson<CaseTemplate[]>('/api/case-templates');
}

export function listCases(params?: {
  template_key?: string;
  workspace_id?: string;
}): Promise<CaseSummary[]> {
  const sp = new URLSearchParams();
  if (params?.template_key) sp.set('template_key', params.template_key);
  if (params?.workspace_id) sp.set('workspace_id', params.workspace_id);
  const qs = sp.toString();
  return requestJson<CaseSummary[]>(qs ? `/api/cases?${qs}` : '/api/cases');
}

export function getCaseDetail(caseId: string): Promise<CaseDetail> {
  return requestJson<CaseDetail>(`/api/cases/${encodeURIComponent(caseId)}`);
}

export function createCase(payload: {
  title: string;
  description?: string;
  template_key?: string;
  primary_workspace_id?: string;
  scope_items: { workspace_id: string; document_version_id: string }[];
}): Promise<CaseDetail> {
  return requestJson<CaseDetail>('/api/cases', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function replaceCaseScope(
  caseId: string,
  scopeItems: { workspace_id: string; document_version_id: string }[]
): Promise<CaseDetail> {
  return requestJson<CaseDetail>(
    `/api/cases/${encodeURIComponent(caseId)}/scope`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(scopeItems),
    }
  );
}

export function getChecklistState(caseId: string): Promise<ChecklistState> {
  return requestJson<ChecklistState>(
    `/api/cases/${encodeURIComponent(caseId)}/checklist`
  );
}

export function evaluateChecklist(
  caseId: string,
  useLlm = true
): Promise<ChecklistState> {
  return requestJson<ChecklistState>(
    `/api/cases/${encodeURIComponent(caseId)}/checklist/evaluate`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ use_llm: useLlm }),
    }
  );
}

export function upsertFacts(
  caseId: string,
  facts: {
    key: string;
    label?: string;
    value: string;
    unit?: string;
    source?: FactSource;
    confirmed?: boolean;
  }[],
  autoRecheck = true
): Promise<ChecklistState> {
  return requestJson<ChecklistState>(
    `/api/cases/${encodeURIComponent(caseId)}/facts`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ facts, auto_recheck: autoRecheck }),
    }
  );
}

export function deleteFact(
  caseId: string,
  factId: string,
  autoRecheck = true
): Promise<ChecklistState> {
  return requestJson<ChecklistState>(
    `/api/cases/${encodeURIComponent(caseId)}/facts/${encodeURIComponent(factId)}?auto_recheck=${autoRecheck}`,
    { method: 'DELETE' }
  );
}

export function confirmCheckItem(
  caseId: string,
  itemId: string,
  payload: {
    status?: CheckStatus;
    human_confirmed: boolean;
    confirmation_note?: string;
  }
): Promise<CheckItem> {
  return requestJson<CheckItem>(
    `/api/cases/${encodeURIComponent(caseId)}/checklist/${encodeURIComponent(itemId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
}
