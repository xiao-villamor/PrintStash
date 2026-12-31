/**
 * The Library widget leads with the model count, follows with files and
 * collections, and draws how many models arrived each week with every week's
 * count in its label. The lists beside it link each entry to its page, say
 * when they are empty and offer a retry when their read fails.
 */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import type { LibraryGrowth } from "@/lib/api/home";
import {
  CollectionsWidget,
  HeaviestModelsWidget,
  InboxWidget,
  LibraryFiguresWidget,
} from "@/features/workshop-home/widgets/library";
import { adminSession, json, renderApp } from "@/test-support/render";
import type { InboxItem } from "@/types/inbox";

function weeks(...added: number[]): LibraryGrowth["weeks"] {
  return added.map((count, index) => ({
    starts_on: `2026-11-${String(2 + index * 7).padStart(2, "0")}`,
    added: count,
  }));
}

function show(growth: LibraryGrowth) {
  renderApp(<LibraryFiguresWidget />, {
    auth: adminSession({ verified: true }),
    routes: { "GET /api/v1/models/stats/growth?weeks=12": () => json(growth) },
  });
  return screen.findByRole("region", { name: "Library" });
}

describe("LibraryFiguresWidget", () => {
  it("counts what the library holds, with its recent growth", async () => {
    const widget = await show({
      model_count: 91,
      multipart_model_count: 0,
      file_count: 98,
      collection_count: 18,
      collections_with_content: 18,
      weeks: weeks(0, 3, 0, 5),
    });

    const counts = await within(widget).findByRole("list");
    expect(
      within(counts)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["91In the Library", "91Models", "98Files", "18Collections"]);
    expect(within(widget).getByText("+8 models in 12 weeks")).toBeVisible();
    expect(within(widget).getByRole("img")).toHaveAccessibleName(
      "week of Nov 2: 0, week of Nov 9: 3, week of Nov 16: 0, week of Nov 23: 5",
    );
    expect(within(widget).getByText("This week")).toBeVisible();
  });

  it("reconciles its entries with the Library list", async () => {
    const widget = await show({
      model_count: 42,
      multipart_model_count: 3,
      file_count: 60,
      collection_count: 12,
      collections_with_content: 8,
      weeks: weeks(0),
    });

    const counts = within(await within(widget).findByRole("list"));
    expect(counts.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "45In the Library",
      "42Models",
      "3Multipart sets",
      "60Files",
      "12Collections8 with direct content",
    ]);
    expect(counts.getByRole("link", { name: "45 In the Library" })).toHaveAttribute(
      "href",
      "/?v=models&type=all&scope=all",
    );
    expect(counts.getByRole("link", { name: "3 Multipart sets" })).toHaveAttribute(
      "href",
      "/?v=models&type=multipart&scope=all",
    );
  });

  it("labels only the busiest week with the latest", async () => {
    const widget = await show({
      model_count: 9,
      multipart_model_count: 0,
      file_count: 9,
      collection_count: 1,
      collections_with_content: 1,
      weeks: weeks(1, 6, 2),
    });

    const chart = await within(widget).findByRole("img");
    expect(chart.parentElement).toHaveTextContent(/^62Nov 2This week$/);
  });

  it("calls a quiet stretch what it is", async () => {
    const widget = await show({
      model_count: 4,
      multipart_model_count: 0,
      file_count: 4,
      collection_count: 0,
      collections_with_content: 0,
      weeks: weeks(0, 0),
    });

    expect(await within(widget).findByText("No new models in 12 weeks")).toBeVisible();
  });
});

const HEAVIEST = "GET /api/v1/models/stats/heaviest?limit=24";
const COLLECTIONS = "GET /api/v1/models/stats/collections?limit=24";
const INBOX = "GET /api/v1/inbox?include_completed=false";

function pendingImport(over: Partial<InboxItem> = {}): InboxItem {
  return {
    id: 7,
    owner_user_id: 1,
    source_kind: "url",
    source_url: "https://example.test/model",
    display_title: "Calibration cube",
    source_hostname: "example.test",
    state: "review",
    manifest: { kind: "model_files", files: [], selected_ids: [] },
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
    created_at: "2026-11-02T10:00:00Z",
    updated_at: "2026-11-02T10:00:00Z",
    completed_at: null,
    completion: null,
    ...over,
  };
}

