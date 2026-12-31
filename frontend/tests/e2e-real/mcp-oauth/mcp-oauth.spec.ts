/**
 * An MCP client signs in to PrintStash the way Claude Code does, in a browser
 * that already runs the PrintStash service worker, through the shipped nginx.
 *
 * Defends #810 (the worker turned the OAuth redirects into the SPA's "Page not
 * found") and #812 (nginx added the app CSP to the consent page, so the browser
 * blocked the redirect to a loopback client). Either regression stops every
 * MCP sign-in, so this suite drives the whole chain against the real backend:
 * discovery, registration, authorization, sign-in, consent, the loopback
 * callback, the token exchange and an authenticated MCP request.
 */
import { createHash, randomBytes } from "node:crypto";
import { createServer, type Server } from "node:http";

import { expect, test, type APIRequestContext, type Cookie, type Page } from "@playwright/test";

import { MCP_ADMIN, MCP_CALLBACK_PORT } from "./harness";

const CLIENT_NAME = "Loopback MCP client";
const SCOPES = "printstash:read printstash:edit";
const MCP_HEADERS = {
  Accept: "application/json, text/event-stream",
  "MCP-Protocol-Version": "2026-07-28",
};

type Callback = { redirectUri: string; next: () => Promise<URL>; close: () => Promise<void> };
type Endpoints = { authorization: string; token: string; registration: string; resource: string };

// A loopback listener stands in for the client's local OAuth redirect server.
async function listenForCallback(): Promise<Callback> {
  const waiting: ((url: URL) => void)[] = [];
  const received: URL[] = [];
  const server: Server = createServer((request, response) => {
    const url = new URL(request.url ?? "/", "http://127.0.0.1");
    response.writeHead(200, { "Content-Type": "text/plain" });
    response.end("Authorization received. You can close this window.");
    const resolve = waiting.shift();
    if (resolve) resolve(url);
    else received.push(url);
  });
  await new Promise<void>((resolve) => server.listen(MCP_CALLBACK_PORT, "127.0.0.1", resolve));
  return {
    redirectUri: `http://127.0.0.1:${MCP_CALLBACK_PORT}/callback`,
    next: () => {
      const ready = received.shift();
      return ready ? Promise.resolve(ready) : new Promise<URL>((resolve) => waiting.push(resolve));
    },
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
}

// Follow the client's discovery path instead of assuming endpoint locations.
async function discover(request: APIRequestContext): Promise<Endpoints> {
  const challenge = await request.post("/mcp", {
    headers: { ...MCP_HEADERS, "Content-Type": "application/json" },
    data: { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} },
  });
  expect(challenge.status()).toBe(401);
  const metadataUrl = /resource_metadata="([^"]+)"/.exec(
    challenge.headers()["www-authenticate"] ?? "",
  )?.[1];
  expect(metadataUrl).toBeDefined();
  const resource = await (await request.get(metadataUrl!)).json();
  const issuer: string = resource.authorization_servers[0];
  const server = await (
    await request.get(`${issuer}/.well-known/oauth-authorization-server`)
  ).json();
  return {
    authorization: server.authorization_endpoint,
    token: server.token_endpoint,
    registration: server.registration_endpoint,
    resource: resource.resource,
  };
}

async function register(
  request: APIRequestContext,
  endpoints: Endpoints,
  redirectUri: string,
): Promise<string> {
  const created = await request.post(endpoints.registration, {
    data: {
      redirect_uris: [redirectUri],
      client_name: CLIENT_NAME,
      token_endpoint_auth_method: "none",
      scope: SCOPES,
    },
  });
  expect(created.status()).toBe(201);
  return (await created.json()).client_id;
}

function authorizationUrl(
  endpoints: Endpoints,
  clientId: string,
  redirectUri: string,
  state: string,
  verifier: string,
): string {
  const url = new URL(endpoints.authorization);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: clientId,
    redirect_uri: redirectUri,
    resource: endpoints.resource,
    scope: SCOPES,
    state,
    code_challenge: createHash("sha256").update(verifier).digest("base64url"),
    code_challenge_method: "S256",
  }).toString();
  return url.href;
}

