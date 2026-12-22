/**
 * The observer reads the public API with a session of its own. Its user may end every session
 * of the account, and that must neither stop the observer nor be blamed on the product.
 */
import { createServer, type Server } from "node:http";
import { afterEach, describe, expect, it } from "vitest";
import { connect, Unreachable } from "../e2e-real/observer/api";

const admin = { username: "admin", password: "synthetic-password" };
const servers: Server[] = [];
afterEach(() => {
  for (const server of servers.splice(0)) server.close();
});

type Rules = { accepts?: (token: string) => boolean; jobs?: { kind: string; state: string }[] };

async function service({ accepts = () => true, jobs = [] }: Rules) {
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
    if (accepts(token)) answer(200, request.url?.includes("/jobs?") ? JSON.stringify(jobs) : "[]");
    else answer(401, "{}");
  });
  servers.push(server);
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
  const address = server.address();
  if (!(address instanceof Object)) throw new Error("The service has no port");
  return { url: `http://127.0.0.1:${address.port}`, logins: () => logins };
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
  it("waits for the work of its user and not for maintenance", async () => {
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
});
