/** The SPA route shares one authorized Model read and distinguishes recovery from lost access. */
import { NO_PREVIEWS } from "@/types/previews";

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import userEvent from "@testing-library/user-event";
import { queryKeys } from "@/lib/query-client";
import { ModelDetailClientView } from "@/components/model-detail/client-view";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { ModelRead } from "@/types";
import { sliceModel, sliceFile, sliceCatalog, sliceEngine } from "@/test-support/slicing";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aModel(over: Partial<ModelRead> = {}): ModelRead {
  return {
    previews: NO_PREVIEWS,
    has_custom_cover: false,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    id: 1,
    name: "Benchy",
    slug: "benchy",
    hash: "a".repeat(64),
    collection: null,
    collection_id: null,
    collection_label: null,
    description: null,
    source_url: null,
    effective_role: "admin",
    tags: [],
    thumbnail_url: null,
    created_at: FROZEN_NOW,
    updated_at: FROZEN_NOW,
    files: [],
    starred: false,
    derivatives_revision: "0",
    active_design_version_id: 1,
    design_version_count: 1,
    ...over,
  };
}

function renderView(options: RenderAppOptions & { initialModel?: ModelRead | null } = {}) {
  const { initialModel = null, routes = {}, ...rest } = options;
  return renderApp(<ModelDetailClientView id={1} initialModel={initialModel} />, {
    routes: {
      "GET /api/v1/models/1/print-jobs": json([]),
      "GET /api/v1/models/1/related-profiles": json({ items: [], has_more: false }),
      "GET /api/v1/models/1/provenance": json({ edit_version: 1, sources: [] }),
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/printers": json([]),
      "GET /api/v1/collections": json([]),
      "GET /api/v1/tags": json([]),
      ...routes,
    },
    ...rest,
  });
}

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ModelDetailClientView", () => {
  it("exposes slicing from model detail", async () => {
    const user = userEvent.setup();
    const view = renderView({
      at: "/models/1",
      initialModel: sliceModel,
      routes: {
        "GET /api/v1/slicing/engines": json({ enabled: false, engines: [] }),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Slice" }));
    expect(await screen.findByText("Slicing is optional", {}, { timeout: 10_000 })).toBeVisible();
    expect(view.requestsWithMethod("GET").map((item) => item.url)).toContain(
      "/api/v1/slicing/engines",
    );
  });
  it.each(["3mf", "step"] as const)("opens a saved project for slicing", async (file_type) => {
    const source = { ...sliceFile, file_type, original_filename: `Support.${file_type}` };
    const user = userEvent.setup();
    renderView({
      at: "/models/1?tab=files",
      initialModel: { ...sliceModel, files: [source] },
      routes: { "GET /api/v1/slicing/engines": json({ enabled: false, engines: [] }) },
    });
    const row = await screen.findByRole("article", { name: source.original_filename });
    await user.click(within(row).getByRole("button", { name: /^Slice/ }));
    expect(await screen.findByText("Slicing is optional")).toBeVisible();
  });
  it("slices the selected source from Files", async () => {
    const user = userEvent.setup();
    const cover = { ...sliceFile, id: 19, original_filename: "Cover.stl", sha256: "4".repeat(64) };
    const view = renderView({
      at: "/models/1?tab=files",
      initialModel: { ...sliceModel, files: [sliceFile, cover] },
      routes: {
        "GET /api/v1/slicing/engines": json({ enabled: true, engines: [sliceEngine] }),
        "GET /api/v1/slicing/profiles": json(sliceCatalog),
        "GET /api/v1/files/19/download": json({ detail: "slicing_invalid_source" }, 422),
      },
    });
    const row = await screen.findByRole("article", { name: "Cover.stl" });
    await user.click(within(row).getByRole("button", { name: /^Slice/ }));
    await screen.findByText(/Check the STL geometry/);
    const calls = view.requestsWithMethod("GET").map((item) => item.url);
    expect(calls).toContain("/api/v1/files/19/download");
    expect(calls).not.toContain("/api/v1/files/9/download");
  });
  it("withholds source slicing from read-only viewers", async () => {
    renderView({
      at: "/models/1?tab=files",
      initialModel: { ...sliceModel, effective_role: "view" },
    });
    await screen.findByRole("article", { name: "Bracket.stl" });
    expect(screen.queryByRole("button", { name: /^Slice/ })).not.toBeInTheDocument();
  });
  it("retries a failed initial read without navigation", async () => {
    const user = userEvent.setup();
    const view = renderView({ routes: { "GET /api/v1/models/1": json({ detail: "boom" }, 500) } });
    await screen.findByText("Couldn’t load this model");
    view.route({ "GET /api/v1/models/1": json(aModel()) });

    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Benchy")).toBeVisible();
  });

  it("retries a disconnected initial read without navigation", async () => {
    const user = userEvent.setup();
    const view = renderView({
      routes: {
        "GET /api/v1/models/1": () => {
          throw new TypeError("Failed to fetch");
        },
      },
    });

    expect(await screen.findByRole("heading", { name: "Unable to connect" })).toBeVisible();
    view.route({ "GET /api/v1/models/1": json(aModel()) });
    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Benchy")).toBeVisible();
  });

  it("hides a cached Model after access is denied", async () => {
    const { client } = renderView({
      initialModel: aModel(),
      routes: { "GET /api/v1/models/1": json({ detail: "forbidden" }, 403) },
    });
    await screen.findByText("Benchy");

    await act(async () => {
      await client.invalidateQueries({ queryKey: queryKeys.model(1), exact: true });
    });

    expect(
      await screen.findByText("This model lives in a collection you need access to."),
    ).toBeVisible();
    expect(screen.queryByText("Benchy")).toBeNull();
  });

  it("retains displayed Model during a transient read failure", async () => {
    const { client } = renderView({
      initialModel: aModel(),
      routes: { "GET /api/v1/models/1": json({ detail: "boom" }, 500) },
    });
    await screen.findByText("Benchy");

    await act(async () => {
      await client.invalidateQueries({ queryKey: queryKeys.model(1), exact: true });
    });

    expect(screen.getByText("Benchy")).toBeVisible();
    const title = await screen.findByRole("heading", { name: "Couldn’t load this model" });
    const alert = within(title.closest('[role="alert"]')!);
    expect(
      alert.getByText("The server had a problem. Try again in a moment. Error: boom"),
    ).toBeVisible();
  });

  it("confines a background Model failure to the Preview region", async () => {
    const { client } = renderView({
      initialModel: aModel(),
      routes: { "GET /api/v1/models/1": json({ detail: "boom" }, 500) },
    });
    await screen.findByText("Benchy");

    await act(async () => {
      await client.invalidateQueries({ queryKey: queryKeys.model(1), exact: true });
    });

    const preview = screen.getByRole("region", { name: "Preview" });
    expect(
      await within(preview).findByRole("alert", { name: "Couldn’t load this model" }),
    ).toBeVisible();
  });

  it("retires a pending read when the route closes", async () => {
    let requestSignal: AbortSignal | null | undefined;
    const view = renderView({
      routes: {
        "GET /api/v1/models/1": (_url, init) => {
          requestSignal = init?.signal;
          return new Promise<Response>(() => {});
        },
      },
    });
    await waitFor(() => expect(requestSignal).toBeDefined());

    view.unmount();

    expect(requestSignal?.aborted).toBe(true);
  });

  describe("when navigation already provided the Model", () => {
    it("renders it without asking again", async () => {
      // A fresh authorized snapshot does not need another round trip.
      const { requests } = renderView({ initialModel: aModel() });

      expect(await screen.findByText("Benchy")).toBeInTheDocument();
      expect(requests().some((call) => call.url === "/api/v1/models/1")).toBe(false);
    });

    it("loads a member Model when navigation changes the route id", async () => {
      const view = renderView({
        initialModel: aModel(),
        routes: {
          "GET /api/v1/models/2": json(aModel({ id: 2, name: "Handle", slug: "handle" })),
          "GET /api/v1/models/2/print-jobs": json([]),
          "GET /api/v1/models/2/printer-files": json([]),
        },
      });

      expect(await screen.findByText("Benchy")).toBeInTheDocument();
      view.rerender(<ModelDetailClientView key={2} id={2} initialModel={null} />);

      expect(await screen.findByText("Handle")).toBeInTheDocument();
      expect(screen.queryByText("Benchy")).toBeNull();
    });
  });

  describe("when navigation needs the Model", () => {
    it("shows nothing while it fetches", () => {
      // An empty detail page is indistinguishable from a model with nothing in
      // it.
      renderView({
        routes: { "GET /api/v1/models/1": () => json(aModel()) },
      });

      expect(screen.queryByText("Benchy")).toBeNull();
    });

    it("fetches the model with the browser's own session", async () => {
      renderView({ routes: { "GET /api/v1/models/1": json(aModel()) } });

      expect(await screen.findByText("Benchy")).toBeInTheDocument();
    });
  });

  describe("when the fetch fails", () => {
    it("says a deleted model is gone rather than broken", async () => {
      // "Couldn't load this model" sends somebody hunting for a model that no
      // longer exists.
      renderView({ routes: { "GET /api/v1/models/1": json({ detail: "not_found" }, 404) } });

      expect(await screen.findByText("Model not found")).toBeInTheDocument();
    });

    it("explains that a deleted model is not coming back", async () => {
      renderView({ routes: { "GET /api/v1/models/1": json({ detail: "not_found" }, 404) } });

      expect(
        await screen.findByText("This model doesn’t exist or has been deleted."),
      ).toBeInTheDocument();
    });

    it("asks for a session when there is none", async () => {
      renderView({
        routes: { "GET /api/v1/models/1": json({ detail: "not_authenticated" }, 401) },
      });

      expect(await screen.findByText("Sign in to view this model")).toBeInTheDocument();
    });

    it("names access, not identity, when the session is not enough", async () => {
      // A 403 is a collection the user is not in; telling them to sign in sends
      // them round a loop that changes nothing.
      renderView({ routes: { "GET /api/v1/models/1": json({ detail: "forbidden" }, 403) } });

      expect(
        await screen.findByText("This model lives in a collection you need access to."),
      ).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Access restricted" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Sign in/ })).not.toBeInTheDocument();
    });

    it("explains a server error in the page alert", async () => {
      renderView({ routes: { "GET /api/v1/models/1": json({ detail: "boom" }, 500) } });

      const alert = within(await screen.findByRole("alert", { name: "Couldn’t load this model" }));
      expect(
        alert.getByText("The server had a problem. Try again in a moment. Error: boom"),
      ).toBeVisible();
    });
  });
});
