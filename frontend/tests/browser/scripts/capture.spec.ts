/*
 * An agent believes what a capture reports. A page that logs an error, answers
 * 500 or cuts a card must not come back clean, and a step that failed must not
 * look like the screen it was going to show.
 */
import { existsSync, readFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { capture, readCapture, type Shot } from "../../../scripts/capture.ts";

const PAGE = `<!doctype html><title>Fixture</title>
<button aria-label="Toggle sidebar" aria-expanded="true"
  onclick="this.setAttribute('aria-expanded', String(this.getAttribute('aria-expanded') !== 'true'))"></button>
<main>
  <label>Search <input></label>
  <button onclick="document.querySelector('p').textContent = 'Opened'">Open</button>
  <button onclick="fetch('/broken')">Break</button>
  <button onclick="document.querySelector('#card').style.marginLeft = '-60px'">Cut</button>
  <a href="/">Import</a>
  <p></p>
  <div style="overflow-x: hidden; width: 200px">
    <div id="card" data-library-key="/models/1" style="width: 120px; height: 40px">Card</div>
  </div>
</main>`;
const LOGIN = `<!doctype html><title>Sign in</title><main>
<form onsubmit="event.preventDefault(); document.cookie = 'in=' + user.value + pass.value; location.href = '/'">
  <label>Username <input id="user"></label>
  <label>Password <input id="pass" role="textbox" type="password"></label>
  <button>Sign in</button>
</form></main>`;

test.describe("capture", () => {
  let server: Server;
  let address = "";

  test.beforeAll(async () => {
    server = createServer((request, response) => {
      const path = request.url ?? "/";
      if (path === "/broken") return void response.writeHead(500).end();
      if (path === "/private" && !request.headers.cookie?.includes("in=ownersecret"))
        return void response.writeHead(302, { location: "/login" }).end();
      response.writeHead(200, { "content-type": "text/html" });
      response.end(path === "/login" ? LOGIN : PAGE);
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const bound = server.address();
    if (bound === null || !(bound instanceof Object)) throw new Error("the fixture has no port");
    address = `http://127.0.0.1:${bound.port}`;
  });

  test.afterAll(() => new Promise((resolve) => server.close(resolve)));

  test("leaves one screenshot per step of a clean page", async () => {
    const out = test.info().outputPath("clean");

    const shots = await capture(
      readCapture([
        `${address}/`,
        "fill:Search=benchy",
        "click:button Open",
        "wait:Opened",
        `--out=${out}`,
      ]),
    );

    expect(shots.map(({ problems }) => problems)).toEqual([[], [], [], []]);
    for (const { file } of shots) expect(existsSync(join(out, file))).toBe(true);
    const written: Shot[] = JSON.parse(readFileSync(join(out, "report.json"), "utf8"));
    expect(written).toEqual(shots);
  });

  test("blames each problem on the step that caused it", async () => {
    const [start, broken, cut] = await capture(
      readCapture([
        `${address}/`,
        "click:button Break",
        "click:button Cut",
        `--out=${test.info().outputPath("broken")}`,
      ]),
    );

    expect(start.problems).toEqual([]);
    expect(broken.problems).toContain("response: GET /broken 500");
    expect(cut.problems).toEqual([
      expect.stringMatching(/^clipped-at-rest: \/models\/1 shows 50%/),
    ]);
  });

  test("stops at a step it cannot do", async () => {
    test.setTimeout(60_000);
    const shots = await capture(
      readCapture([
        `${address}/`,
        "click:button Missing",
        "click:button Open",
        `--out=${test.info().outputPath("missing")}`,
      ]),
    );

    expect(shots.map(({ step }) => step)).toEqual(["start", "click:button Missing"]);
    expect(shots[1].problems).toEqual(['step failed: no visible button named "Missing"']);
  });

  test("names the role a missing target really has", async () => {
    const [, missed] = await capture(
      readCapture([
        `${address}/`,
        "click:button Import",
        `--out=${test.info().outputPath("role")}`,
      ]),
    );

    expect(missed.problems).toEqual([
      'step failed: no visible button named "Import"; the page has: link',
    ]);
  });

  test("signs in without writing the password anywhere", async () => {
    const out = test.info().outputPath("private");
    const before = { ...process.env };
    process.env.PRINTSTASH_USER = "owner";
    process.env.PRINTSTASH_PASSWORD = "secret";
    try {
      const [start] = await capture(readCapture([`${address}/private`, `--out=${out}`]));
      expect(start.problems).toEqual([]);
    } finally {
      process.env = before;
    }
    expect(readFileSync(join(out, "report.json"), "utf8")).not.toContain("secret");
  });
});
