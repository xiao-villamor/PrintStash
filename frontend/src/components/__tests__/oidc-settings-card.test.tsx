/*
 * Handing authentication to an identity provider.
 *
 * Turning this on moves the front door: after it, the login page offers a
 * provider button and group membership decides who is an admin. So the two
 * fields the exchange cannot happen without — the issuer URL and the client ID —
 * are checked before the switch is allowed to mean anything. Saving "enabled"
 * with neither produces a login page whose SSO button leads nowhere, and the
 * only way back is the local form beside it.
 *
 * The client secret follows the same rule as every other stored credential
 * here: never returned, never sent back unless it was retyped. Clearing it is a
 * separate, explicit action, because "leave blank to keep" and "blank means
 * remove" cannot both be true of one empty field.
 *
 * `allow_insecure_http` exists for a provider on a LAN with no certificate. It
 * is off by default and stays that way unless asked for — an issuer reached
 * over plain HTTP is an authentication flow anybody on the network can read.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OidcSettingsCard } from "@/components/oidc-settings-card";
import { json, renderApp } from "@/test-support/render";
import { clearLogin } from "@/lib/auth-store";
import { aVaultConfig } from "@/test-support/factories";
import type { VaultConfigRead, VaultConfigUpdate } from "@/types";

const SIGN_IN = "Let people sign in with your provider";

/** The save bar is there only while something differs from what is saved. */
const saveButton = () => screen.queryByRole("button", { name: "Save changes" });

type OidcConfig = Pick<
  VaultConfigRead,
  | "oidc_enabled"
  | "oidc_issuer_url"
  | "oidc_client_id"
  | "has_oidc_client_secret"
  | "oidc_scopes"
  | "oidc_username_claim"
  | "oidc_groups_claim"
  | "oidc_admin_groups"
  | "oidc_display_name"
  | "oidc_redirect_uri"
  | "oidc_allow_insecure_http"
>;

