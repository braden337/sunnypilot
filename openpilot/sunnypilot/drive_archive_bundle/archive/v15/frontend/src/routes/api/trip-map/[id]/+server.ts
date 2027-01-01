import { json } from '@sveltejs/kit';
import { callArchiveWorker, workerConfigured } from '$lib/server/archive-worker';
import { cachedTripMap } from '$lib/server/trip-map';
import type { RequestHandler } from './$types';

const headers = { 'cache-control': 'no-store' };

export const GET: RequestHandler = async ({ params }) => {
  if (!/^trip-[a-f0-9]{20}$/.test(params.id)) {
    return json({ error: 'Trip is no longer in the catalog' }, { status: 404, headers });
  }
  if (workerConfigured()) {
    const reply = await callArchiveWorker('trip-map', params.id);
    return json(reply.body, { status: reply.status, headers });
  }
  try {
    const map = cachedTripMap(params.id);
    if (map) return json(map, { headers });
    return json({ error: 'Trip has no saved map' }, { status: 404, headers });
  } catch {
    return json({ error: 'Could not read the local archive database' }, { status: 503, headers });
  }
};
