/*
 * Two ways to upload, behind one dialog.
 *
 * Files adds one Model with its G-code. Bulk takes Model files, a folder or one
 * archive. Each queues work and closes; an archive's selection is available from
 * Tasks when preparation completes. URL capture belongs to Pending Imports.
 *
 * The submit button is a gate, not a decoration. It stays disabled until the
 * chosen mode actually has its input, and it is disabled outright for a
 * non-superuser with no writable collection — uploading into a collection you
 * cannot write to fails on the server, after the bytes have gone up.
 *
 * `BulkFiles` is separate because each dropped mesh becomes its own model and
 * folders mirror into nested collections. Its list is where a user removes the
 * files they did not mean to include, so it is the last point at which a bulk
 * import can still be corrected.
 */

import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UploadModal, type UploadMode } from "@/components/upload-modal";
import type { BulkItem } from "@/lib/bulk-upload";
import { uiText } from "@/lib/locale";
import { queryKeys } from "@/lib/query-client";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import type { CollectionRead } from "@/types";
import { aCollection, aCollectionNode, aTag } from "@/test-support/factories";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";

const QUEUED = { job_id: "job-1", state: "pending", message: "queued" };

function renderUpload(
  options: RenderAppOptions & {
    onClose?: () => void;
    onUploaded?: () => Promise<void>;
    /** The library the destination picker searches. */
    collections?: CollectionRead[];
    defaultCollection?: string | null;
    initialMode?: UploadMode;
    preloadItems?: BulkItem[];
  } = {},
) {
  const {
    collections = [aCollection()],
    defaultCollection = null,
    seed = [],
    routes = {},
    onClose = vi.fn<() => void>(),
    onUploaded = vi.fn<() => Promise<void>>().mockResolvedValue(undefined),
    initialMode,
    preloadItems,
    ...rest
  } = options;
  const result = renderApp(
    <UploadModal
      open
      onClose={onClose}
      onUploaded={onUploaded}
      defaultCollection={defaultCollection}
      initialMode={initialMode}
      preloadItems={preloadItems}
    />,
    {
      seed: [[queryKeys.tags, [aTag()]], ...seed],
      routes: {
        "GET /api/v1/libraries": json([]),
        ...collectionTreeRoutes(collections),
        "GET /api/v1/tags": json([aTag()]),
        "POST /api/v1/ingest/model": json(QUEUED),
        "POST /api/v1/ingest/orca": json(QUEUED),
        "POST /api/v1/inbox": json({ id: 3, state: "review" }),
        "POST /api/v1/ingest/archive/inspect": json({
          job_id: "archive-job-1",
          state: "queued",
        }),
        ...routes,
      },
      ...rest,
    },
  );
  return { ...result, onClose, onUploaded };
}

/** Choose one of the two ways in. */
function mode(name: "Files" | "Bulk") {
  return screen.getByRole("tab", { name: new RegExp(`\\s*${name}\\s*`) });
}

