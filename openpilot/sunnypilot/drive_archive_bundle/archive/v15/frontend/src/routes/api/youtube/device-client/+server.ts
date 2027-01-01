import { env } from '$env/dynamic/private';
import { json } from '@sveltejs/kit';
import { mkdtemp, mkdir, open, rename, rm } from 'node:fs/promises';
import { join } from 'node:path';
import type { RequestHandler } from './$types';

function isPrivateIpv4(address: string) {
  const octets = address.replace(/^::ffff:/, '').split('.');
  if (octets.length !== 4 || octets.some(octet => !/^\d{1,3}$/.test(octet) || Number(octet) > 255)) return false;
  const [first, second] = octets.map(Number);
  return first === 127 || first === 10 || (first === 172 && second >= 16 && second <= 31)
    || (first === 192 && second === 168);
}

export const POST: RequestHandler = async ({ request, url, getClientAddress }) => {
  if (request.headers.get('origin') !== url.origin || !isPrivateIpv4(getClientAddress())
      || !isPrivateIpv4(url.hostname)) {
    return json({ error: 'Open Archive on the 3X’s private LAN address to import this file.' }, { status: 403 });
  }

  let client: { client_id?: unknown; client_secret?: unknown };
  try {
    const size = Number(request.headers.get('content-length'));
    if (!Number.isInteger(size) || size < 1 || size > 8192
        || request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      throw new Error('Invalid request');
    }
    const body = await request.arrayBuffer();
    if (body.byteLength !== size) throw new Error('Invalid request size');
    client = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body))?.installed;
    if (typeof client?.client_id !== 'string' || !client.client_id.endsWith('.apps.googleusercontent.com')
        || typeof client.client_secret !== 'string' || !client.client_secret.trim()) {
      throw new Error('Invalid client');
    }
  } catch {
    return json({ error: 'Choose a valid TVs and Limited Input devices OAuth client JSON.' }, { status: 400 });
  }

  const state = join(env.COMMA_ARCHIVE_ROOT || '/data/comma-archive', 'state');
  try {
    await mkdir(state, { recursive: true, mode: 0o700 });
    const temporary = await mkdtemp(join(state, '.oauth-client-'));
    try {
      const path = join(temporary, 'device-client.json');
      const file = await open(path, 'wx', 0o600);
      try {
        await file.writeFile(JSON.stringify({
          installed: { client_id: client.client_id, client_secret: client.client_secret }
        }));
        await file.sync();
      } finally {
        await file.close();
      }
      await rename(path, join(state, 'device-client.json'));
      await rm(join(state, 'device-client.rejected'), { force: true });
    } finally {
      await rm(temporary, { recursive: true, force: true });
    }
  } catch {
    return json({ error: 'Could not save the device OAuth client.' }, { status: 500 });
  }
  return json({ configured: true });
};
