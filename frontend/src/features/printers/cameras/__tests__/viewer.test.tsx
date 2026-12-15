/*
 * The viewer tells a camera that stopped answering apart from a grant that
 * was taken away: the first keeps retrying, the second never will.
 */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CameraViewer } from "../viewer";
import type { PrinterCamera } from "@/lib/api/printer-cameras";
import { json, renderApp } from "@/test-support/render";

function camera(override: Partial<PrinterCamera> = {}): PrinterCamera {
  return {
    id: "bed",
    name: "Bed",
    kind: "http_snapshot",
    enabled: true,
    is_primary: true,
    has_credential: false,
    can_live: false,
    transcode: "none",
    hardware: "none",
    updated_at: "2026-12-10T00:00:00Z",
    ...override,
  };
}

const SNAPSHOT = "GET /api/v1/printers/3/cameras/bed/snapshot";

describe("CameraViewer", () => {
  it("says when the operator no longer has access to the camera", async () => {
    renderApp(<CameraViewer printer={3} cameras={[camera()]} />, {
      routes: { [SNAPSHOT]: json({ detail: "Forbidden" }, 403) },
    });
    expect(await screen.findByText("You no longer have access to this camera.")).toBeVisible();
  });

  it("says a camera that stops answering is being retried", async () => {
    renderApp(<CameraViewer printer={3} cameras={[camera()]} />, {
      routes: { [SNAPSHOT]: json({ detail: "Camera offline" }, 502) },
    });
    expect(
      await screen.findByText("The camera isn’t responding. Retrying every few seconds."),
    ).toBeVisible();
  });

  it("offers live playback as tabs only for a camera that can stream", () => {
    const { unmount } = renderApp(<CameraViewer printer={3} cameras={[camera()]} />, {
      routes: { [SNAPSHOT]: () => new Promise<never>(() => {}) },
    });
    expect(screen.queryByRole("tab", { name: "Live" })).toBeNull();
    unmount();
    renderApp(<CameraViewer printer={3} cameras={[camera({ can_live: true })]} />, {
      routes: { [SNAPSHOT]: () => new Promise<never>(() => {}) },
    });
    expect(screen.getByRole("tab", { name: "Snapshot" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Live" })).toBeVisible();
  });

  describe("frames", () => {
    beforeEach(() => {
      vi.stubGlobal(
        "URL",
        Object.assign(URL, { createObjectURL: () => "blob:frame", revokeObjectURL: () => {} }),
      );
    });
    afterEach(() => vi.unstubAllGlobals());

    function frame(capturedAt: string) {
      return new Response(new Blob(["jpeg"]), {
        headers: { "X-Captured-At": capturedAt, "content-type": "image/jpeg" },
      });
    }

    it("says when no camera is enabled", () => {
      renderApp(<CameraViewer printer={3} cameras={[camera({ enabled: false })]} />);
      expect(screen.getByText("No enabled cameras")).toBeVisible();
    });

    it("captions a fresh snapshot with its capture time", async () => {
      renderApp(<CameraViewer printer={3} cameras={[camera()]} />, {
        routes: { [SNAPSHOT]: frame(new Date().toISOString()) },
      });
      expect(await screen.findByRole("img", { name: "Bed camera frame" })).toBeVisible();
      expect(screen.getByText(/Captured at/)).toBeVisible();
      expect(screen.queryByText("Stale")).toBeNull();
    });

    it("marks an old snapshot stale", async () => {
      renderApp(<CameraViewer printer={3} cameras={[camera()]} />, {
        routes: { [SNAPSHOT]: frame("2026-01-01T00:00:00Z") },
      });
      expect(await screen.findByText("Stale")).toBeVisible();
      expect(screen.getByRole("img")).toHaveAttribute("data-outdated", "true");
    });

    it("opens the primary camera and switches on request", async () => {
      const app = renderApp(
        <CameraViewer
          printer={3}
          cameras={[camera({ id: "door", name: "Door", is_primary: false }), camera()]}
        />,
        {
          routes: {
            [SNAPSHOT]: () => new Promise<never>(() => {}),
            "GET /api/v1/printers/3/cameras/door/snapshot": () => new Promise<never>(() => {}),
          },
        },
      );
      const select = screen.getByRole("combobox");
      expect(select).toHaveValue("bed");
      await userEvent.selectOptions(select, "door");
      expect(select).toHaveValue("door");
      expect(app.requests().some(({ url }) => url.includes("/cameras/door/snapshot"))).toBe(true);
    });

    it("waits while the page is hidden", () => {
      const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
      const app = renderApp(<CameraViewer printer={3} cameras={[camera()]} />);
      expect(screen.getByText("Waiting for camera…")).toBeVisible();
      expect(app.requests()).toEqual([]);
      hidden.mockRestore();
    });

    const LIVE = "GET /api/v1/printers/3/cameras/bed/live";

    it("keeps the last live frame when the stream ends early", async () => {
      const part = `--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\nX-Captured-At: ${new Date().toISOString()}\r\n\r\njpeg`;
      renderApp(<CameraViewer printer={3} cameras={[camera({ can_live: true })]} />, {
        routes: {
          [SNAPSHOT]: () => new Promise<never>(() => {}),
          [LIVE]: () => new Response(part),
        },
      });
      await userEvent.click(screen.getByRole("tab", { name: "Live" }));
      expect(await screen.findByText("Camera unavailable")).toBeVisible();
      expect(screen.getByRole("img")).toHaveAttribute("data-outdated", "true");
    });

    it("stops a live stream when access is revoked", async () => {
      renderApp(<CameraViewer printer={3} cameras={[camera({ can_live: true })]} />, {
        routes: {
          [SNAPSHOT]: () => new Promise<never>(() => {}),
          [LIVE]: json({ detail: "Forbidden" }, 403),
        },
      });
      await userEvent.click(screen.getByRole("tab", { name: "Live" }));
      expect(await screen.findByText("You no longer have access to this camera.")).toBeVisible();
    });
  });
});
