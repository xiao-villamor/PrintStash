/*
 * The documents that live alongside a folder's models.
 *
 * A build guide, an assembly note, a supplier's datasheet — they belong to the
 * folder, so the list is scoped to it and the scoping is the part that can go
 * wrong. Navigating between folders fires overlapping requests, and a slow
 * response for the folder the user has already left must never present itself
 * as this folder's list. The spinner is therefore derived from the fetch that
 * actually completed rather than from a flag flipped on every navigation.
 *
 * Writing a document creates no row until it is saved, so "New document" opens
 * an editor rather than posting an empty one — otherwise every abandoned draft
 * leaves a blank entry behind.
 *
 * Deleting stops at a confirmation, because a document is the one thing here
 * with no copy on the user's disk.
 */

import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DocumentBrowser } from "@/components/document-browser";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { DocumentListItem } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aDocument(over: Partial<DocumentListItem> = {}): DocumentListItem {
  return {
    id: 3,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    name: "Assembly guide",
    kind: "markdown",
    collection: "parts",
    collection_id: 1,
    multipart_model_id: null,
    model_id: null,
    filename: null,
    effective_role: "admin",
    updated_at: FROZEN_NOW,
    ...over,
  };
}

function renderBrowser(
  options: RenderAppOptions & { documents?: DocumentListItem[]; canCreate?: boolean } = {},
) {
  const { documents = [aDocument()], canCreate = true, routes = {}, ...rest } = options;
  return renderApp(
    <DocumentBrowser collectionId={1} collectionPath="parts" canCreate={canCreate} />,
    {
      routes: { "GET /api/v1/documents": json(documents), ...routes },
      ...rest,
    },
  );
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("DocumentBrowser", () => {
  describe("listing", () => {
    it("names each document in the folder", async () => {
      renderBrowser();

      expect(await screen.findByText("Assembly guide")).toBeInTheDocument();
    });

    it.each(
      ["UTC", "Europe/Madrid", "America/Los_Angeles"].flatMap((zone) =>
        [
          "2026-06-14T11:45:00.123456",
          "2026-06-14T11:45:00.123456Z",
          "2026-06-14T13:45:00.123456+02:00",
        ].map((updated_at) => ({ zone, updated_at })),
      ),
    )("shows the age of an update at $updated_at in $zone", async ({ zone, updated_at }) => {
      vi.stubEnv("TZ", zone);
      const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-06-14T12:00:00.123Z"));
      try {
        renderBrowser({ locale: "en", documents: [aDocument({ updated_at })] });

        expect(await screen.findByRole("link", { name: /Assembly guide/ })).toHaveTextContent(
          "markdown · 15m ago",
        );
      } finally {
        clock.mockRestore();
      }
    });

    it("preserves the invalid date display for an unreadable timestamp", async () => {
      renderBrowser({ locale: "en", documents: [aDocument({ updated_at: "unknown" })] });

      expect(await screen.findByRole("link", { name: /Assembly guide/ })).toHaveTextContent(
        "markdown · Invalid Date",
      );
    });

    it("links each one to its page", async () => {
      renderBrowser();

      expect(await screen.findByRole("link", { name: /Assembly guide/ })).toHaveAttribute(
        "href",
        "/documents/3",
      );
    });

    it("says what kind of document it is", async () => {
      // A PDF and a markdown note open different editors; the badge is how the
      // user knows which they are about to get.
      renderBrowser({ documents: [aDocument({ kind: "pdf", filename: "datasheet.pdf" })] });

      expect(await screen.findByText(/pdf/)).toBeInTheDocument();
    });

    it("asks only for this folder's documents", async () => {
      // The list is folder-scoped; a request without the path returns the whole
      // vault's documents under one folder's heading.
      const { requests } = renderBrowser();

      await screen.findByText("Assembly guide");
      expect(requests().some((call) => call.url.includes("parts"))).toBe(true);
    });

    it("says so when the folder has none", async () => {
      renderBrowser({ documents: [] });

      expect(await screen.findByText("No documents here yet.")).toBeInTheDocument();
    });

    it("tells somebody who may write how to add one", async () => {
      renderBrowser({ documents: [] });

      expect(
        await screen.findByText(
          "Create a markdown doc or upload any file, including spreadsheets and resin slices.",
        ),
      ).toBeInTheDocument();
    });

    it("keeps that hint from somebody who may not", async () => {
      renderBrowser({ documents: [], canCreate: false });

      await screen.findByText("No documents here yet.");
      expect(
        screen.queryByText(
          "Create a markdown doc or upload any file, including spreadsheets and resin slices.",
        ),
      ).toBeNull();
    });

    it("distinguishes document list failure from empty success", async () => {
      renderBrowser({
        routes: { "GET /api/v1/documents": json({ detail: "boom" }, 500) },
      });

      expect(await screen.findByRole("alert")).toBeInTheDocument();
      expect(screen.queryByText("No documents here yet.")).toBeNull();
      expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    });
  });

  it("loads subsequent pages for a read-only Model", async () => {
    const user = userEvent.setup();
    const doc = aDocument({ model_id: 42, effective_role: "view" });
    renderApp(<DocumentBrowser modelId={42} canCreate={false} />, {
      routes: {
        "GET /api/v1/documents?model_id=42&limit=101&offset=0": json(
          Array.from({ length: 101 }, (_, id) => ({ ...doc, id, name: `Guide ${id}` })),
        ),
        "GET /api/v1/documents?model_id=42&limit=101&offset=100": json([
          { ...doc, id: 100, name: "Guide 100" },
        ]),
      },
    });

    await screen.findByText("Guide 0");
    expect(screen.queryByText("Guide 100")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add attachment" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete document" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Next$/ }));
    expect(await screen.findByText("Guide 100")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Next$/ })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /^Previous$/ }));
    expect(await screen.findByText("Guide 0")).toBeInTheDocument();
  });

  it("keeps the empty upload area unavailable to a Model reader", async () => {
    renderApp(<DocumentBrowser modelId={42} canCreate={false} />, {
      routes: { "GET /api/v1/documents?model_id=42&limit=101&offset=0": json([]) },
    });
    expect(await screen.findByText("No attachments yet.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Drop files here or click to upload/ })).toBeNull();
  });

  it("continues attaching dropped files after one file is refused", async () => {
    const uploaded: string[] = [];
    renderApp(<DocumentBrowser modelId={42} canCreate />, {
      routes: {
        "GET /api/v1/documents?model_id=42&limit=101&offset=0": json([]),
        "POST /api/v1/documents": (_url, init) => {
          if (!(init?.body instanceof FormData)) throw new Error("Expected attachment form data");
          const file = init.body.get("file");
          if (!(file instanceof File)) throw new Error("Expected an attachment file");
          uploaded.push(file.name);
          return file.name === "refused.pdf"
            ? json({ detail: "unsupported_file_type" }, 415)
            : json(aDocument({ model_id: 42, name: "Manual", filename: file.name, kind: "pdf" }));
        },
      },
    });
    const area = await screen.findByRole("button", { name: /Drop files here or click to upload/ });
    fireEvent.drop(area, {
      dataTransfer: {
        types: ["Files"],
        files: [new File(["refused"], "refused.pdf"), new File(["accepted"], "manual.pdf")],
      },
    });
    await waitFor(() => expect(uploaded).toEqual(["refused.pdf", "manual.pdf"]));
    await waitFor(() => expect(area).toBeEnabled());
  });

  describe("read recovery", () => {
    it("retries a failed document list", async () => {
      const user = userEvent.setup();
      const app = renderBrowser({
        routes: { "GET /api/v1/documents": json({ detail: "offline" }, 500) },
      });
      await screen.findByRole("alert");
      app.route({ "GET /api/v1/documents": json([aDocument()]) });
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await screen.findByText("Assembly guide")).toBeInTheDocument();
    });

    it("ignores a document list from a previous collection", async () => {
      let resolveOld!: (response: Response) => void;
      const oldResponse = new Promise<Response>((resolve) => {
        resolveOld = resolve;
      });
      const app = renderBrowser({
        routes: {
          "GET /api/v1/documents?collection=parts": () => oldResponse,
          "GET /api/v1/documents?collection=new": json([
            aDocument({ name: "Current notes", collection: "new" }),
          ]),
        },
      });
      await waitFor(() => expect(app.requests()).toHaveLength(1));
      app.rerender(<DocumentBrowser collectionId={2} collectionPath="new" canCreate={true} />);
      expect(await screen.findByText("Current notes")).toBeInTheDocument();
      resolveOld(json([aDocument()]));
      await waitFor(() => expect(screen.queryByText("Assembly guide")).toBeNull());
      expect(screen.getByText("Current notes")).toBeInTheDocument();
    });
  });

  describe("adding one", () => {
    it("offers a way to write a document", async () => {
      renderBrowser();

      expect(await screen.findByRole("button", { name: /New document/ })).toBeInTheDocument();
    });

    it("creates no row until the draft is saved", async () => {
      // Posting on open leaves a blank entry behind for every abandoned draft.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderBrowser();
      await screen.findByText("Assembly guide");

      await user.click(screen.getByRole("button", { name: /New document/ }));

      expect(requestsWithMethod("POST")).toHaveLength(0);
    });

    it("uploads the file the user picked", async () => {
      const user = userEvent.setup();
      const { container, requestsWithMethod } = renderBrowser({
        routes: { "POST /api/v1/documents": json(aDocument({ id: 4, kind: "pdf" })) },
      });
      await screen.findByText("Assembly guide");

      await user.upload(
        container.ownerDocument.querySelector("input[type=file]")!,
        new File(["%PDF"], "datasheet.pdf", { type: "application/pdf" }),
      );

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("documents"))).toBe(
          true,
        ),
      );
    });

    it.each([
      "parts.xlsx",
      "parts.xls",
      "guide.docx",
      "guide.doc",
      "slices.ctb",
      "slices.photon",
      "slices.pwmo",
      "project.custom",
    ])("uploads $0 to the selected collection", async (filename) => {
      const user = userEvent.setup();
      const uploads: FormData[] = [];
      renderBrowser({
        routes: {
          "POST /api/v1/documents": (_url, init) => {
            if (init?.body instanceof FormData) uploads.push(init.body);
            return json(aDocument({ id: 4, kind: "other", filename }));
          },
        },
      });
      await screen.findByText("Assembly guide");
      const file = new File(["binary payload"], filename);
      await user.upload(screen.getByLabelText("Upload file"), file);
      await waitFor(() => expect(uploads[0]?.get("file")).toBe(file));
      expect(uploads[0]?.get("collection_id")).toBe("1");
    });

    it("surfaces an upload the server refused", async () => {
      const user = userEvent.setup();
      const { container } = renderBrowser({
        routes: { "POST /api/v1/documents": json({ detail: "unsupported_file_type" }, 415) },
      });
      await screen.findByText("Assembly guide");

      await user.upload(
        container.ownerDocument.querySelector("input[type=file]")!,
        new File(["x"], "notes.txt", { type: "text/plain" }),
      );

      expect(await screen.findByText("Unsupported file type.")).toBeInTheDocument();
    });

    it("offers nothing to add for somebody who may not write here", async () => {
      renderBrowser({ canCreate: false });

      await screen.findByText("Assembly guide");
      expect(screen.queryByRole("button", { name: /New document/ })).toBeNull();
    });
  });

  describe("deleting one", () => {
    it("asks first", async () => {
      // It is the one thing here with no copy on the user's own disk.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderBrowser();
      await screen.findByText("Assembly guide");

      await user.click(screen.getByTitle("Delete document"));

      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("deletes it once confirmed", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderBrowser({
        routes: { "DELETE /api/v1/documents/3": json(null, 204) },
      });
      await screen.findByText("Assembly guide");
      await user.click(screen.getByTitle("Delete document"));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: /Delete/ }),
      );

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.endsWith("/documents/3"))).toBe(
          true,
        ),
      );
    });

    it("takes it off the list without a reload", async () => {
      const user = userEvent.setup();
      renderBrowser({
        routes: { "DELETE /api/v1/documents/3": json(null, 204) },
      });
      await screen.findByText("Assembly guide");
      await user.click(screen.getByTitle("Delete document"));

      await user.click(
        within(await screen.findByRole("dialog")).getByRole("button", { name: /Delete/ }),
      );

      await waitFor(() => expect(screen.queryByText("Assembly guide")).toBeNull());
    });

    it("offers no deletion on a document the user may only read", async () => {
      renderBrowser({ documents: [aDocument({ effective_role: "view" })] });

      await screen.findByText("Assembly guide");
      expect(screen.queryByTitle("Delete document")).toBeNull();
    });
  });
});
