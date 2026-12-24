/** A person's collections are chosen on their page, and each choice is written at once. */
import { authBundleFor, test, expect } from "./helpers";
import {
  collapseNavigationSidebar,
  collectionAccess,
  openPersonAccess,
  withdrawCollection,
} from "./util";

test.describe("collection access", () => {
  test("administers a nested collection from the person's page", async ({ page }) => {
    const stamp = Date.now();
    const parentName = `access-parent-${stamp}`;
    const childName = `access-child-${stamp}`;
    const path = `${parentName}/${childName}`;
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
      page.on("request", (request) => {
        if (new URL(request.url()).pathname === "/api/v1/collections")
          wholeTreeRequests.push(request.url());
      });
      const grants = async () =>
        (await page.request.get(`/api/v1/collections/${childId}/permissions`)).json();

      await openPersonAccess(page, username);
      await collapseNavigationSidebar(page);
      await expect(page.getByText(`${username} cannot open any collection yet.`)).toBeVisible();

      // Choose the nested collection by its full path, with its own level and scope.
      await page.getByRole("button", { name: "Add collections", exact: true }).click();
      const dialog = page.getByRole("dialog", {
        name: `Add collections for ${username}`,
        exact: true,
      });
      await dialog.getByRole("searchbox", { name: "Search collections" }).fill(childName);
      await dialog.getByRole("checkbox", { name: path, exact: true }).check();
      await dialog.getByRole("button", { name: "Access: View", exact: true }).click();
      await page.getByRole("menuitemradio", { name: /^Edit/ }).click();
      const scope = dialog.getByRole("switch", { name: "Include subcollections" });
      await expect(scope).toBeChecked();
      await scope.click();
      await dialog.getByRole("button", { name: "Add 1 collection", exact: true }).click();
      await expect(dialog).toHaveCount(0);
      const row = collectionAccess(page, path);
      await expect(row).toBeVisible();
      expect(await grants()).toContainEqual(
        expect.objectContaining({ user_id: userId, role: "edit", include_descendants: false }),
      );

      // Changing the level is one choice on the row, and it survives a reload.
      await row.getByRole("button", { name: `Access to ${childName}: Edit`, exact: true }).click();
      await page.getByRole("menuitemradio", { name: /^Admin/ }).click();
      await expect
        .poll(grants)
        .toContainEqual(
          expect.objectContaining({ user_id: userId, role: "admin", include_descendants: false }),
        );
      await page.reload();
      await expect(
        row.getByRole("button", { name: `Access to ${childName}: Admin`, exact: true }),
      ).toBeVisible();

      await withdrawCollection(page, path);
      await expect.poll(grants).not.toContainEqual(expect.objectContaining({ user_id: userId }));
      expect(wholeTreeRequests).toEqual([]);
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

  test("opens every collection to a person in one step", async ({ page }) => {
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

      await openPersonAccess(page, username);
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: "Add collections", exact: true }).click();
      const dialog = page.getByRole("dialog", {
        name: `Add collections for ${username}`,
        exact: true,
      });
      await dialog.getByRole("checkbox", { name: "All collections", exact: true }).press("Space");
      await expect(dialog.getByRole("switch", { name: "Include subcollections" })).toBeDisabled();
      const [receipt] = await Promise.all([
        page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === `/api/v1/collections/permissions/all/${userId}` &&
            response.request().method() === "PUT",
        ),
        dialog.getByRole("button", { name: "Add all collections", exact: true }).click(),
      ]);
      expect(receipt.status()).toBe(204);
      await expect(dialog).toHaveCount(0);

      await page.reload();
      await expect(
        collectionAccess(page, rootName).getByRole("button", {
          name: `Access to ${rootName}: View`,
          exact: true,
        }),
      ).toBeVisible();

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
