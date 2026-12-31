/*
 * Acting on many models at once, where every action is one the user cannot undo
 * per-item.
 *
 * The toolbar appears only when something is selected — rendering an empty one
 * leaves a bar of live buttons above a list with no selection, and the first one
 * clicked applies to nothing or to everything depending on the handler.
 *
 * Two cases are about the *destination* rather than the action. Moving to the
 * root is distinct from moving to a collection (the API takes a null, not an
 * empty string), and the destination search must exclude the selected folders'
 * own descendants — moving a folder into itself is a cycle the tree cannot
 * render and the backend will not refuse.
 *
 * Deleting confirms. Everything else applies immediately, which is why delete is
 * the only one with a gate.
 */

import "@testing-library/jest-dom/vitest";
import { describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { BatchToolbar } from "@/components/batch-toolbar";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { CollectionNodeRead, CollectionRead, TagRead } from "@/types";

function collection(over: Partial<CollectionRead> = {}): CollectionRead {
  return {
    id: 1,
    name: "Functional",
    slug: "functional",
    path: "functional",
    parent_id: null,
    model_count: 3,
    effective_role: "edit",
    tags: [],
    has_readme: false,
    edit_epoch: "a".repeat(32),
    edit_version: 1,
    ...over,
  };
}

/** A selected folder as the grid holds it: a tree node, labelled by its name. */
function node(row: CollectionRead): CollectionNodeRead {
  return { ...row, child_count: 0, descendant_count: 0, display_path: row.name };
}

function tag(over: Partial<TagRead> = {}): TagRead {
  return { id: 1, name: "draft", slug: "draft", model_count: 2, ...over };
}

type BatchToolbarProps = React.ComponentProps<typeof BatchToolbar>;

/** Render the toolbar over a library; destinations are searched from it. */
function setup({
  library = [collection()],
  routes = {},
  ...overrides
}: Partial<BatchToolbarProps> & { library?: CollectionRead[]; routes?: RouteTable } = {}) {
  const props = {
    modelIds: [11, 12],
    selectedCollections: [],
    tags: [tag()],
    busy: false,
    onMoveSelection: vi.fn<BatchToolbarProps["onMoveSelection"]>(),
    onRenameCollections: vi.fn<BatchToolbarProps["onRenameCollections"]>().mockResolvedValue([]),
    onApplyTags: vi.fn<BatchToolbarProps["onApplyTags"]>(),
    onDeleteSelection: vi.fn<BatchToolbarProps["onDeleteSelection"]>(),
    ...overrides,
  };
  renderApp(<BatchToolbar {...props} />, {
    routes: {
      ...collectionTreeRoutes(library),
      "POST /api/v1/models/batch/trash-impact": json({ multipart_models: [] }),
      ...routes,
    },
  });
  return props;
}

describe("BatchToolbar", () => {
  it("limits mixed selections to shared actions", async () => {
    setup({ multipartCount: 1 });
    expect(screen.getByText("3 selected")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Move" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Tag" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "Selected models and multipart sets move to Trash",
    );
  });

  it("names the multipart sets that lose a part before deleting", async () => {
    const props = setup({
      routes: {
        "POST /api/v1/models/batch/trash-impact": json({
          multipart_models: [
            {
              id: 4,
              name: "Drawer",
              part_count: 5,
              available_part_count: 4,
              remaining_part_count: 2,
            },
          ],
        }),
      },
    });

    await userEvent.click(screen.getByRole("button", { name: "Delete" }));

    const sets = await screen.findByRole("list", { name: "Used in 1 Multipart Model" });
    expect(sets).toHaveTextContent("Drawer");
    expect(sets).toHaveTextContent("4 of 5 parts available now, 2 afterwards");
    expect(props.onDeleteSelection).not.toHaveBeenCalled();
  });

  it("cannot delete before the multipart sets are known", async () => {
    const impact = Promise.withResolvers<Response>();
    const props = setup({
      routes: { "POST /api/v1/models/batch/trash-impact": () => impact.promise },
    });
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog");
    const confirm = within(dialog).getByRole("button", { name: "Delete" });

    await userEvent.click(confirm);

    expect(props.onDeleteSelection).not.toHaveBeenCalled();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeEnabled();
    impact.resolve(json({ multipart_models: [] }));
    await waitFor(() => expect(confirm).toBeEnabled());
    await userEvent.click(confirm);
    expect(props.onDeleteSelection).toHaveBeenCalledOnce();
  });

  it("deletes folders without waiting for a check of models", async () => {
    const props = setup({ modelIds: [], selectedCollections: [node(collection())] });
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));

    await userEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
    );

    expect(props.onDeleteSelection).toHaveBeenCalledOnce();
  });

  it("groups a plain model selection into a multipart set", async () => {
    const props = setup({ onGroupAsMultipart: vi.fn<() => void>() });
    await userEvent.click(screen.getByRole("button", { name: "Group as multipart set" }));
    expect(props.onGroupAsMultipart).toHaveBeenCalledOnce();
  });

  it("offers no grouping without a handler", () => {
    setup();
    expect(
      screen.queryByRole("button", { name: "Group as multipart set" }),
    ).not.toBeInTheDocument();
  });

  it("offers no grouping once a multipart set or folder is selected", () => {
    setup({ multipartCount: 1, onGroupAsMultipart: vi.fn<() => void>() });
    expect(
      screen.queryByRole("button", { name: "Group as multipart set" }),
    ).not.toBeInTheDocument();
  });

  it("renders nothing when nothing is selected", () => {
    setup({ modelIds: [] });
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument();
  });

  it("shows the selected count", () => {
    setup({ modelIds: [11, 12, 13] });
    expect(screen.getByText("3 selected")).toBeInTheDocument();
  });

  it("moves the selection to the chosen collection", async () => {
    const user = userEvent.setup();
    const props = setup();

    await user.click(screen.getByRole("button", { name: /move/i }));
    await user.click(await screen.findByRole("option", { name: /Functional/ }));
    await user.click(screen.getByRole("button", { name: /move here/i }));

    expect(props.onMoveSelection).toHaveBeenCalledWith("functional", 1);
  });

  it("moves the selection to root", async () => {
    const user = userEvent.setup();
    const props = setup();

    await user.click(screen.getByRole("button", { name: /move/i }));
    await user.click(await screen.findByRole("option", { name: "None (root)" }));
    await user.click(screen.getByRole("button", { name: /move here/i }));

    expect(props.onMoveSelection).toHaveBeenCalledWith("", null);
  });

  it("applies added tags", async () => {
    const user = userEvent.setup();
    const props = setup();

    await user.click(screen.getByRole("button", { name: /^tag$/i }));
    const addInput = screen.getByPlaceholderText(/search or create/i);
    await user.type(addInput, "needs-supports{Enter}");
    await user.click(screen.getByRole("button", { name: /apply/i }));

    expect(props.onApplyTags).toHaveBeenCalledWith(["needs-supports"], []);
  });

  it("says why Apply is unavailable until a tag is chosen", async () => {
    const user = userEvent.setup();
    setup();

    await user.click(screen.getByRole("button", { name: /^tag$/i }));

    const apply = screen.getByRole("button", { name: /apply/i });
    expect(apply).toBeDisabled();
    expect(apply).toHaveAccessibleDescription("Choose a tag to add or remove.");
  });

  it("says why Move here is unavailable until a destination is chosen", async () => {
    const user = userEvent.setup();
    setup();

    await user.click(screen.getByRole("button", { name: /move/i }));

    expect(await screen.findByRole("button", { name: /move here/i })).toHaveAccessibleDescription(
      "Choose a destination collection.",
    );
  });

  it("confirms before deleting", async () => {
    const user = userEvent.setup();
    const props = setup();

    await user.click(screen.getByRole("button", { name: /delete/i }));
    // Confirm inside the dialog (the toolbar also has a "Delete" button).
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /^delete$/i }));

    expect(props.onDeleteSelection).toHaveBeenCalledTimes(1);
  });

  it.each([
    { label: "folder-only selection", modelIds: [] },
    { label: "mixed selection", modelIds: [11, 12] },
  ])("explains collection deletion recovery for $label", async ({ modelIds }) => {
    const user = userEvent.setup();
    setup({ modelIds, selectedCollections: [node(collection())] });

    await user.click(screen.getByRole("button", { name: /^delete$/i }));

    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Folders can be restored from Trash. Their models and documents restore separately, to the Library root.",
    );
  });

  it("retains model-only deletion guidance", async () => {
    const user = userEvent.setup();
    setup();

    await user.click(screen.getByRole("button", { name: /^delete$/i }));

    expect(screen.getByRole("dialog")).toHaveTextContent(
      "They move to trash and can be restored until purged.",
    );
    expect(screen.getByRole("dialog")).not.toHaveTextContent("Folders can be restored");
  });

  it("adapts actions and renames selected folders", async () => {
    const user = userEvent.setup();
    const folder = node(collection());
    const props = setup({ modelIds: [], selectedCollections: [folder] });

    expect(screen.queryByRole("button", { name: /^tag$/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /rename/i }));
    const input = screen.getByDisplayValue("Functional");
    await user.clear(input);
    await user.type(input, "Fixtures");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: /rename/i }));

    expect(props.onRenameCollections).toHaveBeenCalledWith([
      { collection: folder, name: "Fixtures" },
    ]);
  });

  it("keeps a refused folder rename open with the typed name", async () => {
    const user = userEvent.setup();
    const folder = node(collection());
    const latest = { ...folder, name: "Theirs", edit_version: 6 };
    const props = setup({
      modelIds: [],
      selectedCollections: [folder],
      onRenameCollections: vi
        .fn<BatchToolbarProps["onRenameCollections"]>()
        .mockResolvedValueOnce([folder.id])
        .mockResolvedValue([]),
      routes: {
        "GET /api/v1/collections/lookup": json({ collection: latest, ancestors: [] }),
      },
    });
    await user.click(screen.getByRole("button", { name: /rename/i }));
    await user.clear(screen.getByDisplayValue("Functional"));
    await user.type(within(screen.getByRole("dialog")).getByRole("textbox"), "Mine");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: /rename/i }));

    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(await screen.findByRole("region", { name: "Latest saved version" })).toHaveTextContent(
      "Theirs",
    );
    expect(screen.getByRole("textbox")).toHaveValue("Mine");
    await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));

    expect(props.onRenameCollections).toHaveBeenLastCalledWith([
      { collection: latest, name: "Mine" },
    ]);
  });

  it("searches destinations and excludes selected folder descendants", async () => {
    const user = userEvent.setup();
    const selected = collection({ id: 1, name: "Projects", path: "projects" });
    const child = collection({ id: 2, name: "Archive", path: "projects/archive", parent_id: 1 });
    const target = collection({ id: 3, name: "Storage", path: "storage" });
    setup({
      modelIds: [],
      selectedCollections: [node(selected)],
      library: [selected, child, target],
    });

    await user.click(screen.getByRole("button", { name: /move/i }));
    expect(await screen.findByRole("option", { name: /Storage/ })).toBeVisible();
    expect(screen.queryByRole("option", { name: /Archive/ })).not.toBeInTheDocument();
  });
});
