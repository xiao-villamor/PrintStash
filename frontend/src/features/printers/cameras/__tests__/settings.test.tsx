/*
 * Camera sources are configured per printer. The source URL and credentials
 * are write-only: an edit starts blank and keeps the saved values unless the
 * operator types new ones. Removing a camera is destructive and confirmed.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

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
    sources_enabled: true,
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
});