describe("library lists", () => {
  const widgets: {
    name: string;
    Widget: ComponentType;
    route: string;
    empty: string;
    failed: string;
  }[] = [
    {
      name: "Largest models",
      Widget: HeaviestModelsWidget,
      route: HEAVIEST,
      empty: "No model files yet.",
      failed: "Library figures are unavailable.",
    },
    {
      name: "Largest collections",
      Widget: CollectionsWidget,
      route: COLLECTIONS,
      empty: "No collections yet.",
      failed: "Library figures are unavailable.",
    },
    {
      name: "Inbox",
      Widget: InboxWidget,
      route: INBOX,
      empty: "No imports are waiting.",
      failed: "Inbox attention is unavailable.",
    },
  ];

  it.each(widgets)(
    "says when $name has nothing to list",
    async ({ name, Widget, route, empty }) => {
      renderApp(<Widget />, {
        auth: adminSession({ verified: true }),
        routes: { [route]: json([]) },
      });

      expect(await within(screen.getByRole("region", { name })).findByText(empty)).toBeVisible();
    },
  );

  it.each(widgets)(
    "reads $name again after a failure",
    async ({ Widget, route, empty, failed }) => {
      const app = renderApp(<Widget />, {
        auth: adminSession({ verified: true }),
        routes: { [route]: json({ detail: "unavailable" }, 500) },
      });
      expect(await screen.findByText(failed)).toBeVisible();

      app.route({ [route]: json([]) });
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));

      expect(await screen.findByText(empty)).toBeVisible();
      expect(screen.queryByText(failed)).toBeNull();
    },
  );

  it("links each of the largest models with its size on disk", async () => {
    renderApp(<HeaviestModelsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        [HEAVIEST]: json([
          { model_id: 9, name: "Printed bracket", size_bytes: 2_097_152, file_count: 3 },
        ]),
      },
    });

    const row = await screen.findByRole("listitem");
    expect(within(row).getByRole("link", { name: /Printed bracket/ })).toHaveAttribute(
      "href",
      "/models/9",
    );
    expect(row).toHaveTextContent(/3 files/);
    expect(row).toHaveTextContent(/2(\.0)? MB/);
  });

  it("keeps a collection link valid after the collection moves", async () => {
    renderApp(<CollectionsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        [COLLECTIONS]: json([
          {
            collection_id: 23,
            name: "Spare parts",
            path: "shop/spare parts",
            model_count: 12,
            multipart_model_count: 0,
          },
        ]),
      },
    });

    expect(await screen.findByRole("link", { name: /Spare parts/ })).toHaveAttribute(
      "href",
      "/?c=shop%2Fspare+parts&cid=23&v=models&type=all&scope=here",
    );
  });

  it("counts the sets a collection lists beside its Models", async () => {
    renderApp(<CollectionsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        [COLLECTIONS]: json([
          {
            collection_id: 23,
            name: "Kits",
            path: "kits",
            model_count: 4,
            multipart_model_count: 2,
          },
        ]),
      },
    });

    expect(await screen.findByRole("listitem")).toHaveTextContent(
      "Kits · Models: 4 · Multipart sets: 26",
    );
  });

  it("lists only the imports still waiting, each with what it needs", async () => {
    renderApp(<InboxWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        [INBOX]: json([
          pendingImport({ id: 7, state: "review" }),
          pendingImport({ id: 8, state: "failed", display_title: null }),
          pendingImport({ id: 9, state: "captured", display_title: "Lamp hook" }),
          pendingImport({ id: 10, state: "completed", display_title: "Already filed" }),
        ]),
      },
    });

    const rows = await screen.findAllByRole("listitem");
    expect(rows.map((row) => within(row).getByRole("link").getAttribute("href"))).toEqual([
      "/inbox/7",
      "/inbox/8",
      "/inbox/9",
    ]);
    expect(rows[0]).toHaveTextContent("Calibration cubeReview this import.");
    expect(rows[1]).toHaveTextContent("Pending importCheck why this import failed.");
    expect(rows[2]).toHaveTextContent("Lamp hookCaptured");
  });
});
