/*
 * The G-code preview, reachable by keyboard and honest about failure.
 *
 * The layer control is a slider a user scrubs, so it carries a real accessible
 * name and value: without them the only way to change layers is dragging, and the
 * viewer becomes mouse-only. The travel and bed toggles expose pressed state for
 * the same reason — a toggle whose state is only a colour is a toggle a screen
 * reader reports as a plain button.
 *
 * The 401 case is the security half. A download token can expire while the viewer
 * is open, and the raw failure carries the request URL and its token. What the
 * user must see is a sentence about signing in again; what must not reach the DOM
 * is the credential.
 */

import "@testing-library/jest-dom/vitest";
import {
  renderHook,
  render,
  screen,
  waitFor,
  act,
  fireEvent,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setEventSocketFactory, type EventSocket, type EventSocketFactory } from "@/lib/events";
import { storeLogin } from "@/lib/auth-store";
import type { DerivedText, getDerivedText } from "@/lib/api/request";
import { ApiError } from "@/lib/errors";
import { parseGcode } from "@/lib/gcode";
import { ToolpathParseError, type parseGcodeInWorker } from "@/lib/gcode-worker-client";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";

import { Group } from "three";
import { GcodeViewer } from "@/components/gcode-viewer";
import { useToolpathBed, type MountBed } from "@/components/use-toolpath-bed";
import { useToolpathResources } from "@/components/gcode-resources";
import { I18nProvider } from "@/lib/i18n";

const fetchMock = vi.fn<typeof fetch>();

vi.stubGlobal("fetch", fetchMock);

function TestCanvas(_props: { children: React.ReactNode }) {
  return <div data-testid="canvas" />;
}

const TOOLPATH = "G90\nM82\nG1 Z0.2\nG1 X10 Y0 E0.1\nG1 X20 Y0 E0.2\n";
const THREE_LAYERS = "G1 Z0.2\nG1 X10 E1\nG1 Z0.4\nG1 X20 E2\nG1 Z0.6\nG1 X30 E3";

function textResponse(text: string, status = 200): Response {
  return new Response(text, { status });
}

beforeEach(() => {
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  }));
  fetchMock.mockReset();
  window.localStorage.clear();
});

