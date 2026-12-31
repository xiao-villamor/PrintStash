/*
 * What the upload dialog does before sending bytes the library already holds, or
 * bytes that are not there at all.
 *
 * Identical bytes are not consent to change the Model that has them: its name and
 * place are shown, a person confirms, and going back keeps every field. The server
 * applies the same rule, so a check that could not be made never blocks an upload.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UploadModal } from "@/components/upload-modal";
import type { ArtifactUploadCreate, KnownFile } from "@/lib/api/artifact-uploads";
import type { BulkItem } from "@/lib/bulk-upload";
import { queryKeys } from "@/lib/query-client";
import { resetTasksForNewSetup, listTasks } from "@/lib/task-center";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { aTag, aVaultConfig } from "@/test-support/factories";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";

function aKnownFile(over: Partial<KnownFile> = {}): KnownFile {
  return {
    sha256: "b".repeat(64),
    state: "live",
    model_id: 42,
    model_name: "Hinge",
    collection_label: "Workshop / Doors",
    original_filename: "hinge-original.stl",
    ...over,
  };
}

const holding =
  (...matches: KnownFile[]): RouteAnswer =>
  (_url, init) => {
    // SAFETY: this route receives JSON serialized by findKnownFiles.
    const asked = JSON.parse(String(init?.body)) as { sha256: string[] };
    return json({
      matches: matches.map((match, index) => ({ ...match, sha256: asked.sha256[index] })),
    });
  };

function renderUpload(
  known: RouteAnswer,
  { files, items }: { files?: File[]; items?: BulkItem[] } = {},
) {
  const created: ArtifactUploadCreate[] = [];
  const onClose = vi.fn<() => void>();
  const view = renderApp(
    <UploadModal
      open
      onClose={onClose}
      onUploaded={async () => {}}
      preloadFiles={files}
      preloadItems={items}
      initialMode={items ? "bulk" : undefined}
    />,
    {
      seed: [[queryKeys.tags, [aTag()]]],
      routes: {
        "GET /api/v1/libraries": json([]),
        "GET /api/v1/config": json(aVaultConfig({ external_libraries_enabled: false })),
        ...collectionTreeRoutes([]),
        "GET /api/v1/tags": json([aTag()]),
        "POST /api/v1/ingest/known-files": known,
        "POST /api/v1/artifact-uploads": (_url, init) => {
          // SAFETY: this route receives JSON serialized by createArtifactUpload.
          created.push(JSON.parse(String(init?.body)) as ArtifactUploadCreate);
          return json({ detail: "file_too_large" }, 413);
        },
      },
    },
  );
  return { ...view, created, onClose };
}

const bulkItem = (name: string, content: string): BulkItem => ({
  file: new File([content], name),
  relPath: "",
});

const submit = () => screen.findByRole("button", { name: "Upload to Library" });

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  resetTasksForNewSetup();
  vi.unstubAllGlobals();
});

describe("UploadModal with bytes the library already holds", () => {
  it("locates the Model before anything is sent", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(holding(aKnownFile()), {
      files: [new File(["mesh"], "copy.stl")],
    });

    await user.click(await submit());

    const review = await screen.findByRole("dialog", { name: "Already in your Library" });
    expect(within(review).getByText("Hinge")).toBeVisible();
    expect(within(review).getByText("Workshop / Doors")).toBeVisible();
    expect(within(review).getByText("copy.stl")).toBeVisible();
    expect(created).toEqual([]);
    expect(listTasks()).toEqual([]);
  });

  it("keeps the form as it was when the person goes back", async () => {
    const user = userEvent.setup();
    const { created, onClose } = renderUpload(holding(aKnownFile()), {
      files: [new File(["mesh"], "copy.stl")],
    });
    await user.type(await screen.findByLabelText("Model name"), "My hinge");
    await user.click(await submit());

    await user.click(await screen.findByRole("button", { name: "Back to upload" }));

    expect(screen.getByLabelText("Model name")).toHaveValue("My hinge");
    expect(screen.getByText("copy.stl")).toBeVisible();
    expect(await submit()).toBeEnabled();
    expect(created).toEqual([]);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("uses the existing Model only once confirmed", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(holding(aKnownFile()), {
      files: [new File(["mesh"], "copy.stl")],
    });
    await user.click(await submit());

    await user.click(await screen.findByRole("button", { name: "Use existing Model" }));

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ existing_model_id: 42, restore_existing: false });
  });

  it("restores from the Trash only once confirmed", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(holding(aKnownFile({ state: "model_trashed" })), {
      files: [new File(["mesh"], "copy.3mf")],
    });
    await user.click(await submit());
    const review = await screen.findByRole("dialog", { name: "Already in your Library" });
    expect(within(review).getByText("Model in the Trash")).toBeVisible();
    expect(within(review).getByText("Workshop / Doors")).toBeVisible();

    await user.click(within(review).getByRole("button", { name: "Restore and use" }));

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ existing_model_id: 42, restore_existing: true });
  });

  it("uploads new bytes without asking", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(json({ matches: [] }), {
      files: [new File(["mesh"], "new.stl")],
    });

    await user.click(await submit());

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).not.toHaveProperty("existing_model_id");
  });

  it("uploads without the check when it cannot be made", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(json({ detail: "unavailable" }, 503), {
      files: [new File(["mesh"], "new.stl")],
    });

    await user.click(await submit());

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).not.toHaveProperty("existing_model_id");
  });

  it("sends one upload for a double click", async () => {
    const answer = Promise.withResolvers<Response>();
    const { created } = renderUpload(() => answer.promise, {
      files: [new File(["mesh"], "new.stl")],
    });
    const button = await submit();

    button.click();
    button.click();
    answer.resolve(json({ matches: [] }));

    await waitFor(() => expect(created).toHaveLength(1));
    expect(listTasks()).toHaveLength(1);
  });

  it("does not ask about a G-code that belongs to another Model", async () => {
    const user = userEvent.setup();
    const gcodeElsewhere: RouteAnswer = (_url, init) => {
      // SAFETY: this route receives JSON serialized by findKnownFiles.
      const asked = JSON.parse(String(init?.body)) as { sha256: string[] };
      return json({ matches: [aKnownFile({ sha256: asked.sha256[1] })] });
    };
    const { created } = renderUpload(gcodeElsewhere, {
      files: [new File(["mesh"], "new.stl"), new File(["G28"], "new.gcode")],
    });

    await user.click(await submit());

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0].filename).toBe("new.stl");
  });
});

describe("UploadModal bulk uploads the library partly holds", () => {
  const items = [bulkItem("known.stl", "known"), bulkItem("fresh.stl", "fresh")];

  it("uploads only the new files when asked", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(holding(aKnownFile()), { items });
    await user.click(await screen.findByRole("button", { name: "Upload 2 models" }));

    await user.click(await screen.findByRole("button", { name: "Upload only the new files" }));

    await waitFor(() => expect(created.map((request) => request.filename)).toEqual(["fresh.stl"]));
  });

  it("confirms only the files that matched", async () => {
    const user = userEvent.setup();
    const { created } = renderUpload(holding(aKnownFile()), { items });
    await user.click(await screen.findByRole("button", { name: "Upload 2 models" }));

    await user.click(await screen.findByRole("button", { name: "Use existing Model" }));

    await waitFor(() => expect(created).toHaveLength(2));
    expect(created.map((request) => request.existing_model_id)).toEqual([42, undefined]);
  });

  it("offers no partial upload when every file is known", async () => {
    const user = userEvent.setup();
    renderUpload(holding(aKnownFile()), { items: [items[0]] });
    await user.click(await screen.findByRole("button", { name: "Upload 1 model" }));

    await screen.findByRole("dialog", { name: "Already in your Library" });

    expect(
      screen.queryByRole("button", { name: "Upload only the new files" }),
    ).not.toBeInTheDocument();
  });
});

describe("UploadModal with an empty file", () => {
  it("names the file without losing the form", async () => {
    const user = userEvent.setup();
    const { created, onClose } = renderUpload(json({ matches: [] }), {
      files: [new File([], "nothing.stl")],
    });
    await user.type(await screen.findByLabelText("Model name"), "Bracket");

    expect(screen.getByRole("alert")).toHaveTextContent("nothing.stl");
    expect(await submit()).toBeDisabled();
    expect(screen.getByLabelText("Model name")).toHaveValue("Bracket");
    expect(created).toEqual([]);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("accepts the file that replaces it", async () => {
    const user = userEvent.setup();
    const { container } = renderUpload(json({ matches: [] }), {
      files: [new File([], "nothing.stl")],
    });
    await screen.findByRole("alert");
    const input = container.ownerDocument.querySelector<HTMLInputElement>('input[type="file"]');
    if (!input) throw new Error("The mesh slot must have its file input");

    await user.upload(input, new File(["mesh"], "something.stl"));

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(await submit()).toBeEnabled();
  });

  it("takes the empty files out of a bulk upload", async () => {
    const user = userEvent.setup();
    renderUpload(json({ matches: [] }), {
      items: [bulkItem("empty.stl", ""), bulkItem("full.stl", "mesh")],
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("empty.stl");

    await user.click(screen.getByRole("button", { name: "Remove empty files" }));

    expect(screen.getByRole("button", { name: "Upload 1 model" })).toBeEnabled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
