import { env } from '$env/dynamic/private';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

export function readArchive<T>(read: (db: DatabaseSync) => T): T {
  const path = join(env.COMMA_ARCHIVE_ROOT || '/data/comma-archive', 'state', 'archive-v12.sqlite3');
  const db = new DatabaseSync(path, { readOnly: true });
  try {
    db.exec('BEGIN');
    return read(db);
  } finally {
    db.close();
  }
}

export function preference<T>(db: DatabaseSync, key: string): T | undefined {
  const value = db.prepare('SELECT value FROM preferences WHERE key = ?').get(key)?.value;
  return typeof value === 'string' ? JSON.parse(value) : undefined;
}
