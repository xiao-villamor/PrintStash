/*
 * The settings route: deep links, and the three things it hands out.
 *
 * Sections are deep-linkable and preserve navigation state, which matters because
 * every support answer about PrintStash is a link to a settings section — one that
 * lands on the overview instead is an answer that does not work.
 *
 * The extension setup package and the pairing code are both credentials with a
 * lifetime. The package is one-time and the code is temporary; a UI that
 * re-displays either turns a short-lived secret into a long-lived one sitting on
 * a screen.
 *
 * Preview settings queue image recreation rather than applying silently, since
 * changing quality invalidates every thumbnail in the library. And the release
 * warning is the only thing telling a self-hoster they are running something old.
 * Backup source identities are deliberately opaque and may be wider than prose;
 * the restore warning must keep them inside its confirmation dialog.
 */
import type { McpAccessRead } from "../../src/lib/api/mcp-access";
import { expect, test } from "@playwright/test";

import { useMockApi } from "./_setup";
import { collapseNavigationSidebar } from "../e2e-real/util";

useMockApi();

const accessibleGpu = {
  mode: "auto",
  device: {
    identity: "gpu-0",
    name: "NVIDIA GeForce RTX 4070",
    vendor_id: 4318,
    device_id: 10118,
    driver: "560.35.03",
    backend: "Vulkan",
  },
  capabilities: [
    { operation: "render", available: true, reason: "ready" },
    { operation: "dense", available: false, reason: "unqualified" },
    { operation: "sparse", available: false, reason: "unqualified" },
  ],
  budget_bytes: 1073741824,
  reserved_bytes: 268435456,
  resident_entries: 2,
  queue_depth: 1,
  completed: 42,
  fallbacks: 3,
  cold_start_seconds: 1.2,
};

