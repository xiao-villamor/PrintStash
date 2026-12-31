/** Unified library groups multipart compositions without taking ownership of source Models. */
import { expect, test } from "@playwright/test";

import { useMockApi } from "./_setup";
import { aModelListItem } from "../../src/test-support/factories";
import { collapseNavigationSidebar } from "../e2e-real/util";
import type { LibraryBrowsePage } from "../../src/types/library-browse";
import type { MultipartModelCandidate, MultipartModelRead } from "../../src/types";

useMockApi();

const candidates: MultipartModelCandidate[] = [
  {
    id: 1,
    name: "skadis_kitchen-roll_screw",
    slug: "skadis-kitchen-roll-screw",
    thumbnail_url: null,
    source_file_count: 1,
    gcode_revision_count: 1,
    known_good_revision_count: 0,
    available: true,
  },
  {
    id: 2,
    name: "Desk base",
    slug: "desk-base",
    thumbnail_url: null,
    source_file_count: 1,
    gcode_revision_count: 2,
    known_good_revision_count: 0,
    available: true,
  },
  {
    id: 3,
    name: "Short handle",
    slug: "short-handle",
    thumbnail_url: null,
    source_file_count: 1,
    gcode_revision_count: 1,
    known_good_revision_count: 0,
    available: true,
  },
  {
    id: 4,
    name: "Long handle",
    slug: "long-handle",
    thumbnail_url: null,
    source_file_count: 1,
    gcode_revision_count: 3,
    known_good_revision_count: 0,
    available: true,
  },
];

const populatedMobileDetail: MultipartModelRead = {
  edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  edit_version: 1,
  id: 90,
  name: "broom_holder_vcd_base_25mm",
  slug: "broom-holder-vcd-base-25mm",
  description: "A multipart holder with a fixed base and an alternative body.",
  collection: "tetitas",
  collection_id: 1,
  collection_label: "Tetitas",
  part_count: 1,
  available_part_count: 1,
  model_count: 2,
  guide_count: 0,
  cover_model_id: 1,
  cover_image_url: null,
  cover_image_uploaded: false,
  cover_thumbnail_url: null,
  starred: false,
  member_model_ids: [1, 2],
  tags: ["demo"],
  effective_role: "admin",
  created_at: "2026-06-04T00:24:22.000000",
  updated_at: "2026-06-04T00:24:22.000000",
  parts: [
    {
      id: 1,
      name: "broom_holder_vcd_base_25mm",
      quantity: 1,
      sort_order: 0,
      models: candidates.slice(0, 2).map((candidate, index) => ({
        ...candidate,
        choice_id: index + 1,
      })),
    },
  ],
  guides: [],
};

