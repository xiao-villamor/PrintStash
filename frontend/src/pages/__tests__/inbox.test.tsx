/*
 * The pending-imports queue, which is a work list rather than a log.
 *
 * Delete is unavailable while an import is *resolving*, because the item is being
 * written to by a background job — deleting it mid-flight leaves staged bytes with
 * no row that owns them. Clearing completed imports must not touch the models they
 * produced, which is the distinction between tidying a queue and deleting a
 * library.
 *
 * The two failure rows are about not stranding the page. If a delete or a clear
 * fails while other work is still active, polling has to restart — otherwise the
 * queue freezes at whatever it was showing, and the user watches an import that
 * has actually progressed sit still until they reload.
 *
 * Localization preserves the dynamic source data, the same rule as everywhere:
 * the interface is translated, the captured values are not.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { TestRouter } from "@/test-support/router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { InboxItem } from "@/types";
import { SidebarNav } from "@/components/sidebar-nav";
import { BottomNavBar } from "@/components/bottom-nav-bar";
import { json, renderApp } from "@/test-support/render";
import { clearLogin } from "@/lib/auth-store";
import { inboxKeys } from "@/lib/queries/inbox";
import { I18nProvider } from "@/lib/i18n";
import InboxPage, { type InboxPageDeps } from "@/pages/inbox";
import { CHROME_EXTENSION_URL } from "@/lib/browser-extension-setup";
import { inboxCanImport, inboxFiles, inboxProviderLabel } from "@/pages/inbox-summary";

const listPendingImports = vi.fn<InboxPageDeps["listPendingImports"]>();
const retryPendingImport = vi.fn<InboxPageDeps["retryPendingImport"]>();
const dismissPendingImport = vi.fn<InboxPageDeps["dismissPendingImport"]>();
const batchPendingImports = vi.fn<InboxPageDeps["batchPendingImports"]>();
const deps: InboxPageDeps = {
  listPendingImports,
  retryPendingImport,
  dismissPendingImport,
  batchPendingImports,
};

const pendingImport: InboxItem = {
  id: 1,
  owner_user_id: 1,
  source_kind: "url",
  source_url: "https://example.test/model",
  display_title: null,
  source_hostname: "printables.com",
  state: "review",
  manifest: { kind: "direct" },
  target_collection_id: null,
  requested_tags: [],
  data_unreadable: false,
  job_id: null,
  resulting_model_id: null,
  resulting_multipart_model_id: null,
  grouping: "separate",
  results: [],
  error_code: null,
  retryable: false,
  attempt_count: 0,
  created_at: "2026-08-24T00:00:00Z",
  updated_at: "2026-08-24T00:00:00Z",
  completed_at: null,
  completion: null,
};

describe("capture summaries", () => {
  it("uses the capture provider when the page came through a different host", () => {
    expect(
      inboxProviderLabel({
        ...pendingImport,
        source_hostname: "cdn.example.test",
        manifest: {
          schema_version: 2,
          kind: "model_files",
          source: {
            provider: "MakerWorld",
            canonical_url: "https://makerworld.com/en/models/1",
            source_item_id: "1",
            source_revision: null,
            adapter_version: "1",
            tags: [],
            fields: {},
          },
          files: [],
          selected_ids: [],
        },
      }),
    ).toBe("MakerWorld");
  });

  it("lists collection members but requires opening the capture before importing", () => {
    const collection: InboxItem = {
      ...pendingImport,
      manifest: {
        kind: "collection",
        members: [{ id: "model-1", title: "Calibration cube", page_url: "https://example.test/1" }],
      },
    };

    expect(inboxFiles(collection)).toEqual([
      { id: "model-1", name: "Calibration cube", size: null, file_type: "" },
    ]);
    expect(inboxCanImport(collection)).toBe(false);
  });
});

describe("InboxPage", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.setItem("printstash.locale", "es");
    vi.mocked(listPendingImports).mockResolvedValue([pendingImport]);
  });

  it.each([
    { label: "empty", items: [] },
    { label: "populated", items: [pendingImport] },
  ])("offers URL capture from an $label queue", async ({ items }) => {
    renderApp(<InboxPage />, {
      at: "/inbox",
      routePath: "/inbox",
      routes: { "GET /api/v1/inbox": json(items) },
    });

    expect(await screen.findByRole("button", { name: "Add URL" })).toBeEnabled();
  });

  describe("adding a URL", () => {
    const url = "https://example.test/model/1";

    async function openCapture(routes = {}) {
      const user = userEvent.setup();
      const app = renderApp(<InboxPage />, {
        at: "/inbox",
        routePath: "/inbox",
        routes: {
          "GET /api/v1/inbox": json([]),
          "POST /api/v1/inbox": json({ ...pendingImport, id: 3 }),
          ...routes,
        },
      });
      await user.click(await screen.findByRole("button", { name: "Add URL" }));
      return { app, user, field: screen.getByRole("textbox", { name: "Source URL" }) };
    }

    it("waits for a URL before capture", async () => {
      const { field, user } = await openCapture();

      expect(field).toHaveAttribute("type", "url");
      await user.click(screen.getByRole("button", { name: "Capture for review" }));

      expect(await screen.findByText("Source URL is required.")).toBeVisible();
    });

    it("rejects malformed URL syntax before sending a request", async () => {
      const { app, field, user } = await openCapture();
      await user.type(field, "not-a-url");

      await user.click(screen.getByRole("button", { name: "Capture for review" }));

      expect(field).toBeInvalid();
      expect(app.requestsWithMethod("POST")).toEqual([]);
    });

    it("captures the pasted URL for review", async () => {
      const { app, field, user } = await openCapture();
      await user.type(field, url);

      await user.click(screen.getByRole("button", { name: "Capture for review" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({ url });
      await waitFor(() => expect(screen.queryByRole("textbox", { name: "Source URL" })).toBeNull());
    });

    it("keeps a refused URL for correction", async () => {
      const { field, user } = await openCapture({
        "POST /api/v1/inbox": json({ detail: "url_not_allowed" }, 400),
      });
      await user.type(field, url);

      await user.click(screen.getByRole("button", { name: "Capture for review" }));

      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Capture for review" })).toBeEnabled(),
      );
      expect(field).toHaveValue(url);
    });
  });

  it("localizes Inbox UI while preserving dynamic source data", async () => {
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    expect(
      await screen.findByRole("heading", { name: "Importaciones pendientes" }),
    ).toBeInTheDocument();
    expect(await screen.findByText("Necesita revisión")).toBeInTheDocument();
    expect(screen.getByText("printables.com")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Revisar" })).toHaveAttribute("href", "/inbox/1");
  });

  function renderReadyImports() {
    const title = vi.fn<() => string>(() => "Spare.stl");
    const first = { ...pendingImport, display_title: "Bracket.stl" };
    const second = Object.defineProperty({ ...pendingImport, id: 2 }, "display_title", {
      get: title,
      enumerable: true,
    });
    listPendingImports.mockResolvedValue([first, second]);
    const app = renderApp(<InboxPage deps={deps} />, { at: "/inbox", routePath: "/inbox" });
    return { title, first, second, client: app.client };
  }

  it("skips unchanged import titles when typing a URL", async () => {
    const { title } = renderReadyImports();
    await screen.findByText("Spare.stl");
    await userEvent.click(screen.getByRole("button", { name: "Add URL" }));
    const input = screen.getByRole("textbox", { name: "Source URL" });
    title.mockClear();
    await userEvent.type(input, "https://example.test");
    expect(input).toHaveValue("https://example.test");
    expect(title).not.toHaveBeenCalled();
  });

  it("skips unrelated import titles when selecting a file", async () => {
    const { title } = renderReadyImports();
    const box = await screen.findByRole("checkbox", { name: "Select Bracket.stl" });
    expect(title).toHaveBeenCalled();
    title.mockClear();
    await userEvent.click(box);
    expect(box).toBeChecked();
    expect(title).not.toHaveBeenCalled();
  });

  it("updates the label of a selected import after refresh", async () => {
    const { client, first, second } = renderReadyImports();
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select Bracket.stl" }));
    client.setQueryData(inboxKeys.history, [{ ...first, display_title: "Revised.stl" }, second]);
    expect(await screen.findByRole("checkbox", { name: "Select Revised.stl" })).toBeChecked();
  });

  it("reserves the primary action for Add URL or a selected batch", async () => {
    const readyImport: InboxItem = {
      ...pendingImport,
      manifest: {
        kind: "model_files",
        files: [{ id: "mesh", name: "Model.stl", size: 100, file_type: "stl" }],
      },
    };
    renderApp(<InboxPage />, {
      at: "/inbox",
      routePath: "/inbox",
      routes: { "GET /api/v1/inbox": json([readyImport]) },
    });
    const addUrl = await screen.findByRole("button", { name: "Add URL" });
    const rowImport = await screen.findByRole("button", { name: "Import" });

    expect(addUrl).toHaveClass("bg-primary");
    expect(rowImport).toHaveClass("border");
    expect(rowImport).not.toHaveClass("bg-primary");

    await userEvent.click(screen.getByRole("checkbox", { name: "Select printables.com" }));
    expect(screen.getByRole("button", { name: "Import selected" })).toHaveClass("bg-primary");
    expect(addUrl).not.toHaveClass("bg-primary");
  });

  it.each([
    {
      label: "the failure reason",
      errorCode: "resolve_failed",
      text: "PrintStash could not read this source. Check access or attach a downloaded file.",
    },
    { label: "the source URL without a reason", errorCode: null, text: pendingImport.source_url! },
  ])("shows $label inline on failed imports", async ({ errorCode, text }) => {
    renderApp(<InboxPage />, {
      at: "/inbox",
      routePath: "/inbox",
      routes: {
        "GET /api/v1/inbox": json([{ ...pendingImport, state: "failed", error_code: errorCode }]),
      },
    });

    const row = await screen.findByRole("listitem");

    expect(within(row).getByText(text)).toBeVisible();
  });

  it("shows partial and failed imports with a retry action", async () => {
    localStorage.setItem("printstash.locale", "en");
    const failedImport: InboxItem = {
      ...pendingImport,
      id: 2,
      state: "failed",
      retryable: true,
      completion: "partial",
    };
    vi.mocked(listPendingImports).mockResolvedValue([pendingImport, failedImport]);
    vi.mocked(retryPendingImport).mockResolvedValue(failedImport);

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("Partial")).toBeInTheDocument();
    const retry = screen.getByRole("button", { name: "Retry" });
    await userEvent.setup().click(retry);
    await waitFor(() => expect(retryPendingImport).toHaveBeenCalledWith(2));
  });

  it.each([
    [
      "makerworld_extension_required",
      "MakerWorld imports must be sent from the PrintStash browser extension.",
    ],
    [
      "thingiverse_extension_required",
      "Thingiverse imports must be sent from the PrintStash browser extension.",
    ],
  ])("offers the extension instead of a retry for %s", async (errorCode, text) => {
    renderApp(<InboxPage />, {
      at: "/inbox",
      routePath: "/inbox",
      routes: {
        "GET /api/v1/inbox": json([
          { ...pendingImport, state: "failed", error_code: errorCode, retryable: true },
        ]),
      },
    });

    const row = within(await screen.findByRole("listitem"));

    expect(row.getByText(text)).toBeVisible();
    expect(row.getByRole("link", { name: "Get the extension" })).toHaveAttribute(
      "href",
      CHROME_EXTENSION_URL,
    );
    expect(row.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(row.getByRole("button", { name: "Delete import" })).toBeVisible();
  });

  it.each([
    ["review", "warning", "Needs review"],
    ["failed", "destructive", "Failed"],
  ] as const)("marks a %s import with a %s dot", async (state, tone, label) => {
    renderApp(<InboxPage />, {
      at: "/inbox",
      routePath: "/inbox",
      routes: { "GET /api/v1/inbox": json([{ ...pendingImport, state }]) },
    });

    const row = within(await screen.findByRole("listitem"));

    expect(row.getByText(label)).toHaveAttribute("data-tone", tone);
  });

  it("marks a damaged capture while listing the rest", async () => {
    localStorage.setItem("printstash.locale", "en");
    vi.mocked(listPendingImports).mockResolvedValue([
      pendingImport,
      { ...pendingImport, id: 2, display_title: "Damaged capture", data_unreadable: true },
    ]);

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    expect(
      await screen.findByText(
        "This Pending Import's saved data is damaged, so it can't be imported. Delete it and capture the source again.",
      ),
    ).toBeVisible();
    expect(screen.getAllByRole("heading", { level: 3 })).toHaveLength(2);
  });

  it("uses captured metadata in an accessible work queue", async () => {
    localStorage.setItem("printstash.locale", "en");
    const richImport: InboxItem = {
      ...pendingImport,
      display_title: "Clean model by Maker | Download free STL model | Printables.com",
      manifest: {
        schema_version: 2,
        kind: "model_files",
        source: {
          provider: "printables",
          canonical_url: "https://www.printables.com/model/1-clean-model",
          source_item_id: "1",
          source_revision: null,
          adapter_version: "fixture-1",
          tags: [],
          fields: {
            title: { value: "Clean model", origin: "confirmed" },
          },
        },
        files: [
          { id: "one", name: "one.stl", file_type: "stl", size: 1_024 },
          { id: "two", name: "two.3mf", file_type: "3mf", size: 2_048 },
        ],
        selected_ids: ["one", "two"],
      },
    };
    vi.mocked(listPendingImports).mockResolvedValue([richImport]);

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    const queue = await screen.findByRole("list", { name: "Captures" });
    expect(queue).toHaveTextContent("Clean model");
    expect(queue).toHaveTextContent("Printables");
    expect(queue).toHaveTextContent("Files: 2");
    expect(
      screen.queryByText("Clean model by Maker | Download free STL model | Printables.com"),
    ).not.toBeInTheDocument();
  });

  it("does not offer delete while an import is resolving", async () => {
    localStorage.setItem("printstash.locale", "en");
    vi.mocked(listPendingImports).mockResolvedValue([{ ...pendingImport, state: "resolving" }]);

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("Resolving")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete import" })).not.toBeInTheDocument();
  });

  it("deletes a pending import from the queue after confirmation", async () => {
    localStorage.setItem("printstash.locale", "en");
    vi.mocked(dismissPendingImport).mockResolvedValue(undefined);
    const user = userEvent.setup();

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("button", { name: "Delete import" }));
    const dialog = screen.getByRole("dialog", { name: "Delete pending import?" });
    await user.click(within(dialog).getByRole("button", { name: "Delete import" }));

    expect(dismissPendingImport).toHaveBeenCalledWith(1);
    expect(await screen.findByText("No imports in the queue")).toBeInTheDocument();
  });

  it("opens the multipart model a completed import made", async () => {
    localStorage.setItem("printstash.locale", "en");
    vi.mocked(listPendingImports).mockResolvedValue([
      {
        ...pendingImport,
        id: 3,
        state: "completed",
        resulting_model_id: 12,
        resulting_multipart_model_id: 5,
        completed_at: "2026-08-25T00:00:00Z",
        completion: "complete",
      },
    ]);
    const user = userEvent.setup();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("tab", { name: /Completed/ }));

    expect(screen.getByRole("link", { name: "Open multipart model" })).toHaveAttribute(
      "href",
      "/multipart-models/5",
    );
  });

  it("clears completed jobs without deleting imported models", async () => {
    localStorage.setItem("printstash.locale", "en");
    const completedImport: InboxItem = {
      ...pendingImport,
      id: 3,
      state: "completed",
      resulting_model_id: 12,
      completed_at: "2026-08-25T00:00:00Z",
      completion: "complete",
    };
    vi.mocked(listPendingImports).mockResolvedValue([completedImport]);
    vi.mocked(batchPendingImports).mockResolvedValue([]);
    const user = userEvent.setup();

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("tab", { name: /Completed/ }));
    await user.click(screen.getByRole("button", { name: "Clear completed" }));
    const dialog = screen.getByRole("dialog", { name: "Clear completed imports?" });
    expect(dialog).toHaveTextContent("Imported Models stay in your vault");
    await user.click(within(dialog).getByRole("button", { name: "Clear completed" }));

    expect(batchPendingImports).toHaveBeenCalledWith({
      item_ids: [3],
      action: "dismiss",
    });
    expect(await screen.findByText("No completed imports")).toBeInTheDocument();
  });

  it("restarts polling when deleting fails while another import is active", async () => {
    vi.useFakeTimers();
    localStorage.setItem("printstash.locale", "en");
    const activeImport: InboxItem = { ...pendingImport, id: 4, state: "captured" };
    vi.mocked(listPendingImports)
      .mockResolvedValueOnce([activeImport])
      .mockResolvedValue([{ ...activeImport, state: "review" }]);
    vi.mocked(dismissPendingImport).mockRejectedValue(new Error("offline"));

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    fireEvent.click(screen.getByRole("button", { name: "Delete import" }));
    const dialog = screen.getByRole("dialog", { name: "Delete pending import?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete import" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(dismissPendingImport).toHaveBeenCalledWith(4);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_501);
    });
    expect(listPendingImports).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Needs review")).toBeInTheDocument();
  });

  it("restarts polling when clearing completed imports fails while work is active", async () => {
    vi.useFakeTimers();
    localStorage.setItem("printstash.locale", "en");
    const completedImport: InboxItem = {
      ...pendingImport,
      id: 3,
      state: "completed",
      resulting_model_id: 12,
      completed_at: "2026-08-25T00:00:00Z",
      completion: "complete",
    };
    const activeImport: InboxItem = { ...pendingImport, id: 4, state: "captured" };
    vi.mocked(listPendingImports).mockResolvedValue([completedImport, activeImport]);
    vi.mocked(batchPendingImports).mockRejectedValue(new Error("offline"));

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <I18nProvider>
          <TestRouter>
            <InboxPage deps={deps} />
          </TestRouter>
        </I18nProvider>
      </QueryClientProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    fireEvent.click(screen.getByRole("tab", { name: /Completed/ }));
    fireEvent.click(screen.getByRole("button", { name: "Clear completed" }));
    const dialog = screen.getByRole("dialog", { name: "Clear completed imports?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Clear completed" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(batchPendingImports).toHaveBeenCalledWith({
      item_ids: [3],
      action: "dismiss",
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500);
    });
    expect(listPendingImports).toHaveBeenCalledTimes(2);
  });
  it("shares confirmed Inbox dismissal across consumers", async () => {
    const user = userEvent.setup();
    const app = renderApp(
      <>
        <InboxPage />
        <BottomNavBar />
        <SidebarNav />
      </>,
      {
        at: "/inbox",
        routes: {
          "GET /api/v1/inbox?include_completed=true": json([pendingImport]),
          "GET /api/v1/inbox/count": json(1),
          "GET /api/v1/print-requests/summary": json({ waiting: 0 }),
          "DELETE /api/v1/inbox/1": json(null, 204),
        },
      },
    );
    const badges = await screen.findAllByRole("link", { name: /Pending/ });
    await waitFor(() => {
      for (const badge of badges) expect(badge).toHaveTextContent("1");
    });
    expect(
      app
        .requests()
        .filter((request) => request.method === "GET")
        .map((request) => request.url)
        .sort(),
    ).toEqual([
      "/api/v1/inbox/count",
      "/api/v1/inbox?include_completed=true",
      "/api/v1/print-requests/summary",
    ]);
    app.route({ "GET /api/v1/inbox/count": json(0) });
    await user.click(await screen.findByRole("button", { name: "Delete import" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Delete import" }),
    );
    expect(await screen.findByText("No imports in the queue")).toBeInTheDocument();
    await waitFor(() => {
      for (const badge of badges) expect(badge).not.toHaveTextContent("1");
    });
    expect(app.requestsWithMethod("DELETE").map((request) => request.url)).toEqual([
      "/api/v1/inbox/1",
    ]);
  });

  it("never dispatches a retired Inbox gesture", async () => {
    const app = renderApp(<InboxPage />, {
      routes: {
        "GET /api/v1/inbox": json([{ ...pendingImport, state: "failed", retryable: true }]),
        "POST /api/v1/inbox/1/retry": json({ ...pendingImport, state: "review" }),
      },
    });
    await screen.findByRole("button", { name: "Retry" });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      app.unmount();
      clearLogin();
    });

    expect(app.requestsWithMethod("POST")).toHaveLength(0);
    expect(app.client.getQueriesData({ queryKey: inboxKeys.all })).toEqual([]);
  });

  it("does not publish retired Inbox commands after delayed cancellation", async () => {
    const user = userEvent.setup();
    const app = renderApp(<InboxPage />, {
      routes: {
        "GET /api/v1/inbox": json([{ ...pendingImport, state: "failed", retryable: true }]),
        "POST /api/v1/inbox/1/retry": json({ ...pendingImport, state: "review" }),
      },
    });
    await screen.findByRole("button", { name: "Retry" });
    let resume!: () => void;
    const paused = new Promise<void>((resolve) => {
      resume = resolve;
    });
    const cancel = app.client.cancelQueries.bind(app.client);
    const spy = vi
      .spyOn(app.client, "cancelQueries")
      .mockImplementationOnce(cancel)
      .mockImplementationOnce(() => paused);

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
    await act(async () => {
      clearLogin();
      resume();
      await paused;
    });

    await waitFor(() => expect(app.client.getQueriesData({ queryKey: inboxKeys.all })).toEqual([]));
    spy.mockRestore();
  });

  it("distinguishes Inbox read failure from empty success", async () => {
    const user = userEvent.setup();
    const app = renderApp(<InboxPage />, {
      routes: { "GET /api/v1/inbox": json({ detail: "offline" }, 500) },
    });
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("No imports in the queue")).toBeNull();
    app.route({ "GET /api/v1/inbox": json([pendingImport]) });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("link", { name: "Review" })).toHaveAttribute("href", "/inbox/1");
  });
  it("deduplicates navigation badge polling", async () => {
    vi.useFakeTimers();
    const app = renderApp(
      <>
        <BottomNavBar />
        <SidebarNav />
      </>,
      { routes: { "GET /api/v1/inbox/count": json(1) } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(
      screen
        .getAllByRole("link", { name: /Pending/ })
        .every((badge) => badge.textContent?.includes("1")),
    ).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(
      app
        .requests()
        .filter((request) => request.url.includes("/inbox"))
        .map((request) => request.url),
    ).toEqual(["/api/v1/inbox/count", "/api/v1/inbox/count"]);
  });
});
