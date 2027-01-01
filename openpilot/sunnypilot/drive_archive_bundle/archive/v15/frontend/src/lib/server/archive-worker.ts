import { env } from '$env/dynamic/private';
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { createInterface } from 'node:readline';

interface Reply { id: number; status: number; body: unknown }
interface Pending { finish: (reply: Reply) => void; timer: ReturnType<typeof setTimeout> }

const unavailable: Reply = { id: 0, status: 503, body: { error: 'The local Archive worker is unavailable.' } };
let child: ChildProcessWithoutNullStreams | undefined;
let nextId = 0;
const pending = new Map<number, Pending>();

function startWorker(script: string) {
  const proc = spawn(env.COMMA_ARCHIVE_PYTHON || 'python3', ['-u', script]);
  child = proc;
  const replies = createInterface({ input: proc.stdout });
  proc.stderr.pipe(process.stderr, { end: false });
  const stopped = () => {
    if (child !== proc) return;
    child = undefined;
    replies.close();
    for (const task of pending.values()) {
      clearTimeout(task.timer);
      task.finish(unavailable);
    }
    pending.clear();
  };
  proc.once('error', stopped);
  proc.once('exit', stopped);
  proc.stdin.on('error', () => proc.kill());
  replies.on('line', line => {
    let reply: Reply;
    try {
      reply = JSON.parse(line);
      if (!Number.isInteger(reply.status) || reply.status < 200 || reply.status > 599) throw Error();
    } catch {
      proc.kill();
      return;
    }
    const task = pending.get(reply.id);
    if (task) {
      pending.delete(reply.id);
      clearTimeout(task.timer);
      task.finish(reply);
    }
  });
  return proc;
}

export function initializeArchiveWorker() {
  if (env.COMMA_ARCHIVE_WORKER && !child) startWorker(env.COMMA_ARCHIVE_WORKER);
}

export function stopArchiveWorker() {
  child?.kill();
}

export function workerConfigured() {
  return Boolean(env.COMMA_ARCHIVE_WORKER);
}

export function callArchiveWorker(operation: string, data?: unknown): Promise<Reply> {
  const script = env.COMMA_ARCHIVE_WORKER;
  if (!script || pending.size >= 32) return Promise.resolve(unavailable);
  const proc = child ?? startWorker(script);
  const id = ++nextId;
  return new Promise(resolve => {
    const timer = setTimeout(() => {
      pending.delete(id);
      resolve(unavailable);
    }, 300_000);
    pending.set(id, { finish: resolve, timer });
    proc.stdin.write(JSON.stringify({ id, operation, data }) + '\n');
  });
}
