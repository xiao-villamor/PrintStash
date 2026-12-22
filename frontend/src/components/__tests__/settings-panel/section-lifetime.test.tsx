/*
 * What outlives a section of the settings screen, and what each section reads.
 *
 * An operator moves between sections in the middle of a change: they start a
 * retention edit, go to check a connection, and come back. The unfinished edit,
 * the confirmation they left open, the key they have not copied yet and the
 * conflict they have not resolved all have to be there. None of that is visible
 * from a single section, so a change that gives a section its own lifetime can
 * lose somebody's work while every other test stays green.
 *
 * The reads are the other half of the same contract. The server status is asked
 * for once however many sections are visited, and opening a section asks for that
 * section's data only. The Trash is not in the list of sections, so these tests
 * move between sections the way a link does.
 */
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SettingsPanel } from "@/components/settings-panel";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import { useRouter } from "@/lib/navigation";
import { PREVIEW_PREFERENCES_STORAGE_KEY } from "@/lib/preview-preferences";
import { PRINTER_CARD_IMAGE_STORAGE_KEY } from "@/lib/printer-card-display";
import type { SettingsSection } from "@/lib/settings-sections";
import { aApiKey, aUser } from "@/test-support/account";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import {
  aCollection,
  aPrinter,
  aStorageConnection,
  aVaultConfig,
  vaultStats,
} from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";

const CONFIG = aVaultConfig({
  backup_retention_days: 30,
  automatic_backups_enabled: false,
  automatic_backup_time_utc: "02:00",
  manual_local_backup_enabled: true,
  automatic_local_backup_enabled: true,
  trash_retention_days: 30,
  currency: "USD",
});
const KEY = aApiKey();
const MINTED_KEY = { ...KEY, api_key: "ps_test_this-is-not-a-real-key" };
const MEMBER = aUser({ id: 9, username: "maker", is_superuser: false });
const BACKUP = {
  backup_id: "nightly",
  created_at: "2026-01-01T00:00:00Z",
  size_bytes: 1024,
  file_count: 2,
  storage_backend: "local",
  app_version: "0.17.0",
  location: "local",
  source_ref: "local-source",
};
const TRASHED = {
  id: 7,
  name: "Old bracket",
  deleted_at: "2026-01-01T00:00:00Z",
  expires_at: null,
  file_count: 2,
  size_bytes: 2048,
  collection: null,
};

function Links() {
  const router = useRouter();
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        router.replace(`/settings?section=${new FormData(event.currentTarget).get("to")}`);
      }}
    >
      <input name="to" data-testid="to" />
    </form>
  );
}

function visit(section: SettingsSection) {
  const target = screen.getByTestId("to");
  fireEvent.change(target, { target: { value: section } });
  fireEvent.submit(target);
}

function open(section: SettingsSection, routes: RouteTable = {}, auth = adminSession()) {
  return renderApp(
    <>
      <Links />
      <SettingsPanel />
    </>,
    {
      at: `/settings?section=${section}`,
      auth,
      routes: {
        "GET /api/v1/health/details": json({
          status: "ok",
          name: "PrintStash",
          version: "0.17.0",
          capabilities: { restart: true },
        }),
        "GET /api/v1/health/releases/latest": json({
          status: "up_to_date",
          update_available: false,
        }),
        "GET /api/v1/config": json(CONFIG),
        "GET /api/v1/config/mcp": json({ url: null }),
        "GET /api/v1/models/stats": json(vaultStats()),
        "GET /api/v1/auth/api-keys": json([KEY]),
        "GET /api/v1/admin/users": json([MEMBER]),
        "GET /api/v1/printers": json([aPrinter({ id: 3, name: "Bench" })]),
        "GET /api/v1/printers/3/permissions": json([]),
        ...collectionTreeRoutes([aCollection({ id: 5, name: "Parts" })]),
        "GET /api/v1/maintenance/audits": json([]),
        "GET /api/v1/models/trash": json([TRASHED]),
        "GET /api/v1/multipart-models/trash": json([]),
        "GET /api/v1/collections/trash": json([]),
        "GET /api/v1/admin/gc": json(null),
        "GET /api/v1/backups/sources": json([BACKUP]),
        "GET /api/v1/backups/unowned-local": json([]),
        "GET /api/v1/backups/unowned-s3": json([]),
        "GET /api/v1/backups/unowned-remote": json([]),
        "GET /api/v1/storage-connections": json([
          aStorageConnection({
            id: 4,
            name: "NAS",
            purpose: "backup",
            manual_backup_enabled: true,
          }),
        ]),
        "GET /api/v1/storage/providers": json([]),
        "GET /api/v1/pricing-templates": json([]),
        ...routes,
      },
    },
  );
}

