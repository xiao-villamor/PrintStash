/** Printer and camera levels are chosen on a person's page, and each is its own grant. */
import { test, expect } from "./helpers";
import { collapseNavigationSidebar, openPersonAccess } from "./util";

test.describe("printer access", () => {
  test("administers printer grants from the person's page", async ({ page }) => {
    const stamp = Date.now();
    const username = `printer-access-user-${stamp}`;
    const name = `printer-access-${stamp}`;
    let userId: number | null = null;
    let printerId: number | null = null;
    try {
      const user = await page.request.post("/api/v1/admin/users", {
        data: { username, password: "FakeAccessPassword123" },
      });
      expect(user.status()).toBe(201);
      userId = (await user.json()).id;
      const printer = await page.request.post("/api/v1/printers", {
        data: {
          name,
          provider: "moonraker",
          moonraker_url: "http://127.0.0.1:13",
        },
      });
      expect(printer.status()).toBe(201);
      printerId = (await printer.json()).id;
      const grants = async () =>
        (await page.request.get(`/api/v1/printers/${printerId}/permissions`)).json();
      const cameraGrants = async () =>
        (await page.request.get(`/api/v1/printers/${printerId}/camera-permissions`)).json();

      await openPersonAccess(page, username);
      await collapseNavigationSidebar(page);
      const row = page
        .getByRole("list", { name: "Printers", exact: true })
        .getByRole("listitem")
        .filter({ has: page.getByText(name, { exact: true }) });
      const access = (level: string) =>
        row.getByRole("button", { name: `Access to ${name}: ${level}`, exact: true });
      const cameras = page.getByRole("group", { name: "Cameras", exact: true });

      await access("No access").click();
      await page.getByRole("menuitemradio", { name: /^Print/ }).click();
      await expect(access("Print")).toBeEnabled();
      expect(await grants()).toContainEqual(
        expect.objectContaining({ user_id: userId, printer_id: printerId, role: "print" }),
      );

      // Cameras are their own grant, and the printer level does not carry them.
      expect(await cameraGrants()).toEqual([]);
      await access("Print").click();
      await cameras.getByRole("menuitemradio", { name: "Manage", exact: true }).click();
      await expect(row.getByText("Manage cameras", { exact: true })).toBeVisible();
      await expect.poll(cameraGrants).toContainEqual({ user_id: userId, role: "manage" });

      await page.reload();
      await expect(access("Print")).toBeVisible();
      await expect(row.getByText("Manage cameras", { exact: true })).toBeVisible();

      await access("Print").click();
      await cameras.getByRole("menuitemradio", { name: "No access", exact: true }).click();
      await expect.poll(cameraGrants).toEqual([]);
      await access("Print").click();
      await page.getByRole("menuitemradio", { name: /^No access Hidden/ }).click();
      await expect(access("No access")).toBeEnabled();
      await expect.poll(grants).not.toContainEqual(expect.objectContaining({ user_id: userId }));
    } finally {
      if (printerId !== null)
        expect((await page.request.delete(`/api/v1/printers/${printerId}`)).status()).toBe(204);
      if (userId !== null)
        expect((await page.request.delete(`/api/v1/admin/users/${userId}`)).status()).toBe(204);
    }
  });
});
