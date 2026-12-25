/**
 * The observer reads the public API with a session of its own. Its user may end every session
 * of the account, and that must neither stop the observer nor be blamed on the product.
 */
import { createHash } from "node:crypto";
import { createServer, type Server } from "node:http";
import { afterEach, describe, expect, it } from "vitest";
import { connect } from "../e2e-real/observer/api";
import { ErrorAnswered, ReadFailed, Unreachable } from "../e2e-real/observer/session";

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
  replies?: (path: string, token: string) => string | number | undefined;
};

async function service({
  models = [],
  bytes = {},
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
  it("raises when a list is something else", async () => {
    const { url } = await service({
      replies: (path) => (path.startsWith("/api/v1/documents?") ? `{"items":[]}` : undefined),
    });
    const api = await connect(url, admin);
    await expect(api.stored()).rejects.toThrow(new ReadFailed("documents answered no list"));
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
    it("notes a multipart set that is listed to somebody who may not open it", async () => {
      const lamp = { id: 7, name: "lamp", effective_role: "view", starred: false };
      const { person } = await read((path) => {
        if (path.startsWith("/api/v1/multipart-models?")) return JSON.stringify([lamp]);
        return /models\/[17]$|model_id/.test(path) ? 403 : undefined;
      });
      expect(person).toMatchObject({ sets: [{ id: 7, name: "lamp" }], closedSets: [7] });
    });
    it("reads their Trash of every kind", async () => {
      const entry = JSON.stringify([{ id: 9, name: "old" }]);
      const { person } = await read((path) => {
        if (path.includes("/trash")) return entry;
        return /models\/1$|model_id/.test(path) ? 404 : undefined;
      });
      const old = [{ id: 9, name: "old" }];
      expect(person).toMatchObject({ trash: old, documentTrash: old, setTrash: old });
    });
    it.each([500, 410, 429])("never takes an answer %i for a closed door", async (status) => {
      const failing = read((path) => {
        if (path === "/api/v1/models/1") return status;
        return path.includes("model_id=") ? 404 : undefined;
      });
      await expect(failing).rejects.toBeInstanceOf(status === 429 ? Unreachable : ErrorAnswered);
    });
    it("raises when a permission has a role that nobody knows", async () => {
      const place = { id: 2, name: "tools", path: "tools", tags: [], parent_id: null };
      const { url } = await service({
        replies: (path) => {
          if (path === "/api/v1/collections") return JSON.stringify([place]);
          return path.endsWith("/permissions")
            ? JSON.stringify([{ username: "robin", role: "owner", include_descendants: true }])
            : undefined;
        },
      });
      const api = await connect(url, admin, { people: [robin] });
      await expect(api.stored()).rejects.toThrow(new ReadFailed("owner is no role"));
    });
    it("raises when a Model is listed with a role that nobody knows", async () => {
      const listed = JSON.stringify([{ id: 1, name: "anvil", effective_role: "owner" }]);
      const reading = read((path) => (path.startsWith("/api/v1/models?") ? listed : undefined));
      await expect(reading).rejects.toThrow(new ReadFailed("owner is no role"));
    });

    describe("asks for what is hidden from them:", () => {
      const tools = {
        id: 2,
        name: "tools",
        path: "tools",
        tags: [],
        parent_id: null,
        has_custom_cover: true,
      };
      const anvil = {
        ...hidden,
        has_custom_cover: true,
        files: [
          { id: 11, original_filename: "a.stl", file_type: "stl", tags: [] },
          { id: 12, original_filename: "b.stl", file_type: "stl", tags: [] },
        ],
      };
      const paper = { collection_id: null, model_id: null, filename: null };
      const lamp = {
        id: 7,
        name: "lamp",
        collection_id: null,
        tags: [],
        parts: [],
        cover_image_uploaded: true,
      };
      const whole = (path: string): string | undefined => {
        const lists: [string, object[]][] = [
          ["models/trash", [{ id: 3, name: "wedge", collection: null }]],
          ["multipart-models/trash", [{ id: 8, name: "old lamp", collection: null }]],
          ["documents/trash", [{ ...paper, id: 6, name: "note", kind: "markdown" }]],
          ["documents?model_id=1", [{ ...paper, id: 4, name: "manual", kind: "pdf", model_id: 1 }]],
          ["documents?limit", [{ ...paper, id: 5, name: "sheet", kind: "pdf" }]],
          ["models?", [anvil]],
          ["multipart-models?", [lamp]],
          ["collections/2/permissions", []],
        ];
        const at = path.replace("/api/v1/", "");
        if (at === "collections") return JSON.stringify([tools]);
        if (at === "models/1") return JSON.stringify(anvil);
        if (at === "multipart-models/7") return JSON.stringify(lamp);
        if (at === "collections/2/cover") return `{"kind":"image","filename":"a.png"}`;
        const [, list] = lists.find(([start]) => at.startsWith(start)) ?? [];
        return list ? JSON.stringify(list) : undefined;
      };
      const isList = /(?:\?limit=.*|\/trash.*|\/collections|\/saved-views)$/;
      it.each([
        { path: "models/1", what: "Model anvil" },
        { path: "documents?model_id=1", what: "documents of anvil" },
        { path: "collections/2/readme", what: "collection tools" },
        { path: "documents/5", what: "document sheet" },
        { path: "multipart-models/7", what: "multipart set lamp" },
        { path: "models/1/cover/content", what: "cover of anvil" },
        { path: "files/11/download", what: "file 1 of anvil" },
        { path: "files/12/download", what: "file 2 of anvil" },
        { path: "documents/4", what: "document manual of anvil" },
        { path: "documents/4/file", what: "file of document manual of anvil" },
        { path: "documents/5/file", what: "file of document sheet" },
        { path: "collections/2/images/a.png", what: "cover of collection tools" },
        { path: "multipart-models/7/cover/content", what: "cover of multipart set lamp" },
        { path: "models/3", what: "deleted Model wedge" },
        { path: "documents/6", what: "deleted document note" },
        { path: "multipart-models/8", what: "deleted multipart set old lamp" },
      ])("$what", async ({ path: door, what }) => {
        const { url } = await service({
          replies: (path, token) => {
            if (token !== robin.token) return whole(path);
            if (isList.test(path)) return "[]";
            return path === `/api/v1/${door}` ? "{}" : 404;
          },
        });
        const { people } = await (await connect(url, admin, { people: [robin] })).stored();
        expect(people?.[0].reached).toEqual([what]);
      });
    });
    it.each([
      {
        name: "anvil",
        what: "gives the name of a hidden Model",
        reached: ["Model anvil in multipart set lamp"],
      },
      { name: null, what: "only has a part that is called like one", reached: [] },
    ])("tells whether a multipart set $what", async ({ name, reached }) => {
      const parts = [{ name: "anvil", quantity: 1, models: [{ id: 1, name }] }];
      const lamp = { id: 7, name: "lamp", effective_role: "view", starred: false, parts };
      const { person } = await read((path) => {
        if (path.startsWith("/api/v1/multipart-models?")) return JSON.stringify([lamp]);
        if (path === "/api/v1/multipart-models/7") return JSON.stringify(lamp);
        return /models\/1$|model_id/.test(path) ? 404 : undefined;
      });
      expect(person?.reached).toEqual(reached);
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