describe("GcodeViewer", () => {
  it("keeps slicing previews within the single-pixel renderer budget", async () => {
    fetchMock.mockResolvedValue(textResponse(THREE_LAYERS));
    const canvas = vi.fn<typeof TestCanvas>(TestCanvas);
    render(
      <GcodeViewer
        url="/toolpath"
        maxPixelRatio={1}
        canvasRenderer={canvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await screen.findByTestId("canvas");
    expect(canvas.mock.calls[0][0]).toMatchObject({
      dpr: 1,
      gl: { antialias: false, preserveDrawingBuffer: false },
    });
  });
  it("toggles one slicer feature from its legend", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(
      textResponse(
        "M83\nG1 Z0.2\n;TYPE:External perimeter\nG1 X10 E1\n;TYPE:Internal infill\nG1 Y10 E1\n",
      ),
    );
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    const features = await screen.findByRole("region", { name: "Features" });
    const infill = within(features).getByRole("button", { name: "Sparse infill" });
    expect(
      within(features)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["Outer wall", "Sparse infill"]);

    await user.click(infill);
    expect(infill).toHaveAttribute("aria-pressed", "false");
    await user.click(within(features).getByRole("button", { name: "Show all" }));
    expect(infill).toHaveAttribute("aria-pressed", "true");
  });

  it("offers no feature legend for G-code without slicer markers", async () => {
    fetchMock.mockResolvedValue(textResponse(THREE_LAYERS));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await screen.findByRole("slider", { name: "Current layer" });
    expect(screen.queryByRole("region", { name: "Features" })).toBeNull();
  });

  it("jumps directly to a printable layer", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(THREE_LAYERS));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    const entry = await screen.findByRole("spinbutton", { name: "Layer number" });

    await user.clear(entry);
    await user.type(entry, "2{Enter}");

    expect(entry).toHaveValue(2);
    expect(screen.getByRole("slider", { name: "Current layer" })).toHaveAttribute(
      "aria-valuetext",
      "Layer 2 / 3",
    );
    expect(screen.getByText("0.4 mm")).toBeVisible();
  });

  it.each(["0", "4", "1.5", ""])("rejects out-of-range layer entries (%s)", async (value) => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(THREE_LAYERS));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    const entry = await screen.findByRole("spinbutton", { name: "Layer number" });

    entry.focus();
    fireEvent.change(entry, { target: { value } });
    await user.click(screen.getByRole("heading", { name: "Layers" }));

    expect(entry).toHaveValue(3);
    expect(screen.getByRole("slider", { name: "Current layer" })).toHaveValue("2");
  });

  it("discards an unfinished layer entry on Escape", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(THREE_LAYERS));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    const entry = await screen.findByRole("spinbutton", { name: "Layer number" });

    await user.clear(entry);
    await user.type(entry, "1{Escape}");

    expect(entry).toHaveValue(3);
    expect(screen.getByRole("slider", { name: "Current layer" })).toHaveValue("2");
  });

  it("labels the scope of the displayed toolpath bounds", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await user.click(await screen.findByRole("tab", { name: "View" }));
    expect(
      screen.getByText("Extrusion bounds (includes any purge; excludes travel)"),
    ).toBeVisible();
  });

  it("identifies the grid as illustrative when the printer bed is unknown", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await user.click(await screen.findByRole("tab", { name: "View" }));
    expect(screen.getByText("Printer bed size unknown; grid is illustrative")).toBeVisible();
  });

  it("identifies the placement of a recognized bed as illustrative", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        url="/toolpath"
        printerBedMm={{ x: 256, y: 256 }}
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await user.click(await screen.findByRole("tab", { name: "View" }));
    expect(screen.getByRole("button", { name: "Bed 256×256" })).toBeVisible();
    expect(screen.getByText("Bed position is illustrative")).toBeVisible();
  });

  it("uses the supplied machine origin for the lightweight build plate", async () => {
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    function MeasureCanvas({ dpr }: { dpr: number }) {
      return <output aria-label="Canvas pixel ratio">{dpr}</output>;
    }
    render(
      <GcodeViewer
        url="/toolpath"
        printerBedMm={{ x: 256, y: 256, frontLeft: { x: 0, y: -2 } }}
        canvasRenderer={MeasureCanvas}
        maxPixelRatio={1}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    expect(await screen.findByLabelText("Canvas pixel ratio")).toHaveTextContent("1");
    fireEvent.click(screen.getByRole("tab", { name: "View" }));
    const bed = screen.getByRole("button", { name: "Bed 256×256" });
    expect(bed).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByText("Bed position is illustrative")).not.toBeInTheDocument();
    fireEvent.click(bed);
    expect(bed).toHaveAttribute("aria-pressed", "false");
  });

  it("explains which moves the travel control shows", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await user.click(await screen.findByRole("tab", { name: "View" }));
    expect(
      within(screen.getByRole("button", { name: "Travel" })).getByText("Non-printing moves"),
    ).toBeVisible();
  });

  it("leaves shared controls to the parent toolbar", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        url="/toolpath"
        sharedControls
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await user.click(await screen.findByRole("tab", { name: "View" }));
    expect(screen.queryByRole("combobox", { name: "Camera view" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Dimensions" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Travel" })).toBeVisible();
  });

  it("toggles dimensions in the side panel", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        url="/toolpath"
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    await user.click(await screen.findByRole("tab", { name: "View" }));
    const toggle = screen.getByRole("button", { name: "Dimensions" });
    const bounds = screen.getByRole("region", { name: "Toolpath bounds" });
    expect(within(bounds).getByText("X")).toBeVisible();
    expect(within(bounds).getByText("20")).toBeVisible();
    expect(within(bounds).getByText("mm")).toBeVisible();

    await user.click(toggle);

    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("region", { name: "Toolpath bounds" })).not.toBeInTheDocument();
  });
  it("keeps a public Gcode viewer outside private events", async () => {
    storeLogin("", { id: 1, username: "owner", email: null, is_superuser: true });
    const factory = vi.fn<EventSocketFactory>(async () => ({
      onopen: null,
      onclose: null,
      onmessage: null,
      send() {},
      close() {},
    }));
    setEventSocketFactory(factory);
    const fetcher = vi
      .fn<typeof getDerivedText>()
      .mockResolvedValue({ ready: true, text: TOOLPATH });
    render(
      <GcodeViewer
        url="/public/toolpath"
        toolpathFetcher={fetcher}
        privateEventsEnabled={false}
        canvasRenderer={TestCanvas}
        toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
      />,
    );
    expect(await screen.findByRole("slider", { name: "Current layer" })).toBeInTheDocument();
    expect(factory).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("hides a toolpath when its fetcher changes", async () => {
    const first = vi.fn<typeof getDerivedText>().mockResolvedValue({ ready: true, text: TOOLPATH });
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof getDerivedText>>>();
    const second = vi.fn<typeof getDerivedText>().mockReturnValue(pending.promise);
    const parser = async (text: string) => parseGcode(text, TEST_HEIGHT_RAMP);
    const { rerender, unmount } = render(
      <GcodeViewer
        url="/public/toolpath"
        toolpathFetcher={first}
        privateEventsEnabled={false}
        canvasRenderer={TestCanvas}
        toolpathParser={parser}
      />,
    );
    expect(await screen.findByRole("slider", { name: "Current layer" })).toBeInTheDocument();
    rerender(
      <GcodeViewer
        url="/public/toolpath"
        toolpathFetcher={second}
        privateEventsEnabled={false}
        canvasRenderer={TestCanvas}
        toolpathParser={parser}
      />,
    );
    expect(screen.queryByRole("slider", { name: "Current layer" })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    unmount();
    expect(second.mock.calls[0]![1]?.aborted).toBe(true);
    await act(async () => pending.resolve({ ready: false, state: "running" }));
  });

  it("exposes toolpath control states to assistive technology", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));

    render(
      <I18nProvider>
        <GcodeViewer
          url="/api/v1/files/7/toolpath-preview"
          printerBedMm={{ x: 220, y: 220 }}
          canvasRenderer={TestCanvas}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );

    const slider = await screen.findByRole("slider", { name: "Current layer" });
    expect(slider).toHaveAttribute("max", "0");
    expect(slider).toHaveAttribute("aria-valuetext", "Layer 1 / 1");

    await user.click(screen.getByRole("tab", { name: "View" }));
    const travel = screen.getByRole("button", { name: "Travel" });
    const bed = screen.getByRole("button", { name: "Bed 220×220" });
    expect(travel).toHaveAttribute("aria-pressed", "false");
    expect(bed).toHaveAttribute("aria-pressed", "true");

    await user.click(travel);
    await user.click(bed);

    expect(screen.getByRole("button", { name: "Travel" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Bed 220×220" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("preserves a compact camera choice across layer changes", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));

    render(
      <I18nProvider>
        <GcodeViewer
          url="/api/v1/files/7/toolpath-preview"
          canvasRenderer={TestCanvas}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );

    await user.click(await screen.findByRole("tab", { name: "View" }));
    const view = screen.getByRole("combobox", { name: "Camera view" });
    expect(view).toHaveValue("isometric");
    expect(Array.from(view.querySelectorAll("option")).map((option) => option.textContent)).toEqual(
      ["Isometric", "Front", "Top"],
    );

    await user.selectOptions(view, "top");
    await user.click(screen.getByRole("tab", { name: "Layers" }));
    fireEvent.change(screen.getByRole("slider", { name: "Current layer" }), {
      target: { value: "0" },
    });

    await user.click(screen.getByRole("tab", { name: "View" }));
    expect(screen.getByRole("combobox", { name: "Camera view" })).toHaveValue("top");
    await user.click(screen.getByRole("button", { name: "Fit to view" }));
    expect(screen.getByRole("combobox", { name: "Camera view" })).toHaveValue("top");
  });

  it("tells the calculated layers from the ones the slicer declares", async () => {
    fetchMock.mockResolvedValue(
      textResponse(";LAYER_COUNT:25\nG1 Z0.2 F600\nG1 X1 Y1 E1\nG1 Z0.4\nG1 X2 Y2 E2\n"),
    );
    render(
      <I18nProvider>
        <GcodeViewer
          url="/api/v1/files/7/toolpath-preview"
          canvasRenderer={TestCanvas}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );
    expect(await screen.findByText("Layers calculated from the toolpath: 2")).toBeVisible();
    expect(screen.getByText("Layers declared by the slicer: 25")).toBeVisible();
  });

  it("isolates the layer selected with the rail", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(
      textResponse("G1 Z0.2 F600\nG1 X1 Y1 E1\nG1 Z0.4\nG1 X2 Y2 E2\nG1 Z0.6\nG1 X3 Y3 E3\n"),
    );

    render(
      <I18nProvider>
        <GcodeViewer
          url="/api/v1/files/7/toolpath-preview"
          canvasRenderer={TestCanvas}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );

    const slider = await screen.findByRole("slider", { name: "Current layer" });
    const last = Number(slider.getAttribute("max"));
    expect(last).toBeGreaterThan(0);
    const next = screen.getByRole("button", { name: "Next layer" });
    const previous = screen.getByRole("button", { name: "Previous layer" });
    // The preview opens on the finished print: the top layer.
    expect(slider).toHaveValue(String(last));
    expect(next).toBeDisabled();

    await user.click(previous);
    expect(slider).toHaveValue(String(last - 1));
    expect(slider).toHaveAttribute("aria-valuetext", `Layer ${last} / ${last + 1}`);
    await user.click(next);
    expect(slider).toHaveValue(String(last));

    fireEvent.change(slider, { target: { value: "0" } });
    expect(screen.getByRole("button", { name: "Previous layer" })).toBeDisabled();

    const only = screen.getByRole("button", { name: "This layer" });
    expect(only).toHaveAttribute("aria-pressed", "false");
    await user.click(only);
    expect(screen.getByRole("button", { name: "This layer" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("localizes controls and presents a human error after a 401 without leaking auth data", async () => {
    localStorage.setItem("printstash.locale", "es");
    localStorage.setItem(
      "printstash.user",
      JSON.stringify({ id: 1, username: "tester", email: null, is_superuser: true }),
    );
    localStorage.setItem("printstash.token", "must-not-leak");
    fetchMock.mockResolvedValue(textResponse('{"detail":"not_authenticated"}', 401));
    const unauthorized = vi.fn<(event: Event) => void>();
    window.addEventListener("printstash:unauthorized", unauthorized);

    render(
      <I18nProvider>
        <GcodeViewer
          url="/api/v1/files/7/toolpath-preview"
          printerBedMm={{ x: 220, y: 220 }}
          canvasRenderer={TestCanvas}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );

    expect(
      await screen.findByText("No se pudo cargar la vista previa de la trayectoria."),
    ).toBeInTheDocument();
    expect(unauthorized).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/files/7/toolpath-preview",
      expect.objectContaining({ headers: {} }),
    );
    expect(JSON.stringify(fetchMock.mock.calls[0])).not.toContain("must-not-leak");
    window.removeEventListener("printstash:unauthorized", unauthorized);
  });
  it("retries a busy converter through the same preview", async () => {
    const user = userEvent.setup();
    fetchMock
      .mockResolvedValueOnce(textResponse('{"detail":"toolpath_busy"}', 429))
      .mockResolvedValueOnce(textResponse(TOOLPATH));
    render(
      <I18nProvider>
        <GcodeViewer
          url="/api/v1/files/7/toolpath"
          canvasRenderer={TestCanvas}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Other previews are being prepared");
    await user.click(screen.getByRole("button", { name: "Try preview again" }));
    expect(await screen.findByRole("slider", { name: "Current layer" })).toBeVisible();
  });
  it.each(["file_blob_missing", "file_blob_unavailable"])(
    "recovers after the toolpath source becomes readable (%s)",
    async (code) => {
      const user = userEvent.setup();
      fetchMock
        .mockResolvedValueOnce(textResponse(JSON.stringify({ detail: code }), 410))
        .mockResolvedValueOnce(textResponse(TOOLPATH));
      render(
        <I18nProvider>
          <GcodeViewer
            url="/api/v1/files/7/toolpath"
            canvasRenderer={TestCanvas}
            toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
          />
        </I18nProvider>,
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "The source file could not be read. Check that its storage is reachable.",
      );
      await user.click(screen.getByRole("button", { name: "Try preview again" }));
      expect(await screen.findByRole("slider", { name: "Current layer" })).toBeVisible();
    },
  );
  it.each([413, 504])("explains a server resource limit (%s)", async (status) => {
    fetchMock.mockResolvedValue(textResponse('{"detail":"toolpath_limit"}', status));
    render(
      <I18nProvider>
        <GcodeViewer url="/api/v1/files/7/toolpath" canvasRenderer={TestCanvas} />
      </I18nProvider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("size or time limit");
  });
  it("refuses invalid converted bytes without suggesting a successful preview", async () => {
    fetchMock.mockResolvedValue(textResponse('{"detail":"toolpath_invalid_bgcode"}', 422));
    render(
      <I18nProvider>
        <GcodeViewer url="/api/v1/files/7/toolpath" canvasRenderer={TestCanvas} />
      </I18nProvider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be validated");
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
  });
  it("waits for a binary toolpath still being derived instead of parsing the notice", async () => {
    // The server converts binary G-code in the background and answers 202 with
    // the derivative's state until it is ready; the notice is not G-code.
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ state: "running" }), {
        status: 202,
        headers: { "content-type": "application/json" },
      }),
    );
    render(
      <I18nProvider>
        <GcodeViewer url="/api/v1/files/7/toolpath" canvasRenderer={TestCanvas} />
      </I18nProvider>,
    );

    expect(await screen.findByRole("status")).toHaveTextContent("Preparing toolpath");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
  it("shows the toolpath once its derivative is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      fetchMock
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ state: "pending" }), {
            status: 202,
            headers: { "content-type": "application/json" },
          }),
        )
        .mockResolvedValueOnce(textResponse(TOOLPATH));
      render(
        <I18nProvider>
          <GcodeViewer
            url="/api/v1/files/7/toolpath"
            canvasRenderer={TestCanvas}
            toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
          />
        </I18nProvider>,
      );
      await screen.findByRole("status");

      await vi.advanceTimersByTimeAsync(3_000);

      expect(await screen.findByRole("slider", { name: "Current layer" })).toBeVisible();
      expect(fetchMock).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

function privateSocket() {
  storeLogin("", { id: 1, username: "owner", email: null, is_superuser: true });
  const socket: EventSocket = {
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  };
  setEventSocketFactory(async () => socket);
  return socket;
}

describe("disabled toolpaths", () => {
  it("resumes a disabled viewer on a policy notice or resync", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const socket = privateSocket();
    const fetcher = vi
      .fn<NonNullable<import("@/components/gcode-viewer").GcodeViewerProps["toolpathFetcher"]>>()
      .mockRejectedValue(new ApiError(409, "derivative_group_disabled", "disabled"));
    render(
      <I18nProvider>
        <GcodeViewer
          url="/toolpath"
          canvasRenderer={TestCanvas}
          toolpathFetcher={fetcher}
          toolpathParser={async (text) => parseGcode(text, TEST_HEIGHT_RAMP)}
        />
      </I18nProvider>,
    );
    try {
      expect(await screen.findByRole("status")).toHaveTextContent(
        "Toolpath preview processing is disabled.",
      );
      expect(screen.queryByRole("button", { name: "Try preview again" })).not.toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(fetcher).toHaveBeenCalledTimes(1);
      fetcher.mockResolvedValue({ ready: true, text: TOOLPATH });
      await act(async () => {
        socket.onmessage?.({ data: JSON.stringify({ type: "derivative_policy" }) });
      });
      expect(await screen.findByRole("slider", { name: "Current layer" })).toBeVisible();
      await act(async () => {
        socket.onmessage?.({ data: JSON.stringify({ type: "resync" }) });
      });
      await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("toolpath request lifetime", () => {
  const parse = async (text: string) => parseGcode(text, TEST_HEIGHT_RAMP);
  const props = { canvasRenderer: TestCanvas, toolpathParser: parse, privateEventsEnabled: false };
  const ready = { ready: true, text: THREE_LAYERS } satisfies DerivedText;

  it("does not revive the first result on returning to a pending URL", async () => {
    const pending = Promise.withResolvers<DerivedText>();
    const fetcher = vi
      .fn<typeof getDerivedText>()
      .mockResolvedValueOnce(ready)
      .mockReturnValue(pending.promise);
    const viewer = (url: string) => <GcodeViewer {...props} url={url} toolpathFetcher={fetcher} />;
    const { rerender } = render(viewer("/a"));
    await screen.findByRole("slider");
    rerender(viewer("/b"));
    rerender(viewer("/a"));
    expect(screen.queryByRole("slider")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    await act(async () => pending.resolve({ ready: true, text: TOOLPATH }));
    expect(screen.getByRole("slider")).toHaveValue("0");
  });

  it("never starts parsing a download completed after replacement", async () => {
    const first = Promise.withResolvers<DerivedText>();
    const fetcher = vi
      .fn<typeof getDerivedText>()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValue(ready);
    const parser = vi.fn<typeof parseGcodeInWorker>(parse);
    const viewer = (url: string) => (
      <GcodeViewer {...props} url={url} toolpathFetcher={fetcher} toolpathParser={parser} />
    );
    const { rerender } = render(viewer("/a"));
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    rerender(viewer("/b"));
    expect(fetcher.mock.calls[0]![1]?.aborted).toBe(true);
    await screen.findByRole("slider");
    await act(async () => first.resolve({ ready: true, text: TOOLPATH }));
    expect(parser.mock.calls.map(([text]) => text)).toEqual([THREE_LAYERS]);
    expect(screen.getByRole("slider")).toHaveValue("2");
  });

  it("cancels a running parser on replacement or unmount", async () => {
    const fetcher = vi.fn<typeof getDerivedText>().mockResolvedValue(ready);
    const parser = vi.fn<typeof parseGcodeInWorker>(() => new Promise(() => {}));
    const viewer = (url: string) => (
      <GcodeViewer {...props} url={url} toolpathFetcher={fetcher} toolpathParser={parser} />
    );
    const { rerender, unmount } = render(viewer("/a"));
    await waitFor(() => expect(parser).toHaveBeenCalledTimes(1));
    expect(parser.mock.calls[0]![1].aborted).toBe(false);
    rerender(viewer("/b"));
    expect(parser.mock.calls[0]![1].aborted).toBe(true);
    await waitFor(() => expect(parser).toHaveBeenCalledTimes(2));
    unmount();
    expect(parser.mock.calls[1]![1].aborted).toBe(true);
  });

  it("ignores a late parser result after selecting a different layer", async () => {
    const first = Promise.withResolvers<ReturnType<typeof parseGcode>>();
    const fetcher = vi.fn<typeof getDerivedText>().mockResolvedValue(ready);
    const parser = vi.fn<typeof parseGcodeInWorker>(parse).mockReturnValueOnce(first.promise);
    const viewer = (url: string) => (
      <GcodeViewer {...props} url={url} toolpathFetcher={fetcher} toolpathParser={parser} />
    );
    const { rerender } = render(viewer("/a"));
    await waitFor(() => expect(parser).toHaveBeenCalledTimes(1));
    rerender(viewer("/b"));
    fireEvent.change(await screen.findByRole("slider"), { target: { value: "1" } });
    await act(async () => first.resolve(parseGcode(TOOLPATH, TEST_HEIGHT_RAMP)));
    expect(screen.getByRole("slider")).toHaveAttribute("aria-valuetext", "Layer 2 / 3");
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(parser).toHaveBeenCalledTimes(2);
  });

  it("keeps the preparation notice until a poll succeeds", async () => {
    vi.useFakeTimers();
    try {
      const pending = Promise.withResolvers<DerivedText>();
      const fetcher = vi
        .fn<typeof getDerivedText>()
        .mockResolvedValueOnce({ ready: false, state: "running" })
        .mockReturnValue(pending.promise);
      render(<GcodeViewer {...props} url="/a" toolpathFetcher={fetcher} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2999);
      });
      expect(fetcher).toHaveBeenCalledTimes(1);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(fetcher).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("status")).toHaveTextContent("Preparing");
      await act(async () => pending.resolve(ready));
      expect(screen.getByRole("slider")).toHaveValue("2");
    } finally {
      vi.useRealTimers();
    }
  });

  it("retires the preparation timer on replacement or unmount", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = vi
        .fn<typeof getDerivedText>()
        .mockResolvedValue({ ready: false, state: "running" });
      const viewer = (url: string) => (
        <GcodeViewer {...props} url={url} toolpathFetcher={fetcher} />
      );
      const { rerender, unmount } = render(viewer("/a"));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2999);
      });
      expect(screen.getByRole("status")).toHaveTextContent("Preparing");
      expect(fetcher).toHaveBeenCalledTimes(1);
      rerender(viewer("/b"));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(fetcher).toHaveBeenCalledTimes(2);
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["resync", "derivative_policy"])("retires in-flight work on %s", async (type) => {
    const socket = privateSocket();
    const first = Promise.withResolvers<DerivedText>();
    const fetcher = vi
      .fn<typeof getDerivedText>()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValue(ready);
    const parser = vi
      .fn<typeof parseGcodeInWorker>(parse)
      .mockImplementationOnce(() => new Promise(() => {}));
    render(
      <GcodeViewer
        url="/a"
        canvasRenderer={TestCanvas}
        toolpathFetcher={fetcher}
        toolpathParser={parser}
      />,
    );
    await waitFor(() => expect(socket.onmessage).toBeTypeOf("function"));
    const notify = () => socket.onmessage?.({ data: JSON.stringify({ type }) });
    await act(async () => {
      notify();
      // The old response can arrive before React has committed the refresh.
      first.resolve(ready);
    });
    expect(fetcher.mock.calls[0]![1]?.aborted).toBe(true);
    expect(parser).toHaveBeenCalledTimes(1);
    await act(async () => {
      notify();
    });
    expect(parser.mock.calls[0]![1].aborted).toBe(true);
    expect(parser).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("slider")).toHaveValue("2");
  });

  it.each(["resync", "derivative_policy"])("cancels the preparation poll on %s", async (type) => {
    vi.useFakeTimers();
    try {
      const socket = privateSocket();
      const fetcher = vi
        .fn<typeof getDerivedText>()
        .mockResolvedValueOnce({ ready: false, state: "running" })
        .mockResolvedValue(ready);
      render(
        <GcodeViewer
          url="/a"
          canvasRenderer={TestCanvas}
          toolpathFetcher={fetcher}
          toolpathParser={parse}
        />,
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2999);
      });
      expect(screen.getByRole("status")).toHaveTextContent("Preparing");
      await act(async () => {
        socket.onmessage?.({ data: JSON.stringify({ type }) });
      });
      expect(screen.getByRole("slider")).toHaveValue("2");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(fetcher).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("treats a malformed preparation response as a failed read", async () => {
    fetchMock.mockResolvedValue(textResponse('{"state":"unknown"}', 202));
    render(<GcodeViewer {...props} url="/a" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Unable to load");
    expect(screen.queryByText("No toolpath found in file")).toBeNull();
  });

  it("reports a valid empty toolpath without offering recovery", async () => {
    fetchMock.mockResolvedValue(textResponse("; no moves"));
    render(<GcodeViewer {...props} url="/a" />);
    expect(await screen.findByText("No toolpath found in file")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "Try preview again" })).toBeNull();
  });

  it.each([
    [new ToolpathParseError("limit"), "too large"],
    [new ToolpathParseError("invalid"), "could not be validated"],
    [new Error("toolpath_worker_reply_invalid"), "Unable to load"],
  ] as const)("shows a retryable parser failure for %s", async (cause, message) => {
    fetchMock.mockResolvedValue(textResponse(TOOLPATH));
    render(
      <GcodeViewer
        {...props}
        url="/a"
        toolpathParser={async () => {
          throw cause;
        }}
      />,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByRole("button", { name: "Try preview again" })).toBeEnabled();
  });

  it("keeps keyboard focus on a single pending retry", async () => {
    const pending = Promise.withResolvers<DerivedText>();
    const fetcher = vi
      .fn<typeof getDerivedText>()
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValue(pending.promise);
    const user = userEvent.setup();
    render(<GcodeViewer {...props} url="/a" toolpathFetcher={fetcher} />);
    const retry = await screen.findByRole("button", { name: "Try preview again" });
    retry.focus();
    await user.keyboard("{Enter}{Enter}");
    expect(retry).toHaveFocus();
    expect(retry).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    expect(fetcher).toHaveBeenCalledTimes(2);
    await act(async () => pending.resolve(ready));
    expect(screen.getByRole("slider")).toHaveValue("2");
  });
});

describe("toolpath scene resources", () => {
  function surface() {
    const group = { current: new Group() };
    const invalidate = vi.fn<() => void>();
    const mount: MountBed = (scene, grid) => {
      const bed = new Group();
      bed.name = grid ? "grid" : "plain";
      scene.add(bed);
      return () => scene.remove(bed);
    };
    const hook = renderHook((grid: boolean) => useToolpathBed(group, mount, grid, invalidate), {
      initialProps: true,
    });
    return { ...hook, scene: group.current, invalidate };
  }

  it("releases the previous plate only when its grid changes or the viewer closes", () => {
    const { scene, rerender, unmount, invalidate } = surface();
    const [original] = scene.children;
    rerender(true);
    expect(scene.children[0]).toBe(original);
    expect(invalidate).toHaveBeenCalledTimes(1);
    rerender(false);
    expect(original.parent).toBeNull();
    expect(scene.children.map((item) => item.name)).toEqual(["plain"]);
    expect(invalidate).toHaveBeenCalledTimes(2);
    unmount();
    expect(scene.children).toHaveLength(0);
  });

  it("rebuilds the plate markings on a theme change", async () => {
    const { scene, invalidate, unmount } = surface();
    const [original] = scene.children;
    const classes = document.documentElement.classList;
    const dark = classes.contains("dark");
    try {
      classes.toggle("dark", !dark);
      await waitFor(() => expect(original.parent).toBeNull());
      expect(scene.children).toHaveLength(1);
      expect(invalidate).toHaveBeenCalledTimes(2);
    } finally {
      unmount();
      classes.toggle("dark", dark);
    }
  });

  it("retains travel geometry across a theme change", () => {
    const data = parseGcode(THREE_LAYERS, TEST_HEIGHT_RAMP);
    const { result, rerender } = renderHook((color) => useToolpathResources(data, null, color), {
      initialProps: "#123456",
    });
    const { geometry, material } = result.current.travelLines;
    const disposed = vi.fn<() => void>();
    material.addEventListener("dispose", disposed);
    rerender("#abcdef");
    expect(result.current.travelLines.geometry).toBe(geometry);
    expect(result.current.travelLines.material.color.getHexString()).toBe("abcdef");
    expect(disposed).toHaveBeenCalledTimes(1);
  });

  it("reuses buffers until their owning toolpath or bed changes", () => {
    const first = parseGcode(THREE_LAYERS, TEST_HEIGHT_RAMP);
    const second = parseGcode(TOOLPATH, TEST_HEIGHT_RAMP);
    const { result, rerender, unmount } = renderHook(
      ({ data, size }) => useToolpathResources(data, { x: size, y: size }, "#123456"),
      { initialProps: { data: first, size: 220 } },
    );
    function watchDisposal() {
      const { extrusions, travelLines, bed } = result.current;
      if (!bed) throw new Error("Missing printer bed");
      return [
        extrusions.lines.geometry,
        extrusions.lines.material,
        travelLines.geometry,
        bed.plane,
        bed.edges,
      ].map((resource) => {
        const disposed = vi.fn<() => void>();
        resource.addEventListener("dispose", disposed);
        return disposed;
      });
    }
    const original = result.current;
    const materialDisposed = vi.fn<() => void>();
    original.travelLines.material.addEventListener("dispose", materialDisposed);
    const disposed = watchDisposal();
    rerender({ data: first, size: 220 });
    expect(result.current.extrusions).toBe(original.extrusions);
    expect(result.current.travelLines).toBe(original.travelLines);
    expect(result.current.bed).toBe(original.bed);
    for (const release of disposed) expect(release).not.toHaveBeenCalled();
    rerender({ data: second, size: 256 });
    for (const release of disposed) expect(release).toHaveBeenCalledTimes(1);
    expect(materialDisposed).not.toHaveBeenCalled();
    const final = watchDisposal();
    unmount();
    for (const release of [...disposed, ...final, materialDisposed])
      expect(release).toHaveBeenCalledTimes(1);
  });
});
