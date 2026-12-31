/*
 * Source-file tags are direct Artifact metadata. Saving them must call the
 * Artifact endpoint and replace the surrounding Model with the server response.
 */
import { NO_PREVIEWS } from "@/types/previews";
import "@testing-library/jest-dom/vitest";

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FilesTab } from "@/components/model-detail/files-tab";
import { aProjectProfile } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { FileRead, ModelRead } from "@/types";

const createObjectURLDescriptor = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
const revokeObjectURLDescriptor = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");

const artifact: FileRead = {
  id: 7,
  model_id: 1,
  original_filename: "bracket.stl",
  file_type: "stl",
  version: 1,
  design_version_id: 1,
  gcode_revision_number: null,
  size_bytes: 1024,
  sha256: "b".repeat(64),
  geometric_sha256: null,
  revision_label: null,
  revision_status: null,
  revision_notes: null,
  is_recommended: false,
  uploaded_at: "2026-01-01T00:00:00Z",
  metadata: null,
  tags: ["Existing"],
};

const updatedModel: ModelRead = {
  previews: NO_PREVIEWS,
  has_custom_cover: false,
  edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  edit_version: 1,
  id: 1,
  name: "Bracket",
  slug: "bracket",
  hash: "a".repeat(64),
  collection: null,
  collection_id: null,
  collection_label: null,
  description: null,
  source_url: null,
  effective_role: "admin",
  tags: [],
  thumbnail_url: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  files: [{ ...artifact, tags: ["Existing", "Workshop"] }],
  starred: false,
  derivatives_revision: "0",
  active_design_version_id: 1,
  design_version_count: 1,
};

