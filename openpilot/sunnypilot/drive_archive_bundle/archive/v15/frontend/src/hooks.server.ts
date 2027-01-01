import { env } from '$env/dynamic/private';
import { json, type Handle } from '@sveltejs/kit';
import { networkInterfaces } from 'node:os';
import { initializeArchiveWorker, stopArchiveWorker } from '$lib/server/archive-worker';

export function init() {
  initializeArchiveWorker();
  process.once('sveltekit:shutdown', stopArchiveWorker);
}

export const handle: Handle = async ({ event, resolve }) => {
  const host = event.request.headers.get('host');
  const port = env.PORT ?? '3000';
  const suffix = port === '80' ? '' : ':' + port;
  const local = ['127.0.0.1', 'localhost'];
  for (const addresses of Object.values(networkInterfaces())) {
    for (const address of addresses ?? []) {
      if (address.family === 'IPv4') local.push(address.address);
    }
  }
  const origin = event.request.headers.get('origin');
  if (!local.some(address => host === address + suffix) || (origin && origin !== event.url.origin)) {
    return json({ error: 'Open Archive using the device’s IP address and port.' }, { status: 403 });
  }
  const response = await resolve(event);
  response.headers.set('x-content-type-options', 'nosniff');
  response.headers.set('x-frame-options', 'DENY');
  response.headers.set('referrer-policy', 'same-origin');
  return response;
};