function aConfig(over: Partial<OidcConfig> = {}): VaultConfigRead {
  return aVaultConfig(over);
}
function renderCard(over: Partial<OidcConfig> = {}) {
  const config = aConfig(over);
  const saveConfig = vi
    .fn<(payload: VaultConfigUpdate) => Promise<VaultConfigRead>>()
    .mockResolvedValue({ ...config, edit_version: config.edit_version + 1 });
  const result = renderApp(<OidcSettingsCard />, {
    routes: {
      "GET /api/v1/config": json(config),
      "PUT /api/v1/config": async (_url, init) =>
        json(await saveConfig(JSON.parse(String(init?.body)))),
    },
  });
  return { ...result, saveConfig };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("OidcSettingsCard", () => {
  it("keeps the first-edit base across a background refresh", async () => {
    const base = aVaultConfig({ edit_version: 1 });
    const headers: Headers[] = [];
    const app = renderApp(<OidcSettingsCard />, {
      routes: {
        "GET /api/v1/config": json(base),
        "PUT /api/v1/config": (_url, init) => {
          headers.push(new Headers(init?.headers));
          return json(aVaultConfig({ edit_version: 3 }));
        },
      },
    });
    await userEvent.type(await screen.findByLabelText("Button name"), " draft");
    await act(async () => {
      app.client.setQueryData(
        ["vault-config"],
        aVaultConfig({ edit_version: 2, oidc_display_name: "Another editor" }),
      );
    });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(headers).toHaveLength(1));
    expect(headers[0].get("If-Match")).toBe(`"vault-config-e${base.edit_epoch}-v1"`);
  });
  it.each([412, 503, 0])(
    "%s: requires explicit review after a configuration conflict",
    async (status) => {
      let reads = 0;
      const writes: Headers[] = [];
      const base = aVaultConfig({ oidc_display_name: "Original" });
      const app = renderApp(<OidcSettingsCard />, {
        routes: {
          "GET /api/v1/config": () =>
            json(
              ++reads === 1 ? base : aVaultConfig({ edit_version: 2, oidc_display_name: "Remote" }),
            ),
          "PUT /api/v1/config": (_url, init) => {
            writes.push(new Headers(init?.headers));
            if (writes.length === 1 && status === 0) throw new TypeError("Failed to fetch");
            return writes.length === 1
              ? json({ detail: "edit_conflict" }, status)
              : json(aVaultConfig({ edit_version: 3, oidc_display_name: "Mine" }));
          },
        },
      });
      const label = await screen.findByLabelText("Button name");
      await userEvent.clear(label);
      await userEvent.type(label, "Mine");
      await userEvent.type(screen.getByLabelText("Client secret"), "FakePrivateDraft");
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      const review = await screen.findByRole("button", { name: "Review latest version" });
      expect(label).toHaveValue("Mine");
      expect(screen.getByLabelText("Client secret")).toHaveValue("FakePrivateDraft");
      expect(saveButton()).toBeNull();
      expect(writes).toHaveLength(1);
      await userEvent.click(review);
      const latest = await screen.findByRole("region", { name: "Latest saved version" });
      expect(within(latest).getByText("Remote")).toBeVisible();
      expect(label).toHaveValue("Mine");
      expect(writes).toHaveLength(1);
      await userEvent.click(
        screen.getByRole("button", { name: "Save my draft against this version" }),
      );
      await waitFor(() => expect(writes).toHaveLength(2));
      expect(writes[1].get("If-Match")).toBe(`"vault-config-e${base.edit_epoch}-v2"`);
      expect(app.client.getMutationCache().getAll()).toHaveLength(0);
    },
  );
  it("keeps saving blocked when latest configuration cannot be read", async () => {
    let reads = 0;
    const app = renderApp(<OidcSettingsCard />, {
      routes: {
        "GET /api/v1/config": () =>
          ++reads === 1 ? json(aVaultConfig()) : json({ detail: "unavailable" }, 503),
        "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
      },
    });
    await userEvent.type(await screen.findByLabelText("Button name"), " draft");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
    await waitFor(() => expect(reads).toBe(2));
    expect(
      screen.queryByRole("button", { name: "Save my draft against this version" }),
    ).not.toBeInTheDocument();
    expect(saveButton()).toBeNull();
    expect(app.requestsWithMethod("PUT")).toHaveLength(1);
  });
  it("discards the local secret only when adopting the reviewed version", async () => {
    let reads = 0;
    const app = renderApp(<OidcSettingsCard />, {
      routes: {
        "GET /api/v1/config": () =>
          json(
            ++reads === 1
              ? aVaultConfig()
              : aVaultConfig({ edit_version: 2, oidc_display_name: "Reviewed" }),
          ),
        "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
      },
    });
    await userEvent.type(await screen.findByLabelText("Client secret"), "FakeDraftSecret");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
    await userEvent.click(await screen.findByRole("button", { name: "Use latest version" }));
    expect(screen.getByLabelText("Client secret")).toHaveValue("");
    expect(screen.getByLabelText("Button name")).toHaveValue("Reviewed");
    expect(app.requestsWithMethod("PUT")).toHaveLength(1);
  });
  it("requires another review after a second conflict", async () => {
    let reads = 0;
    const app = renderApp(<OidcSettingsCard />, {
      routes: {
        "GET /api/v1/config": () => json(aVaultConfig({ edit_version: ++reads })),
        "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
      },
    });
    await userEvent.type(await screen.findByLabelText("Button name"), " draft");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
    await userEvent.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Save my draft against this version" }),
      ).not.toBeInTheDocument(),
    );
    expect(saveButton()).toBeNull();
    expect(app.requestsWithMethod("PUT")).toHaveLength(2);
  });
  it("retires a pending conflict review on session change", async () => {
    let reads = 0;
    const pending = Promise.withResolvers<Response>();
    const app = renderApp(<OidcSettingsCard />, {
      routes: {
        "GET /api/v1/config": () => (++reads === 1 ? json(aVaultConfig()) : pending.promise),
        "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
      },
    });
    await userEvent.type(await screen.findByLabelText("Client secret"), "FakeDraftSecret");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await userEvent.click(await screen.findByRole("button", { name: "Review latest version" }));
    await act(async () => {
      clearLogin();
      pending.resolve(json(aVaultConfig({ edit_version: 2, oidc_display_name: "RetiredReview" })));
    });
    expect(screen.queryByLabelText("Client secret")).not.toBeInTheDocument();
    expect(screen.queryByText("RetiredReview")).not.toBeInTheDocument();
    expect(app.requestsWithMethod("PUT")).toHaveLength(1);
  });
  describe("what it shows", () => {
    it("fills the form from the saved configuration", async () => {
      renderCard({ oidc_issuer_url: "https://auth.test/o/printstash" });

      expect(await screen.findByDisplayValue("https://auth.test/o/printstash")).toBeInTheDocument();
    });

    it("reads as off when SSO is not configured", async () => {
      renderCard();

      expect(await screen.findByRole("switch", { name: SIGN_IN })).toHaveAttribute(
        "aria-checked",
        "false",
      );
    });

    it("keeps the insecure-issuer escape hatch off by default", async () => {
      // An issuer reached over plain HTTP is an authentication flow anybody on
      // the network can read.
      renderCard();

      expect(await screen.findByRole("switch", { name: "Allow HTTP issuer" })).toHaveAttribute(
        "aria-checked",
        "false",
      );
    });
  });

  describe("enabling it", () => {
    it("waits for the issuer URL with the client ID", async () => {
      // Turned on with nothing behind it, the login page gets an SSO button that
      // leads nowhere.
      renderCard({ oidc_client_id: "printstash" });
      const signIn = await screen.findByRole("switch", { name: SIGN_IN });
      expect(signIn).toBeDisabled();
      expect(signIn).toHaveAccessibleDescription("Add the issuer URL and client ID first.");

      await userEvent.type(screen.getByLabelText("Issuer URL"), "https://auth.example.test");

      expect(signIn).toBeEnabled();
    });

    it("refuses to save it on without the issuer URL", async () => {
      const { saveConfig } = renderCard({
        oidc_enabled: true,
        oidc_issuer_url: "https://auth.example.test",
        oidc_client_id: "printstash",
      });
      await userEvent.clear(await screen.findByLabelText("Issuer URL"));

      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      expect(
        await screen.findByText("Issuer URL and client ID are required before enabling SSO."),
      ).toBeVisible();
      expect(saveConfig).not.toHaveBeenCalled();
    });

    it("lets a configuration that lost its issuer be turned off", async () => {
      const { saveConfig } = renderCard({ oidc_enabled: true });

      await userEvent.click(await screen.findByRole("switch", { name: SIGN_IN }));
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(saveConfig).toHaveBeenCalledWith(expect.objectContaining({ oidc_enabled: false })),
      );
    });

    it("saves once both are given", async () => {
      const user = userEvent.setup();
      const { saveConfig } = renderCard({
        oidc_issuer_url: "https://auth.test/o/printstash",
        oidc_client_id: "printstash",
      });
      await user.click(await screen.findByRole("switch", { name: SIGN_IN }));

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(saveConfig).toHaveBeenCalledWith(expect.objectContaining({ oidc_enabled: true })),
      );
    });

    it("lets a disabled configuration be saved incomplete", async () => {
      // Half-entered settings are worth keeping while SSO is off; the check is
      // about turning it on, not about typing.
      const user = userEvent.setup();
      const { saveConfig } = renderCard();
      await userEvent.type(await screen.findByLabelText("Client ID"), "printstash");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() => expect(saveConfig).toHaveBeenCalled());
    });
  });

  describe("the client secret", () => {
    it("does not send one that was never typed", async () => {
      // It is never returned, so an empty field means "keep what is stored".
      const user = userEvent.setup();
      const { saveConfig } = renderCard({ has_oidc_client_secret: true });
      await userEvent.type(await screen.findByLabelText("Client ID"), "printstash");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(saveConfig.mock.calls.at(-1)?.[0]).not.toHaveProperty("oidc_client_secret"),
      );
    });

    it("sends one that was typed", async () => {
      const user = userEvent.setup();
      const { saveConfig } = renderCard();
      await user.type(await screen.findByLabelText("Client secret"), "not-a-real-secret");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(saveConfig).toHaveBeenCalledWith(
          expect.objectContaining({ oidc_client_secret: "not-a-real-secret" }),
        ),
      );
    });

    it("clears the stored one only when asked explicitly", async () => {
      // "Leave blank to keep" and "blank means remove" cannot both be true of
      // one empty field, so removal is its own control.
      const user = userEvent.setup();
      const { saveConfig } = renderCard({ has_oidc_client_secret: true });
      await user.click(await screen.findByRole("button", { name: "Remove client secret" }));

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(saveConfig).toHaveBeenCalledWith(
          expect.objectContaining({ oidc_client_secret: "" }),
        ),
      );
    });
  });

  describe("replacing the stored secret", () => {
    async function startReplacing() {
      const card = renderCard({ has_oidc_client_secret: true });
      await userEvent.click(await screen.findByRole("button", { name: "Replace client secret" }));
      return card;
    }

    it("puts the cursor in the empty field", async () => {
      await startReplacing();

      expect(screen.getByLabelText("Client secret")).toHaveFocus();
    });

    it("sends the new one", async () => {
      const { saveConfig } = await startReplacing();
      await userEvent.type(screen.getByLabelText("Client secret"), "FakeReplacement");

      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(saveConfig).toHaveBeenCalledWith(
          expect.objectContaining({ oidc_client_secret: "FakeReplacement" }),
        ),
      );
    });

    it("keeps the stored one after Cancel", async () => {
      await startReplacing();
      await userEvent.type(screen.getByLabelText("Client secret"), "FakeReplacement");

      await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

      expect(screen.queryByLabelText("Client secret")).toBeNull();
      expect(saveButton()).toBeNull();
    });

    it("keeps the stored one when a removal is taken back", async () => {
      renderCard({ has_oidc_client_secret: true });
      await userEvent.click(await screen.findByRole("button", { name: "Remove client secret" }));
      expect(screen.getByText("Removed when you save")).toBeVisible();

      await userEvent.click(screen.getByRole("button", { name: "Keep it" }));

      expect(screen.getByRole("button", { name: "Replace client secret" })).toBeEnabled();
      expect(saveButton()).toBeNull();
    });
  });

  describe("what the provider needs", () => {
    it("shows the address to register", async () => {
      renderCard();

      expect(await screen.findByText(/\/api\/v1\/auth\/oidc\/callback$/)).toBeVisible();
    });

    it("shows the override of that address instead", async () => {
      renderCard({ oidc_redirect_uri: "https://stash.example.test/callback" });

      expect(await screen.findByText("https://stash.example.test/callback")).toBeVisible();
    });

    it("previews the button of the sign-in page", async () => {
      renderCard({ oidc_display_name: "" });

      await userEvent.type(await screen.findByLabelText("Button name"), "Authelia");

      expect(screen.getByTestId("sso-button-preview")).toHaveTextContent("Sign in with Authelia");
    });
  });

  describe("checking the provider", () => {
    function renderCheck(answer: Response) {
      return renderApp(<OidcSettingsCard />, {
        routes: {
          "GET /api/v1/config": json(aConfig({ oidc_issuer_url: "https://auth.example.test" })),
          "POST /api/v1/config/oidc/check": answer,
        },
      });
    }
    const check = async () =>
      userEvent.click(await screen.findByRole("button", { name: "Check provider" }));

    it("cannot start without an issuer URL", async () => {
      renderCard();

      expect(await screen.findByRole("button", { name: "Check provider" })).toBeDisabled();
    });

    it("confirms a provider that answers", async () => {
      const app = renderCheck(json({ outcome: "ready" }));

      await check();

      expect(await screen.findByText("Provider found")).toBeVisible();
      expect(JSON.parse(app.lastBody())).toEqual({
        issuer_url: "https://auth.example.test",
        allow_insecure_http: false,
      });
    });

    it.each([
      {
        outcome: "invalid_issuer",
        says: "The issuer URL is not valid. It must start with https://.",
      },
      {
        outcome: "unreachable",
        says: "PrintStash could not reach the provider at this address.",
      },
      {
        outcome: "issuer_mismatch",
        says: "The provider answers with a different issuer URL. Copy it exactly.",
      },
      {
        outcome: "invalid_configuration",
        says: "This address does not publish an OpenID Connect configuration.",
      },
    ])("explains $outcome", async ({ outcome, says }) => {
      renderCheck(json({ outcome }));

      await check();

      expect(await screen.findByRole("alert")).toHaveTextContent(says);
      expect(screen.getByText("Not working")).toBeVisible();
    });

    it("reports a check the server could not run", async () => {
      renderCheck(json({ detail: "Command unavailable" }, 503));

      await check();

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "The server had a problem. Try again in a moment.",
      );
    });

    it("forgets the result once the address changes", async () => {
      renderCheck(json({ outcome: "ready" }));
      await check();
      await screen.findByText("Provider found");

      await userEvent.type(screen.getByLabelText("Issuer URL"), "/other");

      expect(screen.queryByText("Provider found")).toBeNull();
      expect(screen.getByText("Not checked")).toBeVisible();
    });
  });

  describe("saving", () => {
    it("offers nothing to save until something differs", async () => {
      renderCard({ oidc_client_id: "printstash" });
      const client = await screen.findByLabelText("Client ID");
      expect(saveButton()).toBeNull();

      await userEvent.type(client, "x");
      expect(saveButton()).toBeEnabled();
      await userEvent.type(client, "{Backspace}");

      expect(saveButton()).toBeNull();
    });

    it("returns to the saved settings when changes are discarded", async () => {
      const { saveConfig } = renderCard({ oidc_client_id: "printstash" });
      await userEvent.type(await screen.findByLabelText("Client ID"), "-draft");

      await userEvent.click(screen.getByRole("button", { name: "Discard" }));

      expect(screen.getByLabelText("Client ID")).toHaveValue("printstash");
      expect(saveConfig).not.toHaveBeenCalled();
    });

    it("confirms the settings landed", async () => {
      const user = userEvent.setup();
      renderCard();
      await userEvent.type(await screen.findByLabelText("Client ID"), "printstash");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText("Single sign-on settings saved.")).toBeInTheDocument();
    });

    it("surfaces a configuration the server refused", async () => {
      const user = userEvent.setup();
      const config = aConfig();
      renderApp(<OidcSettingsCard />, {
        routes: {
          "GET /api/v1/config": json(config),
          "PUT /api/v1/config": json({ detail: "issuer_unreachable" }, 503),
        },
      });
      await userEvent.type(await screen.findByLabelText("Client ID"), "printstash");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText("Issuer unreachable.")).toBeInTheDocument();
    });
  });
});

