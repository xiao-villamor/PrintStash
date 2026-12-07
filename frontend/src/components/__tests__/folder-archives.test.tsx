/**
 * A folder shows the archive files its Library sources list, and each one
 * downloads from its source under its own name. A folder without archives
 * shows nothing extra, and a refused download says why.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FolderArchives } from "@/components/folder-archives";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";
import type { SourceArchive, SourceArchivePage } from "@/types";

let nextId = 0;

function anArchive(over: Partial<SourceArchive> = {}): SourceArchive {
  const id = ++nextId;
  return {
    id,
    name: `kit-${id}.zip`,
    format: "zip",
    size_bytes: 2048,
    modified_at: null,
    collection_id: 3,
    library_id: 1,
    library_name: "NAS",
    ...over,
  };
}

function page(items: SourceArchive[], total = items.length): SourceArchivePage {
  return { items, total };
}

function renderFolder(collectionId: number | null, routes: Record<string, RouteAnswer>) {
  return renderApp(<FolderArchives collectionId={collectionId} />, { routes });
}

beforeEach(() => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:archive");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("FolderArchives", () => {
  it("shows nothing for a folder without archives", async () => {
    const app = renderFolder(3, { "GET /api/v1/source-archives": json(page([])) });

    await waitFor(() => expect(app.requestsWithMethod("GET")).toHaveLength(1));
    expect(screen.queryByRole("region", { name: "Archives" })).toBeNull();
  });

  it("describes each archive by its format, size, then its source", async () => {
    renderFolder(3, {
      "GET /api/v1/source-archives": json(
        page([anArchive({ name: "Robot.7z", format: "7z", size_bytes: 3 * 1024 * 1024 })]),
      ),
    });

    const region = await screen.findByRole("region", { name: "Archives" });
    expect(within(region).getByText("Robot.7z")).toBeVisible();
    expect(within(region).getByText("7Z · 3 MB · NAS")).toBeVisible();
  });

  it("asks for the open folder's archives", async () => {
    const app = renderFolder(3, { "GET /api/v1/source-archives": json(page([anArchive()])) });

    await screen.findByRole("region", { name: "Archives" });
    expect(app.requestsWithMethod("GET")[0].url).toContain("collection_id=3");
  });

  it("asks for the root's archives without a folder", async () => {
    const app = renderFolder(null, { "GET /api/v1/source-archives": json(page([anArchive()])) });

    await screen.findByRole("region", { name: "Archives" });
    expect(app.requestsWithMethod("GET")[0].url).not.toContain("collection_id");
  });

  it("downloads an archive from its source", async () => {
    const archive = anArchive({ name: "Robot.7z" });
    const app = renderFolder(3, {
      "GET /api/v1/source-archives": json(page([archive])),
      [`GET /api/v1/source-archives/${archive.id}/download`]: new Response("bytes"),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Download Robot.7z" }));

    await waitFor(() =>
      expect(app.requestsWithMethod("GET").map((request) => request.url)).toContainEqual(
        expect.stringContaining(`/api/v1/source-archives/${archive.id}/download`),
      ),
    );
  });

  it("says why a download was refused", async () => {
    const archive = anArchive({ name: "Robot.7z" });
    renderFolder(3, {
      "GET /api/v1/source-archives": json(page([archive])),
      [`GET /api/v1/source-archives/${archive.id}/download`]: json(
        { detail: "source_archive_changed" },
        409,
      ),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Download Robot.7z" }));

    expect(
      await screen.findByText(
        "This archive changed since the last scan. Scan the source, then download it again.",
      ),
    ).toBeVisible();
  });

  it("loads the next page of a large folder", async () => {
    const first = Array.from({ length: 100 }, () => anArchive());
    const last = anArchive({ name: "zz-last.zip" });
    renderFolder(3, {
      "GET /api/v1/source-archives": (url) =>
        json(url.includes("offset=100") ? page([last], 101) : page(first, 101)),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Show more archives" }));

    expect(await screen.findByText("zz-last.zip")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Show more archives" })).toBeNull();
  });
});
