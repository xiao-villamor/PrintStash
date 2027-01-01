/** These switches narrow a local installation. Choosing a default only affects this account. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearLogin } from "@/lib/auth-store";
import { toast } from "@/lib/toast";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";
import { readPreferredEngine } from "../engine-preference";
import english from "../messages/en.json";

const SETTING = "/api/v1/slicing/settings";
const GET = `GET ${SETTING}`;
const PUT = `PUT ${SETTING}/desk`;
const AVAILABLE = "GET /api/v1/slicing/engines";
const at = "/settings?section=api";
const local = { id: "local", label: "Bench", execution: "server" };
const desk = { id: "desk", label: "Workstation", execution: "desktop" };
const epoch = "d".repeat(32);
const seed: [readonly string[], unknown][] = [[["feature-messages", "slicing", "en"], english]];

function snapshot(enabled = true, version = 1) {
  return {
    edit_epoch: epoch,
    edit_version: version,
    engines: [
      { ...local, enabled: true },
      { ...desk, enabled },
    ],
  };
}

function available(connected = true) {
  return {
    enabled: true,
    engines: (connected ? [local, desk] : [local]).map((entry) => ({
      ...entry,
      name: "OrcaSlicer",
      version: "2.5.3",
      binary_sha256: "b".repeat(64),
    })),
  };
}

function renderEngines(routes: RouteTable = {}) {
  return renderSettings({
    at,
    seed,
    routes: { [GET]: json(snapshot()), [AVAILABLE]: json(available()), ...routes },
  });
}

async function card() {
  return within(await screen.findByRole("group", { name: "Slicing engines" }));
}

const desktop = async () => (await card()).findByRole("switch", { name: "Workstation" });
const preferred = async () => (await card()).findByRole("combobox", { name: "Default engine" });

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver);
  vi.stubGlobal("scrollTo", () => {});
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("slicing settings", () => {
  it("leaves the default installation optional", async () => {
    renderSettings({ at, seed });
    const shown = await card();

    expect(await shown.findByText("No slicing engines are configured.")).toBeVisible();
    expect(shown.queryByRole("switch")).toBeNull();
    expect(shown.getByRole("link", { name: "Installation guide" })).toHaveAttribute(
      "href",
      expect.stringContaining("docs/slicers.md"),
    );
  });

  it("offers each available engine to a member", async () => {
    const app = renderSettings({
      at,
      seed,
      auth: memberSession(),
      routes: {
        [AVAILABLE]: json({ ...available(false), unavailable: [desk] }),
      },
    });
    const control = await preferred();
    const shown = await card();
    expect(shown.queryByRole("switch")).toBeNull();
    expect(shown.getByText("Workstation")).toBeVisible();
    expect(within(control).queryByRole("option", { name: /Workstation/ })).toBeNull();
    await userEvent.selectOptions(control, "local");

    expect(readPreferredEngine()).toBe("local");
    expect(app.requests().some(({ url }) => url === SETTING)).toBe(false);
    expect(app.requestsWithMethod("PUT")).toEqual([]);
    await userEvent.selectOptions(control, "");
    expect(readPreferredEngine()).toBeNull();
  });

  it("changes one installation switch after confirmation", async () => {
    let active = true;
    let match = "";
    const app = renderEngines({
      [AVAILABLE]: () => json(available(active)),
      [PUT]: (_url, init) => {
        match = new Headers(init?.headers).get("If-Match") ?? "";
        active = false;
        return json(snapshot(false, 2));
      },
    });
    await userEvent.selectOptions(await preferred(), "desk");
    await userEvent.click(await desktop());

    await waitFor(async () => expect(await desktop()).not.toBeChecked());
    expect(match).toBe(`"slicing-settings-e${epoch}-v1"`);
    expect(app.requestsWithMethod("PUT")).toMatchObject([
      { url: SETTING + "/desk", body: JSON.stringify({ enabled: false }) },
    ]);
    await waitFor(async () => expect(await preferred()).toHaveValue(""));
    expect(readPreferredEngine()).toBe("desk");
    expect(await (await card()).findByText(/default engine is unavailable/i)).toBeVisible();
  });

  it("distinguishes providers with the same label", async () => {
    const installed = snapshot();
    const connected = available();
    installed.engines[1] = { ...local, enabled: true, id: "desk" };
    connected.engines[1] = { ...connected.engines[0], id: "desk" };
    renderEngines({
      [GET]: json(installed),
      [AVAILABLE]: json(connected),
    });

    const shown = await card();
    expect(await shown.findByRole("switch", { name: "Bench (desk)" })).toBeChecked();
    expect(shown.getByRole("switch", { name: "Bench (local)" })).toBeChecked();
    const choices = within(await preferred());
    expect(choices.getByRole("option", { name: "Bench (desk) · Server" })).toHaveValue("desk");
    expect(choices.getByRole("option", { name: "Bench (local) · Server" })).toHaveValue("local");
  });

  it.each([412, 503, 200])("reconciles an unconfirmed preference change (%i)", async (status) => {
    let state = snapshot();
    const success = vi.spyOn(toast, "success");
    const app = renderEngines({
      [GET]: () => json(state),
      [PUT]: () => {
        state = snapshot(false, 3);
        return status === 200 ? json(snapshot(true, 2)) : json({ detail: "edit_conflict" }, status);
      },
    });
    await userEvent.click(await desktop());

    expect(await (await card()).findByRole("alert")).toBeVisible();
    await waitFor(async () => expect(await desktop()).not.toBeChecked());
    expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    expect(success).not.toHaveBeenCalled();
  });

  it("does not expose new controls when the policy fails", async () => {
    const app = renderEngines({ [GET]: json({ detail: "slicing_policy_invalid" }, 503) });
    const shown = await card();

    expect(await shown.findByText("Couldn’t load slicing engine settings.")).toBeVisible();
    expect(
      shown.getByText(
        "Ask the server operator to check the slicing engine settings file and its permissions.",
      ),
    ).toBeVisible();
    expect(shown.queryByRole("switch")).toBeNull();
    app.route({ [GET]: json(snapshot()) });
    await userEvent.click(shown.getByRole("button", { name: "Retry" }));
    expect(await desktop()).toBeChecked();
  });

  it("discards a delayed receipt from a different session", async () => {
    const reply = Promise.withResolvers<Response>();
    const success = vi.spyOn(toast, "success");
    const app = renderEngines({ [PUT]: () => reply.promise });
    await userEvent.click(await desktop());
    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(await desktop()).toBeDisabled();
    await act(async () => {
      clearLogin();
      reply.resolve(json(snapshot(false, 2)));
      await reply.promise;
    });
    expect(success).not.toHaveBeenCalled();
    expect(app.requestsWithMethod("PUT")).toHaveLength(1);
  });
});
