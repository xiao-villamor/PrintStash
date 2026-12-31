import {
  test as base,
  expect,
  request as pwRequest,
  type APIRequestContext,
  type Browser,
  type Page,
} from "@playwright/test";

// Talks straight to the real backend to seed the first admin (once) and mint a
// real JWT, then installs it as the same HttpOnly cookie used by the app.
// Order-independent: this runs in the test phase,
// after Playwright has confirmed both web servers are up.
const apiPort = Number(process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410);
const API = `http://127.0.0.1:${apiPort}`;

export const ADMIN = { username: "admin", password: "admin1234" };

let cachedToken: string | null = null;
let cachedUser: string | null = null;

/** Complete first-run setup of an unconfigured installation through its own API. */
export async function createFirstAdmin(
  ctx: APIRequestContext,
  api: string,
  admin: { username: string; password: string },
): Promise<void> {
  const preparation = await ctx.post(`${api}/api/v1/setup/session`, {
    headers: { Origin: api },
  });
  if (!preparation.ok()) throw new Error(`Preparation failed: ${preparation.status()}`);
  const { csrf } = await preparation.json();
  const res = await ctx.post(`${api}/api/v1/setup`, {
    headers: { Origin: api, "X-PrintStash-Setup-CSRF": csrf },
    data: { ...admin, storage_backend: "local" },
  });
  if (!res.ok() && res.status() !== 409) {
    throw new Error(`setup failed: ${res.status()} ${await res.text()}`);
  }
}

async function stillSignedIn(ctx: APIRequestContext, token: string): Promise<boolean> {
  const me = await ctx.get(`${API}/api/v1/auth/me`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return me.status() !== 401;
}

async function ensureAuth(): Promise<{ token: string; user: string }> {
  const ctx = await pwRequest.newContext();
  try {
    if (cachedToken && cachedUser && (await stillSignedIn(ctx, cachedToken)))
      return { token: cachedToken, user: cachedUser };
    const status = await (await ctx.get(`${API}/api/v1/setup/status`)).json();
    if (!status.configured) await createFirstAdmin(ctx, API, ADMIN);
    const login = await ctx.post(`${API}/api/v1/auth/login`, { data: ADMIN });
    if (!login.ok()) throw new Error(`login failed: ${login.status()} ${await login.text()}`);
    cachedToken = (await login.json()).access_token;

    const me = await ctx.get(`${API}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${cachedToken}` },
    });
    cachedUser = JSON.stringify(await me.json());
  } finally {
    await ctx.dispose();
  }
  return { token: cachedToken!, user: cachedUser! };
}

function seedLibraryUser(user: string) {
  localStorage.setItem("printstash.user", user);
  const { id }: { id: number } = JSON.parse(user);
  const key = `printstash.startup-page.${id}`;
  if (localStorage.getItem(key) === null) localStorage.setItem(key, "/");
}

// `page` seeds the real HttpOnly cookie unless a login test requests no session.
// The account still exists on the server in both cases.
/* eslint-disable react-hooks/rules-of-hooks -- `use` here is Playwright's fixture callback, not a React hook. */
export const test = base.extend<{ authenticated: boolean }>({
  authenticated: [true, { option: true }],
  page: async ({ page, authenticated }, use) => {
    const { token, user } = await ensureAuth();
    if (authenticated) {
      await page.context().addCookies([
        {
          name: "printstash_session",
          value: token,
          url: API,
          httpOnly: true,
          sameSite: "Strict",
        },
      ]);
      await page.addInitScript(seedLibraryUser, user);
    }
    await use(page);
  },
});
/* eslint-enable react-hooks/rules-of-hooks */

// Log in as any user against the real backend and return what the app stores in
// as its HttpOnly cookie + non-secret user metadata.
export async function authBundleFor(
  username: string,
  password: string,
): Promise<{ token: string; user: string }> {
  const ctx = await pwRequest.newContext();
  try {
    const login = await ctx.post(`${API}/api/v1/auth/login`, { data: { username, password } });
    if (!login.ok()) throw new Error(`login failed for ${username}: ${login.status()}`);
    const token = (await login.json()).access_token;
    const me = await ctx.get(`${API}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    return { token, user: JSON.stringify(await me.json()) };
  } finally {
    await ctx.dispose();
  }
}

// A fresh, isolated browser context already authenticated as `bundle`.
// Caller is responsible for closing the returned context.
export async function authedContext(
  browser: Browser,
  bundle: { token: string; user: string },
): Promise<{ context: Awaited<ReturnType<Browser["newContext"]>>; page: Page }> {
  const context = await browser.newContext();
  await context.addCookies([
    {
      name: "printstash_session",
      value: bundle.token,
      url: API,
      httpOnly: true,
      sameSite: "Strict",
    },
  ]);
  const page = await context.newPage();
  await page.addInitScript(seedLibraryUser, bundle.user);
  return { context, page };
}

export { expect };

/** Existing-model review: authenticate without setup, then block browser writes. */
export const modelReviewTest = base.extend({
  page: async ({ page, baseURL }, use) => {
    const username = process.env.PRINTSTASH_REVIEW_USERNAME;
    const password = process.env.PRINTSTASH_REVIEW_PASSWORD;
    const target = process.env.PRINTSTASH_REVIEW_URL;
    if (!baseURL || !target || !username || !password)
      throw new Error(
        "Set PRINTSTASH_REVIEW_URL, PRINTSTASH_REVIEW_USERNAME and PRINTSTASH_REVIEW_PASSWORD for an existing Model.",
      );
    if (!/^\/models\/\d+$/.test(new URL(target).pathname))
      throw new Error("PRINTSTASH_REVIEW_URL must point to /models/<id>.");
    const login = await page.request.post(`${baseURL}/api/v1/auth/login`, {
      data: { username, password },
    });
    if (!login.ok()) throw new Error(`Review login failed (${login.status()})`);
    const { access_token: token }: { access_token: string } = await login.json();
    await page.context().addCookies([
      {
        name: "printstash_session",
        value: token,
        url: baseURL,
        httpOnly: true,
        sameSite: "Strict",
      },
    ]);
    const me = await page.request.get(`${baseURL}/api/v1/auth/me`);
    expect(me.ok()).toBe(true);
    await page.addInitScript(
      (user) => localStorage.setItem("printstash.user", JSON.stringify(user)),
      await me.json(),
    );
    const blocked: string[] = [];
    await page.route("**/api/**", async (route) => {
      const request = route.request();
      // This POST only mints an in-memory, single-use WebSocket credential.
      // It authenticates the read stream; no library or printer command runs.
      const eventsTicket =
        request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/events/ticket";
      if (!["GET", "HEAD", "OPTIONS"].includes(request.method()) && !eventsTicket) {
        blocked.push(`${request.method()} ${new URL(request.url()).pathname}`);
        await route.abort("blockedbyclient");
      } else await route.fallback();
    });
    try {
      await use(page);
    } finally {
      expect(blocked, "Review must not attempt to change the live deployment").toEqual([]);
    }
  },
});
// Specs import `test`, `expect` and `Page` from here rather than from
// `@playwright/test`, so this module has to re-export the type too.
export type { Page };
