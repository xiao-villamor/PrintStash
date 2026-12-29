/*
 * The settings screen: fourteen sections, one page, and the deployment's whole
 * configuration surface.
 *
 * The open section lives in `?section=`, which makes every section a shareable
 * link and the back button work — and makes the URL untrusted input. A value
 * nobody ships has to fall back to the overview rather than render nothing, or a
 * stale bookmark becomes a blank settings page with no way forward.
 *
 * Most of what follows is administrative and irreversible-adjacent: creating a
 * user, granting a collection or printer role, changing where the vault stores
 * its bytes, emptying the trash. So the tests assert the *request* each form
 * produces rather than that a handler ran — the request is the contract the
 * backend reads, and a wrong field here is a permission granted to the wrong
 * person or a library pointed at the wrong disk.
 *
 * The read side matters for a different reason: this page is where an operator
 * looks when something is wrong. A section that renders an error instead of a
 * degraded panel takes away the only view they have.
 */

import "@testing-library/jest-dom/vitest";
import { onlineManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { readPreviewPreferences } from "@/lib/preview-preferences";
import { SettingsPanel } from "@/components/settings-panel";
import { aUser } from "@/test-support/account";
import { queryKeys } from "@/lib/query-client";
import { setLocale } from "@/lib/locale";
import { usePathname, useSearchParams } from "@/lib/navigation";
import { clearLogin, storeLogin } from "@/lib/auth-store";
import { AuthProvider } from "@/lib/auth-provider";
import { getSessionVersion } from "@/lib/session-transport";
import { workKeys } from "@/features/work/queries";
import {
  aSpool,
  aTrashedCollection,
  aTrashedMultipartModel,
  aWorkOverview,
} from "@/test-support/factories";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import {
  HEALTH,
  IdleIntersectionObserver,
  VAULT_CONFIG,
  renderSettings,
} from "@/test-support/settings";

const TRASHED_MODEL = {
  id: 7,
  name: "Old bracket",
  deleted_at: "2026-01-01T00:00:00Z",
  expires_at: "2026-02-01T00:00:00Z",
  file_count: 2,
  size_bytes: 2048,
  collection: null,
};

const GC_PLAN = {
  id: 12,
  state: "preview",
  digest: "a".repeat(64),
  resource_count: 3,
  candidate_pool_count: 3,
  key_count: 5,
  size_bytes: 2048,
  quarantine_until: null,
  backup_id: null,
  last_error: null,
  items: [],
};

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function Address() {
  const pathname = usePathname();
  const params = useSearchParams();
  return <span data-testid="address">{`${pathname}?${params.toString()}`}</span>;
}

describe("SettingsPanel", () => {
  describe("Spoolman consumption review", () => {
    const listPath = "/api/v1/spoolman/consumption-receipts";
    const receipt = {
      id: 83,
      print_job_id: 321,
      printer_id: 7,
      printer_name: "Workshop",
      spool_id: 45,
      feed_key: null,
      grams: 2.98,
      basis: "measured",
      state: "needs_review",
      reason: "dispatch_outcome_unknown",
      effect: "possible",
      finished_at: "2026-12-11T21:16:10Z",
      observed_at: "2026-12-11T21:16:11Z",
      target_matches_current: true,
      can_reconcile: true,
      resolution: null,
      resolved_at: null,
      edit_epoch: "a".repeat(32),
      edit_version: 2,
    };
    const tag = `"spoolman-consumption-83-e${receipt.edit_epoch}-v2"`;
    const disabled = {
      enabled: false,
      base_url: null,
      has_api_key: false,
      write_enabled: false,
      write_force: false,
      connected: false,
      version: null,
      error: null,
      http_status: null,
      native_hook_detected: false,
      edit_epoch: receipt.edit_epoch,
      edit_version: 1,
    };
    const listAnswer = json({ items: [receipt], next_cursor: null });
    const detailPath = `${listPath}/83`;
    const reconcilePath = `${detailPath}/reconcile`;

    function renderConsumption(routes: RouteTable = {}) {
      return renderSettings({
        at: "/?section=spoolman",
        routes: {
          "GET /api/v1/spoolman": json(disabled),
          [`GET ${listPath}`]: listAnswer,
          [`GET ${detailPath}`]: json(receipt),
          ...routes,
        },
      });
    }

    async function openReceipt() {
      await userEvent.click(await screen.findByRole("button", { name: "Review print #321" }));
      return within(await screen.findByRole("dialog", { name: "Review filament consumption" }));
    }

    async function recordAlreadyAccounted() {
      const dialog = await openReceipt();
      await userEvent.click(await dialog.findByRole("radio", { name: "Already accounted for" }));
      await userEvent.click(dialog.getByRole("button", { name: "Record resolution" }));
      return dialog;
    }

    it("opens receipt review with Spoolman disabled", async () => {
      renderSettings({
        at: "/?section=spoolman",
        routes: {
          "GET /api/v1/spoolman": json(disabled),
          [`GET ${listPath}`]: listAnswer,
        },
      });

      expect(
        await screen.findByRole("switch", { name: /Enable Spoolman integration/ }),
      ).not.toBeChecked();
      expect(await screen.findByRole("button", { name: /^Review/ })).toBeVisible();
    });

    it("keeps the active receipt filter above the delayed Spoolman reads", async () => {
      const connection = Promise.withResolvers<Response>();
      const app = renderConsumption({
        "GET /api/v1/spoolman": () => connection.promise,
      });
      const filter = await screen.findByRole("combobox", { name: "Receipt filter" });
      await screen.findByRole("button", { name: "Review print #321" });
      filter.focus();

      await act(async () =>
        connection.resolve(
          json({
            ...disabled,
            enabled: true,
            connected: true,
            base_url: "http://spoolman.test:7912",
          }),
        ),
      );
      const connectionField = await screen.findByLabelText("Base URL");
      expect(
        filter.compareDocumentPosition(connectionField) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();

      const materials = await screen.findByRole("link", { name: "Open Materials" });
      expect(materials).toHaveAttribute("href", "/materials");
      expect(
        filter.compareDocumentPosition(materials) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      expect(app.requests().some(({ url }) => url.startsWith("/api/v1/spoolman/spools"))).toBe(
        false,
      );
      expect(filter).toHaveFocus();
    });

    it.each([false, true])("adds a receipt scroll stop only on overflow (%s)", async (overflow) => {
      const height = vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(320);
      const content = vi
        .spyOn(HTMLElement.prototype, "scrollHeight", "get")
        .mockReturnValue(overflow ? 400 : 320);
      try {
        renderConsumption({
          [`GET ${listPath}`]: json({ items: [receipt], next_cursor: "opaque=/" }),
        });
        const group = within(await screen.findByRole("group", { name: "Consumption to review" }));
        const more = await group.findByRole("button", { name: "Load more receipts" });
        const region = group.queryByRole("region", { name: "Consumption receipts" });
        const list = group.getByRole("list");
        const filter = group.getByRole("combobox", { name: "Receipt filter" });
        expect(list).toBeVisible();
        expect(region?.getAttribute("tabindex") ?? null).toBe(overflow ? "0" : null);
        expect(region?.contains(list) ?? false).toBe(overflow);
        expect(region?.contains(more) ?? false).toBe(false);
        expect(region?.contains(filter) ?? false).toBe(false);
      } finally {
        height.mockRestore();
        content.mockRestore();
      }
    });

    it("shows measured hundredths for a small spool deduction", async () => {
      renderSettings({
        at: "/?section=spoolman",
        routes: {
          "GET /api/v1/spoolman": json(disabled),
          [`GET ${listPath}`]: json({ items: [{ ...receipt, grams: 0.02 }], next_cursor: null }),
        },
      });

      expect(await screen.findByText(/Spool #45 · 0\.02\s*g measured/)).toBeVisible();
    });

    it("keeps local receipt review available during a connection outage", async () => {
      renderConsumption({ "GET /api/v1/spoolman": json({ detail: "unavailable" }, 503) });

      expect(await screen.findByRole("button", { name: "Review print #321" })).toBeVisible();
    });

    it("offers a scoped retry for a failed receipt list", async () => {
      const app = renderConsumption({
        [`GET ${listPath}`]: json({ detail: "unavailable" }, 503),
      });
      const group = within(await screen.findByRole("group", { name: "Consumption to review" }));
      expect(await group.findByRole("alert")).toHaveTextContent(
        "Couldn’t load consumption receipts",
      );
      expect(group.queryByText("No consumption needs review.")).toBeNull();

      app.route({ [`GET ${listPath}`]: json({ items: [], next_cursor: null }) });
      await userEvent.click(group.getByRole("button", { name: "Retry" }));

      expect(await group.findByText("No consumption needs review.")).toBeVisible();
    });

    it("loads the next receipt page with the opaque cursor", async () => {
      const app = renderConsumption({
        [`GET ${listPath}`]: json({ items: [receipt], next_cursor: "opaque=/" }),
        [`GET ${listPath}?status=needs_review&cursor=opaque%3D%2F`]: json({
          items: [{ ...receipt, id: 84, print_job_id: 322 }],
          next_cursor: null,
        }),
      });

      await userEvent.click(await screen.findByRole("button", { name: "Load more receipts" }));

      expect(await screen.findByRole("button", { name: "Review print #322" })).toBeVisible();
      expect(screen.getByRole("button", { name: "Review print #321" })).toBeVisible();
      expect(
        app.requestsWithMethod("GET").filter(({ url }) => url.startsWith(listPath)),
      ).toHaveLength(2);
    });

    it("refreshes an open empty receipt list without querying the connection", async () => {
      const read = Promise.withResolvers<Response>();
      const user = userEvent.setup();
      const pageUrl = `${listPath}?status=needs_review`;
      const app = renderConsumption({
        "GET /api/v1/spoolman": json({
          ...disabled,
          enabled: true,
          connected: true,
          base_url: "http://spoolman.test:7912",
        }),
        [`GET ${listPath}`]: json({ items: [], next_cursor: null }),
      });
      await screen.findByText("No consumption needs review.");
      await screen.findByDisplayValue("http://spoolman.test:7912");
      expect(app.requests().some(({ url }) => url.startsWith("/api/v1/spoolman/spools"))).toBe(
        false,
      );
      const refresh = screen.getByRole("button", { name: "Refresh receipts" });
      refresh.focus();
      app.route({ [`GET ${pageUrl}`]: () => read.promise });
      const before = app.requests().length;

      await user.keyboard("{Enter}");
      await waitFor(() => expect(refresh).toHaveAttribute("aria-disabled", "true"));
      await user.keyboard("{Enter}");
      expect(refresh).toHaveFocus();
      expect(
        app
          .requests()
          .slice(before)
          .map(({ method, url }) => [method, url]),
      ).toEqual([["GET", pageUrl]]);

      await act(async () => read.resolve(listAnswer.clone()));
      expect(await screen.findByRole("button", { name: "Review print #321" })).toBeVisible();
      expect(refresh).toHaveFocus();
      expect(refresh).not.toHaveAttribute("aria-disabled", "true");
      expect(
        app
          .requests()
          .slice(before)
          .map(({ method, url }) => [method, url]),
      ).toEqual([["GET", pageUrl]]);
    });

    it("reloads loaded receipt pages using the new cursor", async () => {
      const pageUrl = `${listPath}?status=needs_review`;
      const app = renderConsumption({
        [`GET ${pageUrl}`]: json({ items: [receipt], next_cursor: "old" }),
        [`GET ${pageUrl}&cursor=old`]: json({
          items: [{ ...receipt, id: 84, print_job_id: 322 }],
          next_cursor: null,
        }),
      });
      await userEvent.click(await screen.findByRole("button", { name: "Load more receipts" }));
      await screen.findByRole("button", { name: "Review print #322" });
      app.route({
        [`GET ${pageUrl}`]: json({
          items: [{ ...receipt, id: 85, print_job_id: 323 }],
          next_cursor: "new",
        }),
        [`GET ${pageUrl}&cursor=new`]: json({ items: [receipt], next_cursor: null }),
      });
      const before = app.requests().length;

      await userEvent.click(screen.getByRole("button", { name: "Refresh receipts" }));

      expect(await screen.findByRole("button", { name: "Review print #323" })).toBeVisible();
      expect(screen.getAllByRole("button", { name: "Review print #321" })).toHaveLength(1);
      expect(screen.queryByRole("button", { name: "Review print #322" })).toBeNull();
      expect(screen.getByRole("combobox", { name: "Receipt filter" })).toHaveValue("needs_review");
      expect(
        app
          .requests()
          .slice(before)
          .map(({ method, url }) => [method, url]),
      ).toEqual([
        ["GET", pageUrl],
        ["GET", `${pageUrl}&cursor=new`],
      ]);
    });

    it("directs uncertain consumption to the original spool", async () => {
      renderConsumption({
        [`GET ${detailPath}`]: json({ ...receipt, target_matches_current: false }),
      });
      const dialog = await openReceipt();

      expect(await dialog.findByText(/Spoolman may have applied the deduction/)).toBeVisible();
      expect(dialog.getByText(/original Spoolman connection could differ/)).toBeVisible();
      expect(dialog.getByRole("button", { name: "Record resolution" })).toBeDisabled();
    });

    it.each([
      ["measured", /Spool #45 · 2.98\s?g measured/],
      ["estimated", /Spool #45 · 2.98\s?g estimated/],
    ])("labels a weight that is %s", async (basis, label) => {
      renderConsumption({
        [`GET ${listPath}`]: json({ items: [{ ...receipt, basis }], next_cursor: null }),
      });

      expect(await screen.findByText(label)).toBeVisible();
    });

    it("distinguishes a hold from a possible deduction", async () => {
      renderConsumption({
        [`GET ${detailPath}`]: json({ ...receipt, effect: "none", reason: "provider_timeout" }),
      });
      const dialog = await openReceipt();

      expect(await dialog.findByText(/PrintStash held the deduction/)).toBeVisible();
      expect(dialog.queryByText(/may have applied the deduction/)).toBeNull();
    });

    it("leaves an in-flight receipt unavailable for reconciliation", async () => {
      renderConsumption({ [`GET ${detailPath}`]: json({ ...receipt, can_reconcile: false }) });
      const dialog = await openReceipt();

      expect(await dialog.findByText(/This receipt can’t be resolved yet/)).toBeVisible();
      expect(dialog.queryByRole("button", { name: "Record resolution" })).toBeNull();
    });

    it.each([409, 412, 428, 503])(
      "requires a current receipt before re-submitting after HTTP %i",
      async (status) => {
        const app = renderConsumption({
          [`POST ${reconcilePath}`]: json({ detail: "edit_conflict" }, status),
        });
        const dialog = await recordAlreadyAccounted();
        const check = await dialog.findByRole("button", { name: "Check latest receipt" });
        expect(dialog.getByRole("button", { name: "Record resolution" })).toBeDisabled();

        app.route({ [`GET ${detailPath}`]: json({ ...receipt, edit_version: 3 }) });
        await userEvent.click(check);

        expect(await dialog.findByText(/Latest receipt loaded/)).toBeVisible();
        expect(dialog.getByRole("radio", { name: "Already accounted for" })).toBeChecked();
        expect(dialog.getByRole("button", { name: "Record resolution" })).toBeEnabled();
        expect(
          app.requestsWithMethod("POST").filter(({ url }) => url === reconcilePath),
        ).toHaveLength(1);
      },
    );

    it("confirms a lost save response by reading the same resolved receipt", async () => {
      const app = renderConsumption({
        [`POST ${reconcilePath}`]: json({ detail: "unavailable" }, 503),
      });
      const dialog = await recordAlreadyAccounted();
      const check = await dialog.findByRole("button", { name: "Check latest receipt" });
      app.route({
        [`GET ${detailPath}`]: json({
          ...receipt,
          state: "reconciled",
          can_reconcile: false,
          resolution: "already_accounted",
          edit_version: 3,
        }),
      });

      await userEvent.click(check);

      const recorded = await screen.findByText("Resolution recorded: Already accounted for");
      expect(recorded).toHaveFocus();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(
        app.requestsWithMethod("POST").filter(({ url }) => url === reconcilePath),
      ).toHaveLength(1);
    });

    it("rejects a replacement receipt after database history changes", async () => {
      const app = renderConsumption({
        [`POST ${reconcilePath}`]: json({ detail: "edit_conflict" }, 412),
      });
      const dialog = await recordAlreadyAccounted();
      const check = await dialog.findByRole("button", { name: "Check latest receipt" });
      app.route({
        [`GET ${detailPath}`]: json({
          ...receipt,
          state: "reconciled",
          can_reconcile: false,
          resolution: "adjusted_externally",
          edit_epoch: "b".repeat(32),
        }),
      });

      await userEvent.click(check);

      expect(await dialog.findByRole("alert")).toHaveTextContent("The database history changed.");
      expect(dialog.queryByText(/Adjusted in Spoolman/)).toBeNull();
      expect(dialog.queryByRole("button", { name: "Record resolution" })).toBeNull();
      expect(
        app.requestsWithMethod("POST").filter(({ url }) => url === reconcilePath),
      ).toHaveLength(1);
    });

    it("clears cached receipts when reconciliation is forbidden", async () => {
      renderConsumption({ [`POST ${reconcilePath}`]: json({ detail: "forbidden" }, 403) });
      await recordAlreadyAccounted();

      const group = within(screen.getByRole("group", { name: "Consumption to review" }));
      expect(await group.findByRole("alert")).toHaveTextContent("Administrator access is required");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(group.queryByText(/Workshop · Print/)).toBeNull();
    });

    it("retires the receipt dialog when the session changes", async () => {
      const pending = Promise.withResolvers<Response>();
      let activeSignal: AbortSignal | null | undefined;
      renderConsumption({
        [`POST ${reconcilePath}`]: (_path, init) => {
          activeSignal = init?.signal;
          return pending.promise;
        },
      });
      await recordAlreadyAccounted();

      await act(async () => clearLogin());

      expect(activeSignal?.aborted).toBe(true);
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.queryByRole("group", { name: "Consumption to review" })).toBeNull();
      await act(async () => pending.resolve(json(receipt)));
    });

    it("blocks another resolution while acknowledgement is pending", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderConsumption({ [`POST ${reconcilePath}`]: () => pending.promise });
      const dialog = await recordAlreadyAccounted();

      expect(dialog.getByRole("button", { name: "Record resolution" })).toBeDisabled();
      expect(dialog.getByRole("button", { name: "Cancel" })).toBeDisabled();
      expect(
        app.requestsWithMethod("POST").filter(({ url }) => url === reconcilePath),
      ).toHaveLength(1);
      await act(async () => pending.resolve(json({ detail: "unavailable" }, 503)));
    });

    it("saves the selected local reconciliation with its receipt version", async () => {
      const user = userEvent.setup();
      const detail = `${listPath}/83`;
      const reconciled = {
        ...receipt,
        state: "reconciled",
        can_reconcile: false,
        resolution: "already_accounted",
        resolved_at: "2026-12-11T21:17:11Z",
        edit_version: 3,
      };
      let receivedBase: string | null = null;
      const detailAnswer = json(receipt);
      detailAnswer.headers.set("ETag", tag);
      const app = renderSettings({
        at: "/?section=spoolman",
        routes: {
          "GET /api/v1/spoolman": json(disabled),
          [`GET ${listPath}`]: () =>
            receivedBase === null ? listAnswer.clone() : json({ items: [], next_cursor: null }),
          [`GET ${detail}`]: detailAnswer,
          [`POST ${detail}/reconcile`]: (_url, init) => {
            receivedBase = new Headers(init?.headers).get("If-Match");
            const response = json(reconciled);
            response.headers.set("ETag", `"spoolman-consumption-83-e${receipt.edit_epoch}-v3"`);
            return response;
          },
        },
      });

      await user.click(await screen.findByRole("button", { name: /^Review/ }));
      const review = within(await screen.findByRole("dialog"));
      await user.click(await review.findByRole("radio", { name: "Already accounted for" }));
      await user.click(review.getByRole("button", { name: "Record resolution" }));

      await waitFor(() => expect(receivedBase).toBe(tag));
      const writes = app.requestsWithMethod("POST").filter(({ url }) => url.startsWith(listPath));
      expect(writes.map(({ body }) => JSON.parse(body))).toEqual([
        { resolution: "already_accounted" },
      ]);
    });

    describe("a tray nobody chose a spool for", () => {
      const spoolPath = `${detailPath}/spool`;
      const unknown = {
        ...receipt,
        spool_id: null,
        feed_key: "ams:0:2",
        basis: "estimated",
        reason: "spool_not_chosen",
        effect: "none",
      };
      const writing = {
        ...disabled,
        enabled: true,
        base_url: "http://spoolman.invalid",
        write_enabled: true,
        connected: true,
      };
      const spools = [
        aSpool({ id: 7, filament_name: "Red PLA", selection_target: "home" }),
        aSpool({ id: 8, filament_name: "Old PLA", selection_target: null }),
      ];

      function renderUnknown(routes: RouteTable = {}) {
        return renderConsumption({
          "GET /api/v1/spoolman": json(writing),
          [`GET ${listPath}`]: json({ items: [unknown], next_cursor: null }),
          [`GET ${detailPath}`]: json(unknown),
          "GET /api/v1/spoolman/spools": json(spools),
          ...routes,
        });
      }

      async function chooseSpool(name: RegExp) {
        const dialog = await openReceipt();
        const picker = await dialog.findByRole("button", { name: /Spool in the tray/ });
        await waitFor(() => expect(picker).toBeEnabled());
        await userEvent.click(picker);
        await userEvent.click(await screen.findByRole("option", { name }));
        return dialog;
      }

      it("names the tray in the list", async () => {
        renderUnknown();

        expect(await screen.findByText(/AMS A3 · 2.98 g estimated/)).toBeVisible();
      });

      it("deducts from the spool a person names", async () => {
        const app = renderUnknown({
          [`POST ${spoolPath}`]: json({
            ...unknown,
            spool_id: 7,
            reason: "interrupted_before_dispatch",
            edit_version: 3,
          }),
        });
        const dialog = await chooseSpool(/Red PLA/);
        await userEvent.click(dialog.getByRole("button", { name: "Deduct" }));

        const sent = await screen.findByText("PrintStash is deducting the filament from spool #7.");
        expect(sent).toHaveFocus();
        const [write] = app.requestsWithMethod("POST").filter(({ url }) => url === spoolPath);
        expect(JSON.parse(write.body)).toEqual({ spool_id: 7, spool_selection_target: "home" });
      });

      it("deducts nothing before a spool is named", async () => {
        renderUnknown();
        const dialog = await openReceipt();

        expect(await dialog.findByRole("button", { name: "Deduct" })).toBeDisabled();
      });

      it.each([
        [{ enabled: false }, "Spoolman integration is off."],
        [{ write_enabled: false }, "Consumption write-back is off."],
      ])("says why it cannot deduct with %o", async (settings, reason) => {
        renderUnknown({ "GET /api/v1/spoolman": json({ ...writing, ...settings }) });
        const dialog = await openReceipt();

        expect(await dialog.findByText(reason)).toBeVisible();
        expect(dialog.getByRole("button", { name: /Spool in the tray/ })).toBeDisabled();
      });

      it("can be settled without a deduction", async () => {
        const app = renderUnknown({
          [`POST ${reconcilePath}`]: json({
            ...unknown,
            state: "reconciled",
            can_reconcile: false,
            resolution: "already_accounted",
            edit_version: 3,
          }),
        });
        await recordAlreadyAccounted();

        await screen.findByText("Resolution recorded: Already accounted for");
        expect(app.requestsWithMethod("POST").some(({ url }) => url === spoolPath)).toBe(false);
      });

      it("never sends a second deduction after a lost answer", async () => {
        const app = renderUnknown({ [`POST ${spoolPath}`]: json({ detail: "unavailable" }, 503) });
        const dialog = await chooseSpool(/Red PLA/);
        await userEvent.click(dialog.getByRole("button", { name: "Deduct" }));
        app.route({
          [`GET ${detailPath}`]: json({
            ...unknown,
            spool_id: 7,
            state: "applied",
            reason: "applied",
            effect: "confirmed",
            can_reconcile: false,
            edit_version: 5,
          }),
        });

        await userEvent.click(await dialog.findByRole("button", { name: "Check latest receipt" }));

        expect(await dialog.findByText(/Spool #7/)).toBeVisible();
        expect(dialog.queryByRole("button", { name: "Deduct" })).toBeNull();
      });

      it("offers another try when the spools cannot be read", async () => {
        renderUnknown({
          "GET /api/v1/spoolman/spools": json({ detail: "spoolman_unreachable" }, 502),
        });
        const dialog = await openReceipt();

        expect(await dialog.findByRole("button", { name: "Retry" })).toBeVisible();
        expect(dialog.getByRole("button", { name: "Deduct" })).toBeDisabled();
      });
    });

    it("hides consumption receipt queries from a shared account", async () => {
      const app = renderSettings({
        at: "/?section=spoolman",
        auth: memberSession(),
        routes: { [`GET ${listPath}`]: listAnswer },
      });

      expect(
        await screen.findByText("Only an administrator can configure Spoolman."),
      ).toBeVisible();
      expect(screen.queryByRole("heading", { name: "Consumption to review" })).toBeNull();
      expect(app.requestsWithMethod("GET").some(({ url }) => url.startsWith(listPath))).toBe(false);
    });
  });

  describe("choosing a section", () => {
    it("loads vault totals only when Overview is selected", async () => {
      const app = renderSettings({ at: "/settings?section=design" });
      const nav = await screen.findByRole("navigation", { name: "Settings sections" });
      await act(async () => app.client.invalidateQueries({ queryKey: queryKeys.vaultStats }));
      const reads = () => app.requests().filter((r) => r.url === "/api/v1/models/stats");
      expect(reads()).toHaveLength(0);
      await userEvent.click(within(nav).getByRole("button", { name: "Overview" }));
      await waitFor(() => expect(reads()).toHaveLength(1));
    });

    it("does not check for releases or server health in standalone Trash", async () => {
      const app = renderSettings({ at: "/settings?section=trash" });
      expect(await screen.findByRole("heading", { name: "Trash" })).toBeVisible();
      expect(app.requests().filter((r) => r.url.startsWith("/api/v1/health/"))).toHaveLength(0);
    });

    it("opens the overview by default", async () => {
      renderSettings();

      expect(await screen.findByRole("navigation", { name: "Settings sections" })).toBeVisible();
    });

    it("opens energy connections independently of Spoolman", async () => {
      renderSettings({ at: "/settings?section=energy" });
      expect(await screen.findByRole("button", { name: "Add connection" })).toBeVisible();
      expect(await screen.findByText("No energy connections yet.")).toBeVisible();
    });

    it("separates remote connections from Library sources", async () => {
      renderSettings();

      const nav = await screen.findByRole("navigation", { name: "Settings sections" });
      expect(within(nav).getByRole("button", { name: "Library sources" })).toBeVisible();
      expect(within(nav).getByRole("button", { name: "Remote storage" })).toBeVisible();
    });

    it("keeps keyboard focus on the active Settings control when its language changes", async () => {
      renderSettings({ at: "/settings?section=design" });
      const nav = await screen.findByRole("navigation", { name: "Settings sections" });
      within(nav).getByRole("button", { name: "Appearance" }).focus();

      await act(async () => setLocale("fr"));

      expect(within(nav).getByRole("button", { name: "Apparence" })).toHaveFocus();
    });

    it.each([
      "access",
      "api",
      "storage",
      "backup",
      "remote-storage",
      "imports",
      "maintenance",
      "libraries",
      "notifications",
      "sso",
      "spoolman",
      "energy",
      "failure-alerts",
      "design",
      "previews",
      "gpu",
      "about",
    ])("opens the %s section from the URL", async (section) => {
      renderSettings({ at: `/settings?section=${section}` });

      // Every section has to render something rather than throwing: this page is
      // where an operator looks when the deployment is already unwell.
      expect(await screen.findByRole("navigation", { name: "Settings sections" })).toBeVisible();
    });

    it("sends an old Pricing address to Profiles", async () => {
      renderSettings(
        { at: "/settings?section=pricing" },
        <>
          <SettingsPanel />
          <Address />
        </>,
      );

      await waitFor(() =>
        expect(screen.getByTestId("address")).toHaveTextContent("/profiles?tab=pricing"),
      );
    });

    it("sends a member's old Users & Access address to their API keys", async () => {
      renderSettings({ at: "/settings?section=access", auth: memberSession() });

      expect(
        await screen.findByRole("heading", { level: 1, name: "API & assistants" }),
      ).toBeVisible();
    });

    it("falls back to the overview for a section nobody ships", async () => {
      // A stale bookmark must not produce a blank page with no way forward.
      renderSettings({ at: "/settings?section=not-a-section" });

      expect(await screen.findByRole("navigation", { name: "Settings sections" })).toBeVisible();
    });

    it("moves the section into the URL when one is chosen", async () => {
      const user = userEvent.setup();
      renderSettings();
      const nav = await screen.findByRole("navigation", { name: "Settings sections" });

      await user.click(within(nav).getByRole("button", { name: "Appearance" }));

      expect(await screen.findByRole("heading", { name: "Appearance" })).toBeVisible();
    });
  });

  describe("searching the settings", () => {
    async function search(text: string) {
      renderSettings(
        {},
        <>
          <SettingsPanel />
          <Address />
        </>,
      );
      const nav = await screen.findByRole("navigation", { name: "Settings sections" });
      await userEvent.type(within(nav).getByRole("searchbox", { name: "Search settings" }), text);
      return within(nav);
    }

    it.each([
      ["espanol", "Español"],
      ["francais", "Français"],
      ["Deutsch", "Deutsch"],
      ["日本語", "日本語"],
      ["简体中文", "简体中文"],
      ["English", "English"],
    ])("finds Appearance by native language name %s", async (query, name) => {
      const nav = await search(query);

      expect(nav.getByRole("button", { name: /^Appearance/ })).toHaveTextContent(name);
    });

    it("shows the word that made a section match", async () => {
      const nav = await search("chrome");

      expect(nav.getByRole("button", { name: /^Browser extension/ })).toHaveTextContent("Chrome");
    });

    it("opens the match on Enter", async () => {
      await search("permissions{Enter}");

      expect(await screen.findByRole("heading", { level: 1, name: "Users" })).toBeVisible();
    });

    it.each(["margin", "profit"])("finds Pricing where it lives now by %s", async (word) => {
      const nav = await search(word);

      await userEvent.click(nav.getByRole("button", { name: /^Pricing/ }));

      expect(screen.getByTestId("address")).toHaveTextContent("/profiles?tab=pricing");
    });

    it("says when nothing matches", async () => {
      const nav = await search("zzz");

      expect(nav.getByText("No settings match")).toBeVisible();
    });
  });

  describe("the overview", () => {
    it("reports the deployment's health", async () => {
      renderSettings();

      expect(await screen.findByText(/0\.12\.1/)).toBeInTheDocument();
    });

    it.each([
      { label: "a member", auth: memberSession() },
      { label: "a visitor", auth: memberSession({ user: null }) },
    ])("omits unavailable health rows for $label", async ({ auth }) => {
      renderSettings({ auth });

      const system = await screen.findByRole("group", { name: "System" });
      expect(within(system).getByText("Storage")).toBeVisible();
      expect(within(system).queryByText("PrintStash")).not.toBeInTheDocument();
      expect(within(system).queryByText("Database")).not.toBeInTheDocument();
    });

    it("shows restart when the deployment supervisor supports it", async () => {
      renderSettings({
        routes: {
          "GET /api/v1/health/details": json({
            ...HEALTH,
            capabilities: { restart: true },
          }),
        },
      });

      expect(await screen.findByRole("button", { name: "Restart PrintStash" })).toBeVisible();
    });

    it("hides restart when no deployment supervisor is configured", async () => {
      renderSettings();
      await screen.findByText(/0\.12\.1/);

      expect(screen.queryByRole("button", { name: "Restart PrintStash" })).toBeNull();
    });

    it("hides restart from non-admin users", async () => {
      renderSettings({
        auth: memberSession(),
        routes: {
          "GET /api/v1/health/details": json({
            ...HEALTH,
            capabilities: { restart: true },
          }),
        },
      });

      expect(await screen.findByRole("navigation", { name: "Settings sections" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Restart PrintStash" })).toBeNull();
    });

    it("confirms the restart request", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        routes: {
          "GET /api/v1/health/details": json({
            ...HEALTH,
            capabilities: { restart: true },
          }),
          "POST /api/v1/system/restart": json({ status: "restart_requested" }, 202),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Restart PrintStash" }));

      const dialog = screen.getByRole("dialog", { name: "Restart PrintStash?" });
      expect(dialog).toHaveTextContent("container or service supervisor");
      await user.click(within(dialog).getByRole("button", { name: "Restart now" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) => call.url.endsWith("/system/restart")),
        ).toBe(true),
      );
      expect(
        await screen.findByText("Restart requested. PrintStash will be back shortly."),
      ).toBeVisible();
    });

    it("keeps restart confirmation open when the request fails", async () => {
      const user = userEvent.setup();
      renderSettings({
        routes: {
          "GET /api/v1/health/details": json({
            ...HEALTH,
            capabilities: { restart: true },
          }),
          "POST /api/v1/system/restart": json({ detail: "restart_failed" }, 500),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Restart PrintStash" }));

      const dialog = screen.getByRole("dialog", { name: "Restart PrintStash?" });
      await user.click(within(dialog).getByRole("button", { name: "Restart now" }));

      expect(
        await screen.findByText(
          "The server could not restart. Check the server logs and try again.",
        ),
      ).toBeVisible();
      expect(screen.getByRole("dialog", { name: "Restart PrintStash?" })).toBeVisible();
    });

    it("stays usable when the health check fails", async () => {
      // The one screen an operator opens when things are broken must not itself
      // break because the thing it reports on is down.
      renderSettings({
        routes: { "GET /api/v1/health/details": json({ detail: "unavailable" }, 503) },
      });

      expect(await screen.findByRole("navigation", { name: "Settings sections" })).toBeVisible();
    });

    it("explains when the storage root is read-only", async () => {
      renderSettings({
        routes: {
          "GET /api/v1/health/details": json({
            ...HEALTH,
            status: "degraded",
            components: {
              database: { ok: true },
              storage: {
                ok: false,
                provider: "local",
                tier: "guarded",
                diagnostics: { root_bindings: { data: "binding_missing" } },
              },
            },
          }),
        },
      });

      expect(await screen.findByRole("alert")).toHaveTextContent("Storage is read-only");
      expect(screen.getByRole("alert")).toHaveTextContent(".printstash-storage-root.json");
      expect(screen.getByRole("alert")).toHaveTextContent("Do not acknowledge this warning");
    });

    it("warns when imports copy every file instead of hard-linking", async () => {
      renderSettings({
        routes: {
          "GET /api/v1/health/details": json({
            ...HEALTH,
            components: {
              database: { ok: true },
              storage: {
                ok: true,
                provider: "local",
                tier: "verified",
                diagnostics: { staged_hardlink: false },
              },
            },
          }),
        },
      });

      expect(await screen.findByText("Imports are copied, not hard-linked")).toBeInTheDocument();
    });

    it("re-checks for a release when asked", async () => {
      const user = userEvent.setup();
      const { requests } = renderSettings();
      await screen.findByRole("navigation", { name: "Settings sections" });

      const check = screen.queryByRole("button", { name: /Check for updates|Check now/ });
      await user.click(check ?? screen.getAllByRole("button")[0]);

      await waitFor(() => expect(requests().length).toBeGreaterThan(0));
    });
  });

  it("keeps backup controls out of the storage section", async () => {
    renderSettings({ at: "/settings?section=storage" });

    const migration = await screen.findByRole("button", { name: "Plan the move" });
    expect(migration).toBeVisible();
    // jsdom has no layout. The phone browser test checks the revealed form's position.
    migration.scrollIntoView = vi.fn<typeof migration.scrollIntoView>();
    await userEvent.click(migration);
    expect(migration).toHaveAttribute("aria-expanded", "true");
    expect(
      await screen.findByRole("region", { name: "Move your files to another place" }),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Back up now" })).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Usage" }));
    expect(screen.getByRole("heading", { name: "Space in use" })).toBeVisible();
  });

  it("keeps model matching out of maintenance", async () => {
    renderSettings({ at: "/settings?section=maintenance" });
    expect(await screen.findByRole("button", { name: "Run quick check" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Similar models" })).toBeNull();
  });

  describe("retention configuration editing", () => {
    it("opens the standalone workspace from the legacy Trash settings link", async () => {
      renderSettings({ at: "/settings?section=trash&view=settings" });
      expect(await screen.findByRole("heading", { name: "Trash" })).toBeVisible();
      expect(screen.getByRole("form", { name: "Trash retention" })).toBeVisible();
      expect(screen.queryByRole("navigation", { name: "Settings sections" })).toBeNull();
    });
    it("keeps retention editing unavailable to members", async () => {
      const app = renderSettings({ at: "/settings?section=trash", auth: memberSession() });
      const input = await screen.findByLabelText("Keep deleted items for");
      expect(input).toBeDisabled();
      await waitFor(() =>
        expect(
          app.requestsWithMethod("GET").some((request) => request.url === "/api/v1/models/trash"),
        ).toBe(true),
      );
      expect(
        app.requestsWithMethod("GET").filter((request) => request.url === "/api/v1/config"),
      ).toHaveLength(0);
      expect(screen.getByRole("button", { name: "Save retention" })).toBeDisabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });
    it("explains a negative retention below the field", async () => {
      renderSettings({ at: "/settings?section=trash" });
      const input = await screen.findByLabelText("Keep deleted items for");
      await waitFor(() => expect(input).toBeEnabled());
      await userEvent.clear(input);
      await userEvent.type(input, "-5");
      expect(await screen.findByRole("alert")).toHaveTextContent("Enter a whole number of days");
      expect(input).toBeInvalid();
    });
    it("retries a failed trash configuration read", async () => {
      let reads = 0;
      renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": () =>
            ++reads === 1 ? json({ detail: "unavailable" }, 503) : json(VAULT_CONFIG),
        },
      });
      const input = await screen.findByLabelText("Keep deleted items for");
      expect(input).toBeDisabled();
      await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
      await waitFor(() => expect(input).toBeEnabled());
      expect(reads).toBe(2);
    });
    it.each([{ section: "trash", label: "Keep deleted items for", field: "trash_retention_days" }])(
      "$section: keeps a retention draft across configuration refresh",
      async ({ section, label, field }) => {
        const writes: Headers[] = [];
        const app = renderSettings({
          at: `/settings?section=${section}`,
          routes: {
            "PUT /api/v1/config": (_url, init) => {
              writes.push(new Headers(init?.headers));
              return json({ detail: "edit_conflict" }, 412);
            },
          },
        });
        const input = await screen.findByLabelText(label);
        await waitFor(() => expect(input).toBeEnabled());
        await userEvent.clear(input);
        await userEvent.type(input, "14");
        await act(async () => {
          app.client.setQueryData(queryKeys.vaultConfig, {
            ...VAULT_CONFIG,
            edit_version: 2,
            [field]: 9,
          });
        });
        expect(input).toHaveValue(14);
        await userEvent.click(screen.getByRole("button", { name: "Save retention" }));
        await screen.findByRole("button", { name: "Review latest version" });
        expect(writes[0].get("If-Match")).toBe(`"vault-config-e${VAULT_CONFIG.edit_epoch}-v1"`);
      },
    );
    it.each([{ section: "trash", label: "Keep deleted items for", field: "trash_retention_days" }])(
      "$section: reviews a retention conflict before saving revised days",
      async ({ section, label, field }) => {
        let reads = 0;
        const writes: Headers[] = [];
        const app = renderSettings({
          at: `/settings?section=${section}`,
          routes: {
            "GET /api/v1/config": () =>
              json({ ...VAULT_CONFIG, edit_version: ++reads, [field]: reads === 1 ? 30 : 9 }),
            "PUT /api/v1/config": (_url, init) => {
              writes.push(new Headers(init?.headers));
              return writes.length === 1
                ? json({ detail: "edit_conflict" }, 412)
                : json({ ...VAULT_CONFIG, edit_version: 3, [field]: 18 });
            },
          },
        });
        const input = await screen.findByLabelText(label);
        await waitFor(() => expect(input).toBeEnabled());
        await userEvent.clear(input);
        await userEvent.type(input, "14");
        await userEvent.click(screen.getByRole("button", { name: "Save retention" }));
        await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
        const review = await screen.findByRole("region", { name: "Latest saved version" });
        expect(within(review).getByText("9")).toBeVisible();
        await userEvent.clear(input);
        await userEvent.type(input, "18");
        await userEvent.click(
          screen.getByRole("button", { name: "Save my draft against this version" }),
        );
        await waitFor(() => expect(writes).toHaveLength(2));
        await waitFor(() => expect(input).toBeEnabled());
        expect(writes[1].get("If-Match")).toBe(`"vault-config-e${VAULT_CONFIG.edit_epoch}-v2"`);
        expect(JSON.parse(app.requestsWithMethod("PUT")[1].body)).toEqual({ [field]: 18 });
        expect(input).toHaveValue(18);
      },
    );
    it("refreshes trash without replacing retention input", async () => {
      const app = renderSettings({ at: "/settings?section=trash" });
      const input = await screen.findByLabelText("Keep deleted items for");
      await waitFor(() => expect(input).toBeEnabled());
      await userEvent.clear(input);
      await userEvent.type(input, "14");
      const reads = app.requestsWithMethod("GET").filter((r) => r.url === "/api/v1/config").length;
      await userEvent.click(screen.getByRole("button", { name: /^Refresh$/ }));
      await waitFor(() =>
        expect(
          app.requestsWithMethod("GET").filter((r) => r.url === "/api/v1/models/trash"),
        ).toHaveLength(2),
      );
      expect(input).toHaveValue(14);
      expect(app.requestsWithMethod("GET").filter((r) => r.url === "/api/v1/config")).toHaveLength(
        reads,
      );
    });
    it("rejects an empty trash retention draft", async () => {
      const app = renderSettings({ at: "/settings?section=trash" });
      const input = await screen.findByLabelText("Keep deleted items for");
      await waitFor(() => expect(input).toBeEnabled());
      await userEvent.clear(input);
      expect(screen.getByRole("button", { name: "Save retention" })).toBeDisabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });
  });

  describe("trash retention", () => {
    it("saves the retention window", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "PUT /api/v1/config": json({ ...VAULT_CONFIG, edit_version: 2, trash_retention_days: 7 }),
        },
      });
      const days = await screen.findByLabelText("Keep deleted items for");
      await waitFor(() => expect(days).toBeEnabled());
      await user.clear(days);
      await user.type(days, "7");

      await user.click(screen.getByRole("button", { name: /Save retention/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          trash_retention_days: 7,
        }),
      );
    });

    it("offers no purge when retention is set to keep forever", async () => {
      // -1 means nothing ever expires, so "purge expired" would delete nothing
      // and read as though the setting were being ignored.
      renderSettings({ at: "/settings?section=trash" });
      const days = await screen.findByLabelText("Keep deleted items for");

      fireEvent.change(days, { target: { value: "-1" } });

      expect(screen.getByRole("button", { name: /Review expired/ })).toBeDisabled();
    });

    it("creates a durable preview without issuing a delete", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: { "POST /api/v1/admin/gc": json(GC_PLAN) },
      });

      await user.click(await screen.findByRole("button", { name: /Review expired/ }));
      await user.click(screen.getByRole("button", { name: "Create preview" }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.endsWith("/admin/gc"))).toBe(
          true,
        ),
      );
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
      expect(await screen.findByText("Preview ready")).toBeVisible();
    });

    it("recovers a preview claimed after the trash section loaded", async () => {
      const user = userEvent.setup();
      let activePlanVisible = false;
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/admin/gc": () => json(activePlanVisible ? GC_PLAN : null),
          "POST /api/v1/admin/gc": () => {
            activePlanVisible = true;
            return json({ detail: "gc_plan_active" }, 409);
          },
        },
      });

      await user.click(await screen.findByRole("button", { name: /Review expired/ }));
      await user.click(screen.getByRole("button", { name: "Create preview" }));

      expect(await screen.findByText("Preview ready")).toBeVisible();
      expect(screen.getByRole("button", { name: /Review expired/ })).toBeDisabled();
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("reports a preview conflict when no active plan can be read", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=trash",
        routes: { "POST /api/v1/admin/gc": json({ detail: "gc_plan_active" }, 409) },
      });

      await user.click(await screen.findByRole("button", { name: /Review expired/ }));
      await user.click(screen.getByRole("button", { name: "Create preview" }));

      expect(
        await screen.findByText(
          "This request could not be completed. Try again. Error: gc_plan_active",
        ),
      ).toBeVisible();
      expect(screen.queryByText("Preview ready")).not.toBeInTheDocument();
    });

    it("aborts an active preview without issuing a destructive transition", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/admin/gc": json(GC_PLAN),
          "POST /api/v1/admin/gc/12/abort": json({ ...GC_PLAN, state: "aborted" }),
        },
      });

      await user.click(await screen.findByRole("button", { name: "Abort plan" }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.endsWith("/gc/12/abort"))).toBe(
          true,
        ),
      );
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
      expect(await screen.findByText("Review dismissed")).toBeVisible();
    });

    it("tells a trashed multipart set from a trashed model at a glance", async () => {
      renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/models/trash": json([TRASHED_MODEL]),
          "GET /api/v1/multipart-models/trash": json([
            {
              id: 9,
              name: "Desk lamp",
              slug: "desk-lamp",
              collection: null,
              part_count: 3,
              deleted_at: "2026-01-02T00:00:00Z",
              expires_at: "2026-02-02T00:00:00Z",
            },
          ]),
        },
      });

      const glyph = (name: string) =>
        screen.getByText(name).closest(".grid")?.querySelector("[aria-hidden] svg");
      expect(await screen.findByText("Desk lamp")).toBeVisible();
      expect(glyph("Desk lamp")).toHaveClass("lucide-blocks");
      expect(glyph("Old bracket")).toHaveClass("lucide-box");
    });

    it("restores a model out of the trash", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/models/trash": json([TRASHED_MODEL]),
          "POST /api/v1/models/7/restore": json({ id: 7 }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Restore/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/restore"))).toBe(true),
      );
    });

    it("asks before deleting a model for good", async () => {
      // Purging is the one action in the vault with nothing behind it.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: { "GET /api/v1/models/trash": json([TRASHED_MODEL]) },
      });

      await user.click(await screen.findByRole("button", { name: /Delete/ }));

      expect(requestsWithMethod("DELETE").some((call) => call.url.includes("/models/7"))).toBe(
        false,
      );
    });

    it("purges the model once the operator confirms", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, storage_tier: "unguarded" }),
          "GET /api/v1/models/trash": json([TRASHED_MODEL]),
          "DELETE /api/v1/models/7": json(null, 204),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Delete/ }));

      await user.click(await screen.findByRole("button", { name: "Remove from catalog" }));

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.includes("/models/7"))).toBe(
          true,
        ),
      );
    });

    it("restores every selected model out of the trash", async () => {
      const user = userEvent.setup();
      const second = { ...TRASHED_MODEL, id: 8, name: "Old hook" };
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/models/trash": json([TRASHED_MODEL, second]),
          "POST /api/v1/models/7/restore": json({ id: 7 }),
          "POST /api/v1/models/8/restore": json({ id: 8 }),
        },
      });

      await user.click(await screen.findByRole("checkbox", { name: "Select all deleted items" }));
      await user.click(screen.getByRole("button", { name: "Restore selected" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST")
            .filter((call) => call.url.includes("/restore"))
            .map((call) => new URL(call.url, "http://test").pathname),
        ).toEqual(["/api/v1/models/7/restore", "/api/v1/models/8/restore"]),
      );
    });

    it("deletes only the models that were ticked once the operator confirms", async () => {
      const user = userEvent.setup();
      const second = { ...TRASHED_MODEL, id: 8, name: "Old hook" };
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, storage_tier: "unguarded" }),
          "GET /api/v1/models/trash": json([TRASHED_MODEL, second]),
          "DELETE /api/v1/models/8": json(null, 204),
        },
      });

      await user.click(
        await screen.findByRole("checkbox", { name: "Select deleted model Old hook" }),
      );
      await user.click(screen.getByRole("button", { name: "Delete selected" }));
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
      await user.click(await screen.findByRole("button", { name: "Remove from catalog" }));

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").map((call) => call.url)).toEqual([
          expect.stringContaining("/models/8"),
        ]),
      );
    });

    it("deletes every selected model for good, one after another", async () => {
      const user = userEvent.setup();
      const second = { ...TRASHED_MODEL, id: 8, name: "Old hook" };
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, storage_tier: "unguarded" }),
          "GET /api/v1/models/trash": json([TRASHED_MODEL, second]),
          "DELETE /api/v1/models/7": json(null, 204),
          "DELETE /api/v1/models/8": json(null, 204),
        },
      });

      await user.click(await screen.findByRole("checkbox", { name: "Select all deleted items" }));
      await user.click(screen.getByRole("button", { name: "Delete selected" }));
      await user.click(await screen.findByRole("button", { name: "Remove from catalog" }));

      await waitFor(() => expect(requestsWithMethod("DELETE")).toHaveLength(2));
      expect(await screen.findByText("Trash is empty.")).toBeVisible();
    });

    it("lists a trashed collection with where it restores to", async () => {
      renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/collections/trash": json([aTrashedCollection({ descendant_count: 2 })]),
        },
      });

      const region = await screen.findByRole("region", { name: "Deleted items" });
      expect(
        await within(region).findByRole("checkbox", {
          name: "Select deleted collection Old prints",
        }),
      ).toBeVisible();
      expect(within(region).getByText(/Collection · In workshop · 2 subfolders/)).toBeVisible();
    });

    it("restores a collection out of the trash", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/collections/trash": json([aTrashedCollection()]),
          "POST /api/v1/collections/7/restore": json(null, 204),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Restore/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").map((call) => call.url)).toEqual([
          "/api/v1/collections/7/restore",
        ]),
      );
      expect(await screen.findByText("Collection restored.")).toBeVisible();
    });

    it("explains what a collection purge removes before deleting it", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, storage_tier: "verified" }),
          "GET /api/v1/collections/trash": json([aTrashedCollection()]),
          "DELETE /api/v1/collections/7/purge": json({
            purged_model_ids: [],
            purged_collection_ids: [7],
            purged_count: 1,
            storage_cleanup_status: "completed",
          }),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Delete/ }));

      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("its subfolders and their readme images");
      await user.click(within(dialog).getByRole("button", { name: "Delete forever" }));

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").map((call) => call.url)).toEqual([
          "/api/v1/collections/7/purge",
        ]),
      );
    });

    it("names what still needs a collection when its purge is refused", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, storage_tier: "verified" }),
          "GET /api/v1/collections/trash": json([aTrashedCollection()]),
          "DELETE /api/v1/collections/7/purge": json(
            { detail: "collection_has_active_imports" },
            409,
          ),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Delete/ }));
      await user.click(await screen.findByRole("button", { name: "Delete forever" }));

      expect(
        await screen.findByText(/A Pending Import still targets this collection/),
      ).toBeVisible();
      expect(screen.getByText("Old prints")).toBeVisible();
    });

    it("omits live thumbnails from trashed Model rows", async () => {
      const thumbnail = "/api/v1/files/8/thumbnail";
      const app = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/models/trash": json([{ ...TRASHED_MODEL, thumbnail_url: thumbnail }]),
        },
      });

      expect(await screen.findByText(TRASHED_MODEL.name)).toBeVisible();

      expect(app.requestsWithMethod("GET").map((request) => request.url)).not.toContain(thumbnail);
      expect(screen.getByRole("region", { name: "Deleted items" }).querySelector("img")).toBeNull();
    });

    it("shows how long each trashed item has left", async () => {
      const day = 86_400_000;
      const inDays = (days: number) => new Date(Date.now() + days * day).toISOString();
      renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/models/trash": json([
            { ...TRASHED_MODEL, id: 7, name: "Soon gone", expires_at: inDays(1.5) },
            { ...TRASHED_MODEL, id: 8, name: "Later gone", expires_at: inDays(20.5) },
            { ...TRASHED_MODEL, id: 9, name: "Overdue", expires_at: inDays(-2) },
          ]),
        },
      });

      expect(await screen.findByText("2 days left")).toBeVisible();
      expect(screen.getByText("21 days left")).toBeVisible();
      expect(screen.getByText("Expired")).toBeVisible();
    });

    it("offers no bulk action until a model is ticked", async () => {
      renderSettings({
        at: "/settings?section=trash",
        routes: { "GET /api/v1/models/trash": json([TRASHED_MODEL]) },
      });

      await screen.findByText(TRASHED_MODEL.name);

      expect(screen.queryByRole("button", { name: "Restore selected" })).toBeNull();
    });

    it("shows a retained storage result", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, storage_tier: "unguarded" }),
          "GET /api/v1/models/trash": json([TRASHED_MODEL]),
          "DELETE /api/v1/models/7": json({
            purged_model_ids: [7],
            purged_count: 1,
            storage_completed: 0,
            storage_pending: 0,
            storage_blocked: 1,
            storage_cleanup_status: "blocked",
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Delete/ }));
      expect(await screen.findByRole("dialog", { name: "Remove from catalog?" })).toHaveTextContent(
        "Stored bytes are retained",
      );
      await user.click(await screen.findByRole("button", { name: "Remove from catalog" }));

      expect(await screen.findByRole("status")).toHaveTextContent("retained");
    });

    it("requires the exact digest before requesting backup verification", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=trash",
        routes: {
          "GET /api/v1/admin/gc": json(GC_PLAN),
          "POST /api/v1/admin/gc/12/approve": json({
            ...GC_PLAN,
            state: "quarantined",
            backup_id: "backup-1",
            quarantine_until: "2026-02-10T00:00:00Z",
          }),
        },
      });

      const approve = await screen.findByRole("button", {
        name: "Verify backup and quarantine",
      });
      expect(approve).toBeDisabled();
      await user.click(screen.getByLabelText("Cleanup approval code"));
      await user.paste(GC_PLAN.digest);
      expect(approve).toBeEnabled();
      await user.click(approve);

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.endsWith("/gc/12/approve"))).toBe(
          true,
        ),
      );
    });
  });

  describe("about", () => {
    it("omits unavailable member version information", async () => {
      const app = renderSettings({ at: "/settings?section=about", auth: memberSession() });

      expect(await screen.findByText("Latest changes")).toBeVisible();
      expect(screen.queryByText("v0.2.0")).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Check for updates" })).toBeDisabled();
      expect(
        app.requestsWithMethod("GET").filter((request) => request.url.includes("/health/")),
      ).toHaveLength(0);
    });

    it("describes PrintStash as a 3D printing workspace", async () => {
      renderSettings({ at: "/settings?section=about" });

      const version = await screen.findByRole("group", { name: "Version" });
      expect(
        within(version).getByText(
          "A self-hosted 3D printing workspace, from model library to printer.",
        ),
      ).toBeVisible();
    });

    it("shows the version running", async () => {
      renderSettings({ at: "/settings?section=about" });

      expect(await screen.findByText("v0.12.1")).toBeInTheDocument();
    });

    it("shows installed build provenance", async () => {
      renderSettings({ at: "/settings?section=about" });

      const version = await screen.findByRole("group", { name: "Version" });
      expect(within(version).getByText("Installed")).toBeVisible();
      expect(within(version).getByText(/^github\.com\//)).toBeVisible();
      expect(within(version).getByRole("link", { name: "GitHub" })).toHaveAttribute(
        "href",
        expect.stringContaining("https://github.com/"),
      );
    });

    it("links the release notes from the update notice", async () => {
      renderSettings({
        at: "/settings?section=about",
        routes: {
          "GET /api/v1/health/releases/latest": json({
            status: "update_available",
            update_available: true,
            current_version: "0.12.1",
            latest_version: "0.14.0",
            release_url: "https://example.test/releases/v0.14.0",
          }),
        },
      });

      const version = await screen.findByRole("group", { name: "Version" });
      expect(await within(version).findByRole("link", { name: "View release" })).toHaveAttribute(
        "href",
        "https://example.test/releases/v0.14.0",
      );
    });

    it("says the deployment is current", async () => {
      renderSettings({ at: "/settings?section=about" });

      expect(await screen.findByText("Latest published release installed.")).toBeInTheDocument();
    });

    it("says when an update is out", async () => {
      // Self-hosters have no auto-update; this line is the only prompt they get.
      renderSettings({
        at: "/settings?section=about",
        routes: {
          "GET /api/v1/health/releases/latest": json({
            status: "update_available",
            update_available: true,
            current_version: "0.12.1",
            latest_version: "0.14.0",
          }),
        },
      });

      expect(await screen.findByText(/Update available: v0\.14\.0/)).toBeInTheDocument();
    });

    it("says so when the release check itself could not run", async () => {
      // Silence here reads as "you are up to date", which is the one thing it
      // does not know.
      renderSettings({
        at: "/settings?section=about",
        routes: {
          "GET /api/v1/health/releases/latest": json({
            status: "unavailable",
            update_available: false,
            current_version: "0.12.1",
            latest_version: null,
          }),
        },
      });

      expect(
        await screen.findByText("Release check unavailable. Try again later."),
      ).toBeInTheDocument();
    });
  });

  describe("display preferences", () => {
    it("remembers the printer-image choice", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });

      const toggle = await screen.findByRole("switch", {
        name: "Show printer image on printer cards",
      });
      await user.click(toggle);

      expect(toggle).toHaveAttribute("aria-checked", "false");
    });

    it("remembers the known-good choice", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=design",
        routes: {
          "PUT /api/v1/config": json({
            ...VAULT_CONFIG,
            edit_version: 2,
            auto_mark_known_good: true,
          }),
        },
      });

      const toggle = await screen.findByRole("switch", {
        name: "Auto-mark known good on successful print",
      });
      await waitFor(() => expect(toggle).toBeEnabled());
      await user.click(toggle);
      await waitFor(() => expect(toggle).toBeEnabled());

      expect(toggle).toHaveAttribute("aria-checked", "true");
    });
  });

  describe("GPU settings", () => {
    it("opens GPU settings from section navigation", async () => {
      const user = userEvent.setup();
      renderSettings();
      const nav = await screen.findByRole("navigation", { name: "Settings sections" });

      await user.click(within(nav).getByRole("button", { name: "GPU & rendering" }));

      expect(await screen.findByRole("radio", { name: /Most compatible \(WebGL\)/ })).toBeChecked();
    });

    it("saves the renderer choice from the GPU section", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=gpu" });
      const choice = await screen.findByRole("radio", { name: /WebGPU · experimental/ });

      await user.click(choice);

      expect(readPreviewPreferences().meshRenderer).toBe("webgpu");
    });
  });

  describe("preview quality", () => {
    it("offers the preview quality choices", async () => {
      renderSettings({ at: "/settings?section=previews" });

      expect(await screen.findByLabelText("Preview quality")).toBeInTheDocument();
    });

    it("keeps capture resolution out of interactive preview preferences", async () => {
      renderSettings({ at: "/settings?section=previews" });

      await screen.findByLabelText("Preview quality");
      expect(screen.queryByLabelText("Screenshot resolution")).not.toBeInTheDocument();
    });

    it("offers the model image quality choices", async () => {
      renderSettings({ at: "/settings?section=previews" });

      expect(await screen.findByLabelText("Model image quality")).toBeInTheDocument();
    });
  });

  describe("the trash", () => {
    const TRASHED = {
      id: 7,
      name: "Old bracket",
      deleted_at: "2026-01-01T00:00:00Z",
      purge_at: "2026-02-01T00:00:00Z",
      file_count: 2,
      size_bytes: 2048,
      collection: null,
    };

    it("lists what is waiting to be purged", async () => {
      renderSettings({
        at: "/settings?section=trash",
        routes: { "GET /api/v1/models/trash": json([TRASHED]) },
      });

      expect(await screen.findByText("Old bracket")).toBeInTheDocument();
    });

    it("reports how much space the trash is holding", async () => {
      // The number is the reason to empty it; a list with no total makes the
      // decision guesswork.
      renderSettings({
        at: "/settings?section=trash",
        routes: { "GET /api/v1/models/trash": json([TRASHED]) },
      });

      expect(await screen.findByText(/Known model storage:/)).toBeVisible();
    });

    it("says so when the trash is empty", async () => {
      renderSettings({ at: "/settings?section=trash" });

      expect(await screen.findByText("Trash is empty.")).toBeVisible();
      expect(screen.queryByText(/Known model storage:/)).toBeNull();
    });
  });

  describe("exporting the library", () => {
    it("downloads the metadata as JSON", async () => {
      const user = userEvent.setup();
      const { requests } = renderSettings({
        routes: { "GET /api/v1/models/export": json([]) },
      });

      await user.click(await screen.findByRole("button", { name: /JSON/ }));

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("export?format=json"))).toBe(true),
      );
    });

    it("downloads the same metadata as CSV", async () => {
      // Two formats for two audiences: a spreadsheet and a script. Offering one
      // and calling it both is how somebody ends up parsing JSON in Excel.
      const user = userEvent.setup();
      const { requests } = renderSettings({
        routes: { "GET /api/v1/models/export": json([]) },
      });

      await user.click(await screen.findByRole("button", { name: /CSV/ }));

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("export?format=csv"))).toBe(true),
      );
    });

    it("exports a full archive for moving to another installation", async () => {
      const user = userEvent.setup();
      const { requests } = renderSettings({
        routes: { "GET /api/v1/models/library-archive": json([]) },
      });

      await user.click(await screen.findByRole("button", { name: /Export full library/ }));

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("library-archive"))).toBe(true),
      );
    });

    it("surfaces an export the server refused", async () => {
      const user = userEvent.setup();
      renderSettings({
        routes: { "GET /api/v1/models/export": json({ detail: "export_too_large" }, 413) },
      });

      await user.click(await screen.findByRole("button", { name: /JSON/ }));

      expect(
        await screen.findByText("The export is too large. Select fewer models and try again."),
      ).toBeInTheDocument();
    });
  });

  describe("display preferences", () => {
    it.each([412, 503])(
      "%s: reviews a conflicting display currency before saving again",
      async (status) => {
        let reads = 0;
        const writes: Headers[] = [];
        const app = renderSettings({
          at: "/settings?section=design",
          routes: {
            "GET /api/v1/config": () =>
              json({
                ...VAULT_CONFIG,
                edit_version: ++reads,
                currency: reads === 1 ? "USD" : "GBP",
              }),
            "PUT /api/v1/config": (_url, init) => {
              writes.push(new Headers(init?.headers));
              return writes.length === 1
                ? json({ detail: "edit_conflict" }, status)
                : json({ ...VAULT_CONFIG, edit_version: 3, currency: "EUR" });
            },
          },
        });
        const input = await screen.findByLabelText("Display currency");
        await waitFor(() => expect(input).toBeEnabled());
        await userEvent.selectOptions(input, "EUR");
        const review = await screen.findByRole("button", { name: "Review latest version" });
        expect(input).toHaveValue("EUR");
        expect(input).toBeDisabled();
        expect(writes).toHaveLength(1);
        await userEvent.click(review);
        const latest = await screen.findByRole("region", { name: "Latest saved version" });
        expect(within(latest).getByText("GBP")).toBeVisible();
        expect(input).toHaveValue("EUR");
        await userEvent.click(
          screen.getByRole("button", { name: "Save my draft against this version" }),
        );
        await waitFor(() => expect(input).toBeEnabled());
        expect(input).toHaveValue("EUR");
        expect(writes[0].get("If-Match")).toBe(`"vault-config-e${VAULT_CONFIG.edit_epoch}-v1"`);
        expect(writes[1].get("If-Match")).toBe(`"vault-config-e${VAULT_CONFIG.edit_epoch}-v2"`);
        expect(app.client.getQueryData(queryKeys.vaultConfig)).toMatchObject({
          currency: "EUR",
          edit_version: 3,
        });
      },
      // Full Settings rendering plus two saves and a review exceeds five seconds
      // under V8 coverage; individual UI/network waits retain their own bounds.
      15_000,
    );
    it("retires a pending preference review on logout", async () => {
      let reads = 0;
      const pending = Promise.withResolvers<Response>();
      const app = renderSettings({
        at: "/settings?section=design",
        routes: {
          "GET /api/v1/config": () => (++reads === 1 ? json(VAULT_CONFIG) : pending.promise),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const input = await screen.findByLabelText("Display currency");
      await waitFor(() => expect(input).toBeEnabled());
      await userEvent.selectOptions(input, "EUR");
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
      await act(async () => {
        clearLogin();
        pending.resolve(json({ ...VAULT_CONFIG, edit_version: 2, currency: "GBP" }));
      });
      expect(
        screen.queryByRole("region", { name: "Latest saved version" }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Save my draft against this version" }),
      ).not.toBeInTheDocument();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
    it("adopts a reviewed preference without another write", async () => {
      let reads = 0;
      const app = renderSettings({
        at: "/settings?section=design",
        routes: {
          "GET /api/v1/config": () =>
            json({ ...VAULT_CONFIG, edit_version: ++reads, currency: reads === 1 ? "USD" : "GBP" }),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const input = await screen.findByLabelText("Display currency");
      await waitFor(() => expect(input).toBeEnabled());
      await userEvent.selectOptions(input, "EUR");
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
      await userEvent.click(await screen.findByRole("button", { name: "Use latest version" }));
      expect(input).toHaveValue("GBP");
      expect(input).toBeEnabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
    it.each([403, 503])("%s: blocks preference retry after a failed review", async (status) => {
      let reads = 0;
      const app = renderSettings({
        at: "/settings?section=design",
        routes: {
          "GET /api/v1/config": () =>
            ++reads === 1 ? json(VAULT_CONFIG) : json({ detail: "unavailable" }, status),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const input = await screen.findByLabelText("Display currency");
      await waitFor(() => expect(input).toBeEnabled());
      await userEvent.selectOptions(input, "EUR");
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
      await waitFor(() => expect(reads).toBe(2));
      expect(
        screen.queryByRole("button", { name: "Save my draft against this version" }),
      ).not.toBeInTheDocument();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
    it("saves the display currency", async () => {
      // Every cost in the app is rendered in it, so a wrong one misprices the
      // whole library at once.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=design",
        routes: {
          "PUT /api/v1/config": json({ ...VAULT_CONFIG, edit_version: 2, currency: "EUR" }),
        },
      });

      const choice = await screen.findByLabelText("Display currency");
      await waitFor(() => expect(choice).toBeEnabled());
      await user.selectOptions(choice, "EUR");

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          currency: "EUR",
        }),
      );
    });

    it("puts the currency back when the server refuses", async () => {
      // A select showing EUR over a vault still storing USD relabels every
      // price on screen with a currency nobody saved.
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=design",
        routes: { "PUT /api/v1/config": json({ detail: "forbidden" }, 403) },
      });
      const select = await screen.findByLabelText("Display currency");

      await user.selectOptions(select, "EUR");

      await waitFor(() => expect(select).toHaveValue("USD"));
    });
  });

  describe("preview quality", () => {
    it("disables the cover switch until the vault configuration loads", async () => {
      const config = Promise.withResolvers<Response>();
      renderSettings({
        at: "/settings?section=previews",
        routes: { "GET /api/v1/config": () => config.promise },
      });
      const toggle = await screen.findByRole("switch", { name: "Recreate embedded covers" });
      expect(toggle).toBeDisabled();

      config.resolve(json({ ...VAULT_CONFIG, prefer_rendered_3mf_preview: true }));

      await waitFor(() => expect(toggle).toBeEnabled());
      expect(toggle).toBeChecked();
    });

    it("keeps the cover switch read-only for members", async () => {
      renderSettings({ at: "/settings?section=previews", auth: memberSession() });
      const toggle = await screen.findByRole("switch", { name: "Recreate embedded covers" });
      expect(toggle).toBeDisabled();
    });

    it("holds the requested cover setting while awaiting its save receipt", async () => {
      const save = Promise.withResolvers<Response>();
      const app = renderSettings({
        at: "/settings?section=previews",
        routes: { "PUT /api/v1/config": () => save.promise },
      });
      const toggle = await screen.findByRole("switch", { name: "Recreate embedded covers" });
      await waitFor(() => expect(toggle).toBeEnabled());
      expect(toggle).not.toBeChecked();

      await userEvent.click(toggle);
      expect(toggle).toBeChecked();
      expect(toggle).toBeDisabled();
      expect(app.requestsWithMethod("PUT").at(-1)?.body).toBe(
        JSON.stringify({ prefer_rendered_3mf_preview: true }),
      );

      save.resolve(json({ ...VAULT_CONFIG, edit_version: 2, prefer_rendered_3mf_preview: true }));
      await waitFor(() => expect(toggle).toBeEnabled());
      expect(toggle).toBeChecked();
    });

    it("restores the saved cover preference after a refused edit", async () => {
      renderSettings({
        at: "/settings?section=previews",
        routes: { "PUT /api/v1/config": json({ detail: "forbidden" }, 403) },
      });
      const toggle = await screen.findByRole("switch", { name: "Recreate embedded covers" });
      await waitFor(() => expect(toggle).toBeEnabled());

      await userEvent.click(toggle);

      await waitFor(() => expect(toggle).toBeEnabled());
      expect(toggle).not.toBeChecked();
    });

    it.each([
      { mode: "single", label: "One thumbnail" },
      { mode: "oblique", label: "Angle views" },
      { mode: "oblique-poles", label: "Angle views + top and bottom" },
    ])("saves preview mode $mode", async ({ mode, label }) => {
      const enabled = mode !== "single";
      const poles = mode === "oblique-poles";
      const user = userEvent.setup();
      const app = renderSettings({
        at: "/settings?section=previews",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, derivatives_previews_enabled: !enabled }),
          "PUT /api/v1/config": json({
            ...VAULT_CONFIG,
            edit_version: 2,
            derivatives_previews_enabled: enabled,
            derivatives_previews_include_poles: poles,
          }),
        },
      });
      const toggle = await screen.findByRole("radio", { name: label });
      await waitFor(() => expect(toggle).toBeEnabled());

      await user.click(toggle);

      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.vaultConfig)).toMatchObject({
          derivatives_previews_enabled: enabled,
          derivatives_previews_include_poles: poles,
        }),
      );
      expect(JSON.parse(app.requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toEqual({
        derivatives_previews_enabled: enabled,
        derivatives_previews_include_poles: poles,
      });
      expect(toggle).toBeChecked();
    });

    it("restores the saved generation setting after a refused write", async () => {
      renderSettings({
        at: "/settings?section=previews",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, derivatives_previews_enabled: true }),
          "PUT /api/v1/config": json({ detail: "forbidden" }, 403),
        },
      });
      const toggle = await screen.findByRole("radio", { name: "One thumbnail" });
      await waitFor(() => expect(toggle).toBeEnabled());

      await userEvent.click(toggle);

      await waitFor(() => expect(screen.getByRole("radio", { name: "Angle views" })).toBeChecked());
    });

    it("requires review when the generation setting changed elsewhere", async () => {
      const app = renderSettings({
        at: "/settings?section=previews",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, derivatives_previews_enabled: true }),
          "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
        },
      });
      const toggle = await screen.findByRole("radio", { name: "One thumbnail" });
      await waitFor(() => expect(toggle).toBeEnabled());

      await userEvent.click(toggle);
      await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));

      const latest = await screen.findByRole("region", { name: "Latest saved version" });
      expect(within(latest).getByText("Angle views")).toBeVisible();
      expect(toggle).toBeDisabled();
      expect(toggle).toBeChecked();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("disables generation controls without a readable configuration", async () => {
      renderSettings({
        at: "/settings?section=previews",
        routes: { "GET /api/v1/config": json({ detail: "forbidden" }, 403) },
      });

      expect(await screen.findByRole("radio", { name: "One thumbnail" })).toBeDisabled();
    });

    it("saves the model image width", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=previews",
        routes: {
          "PUT /api/v1/config": json({
            ...VAULT_CONFIG,
            edit_version: 2,
            model_thumbnail_width: 1280,
          }),
        },
      });

      const choice = await screen.findByRole("radio", { name: /High · 1280/ });
      await waitFor(() => expect(choice).toBeEnabled());
      await user.click(choice);

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          model_thumbnail_width: 1280,
        }),
      );
    });

    it("puts the width back when the server refuses", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=previews",
        routes: { "PUT /api/v1/config": json({ detail: "forbidden" }, 403) },
      });
      const high = await screen.findByRole("radio", { name: /High · 1280/ });
      await waitFor(() => expect(high).toBeEnabled());

      await user.click(high);

      await waitFor(() =>
        expect(screen.getByRole("radio", { name: /Standard · 640/ })).toBeChecked(),
      );
    });

    it("shows the saved supersampling", async () => {
      renderSettings({ at: "/settings?section=previews" });

      const group = await screen.findByRole("radiogroup", { name: "Supersampling" });
      await waitFor(() => expect(within(group).getByRole("radio", { name: "2×" })).toBeChecked());
      expect(within(group).getByRole("radio", { name: "1.5×" })).not.toBeChecked();
    });

    it("saves the supersampling for new images", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=previews",
        routes: {
          "PUT /api/v1/config": json({
            ...VAULT_CONFIG,
            edit_version: 2,
            model_thumbnail_supersample: "1.5x",
          }),
        },
      });

      const choice = await screen.findByRole("radio", { name: "1.5×" });
      await waitFor(() => expect(choice).toBeEnabled());
      await user.click(choice);

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toEqual(
          expect.objectContaining({ model_thumbnail_supersample: "1.5x" }),
        ),
      );
      await waitFor(() => expect(screen.getByRole("radio", { name: "1.5×" })).toBeChecked());
    });

    it("puts the supersampling back when the server refuses", async () => {
      const user = userEvent.setup();
      renderSettings({
        at: "/settings?section=previews",
        routes: { "PUT /api/v1/config": json({ detail: "forbidden" }, 403) },
      });
      const fast = await screen.findByRole("radio", { name: "1×" });
      await waitFor(() => expect(fast).toBeEnabled());

      await user.click(fast);

      await waitFor(() => expect(screen.getByRole("radio", { name: "2×" })).toBeChecked());
    });

    it("locks supersampling without a readable configuration", async () => {
      renderSettings({
        at: "/settings?section=previews",
        routes: { "GET /api/v1/config": json({ detail: "forbidden" }, 403) },
      });

      const group = await screen.findByRole("radiogroup", { name: "Supersampling" });
      for (const option of within(group).getAllByRole("radio")) {
        expect(option).toBeDisabled();
        expect(option).not.toBeChecked();
      }
    });

    it("queues a rebuild of the images already generated", async () => {
      // A quality change only affects new images; without this the setting
      // looks like it did nothing to a library that is already full.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=previews",
        routes: {
          "POST /api/v1/admin/work/derivatives/thumbnail/regenerate": json({
            kind: "thumbnail",
            mode: "all",
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Recreate all images/ }));

      await waitFor(() => {
        const rebuild = requestsWithMethod("POST").find((call) =>
          call.url.endsWith("/derivatives/thumbnail/regenerate"),
        );
        expect(rebuild?.body).toBe(JSON.stringify({ mode: "all" }));
      });
      // Single-cover mode owns no views to rebuild.
      expect(
        requestsWithMethod("POST").some((call) =>
          call.url.endsWith("/derivatives/previews/regenerate"),
        ),
      ).toBe(false);
    });

    it("rebuilds multi-angle views at the new quality before the covers", async () => {
      // Views follow Model image quality. Queued first, they are due when
      // each cover pass starts, so one mesh load renders the cover and views.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({
        at: "/settings?section=previews",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, derivatives_previews_enabled: true }),
          "POST /api/v1/admin/work/derivatives/previews/regenerate": json({
            kind: "previews",
            mode: "all",
          }),
          "POST /api/v1/admin/work/derivatives/thumbnail/regenerate": json({
            kind: "thumbnail",
            mode: "all",
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Recreate all images/ }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST")
            .map((call) => call.url)
            .filter((url) => url.endsWith("/regenerate")),
        ).toEqual([
          expect.stringMatching(/\/derivatives\/previews\/regenerate$/),
          expect.stringMatching(/\/derivatives\/thumbnail\/regenerate$/),
        ]),
      );
    });

    it("remembers the viewer quality in this browser", async () => {
      // It is a per-device GPU trade-off, not a vault setting: syncing it would
      // give a phone the resolution somebody chose on a workstation.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderSettings({ at: "/settings?section=previews" });

      await user.click(await screen.findByRole("radio", { name: /High detail · 2×/ }));

      expect(readPreviewPreferences().previewQuality).toBe("detail");

      expect(requestsWithMethod("PUT")).toHaveLength(0);
    });
  });

  describe("the metrics on a model card", () => {
    it("puts the metric the user chose into its slot", async () => {
      // The card shows three of eight, so the choice is the whole feature; it
      // lives in this browser and shows nowhere else.
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model card metrics" });

      await user.selectOptions(screen.getByRole("combobox", { name: "Metric 1" }), "material");

      expect(window.localStorage.getItem("printstash.card.metrics")).toContain("material");
      expect(screen.getByRole("combobox", { name: "Metric 1" })).toHaveValue("material");
    });

    it("cannot put one metric in two slots", async () => {
      // Two identical columns on a card waste a third of the space it has, so a
      // metric already in use elsewhere is offered as taken rather than as free.
      renderSettings({ at: "/settings?section=design" });

      await screen.findByRole("heading", { name: "Model card metrics" });
      const second = screen.getByRole("combobox", { name: "Metric 2" });
      const first = screen.getByRole("combobox", { name: "Metric 1" });
      const taken = within(second).getByRole("option", {
        name: within(first).getByRole<HTMLOptionElement>("option", { selected: true }).text,
      });
      expect(taken).toBeDisabled();
    });

    it("tells the grid about the change without a reload", async () => {
      // The grid reads the choice from storage on a storage event; without the
      // event the cards keep the old columns until the tab is reloaded.
      const user = userEvent.setup();
      const events: string[] = [];
      window.addEventListener("storage", (event) => events.push(String(event.key)));
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model card metrics" });

      await user.selectOptions(screen.getByRole("combobox", { name: "Metric 1" }), "material");

      expect(events).toContain("printstash.card.metrics");
    });

    it("puts the metrics back to the defaults", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model card metrics" });
      await user.selectOptions(screen.getByRole("combobox", { name: "Metric 1" }), "material");

      await user.click(screen.getByRole("button", { name: "Reset metrics" }));

      expect(await screen.findByText("Card metrics reset.")).toBeInTheDocument();
      const first = screen.getByRole("combobox", { name: "Metric 1" });
      expect(first).toHaveValue("print_time");
      expect(first).toHaveAccessibleDescription("1h 24m");
    });
  });

  describe("which metadata a model page shows", () => {
    it("hides a field the user turned off", async () => {
      // Slicer metadata runs to twenty fields; showing all of them buries the
      // three anybody actually reads.
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model metadata" });

      await user.click(screen.getByRole("checkbox", { name: "Infill", checked: true }));

      expect(
        JSON.parse(window.localStorage.getItem("printstash.metadata.visible") ?? "{}"),
      ).toMatchObject({ infill: false });
    });

    it("counts how many are showing", async () => {
      renderSettings({ at: "/settings?section=design" });

      expect(await screen.findByText(/of \d+ shown/)).toBeInTheDocument();
    });

    it("turns every field on at once", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model metadata" });

      await user.click(screen.getByRole("button", { name: "Show all" }));

      expect(screen.getByRole("checkbox", { name: "Infill" })).toBeChecked();
    });

    it("turns every field off at once", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model metadata" });

      await user.click(screen.getByRole("button", { name: "Hide all" }));

      expect(screen.getByRole("checkbox", { name: "Infill" })).not.toBeChecked();
    });

    it("puts the fields back to the defaults", async () => {
      const user = userEvent.setup();
      renderSettings({ at: "/settings?section=design" });
      await screen.findByRole("heading", { name: "Model metadata" });
      await user.click(screen.getByRole("button", { name: "Hide all" }));

      await user.click(screen.getAllByRole("button", { name: "Reset" }).at(-1)!);

      expect(await screen.findByText("Metadata display reset.")).toBeInTheDocument();
    });
  });
});

