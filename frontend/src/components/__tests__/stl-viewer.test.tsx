/** The viewer renders persisted failure reasons before mounting native WebGL. */
import { render as renderUi, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement, ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/errors";
import type { StlParserWorker, StlParseReply, StlParseRequest } from "@/lib/stl-parser";
import type { getDerivedBlob } from "@/lib/api/request";
import { STLViewer, type STLPreviewFeedback } from "../stl-viewer";

/** The viewer reads the library's preview look through React Query. */
function render(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderUi(ui, {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

describe("STLViewer", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("reports unreadable geometry to the owning source", async () => {
    const feedback = vi.fn<(value: STLPreviewFeedback) => void>();
    class FailedParser implements StlParserWorker {
      onmessage: ((event: MessageEvent<StlParseReply>) => void) | null = null;
      onerror: ((event: ErrorEvent) => void) | null = null;
      postMessage() {
        this.onmessage?.(
          new MessageEvent("message", {
            data: { state: "failed", reason: "invalid_stl" } satisfies StlParseReply,
          }),
        );
      }
      terminate() {}
    }
    vi.stubGlobal("Worker", FailedParser);
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async () => new Response(new Uint8Array([1]))),
    );
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:unreadable");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockResolvedValue({ ready: true, blob: new Blob(["invalid"]) });
    render(
      <STLViewer url="/api/v1/files/7/stl" previewFetcher={fetcher} onFailureChange={feedback} />,
    );
    await waitFor(() =>
      expect(feedback).toHaveBeenLastCalledWith({
        url: "/api/v1/files/7/stl",
        reason: "invalid_source",
      }),
    );
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("reports a file failure without requesting it again", async () => {
    const feedback = vi.fn<(value: STLPreviewFeedback) => void>();
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockRejectedValue(new ApiError(409, "storage_authentication_failed", "private"));
    render(
      <STLViewer url="/api/v1/files/7/stl" previewFetcher={fetcher} onFailureChange={feedback} />,
    );
    await screen.findByText(/provider rejected authentication/);
    // The failure is reported from an effect that may commit after the text.
    await waitFor(() =>
      expect(feedback).toHaveBeenLastCalledWith({
        url: "/api/v1/files/7/stl",
        reason: "storage_authentication_failed",
      }),
    );
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("clears the old failure while another source loads", async () => {
    const feedback = vi.fn<(value: STLPreviewFeedback) => void>();
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof getDerivedBlob>>>();
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockRejectedValueOnce(new ApiError(409, "storage_authentication_failed", "private"))
      .mockReturnValue(pending.promise);
    const view = render(
      <STLViewer url="/api/v1/files/7/stl" previewFetcher={fetcher} onFailureChange={feedback} />,
    );
    await screen.findByText(/provider rejected authentication/);
    view.rerender(
      <STLViewer url="/api/v1/files/8/stl" previewFetcher={fetcher} onFailureChange={feedback} />,
    );
    await waitFor(() =>
      expect(feedback).toHaveBeenLastCalledWith({
        url: "/api/v1/files/8/stl",
        reason: null,
      }),
    );
    expect(screen.queryByText(/provider rejected authentication/)).not.toBeInTheDocument();
    view.unmount();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  it("passes an explicit preview fetcher into STL preparation", async () => {
    const request = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", request);
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockRejectedValue(new ApiError(422, "resource_limit", "limited"));
    // A share page carries its look, so the viewer makes no session request.
    render(<STLViewer url="/public/stl" previewFetcher={fetcher} look="slate" />);
    expect(await screen.findByText("3D preview omitted due to memory limits")).toBeVisible();
    expect(fetcher).toHaveBeenCalledOnce();
    expect(request).not.toHaveBeenCalled();
  });

  it.each([
    ["storage_credentials_expired", /credentials have expired/],
    ["storage_authentication_failed", /provider rejected authentication/],
    ["storage_access_denied", /credentials have permission/],
    ["storage_signature_invalid", /request signature/],
    ["remote_storage_metadata_failed", /storage is reachable/],
    ["unrecognised_failure", /This couldn't be produced/],
  ])("shows safe guidance for %s", async (code, message) => {
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockRejectedValue(new ApiError(422, code, "PrivateProviderDetails"));
    render(<STLViewer url="/api/v1/files/1/stl" previewFetcher={fetcher} />);
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.getByText("Failed to load 3D preview")).toBeVisible();
    expect(screen.queryByText(/PrivateProviderDetails/)).toBeNull();
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("restarts preview preparation after Retry", async () => {
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockRejectedValueOnce(new ApiError(500, "server_error", "server error"))
      .mockResolvedValue({ ready: false });
    render(<STLViewer url="/api/v1/files/1/stl" previewFetcher={fetcher} />);
    const alert = await screen.findByRole("alert", { name: "Failed to load 3D preview" });

    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("status", { name: "Preparing 3D preview…" })).toBeVisible();
  });

  it("shows a memory refusal", async () => {
    const request = vi
      .fn<typeof fetch>()
      .mockImplementation(
        async () => new Response(JSON.stringify({ detail: "resource_limit" }), { status: 422 }),
      );
    vi.stubGlobal("fetch", request);

    render(<STLViewer url="/api/v1/files/1/stl" />);

    expect(await screen.findByText("3D preview omitted due to memory limits")).toBeVisible();
  });

  it("says when the chosen plate has nothing on it", async () => {
    class ParsedOffPlate implements StlParserWorker {
      onmessage: ((event: MessageEvent<StlParseReply>) => void) | null = null;
      onerror: ((event: ErrorEvent) => void) | null = null;
      postMessage() {
        // One triangle over plate 2 (x 307.2–563.2); plate 1 is empty.
        const positions = new Float32Array([400, 10, 0, 410, 10, 0, 400, 20, 0]);
        this.onmessage?.(
          new MessageEvent("message", {
            data: {
              state: "parsed",
              positions,
              normals: new Float32Array(9),
            } satisfies StlParseReply,
          }),
        );
      }
      terminate() {}
    }
    vi.stubGlobal("Worker", ParsedOffPlate);
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async () => new Response(new Uint8Array([1]))),
    );
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:plates");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const fetcher = vi
      .fn<typeof getDerivedBlob>()
      .mockResolvedValue({ ready: true, blob: new Blob(["stl"]) });

    render(
      <STLViewer
        url="/api/v1/files/7/stl"
        previewFetcher={fetcher}
        plate={{ min_x: 0, min_y: 0, max_x: 256, max_y: 256 }}
      />,
    );

    expect(await screen.findByText("Nothing is placed on this plate")).toBeVisible();
  });

  describe("with a compact mesh", () => {
    /** Formats the worker was asked to read; a refused format replies failed. */
    function recordingWorker(refuse?: StlParseRequest["format"]) {
      const formats: StlParseRequest["format"][] = [];
      class Recording implements StlParserWorker {
        onmessage: ((event: MessageEvent<StlParseReply>) => void) | null = null;
        onerror: ((event: ErrorEvent) => void) | null = null;
        postMessage({ format }: StlParseRequest) {
          formats.push(format);
          // One triangle off plate 1, so a parsed mesh reads "nothing placed"
          // without mounting WebGL.
          const reply: StlParseReply =
            format === refuse
              ? { state: "failed", reason: "viewer_mesh_truncated" }
              : {
                  state: "parsed",
                  positions: new Float32Array([400, 10, 0, 410, 10, 0, 400, 20, 0]),
                  normals: new Float32Array(9),
                };
          this.onmessage?.(new MessageEvent("message", { data: reply }));
        }
        terminate() {}
      }
      vi.stubGlobal("Worker", Recording);
      vi.stubGlobal(
        "fetch",
        vi.fn<typeof fetch>().mockImplementation(async () => new Response(new Uint8Array([1]))),
      );
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mesh");
      vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
      return formats;
    }
    const plate = { min_x: 0, min_y: 0, max_x: 256, max_y: 256 };

    it("reads the compact mesh instead of preparing the STL", async () => {
      const formats = recordingWorker();
      const fetcher = vi
        .fn<typeof getDerivedBlob>()
        .mockResolvedValue({ ready: true, blob: new Blob(["mesh"]) });

      render(
        <STLViewer
          url="/api/v1/files/7/stl"
          meshUrl="/api/v1/files/7/viewer-mesh?v=compact"
          previewFetcher={fetcher}
          plate={plate}
        />,
      );

      expect(await screen.findByText("Nothing is placed on this plate")).toBeVisible();
      expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
        "/api/v1/files/7/viewer-mesh?v=compact",
      ]);
      expect(formats).toEqual(["viewer-mesh"]);
    });

    it("lets a swipe pass the canvas before the preview has loaded", async () => {
      recordingWorker();
      const fetcher = vi
        .fn<typeof getDerivedBlob>()
        .mockResolvedValue({ ready: true, blob: new Blob(["mesh"]) });

      const { container } = render(
        <STLViewer
          url="/api/v1/files/9/stl"
          meshUrl="/api/v1/files/9/viewer-mesh?v=loading"
          previewFetcher={fetcher}
        />,
      );

      await waitFor(() =>
        expect(container.querySelector('[data-slot="viewer-gesture-guard"]')).toHaveClass(
          "pointer-events-auto",
        ),
      );
      expect(screen.getByRole("status", { name: "Loading 3D preview" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Rotate preview" })).toBeNull();
    });

    it("keeps showing the STL when a mesh is derived meanwhile", async () => {
      const formats = recordingWorker();
      const fetcher = vi
        .fn<typeof getDerivedBlob>()
        .mockResolvedValue({ ready: true, blob: new Blob(["stl"]) });
      const view = render(
        <STLViewer url="/api/v1/files/6/stl" previewFetcher={fetcher} plate={plate} />,
      );
      expect(await screen.findByText("Nothing is placed on this plate")).toBeVisible();

      view.rerender(
        <STLViewer
          url="/api/v1/files/6/stl"
          meshUrl="/api/v1/files/6/viewer-mesh?v=late"
          previewFetcher={fetcher}
          plate={plate}
        />,
      );

      expect(screen.getByText("Nothing is placed on this plate")).toBeVisible();
      expect(fetcher.mock.calls.map(([path]) => path)).toEqual(["/api/v1/files/6/stl"]);
      expect(formats).toEqual(["stl"]);
    });

    it("reads the STL when the compact mesh cannot be downloaded", async () => {
      const formats = recordingWorker();
      const fetcher = vi.fn<typeof getDerivedBlob>().mockImplementation(async (path) => {
        if (path.includes("viewer-mesh")) throw new ApiError(404, "viewer_mesh_not_ready", "gone");
        return { ready: true, blob: new Blob(["stl"]) };
      });

      render(
        <STLViewer
          url="/api/v1/files/8/stl"
          meshUrl="/api/v1/files/8/viewer-mesh?v=gone"
          previewFetcher={fetcher}
          plate={plate}
        />,
      );

      expect(await screen.findByText("Nothing is placed on this plate")).toBeVisible();
      expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
        "/api/v1/files/8/viewer-mesh?v=gone",
        "/api/v1/files/8/stl",
      ]);
      expect(formats).toEqual(["stl"]);
    });

    it("reads the STL, reporting nothing, when the compact mesh does not decode", async () => {
      const formats = recordingWorker("viewer-mesh");
      const feedback = vi.fn<(value: STLPreviewFeedback) => void>();
      const fetcher = vi
        .fn<typeof getDerivedBlob>()
        .mockResolvedValue({ ready: true, blob: new Blob(["bytes"]) });

      render(
        <STLViewer
          url="/api/v1/files/9/stl"
          meshUrl="/api/v1/files/9/viewer-mesh?v=broken"
          previewFetcher={fetcher}
          onFailureChange={feedback}
          plate={plate}
        />,
      );

      expect(await screen.findByText("Nothing is placed on this plate")).toBeVisible();
      expect(formats).toEqual(["viewer-mesh", "stl"]);
      expect(feedback.mock.calls.map(([value]) => value.reason)).not.toContain("invalid_source");
    });
  });
});