const title = (name: string) => screen.findByRole("heading", { name, level: 1 });

async function ready<T extends HTMLElement>(find: () => Promise<T>): Promise<T> {
  const field = await find();
  await waitFor(() => expect(field).toBeEnabled());
  return field;
}

beforeEach(() => {
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
      takeRecords() {
        return [];
      }
    },
  );
  window.localStorage.clear();
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SettingsPanel", () => {
  describe("unfinished edits", () => {
    it.each([
      { section: "backup", label: "Retention (days)", typed: "14" },
      { section: "backup", label: "Daily time (UTC)", typed: "04:30" },
      { section: "trash", label: "Keep deleted items for", typed: "12" },
      { section: "pricing", label: "Default profit margin (%)", typed: "18" },
      { section: "access", label: "Key name", typed: "Slicer key" },
      { section: "access", label: "Expires at (optional)", typed: "2027-01-01T10:00" },
    ] as const)("keeps $label in $section while visiting About", async (row) => {
      const automatic = json({ ...CONFIG, automatic_backups_enabled: true });
      open(row.section, { "GET /api/v1/config": automatic });
      const field = await ready(() => screen.findByLabelText<HTMLInputElement>(row.label));
      fireEvent.change(field, { target: { value: row.typed } });

      visit("about");
      await title("About");
      expect(screen.queryByLabelText(row.label)).toBeNull();
      visit(row.section);

      expect(await screen.findByLabelText<HTMLInputElement>(row.label)).toHaveDisplayValue(
        row.typed,
      );
    });

    it("keeps an unsaved backup destination while visiting About", async () => {
      open("backup");
      const choice = await ready(() =>
        screen.findByRole("checkbox", { name: "Use NAS for manual backups" }),
      );
      await userEvent.click(choice);

      visit("about");
      await title("About");
      visit("backup");

      expect(
        await screen.findByRole("checkbox", { name: "Use NAS for manual backups" }),
      ).not.toBeChecked();
    });

    it("keeps the described user while visiting About", async () => {
      open("access");
      await userEvent.click(
        await ready(() => screen.findByRole("button", { name: "Create user" })),
      );
      fireEvent.change(await screen.findByLabelText("Username"), { target: { value: "newcomer" } });

      visit("about");
      await title("About");
      expect(screen.queryByRole("dialog", { name: "Create user" })).toBeNull();
      visit("access");

      const dialog = within(await screen.findByRole("dialog", { name: "Create user" }));
      expect(dialog.getByLabelText("Username")).toHaveValue("newcomer");
    });

    it("keeps the typed replacement password while visiting About", async () => {
      open("access");
      await userEvent.click(
        await ready(() => screen.findByRole("button", { name: "Reset password" })),
      );
      fireEvent.change(await screen.findByLabelText("New password"), {
        target: { value: "a-new-secret" },
      });

      visit("about");
      await title("About");
      visit("access");

      expect(await screen.findByLabelText("New password")).toHaveValue("a-new-secret");
    });

    it.each(["Collection access", "Printer access"])(
      "keeps the user chosen in %s while visiting About",
      async (card) => {
        open("access");
        const choose = async () =>
          within(await screen.findByRole("group", { name: card })).getByRole("combobox", {
            name: "User",
          });
        await userEvent.selectOptions(await ready(choose), "9");

        visit("about");
        await title("About");
        visit("access");

        await waitFor(async () => expect(await choose()).toHaveValue("9"));
      },
    );

    it("keeps ticked trash while visiting About", async () => {
      open("trash");
      const row = "Select deleted model Old bracket";
      await userEvent.click(await screen.findByRole("checkbox", { name: row }));

      visit("about");
      await title("About");
      visit("trash");

      expect(await screen.findByRole("checkbox", { name: row })).toBeChecked();
    });

    it("keeps the open storage tab while visiting About", async () => {
      open("storage");
      await userEvent.click(await screen.findByRole("tab", { name: "Usage" }));

      visit("about");
      await title("About");
      visit("storage");

      expect(await screen.findByRole("tab", { name: "Usage" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("keeps the migration plan open while visiting About", async () => {
      open("storage");
      await userEvent.click(await screen.findByRole("button", { name: "Plan migration" }));

      visit("about");
      await title("About");
      visit("storage");

      expect(await screen.findByRole("button", { name: "Plan migration" })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
    });
  });

  describe("open confirmations", () => {
    it.each([
      { section: "overview", action: "Restart PrintStash", dialog: "Restart PrintStash?" },
      { section: "access", action: "Revoke API key", dialog: "Revoke this API key?" },
      { section: "backup", action: "Restore", dialog: "Restore backup?" },
      { section: "trash", action: "Delete", dialog: "Permanently delete?" },
      { section: "trash", action: "Review expired", dialog: "Review expired items?" },
    ] as const)("keeps $dialog open when the section changes", async (row) => {
      open(row.section, {
        "GET /api/v1/config": json({ ...CONFIG, storage_tier: "verified" }),
      });
      await userEvent.click(await ready(() => screen.findByRole("button", { name: row.action })));
      await screen.findByRole("dialog", { name: row.dialog });

      visit("about");
      await waitFor(() =>
        expect(
          screen.getByRole("heading", { name: "About", level: 1, hidden: true }),
        ).toBeVisible(),
      );

      expect(screen.getByRole("dialog", { name: row.dialog })).toBeVisible();
    });

    it("keeps the printer image warning open when the section changes", async () => {
      window.localStorage.setItem(PRINTER_CARD_IMAGE_STORAGE_KEY, "false");
      open("design");
      await userEvent.click(
        await screen.findByRole("switch", { name: "Show printer image on printer cards" }),
      );
      const name = "Download third-party printer images?";
      await screen.findByRole("dialog", { name });

      visit("about");
      await waitFor(() =>
        expect(
          screen.getByRole("heading", { name: "About", level: 1, hidden: true }),
        ).toBeVisible(),
      );

      expect(screen.getByRole("dialog", { name })).toBeVisible();
    });
  });

  describe("a retired session", () => {
    const retire = () => act(async () => retirePrivateSessionScope());

    it.each([
      { section: "backup", label: "Retention (days)", typed: "14" },
      { section: "trash", label: "Keep deleted items for", typed: "12" },
    ] as const)("drops the unsaved $label", async (row) => {
      open(row.section);
      const field = await ready(() => screen.findByLabelText<HTMLInputElement>(row.label));
      fireEvent.change(field, { target: { value: row.typed } });

      await retire();

      await waitFor(() => expect(screen.getByLabelText(row.label)).toHaveDisplayValue("30"));
    });

    it("drops an unsaved backup destination", async () => {
      open("backup");
      const name = "Use NAS for manual backups";
      await userEvent.click(await ready(() => screen.findByRole("checkbox", { name })));

      await retire();

      await waitFor(() => expect(screen.getByRole("checkbox", { name })).toBeChecked());
    });

    it("drops the described user with the password", async () => {
      open("access");
      const start = () => ready(() => screen.findByRole("button", { name: "Create user" }));
      await userEvent.click(await start());
      fireEvent.change(await screen.findByLabelText("Initial password"), {
        target: { value: "a-new-secret" },
      });

      await retire();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await userEvent.click(await start());

      expect(await screen.findByLabelText("Initial password")).toHaveValue("");
    });

    it("drops the typed replacement password", async () => {
      open("access");
      const start = () => ready(() => screen.findByRole("button", { name: "Reset password" }));
      await userEvent.click(await start());
      fireEvent.change(await screen.findByLabelText("New password"), {
        target: { value: "a-new-secret" },
      });

      await retire();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await userEvent.click(await start());

      expect(await screen.findByLabelText("New password")).toHaveValue("");
    });

    it("drops the ticked trash", async () => {
      open("trash");
      const name = "Select deleted model Old bracket";
      await userEvent.click(await screen.findByRole("checkbox", { name }));

      await retire();

      await waitFor(() => expect(screen.getByRole("checkbox", { name })).not.toBeChecked());
    });

    it("closes the confirmation of a purge", async () => {
      open("trash");
      await userEvent.click(await ready(() => screen.findByRole("button", { name: "Delete" })));
      await screen.findByRole("dialog");

      await retire();

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });

    it("returns Storage to its first tab with the migration plan closed", async () => {
      open("storage");
      await userEvent.click(await screen.findByRole("button", { name: "Plan migration" }));
      await userEvent.click(screen.getByRole("tab", { name: "Usage" }));

      await retire();

      await waitFor(() =>
        expect(screen.getByRole("tab", { name: "Location" })).toHaveAttribute(
          "aria-selected",
          "true",
        ),
      );
      expect(screen.getByRole("button", { name: "Plan migration" })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });
  });

  describe("an issued key", () => {
    it("reports the copied OrcaSlicer command after leaving Users & Access", async () => {
      const user = userEvent.setup();
      const copying = Promise.withResolvers<void>();
      open("access", { "POST /api/v1/auth/api-keys": json(MINTED_KEY) });
      await user.click(await ready(() => screen.findByRole("button", { name: "Generate" })));
      vi.spyOn(navigator.clipboard, "writeText").mockReturnValue(copying.promise);
      await user.click(await screen.findByTitle("Copy OrcaSlicer post-processing command"));
      visit("about");
      await title("About");

      await act(async () => copying.resolve());

      expect(await screen.findByText("OrcaSlicer command copied.")).toBeVisible();
    });

    it("stays available after visiting another section", async () => {
      open("access", { "POST /api/v1/auth/api-keys": json(MINTED_KEY) });
      await userEvent.click(await ready(() => screen.findByRole("button", { name: "Generate" })));
      await screen.findByText(MINTED_KEY.api_key);

      visit("about");
      await title("About");
      visit("access");

      expect(await screen.findByText(MINTED_KEY.api_key)).toBeVisible();
    });

    it("holds back another key while the extension's is unclaimed", async () => {
      open("imports", { "POST /api/v1/auth/api-keys": json(MINTED_KEY) });
      await userEvent.click(
        await ready(() => screen.findByRole("button", { name: "Set up extension" })),
      );
      await screen.findByText("Setup prepared");

      visit("access");

      expect(await screen.findByRole("button", { name: "Generate" })).toBeDisabled();
      expect(screen.queryByText(MINTED_KEY.api_key)).toBeNull();
    });
  });

  describe("a pending vault preference", () => {
    const conflict: RouteTable = {
      "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
    };

    it("asks for the review in whichever section is open", async () => {
      open("design", conflict);
      await userEvent.selectOptions(
        await ready(() => screen.findByLabelText("Display currency")),
        "EUR",
      );
      await screen.findByRole("button", { name: "Review latest version" });

      visit("libraries");
      await title("Library sources");

      expect(screen.getByRole("button", { name: "Review latest version" })).toBeVisible();
    });

    it.each([
      {
        section: "previews",
        find: () => screen.findByRole("switch", { name: "Recreate embedded covers" }),
      },
      { section: "pricing", find: () => screen.findByLabelText("Default profit margin (%)") },
      { section: "backup", find: () => screen.findByRole("button", { name: "Save retention" }) },
    ] as const)("holds back a change in $section", async ({ section, find }) => {
      open("design", conflict);
      await userEvent.selectOptions(
        await ready(() => screen.findByLabelText("Display currency")),
        "EUR",
      );
      await screen.findByRole("button", { name: "Review latest version" });

      visit(section);
      await waitFor(() => expect(screen.queryByLabelText("Display currency")).toBeNull());

      expect(await find()).toBeDisabled();
    });

    it("retries a retention edit from another section with the latest draft", async () => {
      let version = 1;
      const app = open("backup", {
        ...conflict,
        "GET /api/v1/config": () => json({ ...CONFIG, edit_version: version++ }),
      });
      const field = await ready(() => screen.findByLabelText("Retention (days)"));
      fireEvent.change(field, { target: { value: "14" } });
      await userEvent.click(screen.getByRole("button", { name: "Save retention" }));
      await screen.findByRole("button", { name: "Review latest version" });
      fireEvent.change(field, { target: { value: "15" } });
      visit("about");
      await title("About");
      await userEvent.click(screen.getByRole("button", { name: "Review latest version" }));
      app.route({
        "PUT /api/v1/config": json({ ...CONFIG, edit_version: 9, backup_retention_days: 15 }),
      });

      await userEvent.click(
        await screen.findByRole("button", { name: "Save my draft against this version" }),
      );

      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(2));
      expect(JSON.parse(app.lastBody())).toEqual({ backup_retention_days: 15 });
    });

    it("waits for a backup schedule still being saved", async () => {
      const saving = Promise.withResolvers<Response>();
      open("backup", { "PUT /api/v1/config": () => saving.promise });
      await userEvent.click(
        await ready(() => screen.findByRole("switch", { name: "Enable automatic backups" })),
      );
      await userEvent.click(screen.getByRole("button", { name: "Save backup settings" }));

      visit("design");

      expect(await screen.findByLabelText("Display currency")).toBeDisabled();
      await act(async () => saving.resolve(json({ ...CONFIG, edit_version: 2 })));
      await waitFor(() => expect(screen.getByLabelText("Display currency")).toBeEnabled());
    });
  });

  describe("work started before leaving a section", () => {
    it("reports a finished backup from another section", async () => {
      const upload = Promise.withResolvers<Response>();
      open("backup", { "POST /api/v1/backups/upload": () => upload.promise });
      const field = await ready(() => screen.findByLabelText("Upload backup archive"));
      await userEvent.upload(
        field,
        new File(["archive"], "printstash-backup-nightly.tar.gz", { type: "application/gzip" }),
      );
      visit("about");
      await title("About");

      await act(async () => upload.resolve(json(BACKUP, 201)));

      expect(await screen.findByText(/Backup uploaded/)).toBeVisible();
    });
  });

  describe("viewer preferences of this browser", () => {
    it("keeps the renderer when the quality changes afterwards", async () => {
      open("gpu");
      await userEvent.click(await screen.findByRole("radio", { name: /^WebGPU/ }));

      visit("previews");
      await userEvent.click(await screen.findByRole("radio", { name: /^High detail/ }));

      expect(
        JSON.parse(window.localStorage.getItem(PREVIEW_PREFERENCES_STORAGE_KEY) ?? "null"),
      ).toMatchObject({ meshRenderer: "webgpu", previewQuality: "detail" });
    });
  });

  describe("reads", () => {
    const status = ["/health/details", "/health/releases/latest"];
    const catalog = [
      "/backups/sources",
      "/backups/unowned-local",
      "/backups/unowned-remote",
      "/backups/unowned-s3",
      "/storage-connections",
    ];
    const owned = [
      ...status,
      ...catalog,
      "/config",
      "/models/stats",
      "/maintenance/audits",
      "/auth/api-keys",
      "/admin/users",
      "/printers",
      "/system/compute",
      "/models/trash",
      "/multipart-models/trash",
      "/collections/trash",
      "/admin/gc",
    ];
    const reads = (app: ReturnType<typeof open>) =>
      app
        .requests()
        .map(({ url }) => url.replace("/api/v1", ""))
        .filter((url) => owned.includes(url))
        .sort();

    it.each<{ section: SettingsSection; expected: string[] }>([
      {
        section: "overview",
        expected: [
          ...status,
          "/backups/sources",
          "/config",
          "/maintenance/audits",
          "/models/stats",
        ],
      },
      { section: "access", expected: [...status, "/auth/api-keys", "/admin/users", "/printers"] },
      { section: "backup", expected: [...status, ...catalog, "/config"] },
      { section: "imports", expected: [...status, "/auth/api-keys"] },
      { section: "pricing", expected: [...status, "/config"] },
      { section: "design", expected: [...status, "/config"] },
      { section: "previews", expected: [...status, "/config"] },
      { section: "gpu", expected: [...status, "/system/compute"] },
      {
        section: "trash",
        expected: [
          "/admin/gc",
          "/collections/trash",
          "/config",
          "/models/trash",
          "/multipart-models/trash",
        ],
      },
      { section: "about", expected: status },
    ])("asks once for what $section shows", async ({ section, expected }) => {
      const app = open(section);
      await waitFor(() => expect(reads(app)).toEqual([...expected].sort()));

      await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(reads(app)).toEqual([...expected].sort());
    });

    it.each<{ section: SettingsSection; expected: string[] }>([
      { section: "overview", expected: ["/models/stats"] },
      { section: "access", expected: ["/auth/api-keys"] },
      { section: "backup", expected: [] },
      { section: "imports", expected: ["/auth/api-keys"] },
      { section: "design", expected: [] },
      { section: "previews", expected: [] },
      { section: "gpu", expected: [] },
      {
        section: "trash",
        expected: ["/collections/trash", "/models/trash", "/multipart-models/trash"],
      },
      { section: "about", expected: [] },
    ])("asks only for what a member may see in $section", async ({ section, expected }) => {
      const app = open(section, {}, memberSession());
      await screen.findByRole("heading", { level: 1 });

      await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(reads(app)).toEqual([...expected].sort());
    });

    it("asks for the server status once across sections", async () => {
      const app = open("overview");
      await waitFor(() => expect(reads(app)).toContain("/health/details"));

      visit("backup");
      await title("Backups");
      visit("about");
      await title("About");
      visit("overview");
      await title("Settings");

      expect(reads(app).filter((url) => status.includes(url))).toEqual(status);
    });

    it("keeps the API keys between the sections that show them", async () => {
      const app = open("access");
      await screen.findByRole("group", { name: `API key: ${KEY.name}` });

      visit("imports");
      await title("Imports");
      visit("access");
      await screen.findByRole("group", { name: `API key: ${KEY.name}` });

      expect(reads(app).filter((url) => url === "/auth/api-keys")).toHaveLength(1);
    });

    it("keeps the backup catalog between the sections that show it", async () => {
      const app = open("overview");
      await waitFor(() => expect(reads(app)).toContain("/backups/sources"));

      visit("backup");
      await waitFor(() => expect(reads(app)).toContain("/backups/unowned-local"));
      await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));

      expect(reads(app).filter((url) => url === "/backups/sources")).toHaveLength(1);
    });

    it("reports an unreachable server above every section", async () => {
      open("overview", { "GET /api/v1/health/details": json({ detail: "down" }, 503) });
      await screen.findByRole("button", { name: "Retry health check" });

      visit("libraries");
      await title("Library sources");

      expect(screen.getByRole("button", { name: "Retry health check" })).toBeVisible();
    });
  });
});
