/**
 * Configuring OIDC, and the secret that must never come back out.
 *
 * The client secret is written once and never returned by the API, so the settings form
 * has to handle "unchanged" without ever displaying it — a form that round-trips the
 * secret shows a credential to anyone who can open the page. The login button appearing
 * is the proof the configuration actually took effect.
 */
import { test, expect } from "./helpers";

// SSO / OIDC (0.11.0): a superuser can configure OIDC without a real IdP —
// settings persist, and the client secret is never echoed back to the client
// (mirrors the backend contract in test_oidc.py's
// test_superuser_can_configure_oidc_without_secret_disclosure). Once enabled,
// the login page grows an SSO button labeled with the configured display name.

test.describe("SSO settings", () => {
  test("detects a competing SSO edit in two browser tabs", async ({ page }) => {
    const other = await page.context().newPage();
    const mine = `my-sso-${Date.now()}`;
    const theirs = `other-sso-${Date.now()}`;
    try {
      await page.goto("/settings?section=sso");
      await page.getByLabel("Button name").fill(mine);
      await other.goto("/settings?section=sso");
      await other.getByLabel("Button name").fill(theirs);
      const [accepted] = await Promise.all([
        other.waitForResponse(
          (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
        ),
        other.getByRole("button", { name: "Save changes", exact: true }).click(),
      ]);
      expect(accepted.status()).toBe(200);
      const [conflict] = await Promise.all([
        page.waitForResponse(
          (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
        ),
        page.getByRole("button", { name: "Save changes", exact: true }).click(),
      ]);
      expect(conflict.status()).toBe(412);
      await expect(page.getByLabel("Button name")).toHaveValue(mine);
      await expect(page.getByRole("button", { name: "Save changes", exact: true })).toHaveCount(0);
      await page.getByRole("button", { name: "Review latest version" }).click();
      await expect(
        page.getByRole("region", { name: "Latest saved version" }).getByText(theirs),
      ).toBeVisible();
      const [revised] = await Promise.all([
        page.waitForResponse(
          (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
        ),
        page.getByRole("button", { name: "Save my draft against this version" }).click(),
      ]);
      expect(revised.status()).toBe(200);
      await page.reload();
      await expect(page.getByLabel("Button name")).toHaveValue(mine);
    } finally {
      await other.close();
    }
  });
  test("configure OIDC in Settings, secret never round-trips, login page shows the SSO button", async ({
    page,
    browser,
  }) => {
    const displayName = `e2e-sso-${Date.now()}`;

    const configReads: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "GET" && new URL(request.url()).pathname === "/api/v1/config")
        configReads.push(request.url());
    });
    await page.goto("/settings?section=sso");
    const signIn = page.getByRole("switch", { name: "Let people sign in with your provider" });
    await expect(signIn).toBeDisabled();
    const initialConfigReads = configReads.length;
    expect(initialConfigReads).toBeGreaterThan(0);

    await page.getByLabel("Issuer URL").fill("https://auth.example.test/application/o/printstash");
    await page.getByLabel("Client ID").fill("printstash-e2e");
    await page.getByLabel("Client secret", { exact: true }).fill("super-secret-value");
    await page.getByLabel("Button name").fill(displayName);
    await signIn.click();

    await Promise.all([
      page.waitForResponse(
        (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
      ),
      page.getByRole("button", { name: "Save changes", exact: true }).click(),
    ]);

    const savedSecret = page.getByRole("button", { name: "Replace client secret", exact: true });
    await expect(savedSecret).toBeVisible();
    expect(configReads).toHaveLength(initialConfigReads);

    // Reload: settings persisted, and the secret field never comes back back:
    // the page only says that one is saved.
    await page.reload();
    await expect(page.getByLabel("Issuer URL")).toHaveValue(
      "https://auth.example.test/application/o/printstash",
    );
    await expect(page.getByLabel("Client ID")).toHaveValue("printstash-e2e");
    await expect(savedSecret).toBeVisible();
    await expect(page.getByLabel("Client secret", { exact: true })).toHaveCount(0);
    const html = await page.content();
    expect(html).not.toContain("super-secret-value");

    // The login page now offers the configured SSO button. Check this from a
    // brand-new, unauthenticated context rather than logging the shared `page`
    // out: a real logout bumps the backend's `auth_version` for this user,
    // which invalidates every previously-issued token for them — including the
    // one `helpers.ts` caches and reuses across every other spec in this
    // serial suite. That's not a hypothetical: it broke tags.spec.ts (the next
    // file alphabetically) with "Session expired" until this was isolated.
    const loggedOutContext = await browser.newContext();
    try {
      const loginPage = await loggedOutContext.newPage();
      await loginPage.goto("/");
      await expect(loginPage).toHaveURL(/\/login/);
      await expect(loginPage.getByRole("button", { name: new RegExp(displayName) })).toBeVisible();
    } finally {
      await loggedOutContext.close();
    }

    // Cleanup: disable SSO so the shared DB doesn't drift for later runs and the
    // login page for other specs stays local-only.
    await page.goto("/settings?section=sso");
    await signIn.click();
    await page.getByRole("button", { name: "Remove client secret", exact: true }).click();
    await Promise.all([
      page.waitForResponse(
        (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
      ),
      page.getByRole("button", { name: "Save changes", exact: true }).click(),
    ]);
    await expect(page.getByLabel("Client secret", { exact: true })).toHaveAttribute(
      "placeholder",
      "Leave empty for a public client",
    );
  });
});
