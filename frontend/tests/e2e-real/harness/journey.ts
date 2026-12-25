import { existsSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { expect, type TestInfo } from "@playwright/test";
import { clean, diagnose, report, type Admin, type Installation } from "./installation.ts";
import { killAll } from "./processes.ts";

const FACETS = `facet normal 0 0 -1
outer loop
vertex 0 0 0
vertex 0 9 0
vertex 9 0 0
endloop
endfacet
facet normal 0 -1 0
outer loop
vertex 0 0 0
vertex 9 0 0
vertex 0 0 9
endloop
endfacet
facet normal -1 0 0
outer loop
vertex 0 0 0
vertex 0 0 9
vertex 0 9 0
endloop
endfacet
facet normal 1 1 1
outer loop
vertex 9 0 0
vertex 0 9 0
vertex 0 0 9
endloop
endfacet
`;

type Body = FormData | Record<string, string | number | boolean>;
type Finished = { state: string; file_id: number };

/** An administrator's session, used as a browser would use the public API. */
export async function session({ api }: Installation, admin: Admin) {
  const login = await fetch(`${api}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(admin),
  });
  expect(login.status).toBe(200);
  const { access_token: token } = await login.json();
  const headers = { Authorization: `Bearer ${token}` };
  const send = async (path: string, body: Body) => {
    const form = body instanceof FormData;
    const response = await fetch(`${api}/api/v1/${path}`, {
      method: "POST",
      headers: form ? headers : { ...headers, "Content-Type": "application/json" },
      body: form ? body : JSON.stringify(body),
    });
    expect(response.ok, `${path}: ${response.status}`).toBe(true);
    return response.json();
  };
  const status = async (path: string) => (await fetch(`${api}/api/v1/${path}`, { headers })).status;
  const tag = async (path: string) =>
    (await fetch(`${api}/api/v1/${path}`, { headers })).headers.get("ETag") ?? "";
  const edit = async (path: string, ifMatch: string) => {
    const response = await fetch(`${api}/api/v1/${path}`, {
      method: "PATCH",
      headers: {
        ...headers,
        "Content-Type": "application/json",
        "If-Match": ifMatch,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      body: JSON.stringify({ description: ifMatch }),
    });
    return response.status;
  };
  const upload = (name: string, endpoint: "model" | "orca"): Promise<{ job_id: string }> => {
    const form = new FormData();
    const [suffix, content] =
      endpoint === "model"
        ? ["stl", `solid ${name}\n${FACETS}endsolid ${name}\n`]
        : ["gcode", `; ${name}\nG28\nG1 Z0.2 F300\n`];
    form.set("file", new Blob([content]), `${name}.${suffix}`);
    form.set("model_name", name);
    return send(`ingest/${endpoint}`, form);
  };
  const finished = async ({ job_id: id }: { job_id: string }) => {
    let job: Finished = { state: "unknown", file_id: 0 };
    await expect(async () => {
      job = await (await fetch(`${api}/api/v1/jobs/${id}`, { headers })).json();
      expect(job.state).toBe("completed");
    }).toPass({ timeout: 60_000 });
    return job;
  };
  return { edit, finished, send, status, tag, upload };
}

/** Leave a trace of every kind that a reset has to remove, with work still running. */
export async function leaveTraces(installation: Installation, admin: Admin) {
  const owner = await session(installation, admin);
  await owner.send("admin/users", { username: "leftover", password: "leftover-password" });
  await owner.finished(await owner.upload("leftover-part", "model"));
  const sliced = await owner.finished(await owner.upload("leftover-slice", "orca"));
  const printer = await owner.send("printers", {
    name: "leftover-printer",
    moonraker_url: installation.emulator,
  });
  await owner.send(`printers/${printer.id}/send`, { file_id: sliced.file_id, start_print: true });
  return { owner, queue: () => owner.upload("leftover-queued", "model") };
}

export type Outcome = Pick<TestInfo, "attach" | "expectedStatus" | "status">;

/**
 * Clean an installation when its test ends. A failed test first keeps the state of the
 * services, their whole logs and the data folder, because `clean` removes them. The
 * services are killed before the copy, so the databases hold what a crash would leave.
 */
export async function finish(home: string, info: Outcome): Promise<void> {
  try {
    if (info.status === info.expectedStatus) return;
    const body = await diagnose(home).then(report, (error: Error) => error.message);
    await info.attach("installation", { body, contentType: "text/plain" });
    const logs = existsSync(home) ? readdirSync(home).filter((name) => name.endsWith(".log")) : [];
    for (const name of logs)
      await info.attach(name, { path: join(home, name), contentType: "text/plain" });
    await killAll(home);
    const data = join(home, "data");
    const stored = existsSync(data) ? readdirSync(data, { recursive: true, encoding: "utf8" }) : [];
    for (const name of stored.filter((entry) => statSync(join(data, entry)).isFile()))
      await info.attach(`data/${name}`, {
        path: join(data, name),
        contentType: "application/octet-stream",
      });
  } finally {
    await clean(home);
  }
}
