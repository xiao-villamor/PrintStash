/** Multipart browser/editor behaviour for fixed parts, alternatives, and unavailable Models. */
import "@testing-library/jest-dom/vitest";

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { Outlet, useLocation } from "@tanstack/react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { multipartDetailOptions } from "@/features/library/multipart";
import { clearLogin } from "@/lib/auth-store";
import { queryKeys } from "@/lib/query-client";
import { MultipartModelCard } from "@/components/multipart-model-card";
import { MultipartModelDetailPage } from "@/components/multipart-model-browser";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { aCollectionNode } from "@/test-support/factories";
import {
  json,
  renderApp as renderApplication,
  type RouteTable,
  type RenderAppOptions,
} from "@/test-support/render";
import type { CollectionRead, MultipartModelRead } from "@/types";

function renderApp(ui: ReactElement, options: RenderAppOptions = {}) {
  return renderApplication(ui, {
    ...options,
    routes: {
      "GET /api/v1/multipart-models/7/candidates": json([]),
      ...options.routes,
    },
  });
}

afterEach(() => vi.restoreAllMocks());

function aGuide() {
  return {
    id: 44,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    name: "Assembly",
    kind: "pdf" as const,
    collection: null,
    collection_id: null,
    multipart_model_id: 7,
    model_id: null,
    filename: "assembly.pdf",
    effective_role: "admin" as const,
    updated_at: "2026-01-02T00:00:00Z",
  };
}

function aMultipart(over: Partial<MultipartModelRead> = {}): MultipartModelRead {
  return {
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    id: 7,
    name: "Desk organiser",
    slug: "desk-organiser",
    description: null,
    collection: null,
    collection_id: null,
    collection_label: null,
    part_count: 0,
    available_part_count: 0,
    model_count: 0,
    guide_count: 0,
    cover_model_id: null,
    cover_image_url: null,
    cover_image_uploaded: false,
    cover_thumbnail_url: null,
    starred: false,
    member_model_ids: [],
    tags: [],
    effective_role: "admin",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    parts: [],
    guides: [],
    ...over,
  };
}

const model = {
  id: 12,
  choice_id: 101,
  name: "Desk base",
  slug: "desk-base",
  thumbnail_url: null,
  source_file_count: 1,
  gcode_revision_count: 2,
  known_good_revision_count: 1,
  available: true,
};

const alternative = {
  id: 13,
  choice_id: 102,
  name: "Desk base compact",
  slug: "desk-base-compact",
  thumbnail_url: null,
  source_file_count: 2,
  gcode_revision_count: 1,
  known_good_revision_count: 0,
  available: true,
};

const collection: CollectionRead = {
  id: 3,
  name: "Parts",
  slug: "parts",
  path: "parts",
  parent_id: null,
  model_count: 4,
  effective_role: "admin",
  tags: [],
  has_readme: false,
  edit_epoch: "a".repeat(32),
  edit_version: 1,
};

/** Empty sets enter the editor through the prototype's first-part picker. */
async function openMultipartEditor(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByRole("heading", { name: "Pieces to print" });
  const edit = screen.queryByRole("button", { name: "Edit multipart set" });
  if (edit) {
    await user.click(edit);
    return;
  }
  await user.click(screen.getByRole("button", { name: "Add a part" }));
  const picker = await screen.findByRole("dialog", { name: "Choose existing models" });
  await user.click(within(picker).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
}

function renderEditor(
  parts: MultipartModelRead["parts"] = [
    { id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] },
  ],
  saved = json(aMultipart()),
) {
  return renderApp(<MultipartModelDetailPage />, {
    at: "/multipart-models/7",
    routePath: "/multipart-models/:id",
    routes: {
      "GET /api/v1/multipart-models/7": json(aMultipart({ parts, part_count: parts.length })),
      "PUT /api/v1/multipart-models/7": saved,
    },
  });
}