describe("FilesTab", () => {
  it("shows upload dates in the app locale", () => {
    renderApp(
      <FilesTab modelId={1} sourceFiles={[artifact]} canEdit={false} onModel={() => {}} />,
      {
        locale: "de",
        routes: { "GET /api/v1/files/7/derivatives": json([]) },
      },
    );
    expect(screen.getByRole("article", { name: "bracket.stl" })).toHaveTextContent(
      new Date(artifact.uploaded_at).toLocaleDateString("de"),
    );
  });
  it("never shows a file's storage number where a design version tag belongs", () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, version: 9 }]}
        canEdit={false}
        onModel={() => {}}
      />,
      { routes: { "GET /api/v1/files/7/derivatives": json([]) } },
    );
    expect(screen.getByRole("article", { name: "bracket.stl" })).not.toHaveTextContent(/\bv9\b/);
  });
  it("associates the current preview failure with its source file", async () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[artifact, { ...artifact, id: 8, original_filename: "healthy.stl" }]}
        canEdit
        onModel={() => {}}
        previewFailure={{ fileId: 7, reason: "storage_authentication_failed" }}
      />,
      {
        routes: {
          "GET /api/v1/files/7/derivatives": json([]),
          "GET /api/v1/files/8/derivatives": json([]),
        },
      },
    );
    expect(
      await within(screen.getByRole("article", { name: "bracket.stl" })).findByText(
        /provider rejected authentication/,
      ),
    ).toBeVisible();
    expect(
      within(screen.getByRole("article", { name: "healthy.stl" })).queryByText(
        /provider rejected authentication/,
      ),
    ).not.toBeInTheDocument();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    if (createObjectURLDescriptor) {
      Object.defineProperty(URL, "createObjectURL", createObjectURLDescriptor);
    } else {
      Reflect.deleteProperty(URL, "createObjectURL");
    }
    if (revokeObjectURLDescriptor) {
      Object.defineProperty(URL, "revokeObjectURL", revokeObjectURLDescriptor);
    } else {
      Reflect.deleteProperty(URL, "revokeObjectURL");
    }
  });

  it("replaces an Artifact tag set", async () => {
    const onModel = vi.fn<(model: ModelRead) => void>();
    const view = renderApp(
      <FilesTab modelId={1} sourceFiles={[artifact]} canEdit onModel={onModel} />,
      {
        routes: {
          "GET /api/v1/tags": json([
            { id: 1, name: "Existing", slug: "existing", model_count: 1 },
            { id: 2, name: "Workshop", slug: "workshop", model_count: 2 },
          ]),
          "PUT /api/v1/models/1/files/7/tags": json(updatedModel),
        },
      },
    );

    await userEvent.click(await screen.findByRole("button", { name: /^Actions for / }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /^(Edit|Add) tags$/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Workshop" }));
    await userEvent.click(screen.getByRole("button", { name: "Save tags" }));

    await waitFor(() => expect(onModel).toHaveBeenCalledWith(updatedModel));
    expect(JSON.parse(view.requestsWithMethod("PUT")[0]?.body ?? "{}")).toEqual({
      tags: ["Existing", "Workshop"],
    });
  });

  it("lists the newest source version first, keeping equal versions in Model order", () => {
    const sources = [
      { ...artifact, id: 7, original_filename: "bracket-v1.3mf", version: 1 },
      { ...artifact, id: 8, original_filename: "clip-v1.stl", version: 1 },
      { ...artifact, id: 9, original_filename: "bracket-v3.3mf", version: 3 },
      { ...artifact, id: 10, original_filename: "bracket-v2.3mf", version: 2 },
    ];
    renderApp(<FilesTab modelId={1} sourceFiles={sources} canEdit={false} onModel={() => {}} />, {
      routes: Object.fromEntries(
        sources.map((file) => [`GET /api/v1/files/${file.id}/derivatives`, json([])]),
      ),
    });

    expect(screen.getAllByRole("article").map((card) => card.getAttribute("aria-label"))).toEqual([
      "bracket-v3.3mf",
      "bracket-v2.3mf",
      "bracket-v1.3mf",
      "clip-v1.stl",
    ]);
    expect(sources.map((file) => file.id)).toEqual([7, 8, 9, 10]);
  });

  it("explains an empty source-file list", () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[]}
        canEdit={false}
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: { "GET /api/v1/tags": json([]) },
      },
    );

    expect(screen.getByText(/No source files/)).toBeVisible();
  });

  it("cannot trash a source before the multipart sets are known", async () => {
    const impact = Promise.withResolvers<Response>();
    const view = renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[artifact]}
        canEdit
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "POST /api/v1/models/batch/trash-impact": () => impact.promise,
          "DELETE /api/v1/models/1/files/7": json(updatedModel),
        },
      },
    );
    await userEvent.click(screen.getByRole("button", { name: "Actions for bracket.stl" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Move to trash" }));

    await userEvent.click(screen.getByRole("button", { name: "Move to trash" }));

    expect(view.requestsWithMethod("DELETE")).toEqual([]);
    expect(screen.getByRole("button", { name: "Move to trash" })).toBeDisabled();
  });

  it("moves only the selected managed source to trash after confirmation", async () => {
    const onModel = vi.fn<(model: ModelRead) => void>();
    const result = {
      ...updatedModel,
      files: [],
      trashed_source_files: [{ id: 7, original_filename: "bracket.stl" }],
    };
    const view = renderApp(
      <FilesTab modelId={1} sourceFiles={[artifact]} canEdit onModel={onModel} />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "POST /api/v1/models/batch/trash-impact": json({
            multipart_models: [
              {
                id: 1,
                name: "Box",
                part_count: 1,
                available_part_count: 1,
                remaining_part_count: 0,
              },
            ],
          }),
          "DELETE /api/v1/models/1/files/7": json(result),
        },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for bracket.stl" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Move to trash" }));
    expect(screen.getByRole("dialog", { name: "Move source file to trash?" })).toBeVisible();
    expect(await screen.findByText("Box")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Move to trash" }));

    await waitFor(() => expect(onModel).toHaveBeenCalledWith(result));
    expect(view.requestsWithMethod("DELETE")).toHaveLength(1);
  });

  it("offers restore for a trashed source", async () => {
    const onModel = vi.fn<(model: ModelRead) => void>();
    const view = renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[]}
        trashedSourceFiles={[{ id: 7, original_filename: "bracket.stl" }]}
        canEdit
        onModel={onModel}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "POST /api/v1/models/1/files/7/restore": json(updatedModel),
        },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Restore" }));

    await waitFor(() => expect(onModel).toHaveBeenCalledWith(updatedModel));
    expect(view.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("explains why a linked source cannot be removed", async () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, is_external: true }]}
        canEdit
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      { routes: { "GET /api/v1/tags": json([]) } },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for bracket.stl" }));

    expect(screen.getByText("Linked source files stay in their Library source.")).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: "Move to trash" })).not.toBeInTheDocument();
  });

  it("keeps the editor open when saving fails", async () => {
    const view = renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[artifact]}
        canEdit
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "PUT /api/v1/models/1/files/7/tags": json({ detail: "denied" }, 500),
        },
      },
    );

    await userEvent.click(await screen.findByRole("button", { name: /^Actions for / }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /^(Edit|Add) tags$/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save tags" }));

    await waitFor(() => expect(view.requestsWithMethod("PUT")).toHaveLength(1));
    expect(screen.getByRole("dialog")).toBeVisible();
  });

  it("downloads the original Artifact", async () => {
    const createObjectURL = vi.fn<(_blob: Blob) => string>(() => "blob:artifact");
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: createObjectURL,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn<() => void>(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const view = renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, is_external: true }]}
        canEdit={false}
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "GET /api/v1/files/7/download": new Response("mesh"),
        },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Download" }));

    await waitFor(() =>
      expect(
        view
          .requestsWithMethod("GET")
          .some((request) => request.url.includes("/api/v1/files/7/download")),
      ).toBe(true),
    );
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Linked")).toBeVisible();
  });

  it("downloads an STL as a compact 3MF once it is prepared", async () => {
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn<(_blob: Blob) => string>(() => "blob:compact"),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn<() => void>(),
    });
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      function (this: HTMLAnchorElement) {
        saved.push(this.download);
      },
    );
    const view = renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[artifact]}
        canEdit={false}
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "GET /api/v1/files/7/derivatives": json([]),
          "GET /api/v1/files/7/canonical-3mf": new Response("PK"),
        },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for bracket.stl" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Download compact 3MF" }));

    await waitFor(() => expect(saved).toEqual(["bracket.3mf"]));
    expect(
      view.requestsWithMethod("GET").some((request) => request.url.endsWith("/download")),
    ).toBe(false);
  });

  it("downloads an OrcaSlicer project converted for Bambu Studio", async () => {
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn<(_blob: Blob) => string>(() => "blob:converted"),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn<() => void>(),
    });
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      function (this: HTMLAnchorElement) {
        saved.push(this.download);
      },
    );
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, original_filename: "bracket.3mf", file_type: "3mf" }]}
        canEdit={false}
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "GET /api/v1/files/7/derivatives": json([]),
          "GET /api/v1/files/7/project-profile": json({
            state: "ready",
            profile: aProjectProfile({ slicer: "orca_slicer" }),
            failure_reason: null,
          }),
          "GET /api/v1/files/7/project-conversion": (request) =>
            request.includes("acknowledged_report=digest")
              ? new Response("PK")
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
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for bracket.3mf" }));
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Download for Bambu Studio" }),
    );

    const action = await screen.findByRole("button", { name: "Download converted project" });
    expect(action).toBeDisabled();
    expect(saved).toEqual([]);
    await userEvent.click(screen.getByRole("checkbox", { name: /I understand/ }));
    await userEvent.click(action);

    await waitFor(() => expect(saved).toEqual(["bracket (Converted for Bambu Studio).3mf"]));
  });

  it("offers a Bambu Studio project for OrcaSlicer", async () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, original_filename: "shelf.3mf", file_type: "3mf" }]}
        canEdit={false}
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "GET /api/v1/files/7/project-profile": json({
            state: "ready",
            profile: aProjectProfile({ slicer: "bambu_studio" }),
            failure_reason: null,
          }),
        },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for shelf.3mf" }));

    expect(await screen.findByRole("menuitem", { name: "Download for OrcaSlicer" })).toBeVisible();
  });

  it("offers no conversion for a project whose slicer is not known", async () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, original_filename: "prusa.3mf", file_type: "3mf" }]}
        canEdit={false}
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      {
        routes: {
          "GET /api/v1/tags": json([]),
          "GET /api/v1/files/7/project-profile": json({
            state: "ready",
            profile: aProjectProfile({ slicer: null }),
            failure_reason: null,
          }),
        },
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for prusa.3mf" }));

    expect(await screen.findByRole("menuitem", { name: "Download compact 3MF" })).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: /^Download for / })).not.toBeInTheDocument();
  });

  it("offers a compact 3MF only for formats the writer reads", async () => {
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, original_filename: "bracket.obj", file_type: "obj" }]}
        canEdit
        onModel={vi.fn<(model: ModelRead) => void>()}
      />,
      { routes: { "GET /api/v1/tags": json([]) } },
    );

    await userEvent.click(screen.getByRole("button", { name: "Actions for bracket.obj" }));

    expect(screen.getByRole("menuitem", { name: /tags$/ })).toBeVisible();
    expect(
      screen.queryByRole("menuitem", { name: "Download compact 3MF" }),
    ).not.toBeInTheDocument();
  });
});

