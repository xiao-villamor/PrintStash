/*
 * Handing one model to somebody who has no account here.
 *
 * A share link is a capability: whoever holds it gets in. That makes two of this
 * dialog's defaults security decisions rather than conveniences — the link
 * expires, and downloading is *off* until the user turns it on. A share that
 * silently allowed downloads would hand over the files when the user meant to
 * show a preview.
 *
 * Scoping to selected revisions is the other half. A user sharing one tested
 * revision does not want the failed ones going with it, so "all" and "these
 * ones" have to produce different requests rather than the same one with a
 * cosmetic difference.
 *
 * Each open starts from a clean form. A dialog that remembers the last session's
 * selection offers a link the user did not configure, and the only way they find
 * out is after sending it.
 */

import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ShareDialog } from "@/components/model-detail/share-dialog";
import { storeLogin } from "@/lib/auth-store";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { FileRead, ShareLinkCreated, ShareLinkRead } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

function aGcode(over: Partial<FileRead> = {}): FileRead {
  return {
    id: 20,
    model_id: 1,
    original_filename: "part.gcode",
    file_type: "gcode",
    version: 1,
    design_version_id: 1,
    size_bytes: 4096,
    sha256: "b".repeat(64),
    geometric_sha256: null,
    revision_label: "PLA draft",
    revision_status: null,
    revision_notes: null,
    is_recommended: false,
    uploaded_at: FROZEN_NOW,
    metadata: null,
    tags: [],
    ...over,
  };
}

function aShareLink(over: Partial<ShareLinkRead> = {}): ShareLinkRead {
  return {
    id: 1,
    model_id: 1,
    allow_download: false,
    expires_at: "2026-02-01T00:00:00Z",
    created_at: FROZEN_NOW,
    revoked_at: null,
    is_active: true,
    access_count: 0,
    revision_file_ids: null,
    design_version_id: 1,
    ...over,
  };
}

/**
 * The creation response, which carries the token and URL a listing does not.
 * The distinction is the point: the link is shown once, at creation, and never
 * retrievable afterwards.
 */
function aCreatedShareLink(over: Partial<ShareLinkCreated> = {}): ShareLinkCreated {
  return { ...aShareLink(), token: "abc123", url: "/share/abc123", ...over };
}

