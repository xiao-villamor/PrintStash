/** A Model's attachments: added together, browsed by kind, and read one after another in place. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SharedDocuments } from "@/components/model-attachments/shared-documents";
import { ModelAttachments } from "@/components/model-attachments";
import { attachmentReader } from "@/components/model-attachments/attachment-reader";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { DocumentListItem } from "@/types";

const LIST = "GET /api/v1/documents?model_id=42&limit=101&offset=0";

function aDocument(over: Partial<DocumentListItem> = {}): DocumentListItem {
  return {
    id: 3,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    name: "Assembly guide",
    kind: "markdown",
    collection: null,
    collection_id: null,
    multipart_model_id: null,
    model_id: 42,
    filename: null,
    effective_role: "admin",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

const PHOTO = aDocument({ id: 1, name: "Finished part", kind: "other", filename: "part.JPG" });
const GUIDE = aDocument({ id: 2, name: "Assembly guide" });
const NOTES = aDocument({ id: 4, name: "Print notes" });

function renderAttachments(documents: DocumentListItem[], routes: RouteTable = {}) {
  const read = (document: DocumentListItem) =>
    json({ ...document, body: `Text of ${document.name}` });
  return renderApp(<ModelAttachments modelId={42} canCreate />, {
    routes: {
      [LIST]: json(documents),
      "GET /api/v1/documents/2": read(GUIDE),
      "GET /api/v1/documents/4": read(NOTES),
      ...routes,
    },
  });
}

describe("SharedDocuments", () => {
  it("pages source links without offering deletion", async () => {
    const user = userEvent.setup();
    const links = Array.from({ length: 101 }, (_, id) => ({
      id: id + 1,
      name: `Guide ${id + 1}`,
      collection_id: 5,
      collection_name: "Kit",
    }));
    renderApp(<SharedDocuments modelId={42} collectionId={5} />, {
      routes: {
        "GET /api/v1/documents/shared?model_id=42&limit=101&offset=0": json(links),
        "GET /api/v1/documents/shared?model_id=42&limit=101&offset=100": json(links.slice(100)),
      },
    });
    expect(await screen.findByRole("heading", { name: "Shared from Kit" })).toBeVisible();
    expect(screen.queryByText("Guide 101")).toBeNull();
    expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("link", { name: "Guide 101" })).toHaveAttribute(
      "href",
      "/documents/101",
    );
  });

  it("recovers a failed shared read", async () => {
    const user = userEvent.setup();
    const url = "GET /api/v1/documents/shared?model_id=42&limit=101&offset=0";
    const app = renderApp(<SharedDocuments modelId={42} collectionId={5} />, {
      routes: { [url]: json({ detail: "unavailable" }, 503) },
    });
    const retry = await screen.findByRole("button", { name: "Retry" });
    app.route({
      [url]: json([{ id: 1, name: "Guide", collection_id: 5, collection_name: "Kit" }]),
    });
    await user.click(retry);
    expect(await screen.findByRole("link", { name: "Guide" })).toBeVisible();
  });
});

describe("ModelAttachments", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads subsequent pages for a read-only Model", async () => {
    const user = userEvent.setup();
    const doc = aDocument({ model_id: 42, effective_role: "view" });
    renderApp(<ModelAttachments modelId={42} canCreate={false} />, {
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
    renderApp(<ModelAttachments modelId={42} canCreate={false} />, {
      routes: { "GET /api/v1/documents?model_id=42&limit=101&offset=0": json([]) },
    });
    expect(await screen.findByText("No attachments yet.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Drop files here or click to upload/ })).toBeNull();
  });

  it("continues attaching dropped files after one file is refused", async () => {
    const uploaded: string[] = [];
    renderApp(<ModelAttachments modelId={42} canCreate />, {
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

  it("shows photos apart from the documents", async () => {
    renderAttachments([PHOTO, GUIDE]);

    await screen.findByRole("heading", { name: "Photos" });
    expect(screen.getByRole("heading", { name: "Documents" })).toBeVisible();
    expect(
      within(screen.getByRole("list")).getByRole("link", { name: "Finished part" }),
    ).toBeVisible();
    expect(
      within(screen.getByRole("list")).queryByRole("link", { name: /Assembly guide/ }),
    ).toBeNull();
  });

  it("attaches files dropped beside the ones already there", async () => {
    const uploaded: string[] = [];
    renderAttachments([GUIDE], {
      "POST /api/v1/documents": (_url, init) => {
        const file = init?.body instanceof FormData ? init.body.get("file") : null;
        if (file instanceof File) uploaded.push(file.name);
        return json(NOTES);
      },
    });

    fireEvent.drop(await screen.findByRole("link", { name: /Assembly guide/ }), {
      dataTransfer: { types: ["Files"], files: [new File(["x"], "photo.png")] },
    });

    await waitFor(() => expect(uploaded).toEqual(["photo.png"]));
  });

  it("counts the files of one upload as they go", async () => {
    let finish!: (response: Response) => void;
    renderAttachments([GUIDE], {
      "POST /api/v1/documents": () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
    });
    const list = await screen.findByRole("link", { name: /Assembly guide/ });

    fireEvent.drop(list, {
      dataTransfer: {
        types: ["Files"],
        files: [new File(["a"], "a.png"), new File(["b"], "b.png")],
      },
    });

    expect(await screen.findByText("Uploading 1 of 2")).toBeVisible();
    finish(json(NOTES));
    expect(await screen.findByText("Uploading 2 of 2")).toBeVisible();
    finish(json(NOTES));
    await waitFor(() => expect(screen.queryByText(/^Uploading/)).toBeNull());
  });

  describe("reading", () => {
    async function openGuide(documents = [GUIDE, NOTES]) {
      const user = userEvent.setup();
      renderAttachments(documents);
      await user.click(await screen.findByRole("link", { name: /Assembly guide/ }));
      return {
        user,
        viewer: within(await screen.findByRole("dialog", { name: "Assembly guide" })),
      };
    }

    it("says which attachment of how many is open", async () => {
      const { viewer } = await openGuide();

      expect(viewer.getByText("Markdown · 1 of 2")).toBeVisible();
      expect(viewer.getByRole("button", { name: "Previous attachment" })).toBeDisabled();
    });

    it("turns to the next attachment", async () => {
      const { user, viewer } = await openGuide();

      await user.click(viewer.getByRole("button", { name: "Next attachment" }));

      const next = within(screen.getByRole("dialog", { name: "Print notes" }));
      expect(await next.findByText("Text of Print notes")).toBeVisible();
      expect(next.getByRole("button", { name: "Next attachment" })).toBeDisabled();
    });

    it("turns with the arrow keys", async () => {
      const { user } = await openGuide();

      await user.keyboard("{ArrowRight}");
      expect(screen.getByRole("dialog", { name: "Print notes" })).toBeVisible();
      await user.keyboard("{ArrowLeft}");
      expect(screen.getByRole("dialog", { name: "Assembly guide" })).toBeVisible();
    });

    it("jumps to any attachment from the list beside it", async () => {
      const { user, viewer } = await openGuide();
      const rail = within(viewer.getByRole("navigation", { name: "Attachments" }));
      expect(rail.getByRole("button", { name: "Assembly guide" })).toHaveAttribute(
        "aria-current",
        "true",
      );

      await user.click(rail.getByRole("button", { name: "Print notes" }));

      expect(screen.getByRole("dialog", { name: "Print notes" })).toBeVisible();
    });

    it("leaves out navigation for a single attachment", async () => {
      const { viewer } = await openGuide([GUIDE]);

      expect(viewer.queryByRole("navigation")).toBeNull();
      expect(viewer.queryByRole("button", { name: "Next attachment" })).toBeNull();
    });

    it("returns to the attachment that opened it", async () => {
      const { user, viewer } = await openGuide();

      await user.click(viewer.getByRole("button", { name: "Close" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(screen.getByRole("link", { name: /Assembly guide/ })).toHaveFocus();
    });
  });

  it("moves an attachment to trash once confirmed", async () => {
    const user = userEvent.setup();
    const { requestsWithMethod } = renderAttachments([PHOTO], {
      "DELETE /api/v1/documents/1": json(null, 204),
    });

    await user.click(await screen.findByRole("button", { name: "Delete Finished part" }));
    expect(requestsWithMethod("DELETE")).toHaveLength(0);
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
    );

    await waitFor(() => expect(requestsWithMethod("DELETE")).toHaveLength(1));
  });

  it("offers a reload when the reader's code cannot be downloaded", async () => {
    const user = userEvent.setup();
    vi.spyOn(attachmentReader, "loaded").mockReturnValue(null);
    vi.spyOn(attachmentReader, "load").mockRejectedValue(new Error("offline"));
    renderAttachments([GUIDE]);

    await user.click(await screen.findByRole("link", { name: /Assembly guide/ }));

    const viewer = await screen.findByRole("dialog", { name: "Assembly guide" });
    expect(await within(viewer).findByRole("button", { name: "Reload page" })).toBeVisible();
  });
});
