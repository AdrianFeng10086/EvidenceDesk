import type { NextRequest } from 'next/server';

import { BACKEND_URL, backendHeaders, relayResponse } from '@/lib/backend-proxy';

export const dynamic = 'force-dynamic';

export async function GET(req: NextRequest) {
  const response = await fetch(`${BACKEND_URL}/api/workspaces`, {
    method: 'GET',
    headers: backendHeaders(req),
    cache: 'no-store',
  });
  return relayResponse(response);
}

export async function POST(req: NextRequest) {
  const body = await req.text();
  const response = await fetch(`${BACKEND_URL}/api/workspaces`, {
    method: 'POST',
    headers: backendHeaders(req, { 'content-type': 'application/json' }),
    body,
    cache: 'no-store',
  });
  return relayResponse(response);
}