describe("OIDC remote ownership recovery", () => {
  it("keeps unavailable configuration out of a writable empty form", async () => {
    const app = renderApp(<OidcSettingsCard />, {
      routes: { "GET /api/v1/config": json({ detail: "config_unavailable" }, 503) },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Configuration could not be loaded.",
    );
    expect(saveButton()).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
  });
  it("holds advanced configuration controls while its first read is pending", async () => {
    const read = Promise.withResolvers<Response>();
    renderApp(<OidcSettingsCard />, { routes: { "GET /api/v1/config": () => read.promise } });
    expect(screen.queryByLabelText("Scopes")).toBeNull();
    expect(screen.queryByLabelText("Administrator groups")).toBeNull();
    await act(async () => {
      read.resolve(json(aConfig()));
    });
    expect(await screen.findByLabelText("Scopes")).toBeEnabled();
  });
  it("preserves a dirty OIDC draft through a background configuration replacement", async () => {
    const base = aConfig({ oidc_issuer_url: "https://base.example.test" });
    const app = renderApp(<OidcSettingsCard />, { routes: { "GET /api/v1/config": json(base) } });
    const issuer = await screen.findByDisplayValue(base.oidc_issuer_url);
    await userEvent.clear(issuer);
    await userEvent.type(issuer, "https://draft.example.test");
    app.route({
      "GET /api/v1/config": json({ ...base, oidc_issuer_url: "https://remote.example.test" }),
    });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["vault-config"] });
    });
    expect(screen.getByLabelText("Issuer URL")).toHaveValue("https://draft.example.test");
    expect(app.client.getQueryData(["vault-config"])).toMatchObject({
      oidc_issuer_url: "https://remote.example.test",
    });
  });
});

