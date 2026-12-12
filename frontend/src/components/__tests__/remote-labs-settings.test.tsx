/** A lab invitation is a transient secret. Approval always names the reviewed device. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { RemoteLabsSettings } from "@/components/remote-labs-settings";
import { json, renderApp } from "@/test-support/render";
import type { RemoteLab } from "@/lib/api/connect";

const lab: RemoteLab = { id: "Studio", state: "unpaired", fingerprint: null, printers: [] };
const endpoint = "GET /api/v1/connect/sites";

describe("Remote labs", () => {
  it("explains how to enable a disabled gateway", async () => {
    renderApp(<RemoteLabsSettings userId={1} />, {
      routes: { [endpoint]: json({ enabled: false, sites: [] }) },
    });
    expect(await screen.findByText(/VAULT_CONNECT_DIR/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Create invitation" })).toBeNull();
  });

  it("keeps the one-time invitation out of shared caches", async () => {
    const user = userEvent.setup();
    const secret = "single-use-fixture";
    const { client } = renderApp(<RemoteLabsSettings userId={1} />, {
      routes: {
        [endpoint]: json({ enabled: true, sites: [lab] }),
        "POST /api/v1/connect/sites/Studio/invite": json({ invitation: secret }),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Create invitation" }));
    expect(await screen.findByRole("textbox", { name: "One-time invitation" })).toHaveValue(secret);
    const cached = client
      .getQueryCache()
      .getAll()
      .map((query) => query.state.data);
    const issued = client
      .getMutationCache()
      .getAll()
      .map((mutation) => mutation.state.data);
    expect(JSON.stringify([...cached, ...issued])).not.toContain(secret);
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByDisplayValue(secret)).toBeNull();
  });

  it("retains a replacement invitation when a revoked lab becomes unpaired", async () => {
    const user = userEvent.setup();
    let site: RemoteLab = { ...lab, state: "revoked", fingerprint: "a".repeat(64) };
    const { requestsWithMethod } = renderApp(<RemoteLabsSettings userId={1} />, {
      routes: {
        [endpoint]: () => json({ enabled: true, sites: [site] }),
        "POST /api/v1/connect/sites/Studio/invite": () => {
          site = lab;
          return json({ invitation: "replacement-secret" });
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Create invitation" }));
    await waitFor(() => expect(requestsWithMethod("GET").length).toBeGreaterThan(1));
    expect(await screen.findByText("Not paired")).toBeVisible();
    expect(screen.getByRole("textbox", { name: "One-time invitation" })).toHaveValue(
      "replacement-secret",
    );
  });

  it("dismisses a stale approval when the fingerprint changes", async () => {
    const user = userEvent.setup();
    let fingerprint = "a".repeat(64);
    const { client, requestsWithMethod } = renderApp(<RemoteLabsSettings userId={1} />, {
      routes: {
        [endpoint]: () =>
          json({ enabled: true, sites: [{ ...lab, state: "pending", fingerprint }] }),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Verify fingerprint" }));
    expect(await screen.findByText(fingerprint)).toBeVisible();
    fingerprint = "b".repeat(64);
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(requestsWithMethod("POST")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Verify fingerprint" }));
    expect(await screen.findByText(fingerprint)).toBeVisible();
  });

  it("blocks enrollment on a failed gateway read", async () => {
    const user = userEvent.setup();
    let connected = false;
    renderApp(<RemoteLabsSettings userId={1} />, {
      routes: {
        [endpoint]: () =>
          connected
            ? json({ enabled: true, sites: [lab] })
            : json({ detail: "connect_offline" }, 503),
      },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("The lab is offline");
    expect(screen.queryByRole("button", { name: "Create invitation" })).toBeNull();
    connected = true;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("button", { name: "Create invitation" })).toBeEnabled();
  });

  it("sends the advertised generation when adding a printer", async () => {
    const user = userEvent.setup();
    const fingerprint = "b".repeat(64);
    const generation = "c".repeat(64);
    const printer = {
      id: "klipper",
      name: "Voron",
      provider: "moonraker",
      upload: false,
      start: false,
      generation,
      printer_id: null,
    };
    const { requestsWithMethod } = renderApp(<RemoteLabsSettings userId={1} />, {
      routes: {
        [endpoint]: json({
          enabled: true,
          sites: [{ ...lab, state: "online", fingerprint, printers: [printer] }],
        }),
        "POST /api/v1/connect/sites/Studio/bind": json({ detail: "connect_binding_changed" }, 409),
      },
    });
    expect(await screen.findByText(/Monitor only/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Add printer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("authorization changed");
    expect(JSON.parse(requestsWithMethod("POST")[0].body)).toEqual({
      fingerprint,
      generation,
      printer: "klipper",
    });
  });
});
