/*
 * Handing a file straight to the slicer the user already has installed.
 *
 * The slicer is a separate process with no session, so it cannot send a bearer
 * token — which is why this never links to the artifact directly. It asks the
 * backend for a short-lived, file-scoped URL and hands the slicer that instead.
 * Linking to the protected path would produce a 401 inside an application that
 * has no way to report one.
 *
 * Which slicers are offered depends on the file. Bambu Studio loads only 3MF
 * from a URL and errors on anything else, so listing it beside an STL is an
 * entry that fails on click — and the user has no way to know it was never
 * going to work.
 *
 * macOS Bambu Studio uses a different scheme shape entirely (#27): the file URL
 * is appended to the host rather than passed as a query parameter, and the query
 * form silently does nothing there.
 */

import "@testing-library/jest-dom/vitest";
import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SlicerOpenButton } from "@/components/slicer-open-button";
import { editableProjectTarget } from "@/lib/orca-project";
import type { FileRead } from "@/types";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";

const SLICER_URL = "/api/v1/files/20/download?token=not-a-real-token&name=cube.stl";
const ORIGINAL = { url: SLICER_URL, converted_for: null };
const CONVERTED_URL = "/api/v1/files/20/slicer/t/project-conversion/bracket%20(Bambu%20Studio).3mf";

const realLocation = window.location;

/** Replace `window.location` so the scheme handoff is observable. */
function captureNavigation() {
  const assign = vi.fn<(url: string) => void>();
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { origin: "http://vault.test", href: realLocation.href, assign },
  });
  return assign;
}

function renderButton(options: RenderAppOptions & { fileType?: string } = {}) {
  const { fileType = "stl", routes = {}, ...rest } = options;
  return renderApp(<SlicerOpenButton fileId={20} fileType={fileType} />, {
    routes: { "GET /api/v1/files/20/slicer-url": json(ORIGINAL), ...routes },
    ...rest,
  });
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  window.localStorage.clear();
});

