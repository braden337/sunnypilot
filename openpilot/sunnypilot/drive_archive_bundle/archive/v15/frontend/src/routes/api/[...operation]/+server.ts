import { json } from '@sveltejs/kit';
import { callArchiveWorker } from '$lib/server/archive-worker';
import type { RequestHandler } from './$types';

const headers = { 'cache-control': 'no-store' };
const native = new Set(['native/dashboard', 'native/upload-progress']);
const mutations = new Set(['refresh', 'settings', 'places', 'upload', 'upload/action', 'youtube/disconnect']);
const notFound = () => json({ error: 'Not found' }, { status: 404, headers });

export const GET: RequestHandler = async ({ params, getClientAddress, url }) => {
  const operation = params.operation;
  if (native.has(operation)) {
    if (getClientAddress() !== '127.0.0.1' || url.hostname !== '127.0.0.1') {
      return json({ error: 'Available on the 3X only.' }, { status: 403, headers });
    }
  } else if (operation !== 'archive') {
    return notFound();
  }
  const reply = await callArchiveWorker(operation);
  return json(reply.body, { status: reply.status, headers });
};

export const POST: RequestHandler = async ({ params, request, url }) => {
  const operation = params.operation;
  if (!mutations.has(operation)) return notFound();
  if (request.headers.get('origin') !== url.origin) {
    return json({ error: 'Use the local webpage to change settings.' }, { status: 403, headers });
  }
  let data: unknown;
  try {
    const length = Number(request.headers.get('content-length'));
    if (!Number.isInteger(length) || length < 1 || length > 8192
        || request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      throw Error();
    }
    const body = await request.arrayBuffer();
    if (body.byteLength !== length) throw Error();
    data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body));
  } catch {
    return json({ error: 'Invalid request.' }, { status: 400, headers });
  }
  const reply = await callArchiveWorker(operation, data);
  return json(reply.body, { status: reply.status, headers });
};
