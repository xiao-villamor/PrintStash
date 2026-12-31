/*
 * One model's page: six tabs over the artifacts, the settings that produced
 * them, and the prints that came out.
 *
 * The tab in the URL is what a shared link reproduces, and it is user-editable —
 * so `?tab=nonsense` has to land somewhere real rather than render an empty
 * page. History is the one tab that is *conditionally* present, because it is
 * about printers: someone who cannot see printers must not land on a tab whose
 * contents they are not allowed to fetch.
 *
 * Bed size is derived from the printer model string, and it is the frame the
 * G-code preview is drawn against. Guessing a 250mm bed for an A1 mini renders
 * a part that looks like it fits when it does not — which is a wrong answer
 * presented with the same confidence as a right one.
 *
 * Favouriting publishes the confirmed server state. A failed write must leave
 * the earlier star visible rather than claim something was saved.
 */
import { NO_PREVIEWS } from "@/types/previews";

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "@tanstack/react-router";
import { useRouter } from "@/lib/navigation";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ModelDetail } from "@/components/model-detail";
import { LibraryItemLink } from "@/features/library/navigation";
import { knownOrigin, useLibraryEntry } from "@/features/library/navigation-state";
import { useOutlinerEntries } from "@/lib/queries";
import { clearLogin } from "@/lib/auth-store";
import { queryKeys } from "@/lib/query-client";
import { aCollection, aFilePlate, aMetadata, aTag } from "@/test-support/factories";
import { similarityStatus } from "@/test-support/similarity";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import {
  json,
  memberSession,
  renderApp,
  type RenderAppOptions,
  type RouteTable,
} from "@/test-support/render";
import type { FileRead, ModelRead } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aFile(over: Partial<FileRead> = {}): FileRead {
  return {
    id: 10,
    model_id: 1,
    original_filename: "cube.stl",
    file_type: "stl",
    version: 1,
    design_version_id: 1,
    size_bytes: 2048,
    sha256: "a".repeat(64),
    geometric_sha256: null,
    revision_status: null,
    revision_notes: null,
    is_recommended: false,
    uploaded_at: FROZEN_NOW,
    metadata: null,
    tags: [],
    ...over,
  };
}

function aModel(over: Partial<ModelRead> = {}): ModelRead {
  return {
    previews: NO_PREVIEWS,
    has_custom_cover: false,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    id: 1,
    name: "Benchy",
    slug: "benchy",
    hash: "h".repeat(16),
    collection: "parts",
    collection_id: 1,
    collection_label: "Parts",
    description: null,
    source_url: null,
    effective_role: "admin",
    tags: [],
    thumbnail_url: null,
    created_at: FROZEN_NOW,
    updated_at: FROZEN_NOW,
    files: [aFile()],
    starred: false,
    derivatives_revision: "0",
    active_design_version_id: 1,
    design_version_count: 1,
    ...over,
  };
}

function DetailLocation() {
  const location = useLocation();
  const navigation = useRouter();
  return (
    <>
      <output aria-label="Current detail location">{location.pathname + location.searchStr}</output>
      <button onClick={() => navigation.push("/models/1?tab=files")}>Open Files URL</button>
      <button onClick={() => navigation.back()}>Previous detail</button>
    </>
  );
}

function LibraryOriginProbe() {
  const location = useLocation();
  const origin = useLibraryEntry("/?c=parts", location.pathname === "/");
  return (
    <>
      <LibraryItemLink href="/models/1" origin={origin}>
        Open model from library
      </LibraryItemLink>
      <output aria-label="Registered library origin">
        {knownOrigin(location.state)?.href ?? "none"}
      </output>
    </>
  );
}

function TreeFolder() {
  const entries = useOutlinerEntries({ view: "all", collection_id: 1 });
  return (
    <ul aria-label="Library tree">
      {entries.data?.pages.flatMap((page) =>
        page.items.map((row) => <li key={row.id}>{row.name}</li>),
      )}
    </ul>
  );
}

function renderDetail(
  options: RenderAppOptions & {
    model?: ModelRead;
    libraryOrigin?: boolean;
    treeFolder?: boolean;
  } = {},
) {
  const {
    model = aModel(),
    seed = [],
    routes = {},
    libraryOrigin = false,
    treeFolder = false,
    ...rest
  } = options;
  return renderApp(
    <>
      <ModelDetail model={model} />
      <DetailLocation />
      {libraryOrigin && <LibraryOriginProbe />}
      {treeFolder && <TreeFolder />}
    </>,
    {
      seed: [[queryKeys.tags, []], [queryKeys.printers, []], ...seed],
      routes: {
        "GET /api/v1/models/1": json(model),
        "GET /api/v1/models/1/print-jobs": json([]),
        "GET /api/v1/models/1/related-profiles": json({ items: [], has_more: false }),
        "GET /api/v1/models/1/artifact-outcomes": json([]),
        "GET /api/v1/models/1/printer-files": json([]),
        "GET /api/v1/models/1/provenance": json({ edit_version: 1, sources: [] }),
        "GET /api/v1/models/1/shares": json([]),
        "GET /api/v1/printers": json([]),
        ...collectionTreeRoutes([aCollection()]),
        "GET /api/v1/tags": json([]),
        "POST /api/v1/models/batch/trash-impact": json({ multipart_models: [] }),
        "GET /api/v1/similarity/status": json(similarityStatus()),
        "GET /api/v1/similarity/candidates": json({ items: [], next_cursor: null }),
        ...routes,
      },
      ...rest,
    },
  );
}

function renderOverServer({ answers }: { answers: "confirmed" | "lost" }) {
  let stored: ModelRead | null = aModel({ description: "Old words" });
  const settle = (receipt: Response): Response => {
    if (answers === "lost") throw new TypeError("Failed to fetch");
    return receipt;
  };
  const save = (change: Partial<ModelRead>): Response => {
    if (!stored) return json({ detail: "model_not_found" }, 404);
    stored = { ...stored, ...change, edit_version: stored.edit_version + 1 };
    return settle(json(stored));
  };
  const routes = {
    "GET /api/v1/outliner/entries": () =>
      json({ items: stored ? [{ ...stored, kind: "model" }] : [], next_cursor: null }),
    "GET /api/v1/models/1": () =>
      stored ? json(stored) : json({ detail: "model_not_found" }, 404),
    "PATCH /api/v1/models/1": (_url, init) => {
      const { collection, ...change } = JSON.parse(String(init?.body));
      return save(
        collection === ""
          ? { ...change, collection: null, collection_id: null, collection_label: null }
          : change,
      );
    },
    "PUT /api/v1/models/1/star": () => {
      if (stored) stored = { ...stored, starred: true };
      return settle(json({ model_id: 1, starred: true }));
    },
    "POST /api/v1/models/batch/tags": (_url, init) =>
      save({ tags: JSON.parse(String(init?.body)).add }),
    "DELETE /api/v1/models/1": () => {
      stored = null;
      return settle(json(null, 204));
    },
  } satisfies RouteTable;
  return renderDetail({ model: stored, treeFolder: true, routes });
}

/** Open the header's actions menu. */
async function openActions(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByText("Benchy");
  await openActionsFromHeading(user);
}
async function openActionsFromHeading(user: ReturnType<typeof userEvent.setup>) {
  await user.pointer({ target: screen.getByRole("heading", { level: 1 }), keys: "[MouseRight]" });
}