afterEach(() => {
  // Sonner schedules a delayed removal after its exit animation, even if the
  // toaster unmounts first. Keep those callbacks inside this test's timeline.
  cleanup();
  vi.clearAllTimers();
  vi.useRealTimers();
  Object.defineProperty(window, "location", { configurable: true, value: realLocation });
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("SlicerOpenButton", () => {
  describe("which slicers it offers", () => {
    it("offers the broad slicers for a mesh", async () => {
      const user = userEvent.setup();
      renderButton();

      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      expect(screen.getByRole("menuitem", { name: "OrcaSlicer" })).toBeInTheDocument();
    });

    it("leaves Bambu Studio out for a file it cannot open", async () => {
      // It errors with "unknown format" on anything but 3MF, and the user has
      // no way to know it was never going to work.
      const user = userEvent.setup();
      renderButton({ fileType: "stl" });

      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      expect(screen.queryByRole("menuitem", { name: "Bambu Studio" })).toBeNull();
    });

    it("offers Bambu Studio for a 3MF", async () => {
      const user = userEvent.setup();
      renderButton({ fileType: "3mf" });

      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      expect(screen.getByRole("menuitem", { name: "Bambu Studio" })).toBeInTheDocument();
    });

    it("keeps a download fallback for unsupported formats", async () => {
      renderButton({ fileType: "bgcode" });
      await userEvent.setup().click(screen.getByRole("button", { name: "Open in slicer" }));
      expect(screen.getByRole("menuitem", { name: "Download original file" })).toBeInTheDocument();
      expect(screen.queryByRole("menuitem", { name: "OrcaSlicer" })).toBeNull();
    });
  });

  describe("handing the file over", () => {
    it("asks the backend for a file-scoped URL", async () => {
      // The slicer has no session, so it cannot fetch the protected path
      // itself — it would get a 401 it has no way to report.
      const user = userEvent.setup();
      captureNavigation();
      const { requests } = renderButton();
      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      await user.click(screen.getByRole("menuitem", { name: "OrcaSlicer" }));

      await waitFor(() =>
        expect(requests().some((call) => call.url.includes("/slicer-url"))).toBe(true),
      );
    });

    it("hands the slicer an absolute URL", async () => {
      // A relative path means nothing to a separate application.
      const user = userEvent.setup();
      const assign = captureNavigation();
      renderButton();
      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      await user.click(screen.getByRole("menuitem", { name: "OrcaSlicer" }));

      await waitFor(() =>
        expect(assign).toHaveBeenCalledWith(expect.stringContaining("http%3A%2F%2Fvault.test")),
      );
    });

    it("uses the scheme of the slicer that was chosen", async () => {
      const user = userEvent.setup();
      const assign = captureNavigation();
      renderButton();
      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      await user.click(screen.getByRole("menuitem", { name: "PrusaSlicer" }));

      await waitFor(() =>
        expect(assign).toHaveBeenCalledWith(expect.stringContaining("prusaslicer://open?file=")),
      );
    });

    it("says so when the URL could not be minted", async () => {
      // Nothing else reports it: the click would simply do nothing.
      const user = userEvent.setup();
      captureNavigation();
      renderButton({
        routes: { "GET /api/v1/files/20/slicer-url": json({ detail: "forbidden" }, 403) },
      });
      await user.click(screen.getByRole("button", { name: "Open in slicer" }));

      await user.click(screen.getByRole("menuitem", { name: "OrcaSlicer" }));

      expect(
        await screen.findByText(
          "Could not prepare the slicer download. You can still download this Artifact.",
        ),
      ).toBeInTheDocument();
    });
  });
});

describe("SlicerOpenButton project conversion", () => {
  // An OrcaSlicer project opened in Bambu Studio (or the reverse) is converted
  // on the server first, and the slicer receives the converted project.
  it("names the slicer so the server can convert a foreign project", async () => {
    const user = userEvent.setup();
    captureNavigation();
    const { requests } = renderButton({ fileType: "3mf" });
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));

    await user.click(screen.getByRole("menuitem", { name: "Bambu Studio" }));

    await waitFor(() =>
      expect(requests().map((call) => call.url)).toContainEqual(
        expect.stringContaining("/slicer-url?slicer=bambu_studio"),
      ),
    );
  });

  it("requires review before opening the converted project", async () => {
    const user = userEvent.setup();
    const assign = captureNavigation();
    renderButton({
      fileType: "3mf",
      routes: {
        "GET /api/v1/files/20/slicer-url": (request) =>
          request.includes("acknowledged_report=digest")
            ? json({ url: CONVERTED_URL, converted_for: "bambu_studio" })
            : json({
                target: "bambu_studio",
                digest: "digest",
                report: {
                  direction: "orca_to_bambu",
                  properties: [
                    {
                      scope: "painting",
                      member: "3D/3dmodel.model",
                      key: "seam",
                      status: "unverified",
                    },
                  ],
                },
              }),
      },
    });
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));
    await user.click(screen.getByRole("menuitem", { name: "Bambu Studio" }));

    const action = await screen.findByRole("button", { name: "Open in Bambu Studio" });
    expect(action).toBeDisabled();
    expect(assign).not.toHaveBeenCalled();
    await user.click(screen.getByRole("checkbox", { name: /I understand/ }));
    await user.click(action);

    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith(
        expect.stringContaining(encodeURIComponent("project-conversion")),
      ),
    );
  });

  it("hands a slow conversion back as a button to press", async () => {
    // A browser only launches a slicer shortly after the click that asked for
    // it, so a long wait ends with a button the user presses again.
    let clock = 0;
    vi.spyOn(performance, "now").mockImplementation(() => (clock += 5000));
    const user = userEvent.setup();
    const assign = captureNavigation();
    let asked = 0;
    renderButton({
      fileType: "3mf",
      routes: {
        "GET /api/v1/files/20/slicer-url": () =>
          (asked += 1) === 1
            ? json({ kind: "project_conversion", state: "running" }, 202)
            : json({ url: CONVERTED_URL, converted_for: "bambu_studio" }),
      },
    });
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));
    await user.click(screen.getByRole("menuitem", { name: "Bambu Studio" }));

    const open = await screen.findByRole(
      "button",
      { name: "Open in Bambu Studio" },
      { timeout: 3000 },
    );
    expect(screen.getByText("Project ready for Bambu Studio")).toBeVisible();
    expect(assign).not.toHaveBeenCalled();

    await user.click(open);

    expect(assign).toHaveBeenCalledWith(
      expect.stringContaining(encodeURIComponent("project-conversion")),
    );
  });

  it("explains a project it could not convert", async () => {
    const user = userEvent.setup();
    const assign = captureNavigation();
    renderButton({
      fileType: "3mf",
      routes: {
        "GET /api/v1/files/20/slicer-url": json(
          { kind: "project_conversion", state: "failed", detail: "signed_project" },
          422,
        ),
      },
    });
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));

    await user.click(screen.getByRole("menuitem", { name: "Bambu Studio" }));

    expect(
      await screen.findByText(
        "This project is signed, and converting it would break the signature. Download the original instead.",
      ),
    ).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
  });

  it("asks for the original in a slicer whose projects are not converted", async () => {
    const user = userEvent.setup();
    captureNavigation();
    const { requests } = renderButton({ fileType: "3mf" });
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));

    await user.click(screen.getByRole("menuitem", { name: "PrusaSlicer" }));

    await waitFor(() =>
      expect(requests().map((call) => call.url)).toContainEqual(
        expect.stringMatching(/\/slicer-url$/),
      ),
    );
  });
});

