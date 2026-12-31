import { expect } from "@playwright/test";
import type { ModelRead, PrinterRead, PrintJobRead } from "@/types";
import { printerCommands, type Admin, type Installation } from "../harness/installation";
import { gcodeFor } from "../util";

export type Member = Admin & { id: number };
export type Place = { id: number; path: string };
type Write = { action: string; resource: string; resourceId: number | null };
type AuditRow = { action: string; resource_type: string; resource_id: number | null };
type Body = FormData | Record<string, string>;

const PASSWORD = "journey-password";
const AUDIT_PAGE = 500;

/**
 * The administrator, on the public API and never in the browser under test.
 *
 * It arranges accounts and grants, changes things behind the browser's back, and is the
 * judge of what was stored and by whom.
 */
export class Administrator {
  readonly #installation: Installation;
  readonly #token: string;
  #sequence = 0;

  private constructor(installation: Installation, token: string) {
    this.#installation = installation;
    this.#token = token;
  }

  static async of(installation: Installation): Promise<Administrator> {
    const login = await fetch(`${installation.api}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(installation.admin),
    });
    expect(login.status).toBe(200);
    return new Administrator(installation, (await login.json()).access_token);
  }

  async #call<T>(method: string, path: string, body?: Body, headers = {}): Promise<T> {
    const form = body instanceof FormData;
    const response = await fetch(`${this.#installation.api}/api/v1/${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${this.#token}`,
        ...(body && !form && { "Content-Type": "application/json" }),
        ...headers,
      },
      body: form ? body : body && JSON.stringify(body),
    });
    const text = await response.text();
    expect(response.ok, `${method} ${path}: ${response.status} ${text}`).toBe(true);
    return JSON.parse(text || "null");
  }

  name(kind: string): string {
    this.#sequence += 1;
    return `${kind}-${this.#sequence}`;
  }

  address(): string {
    this.#sequence += 1;
    return `10.0.${this.#sequence >> 8}.${this.#sequence & 255}`;
  }

  async member(kind: string): Promise<Member> {
    const username = this.name(kind);
    const { id } = await this.#call<{ id: number }>("POST", "admin/users", {
      username,
      password: PASSWORD,
    });
    return { id, username, password: PASSWORD };
  }

  async endSessions({ id, password }: Member): Promise<void> {
    await this.#call("POST", `admin/users/${id}/password`, { password });
  }

  async collection(kind: string): Promise<Place> {
    const { id, path } = await this.#call<Place>("POST", "collections", { name: this.name(kind) });
    return { id, path };
  }

  async collectionNames(): Promise<string[]> {
    const collections = await this.#call<{ name: string }[]>("GET", "collections");
    return collections.map(({ name }) => name);
  }

  async allowCollection(
    { id }: Place,
    member: Member,
    role: "view" | "edit" | "admin",
  ): Promise<void> {
    await this.#call("PUT", `collections/${id}/permissions/${member.id}`, { role });
  }

  async denyCollection({ id }: Place, member: Member): Promise<void> {
    await this.#call("DELETE", `collections/${id}/permissions/${member.id}`);
  }

  async model(collection: Place, kind = "part"): Promise<ModelRead> {
    const name = this.name(kind);
    const form = new FormData();
    form.set("file", new Blob([gcodeFor(name)]), `${name}.gcode`);
    form.set("model_name", name);
    form.set("collection", collection.path);
    const { job_id } = await this.#call<{ job_id: string }>("POST", "ingest/orca", form);
    let modelId = 0;
    await expect(async () => {
      const job = await this.#call<{ state: string; model_id: number }>("GET", `jobs/${job_id}`);
      expect(job.state).toBe("completed");
      modelId = job.model_id;
    }).toPass({ timeout: 30_000 });
    return this.readModel(modelId);
  }

  readModel(id: number): Promise<ModelRead> {
    return this.#call("GET", `models/${id}`);
  }

  async modelNames(): Promise<string[]> {
    const models = await this.#call<ModelRead[]>("GET", "models?limit=200");
    return models.map(({ name }) => name);
  }

  async renameModel(id: number, name: string): Promise<void> {
    const { edit_epoch, edit_version } = await this.readModel(id);
    await this.#call(
      "PATCH",
      `models/${id}`,
      { name },
      {
        "If-Match": `"model-${id}-e${edit_epoch}-v${edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
    );
  }

  async printer(): Promise<PrinterRead> {
    return this.#call("POST", "printers", {
      name: this.name("printer"),
      provider: "moonraker",
      moonraker_url: this.#installation.emulator,
    });
  }

  async allowPrinter({ id }: PrinterRead, member: Member, role: "view" | "print" | "control") {
    await this.#call("PUT", `printers/${id}/permissions/${member.id}`, { role });
  }

  async denyPrinter({ id }: PrinterRead, member: Member): Promise<void> {
    await this.#call("DELETE", `printers/${id}/permissions/${member.id}`);
  }

  async queuedBy({ id }: Member): Promise<PrintJobRead[]> {
    const jobs = await this.#call<PrintJobRead[]>("GET", "fleet/queue?limit=200");
    return jobs.filter(({ requested_by }) => requested_by === id);
  }

  async writesBy({ id }: Member): Promise<Write[]> {
    const rows: (AuditRow & { actor_id: number | null })[] = [];
    for (let page = 1; rows.length === (page - 1) * AUDIT_PAGE; page += 1)
      rows.push(
        ...(await this.#call<typeof rows>(
          "GET",
          `admin/audit?limit=${AUDIT_PAGE}&offset=${rows.length}`,
        )),
      );
    return rows
      .filter(({ actor_id }) => actor_id === id)
      .map((row) => ({
        action: row.action,
        resource: row.resource_type,
        resourceId: row.resource_id,
      }))
      .reverse();
  }

  async heat(degrees: number): Promise<void> {
    const script = encodeURIComponent(`M104 S${degrees}`);
    const { emulator } = this.#installation;
    const heated = await fetch(`${emulator}/printer/gcode/script?script=${script}`, {
      method: "POST",
    });
    expect(heated.status).toBe(200);
  }

  printerCommands(): string[] {
    return printerCommands(this.#installation.home);
  }
}