describe("Settings remote configuration recovery", () => {
  it.each(["design", "previews"])("blocks unavailable remote settings in %s", async (section) => {
    const app = renderSettings({
      at: `/settings?section=${section}`,
      routes: { "GET /api/v1/config": json({ detail: "unavailable" }, 503) },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Configuration could not be loaded.",
    );
    const control =
      section === "design"
        ? screen.getByLabelText("Display currency")
        : screen.getByRole("radio", { name: /High · 1280/ });
    expect(control).toBeDisabled();
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    app.route({ "GET /api/v1/config": json(VAULT_CONFIG) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(control).toBeEnabled());
  });
  it("shows the acknowledged normalized currency instead of the sent choice", async () => {
    const app = renderSettings({
      at: "/settings?section=design",
      routes: { "PUT /api/v1/config": json({ ...VAULT_CONFIG, edit_version: 2, currency: "GBP" }) },
    });
    const choice = await screen.findByLabelText("Display currency");
    await waitFor(() => expect(choice).toBeEnabled());
    await userEvent.selectOptions(choice, "EUR");
    await waitFor(() => expect(choice).toHaveValue("GBP"));
    expect(
      app.requestsWithMethod("GET").filter((request) => request.url.includes("/api/v1/config")),
    ).toHaveLength(1);
  });
});

describe("Settings remote read recovery", () => {
  it("keeps finalization unavailable before quarantine expires", async () => {
    const app = renderSettings({
      at: "/settings?section=trash",
      routes: {
        "GET /api/v1/admin/gc": json({
          ...GC_PLAN,
          state: "quarantined",
          quarantine_until: "2099-01-01T00:00:00Z",
        }),
      },
    });
    const finalize = await screen.findByRole("button", { name: "Reverify and finalize" });
    expect(finalize).toBeDisabled();
    await userEvent.click(finalize);
    expect(
      app.requestsWithMethod("POST").filter((request) => request.url.endsWith("/finalize")),
    ).toHaveLength(0);
  });

  it("retries unavailable health information", async () => {
    const app = renderSettings({
      at: "/settings?section=about",
      routes: {
        "GET /api/v1/health/details": json({ detail: "unavailable" }, 503),
      },
    });
    expect(await screen.findByText("System health could not be loaded.")).toBeVisible();
    expect(screen.queryByText("v0.2.0")).not.toBeInTheDocument();
    app.route({ "GET /api/v1/health/details": json(HEALTH) });
    await userEvent.click(screen.getByRole("button", { name: "Retry health check" }));
    await waitFor(() =>
      expect(screen.queryByText("System health could not be loaded.")).not.toBeInTheDocument(),
    );
    expect(
      app.requestsWithMethod("GET").filter((request) => request.url.endsWith("/health/details")),
    ).toHaveLength(2);
  });
  it("retries unavailable release information", async () => {
    const app = renderSettings({
      at: "/settings?section=about",
      routes: {
        "GET /api/v1/health/releases/latest": json({ detail: "unavailable" }, 503),
      },
    });
    expect(await screen.findByText("Release information could not be loaded.")).toBeVisible();
    app.route({
      "GET /api/v1/health/releases/latest?refresh=true": json({
        status: "up_to_date",
        update_available: false,
        current_version: "0.12.1",
        latest_version: "0.12.1",
      }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Retry update check" }));
    expect(await screen.findByText("Latest published release installed.")).toBeVisible();
    expect(screen.queryByText("Release information could not be loaded.")).not.toBeInTheDocument();
  });

  it("refuses false empty trash after a failed listing", async () => {
    const app = renderSettings({
      at: "/settings?section=trash",
      routes: {
        "GET /api/v1/models/trash": json({ detail: "unavailable" }, 503),
      },
    });
    expect(await screen.findByText("Trash could not be loaded.")).toBeVisible();
    expect(screen.queryByText("Trash is empty.")).not.toBeInTheDocument();
    app.route({ "GET /api/v1/models/trash": json([TRASHED_MODEL]) });
    await userEvent.click(screen.getByRole("button", { name: /^Refresh$/ }));
    expect(await screen.findByText(TRASHED_MODEL.name)).toBeVisible();
  });
  it("keeps trash available when the GC read fails", async () => {
    renderSettings({
      at: "/settings?section=trash",
      routes: {
        "GET /api/v1/models/trash": json([TRASHED_MODEL]),
        "GET /api/v1/admin/gc": json({ detail: "unavailable" }, 503),
      },
    });
    expect(await screen.findByText(TRASHED_MODEL.name)).toBeVisible();
    expect(screen.getByRole("button", { name: "Restore" })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Review expired/ })).toBeDisabled();
    expect(await screen.findByText("The cleanup plan could not be loaded.")).toBeVisible();
  });
});

describe("Multipart Trash selection", () => {
  it("restores the selected set while retaining the model with the same ID", async () => {
    const set = aTrashedMultipartModel({ id: TRASHED_MODEL.id });
    const app = renderSettings({
      at: "/settings?section=trash",
      routes: {
        "GET /api/v1/models/trash": json([TRASHED_MODEL]),
        "GET /api/v1/multipart-models/trash": json([set]),
        [`POST /api/v1/multipart-models/${set.id}/restore`]: json({ id: set.id }),
      },
    });
    await userEvent.click(
      await screen.findByRole("checkbox", { name: `Select deleted multipart set ${set.name}` }),
    );
    expect(
      screen.getByRole("checkbox", { name: `Select deleted model ${TRASHED_MODEL.name}` }),
    ).not.toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Restore selected" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("checkbox", { name: `Select deleted multipart set ${set.name}` }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.getByRole("checkbox", { name: `Select deleted model ${TRASHED_MODEL.name}` }),
    ).toBeVisible();
    expect(app.requestsWithMethod("POST").map((request) => request.url)).toEqual([
      `/api/v1/multipart-models/${set.id}/restore`,
    ]);
  });
});

describe("Model image recreation across sessions", () => {
  const QUEUED = "Model preview recreation queued. Follow it in Background work.";
  const SERVER_FAILURE = "The server had a problem. Try again in a moment.";
  const MODES = [
    { mode: "one thumbnail", views: false, kinds: ["thumbnail"] },
    { mode: "several views", views: true, kinds: ["previews", "thumbnail"] },
  ];

  interface HeldCommand {
    kind: string;
    session: number;
    answer: (response: Response) => void;
  }

  const accepted = (command: HeldCommand) =>
    command.answer(json({ kind: command.kind, mode: "all" }));
  const refused = (command: HeldCommand) =>
    command.answer(json({ detail: "internal_server_error" }, 500));

  function renderRecreation(views: boolean) {
    const commands: HeldCommand[] = [];
    const hold = (kind: string) => () => {
      const response = Promise.withResolvers<Response>();
      commands.push({ kind, session: getSessionVersion(), answer: response.resolve });
      return response.promise;
    };
    const app = renderSettings(
      {
        at: "/settings?section=previews",
        routes: {
          "GET /api/v1/config": json({ ...VAULT_CONFIG, derivatives_previews_enabled: views }),
          "POST /api/v1/admin/work/derivatives/previews/regenerate": hold("previews"),
          "POST /api/v1/admin/work/derivatives/thumbnail/regenerate": hold("thumbnail"),
        },
      },
      <AuthProvider
        api={{
          login: async () => {
            throw new Error("not used");
          },
          logout: async () => {},
          getMe: async () => aUser({ id: 1, username: "admin", is_superuser: true }),
        }}
      >
        <SettingsPanel />
      </AuthProvider>,
    );
    return { app, commands };
  }

  async function readyToRecreate(views: boolean) {
    const card = within(await screen.findByRole("group", { name: "Model preview images" }));
    const mode = await card.findByRole("radio", {
      name: views ? "Angle views" : "One thumbnail",
    });
    await waitFor(() => {
      expect(mode).toBeEnabled();
      expect(mode).toBeChecked();
    });
    return card.getByRole("button", { name: "Recreate all images" });
  }

  const signInAsAnotherAdmin = () =>
    storeLogin("", { id: 9, username: "next-admin", email: null, is_superuser: true });

  async function sentCommands(commands: HeldCommand[], count: number) {
    await waitFor(() => expect(commands).toHaveLength(count));
    return commands[count - 1];
  }

  const toastTexts = () =>
    [...document.querySelectorAll("[data-sonner-toast]")].map((toast) => toast.textContent);

  async function expectVisibleToast(message: string) {
    const region = screen.getByRole("region", { name: /^Messages\b/ });
    await waitFor(() => expect(within(region).queryByText(message)).toBeVisible(), {
      container: region,
    });
  }

  it.each(MODES)("refreshes background work after queueing $mode", async ({ views, kinds }) => {
    const { app, commands } = renderRecreation(views);
    const button = await readyToRecreate(views);
    app.client.setQueryData(workKeys.overview, aWorkOverview());
    app.client.setQueryData(workKeys.jobs, []);

    await userEvent.click(button);
    for (const index of kinds.keys()) {
      expect(button).toBeDisabled();
      accepted(await sentCommands(commands, index + 1));
    }

    await expectVisibleToast(QUEUED);
    expect(button).toBeEnabled();
    expect(commands.map((command) => command.kind)).toEqual(kinds);
    expect(app.client.getQueryState(workKeys.overview)?.isInvalidated).toBe(true);
    expect(app.client.getQueryState(workKeys.jobs)?.isInvalidated).toBe(true);
  });

  it.each(MODES)("allows a retry after the first $mode write fails", async ({ views, kinds }) => {
    const { commands } = renderRecreation(views);
    const button = await readyToRecreate(views);

    await userEvent.click(button);
    refused(await sentCommands(commands, 1));

    await expectVisibleToast(SERVER_FAILURE);
    expect(button).toBeEnabled();
    expect(commands.map((command) => command.kind)).toEqual(kinds.slice(0, 1));

    await userEvent.click(button);
    for (const index of kinds.keys()) accepted(await sentCommands(commands, index + 2));
    await expectVisibleToast(QUEUED);
    expect(commands.map((command) => command.kind)).toEqual([kinds[0], ...kinds]);
  });

  it("tries the local server immediately while the browser reports offline", async () => {
    const { commands } = renderRecreation(true);
    const button = await readyToRecreate(true);
    try {
      act(() => onlineManager.setOnline(false));
      await userEvent.click(button);
      refused(await sentCommands(commands, 1));
      await expectVisibleToast(SERVER_FAILURE);
      expect(button).toBeEnabled();
    } finally {
      await act(async () => onlineManager.setOnline(true));
    }
    expect(commands.map((command) => command.kind)).toEqual(["previews"]);
  });

  it("refreshes background work when covers fail after accepted views", async () => {
    const { app, commands } = renderRecreation(true);
    const button = await readyToRecreate(true);
    app.client.setQueryData(workKeys.overview, aWorkOverview());
    app.client.setQueryData(workKeys.jobs, []);

    await userEvent.click(button);
    accepted(await sentCommands(commands, 1));
    refused(await sentCommands(commands, 2));

    await expectVisibleToast(SERVER_FAILURE);
    expect(screen.queryByText(QUEUED)).toBeNull();
    expect(button).toBeEnabled();
    expect(app.client.getQueryState(workKeys.overview)?.isInvalidated).toBe(true);
    expect(app.client.getQueryState(workKeys.jobs)?.isInvalidated).toBe(true);
  });

  it("finishes the covers after leaving Settings in the same session", async () => {
    const { app, commands } = renderRecreation(true);
    await userEvent.click(await readyToRecreate(true));
    const views = await sentCommands(commands, 1);

    app.unmount();
    accepted(views);

    expect((await sentCommands(commands, 2)).kind).toBe("thumbnail");
  });

  it.each(
    [
      { step: "the only cover write", views: false, before: 0 },
      { step: "the views write", views: true, before: 0 },
      { step: "the covers write", views: true, before: 1 },
    ].flatMap((scenario) => [
      { ...scenario, outcome: "success", answer: accepted },
      { ...scenario, outcome: "failure", answer: refused },
    ]),
  )("keeps a late $outcome of $step out of the next session", async ({ views, before, answer }) => {
    const { app, commands } = renderRecreation(views);
    await userEvent.click(await readyToRecreate(views));
    if (before === 1) accepted(await sentCommands(commands, 1));
    const late = await sentCommands(commands, before + 1);

    await act(async () => signInAsAnotherAdmin());
    const button = await readyToRecreate(views);
    expect(button).toBeEnabled();
    await userEvent.click(button);
    const own = await sentCommands(commands, before + 2);
    app.client.setQueryData(workKeys.overview, aWorkOverview());

    await act(async () => answer(late));

    expect(button).toBeDisabled();
    expect(commands).toHaveLength(before + 2);
    expect(app.client.getQueryState(workKeys.overview)?.isInvalidated).toBe(false);

    accepted(own);
    if (views) accepted(await sentCommands(commands, before + 3));
    await expectVisibleToast(QUEUED);
    expect(toastTexts()).toEqual([QUEUED]);
    expect(button).toBeEnabled();
  });

  it.each(MODES)("drops $mode requested as the session changes", async ({ views, kinds }) => {
    const { commands } = renderRecreation(views);
    const requested = await readyToRecreate(views);

    await act(async () => {
      fireEvent.click(requested);
      signInAsAnotherAdmin();
    });
    await act(async () => {
      for (const command of commands) accepted(command);
    });
    const button = await readyToRecreate(views);
    const stale = commands.length;
    expect(commands.filter((command) => command.session === getSessionVersion())).toEqual([]);

    await userEvent.click(button);
    for (const index of kinds.keys()) accepted(await sentCommands(commands, stale + index + 1));
    await expectVisibleToast(QUEUED);
    expect(toastTexts()).toEqual([QUEUED]);
  });
});