describe("FilesTab recorded identity", () => {
  it("copies the calculated geometry hash from the file facts", async () => {
    const user = userEvent.setup();
    const geometry = "c".repeat(64);
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, geometric_sha256: geometry }]}
        canEdit={false}
        onModel={() => {}}
      />,
    );

    await user.click(
      screen.getByRole("button", { name: "Copy Geometric SHA-256 for bracket.stl" }),
    );
    expect(await navigator.clipboard.readText()).toBe(geometry);
  });

  it("copies the full source hash from the file facts", async () => {
    const user = userEvent.setup();
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[{ ...artifact, geometric_sha256: "c".repeat(64) }]}
        canEdit={false}
        onModel={() => {}}
      />,
    );

    const file = within(screen.getByRole("article", { name: "bracket.stl" }));
    expect(file.queryByTitle(artifact.sha256)).not.toBeInTheDocument();
    await user.click(file.getByRole("button", { name: "Copy SHA-256" }));
    expect(await navigator.clipboard.readText()).toBe(artifact.sha256);
  });
  it("offers comparison through the existing owner callback", async () => {
    let comparing = false;
    renderApp(
      <FilesTab
        modelId={1}
        sourceFiles={[artifact, { ...artifact, id: 2 }]}
        canEdit={false}
        onModel={() => {}}
        onCompare={() => {
          comparing = true;
        }}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "Compare source files" }));

    expect(comparing).toBe(true);
  });
});