// The first visit installs the worker; later navigations are under its control.
async function installWorker(page: Page): Promise<void> {
  await page.goto("/");
  await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller));
}

async function signIn(page: Page): Promise<void> {
  await page.getByLabel("Username").fill(MCP_ADMIN.username);
  await page.getByLabel("Password", { exact: true }).fill(MCP_ADMIN.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

async function cachedPaths(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    const names = await caches.keys();
    const requests = await Promise.all(names.map(async (name) => (await caches.open(name)).keys()));
    return requests.flat().map((request) => new URL(request.url).pathname);
  });
}

// The worker stores every successful app navigation as "/", the offline shell.
async function cachedShell(page: Page): Promise<string | undefined> {
  return page.evaluate(async () => (await caches.match("/"))?.text());
}

test.describe("MCP OAuth through the bundled proxy", () => {
  let callback: Callback;
  test.beforeEach(async () => {
    callback = await listenForCallback();
  });
  test.afterEach(async () => {
    await callback.close();
  });

  test("advertises its endpoints on the deployment origin", async ({ request, baseURL }) => {
    const endpoints = await discover(request);

    expect(endpoints).toEqual({
      authorization: `${baseURL}/authorize`,
      token: `${baseURL}/token`,
      registration: `${baseURL}/register`,
      resource: `${baseURL}/mcp`,
    });
  });

  test("connects a loopback client with one Allow click", async ({ page, request }) => {
    const endpoints = await discover(request);
    const clientId = await register(request, endpoints, callback.redirectUri);
    const verifier = randomBytes(48).toString("base64url");
    const state = randomBytes(16).toString("hex");
    await installWorker(page);

    await page.goto(authorizationUrl(endpoints, clientId, callback.redirectUri, state, verifier));
    await expect(page).toHaveURL(/\/login\?mcp_request=[A-Za-z0-9_-]{43}$/);
    await signIn(page);
    await expect(
      page.getByRole("heading", { name: `${CLIENT_NAME} wants access to PrintStash` }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Allow access" }).click();
    const returned = await callback.next();

    expect(returned.searchParams.get("state")).toBe(state);
    const exchanged = await request.post(endpoints.token, {
      form: {
        grant_type: "authorization_code",
        client_id: clientId,
        code: returned.searchParams.get("code")!,
        code_verifier: verifier,
        redirect_uri: callback.redirectUri,
        resource: endpoints.resource,
      },
    });
    expect(exchanged.status()).toBe(200);
    const tools = await request.post(endpoints.resource, {
      headers: {
        ...MCP_HEADERS,
        "MCP-Method": "tools/list",
        Authorization: `Bearer ${(await exchanged.json()).access_token}`,
      },
      data: {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/list",
        params: {
          _meta: {
            "io.modelcontextprotocol/protocolVersion": MCP_HEADERS["MCP-Protocol-Version"],
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": { name: "mcp-oauth-e2e", version: "1" },
          },
        },
      },
    });
    expect(tools.status()).toBe(200);
    expect((await tools.json()).result.tools.map((tool: { name: string }) => tool.name)).toContain(
      "search_models",
    );
  });

  test.describe("in a signed-in browser", () => {
    // One API sign-in serves these tests: the login limit is ten a minute per client.
    let session: Cookie[] = [];
    test.beforeAll(async ({ browser, baseURL }) => {
      const context = await browser.newContext({ baseURL, ignoreHTTPSErrors: true });
      const login = await context.request.post("/api/v1/auth/login", {
        data: { username: MCP_ADMIN.username, password: MCP_ADMIN.password },
      });
      expect(login.status()).toBe(200);
      session = await context.cookies();
      await context.close();
    });
    test.beforeEach(async ({ context }) => {
      await context.addCookies(session);
    });

    test("goes straight to consent with only the server's security policy", async ({
      page,
      request,
    }) => {
      const endpoints = await discover(request);
      const clientId = await register(request, endpoints, callback.redirectUri);
      await installWorker(page);
      const consent = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname.startsWith("/mcp/consent/") &&
          response.request().method() === "GET",
      );

      await page.goto(
        authorizationUrl(endpoints, clientId, callback.redirectUri, "policy", "v".repeat(64)),
      );

      const shown = await consent;
      expect(shown.status()).toBe(200);
      const policies = (await shown.headersArray())
        .filter((header) => header.name.toLowerCase() === "content-security-policy")
        .map((header) => header.value);
      expect(policies).toEqual([
        expect.stringContaining(`form-action 'self' ${new URL(callback.redirectUri).origin}`),
      ]);
    });

    test("follows the display settings saved in PrintStash", async ({ page, request }) => {
      const endpoints = await discover(request);
      const clientId = await register(request, endpoints, callback.redirectUri);
      await installWorker(page);
      await page.evaluate(() => {
        localStorage.setItem("printstash.locale", "es");
        localStorage.setItem("printstash.theme", "dark");
      });

      await page.goto(
        authorizationUrl(endpoints, clientId, callback.redirectUri, "locale", "l".repeat(64)),
      );

      await expect(
        page.getByRole("heading", { name: `${CLIENT_NAME} quiere acceder a PrintStash` }),
      ).toBeVisible();
      await expect(page.getByRole("button", { name: "Permitir acceso" })).toBeEnabled();
      await expect(page.locator("html")).toHaveClass("dark");
      // Painted from the app's dark tokens, so the stylesheet and its theme both loaded.
      await expect(page.locator("body")).toHaveCSS("background-color", "rgb(10, 10, 10)");
    });

    test("limits a bot to the requested reads", async ({ page, request }) => {
      const endpoints = await discover(request);
      const clientId = await register(request, endpoints, callback.redirectUri);
      const verifier = randomBytes(48).toString("base64url");
      await page.goto(
        authorizationUrl(endpoints, clientId, callback.redirectUri, "monitor", verifier),
      );
      const button = page.getByRole("button", { name: "Allow read-only access" });
      await expect(button).toBeVisible();
      await button.focus();
      await button.press("Enter");
      const returned = await callback.next();
      const exchanged = await request.post(endpoints.token, {
        form: {
          grant_type: "authorization_code",
          client_id: clientId,
          code: returned.searchParams.get("code")!,
          code_verifier: verifier,
          redirect_uri: callback.redirectUri,
          resource: endpoints.resource,
        },
      });
      expect(exchanged.status()).toBe(200);
      expect((await exchanged.json()).scope).toBe("printstash:read");
    });

    test("returns a denial to the client", async ({ page, request }) => {
      const endpoints = await discover(request);
      const clientId = await register(request, endpoints, callback.redirectUri);
      await installWorker(page);
      await page.goto(
        authorizationUrl(endpoints, clientId, callback.redirectUri, "denied", "d".repeat(64)),
      );

      await page.getByRole("button", { name: "Deny" }).click();
      const returned = await callback.next();

      expect(returned.searchParams.get("error")).toBe("access_denied");
      expect(returned.searchParams.get("state")).toBe("denied");
    });

    test("keeps the consent page out of the app shell cache", async ({ page, request }) => {
      const endpoints = await discover(request);
      const clientId = await register(request, endpoints, callback.redirectUri);
      await installWorker(page);

      await page.goto(
        authorizationUrl(endpoints, clientId, callback.redirectUri, "cache", "c".repeat(64)),
      );
      await expect(page.getByRole("button", { name: "Allow access" })).toBeVisible();

      expect(await cachedShell(page)).toContain('<div id="root">');
      expect((await cachedPaths(page)).filter((path) => /^\/(mcp|authorize)/.test(path))).toEqual(
        [],
      );
    });
  });

  test("shows an expired authorization request as the server sent it", async ({ page }) => {
    await installWorker(page);

    const response = await page.goto(`/mcp/consent/${randomBytes(32).toString("base64url")}`);

    expect(response?.status()).toBe(400);
    await expect(
      page.getByRole("heading", { name: "This authorization request has expired" }),
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: "Page not found" })).toHaveCount(0);
  });
});
