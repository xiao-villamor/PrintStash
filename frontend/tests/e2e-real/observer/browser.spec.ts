/** Browser failures must be recorded, and nothing recorded may contain a credential. */
import { test as base, expect, type Page } from "@playwright/test";
import { watchBrowser } from "./browser";
import { compareProblems } from "./judge";

const ORIGIN = "http://page.test";
const SECRET = "a known password";
const OLD_MS = 300;
type Watch = Awaited<ReturnType<typeof watchBrowser>>;

const test = base.extend<{ watch: Watch }>({
  watch: async ({ context, page }, provide) => {
    await context.route(`${ORIGIN}/**`, (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/")
        return route.fulfill({ contentType: "text/html", body: "<main></main>" });
      if (pathname === "/reset") return route.abort("connectionreset");
      if (pathname.startsWith("/hang")) return undefined;
      return route.fulfill({ status: Number(pathname.split("/")[1]), body: "{}" });
    });
    const watch = await watchBrowser(context, [SECRET], { oldMs: OLD_MS });
    await page.goto(ORIGIN);
    await provide(watch);
    watch.close();
  },
});

const request = (page: Page, path: string) =>
  page.evaluate(
    (url) =>
      fetch(url).then(
        ({ status }) => status,
        () => 0,
      ),
    path,
  );
const alert = (page: Page, text: string) =>
  page.evaluate((message) => {
    const element = document.createElement("div");
    element.setAttribute("role", "alert");
    element.textContent = message;
    document.body.append(element);
  }, text);
const screen = { address: "/", facts: [], absent: [], alerts: [], deep: false };
const calm = { gone: new Map<string, string>(), troubled: false };
const kinds = (watch: Watch) => {
  const { problems, notices } = watch.evidence();
  return compareProblems(problems, notices, screen, calm).map(({ kind }) => kind);
};

