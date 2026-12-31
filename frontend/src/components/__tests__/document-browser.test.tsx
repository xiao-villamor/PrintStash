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
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DocumentBrowser } from "@/components/document-browser";
import { useRouter, useSearchParams } from "@/lib/navigation";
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

function Browser({
  canCreate,
  collection = { id: 1, path: "parts" },
}: {
  canCreate: boolean;
  collection?: { id: number; path: string };
}) {
  const params = useSearchParams();
  const router = useRouter();
  const change = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    router.replace(`/?${next}`);
  };
  return (
    <>
      <button onClick={() => router.replace("/")}>Drop filters</button>
      <DocumentBrowser
        collectionId={collection.id}
        collectionPath={collection.path}
        canCreate={canCreate}
        filter={{ q: params.get("q"), scope: params.get("scope") === "here" ? "here" : "all" }}
        returnHref={`/?${params}`}
        onQueryChange={(q) => change("q", q)}
        onScopeChange={(scope) => change("scope", scope)}
      />
    </>
  );
}

function renderBrowser(
  options: RenderAppOptions & { documents?: DocumentListItem[]; canCreate?: boolean } = {},
) {
  const { documents = [aDocument()], canCreate = true, routes = {}, ...rest } = options;
  return renderApp(<Browser canCreate={canCreate} />, {
    routes: { "GET /api/v1/documents": json(documents), ...routes },
    ...rest,
  });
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
        "/documents/3?return=%2F%3F",
      );
    });

    it("carries the listing's filters into the way back from a document", async () => {
      renderBrowser({ at: "/?c=parts&v=docs&scope=here&q=guide" });

      const link = await screen.findByRole("link", { name: /Assembly guide/ });
      const back = new URL(link.getAttribute("href") ?? "", "http://x").searchParams.get("return");

      expect(back).toBe("/?c=parts&v=docs&scope=here&q=guide");
    });

    it("names the subfolder that holds a document", async () => {
      renderBrowser({ documents: [aDocument({ collection: "parts/hinges" })] });

      expect(await screen.findByText(/parts\/hinges · markdown/)).toBeVisible();
    });

    it("filters as the text is typed", async () => {
      const app = renderBrowser();

      await userEvent.type(await screen.findByRole("searchbox"), "ajuste");

      await waitFor(() => expect(app.requests().at(-1)?.url).toContain("q=ajuste"));
    });

    it("shows a filter that is dropped elsewhere as dropped", async () => {
      renderBrowser({ at: "/?q=guide" });
      expect(await screen.findByRole("searchbox")).toHaveValue("guide");

      await userEvent.click(screen.getByRole("button", { name: "Drop filters" }));

      await waitFor(() => expect(screen.getByRole("searchbox")).toHaveValue(""));
    });

    it("tells a filter without matches from an empty folder", async () => {
      renderBrowser({ at: "/?q=nothing", documents: [] });

      expect(await screen.findByText("No documents match.")).toBeVisible();
      expect(screen.queryByText("No documents here yet.")).toBeNull();
    });

    it("leaves the subfolders out on request", async () => {
      const app = renderBrowser();

      await userEvent.selectOptions(
        await screen.findByRole("combobox", { name: "Subfolders" }),
        "This folder only",
      );

      await waitFor(() => expect(app.requests().at(-1)?.url).toContain("direct=true"));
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
      app.rerender(<Browser canCreate collection={{ id: 2, path: "new" }} />);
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

    it("applies the selected visibility to the uploaded file", async () => {
      const user = userEvent.setup();
      const uploads: FormData[] = [];
      renderBrowser({
        routes: {
          "POST /api/v1/documents": (_url, init) => {
            if (init?.body instanceof FormData) uploads.push(init.body);
            return json(aDocument({ id: 8, kind: "pdf", filename: "Part.pdf" }));
          },
        },
      });
      const choice = await screen.findByRole("combobox", { name: "Show upload in" });
      expect(choice).toHaveValue("direct");
      await user.selectOptions(choice, "subtree");
      await user.upload(screen.getByLabelText("Upload file"), new File(["pdf"], "Part.pdf"));
      await waitFor(() => expect(uploads[0]?.get("model_visibility")).toBe("subtree"));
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