/** The mesh and G-code slots, in the order the dialog renders them. */
function fileInputs(container: HTMLElement) {
  return container.ownerDocument.querySelectorAll<HTMLInputElement>('input[type="file"]');
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("UploadModal", () => {
  it("shows the exact folder name in the destination picker", async () => {
    const user = userEvent.setup();
    const collections = [
      aCollection({ id: 1, name: "Testing", path: "testing" }),
      aCollection({
        id: 2,
        name: "My Parts",
        slug: "my-parts",
        path: "testing/my-parts",
        parent_id: 1,
      }),
    ];
    renderUpload({ collections });

    await user.click(screen.getByRole("button", { name: "Collection" }));
    await user.click(screen.getByRole("option", { name: /Testing\/My Parts/ }));

    expect(screen.getByRole("button", { name: "Collection" })).toHaveTextContent(
      "Testing/My Parts",
    );
    expect(screen.queryByText("testing/my-parts")).toBeNull();
  });

  describe("choosing a way in", () => {
    it("opens on the files tab", async () => {
      renderUpload();

      expect(
        await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo"),
      ).toBeInTheDocument();
    });

    it("names every accepted G-code format", async () => {
      renderUpload();

      expect(await screen.findByText(".gcode .g .gco .bgcode")).toBeInTheDocument();
    });

    it("offers a bulk drop", async () => {
      const user = userEvent.setup();
      renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.click(mode("Bulk"));

      expect(screen.getByRole("button", { name: /Upload to Library/ })).toBeDisabled();
      expect(screen.getByRole("button", { name: /Upload to Library/ })).toHaveAccessibleDescription(
        "Add a Model or G-code file to upload.",
      );
    });

    it("offers an archive import", async () => {
      const user = userEvent.setup();
      renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.click(mode("Bulk"));

      expect(screen.getByText(/\.zip/)).toBeInTheDocument();
    });
  });

  describe("the submit gate", () => {
    it("refuses an empty files upload", async () => {
      renderUpload();

      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");
      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeDisabled();
    });

    it("accepts one archive in Bulk", async () => {
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");
      await user.click(mode("Bulk"));

      await user.upload(fileInputs(container)[0], new File(["x"], "parts.zip"));

      expect(screen.getByRole("button", { name: "Prepare archive" })).toBeEnabled();
    });

    it("refuses everything for a member with nowhere to write", async () => {
      // Uploading into a collection you cannot write to fails on the server,
      // after the bytes have gone up — so the gate is here, before them.
      const user = userEvent.setup();
      const { container } = renderUpload({
        auth: memberSession(),
        collections: [aCollection({ effective_role: "view" })],
      });
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");
      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));

      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeDisabled();
    });
  });

  describe("naming and filing", () => {
    it("offers the collections the user may write to", async () => {
      renderUpload();

      expect(await screen.findByPlaceholderText("Add tags")).toBeInTheDocument();
    });

    it("takes a model name", async () => {
      const user = userEvent.setup();
      renderUpload();

      const name = await screen.findByLabelText("Model name");
      await user.type(name, "Bracket v2");

      expect(name).toHaveValue("Bracket v2");
    });
  });

  describe("uploading files", () => {
    /** The mesh and G-code slots, in the order the dialog renders them. */
    function fileInputs(container: HTMLElement) {
      return container.ownerDocument.querySelectorAll<HTMLInputElement>('input[type="file"]');
    }

    it("accepts a mesh once one is chosen", async () => {
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));

      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeEnabled();
    });

    it("names the model after the file when the user does not", async () => {
      // An untitled upload is findable only by scrolling; the filename is the
      // one name the user already recognises.
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));

      expect(screen.getByLabelText("Model name")).toHaveValue("cube");
    });

    it("accepts a G-code on its own", async () => {
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.upload(fileInputs(container)[1], new File(["x"], "part.gcode"));

      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeEnabled();
    });

    it("accepts binary G-code on its own", async () => {
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.upload(fileInputs(container)[1], new File(["GCDE"], "part.bgcode"));

      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeEnabled();
    });

    it("lets the user take a chosen file back out", async () => {
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");
      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));

      await user.click(screen.getByRole("button", { name: /Remove/ }));

      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeDisabled();
    });

    it("closes once the upload is queued", async () => {
      // The upload runs in the task centre, so holding the dialog open would
      // block the user behind work they can already watch elsewhere.
      const user = userEvent.setup();
      const { container, onClose } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");
      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));

      await user.click(screen.getByRole("button", { name: "Upload to Library" }));

      await waitFor(() => expect(onClose).toHaveBeenCalled());
    });
  });

  describe("tagging the upload", () => {
    /** The picker only lists once there is something to filter by. */
    async function search(user: ReturnType<typeof userEvent.setup>, term: string) {
      await user.type(await screen.findByPlaceholderText("Add tags"), term);
    }

    it("offers a tag that already exists", async () => {
      const user = userEvent.setup();
      renderUpload();

      await search(user, "func");

      expect(await screen.findByRole("option", { name: /functional/ })).toBeInTheDocument();
    });

    it("adds a tag the user picks", async () => {
      const user = userEvent.setup();
      renderUpload();
      await search(user, "func");

      await user.click(await screen.findByRole("option", { name: /functional/ }));

      expect(await screen.findByRole("button", { name: "Remove functional" })).toBeInTheDocument();
    });

    it("takes a tag back off", async () => {
      const user = userEvent.setup();
      renderUpload();
      await search(user, "func");
      await user.click(await screen.findByRole("option", { name: /functional/ }));

      await user.click(screen.getByRole("button", { name: "Remove functional" }));

      expect(screen.queryByRole("button", { name: "Remove functional" })).toBeNull();
    });

    it("offers to create a tag that does not exist yet", async () => {
      const user = userEvent.setup();
      renderUpload({ routes: { "POST /api/v1/tags": json(aTag({ id: 9, name: "petg" })) } });

      await search(user, "petg");

      expect(await screen.findByRole("option", { name: /Create/ })).toBeInTheDocument();
    });
  });

  describe("filing the upload", () => {
    it("waits for a saved destination to resolve before submitting", async () => {
      const user = userEvent.setup();
      let resolveLookup!: (response: Response) => void;
      const pendingLookup = new Promise<Response>((resolve) => {
        resolveLookup = resolve;
      });
      const { container } = renderUpload({
        defaultCollection: "parts",
        routes: { "GET /api/v1/collections/lookup": () => pendingLookup },
      });

      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));
      expect(screen.getByRole("button", { name: "Upload to Library" })).toBeDisabled();

      resolveLookup(json({ collection: aCollectionNode(), ancestors: [] }));
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Upload to Library" })).toBeEnabled(),
      );
    });

    it("offers the collections the user may write to", async () => {
      const user = userEvent.setup();
      renderUpload();

      await user.click(await screen.findByRole("button", { name: "Collection" }));

      expect(await screen.findByRole("option", { name: /Parts/ })).toBeInTheDocument();
    });

    it("leaves a read-only collection out of the choices", async () => {
      // Offering one produces an upload that fails on the server after the bytes
      // have gone up.
      const user = userEvent.setup();
      renderUpload({
        collections: [aCollection({ effective_role: "view" })],
      });

      await user.click(await screen.findByRole("button", { name: "Collection" }));

      expect(await screen.findByText("No editable collections.")).toBeInTheDocument();
    });

    it("files the upload in the collection the user chose", async () => {
      const user = userEvent.setup();
      renderUpload();
      await user.click(await screen.findByRole("button", { name: "Collection" }));

      await user.click(await screen.findByRole("option", { name: /Parts/ }));

      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Collection" })).toHaveTextContent("Parts"),
      );
    });
  });

  describe("closing", () => {
    it("tells the caller when the user dismisses it", async () => {
      const user = userEvent.setup();
      const { onClose } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.click(screen.getByRole("button", { name: "Close" }));

      expect(onClose).toHaveBeenCalledTimes(1);
    });
  });
  describe("dropping a file on a slot", () => {
    /** The mesh slot, which is the first drop target the dialog renders. */
    function meshSlot() {
      // The slot is the sibling of its label: the drop handlers live on the box,
      // not on the caption above it.
      return screen.getByText("3D model / resin slice").nextElementSibling!;
    }

    it("takes a mesh dropped on the mesh slot", async () => {
      // Dragging out of a file manager is how most uploads start; requiring the
      // picker turns one gesture into three.
      renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      fireEvent.drop(meshSlot(), {
        dataTransfer: { files: [new File(["x"], "cube.stl")], types: ["Files"] },
      });

      expect(await screen.findByText("cube.stl")).toBeInTheDocument();
    });

    it("refuses a file the slot does not take", async () => {
      // Accepting a G-code into the mesh slot uploads it to the wrong ingester,
      // which loses every slicer setting the file carries.
      renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      fireEvent.drop(meshSlot(), {
        dataTransfer: { files: [new File(["x"], "part.gcode")], types: ["Files"] },
      });

      expect(
        await screen.findByText(/Wrong file type for 3D model \/ resin slice/),
      ).toBeInTheDocument();
    });

    it("takes a sliced archive dropped on the G-code slot", async () => {
      renderUpload();
      const slot = (await screen.findByText("G-code")).nextElementSibling;
      if (!slot) throw new Error("G-code slot missing");

      fireEvent.drop(slot, {
        dataTransfer: { files: [new File(["PK"], "plate.gcode.3mf")], types: ["Files"] },
      });

      expect(await screen.findByText("plate.gcode.3mf")).toBeInTheDocument();
      expect(screen.getByRole("textbox", { name: "Model name" })).toHaveValue("plate");
    });

    it("says what the slot does take", async () => {
      renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      fireEvent.drop(meshSlot(), {
        dataTransfer: { files: [new File(["x"], "part.gcode")], types: ["Files"] },
      });

      expect(await screen.findByText(/Drop a .* file here/)).toBeInTheDocument();
    });

    it("ignores a drop carrying no file at all", async () => {
      // A dragged selection of text produces a drop event with an empty file
      // list, and treating it as a file would clear whatever was chosen.
      const user = userEvent.setup();
      const { container } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");
      await user.upload(fileInputs(container)[0], new File(["x"], "cube.stl"));

      fireEvent.drop(meshSlot(), { dataTransfer: { files: [], types: [] } });

      expect(screen.getByText("cube.stl")).toBeInTheDocument();
    });
  });

  describe("creating a tag while uploading", () => {
    it("creates one the vault does not have yet", async () => {
      // Tagging at upload time is the only moment the user remembers what the
      // model was for; sending them to settings first loses that.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderUpload({
        routes: { "POST /api/v1/tags": json({ id: 9, name: "spares", slug: "spares" }) },
      });
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.type(await screen.findByPlaceholderText("Add tags"), "spares{Enter}");

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          name: "spares",
        }),
      );
    });

    it("selects an existing tag rather than creating a duplicate", async () => {
      // Two tags differing only in case are two tags nobody can tell apart in
      // the filter list.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderUpload();
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.type(await screen.findByPlaceholderText("Add tags"), "Functional{Enter}");

      expect(requestsWithMethod("POST")).toHaveLength(0);
    });

    it("survives a tag the server refused", async () => {
      const user = userEvent.setup();
      renderUpload({
        routes: { "POST /api/v1/tags": json({ detail: "tag_exists" }, 409) },
      });
      await screen.findByText(".stl .3mf .obj .glb .gltf .ply .3dm .fbx .step .dxf .ctb .goo");

      await user.type(await screen.findByPlaceholderText("Add tags"), "spares{Enter}");

      expect(await screen.findByPlaceholderText("Add tags")).toBeInTheDocument();
    });
  });
});

