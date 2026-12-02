import type { NextRequest } from 'next/server';

import { BACKEND_URL, backendHeaders, relayResponse } from '@/lib/backend-proxy';

export const dynamic = 'force-dynamic';

export async function POST(
  req: NextRequest,
  { params }: { params: { claimId: string } }
) {
  const response = await fetch(
    `${BACKEND_URL}/api/claims/${encodeURIComponent(params.claimId)}/revalidate`,
    {
      method: 'POST',
      headers: backendHeaders(req),
      cache: 'no-store',
    }
  );
  return relayResponse(response);
}