function renderShare(options: RenderAppOptions & { files?: FileRead[]; open?: boolean } = {}) {
  const { files = [aGcode()], open = true, routes = {}, ...rest } = options;
  const onClose = vi.fn<() => void>();
  const result = renderApp(
    <ShareDialog modelId={1} files={files} open={open} onClose={onClose} />,
    {
      routes: {
        "GET /api/v1/models/1/shares": json([]),
        "POST /api/v1/models/1/shares": json(aCreatedShareLink()),
        ...routes,
      },
      ...rest,
    },
  );
  return { ...result, onClose };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ShareDialog", () => {
  describe("older links", () => {
    const first = "GET /api/v1/models/1/shares?limit=21";
    const more = first + "&before_id=31";
    const links = Array.from({ length: 21 }, (_, index) =>
      aShareLink({ id: 50 - index, access_count: 50 - index, is_active: index === 20 }),
    );

    it("revokes a link beyond the first page", async () => {
      const user = userEvent.setup();
      const view = renderShare({
        routes: {
          [first]: json(links),
          [more]: json(links.slice(20)),
          "DELETE /api/v1/shares/30": json(aShareLink({ id: 30, is_active: false })),
        },
      });
      const dialog = within(await screen.findByRole("dialog"));
      const load = await dialog.findByRole("button", { name: "Load more" });
      expect(dialog.getByText(/31 views/)).toBeVisible();
      expect(dialog.queryByText(/30 views/)).toBeNull();
      expect(view.requestsWithMethod("GET")).toHaveLength(1);
      await user.click(load);
      expect(await dialog.findByText(/30 views/)).toBeVisible();
      expect(dialog.getByText(/31 views/)).toBeVisible();
      expect(dialog.queryByRole("button", { name: "Load more" })).toBeNull();

      view.route({ [first]: json(links.slice(0, 20)) });
      await user.click(dialog.getByRole("button", { name: "Revoke" }));
      await waitFor(() => expect(dialog.queryByText(/30 views/)).toBeNull());
      expect(await dialog.findByText(/50 views/)).toBeVisible();
      expect(dialog.queryByRole("button", { name: "Load more" })).toBeNull();
      expect(view.requestsWithMethod("DELETE").map((call) => call.url)).toEqual([
        "/api/v1/shares/30",
      ]);
    });

    it("retries only the missing page while keeping earlier links", async () => {
      const user = userEvent.setup();
      const view = renderShare({
        routes: { [first]: json(links), [more]: json({ detail: "unavailable" }, 503) },
      });
      const dialog = within(await screen.findByRole("dialog"));
      await user.click(await dialog.findByRole("button", { name: "Load more" }));
      const problem = await dialog.findByRole("alert");
      expect(dialog.getByText(/50 views/)).toBeVisible();
      view.route({ [more]: json(links.slice(20)) });
      await user.click(within(problem).getByRole("button", { name: "Retry" }));
      expect(await dialog.findByText(/30 views/)).toBeVisible();
      expect(dialog.queryByRole("alert")).toBeNull();
      expect(view.requestsWithMethod("GET").map((call) => "GET " + call.url)).toEqual([
        first,
        more,
        more,
      ]);
    });

    it.each([403, 404])("drops previous links when access ends with %i", async (status) => {
      const user = userEvent.setup();
      const view = renderShare({
        routes: {
          [first]: json(links.map((link) => ({ ...link, is_active: true }))),
          [more]: json({ detail: "model_unavailable" }, status),
        },
      });
      const dialog = within(await screen.findByRole("dialog"));
      await user.click(await dialog.findByRole("button", { name: "Load more" }));
      const problem = await dialog.findByRole("alert");
      expect(dialog.queryByText(/50 views/)).toBeNull();
      expect(dialog.queryByRole("button", { name: "Revoke" })).toBeNull();
      view.route({ [first]: json([aShareLink({ id: 70, access_count: 70 })]) });
      await user.click(within(problem).getByRole("button", { name: "Retry" }));
      expect(await dialog.findByText(/70 views/)).toBeVisible();
      expect(view.requestsWithMethod("GET").map((call) => "GET " + call.url)).toEqual([
        first,
        more,
        first,
      ]);
    });

    it("discards a late continuation when the model changes", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const view = renderShare({
        routes: {
          [first]: json(links),
          [more]: () => pending.promise,
          "GET /api/v1/models/2/shares": json([]),
        },
      });
      await user.click(await screen.findByRole("button", { name: "Load more" }));
      await waitFor(() => expect(view.requestsWithMethod("GET")).toHaveLength(2));
      view.rerender(<ShareDialog modelId={2} files={[]} open onClose={view.onClose} />);
      await screen.findByText("No share links yet.");
      await act(async () => pending.resolve(json(links.slice(20))));
      expect(screen.queryByText(/30 views/)).toBeNull();
      expect(screen.getByText("No share links yet.")).toBeVisible();
    });
  });

  describe("link list recovery", () => {
    it("recovers from a lost connection without creating a link", async () => {
      const user = userEvent.setup();
      const view = renderShare({
        routes: {
          "GET /api/v1/models/1/shares": () => Promise.reject(new TypeError("fetch failed")),
        },
      });
      const dialog = within(await screen.findByRole("dialog"));
      const problem = await dialog.findByRole("alert");
      expect(problem).toHaveTextContent(/reach the server/i);
      expect(dialog.queryByText("No share links yet.")).toBeNull();
      view.route({ "GET /api/v1/models/1/shares": json([]) });

      await user.click(within(problem).getByRole("button", { name: "Retry" }));

      expect(await dialog.findByText("No share links yet.")).toBeVisible();
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("retries an unavailable list without claiming it is empty", async () => {
      const user = userEvent.setup();
      const view = renderShare({
        routes: { "GET /api/v1/models/1/shares": json({ detail: "private /srv/data" }, 503) },
      });

      const dialog = within(await screen.findByRole("dialog"));
      const problem = await dialog.findByRole("alert");
      expect(problem).toHaveTextContent(/server had a problem/i);
      expect(problem).not.toHaveTextContent("/srv/data");
      expect(dialog.queryByText("No share links yet.")).toBeNull();
      view.route({ "GET /api/v1/models/1/shares": json([aShareLink()]) });

      await user.click(within(problem).getByRole("button", { name: "Retry" }));

      expect(await dialog.findByText(/Active · view-only/)).toBeVisible();
      expect(dialog.queryByRole("alert")).toBeNull();
      expect(view.requestsWithMethod("GET")).toHaveLength(2);
      expect(view.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("keeps the created link when the list refresh fails", async () => {
      const user = userEvent.setup();
      const view = renderShare();
      const dialog = within(await screen.findByRole("dialog"));
      await dialog.findByText("No share links yet.");
      view.route({ "GET /api/v1/models/1/shares": json({ detail: "unavailable" }, 503) });

      await user.click(dialog.getByRole("button", { name: "Create link" }));

      const problem = await dialog.findByRole("alert");
      expect(dialog.getByDisplayValue(/\/share\/abc123/)).toBeVisible();
      expect(dialog.queryByText("No share links yet.")).toBeNull();
      view.route({ "GET /api/v1/models/1/shares": json([aShareLink()]) });
      await user.click(within(problem).getByRole("button", { name: "Retry" }));
      expect(await dialog.findByText(/Active · view-only/)).toBeVisible();
      expect(view.requestsWithMethod("POST")).toHaveLength(1);
    });

    it("keeps a confirmed creation ahead of a late empty list", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const view = renderShare({
        routes: { "GET /api/v1/models/1/shares": () => pending.promise },
      });
      const dialog = within(await screen.findByRole("dialog"));
      await waitFor(() => expect(view.requestsWithMethod("GET")).toHaveLength(1));
      view.route({ "GET /api/v1/models/1/shares": json([aShareLink()]) });

      await user.click(dialog.getByRole("button", { name: "Create link" }));
      await dialog.findByText(/Active · view-only/);
      await act(async () => pending.resolve(json([])));

      expect(dialog.getByText(/Active · view-only/)).toBeVisible();
      expect(dialog.queryByText("No share links yet.")).toBeNull();
      expect(view.requestsWithMethod("GET")).toHaveLength(2);
    });

    it("retries the list without repeating a confirmed revocation", async () => {
      const user = userEvent.setup();
      const view = renderShare({
        routes: {
          "GET /api/v1/models/1/shares": json([aShareLink()]),
          "DELETE /api/v1/shares/1": json(aShareLink({ revoked_at: FROZEN_NOW, is_active: false })),
        },
      });
      const dialog = within(await screen.findByRole("dialog"));
      const revoke = await dialog.findByRole("button", { name: /Revoke/ });
      view.route({ "GET /api/v1/models/1/shares": json({}, 503) });
      await user.click(revoke);

      const problem = await dialog.findByRole("alert");
      expect(dialog.queryByRole("button", { name: /Revoke/ })).toBeNull();
      view.route({ "GET /api/v1/models/1/shares": json([]) });
      await user.click(within(problem).getByRole("button", { name: "Retry" }));

      expect(await dialog.findByText("No share links yet.")).toBeVisible();
      expect(view.requestsWithMethod("DELETE")).toHaveLength(1);
    });

    it("discards the previous model's late list", async () => {
      const pending = Promise.withResolvers<Response>();
      let signal: AbortSignal | undefined;
      const view = renderShare({
        routes: {
          "GET /api/v1/models/1/shares": (_, init) => {
            signal = init?.signal ?? undefined;
            return pending.promise;
          },
          "GET /api/v1/models/2/shares": json([]),
        },
      });
      await waitFor(() => expect(signal).toBeDefined());
      expect(screen.queryByText("No share links yet.")).toBeNull();

      view.rerender(<ShareDialog modelId={2} files={[]} open onClose={view.onClose} />);
      await screen.findByText("No share links yet.");
      await act(async () => pending.resolve(json([aShareLink()])));

      expect(signal?.aborted).toBe(true);
      expect(screen.queryByText(/Active · view-only/)).toBeNull();
      expect(screen.getByText("No share links yet.")).toBeVisible();
    });

    it("ignores a creation that finishes in another session", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      const view = renderShare({
        routes: { "POST /api/v1/models/1/shares": () => pending.promise },
      });
      await user.click(await screen.findByRole("button", { name: "Create link" }));
      await waitFor(() => expect(view.requestsWithMethod("POST")).toHaveLength(1));
      view.route({ "GET /api/v1/models/1/shares": json({ detail: "forbidden" }, 403) });
      act(() => storeLogin("", { id: 2, username: "other", email: null, is_superuser: false }));
      await within(screen.getByRole("dialog")).findByRole("alert");

      await act(async () => pending.resolve(json(aCreatedShareLink())));

      expect(screen.queryByDisplayValue(/\/share\/abc123/)).toBeNull();
      expect(await navigator.clipboard.readText()).toBe("");
      expect(screen.queryByText(/Share link created/)).toBeNull();
    });

    it("retires the one-time link on a session change", async () => {
      const user = userEvent.setup();
      const view = renderShare();
      await user.click(await screen.findByRole("button", { name: "Create link" }));
      await screen.findByDisplayValue(/\/share\/abc123/);
      view.route({ "GET /api/v1/models/1/shares": json({ detail: "forbidden" }, 403) });

      act(() => storeLogin("", { id: 2, username: "other", email: null, is_superuser: false }));

      expect(screen.queryByDisplayValue(/\/share\/abc123/)).toBeNull();
      expect(await within(screen.getByRole("dialog")).findByRole("alert")).toBeVisible();
    });
  });

  describe("what it offers", () => {
    it("renders nothing while closed", () => {
      renderShare({ open: false });

      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("opens when asked", async () => {
      renderShare();

      expect(await screen.findByRole("dialog")).toBeInTheDocument();
    });

    it("lists the links already granted", async () => {
      renderShare({ routes: { "GET /api/v1/models/1/shares": json([aShareLink()]) } });

      await screen.findByRole("dialog");
      // "Active · view-only · all revs" — one line describing the whole grant.
      expect(await screen.findByText(/Active · view-only/)).toBeInTheDocument();
    });

    it("says so when nothing has been shared yet", async () => {
      renderShare();

      expect(await screen.findByText("No share links yet.")).toBeInTheDocument();
    });

    it("lets the owner revoke an unavailable selection", async () => {
      const user = userEvent.setup();
      const link = aShareLink({ is_active: false, revision_file_ids: [] });
      const { requestsWithMethod } = renderShare({
        routes: {
          "GET /api/v1/models/1/shares": json([link]),
          [`DELETE /api/v1/shares/${link.id}`]: json({ ...link, revoked_at: FROZEN_NOW }),
        },
      });

      expect(await screen.findByText(/Unavailable/)).toBeVisible();
      expect(screen.queryByText(/all revs|Expired/)).toBeNull();
      await user.click(screen.getByRole("button", { name: "Revoke" }));
      await waitFor(() => expect(requestsWithMethod("DELETE")).toHaveLength(1));
    });

    it("marks a revoked link as such", async () => {
      // A revoked link that still reads as active is a link somebody believes
      // still works.
      renderShare({
        routes: {
          "GET /api/v1/models/1/shares": json([
            aShareLink({ is_active: false, revoked_at: FROZEN_NOW }),
          ]),
        },
      });

      expect(await screen.findByText(/Revoked/)).toBeInTheDocument();
    });
  });

  describe("creating a link", () => {
    it("keeps downloading off unless the user asks for it", async () => {
      // A share that silently allowed downloads hands over the files when the
      // user meant to show a preview.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare();
      await screen.findByRole("dialog");

      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          allow_download: false,
        }),
      );
    });

    it("allows downloading when the user turns it on", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare();
      await screen.findByRole("dialog");
      await user.click(screen.getByRole("switch", { name: "Allow file download" }));

      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          allow_download: true,
        }),
      );
    });

    it("gives the link an expiry", async () => {
      // A link that never expires is a permanent hole in an otherwise private
      // library.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare();
      await screen.findByRole("dialog");

      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          expires_in_days: 7,
        }),
      );
    });

    it("refuses an expiry outside one to 365 days", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare();
      await screen.findByRole("dialog");
      const days = screen.getByLabelText("Expires (days)");
      await user.clear(days);
      await user.type(days, "0");

      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      expect(await screen.findByText("Enter a whole number of days from 1 to 365.")).toBeVisible();
      expect(days).toBeInvalid();
      expect(requestsWithMethod("POST")).toEqual([]);
    });

    it("shows the created link so it can be sent", async () => {
      const user = userEvent.setup();
      renderShare({
        routes: { "GET /api/v1/models/1/shares": json([]) },
      });
      await screen.findByRole("dialog");

      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      // In a read-only box, so the user copies it rather than retyping it.
      expect(await screen.findByDisplayValue(/\/share\/abc123/)).toBeInTheDocument();
    });
  });

  describe("revoking a link", () => {
    it.each([
      { id: 1, outcome: "revoked", visible: false },
      { id: 2, outcome: "different link", visible: true },
      { id: 1, outcome: "refused", visible: true },
    ])("updates the copy control after revocation: $outcome", async ({ id, outcome, visible }) => {
      const user = userEvent.setup();
      const revoked = aShareLink({ id, revoked_at: FROZEN_NOW, is_active: false });
      const response = Promise.withResolvers<Response>();
      const view = renderShare();
      const dialog = within(await screen.findByRole("dialog"));
      await dialog.findByText("No share links yet.");
      view.route({
        "GET /api/v1/models/1/shares": json(
          id === 1 ? [aShareLink()] : [aShareLink({ id }), aShareLink()],
        ),
        [`DELETE /api/v1/shares/${id}`]: () => response.promise,
      });
      await user.click(dialog.getByRole("button", { name: "Create link" }));
      const url = await dialog.findByDisplayValue(/\/share\/abc123/);
      const copy = dialog.getByRole("button", { name: "Copy link" });
      const [revoke] = await dialog.findAllByRole("button", { name: /Revoke/ });
      view.route({ "GET /api/v1/models/1/shares": json({ detail: "unavailable" }, 503) });

      await user.click(revoke);

      expect(view.requestsWithMethod("DELETE")).toHaveLength(1);
      expect(copy).toBeVisible();
      await act(async () =>
        response.resolve(
          outcome === "refused" ? json({ detail: "permission_denied" }, 403) : json(revoked),
        ),
      );
      if (outcome !== "refused") await dialog.findByRole("alert");
      expect(dialog.queryByDisplayValue(/\/share\/abc123/)).toBe(visible ? url : null);
      expect(dialog.queryByRole("button", { name: "Copy link" })).toBe(visible ? copy : null);
    });

    it("keeps a newer link when the previous revocation finishes", async () => {
      const user = userEvent.setup();
      const response = Promise.withResolvers<Response>();
      const view = renderShare();
      const dialog = within(await screen.findByRole("dialog"));
      await dialog.findByText("No share links yet.");
      view.route({
        "GET /api/v1/models/1/shares": json([aShareLink()]),
        "DELETE /api/v1/shares/1": () => response.promise,
      });
      const create = dialog.getByRole("button", { name: "Create link" });
      await user.click(create);
      await dialog.findByDisplayValue(/\/share\/abc123/);
      await user.click(await dialog.findByRole("button", { name: /Revoke/ }));
      expect(view.requestsWithMethod("DELETE")).toHaveLength(1);

      const next = aCreatedShareLink({ id: 2, token: "next", url: "/share/next" });
      view.route({
        "POST /api/v1/models/1/shares": json(next, 201),
        "GET /api/v1/models/1/shares": json([aShareLink({ id: 2 }), aShareLink()]),
      });
      await user.click(create);
      const url = await dialog.findByDisplayValue(/\/share\/next/);
      await dialog.findAllByRole("button", { name: /Revoke/ });
      view.route({ "GET /api/v1/models/1/shares": json([aShareLink({ id: 2 })]) });
      await act(async () =>
        response.resolve(json(aShareLink({ revoked_at: FROZEN_NOW, is_active: false }))),
      );

      await dialog.findByRole("button", { name: /Revoke/ });
      expect(url).toBeVisible();
      expect(dialog.getByRole("button", { name: "Copy link" })).toBeVisible();
    });

    it("revokes the link the user chose", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare({
        routes: {
          "GET /api/v1/models/1/shares": json([aShareLink()]),
          "DELETE /api/v1/shares/1": json(aShareLink({ revoked_at: FROZEN_NOW, is_active: false })),
        },
      });
      await screen.findByRole("dialog");

      await user.click(await screen.findByRole("button", { name: /Revoke/ }));

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.includes("/shares/1"))).toBe(
          true,
        ),
      );
    });
  });

  describe("closing", () => {
    it("tells the caller when the user dismisses it", async () => {
      const user = userEvent.setup();
      const { onClose } = renderShare();
      await screen.findByRole("dialog");

      await user.click(screen.getByRole("button", { name: "Cancel" }));

      expect(onClose).toHaveBeenCalled();
    });
  });
  describe("scoping a link to particular revisions", () => {
    it("defaults the share to the recommended revision", async () => {
      const user = userEvent.setup();
      const view = renderShare({
        files: [aGcode({ is_recommended: true }), aGcode({ id: 21, gcode_revision_number: 2 })],
      });
      await screen.findByRole("dialog");

      await user.click(screen.getByRole("button", { name: "Create link" }));

      await waitFor(() =>
        expect(JSON.parse(view.requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          revision_file_ids: [20],
        }),
      );
    });

    it("shares one revision chosen by its quick selector", async () => {
      const user = userEvent.setup();
      const view = renderShare({ files: [aGcode(), aGcode({ id: 21, gcode_revision_number: 2 })] });
      await user.click(await screen.findByRole("radio", { name: "Rev 1" }));

      await user.click(screen.getByRole("button", { name: "Create link" }));

      await waitFor(() =>
        expect(JSON.parse(view.requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          revision_file_ids: [20],
        }),
      );
    });

    it("shares every revision after an explicit choice", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare();
      await screen.findByRole("dialog");
      await user.click(screen.getByRole("radio", { name: "Every revision" }));

      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          revision_file_ids: null,
        }),
      );
    });

    it("shares only the revisions the user ticked", async () => {
      // A user sharing one tested revision does not want the failed ones going
      // with it.
      const user = userEvent.setup();
      const { requestsWithMethod } = renderShare({
        files: [aGcode(), aGcode({ id: 21, gcode_revision_number: 2 })],
      });
      await screen.findByRole("dialog");
      await user.click(screen.getByRole("radio", { name: "Selected revisions" }));

      await user.click(screen.getByRole("checkbox", { name: /^Rev 2/ }));
      await user.click(screen.getByRole("checkbox", { name: /^Rev 1/ }));
      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

      await waitFor(() =>
        expect(JSON.parse(requestsWithMethod("POST").at(-1)?.body ?? "{}")).toMatchObject({
          revision_file_ids: [20],
        }),
      );
    });

    it("cannot create a scoped link with nothing ticked", async () => {
      // A link scoped to no revisions grants nothing; creating one is a link the
      // recipient reports as broken.
      const user = userEvent.setup();
      renderShare();
      await screen.findByRole("dialog");
      await user.click(screen.getByRole("radio", { name: "Selected revisions" }));
      await user.click(screen.getByRole("checkbox", { name: /^Rev 1/ }));

      expect(screen.getByRole("button", { name: /Create link|Create/ })).toBeDisabled();
    });

    it("says how many revisions an existing link covers", async () => {
      // "All revisions" and "two of nine" are different grants, and the list is
      // the only place the difference shows.
      renderShare({
        routes: {
          "GET /api/v1/models/1/shares": json([aShareLink({ revision_file_ids: [20, 21] })]),
        },
      });

      expect(await screen.findByText(/2 revs/)).toBeInTheDocument();
    });
  });

  describe("handing the link over", () => {
    it("copies the created link to the clipboard", async () => {
      // It is shown once and never retrievable; retyping a token by hand is not
      // a realistic alternative.
      // `userEvent.setup()` installs a working clipboard stub, so what is asserted
      // is the text a user would paste.
      const user = userEvent.setup();
      renderShare();
      await screen.findByRole("dialog");
      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));
      await screen.findByDisplayValue(/\/share\/abc123/);

      // The copy control sits immediately after the read-only token box; it
      // carries only an icon.
      // SAFETY: the sibling is that button — the box is rendered only inside the
      // created-link row, which is the row this test just made appear.
      await user.click(
        screen.getByDisplayValue(/\/share\/abc123/).nextElementSibling as HTMLElement,
      );

      await waitFor(async () =>
        expect(await navigator.clipboard.readText()).toContain("/share/abc123"),
      );
    });

    it("says the new link was not copied when the clipboard refuses", async () => {
      const user = userEvent.setup();
      vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
      const original = document.execCommand;
      document.execCommand = () => false;
      try {
        renderShare();
        await screen.findByRole("dialog");
        await user.click(screen.getByRole("button", { name: /Create link|Create/ }));

        expect(await screen.findByText("Share link created.")).toBeVisible();
        expect(
          screen.getByText("Copy failed. Select the text and copy it manually."),
        ).toBeVisible();
        expect(screen.queryByText("Share link created and copied.")).toBeNull();
      } finally {
        document.execCommand = original;
        vi.restoreAllMocks();
      }
    });

    it("reports a refused copy of the shown link instead of confirming it", async () => {
      const user = userEvent.setup();
      renderShare();
      await screen.findByRole("dialog");
      await user.click(screen.getByRole("button", { name: /Create link|Create/ }));
      await screen.findByDisplayValue(/\/share\/abc123/);
      vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
      const original = document.execCommand;
      document.execCommand = () => false;
      try {
        // SAFETY: the sibling is the icon-only copy button of the created-link row.
        await user.click(
          screen.getByDisplayValue(/\/share\/abc123/).nextElementSibling as HTMLElement,
        );

        expect(
          await screen.findByText("Copy failed. Select the text and copy it manually."),
        ).toBeVisible();
      } finally {
        document.execCommand = original;
        vi.restoreAllMocks();
      }
    });
  });
});
