/*
 * Reviewing one captured import before it becomes models.
 *
 * The destination collection defaults to the capture's own title, which is the
 * decision that makes a browser capture one click instead of three. Reusing an
 * existing collection with that title rather than creating a duplicate is the
 * other half — without it a user who imports twice from the same source ends up
 * with "Benchy" and "Benchy (2)".
 *
 * Polling stops at a terminal state and not before. An import that answers
 * "still reviewing" has to be polled again; one that finished must not be, or the
 * page keeps requesting a job that is done for as long as it stays open.
 *
 * Partial results retry *only the failed files*. Retrying everything re-downloads
 * and re-imports what already succeeded, which duplicates models.
 *
 * The source URLs here came from a third-party page, so the same scheme check as
 * the Source tab applies: safe ones become normalized links, everything else stays
 * text.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { Outlet } from "@tanstack/react-router";
import { TestRouter } from "@/test-support/router";
import { Link } from "@/lib/link";
import { beforeEach, describe, expect, it, vi } from "vitest";

import InboxDetailPage, { type InboxDetailApi } from "@/pages/inbox-detail";
import { I18nProvider } from "@/lib/i18n";
import { defaultQueryApi, QueryApiProvider } from "@/lib/queries";
import { clearLogin } from "@/lib/auth-store";
import { inboxKeys } from "@/lib/queries/inbox";
import type { CollectionRead, InboxItem } from "@/types";

const api: InboxDetailApi = {
  createCollection: vi.fn<InboxDetailApi["createCollection"]>(),
  dismissPendingImport: vi.fn<InboxDetailApi["dismissPendingImport"]>(),
  getPendingImport: vi.fn<InboxDetailApi["getPendingImport"]>(),
  importPendingImport: vi.fn<InboxDetailApi["importPendingImport"]>(),
  retryPendingImport: vi.fn<InboxDetailApi["retryPendingImport"]>(),
  searchCollections: vi.fn<InboxDetailApi["searchCollections"]>(),
  updatePendingImport: vi.fn<InboxDetailApi["updatePendingImport"]>(),
};

const reviewItem: InboxItem = {
  id: 7,
  owner_user_id: 1,
  source_kind: "url",
  source_url: "https://example.test/model",
  display_title: "Calibration cube",
  source_hostname: "example.test",
  state: "review",
  manifest: {
    kind: "model_files",
    files: [{ id: "file-1", name: "cube.stl", size: 42, file_type: "stl" }],
    selected_ids: ["file-1"],
  },
  target_collection_id: null,
  requested_tags: [],
  data_unreadable: false,
  job_id: "job-7",
  resulting_model_id: null,
  resulting_multipart_model_id: null,
  grouping: "separate",
  results: [],
  error_code: null,
  retryable: false,
  attempt_count: 1,
  created_at: "2026-08-24T00:00:00Z",
  updated_at: "2026-08-24T00:00:00Z",
  completed_at: null,
  completion: null,
};

/**
 * A capture in the given state. The parameter is a plain string rather than the
 * union: this file has to cover a state a newer backend sends that this build's
 * union does not list, which is the case the fallback exists for.
 */
function itemInState(state: string): InboxItem {
  // SAFETY: `state` is the only field being varied, and every consumer of it in
  // the page either matches a known value or renders the string as it arrived.
  return { ...reviewItem, state } as InboxItem;
}

function renderPage(collections: CollectionRead[] = [], extra: React.ReactNode = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const nodes = collections.map((collection) => ({
    ...collection,
    child_count: 0,
    descendant_count: 0,
    display_path: collection.name,
  }));
  const result = render(
    <I18nProvider>
      <QueryClientProvider client={client}>
        <QueryApiProvider
          value={{
            ...defaultQueryApi,
            searchCollections: async (query) => ({
              items: nodes.filter((node) => node.name.toLowerCase().includes(query.toLowerCase())),
              next_cursor: null,
            }),
            lookupCollectionById: async (id) => {
              const node = nodes.find((candidate) => candidate.id === id);
              if (!node) throw new Error("Collection not found");
              return { collection: node, ancestors: [] };
            },
          }}
        >
          <TestRouter
            initialEntries={["/inbox/7"]}
            routes={[
              { path: "/inbox/:id", element: <InboxDetailPage api={api} /> },
              { path: "/inbox", element: <p>Inbox destination</p> },
            ]}
          >
            {extra}
            <Outlet />
          </TestRouter>
        </QueryApiProvider>
      </QueryClientProvider>
    </I18nProvider>,
  );
  return { ...result, client };
}