/** Open the metadata drawer while the Model page remains visible. */
async function openEdit(user: ReturnType<typeof userEvent.setup>) {
  await user.click(
    await within(screen.getByRole("banner")).findByRole("button", { name: "More model actions" }),
  );
  await user.click(await screen.findByRole("menuitem", { name: "Edit details" }));
  await screen.findByRole("textbox", { name: "Name" });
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

describe("ModelDetail", () => {
  describe("quick name editing", () => {
    it("keeps a single model heading click in read mode", async () => {
      const user = userEvent.setup();
      renderDetail();

      await user.click(await screen.findByRole("heading", { name: "Benchy", level: 1 }));

      expect(screen.queryByRole("textbox", { name: "Model name" })).toBeNull();
    });

    it("focuses the model name after a heading double-click", async () => {
      const user = userEvent.setup();
      renderDetail();

      await user.dblClick(await screen.findByRole("heading", { name: "Benchy", level: 1 }));

      const name = screen.getByRole("textbox", { name: "Model name" });
      expect(name).toHaveValue("Benchy");
      expect(name).toHaveFocus();
    });

    it("saves a name opened from the keyboard rename button", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: { "PATCH /api/v1/models/1": json(aModel({ name: "New Benchy", edit_version: 2 })) },
      });
      const pencil = await screen.findByRole("button", { name: "Rename Benchy" });
      pencil.focus();
      await user.keyboard("{Enter}");
      const name = screen.getByRole("textbox", { name: "Model name" });
      await user.clear(name);
      await user.type(name, "New Benchy");
      await user.keyboard("{Enter}");

      expect(await screen.findByRole("heading", { name: "New Benchy", level: 1 })).toBeVisible();
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body ?? "{}")).toEqual({
        name: "New Benchy",
      });
    });

    it("hides quick rename for a read-only model", async () => {
      const user = userEvent.setup();
      renderDetail({ model: aModel({ effective_role: "view" }), auth: memberSession() });

      await user.dblClick(await screen.findByRole("heading", { name: "Benchy", level: 1 }));

      expect(screen.queryByRole("button", { name: "Rename Benchy" })).toBeNull();
      expect(screen.queryByRole("textbox", { name: "Model name" })).toBeNull();
    });

    it("keeps header actions visible during title editing", async () => {
      const user = userEvent.setup();
      renderDetail();
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));

      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveFocus();
      expect(screen.getByRole("button", { name: "Add tags to Benchy" })).toBeVisible();
      expect(screen.getByRole("button", { name: "Add Benchy to favorites" })).toBeVisible();
      expect(screen.getByRole("button", { name: "More model actions" })).toBeVisible();
      expect(screen.queryByPlaceholderText("Add a description…")).not.toBeInTheDocument();
    });

    it("discards an inline draft with Escape", async () => {
      const user = userEvent.setup();
      const app = renderDetail();
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), " draft");
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("textbox", { name: "Model name" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Rename Benchy" })).toHaveFocus();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("commits a changed inline title on blur", async () => {
      const user = userEvent.setup();
      renderDetail({
        routes: { "PATCH /api/v1/models/1": json(aModel({ name: "Changed", edit_version: 2 })) },
      });
      await user.keyboard("{F2}");
      const field = await screen.findByRole("textbox", { name: "Model name" });
      await user.clear(field);
      await user.type(field, "Changed");
      await user.tab();
      expect(await screen.findByRole("heading", { level: 1, name: "Changed" })).toBeVisible();
    });

    it("explains in one sentence why a shared tag cannot be deleted", async () => {
      const user = userEvent.setup();
      const tags = [aTag({ id: 7, name: "Common", slug: "common" })];
      const app = renderDetail({
        seed: [[queryKeys.tags, tags]],
        routes: {
          "GET /api/v1/tags": json(tags),
          "DELETE /api/v1/tags/7": json({ detail: "tag_delete_forbidden" }, 403),
        },
      });
      await openEdit(user);
      await user.type(screen.getByRole("combobox", { name: "Model tags" }), "Comm");
      await user.click(screen.getByRole("button", { name: "Delete tag Common" }));
      await user.click(
        within(await screen.findByRole("dialog", { name: "Delete tag?" })).getByRole("button", {
          name: "Delete",
        }),
      );

      expect(
        await screen.findByText(
          "Only someone who can edit everything that uses this tag can delete it. Ask an administrator.",
        ),
      ).toBeVisible();
      expect(app.requestsWithMethod("DELETE")).toHaveLength(1);
    });

    it("leaves a refused new tag unselected, with the reason", async () => {
      const user = userEvent.setup();
      renderDetail({
        routes: { "POST /api/v1/tags": json({ detail: "tag_create_forbidden" }, 403) },
      });
      await openEdit(user);
      await user.type(screen.getByRole("combobox", { name: "Model tags" }), "Fresh");
      await user.click(screen.getByRole("option", { name: /Create "Fresh"/ }));

      expect(
        await screen.findByText("You need edit access to at least one collection to create a tag."),
      ).toBeVisible();
      expect(screen.queryByRole("button", { name: "Remove Fresh" })).not.toBeInTheDocument();
    });

    it("prevents an empty title save inside the editor", async () => {
      const user = userEvent.setup();
      const app = renderDetail();
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.keyboard("{Enter}");

      expect(screen.getByText("Enter a name.")).toHaveAttribute("role", "alert");
      expect(screen.getByRole("textbox", { name: "Model name" })).toBeVisible();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("retains the title editing base after background metadata changes", async () => {
      const user = userEvent.setup();
      let version: string | null = null;
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": (_url, init) => {
            version = new Headers(init?.headers).get("If-Match");
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), "My title");
      act(() =>
        app.client.setQueryData(
          queryKeys.model(1),
          aModel({
            name: "Remote title",
            tags: ["New tag"],
            description: "Remote description",
            edit_version: 4,
          }),
        ),
      );
      await user.keyboard("{Enter}");

      expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("My title");
      expect(version).toBe('"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"');
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({ name: "My title" });
    });

    it("reviews a conflicting title beside the inline editor", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ name: "Remote title", edit_version: 7 })),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), "My title");
      await user.keyboard("{Enter}");
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));

      expect(await screen.findByText("Remote title")).toBeVisible();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("My title");
      let version: string | null = null;
      app.route({
        "PATCH /api/v1/models/1": (_url, init) => {
          version = new Headers(init?.headers).get("If-Match");
          return json(aModel({ name: "My title", edit_version: 8 }));
        },
      });
      await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));
      expect(await screen.findByRole("heading", { level: 1, name: "My title" })).toBeVisible();
      expect(version).toBe('"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v7"');
      expect(JSON.parse(app.requestsWithMethod("PATCH")[1].body)).toEqual({ name: "My title" });
    });

    it("adopts a reviewed title without another write", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "unavailable" }, 503),
          "GET /api/v1/models/1": json(aModel({ name: "Saved title", edit_version: 7 })),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), " draft");
      await user.keyboard("{Enter}");
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await user.click(await screen.findByRole("button", { name: "Use latest version" }));

      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("Saved title");
      expect(screen.getByRole("textbox", { name: "Model name" })).toBeEnabled();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });
    it("preserves a pending title save through repeated edit gestures", async () => {
      const user = userEvent.setup();
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      const app = renderDetail({ routes: { "PATCH /api/v1/models/1": () => pending } });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), "Saved title");
      await user.keyboard("{Enter}");
      await user.dblClick(screen.getByRole("textbox", { name: "Model name" }));
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("Saved title");
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveAttribute("readonly");
      await user.click(
        within(screen.getByRole("banner")).getByRole("button", { name: "More model actions" }),
      );
      await user.click(screen.getByRole("menuitem", { name: "Edit details" }));
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveAttribute("readonly");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      await act(async () => {
        release(json(aModel({ name: "Saved title", edit_version: 2 })));
        await pending;
      });
      expect(await screen.findByRole("heading", { level: 1, name: "Saved title" })).toBeVisible();
    });

    it("retires the title editor when write access is revoked", async () => {
      const user = userEvent.setup();
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      const app = renderDetail({ routes: { "PATCH /api/v1/models/1": () => pending } });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), " draft");
      await user.keyboard("{Enter}");
      act(() =>
        app.client.setQueryData(
          queryKeys.model(1),
          aModel({ effective_role: "view", edit_version: 3 }),
        ),
      );
      await waitFor(() =>
        expect(screen.queryByRole("textbox", { name: "Model name" })).not.toBeInTheDocument(),
      );
      await act(async () => {
        release(json(aModel({ name: "Retired result", edit_version: 2 })));
        await pending;
      });
      expect(screen.getByRole("heading", { level: 1, name: "Benchy" })).toBeVisible();
      act(() =>
        app.client.setQueryData(
          queryKeys.model(1),
          aModel({ effective_role: "admin", edit_version: 4 }),
        ),
      );
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      expect(screen.getByRole("textbox", { name: "Model name" })).toBeEnabled();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("Benchy");
    });

    it("ignores a late review after a new title draft begins", async () => {
      const user = userEvent.setup();
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": () => pending,
        },
      });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), " draft");
      await user.keyboard("{Enter}");
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      await waitFor(() =>
        expect(screen.queryByRole("textbox", { name: "Model name" })).not.toBeInTheDocument(),
      );
      await user.click(screen.getByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), "New draft");
      await act(async () => {
        release(json(aModel({ name: "Late review", edit_version: 7 })));
        await pending;
      });
      expect(screen.queryByText("Late review")).not.toBeInTheDocument();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("New draft");
      expect(screen.getByRole("textbox", { name: "Model name" })).not.toHaveAttribute("readonly");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("keeps a refused title draft available for correction", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: { "PATCH /api/v1/models/1": json({ detail: "duplicate_slug" }, 409) },
      });
      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), "Taken name");
      await user.keyboard("{Enter}");

      expect(await screen.findByText("An item with that name already exists.")).toBeVisible();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("Taken name");
      expect(screen.getByRole("textbox", { name: "Model name" })).not.toHaveAttribute("readonly");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });
  });

  it("keeps mesh overlays hidden while the preview is unavailable", async () => {
    const user = userEvent.setup();
    renderDetail({
      model: aModel({
        files: [
          aFile(),
          aFile({
            id: 11,
            file_type: "gcode",
            original_filename: "cube.gcode",
            metadata: aMetadata({ bbox_x_mm: 10, bbox_y_mm: 20, bbox_z_mm: 30 }),
          }),
        ],
      }),
      routes: {
        "GET /api/v1/files/10/stl": json({ detail: "storage_authentication_failed" }, 422),
        "GET /api/v1/files/11/toolpath": json({ state: "queued" }, 202),
      },
    });
    expect(
      await screen.findByText(/provider rejected authentication/, {}, { timeout: 10_000 }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Fit to view" })).toBeDisabled();
    expect(screen.queryByText("10×20×30 mm")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "G-code" }));
    expect(screen.getByRole("button", { name: "Fit to view" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Zoom in" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Zoom out" })).toBeDisabled();
    expect(screen.queryByText("10×20×30 mm")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "3D model" }));
    expect(await screen.findByText(/provider rejected authentication/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Fit to view" })).toBeDisabled();
    expect(screen.queryByText("10×20×30 mm")).not.toBeInTheDocument();
  });

  it("keeps file details usable when the 3D preview request fails", async () => {
    const user = userEvent.setup();
    renderDetail({
      model: aModel({ files: [aFile({ original_filename: "example.stl" })] }),
      routes: { "GET /api/v1/files/10/stl": json({ detail: "server_error" }, 500) },
    });
    const preview = screen.getByRole("region", { name: "Preview" });
    await within(preview).findByRole("alert", { name: "Failed to load 3D preview" });

    await user.click(screen.getByRole("tab", { name: /^Files/ }));

    const panel = await screen.findByRole("tabpanel", { name: "Files" });
    expect(within(panel).getByText("example.stl")).toBeVisible();
  });

  it("omits mesh camera controls without a mesh", async () => {
    renderDetail({ model: aModel({ files: [] }) });
    await screen.findByRole("heading", { name: "Benchy" });
    expect(screen.queryByRole("button", { name: "Reset view" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Zoom in" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Zoom out" })).not.toBeInTheDocument();
  });

  describe("remote Model ownership", () => {
    it("shows a refreshed authorized Model", async () => {
      const { client } = renderDetail();
      await screen.findByText("Benchy");

      act(() =>
        client.setQueryData(queryKeys.model(1), aModel({ name: "Updated Model", edit_version: 4 })),
      );

      expect(await screen.findByText("Updated Model")).toBeVisible();
      expect(screen.queryByText("Benchy")).toBeNull();
    });

    it("preserves the editing base across a background refresh", async () => {
      const user = userEvent.setup();
      const headers: string[] = [];
      const { client } = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": (_url, init) => {
            headers.push(new Headers(init?.headers).get("If-Match") ?? "missing");
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openEdit(user);
      await user.clear(screen.getByRole("textbox", { name: "Name" }));
      await user.type(screen.getByRole("textbox", { name: "Name" }), "My draft");

      act(() =>
        client.setQueryData(
          queryKeys.model(1),
          aModel({
            name: "Remote edit",
            edit_epoch: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            edit_version: 4,
          }),
        ),
      );
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(headers).toEqual(['"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("My draft");
    });

    it("returns focus to More when Edit details is cancelled", async () => {
      const user = userEvent.setup();
      renderDetail();
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull());
      expect(
        within(screen.getByRole("banner")).getByRole("button", { name: "More model actions" }),
      ).toHaveFocus();
    });

    it("keeps a confirmed edit after an older read finishes", async () => {
      const user = userEvent.setup();
      let release!: (response: Response) => void;
      const oldRead = new Promise<Response>((resolve) => {
        release = resolve;
      });
      const { client, requests } = renderDetail({
        routes: {
          "GET /api/v1/models/1": () => oldRead,
          "PATCH /api/v1/models/1": json(aModel({ name: "Confirmed edit", edit_version: 4 })),
        },
      });
      await openEdit(user);
      await user.clear(screen.getByRole("textbox", { name: "Name" }));
      await user.type(screen.getByRole("textbox", { name: "Name" }), "Confirmed edit");
      void client.invalidateQueries({ queryKey: queryKeys.model(1) });
      await waitFor(() =>
        expect(requests().some((r) => r.url === "/api/v1/models/1" && r.method === "GET")).toBe(
          true,
        ),
      );

      await user.click(screen.getByRole("button", { name: "Save changes" }));
      expect(await screen.findByText("Confirmed edit")).toBeVisible();
      await act(async () => {
        release(json(aModel()));
        await oldRead;
      });

      expect(screen.getByText("Confirmed edit")).toBeVisible();
      expect(client.getQueryData<ModelRead>(queryKeys.model(1))?.name).toBe("Confirmed edit");
    });
  });

  describe("collection navigation", () => {
    it("shows the detail label without loading the whole collection tree", async () => {
      const { requests } = renderDetail({
        model: aModel({ collection: "parts/brackets", collection_label: "Parts/Brackets" }),
      });

      const path = await screen.findByRole("link", { name: "Parts / Brackets" });
      expect(path).toHaveAttribute("href", "/?c=parts%2Fbrackets");
      expect(
        requests().filter(
          (call) => new URL(call.url, "http://test").pathname === "/api/v1/collections",
        ),
      ).toEqual([]);
    });

    it("offers editable destinations through collection search", async () => {
      const user = userEvent.setup();
      const { requests } = renderDetail();
      await openEdit(user);

      await user.click(screen.getByRole("button", { name: "Parts" }));
      expect(await screen.findByRole("option", { name: /Parts/ })).toBeVisible();
      expect(
        requests().some(
          (call) => new URL(call.url, "http://test").searchParams.get("min_role") === "edit",
        ),
      ).toBe(true);
    });
  });

  describe("what it shows", () => {
    it("names the model", async () => {
      renderDetail();

      expect(await screen.findByText("Benchy")).toBeInTheDocument();
    });

    it("opens a large mesh's 3D view without asking first", async () => {
      renderDetail({ model: aModel({ files: [aFile({ size_bytes: 48 * 1024 ** 2 })] }) });
      await screen.findByText("Benchy");

      expect(screen.queryByRole("button", { name: "Load 3D preview" })).not.toBeInTheDocument();
      expect(screen.queryByText(/Large 3D preview/)).not.toBeInTheDocument();
    });

    it("shows resin print facts in Print settings", async () => {
      renderDetail({
        model: aModel({
          files: [
            aFile({
              file_type: "resin",
              original_filename: "slice.ctb",
              metadata: aMetadata({ layer_count: 120, exposure_time_s: 2.5, resin_volume_ml: 2.5 }),
            }),
          ],
        }),
      });
      await userEvent.click(await screen.findByRole("tab", { name: /^Print/ }));
      await userEvent.click(await screen.findByRole("button", { name: "Print settings" }));
      expect(await screen.findByText("2.5 ml", { exact: true })).toBeVisible();
      expect(screen.getByText("120", { exact: true })).toBeVisible();
      expect(screen.getByText("2.5 s", { exact: true })).toBeVisible();
      expect(screen.queryByText(/No G-code revision yet/)).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Send to printer" })).not.toBeInTheDocument();
    });

    it("offers toolpath preview from a sliced 3MF without separate revisions", async () => {
      renderDetail({
        model: aModel({
          files: [aFile({ file_type: "3mf", original_filename: "sliced.gcode.3mf" })],
        }),
        routes: {
          "GET /api/v1/files/10/plates": json({
            state: "skipped",
            placement_issue: null,
            plates: [],
          }),
          "GET /api/v1/files/10/gcode-plates": json({ plates: [1] }),
        },
      });

      await waitFor(() => expect(screen.getByRole("button", { name: "G-code" })).toBeEnabled());
    });

    it("opens a meshless sliced archive directly in the toolpath viewer", async () => {
      renderDetail({
        model: aModel({
          files: [
            aFile({
              file_type: "3mf",
              original_filename: "sliced.gcode.3mf",
              sliced_geometry: "gcode_only",
            }),
          ],
        }),
        routes: { "GET /api/v1/files/10/gcode-plates": json({ plates: [1] }) },
      });

      expect(await screen.findByRole("button", { name: "G-code" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(screen.getByRole("button", { name: "3D model" })).toBeDisabled();
    });

    it("offers each plate of a multi-plate 3MF", async () => {
      renderDetail({
        model: aModel({ files: [aFile({ file_type: "3mf", original_filename: "rack.3mf" })] }),
        routes: {
          "GET /api/v1/files/10/stl": json({ state: "queued" }, 202),
          "GET /api/v1/files/10/plates": json({
            state: "ready",
            placement_issue: null,
            plates: [aFilePlate(), aFilePlate({ number: 2, name: "Wall mount" })],
          }),
        },
      });

      const plates = await screen.findByRole("group", { name: "Plates" });

      expect(within(plates).getByRole("button", { name: /Plate 02.*Wall mount/ })).toBeVisible();
    });

    it("names the plate it shows beside the file", async () => {
      const user = userEvent.setup();
      renderDetail({
        model: aModel({ files: [aFile({ file_type: "3mf", original_filename: "rack.3mf" })] }),
        routes: {
          "GET /api/v1/files/10/stl": json({ state: "queued" }, 202),
          "GET /api/v1/files/10/plates": json({
            state: "ready",
            placement_issue: null,
            plates: [aFilePlate(), aFilePlate({ number: 2, name: "Wall mount" })],
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: /Plate 02/ }));

      expect(screen.getByText(/rack\.3mf · Plate 02/)).toBeVisible();
    });

    it("shows the slicer's previews without a choice when plates are not confirmed", async () => {
      renderDetail({
        model: aModel({ files: [aFile({ file_type: "3mf", original_filename: "rack.3mf" })] }),
        routes: {
          "GET /api/v1/files/10/stl": json({ state: "queued" }, 202),
          "GET /api/v1/files/10/plates": json({
            state: "ready",
            placement_issue: "plate_layout_mismatch",
            plates: [
              { ...aFilePlate(), region: null },
              { ...aFilePlate({ number: 2, name: "Wall mount" }), region: null },
            ],
          }),
        },
      });

      const previews = await screen.findByRole("region", { name: /Slicer previews, not verified/ });

      expect(within(previews).getByText("Wall mount")).toBeVisible();
      expect(screen.queryByRole("button", { name: /Plate 02/ })).not.toBeInTheDocument();
    });

    it("offers no plate choice for a single-plate 3MF", async () => {
      const view = renderDetail({
        model: aModel({ files: [aFile({ file_type: "3mf", original_filename: "part.3mf" })] }),
        routes: {
          "GET /api/v1/files/10/stl": json({ state: "queued" }, 202),
          "GET /api/v1/files/10/plates": json({
            state: "ready",
            placement_issue: null,
            plates: [aFilePlate()],
          }),
        },
      });
      await waitFor(() =>
        expect(view.requests().some(({ url }) => url.endsWith("/files/10/plates"))).toBe(true),
      );

      expect(screen.queryByRole("group", { name: "Plates" })).not.toBeInTheDocument();
    });

    it("asks for no plates of a model without a 3MF", async () => {
      const view = renderDetail();
      await screen.findByText("Benchy");

      expect(view.requests().some(({ url }) => url.includes("/plates"))).toBe(false);
    });

    it("opens on the overview", async () => {
      renderDetail();

      expect(await screen.findByRole("tab", { name: /Overview/ })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("counts the source files on their tab", async () => {
      renderDetail({ model: aModel({ files: [aFile(), aFile({ id: 11, version: 2 })] }) });

      expect(await screen.findByRole("tab", { name: /Files\s*2/ })).toBeInTheDocument();
    });

    it("offers the original DXF download without promising a drawing preview", async () => {
      const user = userEvent.setup();
      renderDetail({
        model: aModel({ files: [aFile({ file_type: "dxf", original_filename: "plate.dxf" })] }),
      });

      expect(
        await screen.findByText(
          "DXF preview is not supported yet. Download the original file below.",
        ),
      ).toBeInTheDocument();
      await user.click(screen.getByRole("tab", { name: /Files/ }));
      expect(await screen.findByRole("article", { name: "plate.dxf" })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Download/ })).toBeInTheDocument();
    });

    it("counts the G-code revisions on their tab", async () => {
      renderDetail({
        model: aModel({
          files: [aFile({ id: 12, file_type: "gcode", original_filename: "part.gcode" })],
        }),
      });

      expect(await screen.findByRole("tab", { name: /Print\s*1/ })).toBeInTheDocument();
    });
  });

  describe("moving between tabs", () => {
    it("preserves the registered Library origin through tab changes", async () => {
      renderDetail({ at: "/?c=parts", libraryOrigin: true });
      await userEvent.click(screen.getByRole("link", { name: "Open model from library" }));
      expect(screen.getByLabelText("Registered library origin")).toHaveTextContent("/?c=parts");

      await userEvent.click(await screen.findByRole("tab", { name: /Files/ }));
      expect(screen.getByLabelText("Registered library origin")).toHaveTextContent("/?c=parts");
      expect(screen.getByLabelText("Current detail location")).toHaveTextContent(
        "return=%2F%3Fc%3Dparts&tab=files",
      );
      await openActions(userEvent.setup());
      await userEvent.click(screen.getByRole("menuitem", { name: "Similar models" }));
      expect(screen.getByLabelText("Registered library origin")).toHaveTextContent("/?c=parts");
    });
    it("restores the Similar tab from a comparison return URL", async () => {
      renderDetail({ at: "/models/1?tab=similar&return_entry=library-position" });

      expect(await screen.findByRole("tab", { name: "Overview" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(await screen.findByRole("button", { name: "Find similar" })).toBeVisible();
    });

    it("preserves the library return context while selecting a tab", async () => {
      renderDetail({ at: "/models/1?return_entry=library-position&collection=parts" });
      await openActions(userEvent.setup());
      await userEvent.click(screen.getByRole("menuitem", { name: "Similar models" }));

      expect(screen.getByLabelText("Current detail location")).toHaveTextContent(
        "/models/1?return_entry=library-position&collection=parts&tab=similar",
      );
      expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("restores the tab when browser history changes the current model URL", async () => {
      renderDetail({ at: "/models/1?tab=similar" });
      await screen.findByRole("button", { name: "Find similar" });
      await userEvent.click(screen.getByRole("button", { name: "Open Files URL" }));
      expect(screen.getByRole("tab", { name: /Files/ })).toHaveAttribute("aria-selected", "true");

      await userEvent.click(screen.getByRole("button", { name: "Previous detail" }));
      expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("uses Overview for an unsupported tab URL", async () => {
      renderDetail({ at: "/models/1?tab=unknown" });

      expect(await screen.findByRole("tab", { name: /Overview/ })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("does not fetch Similar candidates for a view-only model tab URL", async () => {
      const app = renderDetail({
        at: "/models/1?tab=similar",
        model: aModel({ effective_role: "view" }),
        auth: memberSession(),
      });

      expect(await screen.findByRole("tab", { name: /Overview/ })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.queryByRole("tab", { name: /Similar/ })).not.toBeInTheDocument();
      expect(app.requests().some((request) => request.url.includes("similarity/candidates"))).toBe(
        false,
      );
    });

    it("returns from a multi-revision comparison to the initiating print settings control", async () => {
      const user = userEvent.setup();
      renderDetail({
        model: aModel({
          files: [
            aFile({
              id: 21,
              file_type: "gcode",
              original_filename: "one.gcode",
              gcode_revision_number: 1,
            }),
            aFile({
              id: 22,
              file_type: "gcode",
              original_filename: "two.gcode",
              gcode_revision_number: 2,
            }),
          ],
        }),
      });
      await user.click(await screen.findByRole("tab", { name: /^Print/ }));
      await user.click(await screen.findByRole("button", { name: /^Print settings$/ }));
      await user.click(await screen.findByRole("button", { name: "Compare" }));
      await user.click(await screen.findByRole("button", { name: "Back to print settings" }));
      await waitFor(() => expect(screen.getByRole("button", { name: "Compare" })).toHaveFocus());
      expect(screen.getByRole("button", { name: /^Print settings$/ })).toHaveAttribute(
        "aria-current",
        "page",
      );
    });

    it("returns focus to Files after comparing two source Artifacts", async () => {
      const user = userEvent.setup();
      renderDetail({
        at: "/models/1?tab=files",
        model: aModel({
          files: [
            aFile({ id: 21, file_type: "stl", original_filename: "first.stl" }),
            aFile({ id: 22, file_type: "stl", original_filename: "second.stl", version: 2 }),
          ],
        }),
      });
      const compare = await screen.findByRole("button", {
        name: /^Compare source files$/,
      });
      await user.click(compare);
      expect(screen.getByRole("tab", { name: /^Files/ })).toHaveAttribute("aria-selected", "true");
      expect(await screen.findByRole("heading", { name: /^Compare source files$/ })).toBeVisible();
      await user.click(screen.getByRole("button", { name: /^Back to files$/ }));
      await waitFor(() =>
        expect(screen.getByRole("button", { name: /^Compare source files$/ })).toHaveFocus(),
      );
    });

    it("selects the tab the user chose", async () => {
      const user = userEvent.setup();
      renderDetail();
      await screen.findByText("Benchy");

      await user.click(screen.getByRole("tab", { name: /Files/ }));

      expect(screen.getByRole("tab", { name: /Files/ })).toHaveAttribute("aria-selected", "true");
    });

    it("shows the chosen tab's contents", async () => {
      const user = userEvent.setup();
      renderDetail();
      await screen.findByText("Benchy");

      await user.click(screen.getByRole("tab", { name: /^Print/ }));
      await user.click(screen.getByRole("button", { name: /^Print settings$/ }));

      expect(screen.getByRole("button", { name: /^Print settings$/ })).toHaveAttribute(
        "aria-current",
        "page",
      );
    });

    it("leaves the previous tab unselected", async () => {
      const user = userEvent.setup();
      renderDetail();
      await screen.findByText("Benchy");

      await user.click(screen.getByRole("tab", { name: /Files/ }));

      expect(screen.getByRole("tab", { name: /Overview/ })).toHaveAttribute(
        "aria-selected",
        "false",
      );
    });
  });

  describe("who may see the print history", () => {
    it("offers it to someone who can see printers", async () => {
      renderDetail();

      expect(await screen.findByRole("tab", { name: /Activity/ })).toBeInTheDocument();
    });

    it("withholds it from someone who cannot", async () => {
      renderDetail({ auth: memberSession() });

      await screen.findByText("Benchy");
      expect(screen.queryByRole("tab", { name: /Activity/ })).toBeNull();
    });

    it("asks for no print history on that user's behalf", async () => {
      // The tab is about printers; fetching its contents for someone who may not
      // see printers is a request that answers 403 on every page load.
      const { requests } = renderDetail({ auth: memberSession() });

      await screen.findByText("Benchy");
      expect(requests().some((call) => call.url.includes("print-jobs"))).toBe(false);
    });
  });

  describe("favouriting", () => {
    it("stars the model", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        routes: { "PUT /api/v1/models/1/star": json({ model_id: 1, starred: true }) },
      });
      await screen.findByText("Benchy");

      await user.click(screen.getByRole("button", { name: /favorite/i }));

      await waitFor(() =>
        expect(requestsWithMethod("PUT").some((call) => call.url.includes("/star"))).toBe(true),
      );
    });

    it("unstars a model that was starred", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        model: aModel({ starred: true }),
        routes: { "DELETE /api/v1/models/1/star": json(null, 204) },
      });
      await screen.findByText("Benchy");

      await user.click(screen.getByRole("button", { name: /favorite/i }));

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.includes("/star"))).toBe(true),
      );
    });
  });

  describe("editing", () => {
    it.each(["switching Models", "session retirement"])(
      "ignores a save after %s",
      async (event) => {
        const user = userEvent.setup();
        const pending = Promise.withResolvers<Response>();
        const app = renderDetail({
          routes: { "PATCH /api/v1/models/1": () => pending.promise },
        });
        await openEdit(user);
        await user.type(screen.getByRole("textbox", { name: "Name" }), " draft");
        await user.click(screen.getByRole("button", { name: "Save changes" }));
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
        if (event === "switching Models") {
          app.rerender(
            <>
              <ModelDetail model={aModel({ id: 2, name: "Cube", files: [] })} />
              <DetailLocation />
            </>,
          );
          await screen.findByRole("heading", { level: 1, name: "Cube" });
        } else {
          act(() => clearLogin());
        }
        expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull();
        await act(async () => {
          pending.resolve(json(aModel({ name: "Benchy draft", edit_version: 2 })));
          await pending.promise;
        });
        expect(app.client.getQueryData<ModelRead>(queryKeys.model(1))?.name).not.toBe(
          "Benchy draft",
        );
        expect(screen.queryByText("Model updated")).toBeNull();
        expect(screen.queryByRole("heading", { name: "Benchy draft" })).toBeNull();
      },
    );

    it("retains the original draft base after a lost cover reply", async () => {
      const user = userEvent.setup();
      let stored = aModel();
      const versions: (string | null)[] = [];
      const app = renderDetail({
        routes: {
          "PUT /api/v1/models/1/cover": (_url, init) => {
            versions.push(new Headers(init?.headers).get("If-Match"));
            stored = aModel({ has_custom_cover: true, edit_version: 2 });
            throw new TypeError("Failed to fetch");
          },
          "GET /api/v1/models/1": () => json(stored),
          "PATCH /api/v1/models/1": (_url, init) => {
            versions.push(new Headers(init?.headers).get("If-Match"));
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openEdit(user);
      await user.type(screen.getByRole("textbox", { name: "Name" }), " draft");
      await user.click(screen.getByRole("button", { name: "Edit cover" }));
      await user.upload(
        await screen.findByLabelText("Upload image"),
        new File(["png"], "chosen.png", { type: "image/png" }),
      );
      const cover = within(screen.getByRole("dialog", { name: "Model cover" }));
      expect(await cover.findByText(/The save was not confirmed/)).toBeVisible();
      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.model(1))).toMatchObject({
          has_custom_cover: true,
          edit_version: 2,
        }),
      );
      await user.click(cover.getByRole("button", { name: "Close" }));
      await user.click(await screen.findByRole("button", { name: "Save changes" }));

      expect(await screen.findByText(/This item changed elsewhere/)).toBeVisible();
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy draft");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Review latest version" })).toBeEnabled();
      const original = '"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"';
      expect(versions).toEqual([original, original]);
    });

    it("ignores a cover receipt after closing the cover editor", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      let version: string | null = null;
      const app = renderDetail({
        routes: {
          "PUT /api/v1/models/1/cover": () => pending.promise,
          "PATCH /api/v1/models/1": (_url, init) => {
            version = new Headers(init?.headers).get("If-Match");
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Edit cover" }));
      await user.upload(
        await screen.findByLabelText("Upload image"),
        new File(["png"], "chosen.png", { type: "image/png" }),
      );
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
      await user.click(
        within(screen.getByRole("dialog", { name: "Model cover" })).getByRole("button", {
          name: "Close",
        }),
      );
      await act(async () => {
        pending.resolve(json(aModel({ has_custom_cover: true, edit_version: 2 })));
        await pending.promise;
      });
      await user.click(await screen.findByRole("button", { name: "Save changes" }));
      expect(await screen.findByText(/This item changed elsewhere/)).toBeVisible();
      expect(version).toBe('"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"');
      expect(app.client.getQueryData(queryKeys.model(1))).toMatchObject({
        has_custom_cover: false,
      });
    });

    it.each([
      { label: "for another Model", current: aModel(), reply: aModel({ id: 2, edit_version: 2 }) },
      {
        label: "overtaken by a newer version",
        current: aModel({ edit_version: 3 }),
        reply: aModel({ edit_version: 2 }),
      },
      {
        label: "overtaken by a new history",
        current: aModel({ edit_epoch: "b".repeat(32) }),
        reply: aModel({ edit_version: 2 }),
      },
    ])("ignores a review $label", async ({ current, reply }) => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": () => pending.promise,
        },
      });
      await openEdit(user);
      await user.type(screen.getByRole("textbox", { name: "Name" }), " draft");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      act(() => app.client.setQueryData(queryKeys.model(1), current));
      await act(async () => {
        pending.resolve(json(reply));
        await pending.promise;
      });
      expect(screen.queryByRole("dialog", { name: "Latest saved version" })).toBeNull();
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy draft");
      expect(screen.getByRole("button", { name: "Review latest version" })).toBeEnabled();
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("withdraws an open review when a newer version arrives", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ edit_version: 2 })),
        },
      });
      await openEdit(user);
      await user.type(screen.getByRole("textbox", { name: "Name" }), " draft");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });

      const newer = aModel({ edit_version: 3, name: "Current name" });
      act(() => app.client.setQueryData(queryKeys.model(1), newer));
      expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue("Benchy draft");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      app.route({ "GET /api/v1/models/1": json(newer) });
      await user.click(screen.getByRole("button", { name: "Review latest version" }));
      const review = await screen.findByRole("dialog", { name: "Latest saved version" });
      expect(within(review).getByText("Current name")).toBeVisible();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("ignores a late tag after reopening the drawer", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const app = renderDetail({ routes: { "POST /api/v1/tags": () => pending.promise } });
      await openEdit(user);
      await user.type(screen.getByRole("combobox", { name: "Model tags" }), "Fresh");
      await user.click(screen.getByRole("option", { name: /Create "Fresh"/ }));
      expect(
        app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/tags")),
      ).toHaveLength(1);
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      await openEdit(user);
      await act(async () => {
        pending.resolve(json(aTag({ name: "Fresh", slug: "fresh" })));
        await pending.promise;
      });
      expect(screen.queryByRole("button", { name: "Remove Fresh" })).toBeNull();
    });

    it("preserves a Model draft on edit conflict", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ name: "Other editor", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.clear(screen.getByRole("textbox", { name: "Name" }));
      await user.type(screen.getByRole("textbox", { name: "Name" }), "My draft");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(
        await screen.findByText(
          "This item changed elsewhere. Your draft has been kept. Review the latest version before saving again.",
        ),
      ).toBeVisible();
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("My draft");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      await user.click(screen.getByRole("button", { name: "Review latest version" }));
      expect(await screen.findByRole("dialog", { name: "Latest saved version" })).toHaveTextContent(
        "Other editor",
      );
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("locks the review until the retried save settles", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ name: "Other editor", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      const dialog = await screen.findByRole("dialog", { name: "Latest saved version" });
      const pending = Promise.withResolvers<Response>();
      app.route({ "PATCH /api/v1/models/1": () => pending.promise });
      await user.click(
        within(dialog).getByRole("button", { name: "Save my draft against this version" }),
      );

      const actions = ["Keep my draft", "Use latest version", "Close"].map((name) =>
        within(dialog).getByRole("button", { name }),
      );
      for (const action of actions) expect(action).toBeDisabled();
      await user.keyboard("{Escape}");
      expect(dialog).toBeVisible();
      await act(async () => {
        pending.resolve(json({ detail: "refused" }, 400));
        await pending.promise;
      });
      for (const action of actions) expect(action).toBeEnabled();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(2);
    });

    it("saves a retained Model draft only after explicit version review", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(
            aModel({
              name: "Other editor",
              edit_epoch: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
              edit_version: 7,
            }),
          ),
        },
      });
      await openEdit(user);
      await user.clear(screen.getByRole("textbox", { name: "Name" }));
      await user.type(screen.getByRole("textbox", { name: "Name" }), "My draft");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });
      let version: string | null = null;
      app.route({
        "PATCH /api/v1/models/1": (_url, init) => {
          version = new Headers(init?.headers).get("If-Match");
          return json(
            aModel({
              name: "My draft",
              edit_epoch: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
              edit_version: 8,
            }),
          );
        },
      });

      await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));

      expect(await screen.findByText("My draft")).toBeVisible();
      expect(version).toBe('"model-1-ebbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-v7"');
      expect(app.requestsWithMethod("PATCH")).toHaveLength(2);
    });

    it("says a drawer cover change saves separately from Save changes", async () => {
      const user = userEvent.setup();
      renderDetail();
      await openEdit(user);

      expect(screen.getByRole("button", { name: "Edit cover" })).toHaveAccessibleDescription(
        "Cover changes save right away, separately from Save changes.",
      );
    });

    it("saves the draft after a cover chosen from the drawer", async () => {
      const user = userEvent.setup();
      let version: string | null = null;
      const app = renderDetail({
        routes: {
          "PUT /api/v1/models/1/cover": json(aModel({ has_custom_cover: true, edit_version: 2 })),
          "PATCH /api/v1/models/1": (_url, init) => {
            version = new Headers(init?.headers).get("If-Match");
            return version === '"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v2"'
              ? json(aModel({ name: "My draft", has_custom_cover: true, edit_version: 3 }))
              : json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openEdit(user);
      await user.clear(screen.getByRole("textbox", { name: "Name" }));
      await user.type(screen.getByRole("textbox", { name: "Name" }), "My draft");
      await user.click(screen.getByRole("button", { name: "Edit cover" }));
      await user.upload(
        await screen.findByLabelText("Upload image"),
        new File(["png"], "chosen.png", { type: "image/png" }),
      );
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Model cover" })).not.toBeInTheDocument(),
      );

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByRole("heading", { level: 1, name: "My draft" })).toBeVisible();
      expect(version).toBe('"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v2"');
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toMatchObject({
        name: "My draft",
      });
      expect(screen.queryByText(/This item changed elsewhere/)).not.toBeInTheDocument();
    });

    it("still reports an edit carried in by the cover receipt", async () => {
      const user = userEvent.setup();
      const headers: string[] = [];
      renderDetail({
        routes: {
          "PUT /api/v1/models/1/cover": json(
            aModel({ has_custom_cover: true, description: "Remote description", edit_version: 3 }),
          ),
          "PATCH /api/v1/models/1": (_url, init) => {
            headers.push(new Headers(init?.headers).get("If-Match") ?? "missing");
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Edit cover" }));
      await user.upload(
        await screen.findByLabelText("Upload image"),
        new File(["png"], "chosen.png", { type: "image/png" }),
      );
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Model cover" })).not.toBeInTheDocument(),
      );

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText(/This item changed elsewhere/)).toBeVisible();
      expect(headers).toEqual(['"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
    });

    it("still reports an edit made elsewhere before the drawer's cover change", async () => {
      const user = userEvent.setup();
      const headers: string[] = [];
      const app = renderDetail({
        routes: {
          "PUT /api/v1/models/1/cover": json(aModel({ has_custom_cover: true, edit_version: 5 })),
          "PATCH /api/v1/models/1": (_url, init) => {
            headers.push(new Headers(init?.headers).get("If-Match") ?? "missing");
            return json({ detail: "edit_conflict" }, 412);
          },
        },
      });
      await openEdit(user);
      act(() =>
        app.client.setQueryData(
          queryKeys.model(1),
          aModel({ description: "Remote description", edit_version: 4 }),
        ),
      );
      await user.click(screen.getByRole("button", { name: "Edit cover" }));
      await user.upload(
        await screen.findByLabelText("Upload image"),
        new File(["png"], "chosen.png", { type: "image/png" }),
      );
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Model cover" })).not.toBeInTheDocument(),
      );

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText(/This item changed elsewhere/)).toBeVisible();
      expect(headers).toEqual(['"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
    });

    it("replaces a Model draft with the reviewed version", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ name: "Other editor", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });

      await user.click(screen.getByRole("button", { name: "Use latest version" }));

      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Other editor");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("keeps a conflicted Model draft when review is dismissed", async () => {
      const user = userEvent.setup();
      renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ name: "Other editor", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });

      await user.click(screen.getByRole("button", { name: "Keep my draft" }));

      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    });

    it("requires another review when a reviewed version becomes stale", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ name: "Other editor", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });

      await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));

      await waitFor(() =>
        expect(
          screen.queryByRole("dialog", { name: "Latest saved version" }),
        ).not.toBeInTheDocument(),
      );
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(2);
    });

    it("prevents retry after review reveals lost edit access", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/models/1": json(aModel({ effective_role: "view", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });

      expect(
        screen.getByRole("button", { name: "Save my draft against this version" }),
      ).toBeDisabled();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("offers direct tag editing in the overview", async () => {
      renderDetail();

      expect(await screen.findByRole("button", { name: "Add tags to Benchy" })).toBeVisible();
    });

    it("offers editing to someone with write access", async () => {
      renderDetail();

      await screen.findByText("Benchy");
      expect(screen.getByRole("tab", { name: /^Print/ })).toBeInTheDocument();
    });

    it("keeps a view-only user out of destructive actions", async () => {
      renderDetail({ model: aModel({ effective_role: "view" }), auth: memberSession() });

      await screen.findByText("Benchy");
      expect(screen.queryByRole("button", { name: /Delete model/i })).toBeNull();
    });

    it("opens the form on the details the model already has", async () => {
      // An edit form that starts blank is a form that erases whatever the user
      // does not retype.
      const user = userEvent.setup();
      renderDetail();
      await openEdit(user);

      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy");
    });

    it("saves the name the user typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        routes: { "PATCH /api/v1/models/1": json(aModel({ name: "Benchy v2", edit_version: 2 })) },
      });
      await openEdit(user);
      const name = screen.getByRole("textbox", { name: "Name" });
      await user.clear(name);
      await user.type(name, "Benchy v2");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          name: "Benchy v2",
        }),
      );
    });

    it("refuses an empty model name", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail();
      await openEdit(user);

      await user.clear(screen.getByRole("textbox", { name: "Name" }));

      expect(screen.getByRole("textbox", { name: "Name" })).toHaveAttribute("aria-invalid", "true");
      expect(screen.getByText("Model name is required.")).toBeVisible();
      expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("shows the saved model without a reload", async () => {
      // The page owns the model it was handed, so a save that only reaches the
      // server leaves the user looking at the old values.
      const user = userEvent.setup();
      renderDetail({
        routes: { "PATCH /api/v1/models/1": json(aModel({ name: "Benchy v2", edit_version: 2 })) },
      });
      await openEdit(user);
      const name = screen.getByRole("textbox", { name: "Name" });
      await user.clear(name);
      await user.type(name, "Benchy v2");

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText("Benchy v2")).toBeInTheDocument();
    });

    it("adds a description without submitting the rest of the model", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        model: aModel({ description: null }),
        routes: {
          "PATCH /api/v1/models/1": json(aModel({ description: "An assembly", edit_version: 2 })),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Add description" }));
      const dialog = within(screen.getByRole("dialog", { name: "Add description" }));
      expect(dialog.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
      const field = dialog.getByRole("textbox", { name: "Description" });
      expect(field).toHaveFocus();
      const save = dialog.getByRole("button", { name: "Save changes" });
      await user.type(field, "  ");
      expect(save).toBeDisabled();
      await user.type(field, "An assembly");
      await user.click(save);

      expect(await screen.findByText("An assembly")).toBeInTheDocument();
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({
        description: "An assembly",
      });
    });

    it("clears a description the user emptied", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        model: aModel({ description: "Previous description" }),
        routes: {
          "PATCH /api/v1/models/1": json(aModel({ description: null, edit_version: 2 })),
        },
      });
      await openEdit(user);

      await user.clear(screen.getByPlaceholderText("Optional description"));
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toHaveProperty(
        "description",
        null,
      );
    });

    it("clears all Model tags", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        model: aModel({ tags: ["old-tag"] }),
        routes: {
          "PATCH /api/v1/models/1": json(aModel({ tags: [], edit_version: 2 })),
        },
      });
      await openEdit(user);

      await user.click(screen.getByPlaceholderText("Search or create — press Enter"));
      await user.keyboard("{Backspace}");
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toHaveProperty("tags", []);
    });

    it.each(["transport", "server"] as const)(
      "blocks another Model write after an unconfirmed response (%s)",
      async (failure) => {
        const user = userEvent.setup();
        const failures = {
          transport: () => {
            throw new TypeError("Failed to fetch");
          },
          server: () => json({ detail: "unavailable" }, 503),
        };
        const app = renderDetail({ routes: { "PATCH /api/v1/models/1": failures[failure] } });
        await openEdit(user);

        await user.click(screen.getByRole("button", { name: "Save changes" }));

        expect(
          await screen.findByText(
            "The save was not confirmed. Review the latest version before retrying.",
          ),
        ).toBeVisible();
        expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
        expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy");
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      },
    );

    it("keeps an unconfirmed draft blocked when review fails", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        model: aModel({ files: [] }),
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "unavailable" }, 503),
          "GET /api/v1/models/1": json({ detail: "unavailable" }, 503),
        },
      });
      await openEdit(user);
      const editor = within(screen.getByRole("dialog", { name: "Edit Model details" }));
      const name = editor.getByRole("textbox", { name: "Name" });
      await user.click(name);
      await user.paste(" draft");
      await user.click(editor.getByRole("button", { name: "Save changes" }));

      const review = await editor.findByRole("button", { name: "Review latest version" });
      const reads = () =>
        app.requestsWithMethod("GET").filter(({ url }) => url === "/api/v1/models/1");
      await waitFor(() => expect(reads()).toHaveLength(1));
      await user.click(review);
      await waitFor(() => {
        expect(review).toBeInTheDocument();
        expect(review).toBeEnabled();
      });

      expect(editor.getByRole("button", { name: "Save changes" })).toBeDisabled();
      expect(editor.getByRole("textbox", { name: "Name" })).toHaveValue("Benchy draft");
      expect(reads()).toHaveLength(2);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("adopts the reviewed result of an unconfirmed save without rewriting", async () => {
      const user = userEvent.setup();
      const app = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json({ detail: "unavailable" }, 503),
          "GET /api/v1/models/1": json(aModel({ name: "Saved draft", edit_version: 7 })),
        },
      });
      await openEdit(user);
      await user.clear(screen.getByRole("textbox", { name: "Name" }));
      await user.type(screen.getByRole("textbox", { name: "Name" }), "Saved draft");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      await screen.findByRole("dialog", { name: "Latest saved version" });

      await user.click(screen.getByRole("button", { name: "Use latest version" }));

      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      expect(app.client.getQueryData<ModelRead>(queryKeys.model(1))).toMatchObject({
        name: "Saved draft",
        edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        edit_version: 7,
      });
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Saved draft");
    });

    it("clears a source URL the user emptied", async () => {
      // An empty string here has to travel as null: `undefined` would leave the
      // old link in place, so the field would silently refuse to be cleared.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        model: aModel({ source_url: "https://example.test/thing" }),
        routes: { "PATCH /api/v1/models/1": json(aModel({ source_url: null })) },
      });
      await openEdit(user);

      await user.clear(screen.getByPlaceholderText("https://www.printables.com/model/..."));
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          source_url: null,
        }),
      );
    });

    it("sends the root collection when the user chooses None", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        routes: {
          "PATCH /api/v1/models/1": json(aModel({ collection: null, collection_id: null })),
        },
      });
      await openEdit(user);

      await user.click(screen.getByRole("button", { name: "Parts" }));
      await user.click(screen.getByRole("option", { name: "None" }));
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          collection: "",
        }),
      );
    });

    it("carries the source URL the user typed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        routes: { "PATCH /api/v1/models/1": json(aModel()) },
      });
      await openEdit(user);

      await user.type(
        screen.getByPlaceholderText("https://www.printables.com/model/..."),
        "https://example.test/thing",
      );
      await user.click(screen.getByRole("button", { name: "Save changes" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PATCH").at(-1)?.body ?? "{}")).toMatchObject({
          source_url: "https://example.test/thing",
        }),
      );
    });

    it("leaves the model alone when the edit is abandoned", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail();
      await openEdit(user);
      const name = screen.getByRole("textbox", { name: "Name" });
      await user.clear(name);
      await user.type(name, "Something else");

      await user.click(screen.getByRole("button", { name: "Cancel" }));

      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("keeps the form open when the save is refused", async () => {
      // Closing on failure throws away everything the user just typed.
      const user = userEvent.setup();
      renderDetail({
        routes: { "PATCH /api/v1/models/1": json({ detail: "name_taken" }, 409) },
      });
      await openEdit(user);

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByRole("textbox", { name: "Name" })).toBeInTheDocument();
    });
  });

  describe("deleting the model", () => {
    it("asks before deleting", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail();
      await openActions(user);

      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("says the model goes to the trash rather than away", async () => {
      // "Delete" reads as permanent; the retention window is the difference
      // between a mistake and a loss.
      const user = userEvent.setup();
      renderDetail();
      await openActions(user);

      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      expect(
        await screen.findByText(
          "This will move the model to trash. Files will be permanently removed after the retention period.",
        ),
      ).toBeInTheDocument();
    });

    it("names the multipart sets that lose a part", async () => {
      const user = userEvent.setup();
      renderDetail({
        routes: {
          "POST /api/v1/models/batch/trash-impact": json({
            multipart_models: [
              {
                id: 4,
                name: "Drawer",
                part_count: 5,
                available_part_count: 5,
                remaining_part_count: 4,
              },
            ],
          }),
        },
      });
      await openActions(user);

      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      const dialog = await screen.findByRole("dialog");
      expect(await within(dialog).findByText("Drawer")).toBeVisible();
    });

    it("cannot delete the model before the multipart sets are known", async () => {
      const user = userEvent.setup();
      const impact = Promise.withResolvers<Response>();
      const { requestsWithMethod } = renderDetail({
        routes: {
          "POST /api/v1/models/batch/trash-impact": () => impact.promise,
          "DELETE /api/v1/models/1": json(null, 204),
        },
      });
      await openActions(user);
      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));
      const dialog = await screen.findByRole("dialog");

      await user.click(within(dialog).getByRole("button", { name: "Delete" }));

      expect(requestsWithMethod("DELETE")).toEqual([]);
      expect(within(dialog).getByRole("button", { name: "Delete" })).toBeDisabled();
    });

    it("deletes the model once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDetail({
        routes: { "DELETE /api/v1/models/1": json(null, 204) },
      });
      await openActions(user);
      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
      );

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.endsWith("/models/1"))).toBe(
          true,
        ),
      );
    });

    it.each([
      { label: "collection", collection: "parts/tools", expected: "/?c=parts%2Ftools" },
      { label: "root", collection: null, expected: "/" },
    ])("returns to the deleted Model $label destination", async ({ collection, expected }) => {
      const user = userEvent.setup();
      renderDetail({
        at: "/models/1",
        model: aModel({
          collection,
          collection_id: collection === null ? null : 1,
          collection_label: collection === null ? null : "Tools",
        }),
        routes: { "DELETE /api/v1/models/1": json(null, 204) },
      });
      await openActions(user);
      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
      );

      await waitFor(() =>
        expect(screen.getByLabelText("Current detail location").textContent).toBe(expected),
      );
    });

    it("stays on the page when the delete is refused", async () => {
      // Navigating away from a model that still exists loses the user's place
      // for nothing.
      const user = userEvent.setup();
      renderDetail({
        at: "/models/1",
        routes: { "DELETE /api/v1/models/1": json({ detail: "model_in_use" }, 409) },
      });
      await openActions(user);
      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
      );

      expect(
        await screen.findByText(
          "This request could not be completed. Try again. Error: model_in_use",
        ),
      ).toBeInTheDocument();
      expect(screen.getByLabelText("Current detail location").textContent).toBe("/models/1");
    });
  });

  describe("beside the Library tree", () => {
    it("renames the Model's row with the page", async () => {
      const user = userEvent.setup();
      renderOverServer({ answers: "confirmed" });
      const tree = screen.getByRole("list", { name: "Library tree" });
      await within(tree).findByText("Benchy");

      await user.click(await screen.findByRole("button", { name: "Rename Benchy" }));
      await user.clear(screen.getByRole("textbox", { name: "Model name" }));
      await user.type(screen.getByRole("textbox", { name: "Model name" }), "Boat{Enter}");

      expect(await within(tree).findByText("Boat")).toBeVisible();
      expect(within(tree).queryByText("Benchy")).toBeNull();
    });

    it("drops the row of a deleted Model", async () => {
      const user = userEvent.setup();
      renderOverServer({ answers: "confirmed" });
      const tree = screen.getByRole("list", { name: "Library tree" });
      await within(tree).findByText("Benchy");

      await openActionsFromHeading(user);
      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));
      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
      );

      await waitFor(() => expect(within(tree).queryByText("Benchy")).toBeNull());
    });
  });

  describe("a save whose answer is lost", () => {
    const onPage = (text: string) =>
      screen.queryAllByText(text, { ignore: "textarea, [role='dialog'] *" });
    type User = ReturnType<typeof userEvent.setup>;

    it.each([
      {
        field: "name",
        edit: async (user: User) => {
          await user.clear(screen.getByRole("textbox", { name: "Name" }));
          await user.type(screen.getByRole("textbox", { name: "Name" }), "Boat");
        },
        before: "Benchy",
        after: "Boat",
      },
      {
        field: "description",
        edit: async (user: User) => {
          await user.clear(screen.getByRole("textbox", { name: "Description" }));
          await user.type(screen.getByRole("textbox", { name: "Description" }), "New words");
        },
        before: "Old words",
        after: "New words",
      },
    ])("shows the stored $field beside its draft", async ({ edit, before, after }) => {
      const user = userEvent.setup();
      const app = renderOverServer({ answers: "lost" });
      await openEdit(user);
      await edit(user);

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText(/The save was not confirmed/)).toBeVisible();
      await waitFor(() => expect(onPage(after)).not.toHaveLength(0));
      expect(onPage(before)).toHaveLength(0);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("shows the stored collection beside its draft", async () => {
      const user = userEvent.setup();
      renderOverServer({ answers: "lost" });
      await openEdit(user);
      await user.click(screen.getByRole("button", { name: "Parts" }));
      await user.click(screen.getByRole("option", { name: "None" }));

      await user.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText(/The save was not confirmed/)).toBeVisible();
      await waitFor(() =>
        expect(screen.queryByRole("link", { name: "Parts", hidden: true })).toBeNull(),
      );
    });

    it("reads the stored tags for the page", async () => {
      const user = userEvent.setup();
      const app = renderOverServer({ answers: "lost" });
      await user.click(await screen.findByRole("button", { name: "Add tags to Benchy" }));

      await user.type(await screen.findByPlaceholderText("Type a tag name…"), "boats{Enter}");

      expect(await screen.findByText(/The save was not confirmed/)).toBeVisible();
      await waitFor(() =>
        expect(app.client.getQueryData<ModelRead>(queryKeys.model(1))?.tags).toEqual(["boats"]),
      );
    });

    it("shows the stored favorite as unconfirmed", async () => {
      const user = userEvent.setup();
      renderOverServer({ answers: "lost" });

      await user.click(await screen.findByRole("button", { name: "Add Benchy to favorites" }));

      expect((await screen.findAllByText(/The save was not confirmed/))[0]).toBeVisible();
      expect(
        await screen.findByRole("button", { name: "Remove Benchy from favorites" }),
      ).toBeVisible();
    });

    it("says a deletion was not confirmed", async () => {
      const user = userEvent.setup();
      renderOverServer({ answers: "lost" });
      const tree = screen.getByRole("list", { name: "Library tree" });
      await within(tree).findByText("Benchy");
      await openActionsFromHeading(user);
      await user.click(screen.getByRole("menuitem", { name: /Delete model/ }));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
      );

      expect((await screen.findAllByText(/The save was not confirmed/))[0]).toBeVisible();
      await waitFor(() => expect(within(tree).queryByText("Benchy")).toBeNull());
    });
  });

  describe("sharing", () => {
    it("opens the share dialog", async () => {
      const user = userEvent.setup();
      renderDetail();
      await openActions(user);
      await user.click(await screen.findByRole("menuitem", { name: "Share" }));

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("offers no sharing to a view-only user", async () => {
      // A share link hands the model to anybody holding it, which is more than
      // the viewer's own grant.
      renderDetail({ model: aModel({ effective_role: "view" }), auth: memberSession() });

      await openActions(userEvent.setup());
      expect(await screen.findByRole("menuitem", { name: "Share" })).toBeDisabled();
    });
  });
  describe("resizing the details panel", () => {
    beforeEach(() => {
      vi.stubGlobal("innerWidth", 1920);
    });
    /** The drag handle, which keyboard users reach instead of dragging. */
    async function handle() {
      return screen.findByRole("separator", { name: "Resize details panel" });
    }

    it("widens the panel with the left arrow", async () => {
      // The panel holds the settings table, unreadably narrow on a laptop at
      // the default width — and dragging is not available to keyboard users.
      const user = userEvent.setup();
      renderDetail();
      const bar = await handle();
      const before = Number(bar.getAttribute("aria-valuenow"));

      bar.focus();
      await user.keyboard("{ArrowLeft}");

      expect(Number(bar.getAttribute("aria-valuenow"))).toBeGreaterThan(before);
    });

    it("narrows it with the right arrow", async () => {
      const user = userEvent.setup();
      renderDetail();
      const bar = await handle();
      bar.focus();
      await user.keyboard("{ArrowLeft}");
      const before = Number(bar.getAttribute("aria-valuenow"));

      await user.keyboard("{ArrowRight}");

      expect(Number(bar.getAttribute("aria-valuenow"))).toBeLessThan(before);
    });

    it("goes to the narrowest width with Home", async () => {
      const user = userEvent.setup();
      renderDetail();
      const bar = await handle();

      bar.focus();
      await user.keyboard("{Home}");

      expect(bar.getAttribute("aria-valuenow")).toBe(bar.getAttribute("aria-valuemin"));
    });

    it("goes as wide as the window allows with End", async () => {
      // The stated maximum is a preference, not a promise: the panel is still
      // clamped to the viewport, or it would push the model out of view.
      const user = userEvent.setup();
      renderDetail();
      const bar = await handle();
      const before = Number(bar.getAttribute("aria-valuenow"));

      bar.focus();
      await user.keyboard("{End}");

      expect(Number(bar.getAttribute("aria-valuenow"))).toBeGreaterThan(before);
    });

    it("returns to the default width on a double-click", async () => {
      // Dragging to an unusable width is easy; dragging back from one is not.
      const user = userEvent.setup();
      renderDetail();
      const bar = await handle();
      bar.focus();
      const defaultWidth = bar.getAttribute("aria-valuenow");
      await user.keyboard("{End}");
      expect(bar.getAttribute("aria-valuenow")).not.toBe(defaultWidth);

      await user.dblClick(bar);

      expect(bar.getAttribute("aria-valuenow")).toBe(defaultWidth);
    });

    it("leaves a key that means something else alone", async () => {
      // Swallowing every keystroke would trap a keyboard user on the handle.
      const user = userEvent.setup();
      renderDetail();
      const bar = await handle();
      const before = bar.getAttribute("aria-valuenow");

      bar.focus();
      await user.keyboard("{Tab}");

      expect(bar.getAttribute("aria-valuenow")).toBe(before);
    });
  });

  describe("details keyboard ownership", () => {
    it.each([{ isComposing: true }, { repeat: true }, { shiftKey: true }])(
      "ignores modified B during an excluded key event: %j",
      async (extra) => {
        renderDetail();
        const details = await screen.findByTestId("model-detail-sidebar");
        fireEvent.keyDown(window, {
          key: "b",
          code: "KeyB",
          ctrlKey: true,
          altKey: true,
          ...extra,
        });
        expect(details).toBeVisible();
      },
    );

    it("keeps the details panel visible while editing a modal draft", async () => {
      const user = userEvent.setup();
      renderDetail();
      await openEdit(user);
      fireEvent.keyDown(screen.getByRole("textbox", { name: "Name" }), {
        key: "b",
        code: "KeyB",
        ctrlKey: true,
        altKey: true,
      });
      expect(screen.getByTestId("model-detail-sidebar")).toBeVisible();
      expect(screen.getByRole("textbox", { name: "Name" })).toBeVisible();
    });
  });

  describe("adding a revision", () => {
    it("opens the upload dialog from the revisions tab", async () => {
      const user = userEvent.setup();
      renderDetail({
        model: aModel({
          files: [aFile({ id: 12, file_type: "gcode", original_filename: "part.gcode" })],
        }),
      });
      await screen.findByText("Benchy");
      await user.click(screen.getByRole("tab", { name: /Print/ }));

      await user.click(await screen.findByRole("button", { name: "Add revision" }));

      expect(await screen.findByText("Add G-code revision")).toBeInTheDocument();
    });

    it("opens no upload dialog for somebody who may only read", async () => {
      // The revision would 403 on save; refusing at the dialog is the difference
      // between "you cannot" and a form that throws away what was typed.
      const user = userEvent.setup();
      renderDetail({
        model: aModel({
          effective_role: "view",
          files: [aFile({ id: 12, file_type: "gcode", original_filename: "part.gcode" })],
        }),
        auth: memberSession(),
      });
      await screen.findByText("Benchy");
      await user.click(screen.getByRole("tab", { name: /Print/ }));

      await user.click(await screen.findByRole("button", { name: "Add revision" }));

      expect(screen.queryByText("Add G-code revision")).toBeNull();
    });
  });
});

describe("ModelDetail file hashes", () => {
  it("keeps the source hash behind the Files row menu", async () => {
    const user = userEvent.setup();
    renderDetail();
    await user.click(await screen.findByRole("tab", { name: /Files/ }));
    const hashes = await screen.findByRole("article");
    expect(within(hashes).queryByTitle("a".repeat(64), { exact: true })).not.toBeInTheDocument();
    await user.click(within(hashes).getByRole("button", { name: "Actions for cube.stl" }));
    expect(await screen.findByRole("button", { name: "Copy SHA-256" })).toBeVisible();
  });
});
