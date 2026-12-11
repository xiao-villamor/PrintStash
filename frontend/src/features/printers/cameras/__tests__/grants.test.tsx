/*
 * Camera access is a per-user grant on a printer, separate from the printer
 * role. It sits under the printer-role form, which saves explicitly, so the
 * camera grant saves explicitly too: picking a choice is a draft until Save.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CameraGrantField } from "../grants";
import { json, renderApp } from "@/test-support/render";

const GRANTS = "GET /api/v1/printers/3/camera-permissions";

describe("CameraGrantField", () => {
  it("keeps a new choice as a draft until it is saved", async () => {
    const app = renderApp(<CameraGrantField printer={3} user={9} />, {
      routes: {
        [GRANTS]: json([{ user_id: 9, role: "view" }]),
        "PUT /api/v1/printers/3/camera-permissions/9": json(null, 204),
      },
    });
    expect(await screen.findByRole("radio", { name: "View cameras" })).toBeChecked();
    const save = screen.getByRole("button", { name: "Save camera access" });
    expect(save).toBeDisabled();

    await userEvent.click(screen.getByRole("radio", { name: "Manage cameras" }));
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    await userEvent.click(save);

    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({ role: "manage" });
  });

  it("removes the grant when camera access is taken away", async () => {
    const app = renderApp(<CameraGrantField printer={3} user={9} />, {
      routes: {
        [GRANTS]: json([{ user_id: 9, role: "manage" }]),
        "DELETE /api/v1/printers/3/camera-permissions/9": json(null, 204),
      },
    });
    await userEvent.click(await screen.findByRole("radio", { name: "No camera access" }));
    await userEvent.click(screen.getByRole("button", { name: "Save camera access" }));
    await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
  });

  it("offers a retry when the grants cannot be read", async () => {
    renderApp(<CameraGrantField printer={3} user={9} />, {
      routes: { [GRANTS]: json({ detail: "Gateway timeout" }, 504) },
    });
    expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
    expect(screen.queryByRole("radio")).toBeNull();
  });
});
