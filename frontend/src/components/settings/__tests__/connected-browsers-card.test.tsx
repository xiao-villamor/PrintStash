/**
 * The browsers that can save here: renaming one, and taking its access away.
 *
 * Two tabs can rename the same browser, so a rename carries the version it started from
 * and a lost race is reviewed instead of overwritten. Disconnecting confirms first: doing
 * it by accident locks out the browser somebody is holding.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ExtensionSettings } from "@/components/settings/extension-settings";
import { useApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { clearLogin } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import { browserDevicesKey, type BrowserPairingsTransport } from "@/lib/queries/settings-browsers";
import { queryClient } from "@/lib/query-client";
import { aApiKey } from "@/test-support/account";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { BrowserDeviceRead } from "@/types";

const FIREFOX: BrowserDeviceRead = {
  id: 4,
  edit_epoch: "a".repeat(32),
  edit_version: 1,
  name: "Workshop Firefox",
  created_at: "2026-08-24T01:00:00Z",
  last_used_at: null,
  revoked_at: null,
};

function transport() {
  return {
    createBrowserPairing: vi.fn<BrowserPairingsTransport["createBrowserPairing"]>(),
    listBrowserDevices: vi
      .fn<BrowserPairingsTransport["listBrowserDevices"]>()
      .mockResolvedValue([FIREFOX]),
    renameBrowserDevice: vi.fn<BrowserPairingsTransport["renameBrowserDevice"]>(),
    revokeBrowserDevice: vi.fn<BrowserPairingsTransport["revokeBrowserDevice"]>(),
  };
}

let api = transport();

function Browsers() {
  return <ExtensionSettings api={api} apiKeys={useApiKeyIssuing(true)} />;
}

function renderBrowsers(routes: RouteTable = {}) {
  return renderApp(<Browsers />, {
    routes: { "GET /api/v1/auth/api-keys": () => json([]), ...routes },
  });
}

async function chooseAction(name: string, action: string) {
  await userEvent.click(await screen.findByRole("button", { name: `More actions for ${name}` }));
  await userEvent.click(await screen.findByRole("menuitem", { name: action }));
}

/** Opens the inline rename field of a connected browser and returns its input. */
async function openRename(name: string) {
  await chooseAction(name, "Rename");
  return screen.getByLabelText(`Browser name for ${name}`);
}

beforeEach(() => {
  api = transport();
});

