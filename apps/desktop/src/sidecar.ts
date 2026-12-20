import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import type { JobEventsEvent, JobEventsSnapshot, JobsStartResult } from "../../../contracts/ipc.generated.ts";
import { isEvent, isRequest, isResponse } from "../../../contracts/validate.ts";

export const operations = ["app.status", "templates.list"] as const;
type Method = typeof operations[number] | "hello" | "jobs.start" | "jobs.cancel";
export type SetupJob =
  | { kind: "setup.prepare_database"; params: Record<string, never> }
  | { kind: "setup.import_installation"; params: { source: string } }
  | { kind: "setup.import_client"; params: { source: string } };

function request(method: Method, params: unknown) {
  const message = { protocol_version: 1, request_id: randomUUID(), method, params };
  if (!isRequest(message)) throw Error("Invalid request");
  return message;
}

function connect(root: string, onEvent: (event: JobEventsEvent) => void) {
  // This sidecar accepts the narrowly scoped job methods registered by Electron main.
  // Renderer callers never receive a generic IPC channel or a file path parameter.
  const child = spawn("python", ["-B", "-m", "backend.ipc"], {
    cwd: root, windowsHide: true, shell: false, stdio: ["pipe", "pipe", "ignore"],
  });
  const pending = new Map<string, { receive: (value: unknown) => void; fail: () => void }>();
  let closed = false;
  let buffer = Buffer.alloc(0);

  function close() {
    if (closed) return;
    closed = true;
    for (const entry of pending.values()) entry.fail();
    pending.clear();
    child.stdin.end();
    child.kill();
  }
  child.on("error", close).on("exit", close);
  child.stdin.on("error", close);
  child.stdout.on("error", close).on("end", close).on("data", (chunk: Buffer) => {
    buffer = Buffer.concat([buffer, chunk]);
    while (!closed) {
      const end = buffer.indexOf(10);
      if (end < 0) {
        if (buffer.length > 1048577) close();
        return;
      }
      const length = buffer[end - 1] === 13 ? end - 1 : end;
      if (length > 1048576) return close();
      try {
        const reply: unknown = JSON.parse(buffer.subarray(0, length).toString("utf8"));
        buffer = buffer.subarray(end + 1);
        if (reply && typeof reply === "object" && "event" in reply) {
          if (!isEvent(reply)) return close();
          onEvent(reply);
          continue;
        }
        if (!reply || typeof reply !== "object" || !("request_id" in reply) ||
            typeof reply.request_id !== "string") return close();
        const entry = pending.get(reply.request_id);
        if (!entry) return close();
        pending.delete(reply.request_id);
        entry.receive(reply);
      } catch {
        return close();
      }
    }
  });

  function send(message: ReturnType<typeof request>) {
    return new Promise<unknown>((resolve, reject) => {
      if (closed || pending.size >= 16) return reject(Error("Unavailable"));
      const timer = setTimeout(close, 15000);
      const fail = () => { clearTimeout(timer); reject(Error("Unavailable")); };
      pending.set(message.request_id, {
        fail,
        receive(value) {
          clearTimeout(timer);
          if (!isResponse(message.method, value) || !value.ok) return fail();
          resolve(value.result);
        },
      });
      child.stdin.write(JSON.stringify(message) + "\n");
    });
  }
  const ready = send(request("hello", {})).catch(error => { close(); throw error; });
  return { send, ready, close, get closed() { return closed; } };
}

export function sidecar(root: string, onEvent: (event: JobEventsEvent) => void = () => {}) {
  let client: ReturnType<typeof connect> | undefined;
  async function activeClient() {
    if (!client || client.closed) client = connect(root, onEvent);
    const active = client;
    await active.ready;
    return active;
  }
  return {
    async read(method: typeof operations[number], params: unknown) {
      if (!operations.includes(method)) throw Error("Unknown operation");
      const message = request(method, params);
      const active = await activeClient();
      return active.send(message);
    },
    async startJob(job: SetupJob): Promise<JobsStartResult> {
      const active = await activeClient();
      return await active.send(request("jobs.start", job)) as JobsStartResult;
    },
    async cancelJob(jobId: number): Promise<JobEventsSnapshot> {
      const active = await activeClient();
      return await active.send(request("jobs.cancel", { job_id: jobId })) as JobEventsSnapshot;
    },
    close() { client?.close(); },
  };
}
