/*
 * A document: the one thing in the library that is written here rather than
 * uploaded.
 *
 * Markdown supports editing the text. A binary document supports changes to
 * its name and visibility while keeping the original bytes intact.
 *
 * `/documents/new` is the same page again with no row behind it. The document
 * exists only in this render until the first save POSTs it, so the save has to
 * *create* rather than update — a PUT against id 0 either 404s or, worse, writes
 * over whatever row that id resolves to.
 *
 * The id comes out of the URL, so it is untrusted: a route that cannot be parsed
 * has to say so rather than fetching `/documents/NaN`.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Outlet } from "@tanstack/react-router";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Link } from "@/lib/link";
import DocumentDetailPage from "@/pages/document-detail";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { clearLogin } from "@/lib/auth-store";
import { documentKeys } from "@/lib/queries/documents";
import type { DocumentRead } from "@/types";

function aDocument(over: Partial<DocumentRead> = {}): DocumentRead {
  return {
    id: 3,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    name: "Assembly notes",
    kind: "markdown",
    collection: "parts",
    collection_id: 1,
    model_visibility: "direct",
    multipart_model_id: null,
    model_id: null,
    filename: null,
    effective_role: "edit",
    updated_at: "2026-01-01T00:00:00Z",
    body: "# Notes",
    ...over,
  };
}

function renderDocument(
  options: RenderAppOptions & {
    document?: DocumentRead;
    pdfViewer?: ComponentType<{ file: Blob }>;
    embedded?: { documentId: number; actionsSlot: HTMLElement | null };
  } = {},
) {
  const {
    document: doc = aDocument(),
    pdfViewer,
    embedded,
    at = "/documents/3",
    routePath = options.routerRoutes ? undefined : "/documents/:id",
    routes = {},
    ...rest
  } = options;
  const page = <DocumentDetailPage pdfViewer={pdfViewer} embedded={embedded} />;
  return renderApp(options.routerRoutes ? <Outlet /> : page, {
    at,
    routePath,
    routes: {
      "GET /api/v1/documents/3": json(doc),
      ...routes,
    },
    ...rest,
  });
}

/** A pasted screenshot, which is how most images reach a document. */
function anImage() {
  return new File(["png-bytes"], "diagram.png", { type: "image/png" });
}

