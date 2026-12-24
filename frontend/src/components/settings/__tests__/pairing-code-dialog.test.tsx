/**
 * Pairing another browser: a temporary code to type there, never the credential it earns.
 *
 * The code is safe to read off a screen because it works once and for minutes. It stays out
 * of every cache, and the dialog closes itself when the other browser uses it.
 */
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PairingCodeDialog } from "@/components/settings/pairing-code-dialog";
import { clearLogin } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import type { BrowserPairingsTransport } from "@/lib/queries/settings-browsers";
import { queryClient } from "@/lib/query-client";
import { toast } from "@/lib/toast";
import { renderApp } from "@/test-support/render";
import type { BrowserDeviceRead } from "@/types";

const NOW = new Date("2026-08-24T01:00:00Z");
const PAIRING = { code: "PAIR-1234", expires_at: "2026-08-24T01:10:00Z" };
const KNOWN: BrowserDeviceRead = {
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
    createBrowserPairing: vi
      .fn<BrowserPairingsTransport["createBrowserPairing"]>()
      .mockResolvedValue(PAIRING),
    listBrowserDevices: vi
      .fn<BrowserPairingsTransport["listBrowserDevices"]>()
      .mockResolvedValue([KNOWN]),
    renameBrowserDevice: vi.fn<BrowserPairingsTransport["renameBrowserDevice"]>(),
    revokeBrowserDevice: vi.fn<BrowserPairingsTransport["revokeBrowserDevice"]>(),
  };
}

let api = transport();

function renderDialog(onConnectHere?: () => void) {
  const onClose = vi.fn<() => void>();
  const app = renderApp(
    <PairingCodeDialog api={api} known={[KNOWN]} onClose={onClose} onConnectHere={onConnectHere} />,
  );
  return { ...app, onClose };
}

const later = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW });
  api = transport();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("PairingCodeDialog", () => {
  it("creates one code as it opens", async () => {
    renderDialog();

    expect(await screen.findByText("PAIR-1234")).toBeVisible();
    expect(screen.getByText("Waiting for the other browser")).toBeVisible();
    expect(screen.getByRole("timer")).toHaveTextContent("10:00");
    expect(api.createBrowserPairing).toHaveBeenCalledOnce();
  });

  it("shows a code when React mounts it twice", async () => {
    renderApp(
      <StrictMode>
        <PairingCodeDialog api={api} known={[]} onClose={() => {}} />
      </StrictMode>,
    );

    expect(await screen.findByText("PAIR-1234")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps the code out of every cache", async () => {
    renderDialog();
    await screen.findByText("PAIR-1234");

    const cached = queryClient.getQueryCache().getAll();

    expect(JSON.stringify(cached.map((query) => query.state.data))).not.toContain("PAIR-1234");
    expect(queryClient.getMutationCache().getAll()).toEqual([]);
  });

  it("closes when another browser uses the code", async () => {
    const app = renderDialog();
    await screen.findByText("PAIR-1234");
    vi.mocked(api.listBrowserDevices).mockResolvedValue([
      KNOWN,
      { ...KNOWN, id: 5, name: "Kitchen Chrome" },
    ]);

    await later(3000);

    await waitFor(() => expect(app.onClose).toHaveBeenCalled());
  });

  it("keeps waiting while only known browsers are listed", async () => {
    const app = renderDialog();
    await screen.findByText("PAIR-1234");

    await later(6000);

    expect(app.onClose).not.toHaveBeenCalled();
  });

  it("replaces an expired code when asked", async () => {
    renderDialog();
    await screen.findByText("PAIR-1234");
    await later(10 * 60 * 1000);
    expect(
      await screen.findByText("This code expired. Create a new one to continue."),
    ).toBeVisible();
    vi.mocked(api.createBrowserPairing).mockResolvedValue({
      code: "PAIR-5678",
      expires_at: "2026-08-24T01:30:00Z",
    });

    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTimeAsync })
      .click(screen.getByRole("button", { name: "New code" }));

    expect(await screen.findByText("PAIR-5678")).toBeVisible();
    expect(screen.getByText("Waiting for the other browser")).toBeVisible();
  });

  it("offers another try when the code cannot be created", async () => {
    vi.mocked(api.createBrowserPairing).mockRejectedValueOnce(
      new ApiError(503, "unavailable", "unavailable"),
    );
    renderDialog();
    expect(await screen.findByRole("alert")).toHaveTextContent("The code could not be created.");

    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTimeAsync })
      .click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("PAIR-1234")).toBeVisible();
  });

  it("refuses a code that arrives after the session ended", async () => {
    const answer = Promise.withResolvers<typeof PAIRING>();
    vi.mocked(api.createBrowserPairing).mockReturnValue(answer.promise);
    renderDialog();
    await waitFor(() => expect(api.createBrowserPairing).toHaveBeenCalledOnce());

    await act(async () => {
      clearLogin();
      answer.resolve(PAIRING);
      await answer.promise;
    });

    expect(screen.queryByText("PAIR-1234")).toBeNull();
  });

  it("copies the address the extension asks for", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTimeAsync });
    renderDialog();
    expect(await screen.findByText(window.location.origin)).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Copy address" }));

    expect(await navigator.clipboard.readText()).toBe(window.location.origin);
  });

  it("copies the code", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTimeAsync });
    renderDialog();

    await user.click(await screen.findByRole("button", { name: "Copy code" }));

    expect(await navigator.clipboard.readText()).toBe("PAIR-1234");
  });

  it("reports a refused copy on an install without the Clipboard API", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTimeAsync });
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
    const failure = vi.spyOn(toast, "error").mockImplementation(() => {});
    const original = document.execCommand;
    document.execCommand = () => false;
    try {
      renderDialog();

      await user.click(await screen.findByRole("button", { name: "Copy code" }));

      await waitFor(() => expect(failure).toHaveBeenCalledWith("Could not copy."));
    } finally {
      document.execCommand = original;
    }
  });

  it("offers this browser instead when it can take the connection", async () => {
    const onConnectHere = vi.fn<() => void>();
    renderDialog(onConnectHere);

    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTimeAsync })
      .click(await screen.findByRole("button", { name: "Connect this browser instead" }));

    expect(onConnectHere).toHaveBeenCalledOnce();
  });
});
