/** Real account commands render authoritative state and preserve one-time credential intent. */
import { test, expect } from "./helpers";
import { apiKeyRow, collapseNavigationSidebar, personRow, revokeApiKey } from "./util";
import type { ApiKeyCreateResponse, ApiKeyRead, UserRead } from "../../src/types/auth";

const API = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}`;

test.describe("account administration", () => {
  test("administers an account through authoritative state", async ({ page }) => {
    const stamp = Date.now();
    const username = `e2e-account-${stamp}`;
    const createRequests: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/admin/users")
        createRequests.push(request.url());
    });
    await page.goto("/settings?section=access");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Create user", exact: true }).click();
    await page.getByLabel("Username", { exact: true }).fill(username);
    const initialPassword = page.getByLabel("Initial password");
    const confirmation = page.getByLabel("Confirm password");
    await expect(page.getByLabel("Email (optional)")).toBeVisible();
    await initialPassword.fill("FakeInitialPassword123");
    await confirmation.fill("WrongPassword123");
    await expect(page.getByText("Passwords do not match.")).toBeVisible();
    await page.getByRole("button", { name: "Create", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Create user" })).toBeVisible();
    await expect(page.getByText("Passwords do not match.")).toBeVisible();
    await page.getByRole("button", { name: "Show passwords" }).click();
    await expect(initialPassword).toHaveAttribute("type", "text");
    await expect(confirmation).toHaveAttribute("type", "text");
    await page.getByRole("button", { name: "Hide passwords" }).click();
    await expect(initialPassword).toHaveAttribute("type", "password");
    await confirmation.fill("FakeInitialPassword123");
    const createdResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/admin/users" &&
        response.request().method() === "POST",
    );
    await page.getByRole("button", { name: "Create", exact: true }).click();
    const created = await createdResponse;
    expect(created.status()).toBe(201);
    expect(createRequests).toHaveLength(1);
    const account: UserRead = await created.json();
    expect(account.email).toBeNull();
    // A new account opens on its page, where what it can use is chosen.
    await expect(page.getByRole("heading", { name: username, exact: true })).toBeVisible();
    await page
      .getByRole("navigation", { name: "Settings sections" })
      .getByRole("button", { name: "Users", exact: true })
      .click();
    const row = personRow(page, username);
    await expect(row).toBeVisible();
    await expect(page.getByRole("dialog", { name: "Create user", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Create user", exact: true }).click();
    await expect(page.getByLabel("Username", { exact: true })).toHaveValue("");
    await page
      .getByRole("dialog", { name: "Create user", exact: true })
      .getByRole("button", { name: "Close", exact: true })
      .click();
    const updatedResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === `/api/v1/admin/users/${account.id}` &&
        response.request().method() === "PATCH",
    );
    const more = row.getByRole("button", { name: `More actions for ${username}` });
    await more.click();
    await page.getByRole("menuitem", { name: "Make admin" }).click();
    const updated = await updatedResponse;
    expect(updated.ok()).toBe(true);
    const promoted: UserRead = await updated.json();
    expect(promoted.is_superuser).toBe(true);
    await expect(row.getByText("Admin", { exact: true })).toBeVisible();
    await more.click();
    await page.getByRole("menuitem", { name: "Reset password", exact: true }).click();
    const reset = page.getByRole("dialog", { name: "Reset password", exact: true });
    await reset.getByLabel("New password").fill("FakeUpdatedPassword123");
    const resetResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === `/api/v1/admin/users/${account.id}/password` &&
        response.request().method() === "POST",
    );
    await reset.getByRole("button", { name: "Reset password", exact: true }).click();
    expect((await resetResponse).ok()).toBe(true);
    await expect(reset).toHaveCount(0);
    const disabledResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === `/api/v1/admin/users/${account.id}` &&
        response.request().method() === "DELETE",
    );
    await more.click();
    await page.getByRole("menuitem", { name: "Disable", exact: true }).click();
    expect((await disabledResponse).status()).toBe(204);
    await expect(row.getByText("Disabled", { exact: true })).toBeVisible();
    const users: UserRead[] = await (await page.request.get(`${API}/api/v1/admin/users`)).json();
    expect(users.find((user) => user.id === account.id)?.is_active).toBe(false);

    await more.click();
    await page.getByRole("menuitem", { name: "Delete user…" }).click();
    const deletion = page.getByRole("dialog", { name: "Delete user" });
    await deletion.getByRole("button", { name: "Cancel" }).click();
    await expect(row).toBeVisible();
    await more.click();
    await page.getByRole("menuitem", { name: "Delete user…" }).click();
    const removed = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.pathname === `/api/v1/admin/users/${account.id}` &&
        url.searchParams.get("remove") === "true" &&
        response.request().method() === "DELETE"
      );
    });
    await deletion.getByRole("button", { name: "Delete user" }).click();
    expect((await removed).status()).toBe(204);
    await expect(row).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("button", { name: "Create user", exact: true })).toBeEnabled();
    await expect(row).toHaveCount(0);

    const keyName = `e2e-account-key-${stamp}`;
    await page.goto("/settings?section=api");
    await page.getByRole("button", { name: "Create key", exact: true }).click();
    const creation = page.getByRole("dialog", { name: "Create API key", exact: true });
    await creation.getByLabel("Name", { exact: true }).fill(keyName);
    await creation.getByRole("radio", { name: /^Read, upload and edit/ }).check();
    await creation
      .getByRole("radiogroup", { name: "Expires", exact: true })
      .getByRole("radio", { name: "90 days", exact: true })
      .click();
    const keyResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/auth/api-keys" &&
        response.request().method() === "POST",
    );
    await creation.getByRole("button", { name: "Create key", exact: true }).click();
    const minted: ApiKeyCreateResponse = await (await keyResponse).json();
    expect(minted.access).toBe("library_write");
    const days = (Date.parse(minted.expires_at ?? "") - Date.now()) / 86_400_000;
    expect(Math.round(days)).toBe(90);

    // The secret is shown once, in a dialog that a reload does not bring back.
    const ready = page.getByRole("dialog", { name: `${keyName} is ready`, exact: true });
    await expect(ready.getByRole("button", { name: "Copy API key", exact: true })).toBeVisible();
    await page.reload();
    await expect(apiKeyRow(page, keyName)).toContainText("Read, upload and edit");
    await expect(ready).toHaveCount(0);
    await revokeApiKey(page, keyName);
    const keys: ApiKeyRead[] = await (await page.request.get(`${API}/api/v1/auth/api-keys`)).json();
    expect(keys.some((key) => key.id === minted.id)).toBe(false);
  });
});
