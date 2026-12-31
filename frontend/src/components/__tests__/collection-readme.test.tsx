/*
 * The description that sits above a folder's models.
 *
 * It is optional, and that shapes everything here: a folder with no description
 * and a viewer who cannot write one renders *nothing*, not an empty box. An
 * always-present placeholder pushes the model grid down on every folder in the
 * vault to advertise a feature most folders will never use.
 *
 * A long description is clamped rather than shown in full, because a technical
 * one runs to screens and buries the list it is supposed to introduce. The
 * "Show more" affordance only appears when there is more to show — offering it
 * over a two-line description is a control that does nothing.
 *
 * Switching folders has to reset the panel in the same render that sees the new
 * id. Fetching in an effect repaints the previous folder's description first,
 * which reads as the new folder having inherited it.
 *
 * Opening a folder is the hot path of browsing the vault, so the description
 * must cost nothing it does not need: a folder the collection list flags as
 * having none is never asked for one, and a folder already read is not read
 * again on the way back.
 *
 * Saving an emptied description means *removing* it, so an empty string travels
 * as null rather than as a description consisting of nothing.
 */

import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CollectionReadme } from "@/components/collection-readme";
import { anEditingBase } from "@/test-support/factories";
import { json, renderApp, type RenderAppOptions, type RouteAnswer } from "@/test-support/render";

const BASE = anEditingBase({ edit_version: 4 });
const SAVED = anEditingBase({ edit_version: 5 });

function renderReadme(
  options: RenderAppOptions & {
    readme?: string | null;
    canEdit?: boolean;
    disabled?: boolean;
    hasReadme?: boolean;
  } = {},
) {
  const {
    readme = null,
    canEdit = true,
    disabled,
    hasReadme = readme !== null,
    routes = {},
    ...rest
  } = options;
  return renderApp(
    <CollectionReadme
      collectionId={5}
      base={BASE}
      canEdit={canEdit}
      disabled={disabled}
      hasReadme={hasReadme}
    />,
    {
      routes: {
        "GET /api/v1/collections/5/readme": json({ readme, ...BASE }),
        "PUT /api/v1/collections/5/readme": json({ readme: "saved", ...SAVED }),
        ...routes,
      },
      ...rest,
    },
  );
}