describe("files chosen in Bulk", () => {
  it("leaves out a file that is neither a Model nor a G-code", async () => {
    const user = userEvent.setup({ applyAccept: false });
    const { container } = renderUpload();
    await user.click(mode("Bulk"));

    await user.upload(fileInputs(container)[0], [
      new File(["G28"], "part.gcode"),
      new File(["note"], "notes.txt"),
    ]);

    expect(await screen.findByRole("button", { name: "Remove part.gcode" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Remove notes.txt" })).toBeNull();
    expect(await screen.findByText("Some files skipped")).toBeVisible();
  });
});

describe("a mixed choice in Bulk", () => {
  it("reports skipped files beside the retained G-code", async () => {
    const user = userEvent.setup({ applyAccept: false });
    const { container } = renderUpload();
    await user.click(mode("Bulk"));

    await user.upload(fileInputs(container)[0], [
      new File(["G28"], "part.gcode"),
      new File(["PK"], "pack.zip"),
      new File(["note"], "notes.txt"),
    ]);

    expect(await screen.findByRole("button", { name: "Remove part.gcode" })).toBeVisible();
    expect(await screen.findByText(uiText("uploads.archivesSkipped"))).toBeInTheDocument();
    expect(await screen.findByText(/^1 file ignored/)).toHaveTextContent(".gcode");
    expect(screen.queryByRole("button", { name: "Remove pack.zip" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove notes.txt" })).toBeNull();
  });
});

describe("folder review choice", () => {
  it("keeps every file of a folder dropped on the Library", async () => {
    const names = ["part.stl", "part.gcode", "manual.pdf"];
    renderUpload({
      initialMode: "bulk",
      preloadItems: names.map((name) => ({ file: new File(["x"], name), relPath: "Assembly" })),
    });

    for (const name of names)
      expect(await screen.findByRole("button", { name: `Remove ${name}` })).toBeVisible();
    expect(screen.getByRole("button", { name: "Prepare folder review" })).toBeEnabled();
  });

  it("retains folder auxiliaries before import", async () => {
    renderUpload();
    await userEvent.click(screen.getByRole("tab", { name: /Bulk/ }));
    const files = [
      new File(["mesh"], "part.stl"),
      new File(["guide"], "manual.pdf"),
      new File(["image"], "photo.jpg"),
    ];
    for (const file of files)
      Object.defineProperty(file, "webkitRelativePath", { value: `Assembly/${file.name}` });
    const picker = screen
      .getByRole("dialog")
      .querySelector<HTMLInputElement>("input[webkitdirectory]");
    if (!picker) throw new Error("folder picker missing");
    await userEvent.upload(picker, files);
    expect(screen.getByRole("button", { name: "Remove manual.pdf" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Remove photo.jpg" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Prepare folder review" })).toBeEnabled();
    expect(
      screen.getByRole("radio", { name: "Review grouping and guides before importing" }),
    ).toBeChecked();
  });
  it("explains omitted guides for direct separate imports", async () => {
    renderUpload();
    await userEvent.click(screen.getByRole("tab", { name: /Bulk/ }));
    const file = new File(["mesh"], "part.stl");
    Object.defineProperty(file, "webkitRelativePath", { value: "Assembly/part.stl" });
    const picker = screen
      .getByRole("dialog")
      .querySelector<HTMLInputElement>("input[webkitdirectory]");
    if (!picker) throw new Error("folder picker missing");
    await userEvent.upload(picker, [file]);
    await userEvent.click(screen.getByRole("radio", { name: "Import separate Models directly" }));
    expect(
      screen.getByText(
        "Only Model files will be imported. G-code, images, guides and other files will be omitted.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("list", { name: "Where files will be saved" })).toHaveTextContent(
      "Assembly1 file",
    );
    expect(screen.queryByRole("button", { name: "Prepare folder review" })).toBeNull();
  });
});