describe("ConnectedBrowsersCard", () => {
  it("retains the original browser base during refresh", async () => {
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "My draft");
    const rows = await api.listBrowserDevices();
    const original = rows[0]!;
    vi.mocked(api.listBrowserDevices).mockResolvedValue([
      { ...original, name: "Other editor", edit_version: 2 },
    ]);
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: browserDevicesKey });
    });
    vi.mocked(api.renameBrowserDevice).mockRejectedValue(
      new ApiError(412, "edit_conflict", "edit_conflict"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    await waitFor(() =>
      expect(api.renameBrowserDevice).toHaveBeenCalledWith(
        4,
        { name: "My draft" },
        expect.objectContaining({ base: expect.objectContaining({ edit_version: 1 }) }),
      ),
    );
  });

  it("requires review after a browser conflict", async () => {
    vi.mocked(api.renameBrowserDevice).mockRejectedValue(
      new ApiError(412, "edit_conflict", "edit_conflict"),
    );
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "My draft");
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    expect(await screen.findByRole("button", { name: "Review current values" })).toBeVisible();
    expect(input).toHaveValue("My draft");
    expect(screen.getByRole("button", { name: "Save browser name" })).toBeDisabled();
    expect(api.renameBrowserDevice).toHaveBeenCalledTimes(1);
  });

  it("saves explicitly revised browser changes", async () => {
    const [original] = await api.listBrowserDevices();
    if (!original) throw new Error("Missing browser fixture");
    vi.mocked(api.renameBrowserDevice)
      .mockRejectedValueOnce(new ApiError(412, "edit_conflict", "edit_conflict"))
      .mockImplementationOnce(async (id, { name }, { base }) => ({
        ...original,
        id,
        name,
        ...base,
        edit_version: base.edit_version + 1,
      }));
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "My draft");
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    await screen.findByRole("button", { name: "Review current values" });
    vi.mocked(api.listBrowserDevices).mockResolvedValue([
      { ...original, name: "Winner", edit_version: 2 },
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    expect(await screen.findByText("Current browser name: Winner")).toBeVisible();
    expect(input).toHaveValue("My draft");
    await userEvent.click(screen.getByRole("button", { name: "Save revised changes" }));
    await waitFor(() =>
      expect(api.renameBrowserDevice).toHaveBeenLastCalledWith(
        4,
        { name: "My draft" },
        expect.objectContaining({ base: expect.objectContaining({ edit_version: 2 }) }),
      ),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Review current values" }),
      ).not.toBeInTheDocument(),
    );
    expect(queryClient.getQueryData(browserDevicesKey)).toEqual([
      expect.objectContaining({ name: "My draft", edit_version: 3 }),
    ]);
  });

  it("adopts a replacement browser pairing", async () => {
    const [original] = await api.listBrowserDevices();
    if (!original) throw new Error("Missing browser fixture");
    vi.mocked(api.renameBrowserDevice).mockRejectedValue(
      new ApiError(412, "edit_conflict", "edit_conflict"),
    );
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "Old draft");
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    await screen.findByRole("button", { name: "Review current values" });
    vi.mocked(api.listBrowserDevices).mockResolvedValue([
      { ...original, name: "Replacement", edit_epoch: "b".repeat(32) },
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    expect(await screen.findByRole("button", { name: "Save revised changes" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Use current values" }));
    expect(input).toHaveValue("Replacement");
    expect(screen.getByRole("button", { name: "Save browser name" })).toBeDisabled();
    expect(api.renameBrowserDevice).toHaveBeenCalledTimes(1);
  });

  it.each([401, 403, 404, 200])("retires an inaccessible browser editor: %s", async (status) => {
    vi.mocked(api.renameBrowserDevice).mockRejectedValue(
      new ApiError(412, "edit_conflict", "edit_conflict"),
    );
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "Private draft");
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    await screen.findByRole("button", { name: "Review current values" });
    if (status === 200) vi.mocked(api.listBrowserDevices).mockResolvedValue([]);
    else
      vi.mocked(api.listBrowserDevices).mockRejectedValue(
        new ApiError(status, "forbidden", "forbidden"),
      );
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    await waitFor(() => expect(input).not.toBeInTheDocument());
    expect(screen.queryByDisplayValue("Private draft")).not.toBeInTheDocument();
    expect(api.renameBrowserDevice).toHaveBeenCalledTimes(1);
  });

  it("refuses an obsolete browser receipt", async () => {
    const [original] = await api.listBrowserDevices();
    if (!original) throw new Error("Missing browser fixture");
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof api.renameBrowserDevice>>>();
    vi.mocked(api.renameBrowserDevice).mockReturnValue(pending.promise);
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "Retired name");
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    await waitFor(() => expect(api.renameBrowserDevice).toHaveBeenCalledTimes(1));
    await act(async () => {
      clearLogin();
      pending.resolve({ ...original, name: "Retired name", edit_version: 2 });
      await pending.promise;
    });
    expect(queryClient.getQueryData(browserDevicesKey)).toBeUndefined();
    expect(screen.queryByDisplayValue("Retired name")).not.toBeInTheDocument();
  });

  it("keeps review failure recoverable", async () => {
    vi.mocked(api.renameBrowserDevice).mockRejectedValue(new TypeError("Failed to fetch"));
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "Uncertain draft");
    await userEvent.click(screen.getByRole("button", { name: "Save browser name" }));
    await screen.findByRole("button", { name: "Review current values" });
    vi.mocked(api.listBrowserDevices).mockRejectedValueOnce(
      new ApiError(503, "unavailable", "unavailable"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Review current values" })).toBeEnabled(),
    );
    expect(input).toHaveValue("Uncertain draft");
    expect(screen.queryByRole("button", { name: "Save revised changes" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Review current values" }));
    expect(await screen.findByText("Current browser name: Workshop Firefox")).toBeVisible();
    expect(api.renameBrowserDevice).toHaveBeenCalledTimes(1);
  });

  it("saves a new name", async () => {
    vi.mocked(api.renameBrowserDevice).mockResolvedValue({
      ...FIREFOX,
      name: "Office Firefox",
      edit_version: 2,
    });
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);

    await userEvent.type(input, "Office Firefox{Enter}");

    expect(await screen.findByText("Office Firefox")).toBeVisible();
    expect(api.renameBrowserDevice).toHaveBeenCalledWith(
      4,
      { name: "Office Firefox" },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });

  it("drops the typed name when the rename is cancelled", async () => {
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.type(input, " in the garage");

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.getByText("Workshop Firefox")).toBeVisible();
    expect(api.renameBrowserDevice).not.toHaveBeenCalled();
  });

  it("retains the typed name after a transient read failure", async () => {
    renderBrowsers();
    const input = await openRename("Workshop Firefox");
    await userEvent.clear(input);
    await userEvent.type(input, "Unsaved name");
    vi.mocked(api.listBrowserDevices).mockRejectedValueOnce(
      new ApiError(503, "unavailable", "unavailable"),
    );

    await act(async () => {
      await queryClient.refetchQueries({ queryKey: browserDevicesKey });
    });

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByLabelText("Browser name for Workshop Firefox")).toHaveValue("Unsaved name");
  });

  it("asks before disconnecting a browser", async () => {
    renderBrowsers();

    await chooseAction("Workshop Firefox", "Disconnect");

    expect(
      await screen.findByRole("dialog", { name: "Disconnect Workshop Firefox?" }),
    ).toBeVisible();
    expect(api.revokeBrowserDevice).not.toHaveBeenCalled();
  });

  it("removes a browser once it is disconnected", async () => {
    renderBrowsers();
    await chooseAction("Workshop Firefox", "Disconnect");
    vi.mocked(api.listBrowserDevices).mockResolvedValue([
      { ...FIREFOX, revoked_at: "2026-08-24T02:00:00Z" },
    ]);

    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Disconnect" }),
    );

    await waitFor(() => expect(screen.queryByText("Workshop Firefox")).toBeNull());
    expect(api.revokeBrowserDevice).toHaveBeenCalledWith(
      4,
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });

  it("keeps the confirmation open when disconnecting fails", async () => {
    vi.mocked(api.revokeBrowserDevice).mockRejectedValue(
      new ApiError(503, "unavailable", "unavailable"),
    );
    renderBrowsers();
    await chooseAction("Workshop Firefox", "Disconnect");
    const dialog = screen.getByRole("dialog");

    await userEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));

    expect(await within(dialog).findByRole("alert")).toBeVisible();
    expect(dialog).toBeVisible();
  });

  it("disconnects a one-click browser by revoking its key", async () => {
    vi.mocked(api.listBrowserDevices).mockResolvedValue([]);
    const app = renderBrowsers({
      "GET /api/v1/auth/api-keys": () =>
        json([aApiKey({ name: "Browser extension", last_used_at: "2026-08-24T01:00:00Z" })]),
      "DELETE /api/v1/auth/api-keys/9": () => json(null, 204),
    });
    await chooseAction("Browser extension", "Disconnect");

    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Disconnect" }),
    );

    await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
    expect(api.revokeBrowserDevice).not.toHaveBeenCalled();
  });
});