function readmeReads(requestsWithMethod: (method: string) => { url: string }[], id: number) {
  return requestsWithMethod("GET").filter((call) =>
    call.url.endsWith(`/api/v1/collections/${id}/readme`),
  );
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("CollectionReadme", () => {
  it("keeps the add-description affordance in place, inert, while the library refreshes", async () => {
    renderReadme({ readme: null, disabled: true });

    expect(
      await screen.findByRole("button", { name: /Add a description for this collection/ }),
    ).toBeDisabled();
  });

  describe("a folder with a description", () => {
    it("shows it", async () => {
      renderReadme({ readme: "Brackets for the shelf rig." });

      expect(await screen.findByText("Brackets for the shelf rig.")).toBeInTheDocument();
    });

    it("renders it as markdown rather than as text", async () => {
      // The field is markdown by design; showing the source turns a heading into
      // a line starting with a hash.
      renderReadme({ readme: "# Shelf rig" });

      expect(await screen.findByRole("heading", { name: "Shelf rig" })).toBeInTheDocument();
    });

    it.each([
      { label: "at the collapsed height", height: 192, expandable: false },
      { label: "one pixel beyond the collapsed height", height: 193, expandable: true },
    ])(
      "offers expansion only when text exceeds the limit: $label",
      async ({ height, expandable }) => {
        vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(height);
        renderReadme({ readme: "Height boundary." });

        await screen.findByText("Height boundary.");

        expect(screen.queryByRole("button", { name: "Show more" }) !== null).toBe(expandable);
      },
    );

    it("offers editing to somebody who may write", async () => {
      renderReadme({ readme: "Brackets." });

      expect(await screen.findByRole("button", { name: /Edit/ })).toBeInTheDocument();
    });

    it("offers no editing to a viewer", async () => {
      renderReadme({ readme: "Brackets.", canEdit: false });

      await screen.findByText("Brackets.");
      expect(screen.queryByRole("button", { name: /Edit/ })).toBeNull();
    });
  });

  describe("a folder with none", () => {
    it("never asks the server for one", async () => {
      // The collection list already said there is nothing to read; asking anyway
      // is a round-trip on every folder a user opens.
      const { requestsWithMethod } = renderReadme({ hasReadme: false });

      await screen.findByRole("button", { name: /Add a description for this collection/ });
      expect(readmeReads(requestsWithMethod, 5)).toHaveLength(0);
    });

    it("invites somebody who may write to add one", async () => {
      renderReadme();

      expect(
        await screen.findByRole("button", { name: /Add a description for this collection/ }),
      ).toBeInTheDocument();
    });

    it("renders nothing at all for a viewer", async () => {
      // An empty box on every folder in the vault advertises a feature most
      // folders will never use, and pushes the model grid down to do it.
      const { container } = renderReadme({ canEdit: false });

      await waitFor(() => expect(container.querySelector(".border-b")).toBeNull());
    });
  });

  describe("revisiting a folder", () => {
    it("shows its description without reading it again", async () => {
      const { requestsWithMethod, rerender } = renderReadme({
        readme: "Brackets.",
        routes: { "GET /api/v1/collections/6/readme": json({ readme: "Bolts.", ...BASE }) },
      });
      await screen.findByText("Brackets.");
      rerender(<CollectionReadme collectionId={6} base={BASE} canEdit hasReadme />);
      await screen.findByText("Bolts.");

      rerender(<CollectionReadme collectionId={5} base={BASE} canEdit hasReadme />);

      expect(await screen.findByText("Brackets.")).toBeInTheDocument();
      expect(readmeReads(requestsWithMethod, 5)).toHaveLength(1);
    });

    it("collapses the next folder even when its description has identical text", async () => {
      vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(400);
      const user = userEvent.setup();
      const { rerender } = renderReadme({
        readme: "Tall description.",
        routes: {
          "GET /api/v1/collections/6/readme": json({ readme: "Tall description.", ...BASE }),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Show more" }));
      expect(screen.getByRole("button", { name: "Show less" })).toBeVisible();

      rerender(<CollectionReadme collectionId={6} base={BASE} canEdit hasReadme />);

      expect(await screen.findByRole("button", { name: "Show more" })).toBeVisible();
    });

    it("never shows the previous folder's description on the next one", async () => {
      const { rerender } = renderReadme({ readme: "Brackets." });
      await screen.findByText("Brackets.");

      rerender(<CollectionReadme collectionId={6} base={BASE} canEdit hasReadme={false} />);

      expect(screen.queryByText("Brackets.")).toBeNull();
    });
  });

  describe("writing one", () => {
    it("saves a compact description with Control+Enter", async () => {
      const user = userEvent.setup();
      const app = renderApp(
        <CollectionReadme collectionId={5} base={BASE} canEdit hasReadme={false} compact />,
        {
          routes: {
            "PUT /api/v1/collections/5/readme": json({ readme: "Print upright.", ...SAVED }),
          },
        },
      );
      await user.click(await screen.findByRole("button", { name: /Add a description/ }));
      const input = screen.getByRole("textbox", { name: "Description" });
      expect(input).toHaveFocus();
      await user.type(input, " Print upright. ");
      await user.keyboard("{Control>}{Enter}{/Control}");
      expect(await screen.findByText("Print upright.")).toBeVisible();
      expect(screen.getByRole("button", { name: "Edit" })).toHaveFocus();
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body ?? "{}")).toEqual({
        readme: "Print upright.",
      });
    });

    it("discards a description draft with Escape", async () => {
      const user = userEvent.setup();
      const app = renderReadme({ readme: "Original description." });
      await user.click(await screen.findByRole("button", { name: "Edit" }));
      await user.type(screen.getByRole("textbox", { name: "Description" }), " Discard me.");
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("textbox", { name: "Description" })).toBeNull();
      expect(screen.getByText("Original description.")).toBeVisible();
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("saves what the user wrote", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme();
      await user.click(await screen.findByRole("button", { name: /Add a description/ }));
      await user.type(screen.getByRole("textbox"), "Brackets for the shelf rig.");

      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          readme: "Brackets for the shelf rig.",
        }),
      );
    });

    it("shows the saved description without reading it back", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme({
        routes: { "PUT /api/v1/collections/5/readme": json({ readme: "Shelf rig.", ...SAVED }) },
      });
      await user.click(await screen.findByRole("button", { name: /Add a description/ }));
      await user.type(screen.getByRole("textbox"), "Shelf rig.");

      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(await screen.findByText("Shelf rig.")).toBeInTheDocument();
      expect(readmeReads(requestsWithMethod, 5)).toHaveLength(0);
    });

    it("removes the description when it is emptied", async () => {
      // An empty string is a description consisting of nothing, which still
      // reserves the space above the grid.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme({
        readme: "Brackets.",
        routes: { "PUT /api/v1/collections/5/readme": json({ readme: null, ...SAVED }) },
      });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));
      await user.clear(screen.getByRole("textbox"));

      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("PUT").at(-1)?.body ?? "{}")).toMatchObject({
          readme: null,
        }),
      );
    });

    it("opens the editor on what is already there", async () => {
      const user = userEvent.setup();
      renderReadme({ readme: "Brackets." });

      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      expect(screen.getByRole("textbox")).toHaveValue("Brackets.");
    });

    it("abandons the draft on cancel", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme({ readme: "Brackets." });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));
      await user.type(screen.getByRole("textbox"), " And bolts.");

      await user.click(screen.getByRole("button", { name: "Cancel" }));

      expect(requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("starts the first description from the folder's own version", async () => {
      const user = userEvent.setup();
      const versions: (string | null)[] = [];
      renderReadme({
        routes: {
          "PUT /api/v1/collections/5/readme": (_url, init) => {
            versions.push(new Headers(init?.headers).get("If-Match"));
            return json({ readme: "Brackets.", ...SAVED });
          },
        },
      });
      await user.click(await screen.findByRole("button", { name: /Add a description/ }));
      await user.type(screen.getByRole("textbox"), "Brackets.");

      await user.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() => expect(versions).toEqual([`"collection-5-e${BASE.edit_epoch}-v4"`]));
    });

    it("keeps the editor open when the save is refused", async () => {
      // Closing on failure throws away what the user just wrote.
      const user = userEvent.setup();
      renderReadme({
        readme: "Brackets.",
        routes: { "PUT /api/v1/collections/5/readme": json({ detail: "forbidden" }, 403) },
      });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      await user.click(screen.getByRole("button", { name: "Save" }));

      expect(await screen.findByRole("textbox")).toBeInTheDocument();
    });
  });

  describe("when someone else saved first", () => {
    async function refused(compact = false) {
      const user = userEvent.setup();
      const versions: (string | null)[] = [];
      const save: RouteAnswer = (_url, init) => {
        versions.push(new Headers(init?.headers).get("If-Match"));
        return versions.length === 1
          ? json({ detail: "edit_conflict" }, 412)
          : json({ readme: "My draft.", ...anEditingBase({ edit_version: 10 }) });
      };
      const read = vi
        .fn<() => Response>()
        .mockImplementationOnce(() => json({ readme: "Original.", ...BASE }))
        .mockImplementation(() =>
          versions.length < 2
            ? json({ readme: "Their description.", ...anEditingBase({ edit_version: 9 }) })
            : json({ readme: "My draft.", ...anEditingBase({ edit_version: 10 }) }),
        );
      const app = renderApp(
        <CollectionReadme collectionId={5} base={BASE} canEdit hasReadme compact={compact} />,
        {
          routes: {
            "GET /api/v1/collections/5/readme": read,
            "PUT /api/v1/collections/5/readme": save,
          },
        },
      );
      await user.click(await screen.findByRole("button", { name: /Edit/ }));
      await user.clear(screen.getByRole("textbox"));
      await user.type(screen.getByRole("textbox"), "My draft.");
      await user.click(screen.getByRole("button", { name: "Save" }));
      await user.click(await screen.findByRole("button", { name: "Review latest version" }));
      const latest = await screen.findByRole("region", { name: "Latest saved version" });
      expect(latest).toHaveTextContent("Their description.");
      return { user, app, versions };
    }

    it("keeps the draft beside the saved description", async () => {
      const { app } = await refused();

      expect(screen.getByRole("textbox")).toHaveValue("My draft.");
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });

    it("keeps the draft when the pointer lands outside the compact editor", async () => {
      const { user } = await refused(true);

      await user.click(document.body);

      expect(screen.getByRole("textbox")).toHaveValue("My draft.");
    });

    it("saves the draft over the reviewed version on request", async () => {
      const { user, versions } = await refused();

      await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));

      expect(await screen.findByText("My draft.")).toBeVisible();
      expect(screen.queryByRole("textbox")).toBeNull();
      expect(versions[1]).toBe(`"collection-5-e${BASE.edit_epoch}-v9"`);
    });

    it("continues from the saved description on request", async () => {
      const { user, app } = await refused();

      await user.click(screen.getByRole("button", { name: "Use latest version" }));

      expect(screen.getByRole("textbox")).toHaveValue("Their description.");
      expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
      expect(app.requestsWithMethod("PUT")).toHaveLength(1);
    });
  });

  describe("a description that cannot be read", () => {
    it("is not opened for editing as if it were empty", async () => {
      const user = userEvent.setup();
      renderReadme({
        hasReadme: true,
        routes: { "GET /api/v1/collections/5/readme": json({ detail: "boom" }, 500) },
      });

      await user.click(await screen.findByRole("button", { name: /Add a description/ }));

      expect(await screen.findByText(/The server had a problem/)).toBeVisible();
      expect(screen.queryByRole("textbox")).toBeNull();
    });

    it("treats it as absent rather than as an error", async () => {
      // A folder whose description 500s is still a folder full of models; an
      // error banner above the grid helps nobody.
      renderReadme({
        hasReadme: true,
        routes: { "GET /api/v1/collections/5/readme": json({ detail: "boom" }, 500) },
      });

      expect(await screen.findByRole("button", { name: /Add a description/ })).toBeInTheDocument();
    });
  });
  describe("embedding an image", () => {
    /** A pasted screenshot — how most images reach a folder description. */
    function anImage() {
      return new File(["png-bytes"], "shelf.png", { type: "image/png" });
    }

    it("uploads an image pasted into the editor", async () => {
      // The alternative is asking somebody to host a photo of their own shelf
      // somewhere else and paste a link to it.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme({
        readme: "Brackets.",
        routes: {
          "POST /api/v1/collections/5/images": json({ url: "/api/v1/collections/5/images/1" }),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      fireEvent.paste(screen.getByRole("textbox"), {
        clipboardData: { files: [anImage()], types: ["Files"] },
      });

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/images"))).toBe(true),
      );
    });

    it("writes the uploaded image into the markdown", async () => {
      const user = userEvent.setup();
      renderReadme({
        readme: "Brackets.",
        routes: {
          "POST /api/v1/collections/5/images": json({ url: "/api/v1/collections/5/images/1" }),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      fireEvent.paste(screen.getByRole("textbox"), {
        clipboardData: { files: [anImage()], types: ["Files"] },
      });

      await waitFor(() =>
        expect(screen.getByRole("textbox")).toHaveDisplayValue(/collections\/5\/images\/1/),
      );
    });

    it("uploads an image dropped on the editor", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme({
        readme: "Brackets.",
        routes: {
          "POST /api/v1/collections/5/images": json({ url: "/api/v1/collections/5/images/1" }),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      fireEvent.drop(screen.getByRole("textbox"), {
        dataTransfer: { files: [anImage()], types: ["Files"] },
      });

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("/images"))).toBe(true),
      );
    });

    it("ignores a pasted file that is not an image", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderReadme({ readme: "Brackets." });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      fireEvent.paste(screen.getByRole("textbox"), {
        clipboardData: {
          files: [new File(["x"], "notes.txt", { type: "text/plain" })],
          types: ["Files"],
        },
      });

      await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(0));
    });

    it("surfaces an image the server refused", async () => {
      const user = userEvent.setup();
      renderReadme({
        readme: "Brackets.",
        routes: {
          "POST /api/v1/collections/5/images": json({ detail: "file_too_large" }, 413),
        },
      });
      await user.click(await screen.findByRole("button", { name: /Edit/ }));

      fireEvent.paste(screen.getByRole("textbox"), {
        clipboardData: { files: [anImage()], types: ["Files"] },
      });

      expect(await screen.findByText("File exceeds the upload size limit.")).toBeInTheDocument();
    });
  });
});