describe("OIDC draft lifetime", () => {
  it("keeps a failed-refresh draft read-only until explicit recovery", async () => {
    const app = renderCard({ oidc_issuer_url: "https://base.example.test" });
    const issuer = await screen.findByLabelText("Issuer URL");
    await userEvent.clear(issuer);
    await userEvent.type(issuer, "https://draft.example.test");
    app.route({ "GET /api/v1/config": json({ detail: "unavailable" }, 503) });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["vault-config"] });
    });
    await screen.findByRole("alert");
    expect(screen.getByLabelText("Issuer URL")).toHaveValue("https://draft.example.test");
    expect(screen.getByLabelText("Issuer URL")).toBeDisabled();
    expect(saveButton()).toBeDisabled();
    app.route({
      "GET /api/v1/config": json(aConfig({ oidc_issuer_url: "https://latest.example.test" })),
    });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByLabelText("Issuer URL")).toBeEnabled());
    expect(screen.getByLabelText("Issuer URL")).toHaveValue("https://draft.example.test");
  });
  it("hides a denied cached configuration", async () => {
    const app = renderCard({ oidc_issuer_url: "https://private.example.test" });
    await screen.findByDisplayValue("https://private.example.test");
    app.route({ "GET /api/v1/config": json({ detail: "forbidden" }, 403) });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["vault-config"] });
    });
    await screen.findByRole("alert");
    expect(screen.queryByLabelText("Issuer URL")).toBeNull();
    expect(saveButton()).toBeNull();
    expect(screen.getByRole("alert")).toBeVisible();
  });
  it("discards typed credentials on private retirement", async () => {
    renderCard();
    const secret = await screen.findByLabelText("Client secret");
    await userEvent.type(secret, "FakeRetiredSecret");
    await act(async () => {
      clearLogin();
    });
    expect(screen.queryByDisplayValue("FakeRetiredSecret")).toBeNull();
    expect(screen.queryByLabelText("Client secret")).toBeNull();
  });
  it("reflects a new saved configuration while the editor is clean", async () => {
    const app = renderCard({ oidc_issuer_url: "https://base.example.test" });
    await screen.findByDisplayValue("https://base.example.test");
    app.route({
      "GET /api/v1/config": json(aConfig({ oidc_issuer_url: "https://latest.example.test" })),
    });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["vault-config"] });
    });
    await waitFor(() =>
      expect(screen.getByLabelText("Issuer URL")).toHaveValue("https://latest.example.test"),
    );
  });
});

