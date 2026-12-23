/**
 * The observer reads the public API with a session of its own. Its user may end every session
 * of the account, and that must neither stop the observer nor be blamed on the product.
 */
import { createServer, type Server } from "node:http";
import { afterEach, describe, expect, it } from "vitest";
import { connect, ErrorAnswered, ReadFailed, Unreachable } from "../e2e-real/observer/api";

const admin = { username: "admin", password: "synthetic-password" };
const servers: Server[] = [];
afterEach(() => {
  for (const server of servers.splice(0)) {
    server.closeAllConnections();
    server.close();
  }
});

type Entry = { kind: string; state: string };
type Rules = {
  models?: { id: number; collection_id: number | null; files: { id: number }[] }[];
  bytes?: Record<number, string>;
  accepts?: (token: string) => boolean;
  jobs?: Entry[];
  outputs?: Entry[];
  hangs?: (path: string, times: number) => boolean;
  fails?: string;
};

async function service({
  models = [],
  bytes = {},
  accepts = () => true,
  jobs = [],
  outputs = [],
  hangs = () => false,
  fails = "",
}: Rules) {
  const asked: string[] = [];
  let logins = 0;
  const server = createServer((request, response) => {
    const answer = (status: number, body: string) => {
      response.writeHead(status, { "Content-Type": "application/json" });
      response.end(body);
    };
    if (request.url === "/api/v1/auth/login") {
      logins += 1;
      answer(200, `{"access_token":"session-${logins}"}`);
      return;
    }
    const token = request.headers.authorization?.replace("Bearer ", "") ?? "";
    const { pathname } = new URL(request.url ?? "", "http://service");
    asked.push(pathname);
    if (hangs(pathname, asked.filter((one) => one === pathname).length)) return;
    if (pathname === fails) {
      answer(500, "{}");
      return;
    }
    const [, file] = /\/files\/(\d+)\/download$/.exec(pathname) ?? [];
    if (file) {
      answer(200, bytes[Number(file)] ?? "");
      return;
    }
    const one = models.find(({ id }) => pathname === `/api/v1/models/${id}`);
    const entries = pathname.endsWith("/jobs")
      ? jobs
      : pathname.endsWith("/derivatives")
        ? outputs
        : pathname.endsWith("/models")
          ? models
          : (one ?? []);
    if (accepts(token)) answer(200, JSON.stringify(entries));
    else answer(401, "{}");
  });
  servers.push(server);
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
  const address = server.address();
  if (!(address instanceof Object)) throw new Error("The service has no port");
  return { url: `http://127.0.0.1:${address.port}`, logins: () => logins, asked };
}

describe("connect", () => {
  it("signs in once more when its session has ended", async () => {
    const { url, logins } = await service({ accepts: (token) => token === "session-2" });
    const api = await connect(url, admin);
    expect(await api.stored()).toMatchObject({ models: [], collections: [] });
    expect(logins()).toBe(2);
    expect(api.secrets).toEqual([admin.password, "session-1", "session-2"]);
  });
  it("is unreachable when the new session is refused too", async () => {
    const { url } = await service({ accepts: () => false });
    const api = await connect(url, admin);
    await expect(api.stored()).rejects.toBeInstanceOf(Unreachable);
  });
  it("leaves no read behind when a Model is in a collection that is not listed", async () => {
    const { url, asked } = await service({
      models: [{ id: 1, collection_id: 9, files: [{ id: 3 }] }],
    });
    const api = await connect(url, admin);
    await expect(api.stored()).rejects.toThrow("collection 9 is used and not listed");
    expect(asked).not.toContain("/api/v1/files/3/download");
  });
  it("reads the bytes of a file again only when it is not quick", async () => {
    const bytes = { 3: "G28" };
    const file = { id: 3, original_filename: "gear.gcode", tags: [] };
    const model = { id: 1, collection_id: null, trashed_source_files: [], files: [file] };
    const { url, asked } = await service({ models: [model], bytes });
    const api = await connect(url, admin);
    const digestOf = async (quick: boolean) => (await api.stored(quick)).models[0].files[0].sha256;
    const before = await digestOf(true);
    bytes[3] = "G1 X9";
    expect(await digestOf(true)).toBe(before);
    expect(asked.filter((path) => path.endsWith("/download"))).toHaveLength(1);
    const after = await digestOf(false);
    expect(after).not.toBe(before);
    expect(await digestOf(true)).toBe(after);
  });
  describe("when a read is slow", () => {
    const slow = "/api/v1/models/trash";
    const once = (path: string, times: number) => path === slow && times === 1;
    it("asks for that one again", async () => {
      const { url, asked } = await service({ hangs: once });
      const api = await connect(url, admin, 200);
      expect(await api.stored()).toMatchObject({ models: [], trash: [] });
      expect(asked.toSorted()).toEqual([
        "/api/v1/collections",
        "/api/v1/collections/trash",
        "/api/v1/models",
        slow,
        slow,
        "/api/v1/saved-views",
      ]);
    });
    it("is unreachable if it is slow twice", async () => {
      const { url, asked } = await service({ hangs: (path) => path === slow });
      const api = await connect(url, admin, 200);
      await expect(api.stored()).rejects.toBeInstanceOf(Unreachable);
      expect(asked.filter((path) => path === slow).length).toBe(2);
    });
    it("still blames the product for a failure that follows", async () => {
      const { url } = await service({ hangs: once, fails: slow });
      const api = await connect(url, admin, 200);
      await expect(api.stored()).rejects.toThrow(new ErrorAnswered(slow, 500));
    });
    it("does not repeat a failure", async () => {
      const { url, asked } = await service({ fails: slow });
      const api = await connect(url, admin, 200);
      await expect(api.stored()).rejects.toBeInstanceOf(ReadFailed);
      expect(asked.filter((path) => path === slow).length).toBe(1);
    });
  });
  it("waits for the work of its user, never for maintenance", async () => {
    const jobs = [
      { kind: "storage.inventory", state: "running" },
      { kind: "work.housekeeping", state: "queued" },
      { kind: "search.project", state: "queued" },
      { kind: "ingestion.upload", state: "completed" },
    ];
    const { url } = await service({ jobs });
    const api = await connect(url, admin);
    expect(await api.work()).toEqual({ open: ["search.project"], failed: [] });
  });
  it("reports maintenance that failed", async () => {
    const { url } = await service({ jobs: [{ kind: "storage.inventory", state: "failed" }] });
    const api = await connect(url, admin);
    expect(await api.work()).toMatchObject({ failed: [{ kind: "storage.inventory" }] });
  });
  it("asks for the outputs of a file until all are made", async () => {
    const outputs = [{ kind: "thumbnail", state: "running" }];
    const { url, asked } = await service({ outputs });
    const api = await connect(url, admin);
    const details = { name: "gear", description: "", tags: [], collection: null, favorite: false };
    const model = { ...details, id: 1, files: [], gcodes: 0, fileIds: [5] };
    const stored = { models: [model], trash: [], collections: [], trashedCollections: [] };
    expect(await api.derived(stored)).toEqual(["derived thumbnail"]);
    outputs[0].state = "ready";
    expect(await api.derived(stored)).toEqual([]);
    expect(await api.derived(stored)).toEqual([]);
    expect(asked).toEqual(["/api/v1/files/5/derivatives", "/api/v1/files/5/derivatives"]);
  });
});