test.describe("browser evidence", () => {
  test("is empty for a page that works", async ({ page, watch }) => {
    expect(await request(page, "/200")).toBe(200);
    await page.evaluate(() => console.warn("only a warning"));
    await expect.poll(() => watch.flying(page)).toBe(0);
    expect(watch.evidence()).toEqual({ problems: [], notices: [] });
  });

  test("names an uncaught error, a rejection too", async ({ page, watch }) => {
    await page.evaluate(() => {
      setTimeout(() => {
        throw new Error("render failed");
      });
      void Promise.reject(new Error("load failed"));
    });
    await expect.poll(() => kinds(watch)).toEqual(["page-error", "page-error"]);
  });

  test("names a console error", async ({ page, watch }) => {
    await page.evaluate(() => console.error("duplicate key"));
    await expect.poll(() => kinds(watch)).toEqual(["console-error"]);
  });

  test("names a request that is not answered for long", async ({ page, watch }) => {
    void request(page, "/hang?token=1").catch(() => 0);
    await expect.poll(() => watch.flying(page)).toBe(1);
    expect(watch.unended(page, watch.started())).toBeNull();
    await expect.poll(() => watch.unended(page, 0)?.found).toBe("GET /hang is not answered");
    expect(watch.unended(page, 0)).toEqual(watch.unended(page, 0));
  });

  test("tells a request from the next one to the same address", async ({ page, watch }) => {
    const hanging = async () => {
      await page.goto(ORIGIN);
      void request(page, "/hang").catch(() => 0);
      await expect.poll(() => watch.unended(page, 0)?.found).toBe("GET /hang is not answered");
      return watch.unended(page, 0);
    };
    const one = await hanging();
    const other = await hanging();
    expect(one).not.toEqual(other);
  });

  test("names nothing for a file that is still being sent", async ({ page, watch }) => {
    const chunk = "/hang/api/v1/artifact-uploads/7bec933b087248fcb884f94dca59d2db/chunks/0";
    void page.evaluate((url) => fetch(url, { method: "PUT", body: "bytes" }), chunk).catch(() => 0);
    await expect.poll(() => watch.flying(page)).toBe(1);
    await page.waitForTimeout(OLD_MS * 2);
    expect(watch.unended(page, 0)).toBeNull();
  });

  for (const { what, paths, found } of [
    { what: "a request", paths: ["/200?time="], found: "GET /200" },
    {
      what: "requests in turn",
      paths: ["/200?time=", "/201?time="],
      found: "GET /200, GET /201",
    },
    {
      what: "a request that is named anew each time",
      paths: ["/200/jobs/7bec933b-0872-48fc-b884-f94dca59d2"],
      found: "GET /200/jobs/[hidden]",
    },
  ])
    test(`names ${what} that the page goes on making`, async ({ page, watch }) => {
      const since = watch.started();
      await page.evaluate(async (all) => {
        void fetch("/hang");
        for (let time = 10; time < 140; time += 1)
          await fetch(`${all[time % all.length]}${(time % 90) + 10}`);
      }, paths);
      const unended = { found: `${found} is asked for again and again`, request: null };
      expect(watch.unended(page, since)).toEqual(unended);
      const { found: waits } = watch.unended(page, watch.started()) ?? {};
      expect(waits).toBe("GET /hang is not answered");
    });

  test("names nothing for a page that asks as often as a timer may", async ({ page, watch }) => {
    const since = watch.started();
    await page.evaluate(async () => {
      for (let time = 0; time < 40; time += 1) await fetch("/200");
    });
    await expect.poll(() => watch.flying(page)).toBe(0);
    expect(watch.unended(page, since)).toBeNull();
  });

  for (const path of ["/500", "/404", "/reset"])
    test(`names a request to ${path} that the user was not told about`, async ({ page, watch }) => {
      await request(page, path);
      await expect.poll(() => kinds(watch)).toEqual(["request-unhandled"]);
      await alert(page, "Could not load");
      await expect.poll(() => kinds(watch)).toEqual([]);
    });

  test("accepts a failed request that succeeds when repeated", async ({ context, page, watch }) => {
    await request(page, "/503");
    await expect.poll(() => kinds(watch)).toEqual(["request-unhandled"]);
    await context.route(`${ORIGIN}/503`, (route) => route.fulfill({ body: "{}" }));
    await request(page, "/503");
    await expect.poll(() => kinds(watch)).toEqual([]);
  });

  test.describe("thumbnails read while access changed", () => {
    const list = "/api/v1/models/browse";
    const thumbnails = `${list}/thumbnails?model_id=1`;
    test.beforeEach(async ({ context, watch }) => {
      expect(watch.evidence().problems).toEqual([]);
      await context.route(`${ORIGIN}${list}**`, (route) => route.fulfill({ body: "{}" }));
      await context.route(`${ORIGIN}${thumbnails}`, (route) =>
        route.fulfill({ status: 409, json: { detail: "browse_refresh_required" } }),
      );
    });

    test("are accepted once the page reads the list again", async ({ page, watch }) => {
      await request(page, list);
      await request(page, thumbnails);
      await expect.poll(() => kinds(watch)).toEqual(["request-unhandled"]);
      await request(page, `${list}?sort=date-desc`);
      await expect.poll(() => kinds(watch)).toEqual([]);
    });
    test("are not accepted because another tab reads it", async ({ context, page, watch }) => {
      await request(page, thumbnails);
      const other = await context.newPage();
      await other.goto(ORIGIN);
      await request(other, list);
      await expect.poll(() => watch.flying(other)).toBe(0);
      expect(kinds(watch)).toEqual(["request-unhandled"]);
    });
    test("are not accepted because an earlier read of it ends", async ({
      context,
      page,
      watch,
    }) => {
      const answer = Promise.withResolvers<void>();
      await context.route(`${ORIGIN}${list}?early`, async (route) => {
        await answer.promise;
        await route.fulfill({ body: "{}" });
      });
      await page.evaluate((url) => void fetch(url), `${list}?early`);
      await request(page, thumbnails);
      await expect.poll(() => kinds(watch)).toEqual(["request-unhandled"]);
      answer.resolve();
      await expect.poll(() => watch.flying(page)).toBe(0);
      expect(kinds(watch)).toEqual(["request-unhandled"]);
    });
    test("ask nothing of a page that has left the Library", async ({ page, watch }) => {
      await request(page, thumbnails);
      await expect.poll(() => kinds(watch)).toEqual(["request-unhandled"]);
      await page.evaluate(() => history.pushState(null, "", "/models/1"));
      await expect.poll(() => kinds(watch)).toEqual([]);
    });
    test("are not accepted for another reason", async ({ context, page, watch }) => {
      await context.route(`${ORIGIN}${thumbnails}`, (route) =>
        route.fulfill({ status: 409, json: { detail: "Somebody else changed 3 of these" } }),
      );
      await request(page, thumbnails);
      await request(page, list);
      await expect.poll(() => watch.evidence().problems).toMatchObject([{ code: null }]);
      expect(kinds(watch)).toEqual(["request-unhandled"]);
    });
  });

  test("names the collection that a look-up asked for", async ({ context, page, watch }) => {
    const lookup = "/api/v1/collections/lookup";
    await context.route(`${ORIGIN}${lookup}**`, (route) =>
      route.fulfill({ status: 404, body: "{}" }),
    );
    await request(page, `${lookup}?path=tools%2Fsmall`);
    await request(page, `${lookup}?id=3`);
    await request(page, "/404?id=3");
    await request(page, `${lookup}?path=${encodeURIComponent(SECRET)}`);
    await expect
      .poll(() => watch.evidence().problems)
      .toMatchObject([
        { lookup: "?c=tools/small", address: `${lookup}?path=[hidden]` },
        { lookup: "collections/3" },
        { lookup: null },
        { lookup: null, address: `${lookup}?path=[hidden]` },
      ]);
  });

  test("names the collection whose children were asked for", async ({ context, page, watch }) => {
    const children = "/api/v1/collections/children";
    await context.route(`${ORIGIN}/api/v1/**`, (route) =>
      route.fulfill({ status: 404, body: "{}" }),
    );
    await request(page, `${children}?limit=50&parent_id=3`);
    await request(page, `${children}?limit=50`);
    await request(page, "/api/v1/models?parent_id=3");
    await expect
      .poll(() => watch.evidence().problems)
      .toMatchObject([
        { lookup: "collections/3", address: `${children}?limit=[hidden]&parent_id=[hidden]` },
        { lookup: null },
        { lookup: null },
      ]);
  });

  test("ignores a request that the page cancelled", async ({ context, page, watch }) => {
    await context.route(`${ORIGIN}/slow`, () => undefined);
    await page.evaluate(() => {
      const stop = new AbortController();
      const cancelled = fetch("/slow", { signal: stop.signal }).catch(() => undefined);
      stop.abort();
      return cancelled;
    });
    await expect.poll(() => watch.flying(page)).toBe(0);
    expect(watch.evidence().problems).toEqual([]);
  });

  test("counts a request until it is answered", async ({ context, page, watch }) => {
    const answer = Promise.withResolvers<void>();
    await context.route(`${ORIGIN}/slow`, async (route) => {
      await answer.promise;
      await route.fulfill({ body: "{}" });
    });
    await page.evaluate(() => {
      void fetch("/slow");
    });
    await expect.poll(() => watch.flying(page)).toBe(1);
    answer.resolve();
    await expect.poll(() => watch.flying(page)).toBe(0);
  });

  for (const { type, notices } of [
    { type: "error", notices: ["Name already in use"] },
    { type: "warning", notices: ["Name already in use"] },
    { type: "success", notices: [] },
  ])
    test(`records ${notices.length} notices of a ${type} toast that has already gone`, async ({
      page,
      watch,
    }) => {
      await page.evaluate((kind) => {
        const toast = document.createElement("li");
        toast.dataset.sonnerToast = "";
        toast.dataset.type = kind;
        toast.textContent = "Name already in use";
        document.body.append(toast);
        setTimeout(() => toast.remove(), 50);
      }, type);
      await expect(page.getByText("Name already in use")).toHaveCount(0);
      await alert(page, "The last one");
      await expect.poll(() => watch.evidence().notices).toEqual([...notices, "The last one"]);
    });

  test("records a notice of a tab that the page opened", async ({ context, page, watch }) => {
    const opening = context.waitForEvent("page");
    await page.evaluate(() => void window.open(location.href));
    const tab = await opening;
    await tab.waitForLoadState();
    await alert(tab, "That name is taken");
    await expect.poll(() => watch.evidence().notices).toEqual(["That name is taken"]);
  });

  test("keeps no credential", async ({ context, page, watch }) => {
    const cookie = "cookie-value-123";
    await context.addCookies([{ name: "printstash_session", value: cookie, url: ORIGIN }]);
    const token = "one-use-ticket";
    await request(page, `/500?ticket=${token}`);
    await page.evaluate(
      ([secret, ticket]) => {
        console.error(`refused ${secret}, ${document.cookie}, ticket=${ticket}`);
        setTimeout(() => {
          throw new Error(`Authorization: Bearer ${ticket}`);
        });
      },
      [SECRET, token],
    );
    await alert(page, `Wrong password ${SECRET}`);
    await expect.poll(() => watch.evidence().problems).toHaveLength(3);
    await expect.poll(() => watch.evidence().notices).toHaveLength(1);
    const kept = JSON.stringify(watch.evidence());
    for (const secret of [SECRET, cookie, token]) expect(kept).not.toContain(secret);
  });
});
