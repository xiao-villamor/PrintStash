/**
 * A key is shown once, so the page has to say what it is for, let it be copied, and
 * never claim more than the server confirmed. The backend enforces the access chosen here.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API_KEY_ACCESS } from "@/components/settings/api-key-access";
import { aApiKey } from "@/test-support/account";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";

const SECTION = "/settings?section=api";
const KEYS = "/api/v1/auth/api-keys";
const MINTED = { ...aApiKey(), api_key: "ps_test_this-is-not-a-real-key" };

function renderKeys(routes: RouteTable = {}) {
  return renderSettings({ at: SECTION, routes });
}

async function openCreate() {
  const create = await screen.findByRole("button", { name: "Create key" });
  await waitFor(() => expect(create).toBeEnabled());
  await userEvent.click(create);
  return within(await screen.findByRole("dialog", { name: "Create API key" }));
}

async function createKey(name = "Slicer") {
  const dialog = await openCreate();
  await userEvent.type(dialog.getByLabelText("Name"), name);
  await userEvent.click(dialog.getByRole("button", { name: "Create key" }));
}

const ready = () => screen.findByRole("dialog", { name: "Slicer is ready" });

beforeEach(() => vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver));
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("ApiSettings", () => {
  describe("the keys already created", () => {
    it("says what each key can do", async () => {
      renderKeys({ [`GET ${KEYS}`]: () => json([aApiKey({ access: "library_read" })]) });

      const row = within(await screen.findByRole("row", { name: "Slicer" }));

      expect(row.getByText("Read library")).toBeVisible();
      expect(row.getByText("Never")).toBeVisible();
      expect(row.getByText("No expiry")).toBeVisible();
    });

    it("asks before revoking a key", async () => {
      const app = renderKeys({ [`GET ${KEYS}`]: () => json([aApiKey()]) });

      await userEvent.click(await screen.findByRole("button", { name: "Revoke Slicer" }));

      expect(await screen.findByRole("dialog", { name: "Revoke this API key?" })).toHaveTextContent(
        "Anything using Slicer stops working immediately.",
      );
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("revokes the key once confirmed", async () => {
      const app = renderKeys({
        [`GET ${KEYS}`]: () => json([aApiKey()]),
        [`DELETE ${KEYS}/9`]: () => json(null, 204),
      });
      await userEvent.click(await screen.findByRole("button", { name: "Revoke Slicer" }));

      const dialog = within(await screen.findByRole("dialog"));
      await userEvent.click(dialog.getByRole("button", { name: "Revoke API key" }));

      await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
      expect(app.requestsWithMethod("DELETE")[0].url).toBe(`${KEYS}/9`);
    });

    it("retries an unavailable list without claiming it empty", async () => {
      const app = renderKeys({ [`GET ${KEYS}`]: () => json({ detail: "unavailable" }, 503) });
      const failure = await screen.findByRole("alert");
      expect(failure).toHaveTextContent("API keys could not be loaded.");
      expect(screen.queryByText("No keys yet.")).toBeNull();

      app.route({ [`GET ${KEYS}`]: () => json([aApiKey()]) });
      await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

      expect(await screen.findByRole("row", { name: "Slicer" })).toBeVisible();
    });

    it("is open to a member for their own keys", async () => {
      renderSettings({ at: SECTION, auth: memberSession() });

      expect(await screen.findByText("No keys yet.")).toBeVisible();
      expect(screen.getByRole("button", { name: "Create key" })).toBeEnabled();
    });
  });

  describe("creating a key", () => {
    it("requires a name", async () => {
      const app = renderKeys();
      const dialog = await openCreate();

      await userEvent.click(dialog.getByRole("button", { name: "Create key" }));

      expect(dialog.getByLabelText("Name")).toBeInvalid();
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("starts with read access for a limited time", async () => {
      const app = renderKeys({ [`POST ${KEYS}`]: () => json(MINTED) });

      await createKey();

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        name: "Slicer",
        access: "library_read",
        expires_at: expect.any(String),
      });
    });

    it("sends no end for a key that never expires", async () => {
      const app = renderKeys({ [`POST ${KEYS}`]: () => json(MINTED) });
      const dialog = await openCreate();
      await userEvent.type(dialog.getByLabelText("Name"), "Slicer");

      await userEvent.click(dialog.getByRole("radio", { name: "Never" }));
      await userEvent.click(dialog.getByRole("button", { name: "Create key" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).not.toHaveProperty("expires_at");
    });

    it.each(API_KEY_ACCESS.map((access) => ({ access })))(
      "sends the $access access chosen",
      async ({ access }) => {
        const app = renderKeys({ [`POST ${KEYS}`]: () => json({ ...MINTED, access }) });
        const dialog = await openCreate();
        await userEvent.type(dialog.getByLabelText("Name"), "Slicer");
        const option = dialog
          .getAllByRole<HTMLInputElement>("radio")
          .find((radio) => radio.value === access);
        if (!option) throw new Error(`No option for ${access}`);

        await userEvent.click(option);
        await userEvent.click(dialog.getByRole("button", { name: "Create key" }));

        await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
        expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({ access });
      },
    );

    it("sends the day a temporary key ends", async () => {
      const app = renderKeys({ [`POST ${KEYS}`]: () => json(MINTED) });
      const dialog = await openCreate();
      await userEvent.type(dialog.getByLabelText("Name"), "Slicer");
      const before = Date.now();

      await userEvent.click(dialog.getByRole("radio", { name: "30 days" }));
      await userEvent.click(dialog.getByRole("button", { name: "Create key" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      const { expires_at } = JSON.parse(app.requestsWithMethod("POST")[0].body);
      const days = (Date.parse(expires_at) - before) / 86_400_000;
      expect(Math.round(days)).toBe(30);
    });

    it("keeps the draft after a refused request", async () => {
      renderKeys({ [`POST ${KEYS}`]: () => json({ detail: "Command unavailable" }, 503) });

      await createKey();

      expect(
        await screen.findByText("The server had a problem. Try again in a moment."),
      ).toBeVisible();
      expect(screen.getByLabelText("Name")).toHaveValue("Slicer");
    });
  });

  describe("the key that was just created", () => {
    const issued = {
      [`POST ${KEYS}`]: () => json(MINTED),
    };

    it("shows the secret once", async () => {
      renderKeys(issued);
      await createKey();

      const dialog = within(await ready());

      expect(dialog.getByText(MINTED.api_key)).toBeVisible();
      expect(dialog.getByText("Copy it now. PrintStash does not show it again.")).toBeVisible();
    });

    it.each([
      { button: "Copy API key", expected: "", copied: "API key copied." },
      {
        button: "Copy script example",
        expected: "/api/v1/auth/login",
        copied: "Script example copied.",
      },
      { button: "Orca command", expected: "--api-key", copied: "OrcaSlicer command copied." },
    ])("copies a complete secret with $button", async ({ button, expected, copied }) => {
      const user = userEvent.setup();
      renderKeys(issued);
      await createKey();

      await user.click(within(await ready()).getByRole("button", { name: button }));

      expect(await screen.findByText(copied)).toBeVisible();
      const text = await navigator.clipboard.readText();
      expect(text).toContain(expected);
      expect(text).toContain(MINTED.api_key);
    });

    it("offers the OrcaSlicer command only for a key with full access", async () => {
      renderKeys({ [`POST ${KEYS}`]: () => json({ ...MINTED, access: "library_read" }) });
      await createKey();

      const dialog = within(await ready());

      expect(dialog.queryByRole("button", { name: "Orca command" })).toBeNull();
    });

    it("reports a refused clipboard without confirming a copy", async () => {
      vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
      const original = document.execCommand;
      document.execCommand = () => false;
      try {
        renderKeys(issued);
        await createKey();

        await userEvent.click(within(await ready()).getByRole("button", { name: "Copy API key" }));

        expect(
          await screen.findByText("Copy failed. Select the text and copy it manually."),
        ).toBeVisible();
        expect(screen.queryByText("API key copied.")).toBeNull();
      } finally {
        document.execCommand = original;
      }
    });

    it("forgets the secret without revoking the key", async () => {
      const app = renderKeys(issued);
      await createKey();

      await userEvent.click(within(await ready()).getByRole("button", { name: "Done" }));

      expect(screen.queryByText(MINTED.api_key)).toBeNull();
      expect(await screen.findByRole("row", { name: "Slicer" })).toBeVisible();
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("hides the secret once the account can no longer read its keys", async () => {
      const app = renderKeys(issued);
      await createKey();
      await ready();
      app.route({ [`GET ${KEYS}`]: () => json({ detail: "denied" }, 403) });

      await act(async () => {
        await app.client.refetchQueries({ queryKey: ["api-keys"] });
      });

      expect(await screen.findByRole("alert")).toHaveTextContent("API keys could not be loaded.");
      expect(screen.queryByText(MINTED.api_key)).toBeNull();
      expect(screen.getByRole("button", { name: "Create key" })).toBeDisabled();
    });
  });

  describe("assistants while remote MCP is off", () => {
    it("tells an administrator how to turn it on", async () => {
      renderKeys();

      expect(
        await screen.findByText(/Set VAULT_MCP_PUBLIC_URL to your public HTTPS/),
      ).toBeVisible();
      expect(screen.queryByText(/Your PrintStash administrator can enable it/)).toBeNull();
    });

    it("sends a member to the administrator", async () => {
      renderSettings({ at: SECTION, auth: memberSession() });

      expect(await screen.findByText(/Your PrintStash administrator can enable it/)).toBeVisible();
      expect(screen.queryByText(/VAULT_MCP_PUBLIC_URL/)).toBeNull();
    });
  });
});
