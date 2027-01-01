import { env } from '$env/dynamic/private';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import type { RequestHandler } from './$types';

export const GET: RequestHandler = async () => {
  if (!env.COMMA_ARCHIVE_WORKER) return new Response(null, { status: 404 });
  try {
    const logo = await readFile(resolve(dirname(env.COMMA_ARCHIVE_WORKER), '../../telemetry/v05/comma-mark-white.png'));
    return new Response(new Uint8Array(logo), { headers: { 'content-type': 'image/png' } });
  } catch {
    return new Response(null, { status: 404 });
  }
};