test.describe("settings route", () => {
  test("keeps Settings navigation fixed when Appearance scrolls", async ({ page }) => {
    await page.goto("/settings?section=design");
    await collapseNavigationSidebar(page);
    const navigation = page.getByRole("navigation", { name: "Settings sections" });
    const title = page.getByRole("heading", { name: "Appearance", level: 1 });
    const content = page.locator(".settings-main");
    await expect(page.getByRole("group", { name: "Model card metrics" })).toBeVisible();
    const originalNav = await navigation.boundingBox();
    const originalTitle = await title.boundingBox();

    await content.hover({ position: { x: 160, y: 150 } });
    await page.mouse.wheel(0, 480);

    await expect.poll(() => content.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    expect(await navigation.boundingBox()).toEqual(originalNav);
    expect(await title.boundingBox()).toEqual(originalTitle);
  });

  test("scrolls the Settings options independently in a short desktop window", async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: 1920, height: 800 });
    await page.goto("/settings?section=design");
    await collapseNavigationSidebar(page);

    const navigation = page.getByRole("navigation", { name: "Settings sections" });
    const search = navigation.getByRole("searchbox", { name: "Search settings" });
    const back = navigation.getByRole("button", { name: "Back to library" });
    const about = navigation.getByRole("button", { name: "About", exact: true });
    const content = page.locator(".settings-main");
    await expect(search).toBeInViewport();
    await expect(about).not.toBeInViewport();
    const originalSearch = await search.boundingBox();
    const originalBack = await back.boundingBox();
    const originalContentScroll = await content.evaluate((element) => element.scrollTop);

    await navigation.getByRole("button", { name: "Library sources", exact: true }).hover();
    await page.mouse.wheel(0, 650);

    await expect(about).toBeInViewport({ ratio: 1 });
    await expect(navigation.locator(".settings-nav-options")).toHaveCSS("scrollbar-width", "none");
    expect(await search.boundingBox()).toEqual(originalSearch);
    expect(await back.boundingBox()).toEqual(originalBack);
    expect(await content.evaluate((element) => element.scrollTop)).toBe(originalContentScroll);
    await page.screenshot({ path: testInfo.outputPath("settings-options-scrolled.png") });
    await about.click();
    await expect(page).toHaveURL(/section=about/);
  });

  test("keeps the active settings section visible at the bottom of the overview", async ({
    page,
  }, testInfo) => {
    await page.goto("/settings?section=overview");
    const toggle = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await toggle.getAttribute("aria-expanded")) === "true") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");

    const index = page.getByRole("complementary", { name: "On this page" });
    await index.getByRole("link", { name: "Move or export your library" }).click();
    await expect(
      page.getByRole("heading", { name: "Move or export your library" }),
    ).toBeInViewport();

    const crumbs = page.getByRole("navigation", { name: "Breadcrumbs" });
    await expect(crumbs.locator("[aria-current=page]")).toHaveText("Overview");
    await expect(crumbs).toBeInViewport();
    expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(1080);

    const scrollbar = await page.locator(".settings-main").evaluate((element) => {
      const track = getComputedStyle(element, "::-webkit-scrollbar-track");
      const thumb = getComputedStyle(element, "::-webkit-scrollbar-thumb");
      const width = getComputedStyle(element, "::-webkit-scrollbar").width;
      return {
        gap: getComputedStyle(element).paddingInlineEnd,
        arrows: getComputedStyle(element, "::-webkit-scrollbar-button").display,
        thumbWidth: parseFloat(width) - 2 * parseFloat(thumb.borderInlineStartWidth),
        trackHeight: Math.round(
          element.getBoundingClientRect().height - 2 * parseFloat(track.marginBlockStart),
        ),
      };
    });
    expect(scrollbar).toEqual({ gap: "8px", arrows: "none", thumbWidth: 4, trackHeight: 144 });
    await page.screenshot({ path: testInfo.outputPath("overview-scrollbar.png") });
  });

  test("aligns the Overview summary groups", async ({ page }, testInfo) => {
    await page.goto("/settings?section=overview");
    await collapseNavigationSidebar(page);
    const safety = page.getByRole("group", { name: "Data safety", exact: true });
    const system = page.getByRole("group", { name: "System", exact: true });
    await expect(safety.getByRole("button", { name: /^Last backup/ })).toBeVisible();
    await expect(system.getByText("Library", { exact: true })).toBeVisible();
    const boxOf = async (group: typeof safety) => (await group.boundingBox())!;
    const [left, right] = [await boxOf(safety), await boxOf(system)];
    expect(left.x + left.width).toBeLessThan(right.x);
    expect(left.y).toBeCloseTo(right.y);

    const systemRows = await system.locator("dl > div").evaluateAll((rows) =>
      rows.map((row) => {
        const label = row.querySelector("dt")!.getBoundingClientRect();
        const value = row.querySelector("dd")!.getBoundingClientRect();
        return { labelX: label.x, labelY: label.y, valueY: value.y, gap: value.x - label.right };
      }),
    );
    expect(systemRows).toHaveLength(4);
    for (const row of systemRows) {
      expect(row.labelX).toBe(systemRows[0].labelX);
      expect(row.labelY).toBeCloseTo(row.valueY, 0);
      expect(row.gap).toBeGreaterThanOrEqual(16);
    }

    const metadata = page.getByRole("button", { name: "JSON", exact: true });
    await metadata.scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath("overview-aligned.png") });
  });

  test("selects Settings values from the shared menu", async ({ page }) => {
    await page.goto("/settings?section=design");
    const currency = page.getByRole("combobox", { name: "Display currency", exact: true });
    await expect(currency).toBeEnabled();
    const style = await currency.evaluate((select) => {
      const picker = getComputedStyle(select, "::picker(select)");
      const chosen = select.querySelector("option:checked");
      return {
        appearance: getComputedStyle(select).appearance,
        pickerRadius: picker.borderTopLeftRadius,
        chosenBackground: chosen ? getComputedStyle(chosen).backgroundColor : null,
      };
    });
    expect(style.appearance).toBe("base-select");
    expect(style.pickerRadius).toBe("8px");
    expect(style.chosenBackground).not.toBe("rgba(0, 0, 0, 0)");
    await expect(currency).not.toHaveCSS("border-top-color", "rgba(0, 0, 0, 0)");

    await currency.click();
    await currency.locator('option[value="EUR"]').click();
    await expect(currency).toHaveValue("EUR");
  });

  test("keeps the migration backup selector disabled without backups", async ({ page }) => {
    await page.route("**/api/v1/backups/sources", (route) => route.fulfill({ json: [] }));
    await page.goto("/settings?section=storage");
    await page.getByRole("button", { name: "Plan the move" }).click();
    const backups = page.getByRole("combobox", { name: "Recent backup" });

    await expect(backups).toBeDisabled();
    await expect(backups).not.toHaveCSS("border-top-color", "rgba(0, 0, 0, 0)");
    await expect(backups).toHaveCSS("opacity", "0.5");
  });

  test("rejects a stale configuration write in the browser fake", async ({ request }) => {
    const before = await (await request.get("/api/v1/config")).json();
    const headers = {
      "If-Match": `"vault-config-e${before.edit_epoch}-v${before.edit_version}"`,
      "X-PrintStash-Edit-Contract": "conditional-v1",
    };
    const first = await request.put("/api/v1/config", { headers, data: { currency: "EUR" } });
    expect(first.status()).toBe(200);
    expect((await first.json()).edit_version).toBe(before.edit_version + 1);
    const stale = await request.put("/api/v1/config", { headers, data: { currency: "GBP" } });
    expect(stale.status()).toBe(412);
    expect((await (await request.get("/api/v1/config")).json()).currency).toBe("EUR");
  });
  test("the GPU section tells an administrator whether the API can reach a GPU", async ({
    page,
  }) => {
    await page.route("**/api/v1/system/compute", (route) => route.fulfill({ json: accessibleGpu }));
    await page.goto("/settings?section=gpu");
    const card = page.getByRole("group", { name: "GPU in the server" });
    await expect(card.getByText("GPU found")).toBeVisible();
    await expect(card.getByText("NVIDIA GeForce RTX 4070")).toBeVisible();
    await expect(card.getByText("256 MB of 1 GB in use")).toBeVisible();
  });
  test("the GPU answer is kept until an administrator checks again", async ({ page }) => {
    let probes = 0;
    await page.route("**/api/v1/system/compute", (route) => {
      probes += 1;
      return route.fulfill({ json: accessibleGpu });
    });
    await page.goto("/settings?section=gpu");
    const card = page.getByRole("group", { name: "GPU in the server" });
    await expect(card.getByText("GPU found")).toBeVisible();
    // Dev StrictMode aborts and repeats the first read, so count from here.
    const answered = probes;

    await page.getByRole("button", { name: "About" }).click();
    await expect(page.getByRole("heading", { name: "Latest changes" })).toBeVisible();
    await page.getByRole("button", { name: "GPU & rendering", exact: true }).click();
    await expect(card.getByText("GPU found")).toBeVisible();
    expect(probes).toBe(answered);

    await card.getByRole("button", { name: "Check again" }).click();
    await expect.poll(() => probes).toBe(answered + 1);
  });
  for (const theme of ["light", "dark"] as const) {
    test(`keeps field surfaces consistent in ${theme} mode`, async ({ page }, testInfo) => {
      await page.addInitScript((value) => localStorage.setItem("printstash.theme", value), theme);
      await page.goto("/settings?section=design");
      await collapseNavigationSidebar(page);
      const dropdowns = [
        page.getByRole("combobox", { name: "Display currency", exact: true }),
        page.getByRole("combobox", { name: "Metric 1", exact: true }),
        page.getByRole("combobox", { name: "Metric 2", exact: true }),
        page.getByRole("combobox", { name: "Metric 3", exact: true }),
      ];
      async function checkField(field: (typeof dropdowns)[number]) {
        const { actual, expected } = await field.evaluate((element) => {
          const style = getComputedStyle(element);
          const hex = (color: string) => {
            const canvas = document.createElement("canvas").getContext("2d")!;
            canvas.fillStyle = color;
            return canvas.fillStyle;
          };
          return {
            actual: [style.backgroundColor, style.borderTopColor].map(hex),
            expected: ["--field-surface", "--field-edge"].map((role) =>
              hex(style.getPropertyValue(role).trim()),
            ),
          };
        });
        expect(actual).toEqual(expected);
      }

      await expect(dropdowns[0]).toBeEnabled();
      await page
        .getByRole("article", { name: "Example bracket", exact: true })
        .evaluate((element) => element.scrollIntoView({ block: "center" }));
      await page.screenshot({ path: testInfo.outputPath(`appearance-${theme}.png`) });
      for (const dropdown of dropdowns) {
        await checkField(dropdown);
      }

      await page.goto("/settings?section=sso");
      const issuer = page.getByLabel("Issuer URL", { exact: true });
      await expect(issuer).toBeEnabled();
      await page.screenshot({ path: testInfo.outputPath(`sso-${theme}.png`) });
      await checkField(issuer);
      await checkField(page.getByLabel("Client secret", { exact: true }));

      await page.goto("/printers");
      await page.getByRole("button", { name: "Add printer", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Add printer", exact: true });
      await checkField(dialog.getByLabel("Notes (optional)", { exact: true }));
    });
  }

  test("persists a conditional preference in the browser fake", async ({ page }) => {
    await page.goto("/settings?section=design");
    const input = page.getByLabel("Display currency");
    await expect(input).toBeEnabled();
    const saved = page.waitForResponse(
      (response) =>
        response.url().endsWith("/api/v1/config") && response.request().method() === "PUT",
    );
    await input.selectOption("EUR");
    const receipt = await saved;
    expect(receipt.status()).toBe(200);
    expect(receipt.request().headers()["x-printstash-edit-contract"]).toBe("conditional-v1");
    await page.reload();
    await expect(page.getByLabel("Display currency")).toHaveValue("EUR");
  });
  test("scheduled backup progress appears in Tasks", async ({ page }) => {
    const now = "2026-01-01T00:00:00Z";
    await page.route("**/api/v1/jobs**", async (route) => {
      if (new URL(route.request().url()).pathname !== "/api/v1/jobs") {
        await route.continue();
        return;
      }
      await route.fulfill({
        json: [
          {
            job_id: "scheduled-backup-1",
            kind: "backups.automatic",
            state: "running",
            priority: "backfill",
            attempts: 1,
            resubmits: 0,
            model_id: null,
            file_id: null,
            error: null,
            retryable: false,
            created_at: now,
            updated_at: now,
            started_at: now,
            finished_at: null,
            committed_at: null,
            step: 1,
            total_steps: 1,
            label: "Automatic backups",
            progress: null,
            result: null,
            stage: "archiving",
            current_item: null,
            processed: 4,
            total: 10,
            succeeded: 0,
            deduplicated: 0,
            skipped: 0,
            failed: 0,
            completion: null,
            failed_items: [],
          },
        ],
      });
    });
    await page.goto("/settings?section=backup");

    await expect(
      page
        .getByRole("navigation", { name: "Settings sections" })
        .getByRole("button", { name: "Notifications", exact: true }),
    ).toBeVisible();
    await page
      .getByRole("banner")
      .getByRole("button", { name: /^Notifications(?:,|$)/ })
      .click();

    const tasks = page.getByRole("dialog", { name: "Notifications", exact: true });
    await expect(
      tasks.getByText("Archiving 4 of 10 files · continues in background"),
    ).toBeVisible();
  });

  test("Trash has one workspace with an aligned selection header", async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem("printstash.theme", "dark"));
    await page.goto("/settings?section=about");
    await expect(page.getByRole("heading", { name: "Latest changes" })).toBeVisible();
    const duplicate = page.getByRole("button", { name: "Trash", exact: true });
    const duplicates = await duplicate.count();

    await page.goto("/settings?section=trash&view=settings");
    await collapseNavigationSidebar(page);
    await expect(page.getByText("Known model storage: 1.5 MB")).toBeVisible();
    await expect(page.getByText("1 deleted item")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("trash.png") });
    expect(duplicates).toBe(0);
    await expect(page.getByRole("button", { name: "Open Trash", exact: true })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Trash", exact: true })).toHaveAttribute(
      "aria-current",
      "page",
    );
    await expect(page.getByLabel("Keep deleted items for")).toBeVisible();

    const panel = page.getByRole("region", { name: "Deleted items" });
    const toolbar = panel.getByRole("group", { name: "Trash selection" });
    const selectAll = toolbar.getByRole("checkbox", { name: "Select all deleted items" });
    const selectRow = panel.getByRole("checkbox", { name: /Select deleted model/ });
    await expect(selectRow).toBeVisible();
    const frame = await panel.boundingBox();
    const bar = await toolbar.boundingBox();
    const header = await selectAll.boundingBox();
    const row = await selectRow.boundingBox();
    if (!frame || !bar || !header || !row) throw new Error("Trash selection geometry is missing");
    expect(bar.x - frame.x).toBe(1);
    expect(bar.y - frame.y).toBe(1);
    expect(header.x).toBe(row.x);
  });

  test("discovers an exact legacy S3 source for adoption", async ({ page }) => {
    await page.goto("/settings?section=backup");

    await expect(page.getByText("nexus3d-backups/legacy-2025.tar.gz")).toBeVisible();
    await expect(page.getByText(/SHA-256 a{16}/)).toBeVisible();

    await page.getByRole("button", { name: "Add to your backups" }).click();
    const dialog = page.getByRole("dialog", { name: "Add this cloud backup to your list?" });
    await expect(dialog).toContainText("nexus3d-backups/legacy-2025.tar.gz");
    await expect(dialog).toContainText("a".repeat(16));

    const request = page.waitForRequest((candidate) => {
      const url = new URL(candidate.url());
      return (
        candidate.method() === "POST" &&
        url.pathname === "/api/v1/backups/adopt-s3" &&
        url.searchParams.get("key") === "nexus3d-backups/legacy-2025.tar.gz" &&
        url.searchParams.get("source_ref") === "s3-legacy-source" &&
        url.searchParams.get("expected_archive_sha256") === "a".repeat(64)
      );
    });
    await dialog.getByRole("button", { name: "Add to your backups" }).click();
    await request;
    await expect(page.getByRole("button", { name: "Add to your backups" })).toHaveCount(0);
    await page
      .getByRole("table", { name: "Your backups" })
      .getByRole("button", { name: /^More actions for / })
      .click();
    await page.getByRole("menuitem", { name: "Details", exact: true }).click();
    const details = page.getByRole("dialog");
    await expect(details.getByText("nexus3d-backups/legacy-2025.tar.gz")).toBeVisible();
    await expect(details.getByText(/^provider-legacy-/)).toBeVisible();
  });

  test("contains long backup metadata within the restore dialog", async ({ page }) => {
    await page.route("**/api/v1/backups/sources", async (route) => {
      await route.fulfill({
        json: [
          {
            backup_id: "2026-01-01T000000Z",
            created_at: "2026-01-01T00:00:00Z",
            size_bytes: 4096,
            file_count: 12,
            storage_backend: "local",
            app_version: "0.14.0",
            location: "local",
            source_ref: "9".repeat(64),
            namespace: "backup/data/backups",
            archive_sha256: "a".repeat(64),
            canonical: true,
            precedence: 1,
          },
        ],
      });
    });
    await page.goto("/settings?section=backup");
    await page.getByRole("button", { name: "Restore", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Restore backup?" });
    const description = dialog.getByText(/^PrintStash goes back to how it was on/);
    await expect(description).toBeVisible();

    const overflow = await dialog.evaluate((element) => element.scrollWidth - element.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    await page.setViewportSize({ width: 360, height: 740 });
    const narrowOverflow = await dialog.evaluate(
      (element) => element.scrollWidth - element.clientWidth,
    );
    expect(narrowOverflow).toBeLessThanOrEqual(0);
  });

  test("expired trash requires a durable preview before approval", async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem("printstash.theme", "dark"));
    await page.goto("/settings?section=trash");
    await collapseNavigationSidebar(page);
    const trash = page.getByRole("region", { name: "Deleted items" });
    await expect(trash.getByText("Expired", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Review expired" }).click();

    const dialog = page.getByRole("dialog", { name: "Review expired items?" });
    await expect(dialog).toContainText("Their expiry dates stay the same.");
    await page.screenshot({ path: testInfo.outputPath("trash-review-dialog.png") });
    const previewRequest = page.waitForRequest((candidate) => {
      const url = new URL(candidate.url());
      return candidate.method() === "POST" && url.pathname === "/api/v1/admin/gc";
    });
    await dialog.getByRole("button", { name: "Create preview" }).click();
    await previewRequest;

    const cleanup = page.getByRole("region", { name: "Trash cleanup" });
    await expect(cleanup.getByText("Preview ready")).toBeVisible();
    await expect(
      cleanup.getByRole("list", { name: "Items in this cleanup preview" }),
    ).toContainText("Retired bracket");
    await expect(trash.getByText("Expired", { exact: true })).toBeVisible();
    await expect(cleanup.getByText("Awaiting backup verification")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("trash-cleanup-preview.png") });
    await expect(page.getByText("Nothing was deleted.")).toBeVisible();
    const approve = page.getByRole("button", { name: "Verify backup and quarantine" });
    await expect(approve).toBeDisabled();
    await page.getByLabel("Cleanup approval code").fill("a".repeat(64));

    const approvalRequest = page.waitForRequest((candidate) => {
      const url = new URL(candidate.url());
      return candidate.method() === "POST" && url.pathname === "/api/v1/admin/gc/7/approve";
    });
    await approve.click();
    await approvalRequest;
    await expect(cleanup.getByText("Recovery period", { exact: true })).toBeVisible();
    await expect(page.getByText("backup verified", { exact: true })).toBeVisible();
  });

  test("connects assistants using the configured MCP URL", async ({ page, context }) => {
    const mcpUrl = "https://printstash.example.com/mcp";
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.route("**/api/v1/config/mcp", (route) => route.fulfill({ json: { url: mcpUrl } }));
    await page.goto("/settings?section=api");
    await collapseNavigationSidebar(page);

    const mcp = page.getByRole("group", { name: "AI assistants", exact: true });
    const addToClaude = mcp.getByRole("link", { name: "Add to Claude: Claude", exact: true });
    await expect(addToClaude).toBeVisible();
    const claudeUrl = new URL((await addToClaude.getAttribute("href"))!);
    expect(claudeUrl.origin).toBe("https://claude.ai");
    expect(claudeUrl.searchParams.get("modal")).toBe("add-custom-connector");
    expect(claudeUrl.searchParams.get("connectorName")).toBe("PrintStash");
    expect(claudeUrl.searchParams.get("connectorUrl")).toBe(mcpUrl);
    await expect(
      mcp.getByRole("link", { name: "Setup guide: ChatGPT", exact: true }),
    ).toBeVisible();
    await expect(
      mcp.getByRole("link", { name: "Setup guide: Claude Code and Codex", exact: true }),
    ).toHaveAttribute("href", "https://www.printstash.org/en/docs/guides/mcp-clients/");
    await mcp.getByRole("button", { name: "Copy MCP URL" }).click();
    await expect(mcp.getByRole("status")).toHaveText("Copied");
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(mcpUrl);
    await page.reload();
    await expect(addToClaude).toBeVisible();
    await mcp.screenshot({ path: test.info().outputPath("mcp-connection.png") });
  });

  test("copies a read-only setup message for Muse on WhatsApp", async ({ page, context }) => {
    const url = "https://printstash.example.com/mcp";
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.route("**/api/v1/config/mcp", (route) => route.fulfill({ json: { url } }));
    await page.goto("/settings?section=api");
    await collapseNavigationSidebar(page);

    const mcp = page.getByRole("group", { name: "AI assistants", exact: true });
    const copy = mcp.getByRole("button", { name: "Copy setup message" });
    await expect(mcp.getByText("Meta Muse", { exact: true })).toBeVisible();
    await copy.focus();
    await copy.press("Enter");
    await expect(mcp.getByRole("button", { name: "Copied", exact: true })).toBeVisible();
    await expect
      .poll(() => page.evaluate(() => navigator.clipboard.readText()))
      .toBe(
        `Add PrintStash as a custom MCP connector at ${url} using Streamable HTTP. Open PrintStash in my browser to sign in with OAuth. Request only printstash:read and printstash:printers:read. Then use get_fleet_overview to tell me what is printing.`,
      );
  });

  test("shows the Muse message for manual copying when clipboard access fails", async ({
    page,
  }) => {
    const url = "https://printstash.example.com/mcp";
    await page.route("**/api/v1/config/mcp", (route) => route.fulfill({ json: { url } }));
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", { value: undefined });
      document.execCommand = () => false;
    });
    await page.goto("/settings?section=api");
    await collapseNavigationSidebar(page);

    const mcp = page.getByRole("group", { name: "AI assistants", exact: true });
    await mcp.getByRole("button", { name: "Copy setup message" }).click();
    await expect(mcp.getByRole("alert")).toContainText("Could not copy.");
    await expect(mcp.getByText(/Add PrintStash as a custom MCP connector/)).toContainText(url);
  });

  test("MCP sign-in resumes PrintStash consent", async ({ page }) => {
    const request = "A".repeat(43);
    await page.route(`**/mcp/consent/${request}`, (route) =>
      route.fulfill({ contentType: "text/html", body: "<h1>Review MCP access</h1>" }),
    );
    await page.goto(`/login?mcp_request=${request}`);
    await expect(page).toHaveURL(new RegExp(`/mcp/consent/${request}$`));
    await expect(page.getByRole("heading", { name: "Review MCP access" })).toBeVisible();
  });

  test("a LAN MCP endpoint links to the workstation setup guide", async ({ page }) => {
    const url = "https://192.168.8.160:3472/mcp";
    await page.route("**/api/v1/config/mcp", (route) => route.fulfill({ json: { url } }));
    await page.goto("/settings?section=api");
    const mcp = page.getByRole("group", { name: "AI assistants", exact: true });
    await expect(mcp).toContainText("Claude web requires a public HTTPS endpoint on port 443.");
    await expect(mcp.getByRole("link", { name: "Add to Claude: Claude", exact: true })).toHaveCount(
      0,
    );
    await expect(
      mcp.getByRole("link", { name: "Setup guide: Claude Code and Codex", exact: true }),
    ).toBeVisible();
    await expect(mcp.getByRole("button", { name: "Copy setup message" })).toHaveCount(0);
    await expect(mcp.locator("details, pre")).toHaveCount(0);
  });

  test("an administrator lets assistants connect without touching the server", async ({ page }) => {
    let access: McpAccessRead = {
      enabled: false,
      address: null,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
    };
    await page.route("**/api/v1/config/mcp", (route) =>
      route.fulfill({ json: { url: access.enabled ? access.address : null } }),
    );
    await page.route("**/api/v1/config/mcp/access", (route) => {
      if (route.request().method() === "PUT") {
        const choice = route.request().postDataJSON();
        access = {
          ...access,
          enabled: choice.enabled,
          address: choice.enabled ? `${new URL(choice.address).origin}/mcp` : access.address,
          edit_version: access.edit_version + 1,
        };
      }
      return route.fulfill({ json: access });
    });
    await page.goto("/settings?section=api");
    await collapseNavigationSidebar(page);
    const mcp = page.getByRole("group", { name: "AI assistants", exact: true });
    const connect = mcp.getByRole("switch", { name: "Let assistants connect" });
    await expect(connect).not.toBeChecked();
    await expect(mcp.getByRole("link", { name: "Add to Claude: Claude", exact: true })).toHaveCount(
      0,
    );

    await connect.click();
    const dialog = page.getByRole("dialog", { name: "Let assistants connect" });
    await dialog.getByLabel("PrintStash address").fill("https://printstash.example.com");
    await dialog.getByRole("button", { name: "Turn on" }).click();

    await expect(dialog).toHaveCount(0);
    await expect(connect).toBeChecked();
    await expect(mcp.getByText("https://printstash.example.com/mcp")).toBeVisible();
    await expect(mcp.getByRole("link", { name: "Add to Claude: Claude" })).toBeVisible();

    const muse = mcp.getByRole("button", { name: "Copy setup message" });
    await expect(muse).toBeVisible();
    await mcp.screenshot({ path: test.info().outputPath("muse-enabled.png") });

    await connect.click();
    await expect(connect).not.toBeChecked();
    await expect(muse).toHaveCount(0);
    await expect(mcp.getByText("https://printstash.example.com/mcp")).toHaveCount(0);
  });

  test("settings prepares a one-time browser extension setup", async ({ page }) => {
    await page.route("**/api/v1/browser-pairings", (route) =>
      route.request().method() === "GET" ? route.fulfill({ json: [] }) : route.fallback(),
    );
    await page.goto("/settings?section=imports");
    await expect(page.getByRole("link", { name: "Add to Chrome" })).toHaveAttribute(
      "href",
      /^https:\/\/chromewebstore\.google\.com\//,
    );
    await page.getByRole("button", { name: "Connect this browser" }).click();

    await expect(page.getByText("Waiting for the extension")).toBeVisible();
    await expect(page.getByRole("button", { name: "Connect this browser" })).toHaveCount(0);
    const setup = await page.evaluate(() =>
      sessionStorage.getItem("printstash.browser-extension-setup:v1"),
    );
    expect(setup).not.toBeNull();
    expect(setup).toContain('"version":1');
    expect(setup).toContain(`"vault":"${new URL(page.url()).origin}"`);
    expect(setup).toContain('"username":"tester"');
    expect(setup).toContain('"apiKey":"psk_browser_setup_secret"');
  });

  test("keeps Maintenance retry actions clear when its reads fail", async ({ page }) => {
    let historyAvailable = false;
    await page.route("**/api/v1/maintenance/audits", (route) =>
      historyAvailable
        ? route.fulfill({ json: [] })
        : route.fulfill({ status: 503, json: { detail: "unavailable" } }),
    );
    await page.route(/\/api\/v1\/(maintenance\/audit-policies|backups\/sources)(\?|$)/, (route) =>
      route.fulfill({ status: 503, json: { detail: "unavailable" } }),
    );
    await page.goto("/settings?section=maintenance");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");

    for (const [section, message] of [
      ["Latest results", "Check history could not be loaded."],
      ["Automatic checks", "Automatic checks could not be loaded."],
      ["Check a backup", "Backups could not be loaded."],
    ]) {
      const panel = page.getByRole("group", { name: section, exact: true });
      const text = panel.getByText(message, { exact: true });
      const retry = panel.getByRole("button", { name: /Retry/ });
      await expect(text).toBeVisible();
      await expect(retry).toBeVisible();
      const [label, button] = await Promise.all([text.boundingBox(), retry.boundingBox()]);
      if (!label || !button) throw new Error("Error text and Retry must be visible");
      expect(button.x - label.x - label.width).toBeGreaterThanOrEqual(12);
    }
    await expect(page.getByText("Check history could not be loaded.", { exact: true })).toHaveCount(
      1,
    );
    historyAvailable = true;
    await page.getByRole("button", { name: "Retry check history" }).click();
    await expect(page.getByText("No checks yet. Start with a quick check.")).toBeVisible();
  });

  test("separates the notification controls from the channel heading", async ({ page }) => {
    await page.route("**/api/v1/notifications", (route) =>
      route.fulfill({
        json: { enabled: false, channels: [], edit_epoch: "test", edit_version: 1 },
      }),
    );
    await page.route("**/api/v1/notifications/deliveries?**", (route) =>
      route.fulfill({ json: [] }),
    );
    await page.goto("/settings?section=notifications");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    const master = page.getByRole("group", { name: "Notifications", exact: true });
    const channels = page.getByRole("heading", { name: "Channels", exact: true });
    await expect(master).toBeVisible();
    await expect(channels).toBeVisible();
    const [masterBox, channelBox] = await Promise.all([
      master.boundingBox(),
      channels.boundingBox(),
    ]);
    if (!masterBox || !channelBox) throw new Error("Both notification sections must be visible");
    expect(channelBox.y - masterBox.y - masterBox.height).toBeGreaterThanOrEqual(24);
  });

  test("settings creates a temporary browser pairing code", async ({ page }) => {
    await page.route("**/api/v1/browser-pairings", (route) =>
      route.request().method() === "GET" ? route.fulfill({ json: [] }) : route.fallback(),
    );
    await page.goto("/settings?section=imports");

    await page.getByRole("button", { name: "Use a pairing code" }).click();

    const dialog = page.getByRole("dialog", { name: "Connect another browser" });
    await expect(dialog.getByText("PAIR-1234")).toBeVisible();
  });

  test("Imports offers the published Chrome extension", async ({ page }) => {
    await page.route("**/api/v1/browser-pairings", (route) =>
      route.request().method() === "GET" ? route.fulfill({ json: [] }) : route.fallback(),
    );
    await page.goto("/settings?section=imports");
    const install = page.getByRole("link", { name: "Add to Chrome" });
    await expect(install).toBeVisible();
    await expect(install).toHaveAttribute(
      "href",
      "https://chromewebstore.google.com/detail/printstash/dfeakldahcajangoijfldionahhbeajg",
    );
    await expect(install).toHaveAttribute("target", "_blank");
    await expect(install).toHaveAttribute("rel", "noopener noreferrer");
    await install.hover();
    await expect(install).toHaveCSS("cursor", "default");
  });

  test("preview settings persist quality choices and queue image recreation", async ({ page }) => {
    await page.goto("/settings?section=previews");

    await page.getByRole("radio", { name: "High detail" }).click();
    await expect
      .poll(() => page.evaluate(() => localStorage.getItem("printstash.preview.preferences:v1")))
      .toContain('"previewQuality":"detail"');

    await Promise.all([
      page.waitForRequest(
        (request) => request.url().includes("/api/v1/config") && request.method() === "PUT",
      ),
      page.getByRole("radio", { name: "High", exact: true }).click(),
    ]);

    await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url().includes("/api/v1/admin/work/derivatives/thumbnail/regenerate") &&
          response.request().method() === "POST",
      ),
      page.getByRole("button", { name: "Recreate all images" }).click(),
    ]);
    await expect(page.getByText("Model preview recreation queued.")).toBeVisible();
  });

  test("a repeated preview save confirmation can be closed immediately", async ({
    page,
  }, testInfo) => {
    await page.goto("/settings?section=previews");
    await collapseNavigationSidebar(page);
    const quality = page.getByRole("radiogroup", { name: "Preview quality" });
    await quality.getByRole("radio", { name: "High detail" }).click();
    await quality.getByRole("radio", { name: "Performance" }).click();

    const notifications = page.getByRole("region", { name: /^Messages/ });
    const message = notifications.getByText("Preview settings saved for this browser.", {
      exact: true,
    });
    await expect(message).toHaveCount(1);
    const close = notifications.getByRole("button", { name: "Close", exact: true });
    await expect(close).toBeInViewport();
    await close.hover();
    await page.screenshot({ path: testInfo.outputPath("preview-confirmation.png") });
    await close.click();
    await expect(message).toHaveCount(0, { timeout: 1200 });
    await page.reload();
    await expect(quality.getByRole("radio", { name: "Performance" })).toBeChecked();
  });

  test("settings warns administrators when a newer release is available", async ({ page }) => {
    await page.goto("/settings");

    await expect(page.getByText("PrintStash v0.10.1 is available")).toBeVisible();
    await expect(page.getByRole("link", { name: "View release" })).toHaveAttribute(
      "href",
      "https://github.com/xiao-villamor/PrintStash/releases/tag/v0.10.1",
    );
  });

  test("background work cancels a queue only after confirmation", async ({ page }) => {
    await page.goto("/settings?section=work");

    await expect(
      page.getByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    await expect(
      page.getByText("could not be made in the whole library: 1", { exact: false }),
    ).toBeVisible();
    await page.getByRole("tab", { name: "Speed" }).click();
    await expect(page.getByLabel("Concurrency for 3D file processing")).toHaveValue("2");
    await expect(page.getByText("mock-host")).toBeVisible();
    await page.getByRole("tab", { name: "All work types" }).click();

    await page.getByRole("button", { name: "Cancel queued" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("3D files");
    await Promise.all([
      page.waitForRequest(
        (request) =>
          request.url().endsWith("/api/v1/admin/work/cancel-queued") &&
          request.method() === "POST" &&
          request.postData() === JSON.stringify({ definition: "derivatives.mesh" }),
      ),
      dialog.getByRole("button", { name: "Cancel queued" }).click(),
    ]);
    await expect(page.getByText("4 queued Jobs cancelled")).toBeVisible();
  });

  test("background work leads a new user to a model's preview status", async ({ page }) => {
    await page.goto("/settings?section=work", { waitUntil: "networkidle" });

    await expect(
      page.getByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: "In progress" })).toBeVisible();
    await expect(page.getByText("Preview of skadis kitchen roll screw")).toBeVisible();
    await expect(
      page.getByRole("progressbar", { name: "Preview of skadis kitchen roll screw" }),
    ).toHaveAttribute("aria-valuenow", "45");
    await expect(page.getByText(/Open the model and look in Files/)).toBeVisible();
    await expect(page.getByLabel("Concurrency for 3D file processing")).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "All work types" })).toBeVisible();

    await page.getByRole("link", { name: "Browse models" }).click();
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/" &&
        url.searchParams.get("type") === "all" &&
        url.searchParams.get("sort") === "date-desc",
    );
  });

  test("background work stops a selected preview job", async ({ page }) => {
    await page.goto("/settings?section=work");
    const preview = page
      .getByRole("listitem")
      .filter({ hasText: "Preview of skadis kitchen roll screw" });
    await expect(preview.getByText("45%", { exact: false })).toBeVisible();

    await preview.getByRole("button", { name: "Cancel job" }).click();
    await expect(page.getByRole("dialog")).toContainText(
      "Cancel Preview of skadis kitchen roll screw?",
    );
    await Promise.all([
      page.waitForRequest(
        (request) =>
          request.method() === "POST" &&
          request.url().endsWith("/api/v1/jobs/mock-preview-1/cancel"),
      ),
      page.getByRole("dialog").getByRole("button", { name: "Cancel job" }).click(),
    ]);
    await expect(preview).toHaveCount(0);
  });

  test("a mobile work deep link shows its selected settings tab", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/settings?section=work", { waitUntil: "networkidle" });

    const selected = page.getByRole("tab", { name: "Background work" });
    await expect(selected).toHaveAttribute("aria-selected", "true");
    await expect(selected).toBeInViewport();
    await expect(
      page.getByRole("heading", { name: "What PrintStash prepares for your files" }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/settings\?section=work$/);
  });
});