function PdfBytes({ file }: { file: Blob }) {
  return <output>{`PDF bytes: ${file.type}:${file.size}`}</output>;
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("DocumentDetailPage", () => {
  describe("a markdown document", () => {
    it("shows the document's name", async () => {
      renderDocument();

      expect(await screen.findByText("Assembly notes")).toBeInTheDocument();
    });

    it("opens in preview rather than in the editor", async () => {
      // Arriving straight in a textarea invites an accidental edit to something
      // the reader only meant to consult.
      renderDocument();

      expect(await screen.findByRole("tab", { name: /Edit/ })).toBeInTheDocument();
    });

    it("offers the editor to someone with write access", async () => {
      const user = userEvent.setup();
      renderDocument();

      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      expect(await screen.findByPlaceholderText(/Write markdown/)).toHaveValue("# Notes");
    });

    it("keeps the editor from a reader", async () => {
      renderDocument({
        document: aDocument({ effective_role: "view" }),
        auth: memberSession(),
      });

      await screen.findByText("Assembly notes");
      expect(screen.queryByRole("tab", { name: /Edit/ })).toBeNull();
    });

    it("returns to preview from the editor", async () => {
      const user = userEvent.setup();
      renderDocument();
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      await user.click(screen.getByRole("tab", { name: /Preview/ }));

      expect(screen.queryByPlaceholderText(/Write markdown/)).toBeNull();
    });

    it("previews the draft being written", async () => {
      const user = userEvent.setup();
      renderDocument();
      await user.click(await screen.findByRole("tab", { name: "Edit" }));
      await user.type(screen.getByRole("textbox", { name: "Document name" }), " v2");
      await user.type(screen.getByPlaceholderText(/Write markdown/), " being written");

      await user.click(screen.getByRole("tab", { name: "Preview" }));

      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Assembly notes v2");
      expect(screen.getByRole("heading", { name: "Notes being written" })).toBeVisible();
      expect(screen.getByText("Unsaved changes")).toBeVisible();
    });

    it("announces the active document mode", async () => {
      const user = userEvent.setup();
      renderDocument();
      const edit = await screen.findByRole("tab", { name: "Edit" });
      const preview = screen.getByRole("tab", { name: "Preview" });

      expect(edit).toHaveAttribute("aria-selected", "false");
      expect(preview).toHaveAttribute("aria-selected", "true");
      await user.click(edit);
      expect(edit).toHaveAttribute("aria-selected", "true");
      expect(preview).toHaveAttribute("aria-selected", "false");
    });

    it("links the embedded document to its full-page editor", async () => {
      const actionsSlot = document.body.appendChild(document.createElement("div"));
      renderDocument({ embedded: { documentId: 3, actionsSlot } });

      expect(await within(actionsSlot).findByRole("link", { name: "Edit" })).toHaveAttribute(
        "href",
        "/documents/3?edit=1",
      );
      expect(screen.queryByRole("tab", { name: "Edit" })).toBeNull();
      expect(screen.queryByRole("link", { name: "Back to model" })).toBeNull();
      actionsSlot.remove();
    });

    it("exports the rendered document through the browser print dialog", async () => {
      const user = userEvent.setup();
      const print = vi.spyOn(window, "print").mockImplementation(() => {});
      renderDocument();

      await user.click(await screen.findByRole("button", { name: "Export as PDF" }));

      expect(print).toHaveBeenCalledOnce();
      const sheet = document.querySelector("article.document-print-sheet");
      expect(sheet?.querySelector("h1")).toHaveTextContent("Assembly notes");
      expect(sheet).toHaveTextContent("Notes");
    });

    it("makes PDF export available again when the browser print dialog fails", async () => {
      const user = userEvent.setup();
      vi.spyOn(window, "print").mockImplementation(() => {
        throw new Error("Print unavailable");
      });
      renderDocument();
      const button = await screen.findByRole("button", { name: "Export as PDF" });

      await user.click(button);

      expect(
        await screen.findByText("This request could not be completed. Try again."),
      ).toBeVisible();
      expect(button).toBeEnabled();
      expect(document.querySelector("article.document-print-sheet")).toBeNull();
    });
  });

  describe("the way back", () => {
    const aGuide = aDocument({ multipart_model_id: 7, model_visibility: null });

    it("returns a guide to the set it belongs to", async () => {
      renderDocument({
        document: aGuide,
        routes: { "GET /api/v1/multipart-models/7": json({ id: 7, name: "Lamp" }) },
      });

      expect(await screen.findByRole("link", { name: "Back to multipart set" })).toHaveAttribute(
        "href",
        "/multipart-models/7",
      );
    });

    it("returns to the collection when that set cannot be opened", async () => {
      const app = renderDocument({
        document: aGuide,
        routes: { "GET /api/v1/multipart-models/7": json({ detail: "forbidden" }, 403) },
      });
      await waitFor(() =>
        expect(app.requests().some(({ url }) => url.includes("multipart-models/7"))).toBe(true),
      );

      expect(screen.getByRole("link", { name: "Back" })).toHaveAttribute(
        "href",
        "/?c=parts&v=docs",
      );
    });
  });

  describe("saving an edit", () => {
    it("keeps a visibility draft when an uncertain save only matches the text", async () => {
      const user = userEvent.setup();
      renderDocument({
        routes: { "PUT /api/v1/documents/3": json({ detail: "unavailable" }, 503) },
      });
      await user.click(await screen.findByRole("tab", { name: "Edit" }));
      const choice = screen.getByRole("combobox", { name: "Show in" });
      await user.selectOptions(choice, "collection");
      await user.click(screen.getByRole("button", { name: "Save" }));
      expect(await screen.findByRole("region", { name: "Your version" })).toHaveTextContent(
        "This collection only",
      );
      expect(choice).toHaveValue("collection");
    });

    it("saves the chosen scope with a new collection note", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument({
        at: "/documents/new?c=parts&cid=1",
        routes: {
          "POST /api/v1/documents": json(aDocument({ id: 9, model_visibility: "subtree" })),
        },
      });
      const choice = await screen.findByRole("combobox", { name: "Show in" });
      expect(choice).toHaveValue("direct");
      await user.selectOptions(choice, "subtree");
      await user.type(screen.getByPlaceholderText(/Write markdown/), "# Kit");
      await user.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST")[0]?.body ?? "{}")).toMatchObject({
          model_visibility: "subtree",
          body: "# Kit",
          collection_id: 1,
        }),
      );
    });

    it("PUTs what the user wrote", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument({
        routes: { "PUT /api/v1/documents/3": json(aDocument({ body: "# Edited" })) },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      const editor = await screen.findByPlaceholderText(/Write markdown/);
      await user.clear(editor);
      await user.type(editor, "# Edited");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          body: "# Edited",
        }),
      );
    });

    it("retains the captured version after a newer background read", async () => {
      const user = userEvent.setup();
      let conditionalHeader: string | null = null;
      const app = renderDocument({
        routes: {
          "PUT /api/v1/documents/3": (_, init) => {
            conditionalHeader = new Headers(init?.headers).get("If-Match");
            return json(aDocument({ edit_version: 3 }));
          },
        },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      app.route({
        "GET /api/v1/documents/3": json(aDocument({ edit_version: 2, body: "Remote" })),
      });
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });

      await user.type(screen.getByPlaceholderText(/Write markdown/), " mine");
      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(conditionalHeader).toBe('"document-3-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"'),
      );
    });

    function besideAnotherWriter(remote: Partial<DocumentRead>) {
      const bases: (string | null)[] = [];
      const app = renderDocument({
        routes: {
          "PUT /api/v1/documents/3": (_, init) => {
            const base = new Headers(init?.headers).get("If-Match");
            bases.push(base);
            if (base?.endsWith('-v1"')) return json({ detail: "edit_conflict" }, 412);
            return json(
              aDocument({ ...remote, ...JSON.parse(String(init?.body)), edit_version: 3 }),
            );
          },
        },
      });
      const saveOver = async (
        edit: (user: ReturnType<typeof userEvent.setup>) => Promise<void>,
      ) => {
        const user = userEvent.setup();
        await user.click(await screen.findByRole("tab", { name: /Edit/ }));
        await edit(user);
        app.route({ "GET /api/v1/documents/3": json(aDocument({ edit_version: 2, ...remote })) });
        await user.click(screen.getByRole("button", { name: "Save" }));
        return user;
      };
      const sent = () => app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body));
      return { app, bases, sent, saveOver };
    }

    const retitle = async (user: ReturnType<typeof userEvent.setup>) => {
      const title = screen.getByRole("textbox", { name: "Document name" });
      await user.clear(title);
      await user.type(title, "New title");
    };
    const rewrite = async (user: ReturnType<typeof userEvent.setup>) => {
      const body = screen.getByPlaceholderText(/Write markdown/);
      await user.clear(body);
      await user.type(body, "My local draft");
    };

    it("sends only the title when only the title changed", async () => {
      const { sent, saveOver } = besideAnotherWriter({});

      await saveOver(retitle);

      await waitFor(() => expect(sent()[0]).toEqual({ name: "New title" }));
    });

    it("keeps a paragraph that another tab saved under a new title", async () => {
      const { sent, bases, saveOver } = besideAnotherWriter({ body: "# Notes\n\nTheir paragraph" });

      await saveOver(retitle);

      expect(await screen.findByText("Their paragraph")).toBeVisible();
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("New title");
      expect(sent()).toEqual([{ name: "New title" }, { name: "New title" }]);
      expect(bases.at(-1)).toContain("-v2");
    });

    it("waits for a decision when both sides changed the text", async () => {
      const { sent, saveOver } = besideAnotherWriter({ body: "Remote changes" });

      await saveOver(rewrite);

      expect(
        await screen.findByRole("region", { name: "Latest saved document" }),
      ).toHaveTextContent("Remote changes");
      expect(screen.getByRole("region", { name: "Your version" })).toHaveTextContent(
        "My local draft",
      );
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
      expect(sent()).toHaveLength(1);
    });

    it("saves the chosen draft over the version that was shown", async () => {
      const { bases, saveOver } = besideAnotherWriter({ body: "Remote changes" });
      const user = await saveOver(rewrite);

      await user.click(await screen.findByRole("button", { name: "Save my version" }));

      expect(await screen.findByText("My local draft")).toBeVisible();
      expect(bases.at(-1)).toContain("-v2");
    });

    it("asks again when a third edit arrives before the decision", async () => {
      const { app, sent, saveOver } = besideAnotherWriter({ body: "Remote changes" });
      const user = await saveOver(rewrite);
      const mine = await screen.findByRole("button", { name: "Save my version" });
      app.route({
        "PUT /api/v1/documents/3": json({ detail: "edit_conflict" }, 412),
        "GET /api/v1/documents/3": json(aDocument({ edit_version: 3, body: "Third edit" })),
      });

      await user.click(mine);

      await waitFor(() =>
        expect(screen.getByRole("region", { name: "Latest saved document" })).toHaveTextContent(
          "Third edit",
        ),
      );
      expect(sent()).toHaveLength(2);
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("My local draft");
    });

    it("asks when a third edit interrupts combining separate fields", async () => {
      const { app, sent, saveOver } = besideAnotherWriter({ body: "Remote changes" });
      app.route({ "PUT /api/v1/documents/3": json({ detail: "edit_conflict" }, 412) });

      await saveOver(retitle);

      expect(await screen.findByRole("button", { name: "Save my version" })).toBeEnabled();
      expect(sent()).toHaveLength(2);
    });

    it("asks before combining across a restored database", async () => {
      const { sent, saveOver } = besideAnotherWriter({
        body: "Remote changes",
        edit_epoch: "b".repeat(32),
      });

      await saveOver(retitle);

      expect(await screen.findByRole("button", { name: "Save my version" })).toBeEnabled();
      expect(sent()).toHaveLength(1);
    });

    it("copies either side of a conflict", async () => {
      const { saveOver } = besideAnotherWriter({ body: "Remote changes" });
      const user = await saveOver(rewrite);

      await user.click(await screen.findByRole("button", { name: "Copy the saved version" }));
      const saved = await navigator.clipboard.readText();
      await user.click(screen.getByRole("button", { name: "Copy your version" }));

      expect([saved, await navigator.clipboard.readText()]).toEqual([
        "Remote changes",
        "My local draft",
      ]);
    });

    it("returns to the same draft when the review is cancelled", async () => {
      const { sent, saveOver } = besideAnotherWriter({ body: "Remote changes" });
      const user = await saveOver(rewrite);

      await user.click(await screen.findByRole("button", { name: "Keep editing" }));

      expect(screen.queryByRole("region", { name: "Your version" })).toBeNull();
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("My local draft");
      expect(sent()).toHaveLength(1);
    });

    it("gives up only the text in conflict for the saved one", async () => {
      const { saveOver } = besideAnotherWriter({ body: "Remote changes" });
      const user = await saveOver(async (typing) => {
        await retitle(typing);
        await rewrite(typing);
      });

      await user.click(await screen.findByRole("button", { name: "Use the saved version" }));

      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("Remote changes");
      expect(screen.getByRole("textbox", { name: "Document name" })).toHaveValue("New title");
    });

    it("confirms a lost acknowledgement through a read without repeating the write", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: {
          "PUT /api/v1/documents/3": () => {
            throw new TypeError("Failed to fetch");
          },
        },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.clear(screen.getByPlaceholderText(/Write markdown/));
      await user.type(screen.getByPlaceholderText(/Write markdown/), "Saved despite disconnect");
      app.route({
        "GET /api/v1/documents/3": json(
          aDocument({ edit_version: 2, body: "Saved despite disconnect" }),
        ),
      });

      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(
        await screen.findByText("Save confirmed from the current document."),
      ).toBeInTheDocument();
      expect(screen.queryByPlaceholderText(/Write markdown/)).toBeNull();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("confirms an uncertain save after the recovery read becomes available", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: {
          "PUT /api/v1/documents/3": () => {
            throw new TypeError("Failed to fetch");
          },
        },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.type(screen.getByPlaceholderText(/Write markdown/), " recovered");
      app.route({ "GET /api/v1/documents/3": json({ detail: "offline" }, 500) });
      await user.click(screen.getByRole("button", { name: "Save" }));
      await screen.findByText(
        "The save was not acknowledged. Your draft is kept. Check the current document before trying again.",
      );
      app.route({
        "GET /api/v1/documents/3": json(aDocument({ edit_version: 2, body: "# Notes recovered" })),
      });

      await user.click(await screen.findByRole("button", { name: "Retry" }));

      expect(
        await screen.findByText("Save confirmed from the current document."),
      ).toBeInTheDocument();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("retains an inaccessible draft without offering another write", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: { "PUT /api/v1/documents/3": json({ detail: "forbidden" }, 403) },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.type(screen.getByPlaceholderText(/Write markdown/), " private draft");
      app.route({ "GET /api/v1/documents/3": json({ detail: "forbidden" }, 403) });

      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(
        await screen.findByText("Document access changed. Your draft is kept here for copying."),
      ).toBeInTheDocument();
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes private draft");
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    });

    it("retains a draft when access is revoked during save recovery", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: { "PUT /api/v1/documents/3": json({ detail: "unavailable" }, 503) },
      });
      await user.click(await screen.findByRole("tab", { name: "Edit" }));
      const editor = screen.getByRole("textbox", { name: "Markdown source" });
      await user.type(editor, " recovered draft");
      app.route({ "GET /api/v1/documents/3": json({ detail: "forbidden" }, 403) });

      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(
        await screen.findByText("Document access changed. Your draft is kept here for copying."),
      ).toBeVisible();
      expect(editor).toHaveValue("# Notes recovered draft");
      expect(editor).toHaveAttribute("readonly");
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("never dispatches a retired document gesture", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: { "PUT /api/v1/documents/3": json(aDocument({ edit_version: 2 })) },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Save" }));
        app.unmount();
        clearLogin();
      });

      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
      expect(app.client.getQueriesData({ queryKey: documentKeys.all })).toEqual([]);
    });

    it("does not publish a retired save after delayed query cancellation", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: { "PUT /api/v1/documents/3": json(aDocument({ edit_version: 2 })) },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      let resume!: () => void;
      const paused = new Promise<void>((resolve) => {
        resume = resolve;
      });
      const cancel = app.client.cancelQueries.bind(app.client);
      await user.type(screen.getByPlaceholderText(/Write markdown/), " edited");
      const spy = vi
        .spyOn(app.client, "cancelQueries")
        .mockImplementationOnce(cancel)
        .mockImplementationOnce(() => paused);

      await user.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
      await act(async () => {
        clearLogin();
        resume();
        await paused;
      });

      await waitFor(() =>
        expect(app.client.getQueriesData({ queryKey: documentKeys.all })).toEqual([]),
      );
      spy.mockRestore();
    });

    it("keeps the editor open when the save is refused", async () => {
      // Dropping back to preview on failure loses the edit with nothing said.
      const user = userEvent.setup();
      renderDocument({
        routes: { "PUT /api/v1/documents/3": json({ detail: "forbidden" }, 403) },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      await user.type(screen.getByPlaceholderText(/Write markdown/), " edited");
      await user.click(screen.getByRole("button", { name: /Save/ }));

      expect(await screen.findByPlaceholderText(/Write markdown/)).toBeInTheDocument();
    });
  });

  describe("leaving with unsaved changes", () => {
    const elsewhere = [
      { path: "/documents/:id", element: <DocumentWithHome /> },
      { path: "/", element: <h1>Home page</h1> },
    ];
    function DocumentWithHome() {
      return (
        <>
          <Link href="/">Home</Link>
          <DocumentDetailPage />
        </>
      );
    }
    async function changed(options: Parameters<typeof renderDocument>[0] = {}) {
      const user = userEvent.setup();
      const app = renderDocument({ routerRoutes: elsewhere, ...options });
      if (!options.at) await user.click(await screen.findByRole("tab", { name: "Edit" }));
      await user.type(await screen.findByPlaceholderText(/Write markdown/), " more");
      return { user, app };
    }
    const leaving = () =>
      screen.findByRole("dialog", { name: "Save your changes before leaving?" });

    it.each([
      { label: "the link back", role: "link" as const, name: "Back" },
      { label: "Home", role: "link" as const, name: "Home" },
    ])("asks before $label drops the text", async ({ role, name }) => {
      const { user } = await changed();

      await user.click(screen.getByRole(role, { name }));

      expect(await leaving()).toBeVisible();
      expect(screen.queryByRole("heading", { name: "Home page" })).toBeNull();
    });

    it("asks from the preview too", async () => {
      const { user } = await changed();
      await user.click(screen.getByRole("tab", { name: "Preview" }));

      await user.click(screen.getByRole("link", { name: "Home" }));

      expect(await leaving()).toBeVisible();
    });

    it("stays with the text when the person goes on editing", async () => {
      const { user } = await changed();
      await user.click(screen.getByRole("link", { name: "Home" }));

      await user.click(within(await leaving()).getByRole("button", { name: "Keep editing" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes more");
    });

    it("saves before it leaves", async () => {
      const { user, app } = await changed({
        routes: { "PUT /api/v1/documents/3": json(aDocument({ edit_version: 2 })) },
      });
      await user.click(screen.getByRole("link", { name: "Home" }));

      await user.click(within(await leaving()).getByRole("button", { name: "Save and leave" }));

      expect(await screen.findByRole("heading", { name: "Home page" })).toBeVisible();
      expect(JSON.parse(app.requestsWithMethod("PUT")[0]?.body ?? "")).toEqual({
        body: "# Notes more",
      });
    });

    it("stays when that save is refused", async () => {
      const { user } = await changed({
        routes: { "PUT /api/v1/documents/3": json({ detail: "invalid" }, 422) },
      });
      await user.click(screen.getByRole("link", { name: "Home" }));

      await user.click(within(await leaving()).getByRole("button", { name: "Save and leave" }));

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes more");
    });

    it("leaves no draft behind after a discard", async () => {
      const { user, app } = await changed();
      await user.click(screen.getByRole("link", { name: "Home" }));

      await user.click(within(await leaving()).getByRole("button", { name: "Discard changes" }));

      expect(await screen.findByRole("heading", { name: "Home page" })).toBeVisible();
      expect(Object.keys(localStorage).filter((key) => key.includes("document-draft"))).toEqual([]);
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("creates a new guide before it leaves", async () => {
      const { user, app } = await changed({
        at: "/documents/new?c=parts&cid=1",
        routes: { "POST /api/v1/documents": json(aDocument({ id: 9 })) },
      });
      await user.click(screen.getByRole("link", { name: "Home" }));

      await user.click(within(await leaving()).getByRole("button", { name: "Save and leave" }));

      expect(await screen.findByRole("heading", { name: "Home page" })).toBeVisible();
      expect(app.requestsWithMethod("POST")).toHaveLength(1);
    });

    it("leaves an untouched new guide without asking", async () => {
      const user = userEvent.setup();
      renderDocument({ routerRoutes: elsewhere, at: "/documents/new" });

      await user.click(await screen.findByRole("link", { name: "Home" }));

      expect(await screen.findByRole("heading", { name: "Home page" })).toBeVisible();
    });
  });

  describe("an interrupted draft", () => {
    async function interrupted(options: Parameters<typeof renderDocument>[0] = {}) {
      const user = userEvent.setup();
      const app = renderDocument(options);
      if (!options.at) await user.click(await screen.findByRole("tab", { name: "Edit" }));
      await user.type(await screen.findByPlaceholderText(/Write markdown/), " interrupted");
      app.unmount();
      return user;
    }
    const offer = () => screen.findByRole("region", { name: "Unsaved draft" });

    it("is offered with its text when the same person returns", async () => {
      const user = await interrupted();
      renderDocument();

      await user.click(within(await offer()).getByRole("button", { name: "Recover draft" }));

      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes interrupted");
      expect(screen.queryByRole("region", { name: "Unsaved draft" })).toBeNull();
    });

    it("still saves over the version it started from", async () => {
      const user = await interrupted();
      let base: string | null = null;
      renderDocument({
        document: aDocument({ edit_version: 5 }),
        routes: {
          "PUT /api/v1/documents/3": (_, init) => {
            base = new Headers(init?.headers).get("If-Match");
            return json(aDocument({ edit_version: 6 }));
          },
        },
      });
      await user.click(within(await offer()).getByRole("button", { name: "Recover draft" }));

      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() => expect(base).toContain("-v1"));
    });

    it("is gone for good once it is discarded", async () => {
      const user = await interrupted();
      const app = renderDocument();
      await user.click(within(await offer()).getByRole("button", { name: "Discard draft" }));
      app.unmount();

      renderDocument();

      await screen.findByRole("tab", { name: "Edit" });
      expect(screen.queryByRole("region", { name: "Unsaved draft" })).toBeNull();
    });

    it("is not offered in another guide that now answers to the same address", async () => {
      await interrupted();

      renderDocument({ document: aDocument({ name: "Another guide", body: "Other words" }) });

      await screen.findByRole("tab", { name: "Edit" });
      expect(screen.queryByRole("region", { name: "Unsaved draft" })).toBeNull();
    });

    it("comes back for a new guide in the same collection", async () => {
      const at = "/documents/new?c=parts&cid=1";
      const user = await interrupted({ at });
      renderDocument({ at });

      await user.click(within(await offer()).getByRole("button", { name: "Recover draft" }));

      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue(" interrupted");
    });

    it.each([
      { label: "another account", options: { auth: memberSession() } },
      {
        label: "another guide",
        options: {
          at: "/documents/4",
          routes: { "GET /api/v1/documents/4": json(aDocument({ id: 4 })) },
        },
      },
      { label: "a new guide elsewhere", options: { at: "/documents/new?c=other&cid=2" } },
    ])("stays hidden from $label", async ({ options }) => {
      await interrupted();

      renderDocument(options);

      await screen.findByRole("tab", { name: "Edit" });
      expect(screen.queryByRole("region", { name: "Unsaved draft" })).toBeNull();
    });
  });

  describe("read recovery", () => {
    it("distinguishes document detail failure from not found", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        routes: { "GET /api/v1/documents/3": json({ detail: "offline" }, 500) },
      });
      expect(await screen.findByRole("alert")).toBeInTheDocument();
      app.route({ "GET /api/v1/documents/3": json(aDocument()) });
      await user.click(screen.getByRole("button", { name: "Retry" }));
      expect(await screen.findByRole("heading", { name: "Assembly notes" })).toBeInTheDocument();
    });

    it("preserves a document draft on background read", async () => {
      const user = userEvent.setup();
      const app = renderDocument();
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      const editor = screen.getByPlaceholderText(/Write markdown/);
      await user.clear(editor);
      await user.type(editor, "# My draft");
      app.route({
        "GET /api/v1/documents/3": json(
          aDocument({ name: "Server rename", body: "# Changed remotely" }),
        ),
      });
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# My draft");
      expect(screen.getByDisplayValue("Assembly notes")).toHaveValue("Assembly notes");
    });

    it("hides cached server content after a denied background read", async () => {
      const app = renderDocument();
      await screen.findByRole("heading", { name: "Assembly notes" });
      app.route({ "GET /api/v1/documents/3": json({ detail: "forbidden" }, 403) });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });

      expect(await screen.findByRole("alert")).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: "Assembly notes" })).toBeNull();
      expect(screen.queryByText("Notes")).toBeNull();
      expect(screen.queryByRole("tab", { name: /Edit/ })).toBeNull();
    });

    it("keeps a captured document base before the first keystroke", async () => {
      const user = userEvent.setup();
      const app = renderDocument();
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      app.route({ "GET /api/v1/documents/3": json(aDocument({ body: "# Changed remotely" })) });
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes");
    });
  });

  describe("background freshness", () => {
    it("keeps an editor draft available after a failed refetch", async () => {
      const user = userEvent.setup();
      const app = renderDocument();
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.type(screen.getByPlaceholderText(/Write markdown/), " locally edited");
      app.route({ "GET /api/v1/documents/3": json({ detail: "offline" }, 500) });
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });
      expect(await screen.findByRole("alert")).toBeInTheDocument();
      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes locally edited");
    });

    it("keeps a confirmed document save across a late read", async () => {
      let resolveRead!: (response: Response) => void;
      let resolveWrite!: (response: Response) => void;
      const lateRead = new Promise<Response>((resolve) => {
        resolveRead = resolve;
      });
      const write = new Promise<Response>((resolve) => {
        resolveWrite = resolve;
      });
      const user = userEvent.setup();
      const app = renderDocument({ routes: { "PUT /api/v1/documents/3": () => write } });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      const name = screen.getByDisplayValue("Assembly notes");
      await user.clear(name);
      await user.type(name, "Saved title");
      await user.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
      app.route({ "GET /api/v1/documents/3": () => lateRead });
      const refetch = app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      await waitFor(() =>
        expect(app.requests().filter((request) => request.method === "GET")).toHaveLength(2),
      );
      await act(async () => {
        resolveWrite(json(aDocument({ name: "Saved title", edit_version: 2 })));
      });
      expect(await screen.findByRole("heading", { name: "Saved title" })).toBeInTheDocument();
      await act(async () => {
        resolveRead(json(aDocument()));
        await refetch;
      });
      expect(screen.getByRole("heading", { name: "Saved title" })).toBeInTheDocument();
    });

    it("keeps the next document draft across an earlier route save", async () => {
      let respond!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        respond = resolve;
      });
      const user = userEvent.setup();
      renderApp(
        <>
          <Link href="/documents/4">Next document</Link>
          <DocumentDetailPage />
        </>,
        {
          at: "/documents/3",
          routePath: "/documents/:id",
          routes: {
            "GET /api/v1/documents/3": json(aDocument()),
            "GET /api/v1/documents/4": json(aDocument({ id: 4, name: "Next notes" })),
            "PUT /api/v1/documents/3": () => pending,
          },
        },
      );
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.click(screen.getByRole("button", { name: "Save" }));
      await user.click(screen.getByRole("link", { name: "Next document" }));
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.type(screen.getByPlaceholderText(/Write markdown/), " next draft");

      await act(async () => {
        respond(json(aDocument({ edit_version: 2 })));
        await pending;
      });

      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes next draft");
      expect(screen.getByRole("textbox", { name: "Document name" })).toHaveValue("Next notes");
    });

    it("releases protected preview bytes after a denied read", async () => {
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:revoked-image");
      const revoke = vi.spyOn(URL, "revokeObjectURL");
      const app = renderDocument({
        document: aDocument({ kind: "other", filename: "diagram.png", body: null }),
        routes: {
          "GET /api/v1/documents/3/file": new Response("png", {
            headers: { "content-type": "image/png" },
          }),
        },
      });
      await screen.findByRole("img", { name: "Assembly notes" });
      app.route({ "GET /api/v1/documents/3": json({ detail: "forbidden" }, 403) });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });

      await screen.findByRole("alert");
      expect(screen.queryByRole("img")).toBeNull();
      expect(revoke).toHaveBeenCalledWith("blob:revoked-image");
    });

    it("keeps binary preview bytes across a metadata refresh", async () => {
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:guide-image");
      const revoke = vi.spyOn(URL, "revokeObjectURL");
      const binary = aDocument({ kind: "other", filename: "diagram.png", body: null });
      const app = renderDocument({
        document: binary,
        routes: {
          "GET /api/v1/documents/3/file": new Response("png", {
            headers: { "content-type": "image/png" },
          }),
        },
      });
      expect(await screen.findByRole("img", { name: "Assembly notes" })).toHaveAttribute(
        "src",
        "blob:guide-image",
      );
      app.route({ "GET /api/v1/documents/3": json({ ...binary, name: "Renamed image" }) });
      await act(async () => {
        await app.client.invalidateQueries({ queryKey: documentKeys.detail(3) });
      });
      expect(await screen.findByRole("img", { name: "Renamed image" })).toHaveAttribute(
        "src",
        "blob:guide-image",
      );
      expect(app.requests().filter((request) => request.url.endsWith("/file"))).toHaveLength(1);
      app.unmount();
      expect(revoke).toHaveBeenCalledWith("blob:guide-image");
    });
  });

  describe("a new document", () => {
    it("opens straight in the editor", async () => {
      renderDocument({ at: "/documents/new" });

      expect(await screen.findByPlaceholderText(/Write markdown/)).toBeInTheDocument();
    });

    it("creates the row rather than updating one", async () => {
      // There is no row behind `/documents/new`, so a PUT would either 404 or
      // write over whatever id 0 resolves to.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument({
        at: "/documents/new",
        routes: { "POST /api/v1/documents": json(aDocument({ id: 9 })) },
      });
      const editor = await screen.findByPlaceholderText(/Write markdown/);
      await user.type(editor, "# Fresh");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.endsWith("/documents"))).toBe(
          true,
        ),
      );
    });

    it("files the new document in the collection the URL named", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument({
        at: "/documents/new?c=parts&cid=1",
        routes: { "POST /api/v1/documents": json(aDocument({ id: 9 })) },
      });
      await user.type(await screen.findByPlaceholderText(/Write markdown/), "# Fresh");

      await user.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          collection_id: 1,
        }),
      );
    });

    function renderUnansweredCreate(answers: (() => Response | Promise<Response>)[]) {
      const keys: (string | null)[] = [];
      renderDocument({
        at: "/documents/new",
        routes: {
          "POST /api/v1/documents": (_url, init) => {
            keys.push(new Headers(init?.headers).get("Idempotency-Key"));
            const answer = answers.shift();
            if (!answer) throw new Error("One save more than the test expects");
            return answer();
          },
          "GET /api/v1/documents/9": json(aDocument({ id: 9, name: "Created once" })),
        },
      });
      return keys;
    }
    const lost = () => Promise.reject(new TypeError("Failed to fetch"));
    const created = () => json(aDocument({ id: 9, name: "Created once" }));

    it("saves again under the same request when the answer was lost", async () => {
      const user = userEvent.setup();
      const keys = renderUnansweredCreate([lost, created]);
      await user.type(await screen.findByPlaceholderText(/Write markdown/), "Oil the parts");
      const save = screen.getByRole("button", { name: /Save/ });

      await user.click(save);
      await waitFor(() => expect(keys).toHaveLength(1));
      await waitFor(() => expect(save).toBeEnabled());
      await user.click(save);

      expect(await screen.findByDisplayValue("Created once")).toBeInTheDocument();
      expect(keys[0]).toMatch(/^[0-9a-f]{32}$/);
      expect(keys).toEqual([keys[0], keys[0]]);
    });

    it("starts a new request once the server says the first one is spent", async () => {
      const user = userEvent.setup();
      const spent = () => json({ detail: "document_request_conflict" }, 409);
      const keys = renderUnansweredCreate([lost, spent, created]);
      await user.type(await screen.findByPlaceholderText(/Write markdown/), "Oil the parts");
      const save = screen.getByRole("button", { name: /Save/ });

      for (const attempt of [1, 2, 3]) {
        await waitFor(() => expect(save).toBeEnabled());
        await user.click(save);
        await waitFor(() => expect(keys).toHaveLength(attempt));
      }

      expect(await screen.findByDisplayValue("Created once")).toBeInTheDocument();
      expect(keys[1]).toBe(keys[0]);
      expect(keys[2]).not.toBe(keys[0]);
    });
  });

  describe("a binary document", () => {
    it("offers a download rather than an editor", async () => {
      renderDocument({
        document: aDocument({ kind: "pdf", filename: "manual.pdf", body: null }),
      });

      expect(await screen.findByRole("button", { name: /Download/ })).toBeInTheDocument();
      expect(screen.queryByRole("tab", { name: /Edit/ })).toBeNull();
    });

    it("downloads the protected attachment using its original filename", async () => {
      const user = userEvent.setup();
      const objectUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:attachment");
      const releaseUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
      const downloads: string[] = [];
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
        function (this: HTMLAnchorElement) {
          downloads.push(this.download);
        },
      );
      renderDocument({
        document: aDocument({ kind: "other", filename: "parts-list.csv", body: null }),
        routes: {
          "GET /api/v1/documents/3/file": new Response("nut,bolt", {
            headers: { "content-type": "text/csv" },
          }),
        },
      });

      await user.click(await screen.findByRole("button", { name: "Download" }));

      await waitFor(() => expect(downloads).toEqual(["parts-list.csv"]));
      expect(objectUrl).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({ size: 8, type: "text/csv" }),
      );
      expect(releaseUrl).toHaveBeenCalledWith("blob:attachment");
    });

    it("previews an uploaded guide image", async () => {
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:guide-image");
      renderDocument({
        document: aDocument({
          name: "Exploded view",
          kind: "other",
          filename: "exploded.png",
          body: null,
        }),
        routes: {
          "GET /api/v1/documents/3/file": new Response("png", {
            headers: { "content-type": "image/png" },
          }),
        },
      });

      expect(await screen.findByRole("img", { name: "Exploded view" })).toHaveAttribute(
        "src",
        "blob:guide-image",
      );
    });

    it("passes protected PDF bytes directly to the viewer", async () => {
      renderDocument({
        document: aDocument({ kind: "pdf", filename: "manual.pdf", body: null }),
        pdfViewer: PdfBytes,
        routes: {
          "GET /api/v1/documents/3/file": new Response("pdf-bytes", {
            headers: { "content-type": "application/pdf" },
          }),
        },
      });

      expect(await screen.findByText("PDF bytes: application/pdf:9")).toBeInTheDocument();
    });

    it("opens the protected preview after retrying a failed read", async () => {
      const user = userEvent.setup();
      const app = renderDocument({
        document: aDocument({ kind: "pdf", filename: "manual.pdf", body: null }),
        pdfViewer: PdfBytes,
        routes: { "GET /api/v1/documents/3/file": json({ detail: "unavailable" }, 503) },
      });
      const retry = await screen.findByRole("button", { name: "Retry" });
      app.route({
        "GET /api/v1/documents/3/file": new Response("pdf-bytes", {
          headers: { "content-type": "application/pdf" },
        }),
      });

      await user.click(retry);

      expect(await screen.findByText("PDF bytes: application/pdf:9")).toBeVisible();
      expect(retry).not.toBeInTheDocument();
    });

    it("keeps the download available when a video cannot be decoded", async () => {
      vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:build-video");
      renderDocument({
        document: aDocument({
          name: "Build video",
          kind: "other",
          filename: "build.MP4",
          body: null,
        }),
        routes: { "GET /api/v1/documents/3/file": new Response("not a video") },
      });

      fireEvent.error(await screen.findByLabelText("Build video"));

      expect(await screen.findByRole("alert")).toHaveTextContent("Use Download to open it.");
      expect(screen.getByRole("button", { name: "Download" })).toBeEnabled();
    });
  });

  describe("a route that names nothing", () => {
    it("says so rather than fetching an unparseable id", async () => {
      const { requests } = renderDocument({ at: "/documents/not-a-number" });

      await waitFor(() => expect(requests().some((call) => call.url.includes("NaN"))).toBe(false));
    });

    it("says so when the document is gone", async () => {
      renderDocument({
        routes: { "GET /api/v1/documents/3": json({ detail: "not_found" }, 404) },
      });

      await waitFor(() => expect(screen.queryByText("Assembly notes")).toBeNull());
    });
  });
  describe("embedding images", () => {
    it("uploads an image pasted into the editor", async () => {
      // The alternative is asking somebody to host a photo of their own printer
      // somewhere else and paste a link.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument({
        routes: {
          "POST /api/v1/documents/3/images": json({ url: "/api/v1/documents/3/images/1" }),
        },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      fireEvent.paste(screen.getByPlaceholderText(/Write markdown/), {
        clipboardData: { files: [anImage()], types: ["Files"] },
      });

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/images"))).toBe(true),
      );
    });

    it("writes the uploaded image into the markdown", async () => {
      const user = userEvent.setup();
      renderDocument({
        routes: {
          "POST /api/v1/documents/3/images": json({ url: "/api/v1/documents/3/images/1" }),
        },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      fireEvent.paste(screen.getByPlaceholderText(/Write markdown/), {
        clipboardData: { files: [anImage()], types: ["Files"] },
      });

      await waitFor(() =>
        expect(screen.getByPlaceholderText(/Write markdown/)).toHaveDisplayValue(
          /documents\/3\/images\/1/,
        ),
      );
    });

    it("keeps the next document draft across an earlier image upload", async () => {
      let respond!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        respond = resolve;
      });
      const user = userEvent.setup();
      const app = renderApp(
        <>
          <Link href="/documents/4">Next document</Link>
          <DocumentDetailPage />
        </>,
        {
          at: "/documents/3",
          routePath: "/documents/:id",
          routes: {
            "GET /api/v1/documents/3": json(aDocument()),
            "GET /api/v1/documents/4": json(aDocument({ id: 4, name: "Next notes" })),
            "POST /api/v1/documents/3/images": () => pending,
          },
        },
      );
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      fireEvent.paste(screen.getByPlaceholderText(/Write markdown/), {
        clipboardData: { files: [anImage()] },
      });
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
      await user.click(screen.getByRole("link", { name: "Next document" }));
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));
      await user.type(screen.getByPlaceholderText(/Write markdown/), " next draft");

      await act(async () => {
        respond(json({ url: "/api/v1/documents/3/images/1" }));
        await pending;
      });

      expect(screen.getByPlaceholderText(/Write markdown/)).toHaveValue("# Notes next draft");
      expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    });

    it("uploads an image dropped on the editor", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument({
        routes: {
          "POST /api/v1/documents/3/images": json({ url: "/api/v1/documents/3/images/1" }),
        },
      });
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      fireEvent.drop(screen.getByPlaceholderText(/Write markdown/), {
        dataTransfer: { files: [anImage()], types: ["Files"] },
      });

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/images"))).toBe(true),
      );
    });

    it("refuses to attach an image to a document that has no row yet", async () => {
      // The upload endpoint is keyed by document id, and an unsaved draft has
      // none — so the image would be posted at nothing.
      renderDocument({ at: "/documents/new" });
      await screen.findByPlaceholderText(/Write markdown/);

      fireEvent.paste(screen.getByPlaceholderText(/Write markdown/), {
        clipboardData: { files: [anImage()], types: ["Files"] },
      });

      expect(
        await screen.findByText("Save the document before adding images."),
      ).toBeInTheDocument();
    });

    it("ignores a pasted file that is not an image", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderDocument();
      await user.click(await screen.findByRole("tab", { name: /Edit/ }));

      fireEvent.paste(screen.getByPlaceholderText(/Write markdown/), {
        clipboardData: {
          files: [new File(["x"], "notes.txt", { type: "text/plain" })],
          types: ["Files"],
        },
      });

      await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(0));
    });
  });
});
