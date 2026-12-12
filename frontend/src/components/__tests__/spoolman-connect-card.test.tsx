/*
 * Wiring the vault to a Spoolman instance somebody else is running.
 *
 * The API key is the piece that decides the shape of this file. It is stored,
 * never read back, and shown as a mask — so leaving the field untouched has to
 * mean "keep what you have". Sending the mask replaces a working key with eight
 * asterisks, and the failure surfaces later as a spool that will not update.
 *
 * "Test connection" checks what is *typed*, not what is saved. Testing the
 * stored config would make it useless for the one job it has: proving a URL
 * before committing it.
 *
 * Write-back is separately switchable because it is the only part that changes
 * data in the other system. And Moonraker can already be decrementing the same
 * spool through its own hook, so writing again double-counts every gram — the
 * card has to say so rather than quietly halving somebody's inventory.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SpoolmanConnectCard } from "@/components/spoolman-connect-card";
import { clearLogin } from "@/lib/auth-store";
import { SUPPORTED_LOCALES } from "@/lib/locale";
import { localeDefinitions } from "@/locales/catalogs";
import { queryKeys } from "@/lib/query-client";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { SpoolmanStatus } from "@/types";

function aStatus(over: Partial<SpoolmanStatus> = {}): SpoolmanStatus {
  return {
    edit_epoch: "a".repeat(32),
    edit_version: 1,
    enabled: true,
    base_url: "http://spoolman.test:7912",
    has_api_key: true,
    write_enabled: false,
    write_force: false,
    connected: true,
    version: "0.18.0",
    error: null,
    http_status: null,
    native_hook_detected: false,
    ...over,
  };
}

function renderCard(
  options: RenderAppOptions & {
    status?: SpoolmanStatus;
    canEdit?: boolean;
    /** Off to make the card read the inventory instead of starting with one. */
    seedSpools?: boolean;
  } = {},
) {
  const {
    status = aStatus(),
    canEdit = true,
    seed = [],
    routes = {},
    seedSpools = true,
    ...rest
  } = options;
  const spoolSeed: [readonly unknown[], unknown][] = seedSpools ? [[queryKeys.spools, []]] : [];
  return renderApp(<SpoolmanConnectCard canEdit={canEdit} />, {
    seed: [[queryKeys.spoolmanStatus, status], ...spoolSeed, ...seed],
    routes: {
      "GET /api/v1/spoolman": json(status),
      "GET /api/v1/spoolman/spools": json([]),
      "PUT /api/v1/spoolman": json({ ...status, edit_version: status.edit_version + 1 }),
      "POST /api/v1/spoolman/test": json({ connected: true, version: "0.18.0", error: null }),
      ...routes,
    },
    ...rest,
  });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const fieldLabelCases = SUPPORTED_LOCALES.flatMap((locale) =>
  [
    localeDefinitions[locale].messages["Base URL"],
    localeDefinitions[locale].messages["API key "] +
      localeDefinitions[locale].messages["(optional)"],
  ].map((label) => ({ locale, label })),
);

describe("SpoolmanConnectCard", () => {
  it.each(fieldLabelCases)(
    "focuses $locale field $label from its visible label",
    async ({ locale, label }) => {
      const user = userEvent.setup();
      renderCard({ locale });

      const control = await screen.findByLabelText<HTMLInputElement>(label, { exact: true });
      await user.click(control.labels![0]);

      expect(control).toHaveFocus();
      expect(control).toHaveAccessibleName(label);
    },
  );

  describe("what it shows", () => {
    it("preserves a connection draft on status refresh", async () => {
      const { client } = renderCard();
      const input = await screen.findByDisplayValue("http://spoolman.test:7912");
      await userEvent.clear(input);
      await userEvent.type(input, "http://draft.test:7912");
      act(() => client.setQueryData(queryKeys.spoolmanStatus, aStatus({ connected: false })));
      await screen.findByText("Not connected");
      await waitFor(() => expect(input).toHaveValue("http://draft.test:7912"));
    });
    it("says why Spoolman is not connected", async () => {
      renderCard({
        status: aStatus({ connected: false, error: "unreachable", version: null }),
      });

      expect(
        await screen.findByText(
          "Not connected · Couldn't connect to Spoolman. Check the address and that it's running.",
        ),
      ).toBeInTheDocument();
    });
    it("retains a rejected connection draft", async () => {
      renderCard({ routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) } });
      const input = await screen.findByDisplayValue("http://spoolman.test:7912");
      await userEvent.clear(input);
      await userEvent.type(input, "http://draft.test:7912");
      await userEvent.click(screen.getByRole("button", { name: /Save/ }));
      expect(await screen.findByRole("button", { name: /Review latest/ })).toBeVisible();
      expect(input).toHaveValue("http://draft.test:7912");
      expect(screen.getByRole("button", { name: /^Save$/ })).toBeDisabled();
    });

    it("explains an invalid base URL next to the field", async () => {
      renderCard();
      const input = await screen.findByDisplayValue("http://spoolman.test:7912");
      await userEvent.clear(input);
      await userEvent.type(input, "spoolman");
      expect(await screen.findByRole("alert")).toHaveTextContent("Enter a full URL such as");
      expect(input).toBeInvalid();
    });

    it("fills the form from the saved configuration", async () => {
      renderCard();

      expect(await screen.findByDisplayValue("http://spoolman.test:7912")).toBeInTheDocument();
    });

    it("shows a stored key as a mask rather than as itself", async () => {
      // The server never returns it; rendering an empty field would suggest
      // there is no key at all.
      renderCard();

      expect(await screen.findByDisplayValue("********")).toBeInTheDocument();
    });

    it("leaves the key field blank when none is stored", async () => {
      renderCard({ status: aStatus({ has_api_key: false }) });

      await screen.findByDisplayValue("http://spoolman.test:7912");
      expect(screen.queryByDisplayValue("********")).toBeNull();
    });

    it("tells a non-administrator who can configure it", async () => {
      renderCard({ canEdit: false });

      expect(
        await screen.findByText("Only an administrator can configure Spoolman."),
      ).toBeInTheDocument();
    });
  });

  describe("editing recovery", () => {
    it("validates a revised connection URL before dispatch", async () => {
      const app = renderCard({
        routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) },
      });
      await userEvent.click(screen.getByRole("button", { name: /^Save$/ }));
      await userEvent.click(await screen.findByRole("button", { name: /Review latest/ }));
      const retry = await screen.findByRole("button", {
        name: "Save my draft against this version",
      });
      const input = screen.getByDisplayValue("http://spoolman.test:7912");
      await userEvent.clear(input);
      await userEvent.type(input, "invalid-url");
      await userEvent.click(retry);
      expect(input).toBeInvalid();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("requires adoption after database history changes", async () => {
      const app = renderCard({
        routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) },
      });
      await userEvent.click(screen.getByRole("button", { name: /^Save$/ }));
      app.route({ "GET /api/v1/spoolman": json(aStatus({ edit_epoch: "b".repeat(32) })) });
      await act(async () => {
        app.client.setQueryData(queryKeys.spoolmanStatus, aStatus({ edit_epoch: "b".repeat(32) }));
      });
      await userEvent.click(await screen.findByRole("button", { name: /Review latest/ }));
      expect(
        await screen.findByRole("button", { name: "Save my draft against this version" }),
      ).toBeDisabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
    it("adopts current settings without writing", async () => {
      const app = renderCard({
        routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) },
      });
      await userEvent.click(screen.getByRole("button", { name: /^Save$/ }));
      app.route({
        "GET /api/v1/spoolman": json(aStatus({ edit_version: 2, base_url: "http://preview.test" })),
      });
      await userEvent.click(await screen.findByRole("button", { name: /Review latest/ }));
      await screen.findByText("http://preview.test");
      app.route({
        "GET /api/v1/spoolman": json(
          aStatus({
            edit_version: 3,
            base_url: "http://current.test",
            has_api_key: false,
            write_enabled: true,
          }),
        ),
      });
      await userEvent.click(screen.getByRole("button", { name: "Use latest version" }));
      expect(await screen.findByDisplayValue("http://current.test")).toBeVisible();
      expect(
        screen.getByRole("switch", { name: /Write consumption back to Spoolman/ }),
      ).toBeChecked();
      expect(screen.queryByDisplayValue("********")).not.toBeInTheDocument();
      expect(app.client.getQueryData(queryKeys.spoolmanStatus)).toMatchObject({ edit_version: 3 });
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("blocks editing without an initial status", async () => {
      const app = renderApp(<SpoolmanConnectCard canEdit />, {
        routes: { "GET /api/v1/spoolman": json({ detail: "unavailable" }, 503) },
      });
      await screen.findByRole("alert");
      expect(screen.queryByRole("button", { name: /^Save$/ })).not.toBeInTheDocument();
      app.route({ "GET /api/v1/spoolman": json(aStatus()) });
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      expect(await screen.findByDisplayValue("http://spoolman.test:7912")).toBeVisible();
    });
    it("requires explicit revised save after reviewing a conflict", async () => {
      const app = renderCard({
        routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) },
      });
      const input = await screen.findByDisplayValue("http://spoolman.test:7912");
      await userEvent.clear(input);
      await userEvent.type(input, "http://draft.test:7912");
      await userEvent.click(screen.getByRole("button", { name: /^Save$/ }));
      app.route({
        "GET /api/v1/spoolman": json(
          aStatus({ edit_version: 4, base_url: "http://latest.test:7912" }),
        ),
      });
      await userEvent.click(await screen.findByRole("button", { name: /Review latest/ }));
      await screen.findByText("http://latest.test:7912");
      expect(input).toHaveValue("http://draft.test:7912");
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
      let receivedBase: string | null = null;
      app.route({
        "PUT /api/v1/spoolman": (_url, init) => {
          receivedBase = new Headers(init?.headers).get("If-Match");
          return json(aStatus({ edit_version: 5, base_url: "http://draft.test:7912" }));
        },
      });
      await userEvent.click(
        screen.getByRole("button", { name: "Save my draft against this version" }),
      );
      await screen.findByText("Saved.");
      expect(app.requestsWithMethod("PUT")).toHaveLength(2);
      expect(receivedBase).toBe(`"spoolman-settings-e${"a".repeat(32)}-v4"`);
    });
    it("retires a pending connection command", async () => {
      const pending = Promise.withResolvers<Response>();
      const app = renderCard({ routes: { "PUT /api/v1/spoolman": () => pending.promise } });
      await userEvent.click(screen.getByRole("button", { name: /^Save$/ }));
      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
      await act(async () => {
        clearLogin();
        app.client.setQueryData(
          queryKeys.spoolmanStatus,
          aStatus({ base_url: "http://replacement.test:7912" }),
        );
        pending.resolve(json(aStatus({ edit_version: 2, base_url: "http://retired.test:7912" })));
      });
      expect(app.client.getQueryData(queryKeys.spoolmanStatus)).toMatchObject({
        base_url: "http://replacement.test:7912",
      });
      expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
      expect(app.client.getMutationCache().getAll()).toHaveLength(0);
    });
  });
  describe("saving the connection", () => {
    it("revalidates spools after changing the connection", async () => {
      renderCard({
        seed: [[queryKeys.spools, []]],
        routes: {
          "GET /api/v1/spoolman/spools": json([
            {
              id: 7,
              filament_name: "Replacement PETG",
              vendor_name: "Test",
              remaining_weight: 800,
            },
          ]),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: /Save/ }));
      expect(await screen.findByText(/Replacement PETG/)).toBeVisible();
    });

    it("sends the URL the operator typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard();
      const url = await screen.findByDisplayValue("http://spoolman.test:7912");
      await user.clear(url);
      await user.type(url, "http://nas.local:7912");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          base_url: "http://nas.local:7912",
        }),
      );
    });

    it("keeps the stored key when the field is untouched", async () => {
      // Sending the mask replaces a working key with eight asterisks, and the
      // failure only surfaces later as a spool that will not update.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard();
      await screen.findByDisplayValue("********");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).not.toHaveProperty(
          "api_key",
        ),
      );
    });

    it("sends a new key when one is typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard();
      const key = await screen.findByDisplayValue("********");
      await user.clear(key);
      await user.type(key, "not-a-real-key");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          api_key: "not-a-real-key",
        }),
      );
    });

    it("will not save without a URL", async () => {
      renderCard({ status: aStatus({ base_url: null }) });

      await screen.findByRole("button", { name: /Save/ });

      expect(screen.getByRole("button", { name: /Save/ })).toBeDisabled();
    });

    it("surfaces a configuration the server refused", async () => {
      const user = userEvent.setup();
      renderCard({
        routes: { "PUT /api/v1/spoolman": json({ detail: "invalid_url" }, 422) },
      });
      await screen.findByDisplayValue("http://spoolman.test:7912");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      expect(await screen.findByText("Invalid URL.")).toBeInTheDocument();
    });
  });

  describe("testing the connection", () => {
    it("tests what is typed rather than what is saved", async () => {
      // Testing the stored config would make the button useless for its one
      // job: proving a URL before committing it.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard();
      const url = await screen.findByDisplayValue("http://spoolman.test:7912");
      await user.clear(url);
      await user.type(url, "http://nas.local:7912");

      await user.click(screen.getByRole("button", { name: /Test connection/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          base_url: "http://nas.local:7912",
        }),
      );
    });

    it("reports the version it reached", async () => {
      const user = userEvent.setup();
      renderCard();
      await screen.findByDisplayValue("http://spoolman.test:7912");

      await user.click(screen.getByRole("button", { name: /Test connection/ }));

      expect(await screen.findByText("Connected — Spoolman v0.18.0.")).toBeInTheDocument();
    });

    it("reports a Spoolman that answered but refused", async () => {
      // A 200 carrying `connected: false` is a different failure from an
      // unreachable host, and only Spoolman knows which.
      const user = userEvent.setup();
      renderCard({
        routes: {
          "POST /api/v1/spoolman/test": json({
            connected: false,
            version: null,
            error: "http",
            http_status: 401,
          }),
        },
      });
      await screen.findByDisplayValue("http://spoolman.test:7912");

      await user.click(screen.getByRole("button", { name: /Test connection/ }));

      expect(await screen.findByText("Spoolman answered HTTP 401.")).toBeInTheDocument();
    });
  });

  describe("turning it on and off", () => {
    it("enables the integration", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard({ status: aStatus({ enabled: false }) });

      await user.click(await screen.findByRole("switch", { name: /Enable Spoolman/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          enabled: true,
        }),
      );
    });

    it("hides write-back while the integration is off", async () => {
      // Writing to a Spoolman the vault is not reading from cannot do anything
      // except confuse the operator.
      renderCard({ status: aStatus({ enabled: false }) });

      await screen.findByRole("switch", { name: /Enable Spoolman/ });
      expect(screen.queryByRole("switch", { name: /Write consumption/ })).toBeNull();
    });

    it("requires confirmation before enabling write-back", async () => {
      const user = userEvent.setup();
      const app = renderCard();

      await user.click(await screen.findByRole("switch", { name: /Write consumption/ }));

      expect(screen.getByRole("dialog", { name: "Enable consumption write-back?" })).toBeVisible();
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("saves the confirmed write-back opt-in", async () => {
      const user = userEvent.setup();
      let receivedBase: string | null = null;
      const { requestsWithMethod } = renderCard({
        routes: {
          "PUT /api/v1/spoolman": (_url, init) => {
            receivedBase = new Headers(init?.headers).get("If-Match");
            return json(aStatus({ edit_version: 2, write_enabled: true }));
          },
        },
      });

      await user.click(await screen.findByRole("switch", { name: /Write consumption/ }));
      const dialog = screen.getByRole("dialog", { name: "Enable consumption write-back?" });
      await user.click(within(dialog).getByRole("button", { name: "Enable write-back" }));

      expect(requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { write_enabled: true },
      ]);
      expect(receivedBase).toBe(`"spoolman-settings-e${"a".repeat(32)}-v1"`);
      await waitFor(() =>
        expect(screen.getByRole("switch", { name: /Write consumption/ })).toBeChecked(),
      );
    });

    it("offers no force override for legacy configuration", async () => {
      renderCard({ status: aStatus({ native_hook_detected: true, write_force: true }) });

      await screen.findByRole("switch", { name: /Write consumption/ });
      expect(screen.queryByRole("checkbox", { name: /Write back anyway/ })).toBeNull();
    });

    it("excludes force from reviewed settings", async () => {
      const user = userEvent.setup();
      renderCard({
        status: aStatus({ native_hook_detected: false, write_force: true }),
        routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) },
      });

      await user.click(screen.getByRole("button", { name: /^Save$/ }));
      await user.click(await screen.findByRole("button", { name: /Review latest/ }));

      await screen.findByRole("button", { name: "Use latest version" });
      expect(screen.queryByText(/Write back anyway/)).toBeNull();
    });

    it("returns focus to the opt-in switch after Escape", async () => {
      const user = userEvent.setup();
      const app = renderCard();
      const enabled = await screen.findByRole("switch", { name: /Write consumption/ });
      await user.click(enabled);
      const cancel = within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" });
      await waitFor(() => expect(cancel).toHaveFocus());

      await user.keyboard("{Escape}");

      await waitFor(() => expect(enabled).toHaveFocus());
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("turns write-back off immediately", async () => {
      const app = renderCard({ status: aStatus({ write_enabled: true }) });
      await userEvent.click(await screen.findByRole("switch", { name: /Write consumption/ }));

      expect(app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { write_enabled: false },
      ]);
    });

    it("keeps a connection draft separate from consent for the saved target", async () => {
      const user = userEvent.setup();
      const app = renderCard({
        routes: {
          "PUT /api/v1/spoolman": json(aStatus({ edit_version: 2, write_enabled: true })),
        },
      });
      const url = await screen.findByDisplayValue("http://spoolman.test:7912");
      const key = screen.getByDisplayValue("********");
      await user.clear(url);
      await user.type(url, "http://draft.test:7912");
      await user.clear(key);
      await user.type(key, "unsaved-test-key");

      await user.click(screen.getByRole("switch", { name: /Write consumption/ }));
      const consent = within(screen.getByRole("dialog"));
      expect(consent.getByText("Saved connection: http://spoolman.test:7912")).toBeVisible();
      expect(consent.queryByText(/unsaved-test-key/)).toBeNull();
      await user.click(consent.getByRole("button", { name: "Enable write-back" }));

      await waitFor(() =>
        expect(screen.getByRole("switch", { name: /Write consumption/ })).toBeChecked(),
      );
      expect(url).toHaveValue("http://draft.test:7912");
      expect(key).toHaveValue("unsaved-test-key");
      expect(app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { write_enabled: true },
      ]);
    });

    it("requires renewed consent after the saved connection changes", async () => {
      const user = userEvent.setup();
      const app = renderCard({
        routes: { "PUT /api/v1/spoolman": json({ detail: "edit_conflict" }, 412) },
      });
      await user.click(await screen.findByRole("switch", { name: /Write consumption/ }));
      await user.click(screen.getByRole("button", { name: "Enable write-back" }));
      app.route({
        "GET /api/v1/spoolman": json(
          aStatus({ edit_version: 2, base_url: "http://latest.test:7912" }),
        ),
      });

      await user.click(await screen.findByRole("button", { name: /Review latest/ }));
      await user.click(
        await screen.findByRole("button", { name: "Save my draft against this version" }),
      );

      const consent = within(screen.getByRole("dialog"));
      expect(consent.getByText("Saved connection: http://latest.test:7912")).toBeVisible();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
  });

  describe("the inventory", () => {
    it.each([401, 403])("hides cached inventory on HTTP %i", async (status) => {
      const app = renderCard({
        seed: [
          [queryKeys.spools, [{ id: 7, filament_name: "Private PLA", remaining_weight: 837 }]],
        ],
        routes: { "GET /api/v1/spoolman/spools": json({ detail: "access_denied" }, status) },
      });
      expect(await screen.findByText("Private PLA")).toBeVisible();
      expect(screen.getByText("837g left")).toBeVisible();

      await act(async () => app.client.refetchQueries({ queryKey: queryKeys.spools, exact: true }));

      await waitFor(() => {
        expect(screen.queryByText("Private PLA")).toBeNull();
        expect(screen.queryByText("837g left")).toBeNull();
      });
    });

    it("gives keyboard access to an overflowing inventory preview", async () => {
      const spools = Array.from({ length: 7 }, (_, index) => ({
        id: index + 1,
        filament_name: `PLA ${index + 1}`,
        remaining_weight: 500,
      }));
      renderCard({ seed: [[queryKeys.spools, spools]] });

      const inventory = await screen.findByRole("list", { name: "Inventory" });
      expect(inventory).toHaveAttribute("tabindex", "0");
      expect(within(inventory).getAllByRole("listitem")).toHaveLength(7);
    });

    it("lists the spools Spoolman is tracking", async () => {
      renderCard({
        seed: [
          [
            queryKeys.spools,
            [{ id: 7, filament_name: "PETG black", vendor_name: "Prusa", remaining_weight: 800 }],
          ],
        ],
        routes: {
          "GET /api/v1/spoolman/spools": json([
            { id: 7, filament_name: "PETG black", vendor_name: "Prusa", remaining_weight: 800 },
          ]),
        },
      });

      expect(await screen.findByText(/PETG black/)).toBeInTheDocument();
    });

    it("shows how much is left on each", async () => {
      // The number is the reason to look: a spool with 40 g left will not
      // finish the print somebody is about to send.
      renderCard({
        seed: [[queryKeys.spools, [{ id: 7, filament_name: "PETG black", remaining_weight: 800 }]]],
        routes: {
          "GET /api/v1/spoolman/spools": json([
            { id: 7, filament_name: "PETG black", remaining_weight: 800 },
          ]),
        },
      });

      expect(await screen.findByText(/800g left/)).toBeInTheDocument();
    });

    it("shows an inventory Spoolman could not answer as an error, not as no spools", async () => {
      const user = userEvent.setup();
      const outage = json(
        { detail: { code: "spoolman_unavailable", reason: "timeout", http_status: null } },
        503,
      );
      const { route, requestsWithMethod } = renderCard({
        seedSpools: false,
        routes: { "GET /api/v1/spoolman/spools": outage },
      });

      expect(await screen.findByText("Couldn't load the Spoolman inventory.")).toBeInTheDocument();
      expect(screen.getByText("Spoolman didn't answer in time.")).toBeInTheDocument();

      route({
        "GET /api/v1/spoolman/spools": json([
          { id: 7, filament_name: "PETG black", remaining_weight: 800 },
        ]),
      });
      await user.click(screen.getByRole("button", { name: "Retry" }));

      expect(await screen.findByText(/PETG black/)).toBeInTheDocument();
      expect(screen.queryByText("Couldn't load the Spoolman inventory.")).toBeNull();
      expect(
        requestsWithMethod("GET").filter(({ url }) => url.includes("/spoolman/spools")),
      ).toHaveLength(2);
    });

    it("lists nothing while the integration is off", async () => {
      renderCard({
        status: aStatus({ enabled: false }),
        seed: [[queryKeys.spools, [{ id: 7, filament_name: "PETG black", remaining_weight: 800 }]]],
      });

      await screen.findByRole("switch", { name: /Enable Spoolman/ });
      expect(screen.queryByText(/PETG black/)).toBeNull();
    });
  });
});