describe("InboxDetailPage", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    localStorage.setItem("printstash.locale", "en");
    vi.mocked(api.createCollection).mockResolvedValue({
      id: 88,
      name: "Calibration cube",
      slug: "calibration-cube",
      path: "calibration-cube",
      parent_id: null,
      model_count: 0,
      tags: [],
      has_readme: false,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
      effective_role: "admin",
    });
    vi.mocked(api.dismissPendingImport).mockResolvedValue();
    vi.mocked(api.searchCollections).mockResolvedValue({ items: [], next_cursor: null });
    vi.mocked(api.updatePendingImport).mockResolvedValue(reviewItem);
  });

  it("imports a direct capture as one selected file", async () => {
    const item: InboxItem = {
      ...reviewItem,
      manifest: { kind: "direct", title: "cube.stl" },
    };
    vi.mocked(api.getPendingImport).mockResolvedValue(item);
    vi.mocked(api.importPendingImport).mockResolvedValue({ ...item, state: "completed" });
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("cube.stl", { selector: "span" })).toBeVisible();
    const action = screen.getByRole("button", { name: "Import" });
    expect(action).toBeEnabled();
    await user.click(action);
    await waitFor(() => expect(api.importPendingImport).toHaveBeenCalledWith(7, ["direct"]));
  });

  it("explains a damaged capture without offering an import", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...reviewItem,
      manifest: { kind: "model_files", files: [], selected_ids: [] },
      data_unreadable: true,
    });
    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This Pending Import's saved data is damaged, so it can't be imported. Delete it and capture the source again.",
    );
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
  });

  it("defaults a new collection to the capture title and creates it on import", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    vi.mocked(api.importPendingImport).mockResolvedValue({
      ...reviewItem,
      state: "completed",
      completion: "complete",
    });
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Calibration cube", { selector: "dd" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Edit destination" }));
    expect(screen.getByRole("combobox", { name: "Collection" })).toHaveValue("new");
    expect(screen.getByRole("textbox", { name: "Collection name" })).toHaveValue(
      "Calibration cube",
    );
    expect(api.createCollection).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(api.createCollection).toHaveBeenCalledWith({
        name: "Calibration cube",
        parent_id: null,
      }),
    );
    expect(api.updatePendingImport).toHaveBeenCalledWith(7, {
      collection_id: 88,
      tags: [],
      selected_ids: ["file-1"],
    });
    await waitFor(() => expect(api.importPendingImport).toHaveBeenCalledWith(7, ["file-1"]));
  });

  const twoFiles: InboxItem = {
    ...reviewItem,
    target_collection_id: 88,
    manifest: {
      kind: "model_files",
      files: [
        { id: "base", name: "base.stl", size: 42, file_type: "stl" },
        { id: "lid", name: "lid.stl", size: 42, file_type: "stl" },
      ],
      selected_ids: ["base", "lid"],
    },
  };
  const groupOption = () =>
    screen.queryByRole("checkbox", { name: "Group into one multipart model" });

  it("imports several files as one multipart model when asked", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(twoFiles);
    vi.mocked(api.importPendingImport).mockResolvedValue({ ...twoFiles, state: "importing" });
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("base.stl");
    expect(groupOption()).not.toBeChecked();

    await user.click(groupOption()!);
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(api.updatePendingImport).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ grouping: "multipart" }),
      ),
    );
  });

  it("keeps the grouping chosen in the browser extension until the reviewer changes it", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue({ ...twoFiles, grouping: "multipart" });
    vi.mocked(api.importPendingImport).mockResolvedValue({ ...twoFiles, state: "importing" });
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("base.stl");
    expect(groupOption()).toBeChecked();

    await user.click(groupOption()!);
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(api.updatePendingImport).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ grouping: "separate" }),
      ),
    );
  });

  describe("print profiles of one design", () => {
    const profile = (id: string) => ({ id, name: id, origin: "provider" as const });
    const profilesBeside = (plainFiles: string[]): InboxItem => ({
      ...twoFiles,
      grouping: "multipart",
      manifest: {
        schema_version: 3,
        kind: "model_files",
        source: {
          provider: "makerworld",
          canonical_url: "https://makerworld.com/en/models/1",
          source_item_id: "1",
          source_revision: null,
          adapter_version: "makerworld-design-service-v1",
          tags: [],
          fields: {},
        },
        files: ["keycaps", "base", ...plainFiles].map((id) => ({
          id,
          name: `${id}.3mf`,
          size: 42,
          file_type: "3mf",
        })),
        selected_ids: ["keycaps", "base", ...plainFiles],
        profiles: { keycaps: profile("keycaps"), base: profile("base") },
      },
    });
    const twoProfiles = profilesBeside([]);
    const piecesOption = () =>
      screen.queryByRole("checkbox", { name: "These print profiles are different pieces" });

    it.each([
      { was: "multipart", sends: "parts" },
      { was: "parts", sends: "multipart" },
    ] as const)("changes from $was to $sends", async ({ was, sends }) => {
      vi.mocked(api.getPendingImport).mockResolvedValue({ ...twoProfiles, grouping: was });
      vi.mocked(api.importPendingImport).mockResolvedValue({ ...twoProfiles, state: "importing" });
      const user = userEvent.setup();
      renderPage();
      await screen.findByText("keycaps.3mf");

      await user.click(piecesOption()!);
      await user.click(screen.getByRole("button", { name: "Import" }));

      await waitFor(() =>
        expect(api.updatePendingImport).toHaveBeenCalledWith(
          7,
          expect.objectContaining({ grouping: sends }),
        ),
      );
    });

    it.each([
      { choice: "multipart", pieces: "false" },
      { choice: "parts", pieces: "true" },
    ] as const)("shows $choice as the extension left it", async ({ choice, pieces }) => {
      vi.mocked(api.getPendingImport).mockResolvedValue({ ...twoProfiles, grouping: choice });
      renderPage();
      await screen.findByText("keycaps.3mf");

      expect(groupOption()).toBeChecked();
      expect(piecesOption()).toHaveAttribute("aria-checked", pieces);
    });

    it("imports them separately when the reviewer stops grouping pieces", async () => {
      vi.mocked(api.getPendingImport).mockResolvedValue({ ...twoProfiles, grouping: "parts" });
      vi.mocked(api.importPendingImport).mockResolvedValue({ ...twoProfiles, state: "importing" });
      const user = userEvent.setup();
      renderPage();
      await screen.findByText("keycaps.3mf");

      await user.click(groupOption()!);
      await user.click(screen.getByRole("button", { name: "Import" }));

      await waitFor(() =>
        expect(api.updatePendingImport).toHaveBeenCalledWith(
          7,
          expect.objectContaining({ grouping: "separate" }),
        ),
      );
    });

    it("does not ask while only one is selected beside a plain file", async () => {
      vi.mocked(api.getPendingImport).mockResolvedValue(profilesBeside(["stand"]));
      const user = userEvent.setup();
      renderPage();
      await screen.findByText("stand.3mf");
      expect(piecesOption()).toBeVisible();

      await user.click(screen.getByRole("checkbox", { name: "Select base.3mf" }));

      expect(groupOption()).toBeChecked();
      expect(piecesOption()).toBeNull();
    });

    it("asks only while two of them are grouped", async () => {
      vi.mocked(api.getPendingImport).mockResolvedValue(twoProfiles);
      const user = userEvent.setup();
      renderPage();
      await screen.findByText("keycaps.3mf");
      expect(piecesOption()).not.toBeChecked();

      await user.click(groupOption()!);

      expect(piecesOption()).toBeNull();
    });

    it("does not ask about plain files", async () => {
      vi.mocked(api.getPendingImport).mockResolvedValue({ ...twoFiles, grouping: "multipart" });
      renderPage();
      await screen.findByText("base.stl");

      expect(groupOption()).toBeChecked();
      expect(piecesOption()).toBeNull();
    });
  });

  it("offers grouping only while the selection can make several models", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(twoFiles);
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("base.stl");
    expect(groupOption()).toBeVisible();

    await user.click(screen.getByRole("checkbox", { name: "Select lid.stl" }));

    expect(groupOption()).toBeNull();
  });

  it("does not offer grouping for a provider collection", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...reviewItem,
      manifest: {
        kind: "collection",
        members: ["one", "two"].map((id) => ({
          id,
          title: `Design ${id}`,
          page_url: `https://example.test/${id}`,
        })),
        selected_ids: ["one", "two"],
      },
    });
    renderPage();

    await screen.findByText("Design one");
    expect(groupOption()).toBeNull();
  });

  it("opens the multipart model an import made", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...twoFiles,
      state: "completed",
      completion: "complete",
      resulting_model_id: 4,
      resulting_multipart_model_id: 8,
    });
    renderPage();

    expect(await screen.findByRole("link", { name: "Open multipart model" })).toHaveAttribute(
      "href",
      "/multipart-models/8",
    );
  });

  it("retries the grouping of files that are already imported", async () => {
    const partial: InboxItem = {
      ...twoFiles,
      state: "completed",
      completion: "partial",
      resulting_model_id: 4,
      error_code: "pending_import_grouping_failed",
      retryable: true,
    };
    vi.mocked(api.getPendingImport).mockResolvedValue(partial);
    vi.mocked(api.retryPendingImport).mockResolvedValue({ ...partial, state: "importing" });
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The files were imported, but they couldn't be grouped",
    );

    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(api.retryPendingImport).toHaveBeenCalledWith(7);
  });

  it("stops destination resolution after the import session retires", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    let resume!: (page: Awaited<ReturnType<InboxDetailApi["searchCollections"]>>) => void;
    const pending = new Promise<Awaited<ReturnType<InboxDetailApi["searchCollections"]>>>(
      (resolve) => {
        resume = resolve;
      },
    );
    vi.mocked(api.searchCollections).mockReturnValue(pending);
    const app = renderPage();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Import" }));
    await waitFor(() => expect(api.searchCollections).toHaveBeenCalledTimes(1));

    await act(async () => {
      app.unmount();
      clearLogin();
      resume({ items: [], next_cursor: null });
      await pending;
    });

    expect(api.createCollection).not.toHaveBeenCalled();
    expect(api.updatePendingImport).not.toHaveBeenCalled();
    expect(api.importPendingImport).not.toHaveBeenCalled();
  });

  it("reuses an existing root collection found by name", async () => {
    const existing: CollectionRead = {
      id: 12,
      name: "Calibration cube",
      slug: "calibration-cube",
      path: "calibration-cube",
      parent_id: null,
      model_count: 2,
      effective_role: "edit",
      tags: [],
      has_readme: false,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
    };
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    vi.mocked(api.searchCollections).mockResolvedValue({
      items: [{ ...existing, child_count: 0, descendant_count: 0, display_path: existing.name }],
      next_cursor: null,
    });
    vi.mocked(api.importPendingImport).mockResolvedValue({
      ...reviewItem,
      state: "completed",
      completion: "complete",
    });
    renderPage([existing]);

    await userEvent.setup().click(await screen.findByRole("button", { name: "Import" }));

    await waitFor(() => expect(api.updatePendingImport).toHaveBeenCalled());
    expect(api.searchCollections).toHaveBeenCalledWith("Calibration cube", "edit", null);
    expect(api.createCollection).not.toHaveBeenCalled();
    expect(api.updatePendingImport).toHaveBeenCalledWith(
      7,
      expect.objectContaining({ collection_id: 12 }),
    );
  });

  it("finds a same-named root after an earlier page of nested matches", async () => {
    const match = {
      id: 12,
      name: "Calibration cube",
      slug: "calibration-cube",
      path: "calibration-cube",
      parent_id: null,
      model_count: 2,
      effective_role: "edit" as const,
      tags: [],
      has_readme: false,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
      child_count: 0,
      descendant_count: 0,
      display_path: "Calibration cube",
    };
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    vi.mocked(api.searchCollections)
      .mockResolvedValueOnce({
        items: [{ ...match, id: 11, path: "other/calibration-cube", parent_id: 8 }],
        next_cursor: "second-page",
      })
      .mockResolvedValueOnce({ items: [match], next_cursor: null });
    vi.mocked(api.importPendingImport).mockResolvedValue({
      ...reviewItem,
      state: "completed",
      completion: "complete",
    });
    renderPage();

    await userEvent.setup().click(await screen.findByRole("button", { name: "Import" }));

    await waitFor(() => expect(api.updatePendingImport).toHaveBeenCalled());
    expect(api.searchCollections).toHaveBeenNthCalledWith(
      2,
      "Calibration cube",
      "edit",
      "second-page",
    );
    expect(api.createCollection).not.toHaveBeenCalled();
    expect(api.updatePendingImport).toHaveBeenCalledWith(
      7,
      expect.objectContaining({ collection_id: 12 }),
    );
  });

  it("stops the import when destination search fails", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    vi.mocked(api.searchCollections).mockRejectedValue(new Error("Search unavailable"));
    renderPage();

    await userEvent.setup().click(await screen.findByRole("button", { name: "Import" }));

    await waitFor(() => expect(api.searchCollections).toHaveBeenCalledOnce());
    expect(api.createCollection).not.toHaveBeenCalled();
    expect(api.updatePendingImport).not.toHaveBeenCalled();
    expect(api.importPendingImport).not.toHaveBeenCalled();
  });

  it("picks an existing destination through a bounded search", async () => {
    const parts: CollectionRead = {
      id: 12,
      name: "Parts",
      slug: "parts",
      path: "parts",
      parent_id: null,
      model_count: 2,
      effective_role: "edit",
      tags: [],
      has_readme: false,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
    };
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    vi.mocked(api.importPendingImport).mockResolvedValue({ ...reviewItem, state: "completed" });
    const user = userEvent.setup();
    renderPage([parts]);

    await userEvent.setup().click(await screen.findByRole("button", { name: "Edit destination" }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Collection" }), "pick");
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    await user.click(await screen.findByRole("option", { name: /Parts/ }));
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(api.updatePendingImport).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ collection_id: 12 }),
      ),
    );
    expect(api.createCollection).not.toHaveBeenCalled();
  });

  it("labels a saved destination by its id lookup", async () => {
    const parts: CollectionRead = {
      id: 12,
      name: "Parts",
      slug: "parts",
      path: "parts",
      parent_id: null,
      model_count: 2,
      effective_role: "edit",
      tags: [],
      has_readme: false,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
    };
    vi.mocked(api.getPendingImport).mockResolvedValue({ ...reviewItem, target_collection_id: 12 });
    renderPage([parts]);

    await userEvent.setup().click(await screen.findByRole("button", { name: "Edit destination" }));
    const destination = await screen.findByRole("combobox", { name: "Collection" });
    await waitFor(() =>
      expect(within(destination).getByRole("option", { name: "Parts" })).toBeVisible(),
    );
    expect(destination).toHaveValue("12");
  });

  it("deletes the pending item after explicit confirmation", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Delete import" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete pending import?" });
    expect(api.dismissPendingImport).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "Delete import" }));

    await waitFor(() => expect(api.dismissPendingImport).toHaveBeenCalledWith(7));
    expect(await screen.findByText("Inbox destination")).toBeInTheDocument();
  });

  it("polls after an import response still says review, then stops at a terminal state", async () => {
    const completedItem: InboxItem = { ...reviewItem, state: "completed", completion: "complete" };
    vi.mocked(api.getPendingImport)
      .mockResolvedValueOnce(reviewItem)
      .mockResolvedValueOnce(completedItem);
    vi.mocked(api.importPendingImport).mockResolvedValue(reviewItem);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Import" }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(api.importPendingImport).toHaveBeenCalledWith(7, ["file-1"]));

    await waitFor(() => expect(api.getPendingImport).toHaveBeenCalledTimes(2), { timeout: 2_500 });

    await new Promise((resolve) => window.setTimeout(resolve, 1_600));
    expect(api.getPendingImport).toHaveBeenCalledTimes(2);
  });

  it("sends a page only the extension can capture to the extension", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...reviewItem,
      state: "failed",
      error_code: "thingiverse_extension_required",
      retryable: true,
    });

    renderPage();

    const problem = within(await screen.findByRole("alert"));
    expect(problem.getByRole("link", { name: "Get the extension" })).toHaveAttribute(
      "href",
      expect.stringContaining("chromewebstore.google.com"),
    );
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("shows partial results and retries only failed files", async () => {
    const partialItem: InboxItem = {
      ...reviewItem,
      state: "completed",
      completion: "partial",
      retryable: true,
      results: [
        {
          id: 11,
          source_selection_id: "file-1",
          result_key: "file-1",
          original_filename: "cube.stl",
          state: "failed",
          model_id: null,
          file_id: null,
          provenance_source_id: null,
          error_code: "unsupported_mesh",
          retryable: true,
          created_at: "2026-08-24T00:00:00Z",
          updated_at: "2026-08-24T00:00:00Z",
        },
      ],
    };
    vi.mocked(api.getPendingImport).mockResolvedValue(partialItem);
    vi.mocked(api.retryPendingImport).mockResolvedValue(partialItem);

    renderPage();

    expect(await screen.findByText("Partial")).toBeInTheDocument();
    expect(screen.getByText(/Retry failed files to try this file again/)).toBeInTheDocument();
    const retry = screen.getByRole("button", { name: "Retry failed files" });
    await userEvent.setup().click(retry);
    expect(api.retryPendingImport).toHaveBeenCalledWith(7);
  });

  it("renders unsafe source URLs as plain text and normalized safe URLs as links", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...reviewItem,
      source_url: "javascript:alert(1)",
    });
    const { unmount } = renderPage();
    expect((await screen.findByText("javascript:alert(1)")).closest("a")).toBeNull();
    unmount();

    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...reviewItem,
      source_url: "HTTPS://EXAMPLE.TEST/model",
    });
    renderPage();
    expect(await screen.findByRole("link", { name: "Open source" })).toHaveAttribute(
      "href",
      "https://example.test/model",
    );
  });

  it("localizes Inbox detail UI while preserving captured source and file values", async () => {
    localStorage.setItem("printstash.locale", "es");
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);

    renderPage();

    expect(await screen.findByRole("heading", { name: "Calibration cube" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Abrir origen" })).toHaveAttribute(
      "href",
      reviewItem.source_url,
    );
    expect(screen.getByText("Archivos para importar")).toBeInTheDocument();
    expect(screen.getByLabelText("Seleccionar cube.stl")).toBeChecked();
    expect(screen.getByText("Colección")).toBeInTheDocument();
    expect(screen.getByText("Sin etiquetas")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Editar destino" }));
    expect(screen.getByPlaceholderText("separadas por comas")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Importar" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Eliminar importación" })).toBeInTheDocument();
    expect(screen.getByText(/^example\.test ·/)).toBeInTheDocument();
    expect(screen.getByText("cube.stl")).toBeInTheDocument();
  });

  it("keeps the destination selector visibly focused for keyboard users", async () => {
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    const user = userEvent.setup();
    renderPage();

    await userEvent.setup().click(await screen.findByRole("button", { name: "Edit destination" }));
    const destination = await screen.findByRole("combobox", { name: "Collection" });
    for (let step = 0; step < 20 && document.activeElement !== destination; step += 1) {
      await user.tab();
    }

    expect(document.activeElement).toBe(destination);
    expect(destination).toHaveClass("focus:ring-2", "focus:ring-inset", "focus:ring-ring");
  });
  describe("what the capture is doing", () => {
    it.each([
      ["captured", "Captured"],
      ["resolving", "Resolving"],
      ["importing", "Importing"],
      ["failed", "Failed"],
      ["completed", "Completed"],
    ])("names the %s state in words", async (state, label) => {
      // A capture moves through five states on its own; a raw enum tells the
      // user nothing about whether to wait or to act.
      vi.mocked(api.getPendingImport).mockResolvedValue(itemInState(state));

      renderPage();

      expect(await screen.findByText(label)).toBeInTheDocument();
    });

    it("shows an unfamiliar state as it arrived", async () => {
      // A newer backend can report a state this build has no wording for, and a
      // blank badge is worse than an unfamiliar word.
      vi.mocked(api.getPendingImport).mockResolvedValue(itemInState("quarantined"));

      renderPage();

      expect(await screen.findByText("quarantined")).toBeInTheDocument();
    });
  });

  describe("where the capture came from", () => {
    it.each([
      ["cults3d.com", "Cults3D"],
      ["makerworld.com", "MakerWorld"],
      ["makerworld.com.cn", "MakerWorld China"],
      ["myminifactory.com", "MyMiniFactory"],
      ["printables.com", "Printables"],
      ["thingiverse.com", "Thingiverse"],
    ])("names %s properly", async (hostname, label) => {
      // These are brand names, and rendering "Myminifactory" reads as a bug in
      // the one place the user is checking they captured the right thing.
      vi.mocked(api.getPendingImport).mockResolvedValue({
        ...reviewItem,
        source_hostname: hostname,
      });

      renderPage();

      expect(await screen.findByText(new RegExp(`^${label} ·`))).toBeInTheDocument();
    });

    it("shows the full hostname when no provider is known", async () => {
      vi.mocked(api.getPendingImport).mockResolvedValue({
        ...reviewItem,
        source_hostname: "models.example.com",
      });

      renderPage();

      expect(await screen.findByText(/^models\.example\.com ·/)).toBeInTheDocument();
    });

    it("shows the preparation label when there is no host", async () => {
      vi.mocked(api.getPendingImport).mockResolvedValue({
        ...reviewItem,
        source_url: null,
        source_hostname: null,
      });

      renderPage();

      expect(await screen.findByText(/^Source being prepared ·/)).toBeInTheDocument();
    });
  });
  it("preserves an Inbox review draft during polling", async () => {
    const user = userEvent.setup();
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    const app = renderPage();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Edit destination" }));
    const tagsInput = await screen.findByRole("textbox", { name: "Tags" });
    await user.type(tagsInput, "my draft");
    vi.mocked(api.getPendingImport).mockResolvedValue({
      ...reviewItem,
      requested_tags: ["server value"],
      display_title: "Server title",
    });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: inboxKeys.detail(7) });
    });
    expect(tagsInput).toHaveValue("my draft");
    expect(screen.getByRole("textbox", { name: "Collection name" })).toHaveValue(
      "Calibration cube",
    );
  });

  it("stops a previous route's destination workflow", async () => {
    let resume!: (page: Awaited<ReturnType<InboxDetailApi["searchCollections"]>>) => void;
    const pending = new Promise<Awaited<ReturnType<InboxDetailApi["searchCollections"]>>>(
      (resolve) => {
        resume = resolve;
      },
    );
    vi.mocked(api.getPendingImport).mockImplementation((id) =>
      Promise.resolve({
        ...reviewItem,
        id,
        display_title: id === 8 ? "Current import" : reviewItem.display_title,
      }),
    );
    vi.mocked(api.searchCollections).mockReturnValue(pending);
    const user = userEvent.setup();
    renderPage([], <Link href="/inbox/8">Another import</Link>);
    await user.click(await screen.findByRole("button", { name: "Import" }));
    await waitFor(() => expect(api.searchCollections).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("link", { name: "Another import" }));
    expect(await screen.findByRole("heading", { name: "Current import" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import" })).toBeEnabled();
    await act(async () => {
      resume({ items: [], next_cursor: null });
      await pending;
    });

    expect(api.createCollection).not.toHaveBeenCalled();
    expect(api.updatePendingImport).not.toHaveBeenCalled();
    expect(api.importPendingImport).not.toHaveBeenCalled();
    expect(screen.getByText("Current import", { selector: "dd" })).toBeVisible();
  });

  it("ignores an Inbox detail from an obsolete route", async () => {
    let resolveOld!: (item: InboxItem) => void;
    const oldResponse = new Promise<InboxItem>((resolve) => {
      resolveOld = resolve;
    });
    vi.mocked(api.getPendingImport).mockImplementation((id) =>
      id === 7
        ? oldResponse
        : Promise.resolve({ ...reviewItem, id: 8, display_title: "Current import" }),
    );
    const user = userEvent.setup();
    renderPage([], <Link href="/inbox/8">Another import</Link>);
    await user.click(screen.getByRole("link", { name: "Another import" }));
    expect(await screen.findByRole("heading", { name: "Current import" })).toBeInTheDocument();
    await act(async () => {
      resolveOld(reviewItem);
    });
    expect(screen.getByRole("heading", { name: "Current import" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Calibration cube" })).toBeNull();
  });

  it("surfaces Inbox detail read failure", async () => {
    vi.mocked(api.getPendingImport).mockRejectedValue(new Error("offline"));
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    vi.mocked(api.getPendingImport).mockResolvedValue(reviewItem);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("heading", { name: "Calibration cube" })).toBeInTheDocument();
  });
});
