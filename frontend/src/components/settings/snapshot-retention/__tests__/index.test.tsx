/**
 * Snapshot cleanup deletes restore points for good, so nothing may happen without a
 * person who saw the exact dates and IDs. These tests pin the requests: a preview
 * deletes nothing, each cleanup sends only the reviewed plan after its own
 * confirmation, and an answer that is missing or unclear never reads as success.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SnapshotRetention } from "@/components/settings/snapshot-retention";
import type { PruneReview, RetentionPreview } from "@/lib/api/snapshot-retention";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import { clearLogin } from "@/lib/auth-store";
import { syncImportJobs } from "@/lib/task-center";
import { aJob } from "@/test-support/factories";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";
import type { JobStatus } from "@/types";

const RETENTION = "/api/v1/snapshots/repositories/repo-1/retention";
const POST = `POST ${RETENTION}`;
const JOBS = "GET /api/v1/jobs";
const MADE_AT = "2026-01-15T10:00:00Z";
const EXPIRES_AT = "2026-01-15T10:15:00Z";
const OLD = "a1".repeat(32);
const OLDER = "b2".repeat(32);
const TOKEN = "reviewed-removal";
const PRUNE_TOKEN = "reviewed-space";
const MIB = 1024 * 1024;
const CATALOG_LOAD_MS = 4_000;

const REPOSITORY: SnapshotRepository = {
  id: "repo-1",
  name: "Garage disk",
  location: "garage",
  connection_id: null,
  rustic_id: "c".repeat(64),
  state: "ready",
  primary_id: null,
  revision: 3,
  enabled: true,
  automatic: true,
  time_utc: "02:00",
  checked_at: null,
  last_snapshot_at: null,
  problems: [],
  error_code: null,
  same_disk: false,
  latest_job_id: null,
  latest_outcome: "completed",
};

type RetentionResult = Partial<RetentionPreview & { removed: number; marked_bytes: number }>;

let jobs = 0;

const FIRST_RUN: PruneReview = {
  status: "ready",
  token: PRUNE_TOKEN,
  stored_packs: 40,
  stored_bytes: 900 * MIB,
  marked_packs: 0,
  marked_bytes: 0,
};
const SECOND_RUN: PruneReview = { ...FIRST_RUN, marked_packs: 6, marked_bytes: 120 * MIB };

function aPreview(override: Partial<RetentionPreview> = {}): RetentionPreview {
  return {
    expires_at: EXPIRES_AT,
    protected_count: 5,
    forget: {
      token: TOKEN,
      candidates: [
        { snapshot_id: OLD, created_at: "2025-11-02T12:00:00Z" },
        { snapshot_id: OLDER, created_at: "2025-10-30T12:00:00Z" },
      ],
    },
    prune: { status: "nothing_removed" },
    ...override,
  };
}

function answers(result: RetentionResult | null, job: Partial<JobStatus> = {}): RouteTable {
  jobs += 1;
  const job_id = `retention-${jobs}`;
  return {
    [POST]: json({ job_id, message: "queued" }),
    [JOBS]: json([
      {
        ...aJob({ job_id, kind: "backups.snapshot", finished_at: MADE_AT, ...job }),
        result,
      },
    ]),
  };
}

const button = (name: string) => screen.getByRole("button", { name });
const press = (name: string) => userEvent.click(button(name));

const findRowAction = () =>
  screen.findByRole("button", { name: "Review…" }, { timeout: CATALOG_LOAD_MS });

function renderRow(routes: RouteTable = {}, repository = REPOSITORY) {
  const app = renderApp(<SnapshotRetention repository={repository} />, { routes });
  const sent = () =>
    app
      .requestsWithMethod("POST")
      .filter(({ url }) => url === RETENTION)
      .map(({ body }) => JSON.parse(body));
  return { ...app, sent };
}

async function openDialog(routes: RouteTable = {}) {
  const app = renderRow(routes);
  await userEvent.click(await findRowAction());
  return app;
}

async function openReview(preview: Partial<RetentionPreview> = {}) {
  const app = await openDialog(answers(aPreview(preview)));
  await press("Create preview");
  await screen.findByRole("heading", { name: "Space to free up" });
  return app;
}

async function confirmRemoval() {
  await press("Remove snapshots…");
  await press("Remove snapshots");
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("SnapshotRetention", () => {
  describe("limits", () => {
    it("asks the server for nothing until a preview is requested", async () => {
      const app = await openDialog();

      expect(screen.getByLabelText("Daily")).toHaveValue(7);
      expect(app.requests()).toEqual([]);
    });

    it("previews the default limits", async () => {
      const app = await openReview();

      expect(app.sent()).toEqual([
        { revision: 3, action: "preview", daily: 7, weekly: 4, monthly: 12 },
      ]);
    });

    it("previews the edited limits", async () => {
      const app = await openDialog(answers(aPreview()));
      await userEvent.clear(screen.getByLabelText("Daily"));
      await userEvent.type(screen.getByLabelText("Daily"), "1");
      await userEvent.clear(screen.getByLabelText("Monthly"));
      await userEvent.type(screen.getByLabelText("Monthly"), "100");

      await press("Create preview");

      await waitFor(() => expect(app.sent()).toHaveLength(1));
      expect(app.sent()[0]).toMatchObject({ daily: 1, weekly: 4, monthly: 100 });
    });

    it.each(["0", "101", "1.5", ""])("refuses a limit of '%s'", async (value) => {
      const app = await openDialog(answers(aPreview()));
      const field = screen.getByLabelText("Weekly");
      await userEvent.clear(field);
      if (value) await userEvent.type(field, value);

      await press("Create preview");

      expect(field).toBeInvalid();
      expect(screen.getByRole("alert")).toBeVisible();
      expect(app.sent()).toEqual([]);
    });
  });

  describe("review", () => {
    it("lists the date with the full ID of every snapshot to remove", async () => {
      await openReview();

      const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
      expect(rows).toHaveLength(2);
      expect(rows[0]).toHaveTextContent(/Nov 2, 2025/);
      expect(rows[0]).toHaveTextContent(OLD);
      expect(rows[1]).toHaveTextContent(/Oct 30, 2025/);
      expect(rows[1]).toHaveTextContent(OLDER);
    });

    it("counts every snapshot that stays", async () => {
      await openReview();

      expect(screen.getByText("Staying in total").parentElement).toHaveTextContent(
        "Staying in total5",
      );
    });

    it("offers no removal when nothing is past the limits", async () => {
      await openReview({ forget: { token: TOKEN, candidates: [] } });

      expect(screen.getByText("No snapshots to remove with these limits.")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Remove snapshots…" })).toBeNull();
    });

    it("blocks both cleanups once the preview expires", async () => {
      await openReview({ expires_at: MADE_AT, prune: SECOND_RUN });

      expect(button("Remove snapshots…")).toBeDisabled();
      expect(button("Free up space…")).toBeDisabled();
      expect(screen.getByRole("alert")).toHaveTextContent("This preview has expired.");
      expect(button("New preview")).toBeEnabled();
    });

    it("blocks an open confirmation when the preview expires", async () => {
      const app = await openReview();
      await press("Remove snapshots…");
      expect(button("Remove snapshots")).toBeEnabled();
      const later = Date.now() + 16 * 60_000;

      vi.spyOn(Date, "now").mockReturnValue(later);

      await waitFor(() => expect(button("Remove snapshots")).toBeDisabled(), { timeout: 3_000 });
      expect(app.sent()).toHaveLength(1);
    });

    it("measures the preview's validity by the server's clock", async () => {
      vi.spyOn(Date, "now").mockReturnValue(Date.parse("2031-01-01T00:00:00Z"));

      await openReview();

      expect(screen.getByText("This preview is valid for 15:00.")).toBeVisible();
    });

    it.each([
      { step: "removal", preview: { forget: { ...aPreview().forget, token: "" } } },
      { step: "prune", preview: { prune: { ...FIRST_RUN, token: "" } } },
    ])("rejects a preview without the token of its $step", async ({ preview }) => {
      await openDialog(answers(aPreview(preview)));

      await press("Create preview");

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(screen.queryByRole("table")).toBeNull();
    });

    it("keeps the limits when the preview fails", async () => {
      await openDialog(answers(null, { state: "failed", error: "rustic_repository_unavailable" }));
      await userEvent.clear(screen.getByLabelText("Daily"));
      await userEvent.type(screen.getByLabelText("Daily"), "30");

      await press("Create preview");

      expect(await screen.findByRole("alert")).toHaveTextContent(
        /^PrintStash could not read the repository\./,
      );
      expect(screen.getByLabelText("Daily")).toHaveValue(30);
    });
  });

  describe("removing snapshots", () => {
    it("removes nothing before the confirmation", async () => {
      const app = await openReview();

      await press("Remove snapshots…");

      const confirm = screen.getByRole("dialog", { name: "Snapshots to remove: 2" });
      expect(confirm).toHaveTextContent("Garage disk");
      expect(confirm).toHaveTextContent(OLD);
      expect(confirm).toHaveTextContent(OLDER);
      expect(within(confirm).getByRole("button", { name: "Cancel" })).toHaveFocus();
      expect(app.sent()).toHaveLength(1);
    });

    it("returns to the review when the removal is cancelled", async () => {
      const app = await openReview();
      await press("Remove snapshots…");

      await press("Cancel");

      await waitFor(() => expect(screen.getAllByRole("dialog")).toHaveLength(1));
      expect(screen.getByRole("table")).toBeVisible();
      expect(app.sent()).toHaveLength(1);
    });

    it("removes exactly the reviewed preview", async () => {
      const app = await openReview();
      app.route(answers({ removed: 2 }));

      await confirmRemoval();

      await screen.findByText("Snapshots removed: 2");
      expect(app.sent().slice(1)).toEqual([
        {
          revision: 3,
          action: "forget",
          daily: 7,
          weekly: 4,
          monthly: 12,
          token: TOKEN,
          confirmed: true,
        },
      ]);
    });

    it("keeps the reviewed revision when the repository changes meanwhile", async () => {
      const app = await openReview();
      app.rerender(<SnapshotRetention repository={{ ...REPOSITORY, revision: 4 }} />);
      app.route(answers({ removed: 2 }));

      await confirmRemoval();

      await waitFor(() => expect(app.sent()).toHaveLength(2));
      expect(app.sent()[1]).toMatchObject({ action: "forget", revision: 3 });
    });

    it("asks for a new preview after a removal", async () => {
      const app = await openReview();
      app.route(answers({ removed: 2 }));

      await confirmRemoval();

      expect(await screen.findByRole("status")).toHaveTextContent(
        /In 24 hours, create a new preview/,
      );
      expect(button("Create preview")).toBeEnabled();
      expect(screen.queryByRole("button", { name: /Remove snapshots|Free up space/ })).toBeNull();
    });

    it("offers no second cleanup while one runs", async () => {
      const app = await openReview();
      app.route(answers(null, { state: "running", finished_at: null }));

      await confirmRemoval();

      expect(await screen.findByText("Removing snapshots")).toBeVisible();
      expect(
        screen.queryByRole("button", { name: /Remove snapshots|Free up space|Create preview/ }),
      ).toBeNull();
      expect(app.sent()).toHaveLength(2);
    });

    it("reports a cleanup that ends after the dialog was closed", async () => {
      const app = await openReview();
      const running = answers(null, { state: "running", finished_at: null });
      app.route(running);
      await confirmRemoval();
      await screen.findByText("Removing snapshots");
      await userEvent.click(screen.getAllByRole("button", { name: "Close" }).at(-1)!);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      app.route({
        [JOBS]: json([
          {
            ...aJob({ job_id: `retention-${jobs}`, kind: "backups.snapshot" }),
            result: { removed: 2 },
          },
        ]),
      });
      await act(() => syncImportJobs());

      await waitFor(() => expect(screen.getByText("Snapshots removed: 2")).toBeVisible());
    });

    it.each([
      { code: "rustic_review_required", says: /^Nothing was removed: the repository changed/ },
      { code: "rustic_busy", says: /^Another task is using this repository/ },
    ])("says that nothing was removed when the server answers $code", async ({ code, says }) => {
      const app = await openReview();
      app.route({ [POST]: json({ detail: code }, 409) });

      await confirmRemoval();

      expect(await screen.findByRole("alert")).toHaveTextContent(says);
      expect(button("Create preview")).toBeEnabled();
      expect(screen.queryByRole("table")).toBeNull();
    });

    it.each([
      { code: "rustic_retention_stale", says: /^Nothing was removed: the repository changed/ },
      { code: "rustic_retention_unverified", says: /no checked snapshot would remain/ },
      { code: "rustic_retention_not_owner", says: /was not created by this PrintStash/ },
      { code: "rustic_retention_inventory_incomplete", says: /the snapshot list does not match/ },
      { code: "rustic_retention_restore_pending", says: /a restore has not finished/ },
    ])("says that nothing was removed when the Job ends with $code", async ({ code, says }) => {
      const app = await openReview();
      app.route(answers(null, { state: "failed", error: code }));

      await confirmRemoval();

      expect(await screen.findByRole("alert")).toHaveTextContent(says);
    });

    it.each([
      {
        label: "its Job fails",
        routes: () => answers(null, { state: "failed", error: "rustic_retention_unconfirmed" }),
      },
      { label: "its Job is cancelled", routes: () => answers(null, { state: "cancelled" }) },
      { label: "its Job names no count", routes: () => answers({}) },
      { label: "the server fails", routes: () => ({ [POST]: json({ detail: "boom" }, 500) }) },
      {
        label: "the answer is lost",
        routes: () => ({ [POST]: () => Promise.reject(new TypeError("Failed to fetch")) }),
      },
    ])("asks for a new preview when $label", async ({ routes }) => {
      const app = await openReview();
      app.route(routes());

      await confirmRemoval();

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "PrintStash could not confirm that the cleanup finished. Create a new preview to see what is left.",
      );
      expect(button("Create preview")).toBeEnabled();
    });
  });

  describe("freeing space", () => {
    it.each([
      {
        prune: { status: "waiting", ready_at: "2026-01-16T09:00:00Z" } as const,
        says: /^Available from Jan 16, 2026/,
      },
      {
        prune: { status: "nothing_removed" } as const,
        says: /^Available 24 hours after snapshots are removed here/,
      },
      {
        prune: { status: "check_required" } as const,
        says: /^An earlier cleanup did not finish\. Choose “Check all data”/,
      },
    ])("holds back freeing space while it is $prune.status", async ({ prune, says }) => {
      await openReview({ prune });

      expect(button("Free up space…")).toBeDisabled();
      expect(screen.getByText(says)).toBeVisible();
      expect(screen.queryByText("Stored now")).toBeNull();
    });

    it("says that a first run frees nothing yet", async () => {
      await openReview({ prune: FIRST_RUN });

      expect(screen.getByText(/^This run frees no space yet\..* after 24 hours/)).toBeVisible();
      expect(screen.getByText("Deleted now").parentElement).toHaveTextContent(
        "Up to 0 BData packs: 0",
      );
    });

    it("shows what a second run can delete", async () => {
      await openReview({ prune: SECOND_RUN });

      expect(screen.getByText(/^This run deletes data that an earlier run marked/)).toBeVisible();
      expect(screen.getByText("Stored now").parentElement).toHaveTextContent(
        /900(\.0)? MBData packs: 40/,
      );
      expect(screen.getByText("Deleted now").parentElement).toHaveTextContent(
        /Up to 120(\.0)? MBData packs: 6/,
      );
    });

    it("admits that the newly unused data is unknown", async () => {
      await openReview({ prune: SECOND_RUN });

      expect(screen.getByText("Marked for a later run").parentElement).toHaveTextContent(
        "Not known yet",
      );
    });

    it("repeats the effects in a confirmation of its own", async () => {
      const app = await openReview({ prune: SECOND_RUN });

      await press("Free up space…");

      const confirm = screen.getByRole("dialog", { name: "Free up space in “Garage disk”?" });
      expect(confirm).toHaveTextContent("No snapshot is removed.");
      expect(confirm).toHaveTextContent(/Up to 120(\.0)? MB/);
      expect(confirm).not.toHaveTextContent(OLD);
      expect(app.sent()).toHaveLength(1);
    });

    it("frees space only with the review of its own step", async () => {
      const app = await openReview({ prune: SECOND_RUN });
      await press("Free up space…");
      app.route(answers({ removed: 0, marked_bytes: 0 }));

      await press("Free up space");

      await waitFor(() =>
        expect(screen.getByText("Cleanup finished in “Garage disk”.")).toBeVisible(),
      );
      expect(app.sent()[1]).toEqual({
        revision: 3,
        action: "prune",
        daily: 7,
        weekly: 4,
        monthly: 12,
        token: PRUNE_TOKEN,
        confirmed: true,
      });
    });

    it.each([
      { marked_bytes: 120 * MIB, says: /^About 120(\.0)? MB is marked.* In 24 hours/ },
      { marked_bytes: 0, says: /^No more data is waiting/ },
    ])("tells whether another run is needed with $marked_bytes marked", async (left) => {
      const app = await openReview({ prune: FIRST_RUN });
      await press("Free up space…");
      app.route(answers({ removed: 0, marked_bytes: left.marked_bytes }));

      await press("Free up space");

      expect(await screen.findByText(left.says)).toBeVisible();
    });

    it("points to a check when Rustic cannot plan the prune", async () => {
      await openDialog(answers(null, { state: "failed", error: "rustic_prune_preview_failed" }));

      await press("Create preview");

      expect(await screen.findByRole("alert")).toHaveTextContent(/Choose “Check all data”/);
    });
  });

  describe("access", () => {
    it("waits while the repository has other work", async () => {
      renderRow({}, { ...REPOSITORY, latest_outcome: "publishing" });

      expect(await findRowAction()).toBeDisabled();
      expect(
        screen.getByText("Available once the current task in this repository ends."),
      ).toBeVisible();
    });

    it("drops the preview when the session ends", async () => {
      await openReview();

      act(() => clearLogin());

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });

    it("shows nothing to a member", async () => {
      const app = renderApp(<SnapshotRetention repository={REPOSITORY} />, {
        auth: memberSession(),
      });

      await waitFor(() =>
        expect(
          app.client.getQueryData(["feature-messages", "snapshot-retention", "en"]),
        ).toBeDefined(),
      );
      expect(screen.queryByRole("button", { name: "Review…" })).toBeNull();
      expect(app.requests()).toEqual([]);
    });
  });
});
