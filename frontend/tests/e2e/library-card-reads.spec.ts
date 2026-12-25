/* What a screen of G-code cards asks the server for, counted in a real browser. */
import { expect, test } from "@playwright/test";
import { aCardRevision, aModel, aModelListItem, aRevision } from "../../src/test-support/factories";
import { useMockApi } from "./_setup";

useMockApi();

const MODELS = Array.from({ length: 100 }, (_, index) =>
  aModelListItem({
    id: 1000 + index,
    name: `Bracket ${index + 1}`,
    effective_role: "admin",
    gcode_file_count: 1,
  }),
);

test.describe("Library card reads", () => {
  test("reads a screen of G-code cards without reading any Model until one is opened", async ({
    page,
  }) => {
    const batches: number[][] = [];
    const single: string[] = [];
    await page.route("**/api/v1/models/browse?**", (route) =>
      route.fulfill({
        json: {
          items: MODELS.map((model) => ({ kind: "model", model })),
          total: MODELS.length,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        },
      }),
    );
    await page.route("**/api/v1/models/browse/card-revisions?**", (route) => {
      const ids = new URL(route.request().url()).searchParams.getAll("model_id").map(Number);
      batches.push(ids);
      return route.fulfill({
        json: { items: ids.map((id) => aCardRevision({ model_id: id, file_id: id })) },
      });
    });
    await page.route(/\/api\/v1\/models\/1\d{3}(\/print-jobs)?$/, (route) => {
      const { pathname } = new URL(route.request().url());
      single.push(pathname);
      const id = Number(pathname.split("/")[4]);
      return route.fulfill({
        json: pathname.endsWith("/print-jobs")
          ? []
          : aModel({
              id,
              name: `Bracket ${id - 999}`,
              files: [aRevision({ id, model_id: id, gcode_revision_number: 1 })],
            }),
      });
    });
    await page.goto("/");
    const cards = page.getByRole("main").getByRole("article");
    const revision = (name: string) =>
      cards.filter({ has: page.getByRole("link", { name, exact: true }) }).getByText("Rev 1");
    const unreadInView = () =>
      page.locator(".library-card-revision-line strong").evaluateAll(
        (lines) =>
          lines.filter((line) => {
            const { top, bottom } = line.getBoundingClientRect();
            return line.textContent === "Revision" && bottom > 0 && top < window.innerHeight;
          }).length,
      );
    await expect(revision("Bracket 1")).toBeVisible();

    await cards.first().hover({ position: { x: 4, y: 4 } });
    for (let step = 0; step < 60; step++) {
      if (await revision("Bracket 100").isVisible()) break;
      await page.mouse.wheel(0, 700);
      await expect.poll(unreadInView).toBe(0);
    }

    await expect(revision("Bracket 100")).toBeVisible();
    const read = batches.flat();
    expect(new Set(read).size).toBe(read.length);
    expect(batches.length).toBeLessThanOrEqual(25);
    expect(single.filter((path) => path.endsWith("/print-jobs"))).toEqual([]);
    expect(single.length).toBeLessThanOrEqual(2);

    await cards.getByRole("link", { name: "Bracket 100", exact: true }).click();
    await expect(page.locator("#model-drawer").getByRole("heading", { level: 2 })).toHaveText(
      "Bracket 100",
    );
    expect(single).toContain("/api/v1/models/1099");
  });
});
