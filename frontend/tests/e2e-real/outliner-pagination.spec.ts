/** A late tree page remains navigable and draggable through the real API. */
import { execFileSync } from "node:child_process";
import path from "node:path";
import { test, expect } from "./helpers";

test.describe("outliner pagination", () => {
  test("moves a model reached through keyboard pagination beyond 500 entries", async ({ page }) => {
    const backend = path.resolve("../backend");
    const dataRoot = process.env.PLAYWRIGHT_REAL_DATA_DIR ?? path.resolve("tests/e2e-real/.data");
    const seeded = JSON.parse(
      execFileSync(
        path.join(backend, ".venv/bin/python"),
        ["-m", "tests.fakes.outliner_library", dataRoot],
        {
          cwd: backend,
          encoding: "utf8",
        },
      ),
    );
    try {
      await page.goto("/");
      const sidebar = page.locator("aside");
      await sidebar
        .getByRole("button", { name: `Expand ${seeded.root.name}`, exact: true })
        .click();
      await sidebar
        .getByRole("button", { name: `Expand ${seeded.folder.name}`, exact: true })
        .click();
      const more = sidebar.getByRole("button", { name: "Show more models" });
      for (let i = 0; i < 10; i++) {
        await expect(more).toHaveAttribute("aria-disabled", "false");
        await more.focus();
        await Promise.all([
          page.waitForResponse(
            (response) => new URL(response.url()).pathname === "/api/v1/outliner/entries",
          ),
          page.keyboard.press("Enter"),
        ]);
        if (i < 9) await expect(more).toHaveAttribute("aria-disabled", "false");
      }
      const target = sidebar.getByRole("treeitem", { name: seeded.target.name, exact: true });
      await expect(target).toBeVisible();
      await expect(more).toBeHidden();
      await target.press("Enter");
      await page
        .locator("#model-drawer")
        .getByRole("link", { name: "Open page", exact: true })
        .click();
      await expect(page).toHaveURL((url) => url.pathname === `/models/${seeded.target.id}`);

      await page.goto("/");
      await expect(target).toHaveCount(0);
      for (let i = 0; i < 10; i++) {
        await expect(more).toHaveAttribute("aria-disabled", "false");
        await Promise.all([
          page.waitForResponse(
            (response) => new URL(response.url()).pathname === "/api/v1/outliner/entries",
          ),
          more.click(),
        ]);
        if (i < 9) await expect(more).toHaveAttribute("aria-disabled", "false");
      }
      const destination = sidebar.getByRole("treeitem", {
        name: seeded.destination.name,
        exact: true,
      });
      await target.scrollIntoViewIfNeeded();
      const from = await target.boundingBox();
      if (!from) throw new Error("missing drag source");
      await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
      const beforeMove = await (
        await page.request.get(`/api/v1/models/${seeded.target.id}`)
      ).json();
      await page.mouse.down();
      await page.mouse.move(from.x + 10, from.y - 10, { steps: 4 });
      // Another editor changes the same Model after this gesture acquired its editing base.
      const concurrent = await page.request.patch(`/api/v1/models/${seeded.target.id}`, {
        headers: {
          "If-Match": `"model-${seeded.target.id}-e${beforeMove.edit_epoch}-v${beforeMove.edit_version}"`,
          "X-PrintStash-Edit-Contract": "conditional-v1",
        },
        data: { description: "Changed during the drag" },
      });
      expect(concurrent.status()).toBe(200);
      const reviewedVersion = (await concurrent.json()).edit_version;
      await destination.scrollIntoViewIfNeeded();
      const to = await destination.boundingBox();
      if (!to) throw new Error("missing drop destination");
      await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 10 });
      const conflictResponse = page.waitForResponse(
        (response) =>
          response.request().method() === "PATCH" &&
          new URL(response.url()).pathname === `/api/v1/models/${seeded.target.id}`,
      );
      await page.mouse.up();
      const rejected = await conflictResponse;
      expect(rejected.status()).toBe(412);
      expect(rejected.request().headers()["if-match"]).toBe(
        `"model-${seeded.target.id}-e${beforeMove.edit_epoch}-v${beforeMove.edit_version}"`,
      );
      const review = page.getByRole("dialog", { name: "Review model move" });
      await expect(
        review.getByText(`Move ${seeded.target.name} to ${seeded.destination.path}.`, {
          exact: true,
        }),
      ).toBeVisible();
      await review.getByRole("button", { name: "Review latest version" }).click();
      const retriedResponse = page.waitForResponse(
        (response) =>
          response.request().method() === "PATCH" &&
          new URL(response.url()).pathname === `/api/v1/models/${seeded.target.id}`,
      );
      await review.getByRole("button", { name: "Save my draft against this version" }).click();
      const retried = await retriedResponse;
      expect(retried.status()).toBe(200);
      expect(retried.request().headers()["if-match"]).toBe(
        `"model-${seeded.target.id}-e${beforeMove.edit_epoch}-v${reviewedVersion}"`,
      );
      await expect(review).not.toBeVisible();
      await expect
        .poll(async () => {
          const response = await page.request.get(`/api/v1/models/${seeded.target.id}`);
          return (await response.json()).collection;
        })
        .toBe(seeded.destination.path);

      // Search finds the relocated model even though its destination has never opened.
      await sidebar
        .getByRole("textbox", { name: "Filter collections", exact: true })
        .fill(seeded.target.name);
      await expect(
        sidebar.getByRole("button", { name: seeded.target.name, exact: true }),
      ).toBeVisible();
      await sidebar.getByTitle("Open location").click();
      await expect(page).toHaveURL(new RegExp(`c=${encodeURIComponent(seeded.destination.path)}`));
    } finally {
      expect(
        (
          await page.request.delete(`/api/v1/collections/${seeded.root.id}?recursive=true`)
        ).status(),
      ).toBe(204);
    }
  });
});
