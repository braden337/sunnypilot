import { json } from '@sveltejs/kit';
import { cachedTripMap } from '$lib/server/trip-map';
import type { RequestHandler } from './$types';

const headers = { 'cache-control': 'no-store' };

export const GET: RequestHandler = ({ params }) => {
  if (!/^trip-[a-f0-9]{20}$/.test(params.id)) {
    return json({ error: 'Trip is no longer in the catalog' }, { status: 404, headers });
  }
  try {
    const map = cachedTripMap(params.id);
    if (map) return json(map, { headers });
    return json({ error: 'Trip has no saved map' }, { status: 404, headers });
  } catch {
    return json({ error: 'Could not read the local archive database' }, { status: 503, headers });
  }
};