test.describe("multipart models", () => {
  test("fits the pieces section within the space left by the collection tree", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.addInitScript(() => localStorage.setItem("ps-sidebar-width", "520"));
    await page.route("**/api/v1/multipart-models/90", (route) =>
      route.fulfill({ json: populatedMobileDetail }),
    );
    await page.goto("/multipart-models/90");
    const tree = page.getByRole("button", { name: "Toggle sidebar" });
    await expect(tree).toBeVisible();
    if ((await tree.getAttribute("aria-expanded")) === "false") await tree.click();
    const pieces = page.getByRole("region", { name: "Pieces to print" });
    const title = pieces.getByRole("heading", { name: "Pieces to print" });
    const edit = pieces.getByRole("button", { name: "Edit multipart set" });
    await expect(title).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    for (const width of [1024, 768, 412, 320]) {
      await page.setViewportSize({ width, height: 768 });
      await title.scrollIntoViewIfNeeded();
      expect(await pieces.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      const heading = (await title.boundingBox())!;
      const action = (await edit.boundingBox())!;
      expect(heading.x + heading.width <= action.x || heading.y + heading.height <= action.y).toBe(
        true,
      );
      expect(heading.height).toBeLessThan(30);
      expect(action.height).toBeGreaterThanOrEqual(44);
    }
    await edit.click();
    await page.setViewportSize({ width: 768, height: 1024 });
    const name = page.getByRole("textbox", { name: "Part name", exact: true });
    await name.scrollIntoViewIfNeeded();
    await expect(name).toBeInViewport({ ratio: 1 });
    expect((await name.boundingBox())!.width).toBeGreaterThan(180);
  });

  test("aligns the multipart overview with the header actions", async ({ page }) => {
    await page.route("**/api/v1/multipart-models/90", (route) =>
      route.fulfill({ json: populatedMobileDetail }),
    );
    await page.goto("/multipart-models/90");
    await collapseNavigationSidebar(page);
    const action = page.getByRole("link", { name: "Create build", exact: true });
    const details = page.getByRole("region", { name: "Set details", exact: true });
    await expect(action).toBeVisible();
    await expect(details).toBeVisible();

    const { x: actionX, width: actionWidth } = (await action.boundingBox())!;
    const { x: cardX, width: cardWidth } = (await details.boundingBox())!;
    expect(cardX + cardWidth).toBe(actionX + actionWidth);
  });

  test("contains scrolling in the populated desktop editor", async ({ page }) => {
    const parts = Array.from({ length: 24 }, (_, index) => ({
      ...populatedMobileDetail.parts[0],
      id: index + 1,
      name: `Part ${index + 1}`,
    }));
    await page.route("**/api/v1/multipart-models/90", (route) =>
      route.fulfill({ json: { ...populatedMobileDetail, parts, part_count: parts.length } }),
    );
    await page.goto("/multipart-models/90");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Edit multipart set" }).click();

    await expect.soft(page.getByRole("textbox", { name: "Name", exact: true })).toBeInViewport();
    const lastPart = page.getByRole("group", { name: "Part 24", exact: true });
    await lastPart.getByRole("button", { name: "Add variant" }).scrollIntoViewIfNeeded();
    await expect(lastPart.getByRole("button", { name: "Add variant" })).toBeInViewport();
    expect(
      await page.evaluate(() => {
        const documentPane = document.scrollingElement!;
        return documentPane.scrollHeight - documentPane.clientHeight;
      }),
    ).toBe(0);
  });

  for (const width of [320, 390]) {
    test(`keeps the complete multipart heading above actions at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.route("**/api/v1/multipart-models/90", (route) =>
        route.fulfill({ json: populatedMobileDetail }),
      );
      await page.goto("/multipart-models/90");
      const heading = page.getByRole("heading", {
        name: populatedMobileDetail.name,
        level: 1,
        exact: true,
      });
      await expect(heading).toBeVisible();
      expect(await heading.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(
        true,
      );
      const title = await heading.boundingBox();
      const edit = await page.getByRole("button", { name: "Edit multipart set" }).boundingBox();
      const create = await page.getByRole("link", { name: "Create build" }).boundingBox();
      expect(edit!.y).toBeGreaterThan(title!.y + title!.height);
      expect(create!.y).toBeGreaterThan(title!.y + title!.height);
      expect(edit!.x + edit!.width).toBeLessThanOrEqual(width);
    });
  }

  for (const width of [1280, 1440]) {
    for (const { label, name } of [
      { label: "short", name: "Audit Benchy" },
      {
        label: "two-line",
        name: "An unusually long accessory bracket for the workshop",
      },
    ]) {
      test(`keeps a ${label} member name readable with revision metadata at ${width}px`, async ({
        page,
      }) => {
        await page.setViewportSize({ width, height: 1000 });
        await page.route("**/api/v1/multipart-models/90", (route) =>
          route.fulfill({
            json: {
              ...populatedMobileDetail,
              part_count: 1,
              available_part_count: 1,
              model_count: 1,
              parts: [
                {
                  ...populatedMobileDetail.parts[0],
                  models: [{ ...candidates[0], name, choice_id: 1 }],
                },
              ],
            },
          }),
        );
        await page.goto("/multipart-models/90");
        const member = page
          .getByRole("region", { name: "Pieces to print" })
          .getByRole("link", { name: `${name} 1 source file · 1 G-code revision`, exact: true });
        const title = member.getByText(name, { exact: true });
        await expect(title).toBeVisible();
        expect(await title.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(
          true,
        );
        const box = await member.boundingBox();
        const metadata = await member
          .getByText("1 source file · 1 G-code revision", { exact: true })
          .boundingBox();
        expect(metadata!.y + metadata!.height).toBeLessThanOrEqual(box!.y + box!.height);
        expect(box!.x + box!.width).toBeLessThanOrEqual(width);
      });
    }
  }

  test("reviews a conflicting composition before saving the preserved draft", async ({ page }) => {
    let detail = { ...populatedMobileDetail };
    const versions: (string | undefined)[] = [];
    await page.route("**/api/v1/multipart-models/90", async (route) => {
      const request = route.request();
      if (request.method() === "GET") {
        await route.fulfill({ json: detail });
        return;
      }
      if (request.method() !== "PUT") {
        await route.continue();
        return;
      }
      const headers = await request.allHeaders();
      versions.push(headers["if-match"]);
      expect(headers["x-printstash-edit-contract"]).toBe("conditional-v1");
      if (versions.length === 1) {
        detail = { ...detail, name: "Other editor's composition", edit_version: 7 };
        await route.fulfill({ status: 412, json: { detail: "edit_conflict" } });
      } else {
        detail = { ...detail, name: "My composition", edit_version: 9 };
        await route.fulfill({ json: detail });
      }
    });
    await page.goto("/multipart-models/90");
    await page.getByRole("button", { name: "Edit multipart set" }).click();
    await page.getByRole("textbox", { name: "Name", exact: true }).fill("My composition");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByRole("textbox", { name: "Name", exact: true })).toHaveValue(
      "My composition",
    );
    await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await page.getByRole("button", { name: "Review latest version" }).click();
    await expect(page.getByRole("dialog", { name: "Latest saved version" })).toContainText(
      "Other editor's composition",
    );
    expect(versions).toEqual(['"multipart-90-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
    await page.getByRole("button", { name: "Save my draft against this version" }).click();
    await expect(page.getByRole("button", { name: "Edit multipart set" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "My composition", exact: true })).toBeVisible();
    expect(versions).toEqual([
      '"multipart-90-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"',
      '"multipart-90-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v7"',
    ]);
  });

  test("keeps populated editor controls in the mobile flow", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/v1/multipart-models/90", async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({ json: populatedMobileDetail });
        return;
      }
      await route.continue();
    });

    await page.goto("/multipart-models/90");
    await page.getByRole("button", { name: "Edit multipart set" }).click();

    const addVariant = page.getByRole("button", { name: "Add variant" });
    const saveChanges = page.getByRole("button", { name: "Save changes" });
    const controls = [
      addVariant,
      page.getByRole("textbox", { name: "Name", exact: true }),
      saveChanges,
    ];
    const bounds = await Promise.all(controls.map((control) => control.boundingBox()));
    const horizontalOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    const partOverflow = await page
      .getByRole("group", { name: "broom_holder_vcd_base_25mm" })
      .evaluate((part) => part.scrollWidth - part.clientWidth);
    const [saveBox, guidesBox] = await Promise.all([
      page.getByRole("button", { name: "Save changes" }).boundingBox(),
      page
        .getByRole("heading", { name: "Guides", exact: true })
        .locator("xpath=ancestor::section[1]")
        .boundingBox(),
    ]);

    expect(horizontalOverflow).toBeLessThanOrEqual(0);
    expect(partOverflow).toBeLessThanOrEqual(0);
    for (const box of bounds) {
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(390);
    }
    expect((await addVariant.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    expect((await saveChanges.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    expect(saveBox).not.toBeNull();
    expect(guidesBox).not.toBeNull();
    // Save stays above the long editor; scrolling back reaches the same control.
    expect(saveBox!.y).toBeLessThan(guidesBox!.y);
    await saveChanges.scrollIntoViewIfNeeded();
    await expect(saveChanges).toBeInViewport();
  });

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 390, height: 844 },
  ]) {
    test(`keeps the buttons of a new set in view while parts are added at ${viewport.width}px`, async ({
      page,
    }) => {
      const items = Array.from({ length: 24 }, (_, index) =>
        aModelListItem({
          id: index + 100,
          name: `Gauge for the left arm of the office chair, size ${index + 1}`,
        }),
      );
      await page.route("**/api/v1/models/page?**", (route) =>
        route.fulfill({ json: { items, total: items.length, next_cursor: null } }),
      );
      await page.setViewportSize({ width: 1920, height: 1080 });
      await page.goto("/");
      await page
        .getByRole("main")
        .getByRole("button", { name: "New multipart set", exact: true })
        .click();
      await page.setViewportSize(viewport);
      const dialog = page.getByRole("dialog", { name: "New multipart set", exact: true });
      const create = dialog.getByRole("button", { name: "Create multipart set" });
      const parts = dialog.getByRole("region", { name: "Parts in this set" });
      await dialog.getByLabel("Name", { exact: true }).fill("Office chair");
      await dialog.getByRole("button", { name: items[0].name, exact: true }).click();
      await expect(parts.getByText("1 of 100")).toBeVisible();
      const [one, single] = [await dialog.boundingBox(), await parts.boundingBox()];
      await dialog.getByRole("button", { name: "Select this page" }).click();
      await expect(parts.getByText("24 of 100")).toBeVisible();
      expect((await dialog.boundingBox())!.height).toBe(one!.height);
      expect((await parts.boundingBox())!.height).toBe(single!.height);
      await dialog.getByLabel("Description").fill("Print two of each. ".repeat(80));
      await expect(create).toBeInViewport({ ratio: 1 });
      await expect(create).toBeEnabled();
    });
  }

  test("preserves Models while creating fixed parts with alternatives", async ({ page }) => {
    let savedPayload: {
      name: string;
      description: string | null;
      collection_id: number | null;
      cover_model_id: number | null;
      cover_image_url: string | null;
      parts: Array<{ name: string; choices: Array<{ model_id: number; choice_id?: number }> }>;
    } | null = null;
    let detail: MultipartModelRead = {
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 1,
      id: 90,
      name: "Desk organiser",
      slug: "desk-organiser",
      description: "A complete desk organiser",
      collection: null,
      collection_id: null,
      collection_label: null,
      part_count: 0,
      available_part_count: 0,
      model_count: 0,
      guide_count: 0,
      cover_model_id: null,
      cover_image_url: null,
      cover_image_uploaded: false,
      cover_thumbnail_url: null,
      starred: false,
      member_model_ids: [],
      tags: [],
      effective_role: "admin",
      created_at: "2026-06-04T00:24:22.000000",
      updated_at: "2026-06-04T00:24:22.000000",
      parts: [],
      guides: [],
    };

    // The Library now reads one server-ordered browse projection. Keep this
    // scenario's created aggregate in that projection as well as its detail.
    await page.route("**/api/v1/models/browse?**", async (route) => {
      const response = await route.fetch();
      // SAFETY: the mock server implements the LibraryBrowsePage wire contract.
      const browse = (await response.json()) as LibraryBrowsePage;
      const added =
        detail.part_count > 0 ? [{ kind: "multipart" as const, multipart: detail }] : [];
      await route.fulfill({
        response,
        json: { ...browse, items: [...browse.items, ...added], total: browse.total + added.length },
      });
    });

    await page.route("**/api/v1/multipart-models**", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.pathname === "/api/v1/multipart-models" && request.method() === "GET") {
        await route.fulfill({ json: detail.part_count ? [detail] : [] });
        return;
      }
      if (url.pathname === "/api/v1/multipart-models" && request.method() === "POST") {
        // SAFETY: the browser sends this exact JSON shape from NewMultipartModelModal.
        const payload = request.postDataJSON() as {
          name: string;
          description: string | null;
          collection_id: number | null;
          parts: Array<{ name: string; choices: Array<{ model_id: number }> }>;
        };
        detail = {
          ...detail,
          name: payload.name,
          description: payload.description,
          collection_id: payload.collection_id,
          collection: payload.collection_id === 1 ? "maraio" : null,
          part_count: payload.parts.length,
          model_count: payload.parts.length,
          parts: payload.parts.map((part, index) => ({
            id: index + 1,
            name: part.name,
            quantity: 1,
            sort_order: index,
            models: part.choices.map((choice, choiceIndex) => ({
              ...candidates.find((candidate) => candidate.id === choice.model_id)!,
              choice_id: choiceIndex + 1,
            })),
          })),
        };
        await route.fulfill({ json: detail });
        return;
      }
      if (url.pathname === "/api/v1/multipart-models/90/candidates") {
        await route.fulfill({ json: candidates });
        return;
      }
      if (url.pathname === "/api/v1/multipart-models/90" && request.method() === "GET") {
        await route.fulfill({ json: detail });
        return;
      }
      if (url.pathname === "/api/v1/multipart-models/90" && request.method() === "PUT") {
        // SAFETY: the browser sends the typed atomic MultipartPartsWrite payload.
        const payload = request.postDataJSON() as {
          name: string;
          description: string | null;
          collection_id: number | null;
          cover_model_id: number | null;
          cover_image_url: string | null;
          parts: Array<{
            name: string;
            choices: Array<{ model_id: number; choice_id?: number }>;
          }>;
        };
        savedPayload = payload;
        detail = {
          ...detail,
          edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          edit_version: detail.edit_version + 1,
          name: payload.name,
          description: payload.description,
          collection_id: payload.collection_id,
          collection: payload.collection_id === 1 ? "maraio" : null,
          cover_model_id: payload.cover_model_id,
          cover_image_url: payload.cover_image_url,
          cover_thumbnail_url: payload.cover_image_url,
          parts: payload.parts.map((part, index) => ({
            id: index + 1,
            name: part.name,
            quantity: 1,
            sort_order: index,
            models: part.choices.map((choice, choiceIndex) => ({
              ...candidates.find((candidate) => candidate.id === choice.model_id)!,
              choice_id: choice.choice_id ?? choiceIndex + 1,
            })),
          })),
          part_count: payload.parts.length,
          model_count: payload.parts.reduce((count, part) => count + part.choices.length, 0),
          member_model_ids: [
            ...new Set(
              payload.parts.flatMap((part) => part.choices.map((choice) => choice.model_id)),
            ),
          ],
        };
        await route.fulfill({ json: detail });
        return;
      }
      if (url.pathname === "/api/v1/multipart-models/90" && request.method() === "DELETE") {
        detail = { ...detail, part_count: 0, model_count: 0 };
        await route.fulfill({ status: 204 });
        return;
      }
      await route.continue();
    });

    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    await page
      .getByRole("main")
      .getByRole("button", { name: "New multipart set", exact: true })
      .click();
    await expect(page.getByRole("region", { name: "Parts in this set" })).toBeVisible();
    await page.getByLabel("Name", { exact: true }).fill("Desk organiser");
    await page.getByLabel("Description").fill("A complete desk organiser");
    await page.getByRole("button", { name: "Collection", exact: true }).click();
    await page.getByRole("option", { name: /maraio/ }).click();
    const create = page.getByRole("button", { name: "Create multipart set" });
    await expect(create).toBeDisabled();
    await expect(page.getByText("Pick at least one model.")).toBeVisible();
    await page.getByRole("button", { name: "skadis_kitchen-roll_screw", exact: true }).click();
    await create.click();

    await expect(page.getByRole("heading", { name: "Desk organiser" })).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    const horizontalOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(horizontalOverflow).toBeLessThanOrEqual(0);
    await page.getByRole("button", { name: "Edit multipart set" }).click();
    await page.getByRole("button", { name: "Add another part" }).click();
    await page.getByRole("button", { name: /Desk base/ }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Add parts (1)", exact: true })
      .click();
    await page.getByRole("button", { name: "Add another part" }).click();
    await page.getByRole("button", { name: /Short handle/ }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Add parts (1)", exact: true })
      .click();
    await page.locator("fieldset").nth(2).getByRole("button", { name: "Add variant" }).click();
    await page.getByRole("button", { name: /Long handle/ }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Add variants (1)", exact: true })
      .click();
    await page
      .getByRole("textbox", { name: "Or use an image URL" })
      .fill("https://images.example.test/desk-organiser.webp");
    await page.getByRole("button", { name: "Save changes" }).click();

    await expect(page.getByText("Changes saved")).toBeVisible();
    expect(savedPayload).toMatchObject({
      collection_id: 1,
      cover_image_url: "https://images.example.test/desk-organiser.webp",
      parts: [
        { name: "skadis_kitchen-roll_screw", choices: [{ model_id: 1 }] },
        { name: "Part 2", choices: [{ model_id: 2 }] },
        { name: "Part 3", choices: [{ model_id: 3 }, { model_id: 4 }] },
      ],
    });
    await expect(page.getByText("Choose one").first()).toBeVisible();
    await page.getByRole("button", { name: "Edit multipart set" }).click();
    await page.getByLabel("Description").fill("Print the base before attaching the handle.");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect
      .poll(() => savedPayload)
      .toMatchObject({
        collection_id: 1,
        description: "Print the base before attaching the handle.",
      });
    await expect(page.getByText("Print the base before attaching the handle.")).toBeVisible();
    const cardDimensions = await page.getByRole("link", { name: /Desk base/ }).evaluate((card) => {
      const bounds = card.getBoundingClientRect();
      return { height: bounds.height, width: bounds.width };
    });
    expect(cardDimensions.height).toBeGreaterThanOrEqual(44);
    expect(cardDimensions.width).toBeLessThanOrEqual(390);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole("button", { name: "Edit multipart set" })).toBeVisible();
    await expect(page.getByRole("link", { name: /Desk base/ })).toBeVisible();
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto("/?c=maraio&type=multipart");
    await expect(page.getByRole("heading", { name: "maraio" })).toBeVisible();
    await expect(page).toHaveURL((url) => url.searchParams.get("type") === "multipart");
    await expect(page.getByRole("link", { name: /Desk organiser/ })).toBeVisible();
    const setCardDimensions = await page
      .getByRole("link", { name: /Desk organiser/ })
      .evaluate((card) => {
        const bounds = card.getBoundingClientRect();
        return { height: bounds.height, width: bounds.width };
      });
    expect(setCardDimensions.height).toBeGreaterThan(100);
    await page.goto("/?c=maraio&type=all");
    const main = page.getByRole("main");
    const model = main.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
    const set = main.getByRole("link", { name: /Desk organiser/ });
    await expect(model).toBeVisible();
    await expect(set).toBeVisible();
    const [modelWidth, setWidth] = await Promise.all(
      [model, set].map((link) =>
        link.evaluate((node) => node.closest("article")!.getBoundingClientRect().width),
      ),
    );
    expect(setWidth).toBeCloseTo(modelWidth, 0);

    await page.goto("/multipart-models/90");
    await page.getByRole("button", { name: "Move to Trash", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText(
      "models, files, revisions and guides stay",
    );
    await page.getByRole("dialog").getByRole("button", { name: "Move to Trash" }).click();
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/" &&
        url.searchParams.get("c") === "maraio" &&
        url.searchParams.get("cid") === "1" &&
        url.searchParams.get("type") === "all" &&
        url.searchParams.get("sort") === "date-desc",
    );
    await expect(
      page.getByRole("main").getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
  });
});