describe("MultipartModelDetailPage", () => {
  it.each(["0", "1.5", "10001"])("points at a quantity of %s instead of saving", async (typed) => {
    const user = userEvent.setup();
    const app = renderEditor();
    await openMultipartEditor(user);
    fireEvent.change(screen.getByLabelText("Units per object"), { target: { value: typed } });

    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(screen.getByRole("alert")).toHaveTextContent("Enter a whole number from 1 to 10,000.");
    expect(screen.getByLabelText("Units per object")).toHaveFocus();
    expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("points at the second part when two share a name", async () => {
    const user = userEvent.setup();
    const app = renderEditor([
      { id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] },
      { id: 2, name: " base ", quantity: 1, sort_order: 1, models: [alternative] },
    ]);
    await openMultipartEditor(user);

    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(screen.getByRole("alert")).toHaveTextContent("Another part already has this name.");
    expect(screen.getAllByLabelText("Part name")[1]).toHaveFocus();
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("points at the set name when another set already uses it", async () => {
    const user = userEvent.setup();
    renderEditor(undefined, json({ detail: "multipart_model_slug_exists" }, 409));
    await openMultipartEditor(user);

    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Another multipart set already uses this name.",
    );
    expect(screen.getByLabelText("Name")).toHaveFocus();
    expect(screen.queryByText(/Check your access/)).not.toBeInTheDocument();
  });

  it("still reports a permission refusal as one", async () => {
    const user = userEvent.setup();
    renderEditor(undefined, json({ detail: "collection_permission_denied" }, 403));
    await openMultipartEditor(user);

    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("You don't have permission");
  });

  it("counts the parts that can be used apart from the total", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({ part_count: 3, available_part_count: 2, model_count: 3 }),
        ),
      },
    });

    expect(await screen.findByText("2 of 3 parts available")).toBeVisible();
  });

  it("deletes a multipart set directly from its detail header", async () => {
    const user = userEvent.setup();
    const app = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7?return=%2F%3Ftype%3Dmultipart",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "DELETE /api/v1/multipart-models/7": json(null, 204),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Move to Trash" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Move to Trash",
      }),
    );
    await waitFor(() =>
      expect(app.requestsWithMethod("DELETE").map((r) => r.url)).toEqual([
        "/api/v1/multipart-models/7",
      ]),
    );
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Desk organiser" })).not.toBeInTheDocument(),
    );
  });

  it("summarises readiness for every part plus the set total", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            part_count: 4,
            model_count: 5,
            parts: [
              { id: 1, name: "Base", sort_order: 0, quantity: 1, models: [model] },
              {
                id: 2,
                name: "Lid",
                sort_order: 1,
                quantity: 2,
                models: [
                  { ...model, id: 20, choice_id: 201, name: "Lid", gcode_revision_count: 0 },
                ],
              },
              { id: 3, name: "Handle", sort_order: 2, quantity: 1, models: [model, alternative] },
              {
                id: 4,
                name: "Gone",
                sort_order: 3,
                quantity: 1,
                models: [{ ...model, id: 30, choice_id: 301, available: false }],
              },
            ],
          }),
        ),
      },
    });
    await screen.findByRole("heading", { name: "Pieces to print" });
    expect(screen.getByText("Known good", { selector: "[data-tone]" })).toHaveAttribute(
      "data-tone",
      "success",
    );
    expect(screen.getByText("No G-code")).toHaveAttribute("data-tone", "warning");
    expect(screen.getByText("Choose variant")).toHaveAttribute("data-tone", "warning");
    expect(screen.getByText("Unavailable")).toHaveAttribute("data-tone", "destructive");
    const progress = screen.getByRole("progressbar", { name: "Parts with G-code" });
    expect(progress).toHaveAttribute("aria-valuenow", "2");
    expect(progress).toHaveAttribute("aria-valuemax", "4");
    expect(screen.getByText("2 of 4 parts")).toBeVisible();
    expect(screen.queryByText("Ready to print")).not.toBeInTheDocument();
  });

  it("tells parts that only have G-code from validated ones", async () => {
    const part = { sort_order: 0, quantity: 1 };
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            parts: [
              { ...part, id: 1, name: "Base", models: [model] },
              { ...part, id: 2, name: "Lid", models: [alternative] },
              {
                ...part,
                id: 3,
                name: "Hinge",
                models: [{ ...alternative, id: 14, choice_id: 103 }],
              },
            ],
          }),
        ),
      },
    });
    await screen.findByRole("heading", { name: "Pieces to print" });

    expect(screen.getAllByText("Has G-code")).toHaveLength(2);
    expect(screen.getByText("3 of 3 parts")).toBeVisible();
    expect(screen.getByText("1 of 3 parts known good")).toBeVisible();
  });

  it("shows no readiness progress for a set without parts", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });
    await screen.findByRole("heading", { name: "Pieces to print" });
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("keeps the detail available after deletion fails", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "DELETE /api/v1/multipart-models/7": json({ detail: "permission_denied" }, 403),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Move to Trash" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Move to Trash",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("heading", { name: "Desk organiser" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Move to Trash" })).toBeEnabled();
  });

  it("hides direct deletion for viewers", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart({ effective_role: "view" })) },
    });
    await screen.findByRole("heading", { name: "Desk organiser" });
    expect(screen.queryByRole("button", { name: "Move to Trash" })).not.toBeInTheDocument();
  });

  it.each(["admin", "view"] as const)(
    "opens the 3MF export of the set with %s access",
    async (effective_role) => {
      const user = userEvent.setup();
      renderApp(<MultipartModelDetailPage />, {
        at: "/multipart-models/7",
        routePath: "/multipart-models/:id",
        routes: {
          "GET /api/v1/multipart-models/7": json(aMultipart({ effective_role })),
          "GET /api/v1/multipart-models/7/export": json({ parts: [], unavailable_parts: 0 }),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Export 3MF" }));

      expect(await screen.findByText("This set has no parts to export.")).toBeVisible();
    },
  );

  it.each(["admin", "view"] as const)(
    "offers contextual build history with %s access",
    async (effective_role) => {
      renderApp(<MultipartModelDetailPage />, {
        at: "/multipart-models/7",
        routePath: "/multipart-models/:id",
        seed: [[queryKeys.multipartModel(7), aMultipart({ effective_role })]],
        routes: { "GET /api/v1/multipart-models/7": json(aMultipart({ effective_role })) },
      });
      expect(await screen.findByRole("link", { name: "Build history" })).toHaveAttribute(
        "href",
        "/builds?set=7",
      );
      expect(
        screen
          .queryAllByRole("link", { name: "Create build" })
          .map((link) => link.getAttribute("href")),
      ).toEqual(effective_role === "admin" ? ["/builds?multipart=7"] : []);
    },
  );

  it("reflects an authorized Multipart refresh after a confirmed save", async () => {
    const user = userEvent.setup();
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: { "PUT /api/v1/multipart-models/7": json(aMultipart({ edit_version: 2 })) },
    });
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("heading", { name: "Pieces to print" });

    act(() =>
      view.client.setQueryData(
        queryKeys.multipartModel(7),
        aMultipart({ name: "Authorized update", edit_version: 7 }),
      ),
    );

    expect(await screen.findByRole("heading", { name: "Authorized update" })).toBeVisible();
  });

  it("preserves the Multipart draft base during refresh", async () => {
    const user = userEvent.setup();
    const versions: (string | null)[] = [];
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "PUT /api/v1/multipart-models/7": (_url, init) => {
          versions.push(new Headers(init?.headers).get("If-Match"));
          return json({ detail: "edit_conflict" }, 412);
        },
      },
    });
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "My composition");

    act(() =>
      view.client.setQueryData(
        queryKeys.multipartModel(7),
        aMultipart({ name: "Remote composition", edit_version: 7 }),
      ),
    );
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(versions).toEqual(['"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("My composition");
  });

  it("preserves a Multipart draft on edit conflict", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [
        [
          queryKeys.multipartModel(7),
          aMultipart({
            parts: [{ id: 1, name: "Base", quantity: 2, sort_order: 0, models: [model] }],
          }),
        ],
      ],
      routes: { "PUT /api/v1/multipart-models/7": json({ detail: "edit_conflict" }, 412) },
    });
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "My composition");

    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("My composition");
    expect(screen.getByDisplayValue("Base")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("retries Multipart editing only after explicit review", async () => {
    const user = userEvent.setup();
    const versions: (string | null)[] = [];
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({ name: "Other editor", edit_version: 7 }),
        ),
        "PUT /api/v1/multipart-models/7": (_url, init) => {
          versions.push(new Headers(init?.headers).get("If-Match"));
          return versions.length === 1
            ? json({ detail: "edit_conflict" }, 412)
            : json(aMultipart({ name: "My composition", edit_version: 9 }));
        },
      },
    });
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "My composition");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(await screen.findByRole("dialog", { name: "Latest saved version" })).toHaveTextContent(
      "Other editor",
    );
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));

    expect(await screen.findByRole("heading", { name: "Pieces to print" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "My composition" })).toBeVisible();
    expect(versions).toEqual([
      '"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"',
      '"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v7"',
    ]);
  });

  it("adopts reviewed Multipart values without a write", async () => {
    const user = userEvent.setup();
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({ name: "Reviewed composition", edit_version: 7 }),
        ),
        "PUT /api/v1/multipart-models/7": json({ detail: "edit_conflict" }, 412),
      },
    });
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(await screen.findByRole("button", { name: "Use latest version" }));

    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Reviewed composition");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it("keeps a Multipart draft when review fails", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": json({ detail: "unavailable" }, 503),
        "PUT /api/v1/multipart-models/7": json({ detail: "edit_conflict" }, 412),
      },
    });
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await waitFor(() =>
      expect(
        screen.getAllByRole("alert").some((alert) => alert.textContent?.includes("Couldn't load")),
      ).toBe(true),
    );

    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Desk organiser");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("prevents a Multipart retry after losing edit permission", async () => {
    const user = userEvent.setup();
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({ effective_role: "view", edit_version: 7 }),
        ),
        "PUT /api/v1/multipart-models/7": json({ detail: "edit_conflict" }, 412),
      },
    });
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));

    expect(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    ).toBeDisabled();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it("suppresses Multipart feedback after session retirement", async () => {
    const user = userEvent.setup();
    const held = Promise.withResolvers<Response>();
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: { "PUT /api/v1/multipart-models/7": () => held.promise },
    });
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(view.requestsWithMethod("PUT")).toHaveLength(1));

    act(() => clearLogin());
    await act(async () =>
      held.resolve(json(aMultipart({ name: "Retired receipt", edit_version: 9 }))),
    );

    expect(screen.queryByText("Retired receipt")).toBeNull();
    expect(view.client.getQueryData(queryKeys.multipartModel(7))).toBeUndefined();
    expect(screen.queryByText("Changes saved")).toBeNull();
  });

  it("retains a Multipart draft after an unknown save outcome", async () => {
    const user = userEvent.setup();
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "PUT /api/v1/multipart-models/7": () => {
          throw new TypeError("Connection lost after commit");
        },
      },
    });
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Unconfirmed draft");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The save was not confirmed");
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Unconfirmed draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it("requires review after a malformed Multipart acknowledgement", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "PUT /api/v1/multipart-models/7": json({ id: 7, name: "Incomplete receipt" }),
      },
    });
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Desk organiser");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.queryByText("Changes saved")).toBeNull();
  });

  it("retains authorized Multipart content through transient read failure", async () => {
    const user = userEvent.setup();
    let reads = 0;
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "GET /api/v1/multipart-models/7": () =>
          ++reads === 1
            ? json({ detail: "unavailable" }, 503)
            : json(aMultipart({ edit_version: 3 })),
      },
    });
    await openMultipartEditor(user);
    await act(async () => view.client.invalidateQueries({ queryKey: queryKeys.multipartModel(7) }));
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Desk organiser");
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Retry" })).toBeNull());
    expect(reads).toBe(2);
  });

  it.each([403, 404])("hides denied Multipart content after HTTP%s", async (status) => {
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: { "GET /api/v1/multipart-models/7": json({ detail: "not_available" }, status) },
    });
    expect(await screen.findByRole("heading", { name: "Desk organiser" })).toBeVisible();
    await act(async () => view.client.invalidateQueries({ queryKey: queryKeys.multipartModel(7) }));
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Desk organiser" })).toBeNull(),
    );
    expect(screen.queryByRole("button", { name: "Edit multipart set" })).toBeNull();
  });

  it("offers the first part action from the empty overview", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "GET /api/v1/multipart-models/7/candidates": json([model]),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));

    expect(await screen.findByRole("list", { name: "Choose existing models" })).toBeVisible();
  });

  it("shows the quantity required for a part", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            part_count: 1,
            model_count: 1,
            parts: [{ id: 1, name: "Base", quantity: 3, sort_order: 0, models: [model] }],
          }),
        ),
      },
    });

    const part = await screen.findByRole("region", { name: "Base" });
    expect(within(part).getByText("× 3 per object")).toBeVisible();
  });

  it("opens an empty description for editing", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });

    await openMultipartEditor(user);
    expect(screen.getByRole("textbox", { name: "Description" })).toHaveValue("");
  });

  it("shows no collection when no collection is assigned", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });

    expect(await screen.findByText("No collection")).toBeVisible();
  });

  it("returns to the originating unified-library view after deleting the set", async () => {
    const user = userEvent.setup();
    function Location() {
      const location = useLocation();
      return <output aria-label="Location">{location.href}</output>;
    }
    renderApp(
      <>
        <Outlet />
        <Location />
      </>,
      {
        at: "/multipart-models/7?return=%2F%3Ftype%3Dall%26tag%3Dfantasy",
        routerRoutes: [
          { path: "/multipart-models/:id", element: <MultipartModelDetailPage /> },
          { path: "/", element: <p>Library</p> },
        ],
        routes: {
          "GET /api/v1/multipart-models/7": json(aMultipart()),
          "DELETE /api/v1/multipart-models/7": json(null, 204),
        },
      },
    );
    await user.click(await screen.findByRole("button", { name: "Move to Trash" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Move to Trash" }),
    );
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent("/?type=all&tag=fantasy"),
    );
  });

  it("opens as a visual overview", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            description: "Everything needed for the organiser",
            part_count: 1,
            model_count: 1,
            parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }],
          }),
        ),
      },
    });

    expect(await screen.findByRole("heading", { name: "Pieces to print" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Base" })).toBeVisible();
    expect(screen.getByRole("link", { name: /Desk base/ })).toHaveAttribute("href", "/models/12");
    expect(screen.getByRole("heading", { name: "Pieces to print" })).toBeVisible();
    expect(screen.queryByLabelText("Part name")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save changes" })).not.toBeInTheDocument();
  });

  it("reveals management controls after entering edit mode", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            part_count: 1,
            model_count: 1,
            parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }],
          }),
        ),
      },
    });

    await openMultipartEditor(user);

    expect(screen.getByLabelText("Part name")).toHaveValue("Base");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeVisible();
  });

  it("keeps metadata actions inside edit mode", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });

    await screen.findByRole("heading", { name: "Desk organiser" });
    expect(screen.queryByRole("button", { name: "Edit description" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change collection" })).not.toBeInTheDocument();

    await openMultipartEditor(user);

    expect(screen.getByRole("textbox", { name: "Description" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Collection" })).toBeVisible();
  });

  it("edits tags only from the multipart edit page", async () => {
    const user = userEvent.setup();
    const saved = aMultipart({ tags: ["Fantasy", "Display"], edit_version: 2 });
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart({ tags: ["Fantasy"] })),
        "GET /api/v1/tags": json([
          { id: 1, name: "Fantasy", slug: "fantasy", model_count: 0 },
          { id: 2, name: "Display", slug: "display", model_count: 0 },
        ]),
        "PUT /api/v1/multipart-models/7/tags": json(saved),
      },
    });

    expect(await screen.findByText("Fantasy")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Edit tags" })).not.toBeInTheDocument();

    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Edit tags" }));
    await user.click(await screen.findByRole("button", { name: "Display" }));
    await user.click(screen.getByRole("button", { name: "Save tags" }));

    await waitFor(() =>
      expect(
        requestsWithMethod("PUT").find((request) => request.url.endsWith("/tags")),
      ).toBeDefined(),
    );
    const request = requestsWithMethod("PUT").find((item) => item.url.endsWith("/tags"));
    expect(JSON.parse(request?.body ?? "{}")).toEqual({ tags: ["Fantasy", "Display"] });
  });

  it("discards an unsaved draft when editing is cancelled", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });

    await openMultipartEditor(user);
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Unsaved name");
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.getByRole("heading", { name: "Desk organiser" })).toBeVisible();
    expect(screen.queryByDisplayValue("Unsaved name")).not.toBeInTheDocument();
  });

  it("persists the reordered pieces", async () => {
    const user = userEvent.setup();
    const detail = aMultipart({
      part_count: 2,
      model_count: 2,
      parts: [
        { id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] },
        { id: 2, name: "Lid", quantity: 1, sort_order: 1, models: [alternative] },
      ],
    });
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json({ ...detail, edit_version: 2 }),
      },
    });

    await openMultipartEditor(user);
    await screen.findByDisplayValue("Lid");
    await user.click(screen.getByRole("button", { name: "Move piece up: Lid" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
    expect(
      JSON.parse(requestsWithMethod("PUT")[0].body).parts.map(
        (part: { name: string }) => part.name,
      ),
    ).toEqual(["Lid", "Base"]);
  });

  it("uploads a guide into the multipart set", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "POST /api/v1/documents/upload": json({
          id: 44,
          edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          edit_version: 1,
          name: "Assembly",
          kind: "pdf",
          collection: null,
          collection_id: null,
          multipart_model_id: 7,
          filename: "assembly.pdf",
          effective_role: "admin",
          updated_at: "2026-01-02T00:00:00Z",
          body: null,
        }),
      },
    });

    await openMultipartEditor(user);
    await screen.findByText("No guides yet");
    const input = document.querySelector<HTMLInputElement>('input[type="file"][accept^=".pdf"]');
    expect(input).not.toBeNull();
    await user.upload(input!, new File(["pdf"], "assembly.pdf", { type: "application/pdf" }));

    expect(await screen.findByRole("link", { name: "Assembly" })).toHaveAttribute(
      "href",
      "/documents/44",
    );
  });

  it.each([
    ["assembly.pdf", "application/pdf", "pdf"],
    ["assembly.mp4", "video/mp4", "other"],
    ["assembly.mov", "video/quicktime", "other"],
  ])("uploads %s as a guide from the overview", async (filename, mimeType, kind) => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "POST /api/v1/documents/upload": json({
          id: 44,
          edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          edit_version: 1,
          name: "Assembly",
          kind,
          collection: null,
          collection_id: null,
          multipart_model_id: 7,
          model_id: null,
          filename,
          effective_role: "admin",
          updated_at: "2026-01-02T00:00:00Z",
          body: null,
        }),
      },
    });

    expect(await screen.findByRole("button", { name: "Upload guide" })).toBeEnabled();
    const input = document.querySelector<HTMLInputElement>('input[type="file"][accept^=".pdf"]');
    expect(input).not.toBeNull();
    await user.upload(input!, new File(["guide"], filename, { type: mimeType }));
    expect(await screen.findByRole("link", { name: "Assembly" })).toHaveAttribute(
      "href",
      "/documents/44",
    );
  });

  it("removes a guide from the set", async () => {
    const user = userEvent.setup();
    const guide = aGuide();
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart({ guide_count: 1, guides: [guide] })),
        "DELETE /api/v1/documents/44": new Response(null, { status: 204 }),
      },
    });

    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Remove guide: Assembly" }));

    await waitFor(() => expect(requestsWithMethod("DELETE")).toHaveLength(1));
    expect(screen.queryByRole("link", { name: "Assembly" })).not.toBeInTheDocument();
  });

  it("tells the library when a guide leaves the set", async () => {
    const user = userEvent.setup();
    const posted = vi.spyOn(BroadcastChannel.prototype, "postMessage");
    const guide = aGuide();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart({ guide_count: 1, guides: [guide] })),
        "DELETE /api/v1/documents/44": new Response(null, { status: 204 }),
      },
    });
    await openMultipartEditor(user);

    await user.click(screen.getByRole("button", { name: "Remove guide: Assembly" }));

    await waitFor(() =>
      expect(posted).toHaveBeenCalledWith({ kind: "documents", reach: { extent: "all" } }),
    );
  });

  it("shows an empty editor with a first-part action", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });

    await openMultipartEditor(user);
    expect(
      (await screen.findAllByRole("button", { name: /Add (the first part|a part)/i }))[0],
    ).toBeVisible();
  });

  it("removes the whole part when its last Model is removed", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            part_count: 1,
            model_count: 1,
            parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }],
          }),
        ),
      },
    });

    await openMultipartEditor(user);
    expect(screen.getByLabelText("Part name")).toBeVisible();

    await user.click(screen.getByRole("button", { name: /Remove model.*Desk base/ }));
    expect(screen.queryByLabelText("Part name")).not.toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: /Add (the first part|a part)/i })[0],
    ).toBeVisible();
  });

  it("adds a fixed part from the empty editor", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "GET /api/v1/multipart-models/7/candidates": json([model]),
      },
    });

    await openMultipartEditor(user);
    await screen.findByText("No pieces added yet");
    await user.click(screen.getAllByRole("button", { name: /Add (the first part|a part)/i })[0]);
    await user.click(await screen.findByRole("button", { name: /Desk base/ }));
    await user.click(screen.getByRole("button", { name: "Add parts (1)" }));

    expect(screen.getByDisplayValue("Part 1")).toBeVisible();
    expect(screen.getAllByText("Desk base")[0]).toBeVisible();
  });

  it("reveals alternatives after selecting a second Model", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            part_count: 1,
            model_count: 1,
            parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }],
          }),
        ),
        "GET /api/v1/multipart-models/7/candidates": json([model, alternative]),
      },
    });

    await openMultipartEditor(user);
    await screen.findByDisplayValue("Base");
    await user.click(screen.getByRole("button", { name: "Add variant" }));
    const options = await screen.findAllByRole("listitem");
    expect(options[0].querySelector("button")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /Desk base compact/ }));
    await user.click(screen.getByRole("button", { name: "Add variants (1)" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("link", { name: /Desk base compact/ })).toHaveAttribute(
      "href",
      "/models/13",
    );
    expect(screen.getByRole("link", { name: /Desk base\s*1 source file/ })).toHaveAttribute(
      "href",
      "/models/12",
    );
  });

  it("saves the edited part payload", async () => {
    const user = userEvent.setup();
    const detail = aMultipart({
      part_count: 1,
      model_count: 1,
      parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }],
    });
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json({ ...detail, edit_version: 2 }),
      },
    });

    await openMultipartEditor(user);
    const partName = screen.getByDisplayValue("Base");
    await user.clear(partName);
    await user.type(partName, "Top");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Changes saved")).toBeVisible();
    expect(JSON.parse(requestsWithMethod("PUT")[0].body)).toEqual({
      name: "Desk organiser",
      description: null,
      collection_id: null,
      cover_model_id: null,
      cover_image_url: null,
      parts: [{ name: "Top", quantity: 1, choices: [{ model_id: 12, choice_id: 101 }] }],
    });
  });

  it("saves an edited description", async () => {
    const user = userEvent.setup();
    const detail = aMultipart();
    const saved = { ...detail, description: "Print the base before the clips.", edit_version: 2 };
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json(saved),
      },
    });

    await openMultipartEditor(user);
    await user.type(
      screen.getByRole("textbox", { name: "Description" }),
      "Print the base before the clips.",
    );
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(JSON.parse(requestsWithMethod("PUT")[0].body).description).toBe(
      "Print the base before the clips.",
    );
    await openMultipartEditor(user);
    expect(screen.getByRole("textbox", { name: "Description" })).toHaveValue(
      "Print the base before the clips.",
    );
  });

  it("saves the selected collection", async () => {
    const user = userEvent.setup();
    const detail = aMultipart();
    const saved = {
      ...detail,
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 2,
      collection: collection.path,
      collection_id: collection.id,
      collection_label: "Parts",
    };
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        ...collectionTreeRoutes([collection]),
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json(saved),
      },
    });

    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Collection" }));
    await user.click(await screen.findByRole("option", { name: /Parts/ }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(JSON.parse(requestsWithMethod("PUT")[0].body).collection_id).toBe(3);
    expect(await screen.findByText("Parts")).toBeVisible();
  });

  it("saves an external image as the set cover", async () => {
    const user = userEvent.setup();
    const detail = aMultipart({
      part_count: 1,
      model_count: 2,
      parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model, alternative] }],
    });
    const coverImageUrl = "https://images.example.test/desk-organiser.webp";
    const saved = {
      ...detail,
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 2,
      cover_image_url: coverImageUrl,
      cover_thumbnail_url: coverImageUrl,
    };
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json(saved),
      },
    });

    await openMultipartEditor(user);
    await user.click(screen.getByRole("textbox", { name: "Or use an image URL" }));
    await user.paste(coverImageUrl);
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("PUT")[0].body).cover_image_url).toBe(coverImageUrl);
    expect(await screen.findByTitle("Custom cover image")).toBeVisible();
    expect(await screen.findByRole("img", { name: "Desk organiser" })).toHaveAttribute(
      "src",
      coverImageUrl,
    );
  });

  it("uploads a cover image from the computer without requiring a URL", async () => {
    const user = userEvent.setup();
    const detail = aMultipart();
    const uploaded = {
      ...detail,
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 2,
      cover_image_uploaded: true,
      cover_thumbnail_url: "/api/v1/multipart-models/7/cover/content?v=cover.webp",
    };
    const { container, requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7/cover": json(uploaded),
        "GET /api/v1/multipart-models/7/cover/content": new Response("cover", {
          headers: { "content-type": "image/webp" },
        }),
      },
    });

    await openMultipartEditor(user);
    const input = container.querySelector<HTMLInputElement>(
      'input[type="file"][accept="image/png,image/jpeg,image/webp"]',
    );
    expect(input).not.toBeNull();
    await user.upload(input!, new File(["cover"], "figure.png", { type: "image/png" }));

    await waitFor(() => {
      expect(requestsWithMethod("PUT").some((request) => request.url.endsWith("/cover"))).toBe(
        true,
      );
    });
    expect(await screen.findByText("Uploaded from your computer")).toBeVisible();
    expect(screen.getByRole("button", { name: "Remove uploaded cover" })).toBeVisible();
  });

  it("carries an own cover acknowledgement into the draft version", async () => {
    const user = userEvent.setup();
    const versions: (string | null)[] = [];
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "PUT /api/v1/multipart-models/7/cover": (_url, init) => {
          versions.push(new Headers(init?.headers).get("If-Match"));
          return json(aMultipart({ edit_version: 9, cover_image_uploaded: true }));
        },
        "PUT /api/v1/multipart-models/7": (_url, init) => {
          versions.push(new Headers(init?.headers).get("If-Match"));
          return json(aMultipart({ name: "My composition", edit_version: 12 }));
        },
      },
    });
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "My composition");
    const input = view.container.querySelector<HTMLInputElement>(
      'input[type="file"][accept="image/png,image/jpeg,image/webp"]',
    );
    if (!input) throw new Error("Cover upload missing");
    await user.upload(input, new File(["cover"], "figure.png", { type: "image/png" }));
    await screen.findByText("Uploaded from your computer");
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("My composition");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("heading", { name: "Pieces to print" });

    expect(versions).toEqual([
      '"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"',
      '"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v9"',
    ]);
    expect(screen.getByRole("heading", { name: "My composition" })).toBeVisible();
  });

  it("allows cancelling the delete confirmation", async () => {
    const user = userEvent.setup();
    const app = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: { "GET /api/v1/multipart-models/7": json(aMultipart()) },
    });

    await user.click(await screen.findByRole("button", { name: "Move to Trash" }));
    const confirmation = await screen.findByRole("dialog");
    expect(
      within(confirmation).getByText(/models, files, revisions and guides stay in your library/),
    ).toBeVisible();
    await user.click(within(confirmation).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("heading", { name: "Desk organiser" })).toBeVisible();
    expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
  });

  it("keeps an unavailable member visible without linking it", async () => {
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(
          aMultipart({
            part_count: 1,
            model_count: 1,
            parts: [
              {
                id: 1,
                name: "Base",
                quantity: 1,
                sort_order: 0,
                models: [
                  {
                    id: 88,
                    choice_id: 901,
                    name: null,
                    slug: null,
                    thumbnail_url: null,
                    source_file_count: 0,
                    gcode_revision_count: 0,
                    known_good_revision_count: 0,
                    available: false,
                  },
                ],
              },
            ],
          }),
        ),
      },
    });

    expect((await screen.findAllByText("Model unavailable"))[0]).toBeVisible();
    expect(screen.queryByRole("link", { name: "Model unavailable" })).not.toBeInTheDocument();
  });

  it("localizes a missing detail error in Spanish", async () => {
    renderApp(<MultipartModelDetailPage />, {
      locale: "es",
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json({ detail: "collection_not_found" }, 404),
      },
    });

    expect(
      await screen.findByText("Este modelo multipieza o colección ya no existe."),
    ).toBeVisible();
    expect(screen.queryByText("collection_not_found")).not.toBeInTheDocument();
  });

  it("keeps the local draft when saving parts fails", async () => {
    const user = userEvent.setup();
    const detail = aMultipart({
      part_count: 1,
      model_count: 1,
      parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }],
    });
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json({ detail: "save_failed" }, 500),
      },
    });

    await openMultipartEditor(user);
    const name = screen.getByDisplayValue("Desk organiser");
    await user.clear(name);
    await user.type(name, "Updated organiser");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The save was not confirmed. Review the latest version before retrying.",
    );
    expect(screen.getByDisplayValue("Updated organiser")).toBeVisible();
  });

  it("round-trips then explicitly removes a redacted choice", async () => {
    const user = userEvent.setup();
    const detail = aMultipart({
      part_count: 1,
      model_count: 1,
      parts: [
        {
          id: 1,
          name: "Base",
          quantity: 1,
          sort_order: 0,
          models: [
            {
              id: 88,
              choice_id: 901,
              name: null,
              slug: null,
              thumbnail_url: null,
              source_file_count: 0,
              gcode_revision_count: 0,
              known_good_revision_count: 0,
              available: false,
            },
          ],
        },
      ],
    });
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json({ ...detail, edit_version: 2 }),
      },
    });

    expect((await screen.findAllByText("Model unavailable"))[0]).toBeVisible();
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: /Remove model.*Model unavailable/ }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("PUT")[0].body)).toEqual({
      name: "Desk organiser",
      description: null,
      collection_id: null,
      cover_model_id: null,
      cover_image_url: null,
      parts: [],
    });
  });

  it("selects a model from the picker with the keyboard", async () => {
    const user = userEvent.setup();
    renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(aMultipart()),
        "GET /api/v1/multipart-models/7/candidates": json([model]),
      },
    });

    await openMultipartEditor(user);
    await screen.findByText("No pieces added yet");
    await user.click(screen.getAllByRole("button", { name: /Add (the first part|a part)/i })[0]);
    const picker = await screen.findByRole("list", { name: "Choose existing models" });
    expect(picker).toBeVisible();
    const candidate = screen.getByRole("button", { name: /Desk base/ });
    candidate.focus();
    await user.keyboard("{Enter}");
    expect(candidate).toHaveAttribute("aria-pressed", "true");
    screen.getByRole("button", { name: "Add parts (1)" }).focus();
    await user.keyboard("{Enter}");

    expect(screen.getByDisplayValue("Part 1")).toBeVisible();
    expect(screen.getAllByText("Desk base")[0]).toBeVisible();
  });

  it("preserves distinct legacy alternatives including labels", async () => {
    const user = userEvent.setup();
    const detail = aMultipart({
      part_count: 1,
      model_count: 2,
      parts: [
        {
          id: 1,
          name: "Handle",
          quantity: 1,
          sort_order: 0,
          models: [
            {
              ...model,
              choice_id: 1001,
              legacy_label: "Short file",
              source_file_id: 501,
            },
            {
              ...model,
              choice_id: 1002,
              legacy_label: "Long file",
              source_file_id: 502,
            },
          ],
        },
      ],
    });
    const { requestsWithMethod } = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      routes: {
        "GET /api/v1/multipart-models/7": json(detail),
        "PUT /api/v1/multipart-models/7": json({ ...detail, edit_version: 2 }),
      },
    });

    expect(await screen.findByText("Short file")).toBeVisible();
    expect(screen.getByText("Long file")).toBeVisible();
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("PUT")[0].body).parts[0].choices).toEqual([
      { model_id: 12, choice_id: 1001 },
      { model_id: 12, choice_id: 1002 },
    ]);
  });
});

