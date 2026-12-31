/*
 * Camera sources are configured per printer. The source URL and credentials
 * are write-only: an edit starts blank and keeps the saved values unless the
 * operator types new ones. Removing a camera is destructive and confirmed.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CameraSettings } from "../settings";
import type { CameraCatalog, PrinterCamera } from "@/lib/api/printer-cameras";
import { json, renderApp } from "@/test-support/render";

const bed: PrinterCamera = {
  id: "bed",
  name: "Bed",
  kind: "http_snapshot",
  enabled: true,
  is_primary: true,
  has_credential: true,
  can_live: false,
  transcode: "none",
  hardware: "none",
  updated_at: "2026-12-10T00:00:00Z",
};

function catalog(override: Partial<CameraCatalog> = {}): CameraCatalog {
  return {
    printer_name: "Workshop",
    role: "manage",
    can_configure_source: true,
    gateway_configured: false,
    chamber_available: false,
    sources_enabled: true,
    photo_on_finish: true,
    cameras: [bed],
    ...override,
  };
}

describe("CameraSettings", () => {
  it("confirms a removal from a danger action", async () => {
    const app = renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
      routes: {
        "DELETE /api/v1/printers/3/cameras/bed": json(null, 204),
        "GET /api/v1/printers/3/cameras": json(catalog({ cameras: [] })),
      },
    });
    await userEvent.click(screen.getByRole("button", { name: "Remove" }));
    const dialog = screen.getByRole("dialog", { name: "Remove camera?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
  });

  it("asks for credentials only after an authentication method is chosen", async () => {
    renderApp(<CameraSettings printer={3} provider="moonraker" catalog={catalog()} />);
    await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
    const dialog = screen.getByRole("dialog", { name: "Add camera" });
    expect(within(dialog).getByRole("radio", { name: "HTTP snapshot" })).toBeChecked();
    expect(within(dialog).queryByRole("radio", { name: "go2rtc gateway" })).toBeNull();
    expect(within(dialog).getByLabelText("Camera URL")).toHaveAttribute("type", "text");
    expect(within(dialog).queryByLabelText("Username")).toBeNull();

    await userEvent.click(within(dialog).getByRole("radio", { name: "HTTP Digest" }));
    const password = within(dialog).getByLabelText("Password", { exact: true });
    expect(password).toHaveAttribute("type", "password");
    await userEvent.click(within(dialog).getByRole("button", { name: "Show password" }));
    expect(password).toHaveAttribute("type", "text");
  });

  it("offers gateway transcoding with hardware only once a transcode is chosen", async () => {
    renderApp(<CameraSettings printer={3} catalog={catalog({ gateway_configured: true })} />);
    await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
    const dialog = screen.getByRole("dialog", { name: "Add camera" });
    await userEvent.click(within(dialog).getByRole("radio", { name: "go2rtc gateway" }));
    expect(within(dialog).queryByRole("radio", { name: "HTTP Digest" })).toBeNull();
    expect(within(dialog).getByLabelText("Hardware acceleration")).toBeDisabled();
    await userEvent.click(within(dialog).getByRole("radio", { name: "H.264" }));
    expect(within(dialog).getByLabelText("Hardware acceleration")).toBeEnabled();
  });

  it("keeps saved credentials by default when editing", async () => {
    renderApp(<CameraSettings printer={3} catalog={catalog()} />);
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit camera" });
    expect(within(dialog).getByRole("radio", { name: "Keep saved credentials" })).toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: "Primary camera" })).toBeChecked();
  });

  describe("photo when a print ends", () => {
    it("is turned off for this printer", async () => {
      const app = renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: { "PUT /api/v1/printers/3/cameras/finish-photo": json(null, 204) },
      });
      const photo = screen.getByRole("switch", { name: "Photo when a print ends" });
      expect(photo).toBeChecked();

      await userEvent.click(photo);

      await waitFor(() =>
        expect(app.requestsWithMethod("PUT")).toEqual([
          expect.objectContaining({
            url: "/api/v1/printers/3/cameras/finish-photo",
            body: '{"enabled":false}',
          }),
        ]),
      );
    });

    it("is not offered without a camera", () => {
      renderApp(<CameraSettings printer={3} catalog={catalog({ cameras: [] })} />);

      expect(screen.queryByRole("switch")).not.toBeInTheDocument();
    });

    it("reports a change the server refused", async () => {
      renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: {
          "PUT /api/v1/printers/3/cameras/finish-photo": json(
            { detail: "camera_permission_denied" },
            403,
          ),
        },
      });

      await userEvent.click(screen.getByRole("switch", { name: "Photo when a print ends" }));

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.getByRole("switch", { name: "Photo when a print ends" })).toBeChecked();
    });
  });

  describe("listing", () => {
    it("names each source with its enabled state", () => {
      renderApp(
        <CameraSettings
          printer={3}
          catalog={catalog({
            cameras: [
              { ...bed, id: "a", name: "Chamber", kind: "bambu_chamber", is_primary: false },
              {
                ...bed,
                id: "b",
                name: "Toolhead",
                kind: "moonraker_webcam",
                is_primary: false,
                enabled: false,
              },
              { ...bed, id: "c", name: "Room", kind: "gateway", is_primary: false },
              { ...bed, id: "d", name: "Door", kind: "mjpeg", is_primary: false },
            ],
          })}
        />,
      );
      expect(screen.getByText("Bambu chamber camera")).toBeInTheDocument();
      expect(screen.getByText("Moonraker webcam · Disabled")).toBeInTheDocument();
      expect(screen.getByText("go2rtc gateway")).toBeInTheDocument();
      expect(screen.getByText("MJPEG")).toBeInTheDocument();
    });

    it("explains disabled sources without offering an add", () => {
      renderApp(
        <CameraSettings printer={3} catalog={catalog({ sources_enabled: false, cameras: [] })} />,
      );
      expect(
        screen.getByText("Camera sources are disabled on this installation."),
      ).toBeInTheDocument();
      expect(screen.getByText("No cameras configured")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Add camera" })).toBeNull();
    });

    it("reports a removal the server refused", async () => {
      renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: { "DELETE /api/v1/printers/3/cameras/bed": json({ detail: "camera_busy" }, 409) },
      });
      await userEvent.click(screen.getByRole("button", { name: "Remove" }));
      const dialog = screen.getByRole("dialog", { name: "Remove camera?" });
      await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
      expect(await screen.findByRole("alert")).toBeInTheDocument();
      expect(screen.queryByRole("dialog", { name: "Remove camera?" })).toBeNull();
    });
  });

  describe("adding", () => {
    afterEach(() => vi.unstubAllGlobals());

    it("saves a snapshot camera with HTTP Basic credentials", async () => {
      const app = renderApp(<CameraSettings printer={3} catalog={catalog({ cameras: [] })} />, {
        routes: {
          "POST /api/v1/printers/3/cameras": json(bed, 201),
          "GET /api/v1/printers/3/cameras": json(catalog()),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
      const dialog = screen.getByRole("dialog", { name: "Add camera" });
      await userEvent.type(within(dialog).getByLabelText("Camera name"), " Bed ");
      await userEvent.type(within(dialog).getByLabelText("Camera URL"), " http://cam.local/snap ");
      await userEvent.click(within(dialog).getByRole("radio", { name: "HTTP Basic" }));
      await userEvent.type(within(dialog).getByLabelText("Username"), "viewer");
      await userEvent.type(within(dialog).getByLabelText("Password", { exact: true }), "secret");
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        kind: "http_snapshot",
        url: "http://cam.local/snap",
        credential: { mode: "basic", username: "viewer", password: "secret" },
        name: "Bed",
        enabled: true,
        is_primary: true,
      });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });

    it("picks an advertised Moonraker webcam", async () => {
      const app = renderApp(
        <CameraSettings printer={3} provider="moonraker" catalog={catalog()} />,
        {
          routes: {
            "GET /api/v1/printers/3/cameras/advertised": json([
              { id: "cam-1", name: "Nozzle cam" },
            ]),
            "POST /api/v1/printers/3/cameras": json(bed, 201),
            "GET /api/v1/printers/3/cameras": json(catalog()),
          },
        },
      );
      await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
      const dialog = screen.getByRole("dialog", { name: "Add camera" });
      await userEvent.click(within(dialog).getByRole("radio", { name: "Moonraker webcam" }));
      expect(within(dialog).queryByLabelText("Camera URL")).toBeNull();
      const select = within(dialog).getByLabelText("Advertised webcam");
      await within(dialog).findByRole("option", { name: "Nozzle cam" });
      await userEvent.selectOptions(select, "cam-1");
      await userEvent.type(within(dialog).getByLabelText("Camera name"), "Nozzle");
      await userEvent.click(within(dialog).getByRole("checkbox", { name: "Enabled" }));
      expect(within(dialog).getByRole("checkbox", { name: "Primary camera" })).toBeDisabled();
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
        kind: "moonraker_webcam",
        webcam_id: "cam-1",
        credential: null,
        enabled: false,
        is_primary: false,
      });
    });

    it("does not offer the chamber camera on a model that has none", async () => {
      renderApp(<CameraSettings printer={3} provider="bambu_lan" catalog={catalog()} />);
      await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
      const dialog = screen.getByRole("dialog", { name: "Add camera" });
      expect(within(dialog).queryByRole("radio", { name: "Bambu chamber camera" })).toBeNull();
    });

    it("explains the busy Bambu chamber without asking for a URL", async () => {
      renderApp(
        <CameraSettings
          printer={3}
          provider="bambu_lan"
          catalog={catalog({ chamber_available: true })}
        />,
      );
      await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
      const dialog = screen.getByRole("dialog", { name: "Add camera" });
      await userEvent.click(within(dialog).getByRole("radio", { name: "Bambu chamber camera" }));
      expect(
        within(dialog).getByText("Close Bambu Studio live view if the chamber camera is busy."),
      ).toBeInTheDocument();
      expect(within(dialog).queryByLabelText("Camera URL")).toBeNull();
      expect(within(dialog).queryByRole("radio", { name: "HTTP Basic" })).toBeNull();
      expect(within(dialog).getByRole("button", { name: "Test camera" })).toBeEnabled();
    });

    it("reports a draft test the camera failed", async () => {
      const app = renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: {
          "POST /api/v1/printers/3/cameras/test": json({ detail: "camera_unreachable" }, 502),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
      const dialog = screen.getByRole("dialog", { name: "Add camera" });
      const test = within(dialog).getByRole("button", { name: "Test camera" });
      expect(test).toBeDisabled();
      await userEvent.type(within(dialog).getByLabelText("Camera URL"), "http://cam.local/snap");
      await userEvent.click(test);

      expect(await within(dialog).findByRole("alert")).toBeInTheDocument();
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        kind: "http_snapshot",
        url: "http://cam.local/snap",
        credential: null,
      });
    });

    it.each([
      ["camera_untrusted", 502, /certificate could not be verified/],
      ["camera_refused", 502, /refused the connection/],
      ["camera_timeout", 502, /did not answer in time/],
      ["camera_unreachable", 502, /could not reach the camera/],
      ["camera_closed", 502, /closed the connection/],
      ["camera_busy", 503, /busy with another request/],
      ["camera_unavailable", 502, /No image arrived/],
      ["camera_bad_response", 502, /No image arrived/],
    ] as const)("explains %s", async (detail, status, message) => {
      renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: { "POST /api/v1/printers/3/cameras/bed/test": json({ detail }, status) },
      });
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = within(screen.getByRole("dialog", { name: "Edit camera" }));
      await userEvent.click(dialog.getByRole("button", { name: "Test saved camera" }));

      expect(await dialog.findByRole("alert")).toHaveTextContent(message);
    });

    it("leaves a failure of the server itself to the general message", async () => {
      renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: {
          "POST /api/v1/printers/3/cameras/bed/test": json({ detail: "internal_error" }, 500),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = within(screen.getByRole("dialog", { name: "Edit camera" }));
      await userEvent.click(dialog.getByRole("button", { name: "Test saved camera" }));

      expect(await dialog.findByRole("alert")).not.toHaveTextContent(/camera/i);
    });

    it("shows the frame a draft test captured", async () => {
      vi.stubGlobal(
        "URL",
        Object.assign(URL, { createObjectURL: () => "blob:frame", revokeObjectURL: () => {} }),
      );
      renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: {
          "POST /api/v1/printers/3/cameras/test": new Response(new Blob(["jpeg"]), {
            headers: { "X-Captured-At": "2026-12-10T00:00:00Z", "content-type": "image/jpeg" },
          }),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: "Add camera" }));
      const dialog = screen.getByRole("dialog", { name: "Add camera" });
      await userEvent.type(within(dialog).getByLabelText("Camera URL"), "http://cam.local/snap");
      await userEvent.click(within(dialog).getByRole("button", { name: "Test camera" }));

      expect(await within(dialog).findByRole("img")).toBeInTheDocument();
    });
  });

  describe("editing", () => {
    it("replaces the URL without its saved credentials", async () => {
      const app = renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: {
          "PATCH /api/v1/printers/3/cameras/bed": json(bed),
          "GET /api/v1/printers/3/cameras": json(catalog()),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = screen.getByRole("dialog", { name: "Edit camera" });
      await userEvent.type(within(dialog).getByLabelText("Camera URL"), "http://cam.local/new");
      await userEvent.click(within(dialog).getByRole("radio", { name: "None" }));
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
        name: "Bed",
        enabled: true,
        is_primary: true,
        url: "http://cam.local/new",
        credential: null,
      });
    });

    it("changes only the gateway transcoding", async () => {
      const gateway: PrinterCamera = {
        ...bed,
        id: "room",
        name: "Room",
        kind: "gateway",
        has_credential: false,
        transcode: "h264",
        hardware: "vaapi",
      };
      const app = renderApp(
        <CameraSettings
          printer={3}
          catalog={catalog({ gateway_configured: true, cameras: [gateway] })}
        />,
        {
          routes: {
            "PATCH /api/v1/printers/3/cameras/room": json(gateway),
            "GET /api/v1/printers/3/cameras": json(catalog()),
          },
        },
      );
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = screen.getByRole("dialog", { name: "Edit camera" });
      await userEvent.selectOptions(within(dialog).getByLabelText("Hardware acceleration"), "cuda");
      await userEvent.click(within(dialog).getByRole("radio", { name: "MJPEG" }));
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
        name: "Room",
        enabled: true,
        is_primary: true,
        transcode: "mjpeg",
        hardware: "cuda",
      });
    });

    it("reports a saved camera that failed its test", async () => {
      const app = renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: {
          "POST /api/v1/printers/3/cameras/bed/test": json({ detail: "camera_unreachable" }, 502),
        },
      });
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = screen.getByRole("dialog", { name: "Edit camera" });
      await userEvent.click(within(dialog).getByRole("button", { name: "Test saved camera" }));

      expect(await within(dialog).findByRole("alert")).toBeInTheDocument();
      expect(app.requestsWithMethod("POST")[0].url).toContain("/cameras/bed/test");
    });

    it("reports a save the server refused", async () => {
      renderApp(<CameraSettings printer={3} catalog={catalog()} />, {
        routes: { "PATCH /api/v1/printers/3/cameras/bed": json({ detail: "edit_conflict" }, 409) },
      });
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = screen.getByRole("dialog", { name: "Edit camera" });
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      expect(await within(dialog).findByRole("alert")).toBeInTheDocument();
    });

    it("keeps the source read-only for a manager without source rights", async () => {
      renderApp(<CameraSettings printer={3} catalog={catalog({ can_configure_source: false })} />);
      await userEvent.click(screen.getByRole("button", { name: "Edit" }));
      const dialog = screen.getByRole("dialog", { name: "Edit camera" });
      expect(within(dialog).queryByLabelText("Camera URL")).toBeNull();
      expect(within(dialog).queryByRole("radio", { name: "Keep saved credentials" })).toBeNull();
    });
  });
});
