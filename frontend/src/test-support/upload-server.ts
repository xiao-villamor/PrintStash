import type { ArtifactUploadPart, ArtifactUploadStatus } from "@/lib/api/artifact-uploads";

export type UploadStep = "create" | "plan" | "chunk" | "finalize" | "status" | "abort";

interface Outage {
  step: UploadStep;
  at: number;
  lost: "request" | "answer";
  refusals: number;
}

const HOUR = 60 * 60_000;
const UPLOADS = "/api/v1/artifact-uploads";

/** The upload protocol behind a link that can lose a request or only its answer. */
export class UploadServer {
  readonly sessions = new Map<string, ArtifactUploadStatus>();
  readonly models: string[] = [];
  readonly steps: UploadStep[] = [];
  readonly received = new Map<UploadStep, number>();
  sentBytes = 0;
  private keys = new Map<string, string>();
  private outages: Outage[] = [];
  private refusals = 0;
  private answers: { step: UploadStep; response: () => Response }[] = [];

  constructor(
    private readonly chunkSize = 4,
    private readonly lifetimeMs = 24 * HOUR,
  ) {}

  /** Lose the nth request of a step, then refuse the next `refusals` requests of any kind. */
  lose(step: UploadStep, lost: Outage["lost"], { at = 1, refusals = 0 } = {}): this {
    this.outages.push({ step, at, lost, refusals });
    return this;
  }

  restore(): void {
    this.refusals = 0;
  }

  answerOnce(step: UploadStep, status: number, body: string): this {
    this.answers.push({ step, response: () => new Response(body, { status }) });
    return this;
  }

  count(step: UploadStep): number {
    return this.steps.filter((sent) => sent === step).length;
  }

  readonly fetch: typeof fetch = async (input, init) => {
    init?.signal?.throwIfAborted();
    const url = new URL(String(input), "http://printstash.test");
    const step = this.stepOf(init?.method ?? "GET", url.pathname);
    if (step === null) return new Response("{}", { status: 404 });
    this.steps.push(step);
    if (init?.body instanceof Blob) this.sentBytes += init.body.size;
    if (this.refusals > 0) {
      this.refusals = Math.max(0, this.refusals - 1);
      throw new TypeError("Failed to fetch");
    }
    const arrived = (this.received.get(step) ?? 0) + 1;
    this.received.set(step, arrived);
    const outage = this.outages.find((item) => item.step === step && item.at === arrived);
    if (outage?.lost === "request") {
      this.refusals = outage.refusals;
      throw new TypeError("Failed to fetch");
    }
    const scripted = this.answers.findIndex((item) => item.step === step);
    if (scripted !== -1) return this.answers.splice(scripted, 1)[0].response();
    const response = this.handle(step, url, init);
    if (outage) {
      this.refusals = outage.refusals;
      throw new TypeError("Failed to fetch");
    }
    return response;
  };

  private stepOf(method: string, path: string): UploadStep | null {
    if (!path.startsWith(UPLOADS)) return null;
    if (method === "POST" && path === UPLOADS) return "create";
    if (path.endsWith("/plan")) return "plan";
    if (path.includes("/chunks/")) return "chunk";
    if (path.endsWith("/finalize")) return "finalize";
    return method === "DELETE" ? "abort" : "status";
  }

  private handle(step: UploadStep, url: URL, init: RequestInit | undefined): Response {
    if (step === "create") return this.create(init);
    const session = this.sessions.get(url.pathname.slice(UPLOADS.length + 1).split("/")[0]);
    if (!session) return refusal(404, "artifact_upload_not_found");
    if (step === "status") return Response.json(session);
    if (step === "abort") {
      if (session.job_id !== null) return refusal(409, "artifact_upload_state_conflict");
      session.state = "aborted";
      return Response.json(session);
    }
    if (step === "finalize" && session.job_id !== null) return Response.json(session);
    if (Date.parse(session.expires_at) <= Date.now())
      return refusal(410, "artifact_upload_expired");
    if (!["created", "uploading", "ingesting"].includes(session.state))
      return refusal(409, "artifact_upload_state_conflict");
    if (step === "plan")
      return Response.json({
        session_id: session.id,
        mode: "api_chunks",
        chunk_size: this.chunkSize,
        max_parallel: 1,
        upload_path: `${UPLOADS}/${session.id}/chunks/{index}`,
        uploaded_parts: session.parts,
        expires_at: session.expires_at,
      });
    if (step === "chunk") return this.record(session, url);
    return this.finalize(session);
  }

  private create(init: RequestInit | undefined): Response {
    const request: { filename: string; media_type: string; size_bytes: number; purpose: string } =
      JSON.parse(String(init?.body));
    const key = new Headers(init?.headers).get("Idempotency-Key") ?? "";
    const known = this.sessions.get(this.keys.get(key) ?? "");
    if (known && known.state !== "completed" && known.state !== "aborted")
      return Response.json(known, { status: 201 });
    const created = new Date().toISOString();
    const session: ArtifactUploadStatus = {
      ...request,
      id: `upload-${this.sessions.size + 1}`,
      target_role: "new_model",
      target_id: null,
      state: "created",
      mode: "api_chunks",
      received_bytes: 0,
      verified_size: null,
      verified_sha256: null,
      job_id: null,
      retryable: false,
      error_code: null,
      created_at: created,
      updated_at: created,
      expires_at: new Date(Date.now() + this.lifetimeMs).toISOString(),
      parts: [],
    };
    this.sessions.set(session.id, session);
    this.keys.set(key, session.id);
    return Response.json(session, { status: 201 });
  }

  private record(session: ArtifactUploadStatus, url: URL): Response {
    const part: ArtifactUploadPart = {
      index: Number(url.pathname.split("/").at(-1)),
      offset: Number(url.searchParams.get("offset")),
      size_bytes: Number(url.searchParams.get("length")),
      sha256: url.searchParams.get("sha256") ?? "",
    };
    if (!session.parts.some((known) => known.index === part.index)) session.parts.push(part);
    session.state = "uploading";
    session.received_bytes = session.parts.reduce((total, item) => total + item.size_bytes, 0);
    return Response.json({ session, part });
  }

  private finalize(session: ArtifactUploadStatus): Response {
    if (session.received_bytes !== session.size_bytes)
      return refusal(422, "artifact_upload_incomplete");
    this.models.push(session.filename);
    session.state = "ingesting";
    session.job_id = `job-${session.id}`;
    return Response.json(session);
  }
}

const refusal = (status: number, detail: string): Response => Response.json({ detail }, { status });
