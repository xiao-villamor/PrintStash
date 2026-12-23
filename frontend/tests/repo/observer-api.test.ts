/**
 * The observer reads the public API with a session of its own. Its user may end every session
 * of the account, and that must neither stop the observer nor be blamed on the product.
 */
import { createHash } from "node:crypto";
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
  models?: { id: number; collection_id: number; files: { id: number }[] }[];
  accepts?: (token: string) => boolean;
  jobs?: Entry[];
  outputs?: Entry[];
  hangs?: (path: string, times: number) => boolean;
  fails?: string;
  replies?: (path: string, token: string) => string | number | undefined;
};

async function service({
  models = [],
  accepts = () => true,
  jobs = [],
  outputs = [],
  hangs = () => false,
  fails = "",
  replies = () => undefined,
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
    const reply = replies(request.url ?? "", token);
    if (reply !== undefined) {
      if (Number.isInteger(reply)) answer(Number(reply), "{}");
      else answer(200, String(reply));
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
  describe("when a read is slow", () => {
    const slow = "/api/v1/models/trash";
    const once = (path: string, times: number) => path === slow && times === 1;
    it("asks for that one again", async () => {
      const { url, asked } = await service({ hangs: once });
      const api = await connect(url, admin, { patienceMs: 200 });
      expect(await api.stored()).toMatchObject({ models: [], trash: [] });
      expect(asked.toSorted()).toEqual([
        "/api/v1/collections",
        "/api/v1/collections/trash",
        "/api/v1/documents",
        "/api/v1/documents/trash",
        "/api/v1/models",
        slow,
        slow,
        "/api/v1/multipart-models",
        "/api/v1/multipart-models/trash",
        "/api/v1/saved-views",
      ]);
    });
    it("is unreachable if it is slow twice", async () => {
      const { url, asked } = await service({ hangs: (path) => path === slow });
      const api = await connect(url, admin, { patienceMs: 200 });
      await expect(api.stored()).rejects.toBeInstanceOf(Unreachable);
      expect(asked.filter((path) => path === slow).length).toBe(2);
    });
    it("still blames the product for a failure that follows", async () => {
      const { url } = await service({ hangs: once, fails: slow });
      const api = await connect(url, admin, { patienceMs: 200 });
      await expect(api.stored()).rejects.toThrow(new ErrorAnswered(slow, 500));
    });
    it("does not repeat a failure", async () => {
      const { url, asked } = await service({ fails: slow });
      const api = await connect(url, admin, { patienceMs: 200 });
      await expect(api.stored()).rejects.toBeInstanceOf(ReadFailed);
      expect(asked.filter((path) => path === slow).length).toBe(1);
    });
  });
  describe("with documents", () => {
    const paper = { id: 4, collection_id: null, model_id: null, filename: null };
    const image = "bytes of an image";
    const digest = createHash("sha256").update(image).digest("hex");
    const pages = (sent: string) => (path: string) => {
      const at = path.replace("/api/v1/documents", "");
      if (at.startsWith("?limit"))
        return JSON.stringify([
          { ...paper, name: "guide", kind: "markdown" },
          { ...paper, id: 5, name: "sheet", kind: "other" },
        ]);
      if (at === "/4")
        return JSON.stringify({ body: `![x](/api/v1/documents/4/images/${digest}.png)` });
      if (at === "/5/file") return "bytes of a file";
      return at.startsWith("/4/images/") ? sent : undefined;
    };
    it.each([
      { what: "names an image by its bytes", sent: image, content: `![x](image:${digest})` },
      {
        what: "tells that an image is another",
        sent: "",
        content: `![x](other bytes than ${digest})`,
      },
    ])("$what", async ({ sent, content }) => {
      const { url } = await service({ replies: pages(sent) });
      const { documents } = await (await connect(url, admin)).stored();
      expect(documents).toMatchObject([
        { name: "guide", holds: "text", content },
        { name: "sheet", holds: "file" },
      ]);
    });
  });
  describe("with covers", () => {
    const picture = "bytes of a picture";
    const digest = createHash("sha256").update(picture).digest("hex");
    const tools = {
      id: 2,
      path: "tools",
      name: "tools",
      tags: [],
      has_readme: false,
      parent_id: null,
    };
    it.each([
      { chosen: { kind: "image", filename: "a.png" }, cover: digest },
      { chosen: { kind: "models", model_ids: [1] }, cover: "models" },
      { chosen: { kind: "automatic" }, cover: null },
    ])("reads the $chosen.kind cover of a collection", async ({ chosen, cover }) => {
      const { url } = await service({
        replies: (path) => {
          if (path === "/api/v1/collections")
            return JSON.stringify([{ ...tools, has_custom_cover: true }]);
          if (path.endsWith("/2/cover")) return JSON.stringify(chosen);
          return path.endsWith("/2/images/a.png") ? picture : undefined;
        },
      });
      const { collections } = await (await connect(url, admin)).stored();
      expect(collections).toMatchObject([{ path: "tools", cover }]);
    });
    it("reads the bytes of the cover of a Model", async () => {
      const gear = { id: 1, name: "gear", tags: [], collection_id: null, has_custom_cover: true };
      const { url } = await service({
        replies: (path) => {
          if (path.startsWith("/api/v1/models?")) return JSON.stringify([gear]);
          if (path === "/api/v1/models/1")
            return JSON.stringify({ ...gear, files: [], trashed_source_files: [] });
          return path.endsWith("/1/cover/content") ? picture : undefined;
        },
      });
      const { models } = await (await connect(url, admin)).stored();
      expect(models).toMatchObject([{ name: "gear", cover: digest }]);
    });
  });
  describe("with other people", () => {
    const robin = { username: "robin", password: "synthetic", token: "of-robin" };
    const hidden = {
      id: 1,
      name: "anvil",
      tags: [],
      collection_id: null,
      trashed_source_files: [],
    };
    const asked = (theirs: (path: string) => string | number | undefined) =>
      service({
        replies: (path, token) => {
          if (token === robin.token) return theirs(path);
          if (path.startsWith("/api/v1/models?")) return JSON.stringify([hidden]);
          if (path === "/api/v1/models/1") return JSON.stringify({ ...hidden, files: [] });
          return undefined;
        },
      });
    const read = async (theirs: (path: string) => string | number | undefined) => {
      const { url, logins } = await asked(theirs);
      const { people } = await (await connect(url, admin, { people: [robin] })).stored();
      return { person: people?.[0], logins: logins() };
    };

    it("reads what each of them is given in the session they have", async () => {
      const listed = JSON.stringify([
        { id: 1, name: "anvil", effective_role: "view", starred: true },
      ]);
      const { person, logins } = await read((path) =>
        path.startsWith("/api/v1/models?") ? listed : undefined,
      );
      expect(person).toMatchObject({
        name: "robin",
        models: [{ name: "anvil", role: "view" }],
        favorites: [1],
        reached: [],
      });
      expect(logins).toBe(1);
    });
    it.each([
      { answer: 404, reached: [] },
      { answer: 403, reached: [] },
      { answer: "{}", reached: ["Model anvil"] },
    ])(
      "tries what is not listed to them, and $answer gives $reached",
      async ({ answer, reached }) => {
        const { person } = await read((path) => {
          if (path === "/api/v1/models/1") return answer;
          return path.includes("model_id=") ? 404 : undefined;
        });
        expect(person?.reached).toEqual(reached);
      },
    );
    it("reads on when a multipart set is listed to somebody who may not open it", async () => {
      const lamp = { id: 7, name: "lamp", effective_role: null, starred: false };
      const { person } = await read((path) => {
        if (path.startsWith("/api/v1/multipart-models?")) return JSON.stringify([lamp]);
        return path === "/api/v1/multipart-models/7" ? 403 : undefined;
      });
      expect(person?.sets).toEqual([{ id: 7, name: "lamp", role: null, starred: false }]);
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
