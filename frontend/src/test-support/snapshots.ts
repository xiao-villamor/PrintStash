import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import words from "@/components/settings/snapshots/messages/en.json";
import type {
  PreparedSnapshot,
  SnapshotEntry,
  SnapshotOverview,
  SnapshotRepository,
} from "@/lib/api/snapshots";
import { aJob } from "@/test-support/factories";
import { json, type RenderAppResult, type RouteTable } from "@/test-support/render";
import { renderSettings } from "@/test-support/settings";
import type { JobStatus } from "@/types";

export const SNAPSHOTS_API = "/api/v1/snapshots";
export const REPOSITORY_ID = "1".repeat(32);
export const RUSTIC_ID = "a".repeat(64);
export const SNAPSHOT_ID = "b".repeat(64);
/** How the snapshot of `anEntry()` is named on screen. */
export const MADE_ON = /^Jan 15, 2026/;

export function aRepository(override: Partial<SnapshotRepository> = {}): SnapshotRepository {
  return {
    id: REPOSITORY_ID,
    name: "Shelf disk",
    location: "shelf",
    connection_id: null,
    rustic_id: RUSTIC_ID,
    state: "ready",
    primary_id: null,
    revision: 4,
    enabled: true,
    automatic: false,
    time_utc: "02:00",
    checked_at: null,
    last_snapshot_at: null,
    problems: [],
    error_code: null,
    same_disk: false,
    latest_job_id: null,
    latest_outcome: null,
    ...override,
  };
}

export function aReplica(override: Partial<SnapshotRepository> = {}): SnapshotRepository {
  return aRepository({
    id: "2".repeat(32),
    name: "Off-site",
    location: "off-site",
    rustic_id: "c".repeat(64),
    primary_id: REPOSITORY_ID,
    ...override,
  });
}

export function anEntry(override: Partial<SnapshotEntry> = {}): SnapshotEntry {
  return {
    snapshot_id: SNAPSHOT_ID,
    created_at: "2026-01-15T12:00:00",
    verified_at: null,
    failed_check_at: null,
    size_bytes: 100 * 1024 * 1024,
    added_bytes: 5 * 1024 * 1024,
    backup_id: "d".repeat(32),
    original: null,
    ...override,
  };
}

export function aPreparedSnapshot(override: Partial<PreparedSnapshot> = {}): PreparedSnapshot {
  return {
    export_id: "export-one",
    snapshot_id: SNAPSHOT_ID,
    repository_name: "Shelf disk",
    created_at: "2026-01-15T12:00:00",
    size_bytes: 100 * 1024 * 1024,
    expires_at: "2026-01-17T12:00:00Z",
    interrupted: false,
    ...override,
  };
}

export const prepared = (...snapshots: PreparedSnapshot[]): RouteTable => ({
  [`GET ${SNAPSHOTS_API}/exports`]: json(snapshots),
});

export function overview(
  repositories: SnapshotRepository[],
  override: Partial<SnapshotOverview> = {},
): Response {
  return json({
    available: true,
    reason: null,
    root: "/data/repositories",
    retention_enabled: false,
    repositories,
    ...override,
  } satisfies SnapshotOverview);
}

export const page = (...items: SnapshotEntry[]) => json({ items, total: items.length });
export const accepted = (job_id: string) =>
  json({ job_id, state: "queued", message: "queued" }, 202);

export function finished(job_id: string, job: Partial<JobStatus> = {}): RouteTable {
  return {
    "GET /api/v1/jobs": json([aJob({ job_id, kind: "backups.snapshot", ...job })]),
  };
}

/**
 * Settings > Backups for an administrator, once its incremental backups are on screen.
 * Their words arrive in a chunk of their own, which is the one slow step on a cold start.
 */
export async function openSnapshots(routes: RouteTable = {}): Promise<RenderAppResult> {
  const app = renderSettings({
    at: "/settings?section=backup",
    routes: { ...prepared(), ...routes },
  });
  await screen.findByText(words.title, {}, { timeout: 4_000 });
  return app;
}

export function openRepository(
  repository = aRepository(),
  routes: RouteTable = {},
): Promise<RenderAppResult> {
  return openSnapshots({
    [`GET ${SNAPSHOTS_API}`]: overview([repository]),
    [`GET ${SNAPSHOTS_API}/repositories/`]: page(anEntry()),
    ...routes,
  });
}

/** What was asked of the snapshot SNAPSHOTS_API with this method, in order. */
export const sent = (app: RenderAppResult, method: string) =>
  app
    .requestsWithMethod(method)
    .filter(({ url }) => url.startsWith(SNAPSHOTS_API))
    .map(({ url, body }) => ({ url, body: body === "" ? null : JSON.parse(body) }));

export const press = async (name: string) =>
  userEvent.click(await screen.findByRole("button", { name }));

export async function choose(row: string | RegExp, action: string) {
  const name =
    row instanceof RegExp
      ? new RegExp(`^More actions for ${row.source.slice(1)}`)
      : `More actions for ${row}`;
  await userEvent.click(await screen.findByRole("button", { name }));
  await userEvent.click(await screen.findByRole("menuitem", { name: action }));
}

export const dialog = (name: string | RegExp) => screen.findByRole("dialog", { name });
