/*
 * What one live frame costs `printer-detail.tsx`.
 *
 * A busy printer reports several times a second for hours, so a second commit per
 * frame, or a settings form redrawn under the operator's cursor, is felt long before
 * it is noticed in review. The counts below are exact on purpose: a frame draws each
 * live panel once, and draws the panels that do not read live data not at all.
 *
 * They are read from React's own fibers, the way React DevTools does: a subtree React left
 * alone keeps the very fibers of the commit before it. Nothing in the page is replaced, so
 * the counts are those of the page as shipped.
 */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PrinterDetailPage } from "@/components/printer-detail";
import type { PrinterFailureAlerts } from "@/lib/api/failure-alerts";
import { setEventSocketFactory } from "@/lib/events";
import { aPrinter } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { PrinterSnapshot } from "@/types";

interface Fiber {
  type: unknown;
  flags: number;
  alternate: Fiber | null;
  child: Fiber | null;
  sibling: Fiber | null;
}

type RootKey = `__reactContainer$${string}`;
type RootContainer = Element & Record<RootKey, { stateNode: { current: Fiber } }>;

const PERFORMED_WORK = 1;
const drawn = new Map<string, number>();
let commits = 0;

function countDrawn(fiber: Fiber | null) {
  for (let next = fiber; next; next = next.sibling) {
    if (next.flags & PERFORMED_WORK && next.type instanceof Function)
      drawn.set(next.type.name, (drawn.get(next.type.name) ?? 0) + 1);
    if (next.child !== next.alternate?.child) countDrawn(next.child);
  }
}

function isRootKey(name: string): name is RootKey {
  return name.startsWith("__reactContainer$");
}

function countCommit(container: Element | null) {
  commits += 1;
  if (!container) return;
  const key = Object.keys(container).find(isRootKey);
  if (!key) throw new Error("React no longer exposes the root it rendered into");
  // SAFETY: react-dom writes this key, and only this key, on the container it rendered into.
  countDrawn((container as RootContainer)[key].stateNode.current.child);
}

class FakeSocket {
  static latest: FakeSocket | null = null;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor() {
    FakeSocket.latest = this;
  }
  close() {}
}

const LIVE_PANELS = ["HeaterChart", "PrinterControls", "PrinterBedSurface"];

function frame(type: "snapshot" | "update", data: PrinterSnapshot) {
  act(() => FakeSocket.latest?.onmessage?.({ data: JSON.stringify({ type, data }) }));
}

async function openPrinting(tab?: string) {
  const printer = aPrinter({ id: 4, name: "Voron" });
  let container: Element | null = null;
  const app = renderApp(
    <Profiler id="printer" onRender={() => countCommit(container)}>
      <PrinterDetailPage printerId={4} initialPrinter={printer} />
    </Profiler>,
    {
      routes: {
        "GET /api/v1/printers/4": json(printer),
        "GET /api/v1/printers/4/cameras": json({ detail: "camera_permission_denied" }, 403),
        "GET /api/v1/printers/4/failure-alerts": json({
          enabled: false,
          sensitivity: "normal",
          status: "off",
          checked_at: null,
          alert: null,
        } satisfies PrinterFailureAlerts),
        "GET /api/v1/printers/4/jobs": json([]),
        "GET /api/v1/printers/4/files": json([]),
        "GET /api/v1/printers/4/console": json([]),
        "GET /api/v1/printers/4/macros": json([]),
        "GET /api/v1/printers/4/heater-history": json({
          sample_interval_ms: 1000,
          extruder: [],
          heater_bed: [],
        }),
        "GET /api/v1/printers/4/bed-mesh": json({ state: "unconfigured" }),
        "GET /api/v1/printers/4/bed-mesh/measurement": json({ supported: false }),
        "GET /api/v1/printers/4/material-state": json({ slots: [], tools: [] }),
        "GET /api/v1/printer-profiles": json([]),
        "POST /api/v1/printers/4/ws-ticket": json({ ticket: "t", expires_in: 60 }),
      },
    },
  );
  container = app.container;
  if (tab) await userEvent.click(await screen.findByRole("tab", { name: tab }));
  await waitFor(() => expect(FakeSocket.latest?.onmessage).not.toBeNull());
  frame("snapshot", {
    webhooks: { state: "ready" },
    print_stats: { state: "printing", filename: "bracket.gcode", print_duration: 60 },
    extruder: { temperature: 200, target: 210 },
    heater_bed: { temperature: 60, target: 60 },
  });
  await waitFor(() => expect(app.client.isFetching()).toBe(0));
  commits = 0;
  drawn.clear();
}

beforeEach(() => {
  window.localStorage.clear();
  FakeSocket.latest = null;
  vi.stubGlobal("WebSocket", FakeSocket);
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("PrinterDetailPage live frames", () => {
  it("draws each live panel once for a temperature frame", async () => {
    await openPrinting();
    frame("update", { extruder: { temperature: 201 } });
    expect(LIVE_PANELS.map((name) => [name, drawn.get(name)])).toEqual(
      LIVE_PANELS.map((name) => [name, 1]),
    );
  });

  it("commits once for a temperature frame", async () => {
    await openPrinting();
    frame("update", { extruder: { temperature: 201 } });
    expect(commits).toBe(1);
  });

  it("leaves the open settings form undrawn by a frame", async () => {
    await openPrinting("Settings");
    frame("update", { extruder: { temperature: 201 } });
    expect(drawn.get("TabBar")).toBe(1);
    expect(drawn.has("PrinterSettings")).toBe(false);
  });

  it("leaves the open job history undrawn by a frame", async () => {
    await openPrinting("Jobs");
    frame("update", { extruder: { temperature: 201 } });
    expect(drawn.get("TabBar")).toBe(1);
    expect(drawn.has("PrinterJobHistory")).toBe(false);
  });
});