describe("Slicer account isolation", () => {
  it("does not carry the preferred slicer into another account", async () => {
    const { AuthContext } = await import("@/lib/auth-context");
    const { adminSession, memberSession } = await import("@/test-support/render");
    const user = userEvent.setup();
    captureNavigation();
    const view = renderApp(
      <AuthContext.Provider value={adminSession()}>
        <SlicerOpenButton fileId={20} fileType="stl" />
      </AuthContext.Provider>,
      { routes: { "GET /api/v1/files/20/slicer-url": json({ url: SLICER_URL }) } },
    );
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));
    await user.click(screen.getByRole("menuitem", { name: "PrusaSlicer" }));
    await waitFor(() =>
      expect(localStorage.getItem("printstash.slicer.http://vault.test.1")).toBe("prusaslicer"),
    );
    view.rerender(
      <AuthContext.Provider value={memberSession()}>
        <SlicerOpenButton fileId={20} fileType="stl" />
      </AuthContext.Provider>,
    );
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));
    expect(screen.getAllByRole("menuitem")[0]).toHaveTextContent("OrcaSlicer");
    expect(screen.queryByText("(preferred)")).toBeNull();
  });
});

function projectFile(id: number, version: number, sourceId?: number): FileRead {
  return {
    id,
    model_id: 10,
    original_filename: "part.3mf",
    file_type: "3mf",
    version,
    project_source_id: sourceId,
    size_bytes: 42,
    sha256: "project",
    geometric_sha256: null,
    revision_status: null,
    revision_notes: null,
    is_recommended: false,
    uploaded_at: "2026-01-01T00:00:00Z",
    metadata: null,
    tags: [],
  };
}

describe("Orca project opening", () => {
  it("selects the latest editable version of the exact original", () => {
    const original = projectFile(1, 1);
    const other = projectFile(2, 2);
    const older = projectFile(3, 3, 1);
    const latest = projectFile(4, 4, 1);
    const unrelated = projectFile(5, 5, 2);
    expect(
      editableProjectTarget(original, [unrelated, latest, original, older, other], true),
    ).toEqual({ sourceId: 1, fileId: 4 });
  });

  it("can open an older working version explicitly", () => {
    const original = projectFile(1, 1);
    const older = projectFile(3, 3, 1);
    const latest = projectFile(4, 4, 1);
    expect(editableProjectTarget(older, [original, older, latest])).toEqual({
      sourceId: 1,
      fileId: 3,
    });
  });

  it("hands project identity to Orca without a browser session credential", async () => {
    const assign = captureNavigation();
    renderApp(
      <SlicerOpenButton fileId={20} fileType="3mf" orcaProject={{ sourceId: 20, fileId: 21 }} />,
    );
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Open in slicer" }));
    await user.click(screen.getByRole("menuitem", { name: "Open project in OrcaSlicer" }));
    expect(assign).toHaveBeenCalledTimes(1);
    const [link] = assign.mock.calls[0] ?? [];
    const prefix = "orcaslicer://open-plugin/printstash_orca_plugin?request=";
    expect(link?.startsWith(prefix)).toBe(true);
    const payload = link?.slice(prefix.length).replaceAll("-", "+").replaceAll("_", "/") ?? "";
    expect(JSON.parse(atob(payload))).toEqual({
      origin: "http://vault.test",
      source_id: 20,
      file_id: 21,
    });
  });
});
