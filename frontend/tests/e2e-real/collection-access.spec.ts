/** Collection grants load for the selected folder, even in a nested tree. */
import { authBundleFor, test, expect } from "./helpers";
import { collapseNavigationSidebar } from "./util";

test.describe("collection access", () => {
  test("grants access to a searched nested collection without loading every collection", async ({
    page,
  }) => {
    const stamp = Date.now();
    const parentName = `access-parent-${stamp}`;
    const childName = `access-child-${stamp}`;
    const username = `access-user-${stamp}`;
    let parentId: number | null = null;
    let childId: number | null = null;
    let userId: number | null = null;

    try {
      const parentResponse = await page.request.post("/api/v1/collections", {
        data: { name: parentName },
      });
      expect(parentResponse.status()).toBe(201);
      parentId = (await parentResponse.json()).id;
      const childResponse = await page.request.post("/api/v1/collections", {
        data: { name: childName, parent_id: parentId },
      });
      expect(childResponse.status()).toBe(201);
      childId = (await childResponse.json()).id;
      const userResponse = await page.request.post("/api/v1/admin/users", {
        data: { username, password: "accesspass123" },
      });
      expect(userResponse.status()).toBe(201);
      userId = (await userResponse.json()).id;

      const wholeTreeRequests: string[] = [];
      const permissionsReadIds: number[] = [];
      page.on("request", (request) => {
        const pathname = new URL(request.url()).pathname;
        if (pathname === "/api/v1/collections") wholeTreeRequests.push(request.url());
        const match = pathname.match(/^\/api\/v1\/collections\/(\d+)\/permissions$/);
        if (match && request.method() === "GET") permissionsReadIds.push(Number(match[1]));
      });
      await page.goto("/settings?section=access");
      const card = page.getByRole("group", { name: "Collection access" });
      await expect(card).toBeVisible();
      await card
        .getByRole("combobox")
        .filter({ has: page.getByRole("option", { name: "Select user" }) })
        .selectOption({ label: username });
      await expect(card.getByText("Select a collection to review grants.")).toBeVisible();
      expect(permissionsReadIds).toEqual([]);

      await card.getByRole("button", { name: "Select collection" }).click();
      const picker = page.getByRole("dialog", { name: "Collection access", exact: true });
      await picker.getByPlaceholder("Find destination").fill(childName);
      await picker
        .getByRole("option", { name: new RegExp(`^${parentName}/${childName} `) })
        .click();
      await expect(card.getByRole("button", { name: `${parentName}/${childName}` })).toBeVisible();
      await expect.poll(() => permissionsReadIds).toEqual([childId]);
      await card
        .getByRole("combobox")
        .filter({ has: page.getByRole("option", { name: "Admin", exact: true }) })
        .selectOption({ label: "Edit" });
      const scope = card.getByRole("checkbox", { name: "Include sub-collections" });
      await expect(scope).toBeChecked();
      await scope.click();
      await card.getByRole("button", { name: "Grant" }).click();
      await expect(card.getByText("edit", { exact: true })).toBeVisible();
      await expect(card.getByText("This collection only", { exact: false })).toBeVisible();

      const grants = await (
        await page.request.get(`/api/v1/collections/${childId}/permissions`)
      ).json();
      expect(grants).toContainEqual(
        expect.objectContaining({ user_id: userId, role: "edit", include_descendants: false }),
      );
      await card
        .getByRole("combobox")
        .filter({ has: page.getByRole("option", { name: "Admin", exact: true }) })
        .selectOption({ label: "Admin" });
      await card.getByRole("button", { name: "Grant" }).click();
      await expect(card.getByText("admin", { exact: true })).toBeVisible();
      await card.getByRole("button", { name: "Remove collection access", exact: true }).click();
      await expect(
        card.getByRole("button", { name: "Remove collection access", exact: true }),
      ).toHaveCount(0);
      const remaining = await (
        await page.request.get(`/api/v1/collections/${childId}/permissions`)
      ).json();
      expect(remaining).not.toContainEqual(expect.objectContaining({ user_id: userId }));
      expect(permissionsReadIds).toEqual([childId]);

      expect(wholeTreeRequests).toEqual([]);
      expect(permissionsReadIds.every((id) => id === childId)).toBe(true);
    } finally {
      if (userId !== null) {
        expect((await page.request.delete(`/api/v1/admin/users/${userId}`)).status()).toBe(204);
      }
      if (childId !== null) {
        expect((await page.request.delete(`/api/v1/collections/${childId}`)).status()).toBe(204);
      }
      if (parentId !== null) {
        expect((await page.request.delete(`/api/v1/collections/${parentId}`)).status()).toBe(204);
      }
    }
  });

  test("grants access to all collection trees in one write", async ({ page }) => {
    const stamp = Date.now();
    const rootName = `bulk-access-projects-${stamp}`;
    const childName = `bulk-access-parts-${stamp}`;
    const otherName = `bulk-access-tools-${stamp}`;
    const username = `bulk-access-user-${stamp}`;
    const password = "accesspass123";
    const collectionIds: number[] = [];
    let userId: number | null = null;

    try {
      for (const name of [rootName, childName, otherName]) {
        const response = await page.request.post("/api/v1/collections", {
          data: { name, parent_id: name === childName ? collectionIds[0] : null },
        });
        expect(response.status()).toBe(201);
        collectionIds.push((await response.json()).id);
      }
      const user = await page.request.post("/api/v1/admin/users", {
        data: { username, password },
      });
      expect(user.status()).toBe(201);
      userId = (await user.json()).id;

      await page.goto("/settings?section=access");
      await collapseNavigationSidebar(page);
      const card = page.getByRole("group", { name: "Collection access" });
      const userField = card
        .getByRole("combobox")
        .filter({ has: page.getByRole("option", { name: "Select user" }) });
      await userField.selectOption({ label: username });
      await card.getByRole("checkbox", { name: "Select all collections" }).press("Space");
      await expect(card.getByRole("button", { name: "All collections" })).toBeDisabled();
      await card.getByRole("button", { name: "Grant", exact: true }).click();
      const confirmation = page.getByRole("dialog", { name: "Grant access to all collections?" });
      await expect(confirmation).toBeVisible();
      const grantPath = `/api/v1/collections/permissions/all/${userId}`;
      const [receipt] = await Promise.all([
        page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === grantPath && response.request().method() === "PUT",
        ),
        confirmation.getByRole("button", { name: "Grant access", exact: true }).click(),
      ]);
      expect(receipt.status()).toBe(204);
      await expect(page.getByText("Access granted to all collections.")).toBeVisible();

      await page.reload();
      await userField.selectOption({ label: username });
      await card.getByRole("button", { name: "Select collection" }).click();
      const picker = page.getByRole("dialog", { name: "Collection access", exact: true });
      await picker.getByPlaceholder("Find destination").fill(rootName);
      await picker.getByRole("option", { name: new RegExp(`^${rootName} `) }).click();
      await expect(card.getByText("view", { exact: true })).toBeVisible();
      await expect(card.getByRole("checkbox", { name: "Include sub-collections" })).toBeChecked();

      const { token } = await authBundleFor(username, password);
      const visible = await page.request.get("/api/v1/collections/search", {
        params: { q: "bulk-access-" },
        headers: { Authorization: `Bearer ${token}` },
      });
      expect(visible.status()).toBe(200);
      expect(await visible.json()).toMatchObject({
        items: expect.arrayContaining(
          collectionIds.map((id) => expect.objectContaining({ id, effective_role: "view" })),
        ),
      });
    } finally {
      if (userId !== null) {
        expect((await page.request.delete(`/api/v1/admin/users/${userId}`)).status()).toBe(204);
      }
      for (const id of collectionIds.reverse()) {
        expect((await page.request.delete(`/api/v1/collections/${id}`)).status()).toBe(204);
      }
    }
  });
});
