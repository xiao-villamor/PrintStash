import { expectOk, requestApi } from "@/lib/api/request";
import { ApiError } from "@/lib/errors";
import { preparePlate, readConfigs, type BrowserPlate } from "./input";
import { readReceipt, type BrowserResult, type SliceReply } from "./receipt";
export type { BrowserResult } from "./receipt";

interface BrowserRequest extends BrowserPlate {
  signal: AbortSignal;
  progress: (percent: number) => void;
}

interface Hello {
  protocol: { major: number; minor: number };
  engine: { version: string; orca: { version: string } };
  variants: string[];
  capabilities: string[];
}

interface Params {
  hello: { protocol: { major: 2; minMinor: 4 }; client: { name: string; version: string } };
  load: { variant: "st" };
  slice: {
    configs: Awaited<ReturnType<typeof readConfigs>>;
    objects: ReturnType<typeof preparePlate>["objects"];
    output: { toolpaths: false };
  };
}

interface Exchange {
  hello: Hello;
  load: { variant: string };
  slice: SliceReply;
}

type ResponseMessage<T> = {
  v: number;
  id: number;
} & (
  | { kind: "result"; result: T }
  | { kind: "error"; error: { code: number; message?: string } }
  | { kind: "progress"; progress: { percent: number } }
  | { kind: "state"; state: { state: string } }
  | { kind: "warning" }
);

const root = "/api/v1/slicing/browser/runtime/";
const unavailable = () => new ApiError(503, "slicing_unavailable", "");
let active = false;

function refusal(code: number, message?: string) {
  if (
    code === -100 &&
    message ===
      "Invalid spacing supplied to Flow::with_spacing(), check your layer height and extrusion width."
  )
    return new ApiError(422, "slicing_browser_spacing", "");
  if ([-5, -17, -18].includes(code)) return new ApiError(422, "slicing_incompatible", "");
  if ([-50, -51, -52, -63, -64, -101, -102].includes(code))
    return new ApiError(422, "slicing_invalid_plate", "");
  if ([4, 6, 7].includes(code)) return unavailable();
  return new ApiError(502, "slicing_failed", "");
}

function conversation(worker: Worker, signal: AbortSignal, progress: BrowserRequest["progress"]) {
  let sequence = 0;
  let reported = 0;
  return function ask<K extends keyof Exchange>(
    op: K,
    params: Params[K],
    transfer: Transferable[] = [],
  ) {
    signal.throwIfAborted();
    const id = ++sequence;
    const reply = Promise.withResolvers<Exchange[K]>();
    const stop = () => reply.reject(signal.reason);
    signal.addEventListener("abort", stop, { once: true });
    worker.onerror = worker.onmessageerror = () => reply.reject(unavailable());
    worker.onmessage = ({ data }: MessageEvent<ResponseMessage<Exchange[K]>>) => {
      if (data?.v !== 2) {
        reply.reject(unavailable());
        return;
      }
      if (data.kind === "state" && data.state?.state === "fatal") {
        reply.reject(unavailable());
        return;
      }
      if (data.id !== id) return;
      if (data.kind === "error") reply.reject(refusal(data.error?.code, data.error?.message));
      else if (data.kind === "result") reply.resolve(data.result);
      else if (data.kind === "progress" && op === "slice") {
        const percent = data.progress?.percent;
        if (Number.isFinite(percent) && percent > reported && percent < 100) {
          reported = percent;
          progress(percent);
        }
      }
    };
    try {
      worker.postMessage({ id, op, params, v: 2 }, transfer);
    } catch {
      reply.reject(unavailable());
    }
    return reply.promise.finally(() => {
      signal.removeEventListener("abort", stop);
      worker.onmessage = worker.onmessageerror = worker.onerror = null;
    });
  };
}

async function runWorker(
  objects: ReturnType<typeof preparePlate>["objects"],
  configs: Awaited<ReturnType<typeof readConfigs>>,
  signal: AbortSignal,
  progress: BrowserRequest["progress"],
) {
  signal.throwIfAborted();
  const worker = new Worker("/api/v1/slicing/browser/runtime/host.0f3228fe296b95e5.js", {
    type: "module",
    credentials: "same-origin",
  });
  try {
    const ask = conversation(worker, signal, progress);
    const hello = await ask("hello", {
      protocol: { major: 2, minMinor: 4 },
      client: { name: "PrintStash", version: "1" },
    });
    if (
      hello.protocol.major !== 2 ||
      hello.protocol.minor !== 4 ||
      hello.engine.version !== "0.6.0-m1.9" ||
      hello.engine.orca.version !== "2.5.0-dev" ||
      !Array.isArray(hello.variants) ||
      !hello.variants.includes("st") ||
      !Array.isArray(hello.capabilities) ||
      !hello.capabilities.includes("slice") ||
      !hello.capabilities.includes("load")
    )
      throw unavailable();
    const loaded = await ask("load", { variant: "st" });
    if (loaded.variant !== "st") throw unavailable();
    return await ask(
      "slice",
      { configs, objects, output: { toolpaths: false } },
      objects.map((item) => item.mesh.positions.buffer),
    );
  } finally {
    worker.terminate();
  }
}

export async function sliceInBrowser(input: BrowserRequest): Promise<BrowserResult> {
  input.signal.throwIfAborted();
  if (active) throw new ApiError(409, "slicing_busy", "");
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(new ApiError(504, "slicing_timeout", "")), 120000);
  const signal = AbortSignal.any([input.signal, timeout.signal]);
  active = true;
  try {
    const { file, objects, patch } = preparePlate(input);
    input.progress(0);
    return await requestApi(
      root + file,
      { signal, cache: "no-store", redirect: "error" },
      async (response, session) => {
        await expectOk(response, session);
        const configs = await readConfigs(response, input.profile, patch);
        const output = await runWorker(objects, configs, session.signal, input.progress);
        session.assertCurrent();
        const result = await readReceipt(
          output,
          input.profile,
          patch,
          objects.map((obj) => obj.name),
        );
        session.assertCurrent();
        input.progress(100);
        return result;
      },
    );
  } catch (error) {
    signal.throwIfAborted();
    if (error instanceof ApiError || (error instanceof DOMException && error.name === "AbortError"))
      throw error;
    throw unavailable();
  } finally {
    clearTimeout(timer);
    active = false;
  }
}
