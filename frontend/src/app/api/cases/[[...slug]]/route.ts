import type { NextRequest } from 'next/server';

import { BACKEND_URL, backendHeaders, relayResponse } from '@/lib/backend-proxy';

export const dynamic = 'force-dynamic';

async function forward(
  req: NextRequest,
  { params }: { params: { slug?: string[] } }
) {
  const suffix = (params.slug ?? []).map(encodeURIComponent).join('/');
  const path = suffix ? `/api/cases/${suffix}` : '/api/cases';
  const search = req.nextUrl.search || '';
  const method = req.method;
  const hasBody = method !== 'GET' && method !== 'HEAD';
  const body = hasBody ? await req.text() : undefined;
  const extra: Record<string, string> = {};
  if (hasBody && body) {
    extra['content-type'] = req.headers.get('content-type') ?? 'application/json';
  }
  const response = await fetch(`${BACKEND_URL}${path}${search}`, {
    method,
    headers: backendHeaders(req, extra),
    body: body || undefined,
    cache: 'no-store',
  });
  return relayResponse(response);
}

export const GET = forward;
export const POST = forward;
export const PUT = forward;
export const PATCH = forward;
export const DELETE = forward;