describe("OIDC acknowledgement intent", () => {
  it("uses the acknowledged saved fields without another configuration read", async () => {
    const app = renderCard({ oidc_issuer_url: "https://base.example.test" });
    app.saveConfig.mockResolvedValue(
      aVaultConfig({ edit_version: 2, oidc_issuer_url: "https://normalized.example.test" }),
    );
    const issuer = await screen.findByLabelText("Issuer URL");
    await userEvent.clear(issuer);
    await userEvent.type(issuer, "https://sent.example.test");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(issuer).toHaveValue("https://normalized.example.test"));
    expect(app.requestsWithMethod("GET")).toHaveLength(1);
  });
  it("does not let a disposed save erase a new editor secret", async () => {
    const old = Promise.withResolvers<Response>();
    const app = renderApp(<OidcSettingsCard />, {
      routes: { "GET /api/v1/config": json(aConfig()), "PUT /api/v1/config": () => old.promise },
    });
    await userEvent.type(await screen.findByLabelText("Client secret"), "FakeOldSecret");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    app.unmount();
    const fresh = renderApp(<OidcSettingsCard />, {
      routes: { "GET /api/v1/config": json(aConfig({ oidc_display_name: "New editor" })) },
    });
    await userEvent.type(await screen.findByLabelText("Client secret"), "FakeNewSecret");
    await act(async () => {
      old.resolve(json(aConfig({ oidc_display_name: "Retired acknowledgement" })));
      await old.promise;
    });
    expect(screen.getByLabelText("Client secret")).toHaveValue("FakeNewSecret");
    expect(screen.queryByText("Single sign-on settings saved.")).toBeNull();
    expect(fresh.client.getQueryData(["vault-config"])).toMatchObject({
      oidc_display_name: "New editor",
    });
  });
});