function renderPickerPage(
  routes: import("@/test-support/render").RouteTable = {},
  detail = aMultipart(),
  collections: CollectionRead[] = [],
) {
  return renderApp(<MultipartModelDetailPage />, {
    at: "/multipart-models/7",
    routePath: "/multipart-models/:id",
    routes: {
      "GET /api/v1/multipart-models/7": json(detail),
      "GET /api/v1/multipart-models/7/candidates": json([model, alternative]),
      ...collectionTreeRoutes(collections),
      ...routes,
    },
  });
}

describe("ModelPicker", () => {
  it("loads another folder page only when requested", async () => {
    const user = userEvent.setup();
    const { requests } = renderPickerPage({
      "GET /api/v1/collections/children": (url) =>
        json(
          new URL(url, "http://test").searchParams.has("cursor")
            ? {
                items: [aCollectionNode({ id: 4, name: "Bases", path: "bases" })],
                next_cursor: null,
              }
            : {
                items: [aCollectionNode({ id: 3, name: "Parts", path: "parts" })],
                next_cursor: "next",
              },
        ),
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    expect(await screen.findByRole("button", { name: "Parts" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Bases" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show more folders" }));

    expect(await screen.findByRole("button", { name: "Bases" })).toBeVisible();
    expect(
      requests().filter((request) => request.url.includes("/collections/children")),
    ).toHaveLength(2);
  });

  it("adds multiple separate parts", async () => {
    const user = userEvent.setup();
    renderPickerPage();

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base$/ }));
    await user.click(screen.getByRole("button", { name: /^Desk base compact/ }));
    await user.click(screen.getByRole("button", { name: "Add parts (2)" }));

    expect(
      screen.getAllByLabelText("Part name").map((input) => input.getAttribute("value")),
    ).toEqual(["Part 1", "Part 2"]);
  });

  it("adds multiple variants to the same part", async () => {
    const user = userEvent.setup();
    renderPickerPage(
      {
        "GET /api/v1/multipart-models/7/candidates": json([
          alternative,
          { ...alternative, id: 14, name: "Wide base" },
        ]),
      },
      aMultipart({ parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }] }),
    );

    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Add variant" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base compact/ }));
    await user.click(screen.getByRole("button", { name: /^Wide base/ }));
    await user.click(screen.getByRole("button", { name: "Add variants (2)" }));

    expect(screen.getAllByLabelText("Part name")).toHaveLength(1);
    expect(screen.getByRole("button", { name: /Remove model.*Wide base/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /Remove model.*Desk base compact/ })).toBeVisible();
  });

  it("preserves selection across nested collections", async () => {
    const user = userEvent.setup();
    const { requests } = renderPickerPage(
      {
        "GET /api/v1/multipart-models/7/candidates": (url) =>
          json(
            new URL(url, "http://localhost").searchParams.get("collection") === "parts/bases"
              ? [alternative]
              : [model],
          ),
      },
      aMultipart(),
      [collection, { ...collection, id: 4, name: "Bases", path: "parts/bases", parent_id: 3 }],
    );

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base$/ }));
    await user.click(screen.getByRole("button", { name: "Parts" }));
    await user.click(await screen.findByRole("button", { name: "Bases" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base compact/ }));
    await user.click(screen.getByRole("button", { name: "Add parts (2)" }));

    expect(screen.getAllByLabelText("Part name")).toHaveLength(2);
    expect(
      requests().some((request) => request.url.includes("collection=parts%2Fbases&direct=true")),
    ).toBe(true);
  });

  it("returns to a parent collection through its breadcrumb", async () => {
    const user = userEvent.setup();
    renderPickerPage(
      {
        "GET /api/v1/multipart-models/7/candidates": (url) =>
          json(
            new URL(url, "http://localhost").searchParams.get("collection") === "parts/bases"
              ? [alternative]
              : [model],
          ),
      },
      aMultipart(),
      [
        collection,
        { ...collection, id: 4, name: "Bases", path: "parts/bases", parent_id: 3 },
        { ...collection, id: 5, name: "Mounts", path: "parts/mounts", parent_id: 3 },
      ],
    );

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base$/ }));
    await user.click(screen.getByRole("button", { name: "Parts" }));
    await user.click(await screen.findByRole("button", { name: "Bases" }));
    await screen.findByRole("button", { name: /^Desk base compact/ });
    const breadcrumb = screen.getByRole("navigation", { name: "Browse collections" });
    await user.click(within(breadcrumb).getByRole("button", { name: "Parts" }));

    expect(await screen.findByRole("button", { name: /^Desk base$/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "Mounts" })).toBeVisible();
  });

  it("retains existing parts across successive selections", async () => {
    const user = userEvent.setup();
    renderPickerPage(
      {
        "GET /api/v1/multipart-models/7/candidates": json([
          alternative,
          { ...alternative, id: 14, name: "Wide base" },
          { ...alternative, id: 15, name: "Top" },
        ]),
      },
      aMultipart({ parts: [{ id: 1, name: "Base", quantity: 1, sort_order: 0, models: [model] }] }),
    );

    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Add another part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base compact/ }));
    await user.click(screen.getByRole("button", { name: "Wide base" }));
    await user.click(screen.getByRole("button", { name: "Add parts (2)" }));
    await user.click(screen.getByRole("button", { name: "Add another part" }));
    await user.click(await screen.findByRole("button", { name: "Top" }));
    await user.click(screen.getByRole("button", { name: "Add parts (1)" }));

    expect(
      screen.getAllByLabelText("Part name").map((input) => input.getAttribute("value")),
    ).toEqual(["Base", "Part 2", "Part 3", "Part 4"]);
  });

  it("preserves selection across pages", async () => {
    const user = userEvent.setup();
    renderPickerPage({
      "GET /api/v1/multipart-models/7/candidates": (url) =>
        json(
          new URL(url, "http://localhost").searchParams.get("offset") === "48"
            ? [alternative]
            : Array.from({ length: 49 }, (_, index) => ({
                ...model,
                id: 100 + index,
                name: `Model ${index}`,
              })),
        ),
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Model 0$/ }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base compact/ }));
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByRole("button", { name: /^Model 0$/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Add parts (2)" }));

    expect(screen.getAllByLabelText("Part name")).toHaveLength(2);
    // This complete 48-card round trip across pages takes over five seconds with V8 coverage.
  }, 10_000);

  it("cancels selection without editing the composition", async () => {
    const user = userEvent.setup();
    renderPickerPage();

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base$/ }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Part name")).not.toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: /Add (the first part|a part)/i })[0]);

    expect(screen.getByRole("button", { name: "Add parts (0)" })).toBeDisabled();
  });

  it("deselects a previously selected model", async () => {
    const user = userEvent.setup();
    renderPickerPage();

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    const candidate = await screen.findByRole("button", { name: /^Desk base$/ });
    await user.click(candidate);
    await user.click(candidate);

    expect(candidate).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("button", { name: "Add parts (0)" })).toBeDisabled();
  });

  it("disables unavailable models", async () => {
    const user = userEvent.setup();
    renderPickerPage({
      "GET /api/v1/multipart-models/7/candidates": json([
        { ...model, available: false, name: null },
      ]),
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));

    expect(await screen.findByRole("button", { name: /unavailable/i })).toBeDisabled();
  });

  it("retries a failed candidate request", async () => {
    const user = userEvent.setup();
    const { route } = renderPickerPage({
      "GET /api/v1/multipart-models/7/candidates": json({ detail: "offline" }, 500),
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load models.");
    route({ "GET /api/v1/multipart-models/7/candidates": json([model]) });
    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", { name: /^Desk base$/ })).toBeVisible();
  });

  it("shows an empty candidate result", async () => {
    const user = userEvent.setup();
    renderPickerPage({ "GET /api/v1/multipart-models/7/candidates": json([]) });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));

    expect(await screen.findByText("No models match this search.")).toBeVisible();
  });

  it("preserves selection while searching", async () => {
    const user = userEvent.setup();
    renderPickerPage({
      "GET /api/v1/multipart-models/7/candidates": (url) =>
        json(new URL(url, "http://localhost").searchParams.get("q") ? [alternative] : [model]),
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base$/ }));
    await user.type(screen.getByRole("textbox", { name: /Search existing models/ }), "compact");
    await user.click(await screen.findByRole("button", { name: /^Desk base compact/ }));
    await user.click(screen.getByRole("button", { name: "Add parts (2)" }));

    expect(screen.getAllByLabelText("Part name")).toHaveLength(2);
  });
  it("retries a failed collection request", async () => {
    const user = userEvent.setup();
    const { route } = renderPickerPage({
      "GET /api/v1/collections/children": json({ detail: "offline" }, 500),
    });

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load collections.");
    route({ ...collectionTreeRoutes([collection]) });
    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", { name: "Parts" })).toBeVisible();
  });

  it("returns to all models through the breadcrumb", async () => {
    const user = userEvent.setup();
    renderPickerPage(
      {
        "GET /api/v1/multipart-models/7/candidates": (url) =>
          json(
            new URL(url, "http://localhost").searchParams.get("collection")
              ? [alternative]
              : [model],
          ),
      },
      aMultipart(),
      [collection],
    );

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: "Parts" }));
    expect(await screen.findByRole("button", { name: /^Desk base compact/ })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "All models" }));

    expect(await screen.findByRole("button", { name: /^Desk base$/ })).toBeVisible();
    expect(screen.getByRole("button", { name: "All models" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("shows accessible child collections without their parent", async () => {
    const user = userEvent.setup();
    renderPickerPage({}, aMultipart(), [{ ...collection, parent_id: 99 }]);

    await user.click(await screen.findByRole("button", { name: "Add a part" }));

    expect(await screen.findByRole("button", { name: "Parts" })).toBeVisible();
  });
  it("disables confirmation during the closing transition", async () => {
    const user = userEvent.setup();
    renderPickerPage();

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    await user.click(await screen.findByRole("button", { name: /^Desk base$/ }));
    const confirm = screen.getByRole("button", { name: "Add parts (1)" });
    await user.click(confirm);

    expect(confirm).toBeDisabled();
    expect(screen.getAllByLabelText("Part name")).toHaveLength(1);
  });

  it("keeps the dialog mounted through its closing transition", async () => {
    const user = userEvent.setup();
    renderPickerPage();

    await user.click(await screen.findByRole("button", { name: "Add a part" }));
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(dialog).toHaveAttribute("data-state", "closed");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});

describe("MultipartModelCard editing", () => {
  it("publishes confirmed card tags into the canonical Multipart detail", async () => {
    const user = userEvent.setup();
    const saved = aMultipart({ tags: ["Confirmed"], edit_version: 9 });
    const view = renderApp(<MultipartModelCard item={aMultipart()} />, {
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: { "PUT /api/v1/multipart-models/7/tags": json(saved) },
    });
    await user.click(screen.getByRole("button", { name: "Add tags to Desk organiser" }));
    await user.type(
      await screen.findByRole("textbox", { name: "Find or create tag" }),
      "Confirmed{Enter}",
    );
    await user.click(screen.getByRole("button", { name: "Save tags" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(view.client.getQueryData(queryKeys.multipartModel(7))).toMatchObject({
      tags: ["Confirmed"],
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 9,
    });
  });
});

describe("MultipartModelCard size", () => {
  it("lets its body take the height of its content, like a plain Model card", () => {
    renderApp(<MultipartModelCard item={aMultipart({ part_count: 2, model_count: 2 })} />);

    // A fixed minimum here made every set taller than the Models beside it.
    const body = screen.getByRole("heading", { name: "Desk organiser" }).parentElement;
    expect(body).not.toBeNull();
    expect([...(body?.classList ?? [])].filter((name) => name.startsWith("min-h-"))).toEqual([]);
  });
});

describe("Multipart auxiliary tag recovery", () => {
  function renderCard(routes: RouteTable = {}) {
    return renderApp(<MultipartModelCard item={aMultipart()} />, {
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "PUT /api/v1/multipart-models/7/tags": json({ detail: "edit_conflict" }, 412),
        "GET /api/v1/multipart-models/7": json(aMultipart({ edit_version: 7, tags: ["Remote"] })),
        ...routes,
      },
    });
  }

  async function submitCardDraft(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Add tags to Desk organiser" }));
    await user.type(
      await screen.findByRole("textbox", { name: "Find or create tag" }),
      "Local{Enter}",
    );
    await user.click(screen.getByRole("button", { name: "Save tags" }));
  }

  it.each([
    { label: "conflicting", answer: () => json({ detail: "edit_conflict" }, 412) },
    { label: "malformed acknowledgement", answer: () => json(aMultipart({ edit_version: 1 })) },
    { label: "unconfirmed", answer: () => json({ detail: "unavailable" }, 503) },
    { label: "disconnected", answer: () => Promise.reject(new TypeError("Network failed")) },
  ])("retains Multipart tags after a $label write", async ({ answer }) => {
    const user = userEvent.setup();
    const view = renderCard({ "PUT /api/v1/multipart-models/7/tags": answer });
    await submitCardDraft(user);
    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeEnabled();
    expect(screen.getByTitle("Remove Local")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save tags" })).toBeDisabled();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it("retries Multipart tags against the reviewed version", async () => {
    const user = userEvent.setup();
    const view = renderCard();
    await submitCardDraft(user);
    const versions: (string | null)[] = [];
    view.route({
      "PUT /api/v1/multipart-models/7/tags": (_url, init) => {
        versions.push(new Headers(init?.headers).get("If-Match"));
        return json(aMultipart({ edit_version: 8, tags: ["Local"] }));
      },
    });
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(await screen.findByRole("region", { name: "Latest saved version" })).toHaveTextContent(
      "Remote",
    );
    await user.click(screen.getByRole("button", { name: "Save my draft against this version" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(versions).toEqual(['"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v7"']);
    expect(JSON.parse(view.requestsWithMethod("PUT")[1].body)).toEqual({ tags: ["Local"] });
    expect(view.client.getQueryData(queryKeys.multipartModel(7))).toMatchObject({
      tags: ["Local"],
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 8,
    });
  });

  it("adopts current tags without another write", async () => {
    const user = userEvent.setup();
    const view = renderCard();
    await submitCardDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(await screen.findByRole("button", { name: "Use latest version" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
    expect(view.client.getQueryData(queryKeys.multipartModel(7))).toMatchObject({
      tags: ["Remote"],
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 7,
    });
  });

  it("retains tag selection after failed review", async () => {
    const user = userEvent.setup();
    const view = renderCard({
      "GET /api/v1/multipart-models/7": json({ detail: "Unavailable" }, 503),
    });
    await submitCardDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await screen.findByText("Unavailable");
    expect(screen.getByTitle("Remove Local")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save my draft against this version" })).toBeNull();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it.each([403, 404])("hides tag selection after review returns %s", async (status) => {
    const user = userEvent.setup();
    const view = renderCard({
      "GET /api/v1/multipart-models/7": json({ detail: "Denied" }, status),
    });
    await submitCardDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(await screen.findByRole("button", { name: "Retry" })).toBeEnabled();
    expect(screen.queryByTitle("Remove Local")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save tags" })).toBeNull();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it("disables tag retry after edit permission loss", async () => {
    const user = userEvent.setup();
    const view = renderCard({
      "GET /api/v1/multipart-models/7": json(
        aMultipart({ edit_version: 7, tags: ["Remote"], effective_role: "view" }),
      ),
    });
    await submitCardDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    ).toBeDisabled();
    expect(screen.getByRole("region", { name: "Latest saved version" })).toHaveTextContent(
      "Remote",
    );
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it("requires another review after a second tag conflict", async () => {
    const user = userEvent.setup();
    const view = renderCard();
    await submitCardDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Latest saved version" })).toBeNull(),
    );
    expect(screen.getByTitle("Remove Local")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save tags" })).toBeDisabled();
    expect(view.requestsWithMethod("PUT")).toHaveLength(2);
  });

  it("retires a tag review when its editor is cancelled", async () => {
    const user = userEvent.setup();
    const held = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    renderCard({
      "GET /api/v1/multipart-models/7": (_url, init) => {
        signal = init?.signal;
        return held.promise;
      },
    });
    await submitCardDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(screen.getByRole("button", { name: "Add tags to Desk organiser" }));
    await screen.findByRole("button", { name: "Save tags" });
    await act(async () =>
      held.resolve(json(aMultipart({ edit_version: 7, tags: ["Retired private tag"] }))),
    );
    expect(signal?.aborted).toBe(true);
    expect(screen.queryByText("Retired private tag")).toBeNull();
    expect(screen.queryByRole("region", { name: "Latest saved version" })).toBeNull();
    expect(screen.getByRole("button", { name: "Save tags" })).toBeEnabled();
  });

  it("suppresses a tag acknowledgement after session retirement", async () => {
    const user = userEvent.setup();
    const held = Promise.withResolvers<Response>();
    const view = renderCard({ "PUT /api/v1/multipart-models/7/tags": () => held.promise });
    await submitCardDraft(user);
    act(() => clearLogin());
    const replacement = aMultipart({ edit_version: 3, tags: ["Replacement session"] });
    view.client.setQueryData(queryKeys.multipartModel(7), replacement);
    await act(async () =>
      held.resolve(json(aMultipart({ edit_version: 8, tags: ["Retired private tag"] }))),
    );
    expect(view.client.getQueryData(queryKeys.multipartModel(7))).toEqual(replacement);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("preserves the composition base after reviewed tag confirmation", async () => {
    const user = userEvent.setup();
    const versions: (string | null)[] = [];
    const view = renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), aMultipart()]],
      routes: {
        "PUT /api/v1/multipart-models/7/tags": json({ detail: "edit_conflict" }, 412),
        "GET /api/v1/multipart-models/7": json(
          aMultipart({ name: "Remote name", tags: ["Remote"], edit_version: 7 }),
        ),
        "PUT /api/v1/multipart-models/7": (_url, init) => {
          versions.push(new Headers(init?.headers).get("If-Match"));
          return json({ detail: "edit_conflict" }, 412);
        },
      },
    });
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Unsaved composition");
    await user.click(screen.getByRole("button", { name: "Add tags" }));
    await user.type(
      await screen.findByRole("textbox", { name: "Find or create tag" }),
      "Local{Enter}",
    );
    await user.click(screen.getByRole("button", { name: "Save tags" }));
    view.route({
      "PUT /api/v1/multipart-models/7/tags": json(
        aMultipart({ name: "Remote name", tags: ["Local"], edit_version: 8 }),
      ),
    });
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Unsaved composition");
    expect(screen.getByText("Local")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("button", { name: "Review latest version" });
    expect(versions).toEqual(['"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
  });
});

describe("Multipart auxiliary cover recovery", () => {
  function renderCover(routes: RouteTable = {}, detail = aMultipart()) {
    return renderApp(<MultipartModelDetailPage />, {
      at: "/multipart-models/7",
      routePath: "/multipart-models/:id",
      seed: [[queryKeys.multipartModel(7), detail]],
      routes: {
        "PUT /api/v1/multipart-models/7/cover": json({ detail: "edit_conflict" }, 412),
        "GET /api/v1/multipart-models/7": json(
          aMultipart({ edit_version: 7, name: "Remote composition" }),
        ),
        ...routes,
      },
    });
  }
  async function uploadDraft(user: ReturnType<typeof userEvent.setup>) {
    await openMultipartEditor(user);
    await user.clear(screen.getByRole("textbox", { name: "Name" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Local composition");
    const input = document.querySelector<HTMLInputElement>(
      'input[type="file"][accept="image/png,image/jpeg,image/webp"]',
    );
    if (!input) throw new Error("Cover input unavailable");
    const file = new File(["chosen cover bytes"], "local.png", { type: "image/png" });
    await user.upload(input, file);
    return file;
  }

  it("retains the selected Multipart cover for reviewed retry", async () => {
    const user = userEvent.setup();
    const view = renderCover();
    const file = await uploadDraft(user);
    const sent: { version: string | null; file: FormDataEntryValue | null }[] = [];
    view.route({
      "PUT /api/v1/multipart-models/7/cover": (_url, init) => {
        if (!(init?.body instanceof FormData)) throw new Error("Expected image upload");
        sent.push({
          version: new Headers(init.headers).get("If-Match"),
          file: init.body.get("file"),
        });
        return json(
          aMultipart({
            edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            edit_version: 8,
            cover_image_uploaded: true,
            cover_thumbnail_url: "/latest.webp",
          }),
        );
      },
    });
    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Review latest version" }));
    await user.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent).toEqual([{ version: '"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v7"', file }]);
    expect(view.requestsWithMethod("PUT").every((request) => request.url.endsWith("/cover"))).toBe(
      true,
    );
  });

  it.each([
    { label: "server failure", answer: () => json({ detail: "Unavailable" }, 503) },
    { label: "lost response", answer: () => Promise.reject(new TypeError("Disconnected")) },
  ])("reviews uncertain Multipart cover deletion after $label", async ({ answer }) => {
    const user = userEvent.setup();
    const view = renderCover(
      { "DELETE /api/v1/multipart-models/7/cover": answer },
      aMultipart({ cover_image_uploaded: true, cover_thumbnail_url: "/old.webp" }),
    );
    await openMultipartEditor(user);
    await user.click(screen.getByRole("button", { name: "Remove uploaded cover" }));
    expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Remove uploaded cover" })).toBeDisabled();
    expect(view.requestsWithMethod("DELETE")).toHaveLength(1);
    view.route({
      "DELETE /api/v1/multipart-models/7/cover": json(aMultipart({ edit_version: 8 })),
    });
    await user.click(screen.getByRole("button", { name: "Review latest version" }));
    await user.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(view.requestsWithMethod("DELETE")).toHaveLength(2);
    expect(view.requestsWithMethod("PUT")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Remove uploaded cover" })).toBeNull();
  });

  it("adopts the current cover without replacing composition input", async () => {
    const user = userEvent.setup();
    const versions: (string | null)[] = [];
    const view = renderCover({
      "GET /api/v1/multipart-models/7": json(
        aMultipart({
          name: "Remote composition",
          edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          edit_version: 7,
          cover_image_uploaded: true,
          cover_thumbnail_url: "/remote.webp",
        }),
      ),
      "PUT /api/v1/multipart-models/7": (_url, init) => {
        versions.push(new Headers(init?.headers).get("If-Match"));
        return json({ detail: "edit_conflict" }, 412);
      },
    });
    await uploadDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(await screen.findByRole("button", { name: "Use latest version" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Local composition");
    expect(screen.getByText("Uploaded from your computer")).toBeVisible();
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("button", { name: "Review latest version" });
    expect(versions).toEqual(['"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
  });

  it("preserves composition recovery after a rejected cover", async () => {
    const user = userEvent.setup();
    const view = renderCover({
      "PUT /api/v1/multipart-models/7/cover": json({ detail: "Invalid image" }, 422),
      "PUT /api/v1/multipart-models/7": json({ detail: "edit_conflict" }, 412),
    });
    await uploadDraft(user);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    view.route({
      "PUT /api/v1/multipart-models/7": json(
        aMultipart({ name: "Local composition", edit_version: 8 }),
      ),
    });
    await user.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(view.requestsWithMethod("PUT").map((request) => request.url)).toEqual([
      "/api/v1/multipart-models/7/cover",
      "/api/v1/multipart-models/7",
      "/api/v1/multipart-models/7",
    ]);
    expect(screen.getByRole("heading", { name: "Pieces to print" })).toBeVisible();
  });

  it("retains cover intent when review fails", async () => {
    const user = userEvent.setup();
    const view = renderCover({
      "GET /api/v1/multipart-models/7": json({ detail: "Unavailable" }, 503),
    });
    await uploadDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(await screen.findByText("Couldn't load this multipart model. Try again.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save my draft against this version" })).toBeNull();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Local composition");
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it.each([403, 404])("hides Multipart content after review returns %s", async (status) => {
    const user = userEvent.setup();
    renderCover({ "GET /api/v1/multipart-models/7": json({ detail: "Denied" }, status) });
    await uploadDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
    expect(screen.queryByDisplayValue("Local composition")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Local composition" })).toBeNull();
  });

  it("blocks cover retry after losing write permission", async () => {
    const user = userEvent.setup();
    renderCover({
      "GET /api/v1/multipart-models/7": json(
        aMultipart({ edit_version: 7, effective_role: "view" }),
      ),
    });
    await uploadDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    expect(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    ).toBeDisabled();
  });

  it("suppresses competing cover submissions", async () => {
    const user = userEvent.setup();
    const held = Promise.withResolvers<Response>();
    const view = renderCover({ "PUT /api/v1/multipart-models/7/cover": () => held.promise });
    await uploadDraft(user);
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Upload image" })).toBeDisabled();
    await user.upload(
      screen.getByLabelText("Upload image", { selector: "input" }),
      new File(["second"], "second.png", { type: "image/png" }),
    );
    expect(view.requestsWithMethod("PUT")).toHaveLength(1);
    await act(async () =>
      held.resolve(json(aMultipart({ edit_version: 2, cover_image_uploaded: true }))),
    );
    expect(await screen.findByText("Uploaded from your computer")).toBeVisible();
  });

  it("retires a cancelled Multipart review", async () => {
    const user = userEvent.setup();
    const held = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    renderCover({
      "GET /api/v1/multipart-models/7": (_url, init) => {
        signal = init?.signal;
        return held.promise;
      },
    });
    await uploadDraft(user);
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await openMultipartEditor(user);
    await act(async () =>
      held.resolve(json(aMultipart({ name: "Late private name", edit_version: 7 }))),
    );
    expect(signal?.aborted).toBe(true);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Desk organiser");
  });

  it("preserves the composition base after reviewed cover confirmation", async () => {
    const user = userEvent.setup();
    const versions: (string | null)[] = [];
    const view = renderCover({
      "PUT /api/v1/multipart-models/7": (_url, init) => {
        versions.push(new Headers(init?.headers).get("If-Match"));
        return json({ detail: "edit_conflict" }, 412);
      },
    });
    await uploadDraft(user);
    view.route({
      "PUT /api/v1/multipart-models/7/cover": json(
        aMultipart({
          name: "Remote composition",
          edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          edit_version: 8,
          cover_image_uploaded: true,
          cover_thumbnail_url: "/latest.webp",
        }),
      ),
    });
    await user.click(await screen.findByRole("button", { name: "Review latest version" }));
    await user.click(
      await screen.findByRole("button", { name: "Save my draft against this version" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByText("Uploaded from your computer")).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Local composition");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("button", { name: "Review latest version" });
    expect(versions).toEqual(['"multipart-7-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v1"']);
  });
});

describe("Multipart auxiliary read races", () => {
  it.each(["tags", "cover"] as const)(
    "preserves confirmed %s against an older GET",
    async (kind) => {
      const user = userEvent.setup();
      const held = Promise.withResolvers<Response>();
      let signal: AbortSignal | null | undefined;
      const saved = aMultipart({
        edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        edit_version: 2,
        tags: ["Confirmed"],
        cover_image_uploaded: true,
      });
      const view = renderApp(
        kind === "tags" ? <MultipartModelCard item={aMultipart()} /> : <MultipartModelDetailPage />,
        {
          at: "/multipart-models/7",
          routePath: "/multipart-models/:id",
          seed: [[queryKeys.multipartModel(7), aMultipart()]],
          routes: {
            "GET /api/v1/multipart-models/7": (_url, init) => {
              signal = init?.signal;
              return held.promise;
            },
            "PUT /api/v1/multipart-models/7/tags": json(saved),
            "PUT /api/v1/multipart-models/7/cover": json(saved),
          },
        },
      );
      const reading = view.client
        .fetchQuery({ ...multipartDetailOptions(7), staleTime: 0 })
        .catch(() => undefined);
      await waitFor(() => expect(signal).toBeDefined());
      if (kind === "tags") {
        await user.click(screen.getByRole("button", { name: "Add tags to Desk organiser" }));
        await user.type(
          await screen.findByRole("textbox", { name: "Find or create tag" }),
          "Confirmed{Enter}",
        );
        await user.click(screen.getByRole("button", { name: "Save tags" }));
      } else {
        await openMultipartEditor(user);
        const input = screen.getByLabelText("Upload image", { selector: "input" });
        await user.upload(input, new File(["cover"], "cover.png", { type: "image/png" }));
        await screen.findByText("Uploaded from your computer");
      }
      await waitFor(() =>
        expect(view.client.getQueryData(queryKeys.multipartModel(7))).toEqual(saved),
      );
      await act(async () => {
        held.resolve(json(aMultipart()));
        await reading;
      });
      expect(signal?.aborted).toBe(true);
      expect(view.client.getQueryData(queryKeys.multipartModel(7))).toEqual(saved);
    },
  );
});
