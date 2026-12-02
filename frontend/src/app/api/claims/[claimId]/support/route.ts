import type { NextRequest } from 'next/server';

import { BACKEND_URL, backendHeaders, relayResponse } from '@/lib/backend-proxy';

export const dynamic = 'force-dynamic';

export async function PATCH(
  req: NextRequest,
  { params }: { params: { claimId: string } }
) {
  const body = await req.text();
  const response = await fetch(
    `${BACKEND_URL}/api/claims/${encodeURIComponent(params.claimId)}/support`,
    {
      method: 'PATCH',
      headers: backendHeaders(req, { 'content-type': 'application/json' }),
      body,
      cache: 'no-store',
    }
  );
  return relayResponse(response);
}
