import { SettingsPanel } from "@/components/settings-panel";
import { queryKeys } from "@/lib/query-client";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { aCollection, aVaultConfig, vaultStats } from "@/test-support/factories";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";

export const HEALTH = {
  status: "ok",
  version: "0.12.1",
  database: { status: "ok" },
  storage: { status: "ok", backend: "local" },
};

export const VAULT_CONFIG = aVaultConfig({
  storage_backend: "local",
  data_dir: "/data/files",
  backup_retention_days: 30,
  automatic_backups_enabled: false,
  automatic_backup_time_utc: "02:00",
  automatic_backup_last_attempt_at: null,
  manual_local_backup_enabled: true,
  automatic_local_backup_enabled: true,
  trash_retention_days: 30,
  model_thumbnail_width: 640,
  currency: "USD",
});

const VAULT_STATS = vaultStats();

/** jsdom has no layout, so nothing ever enters the view of "On this page". */
export class IdleIntersectionObserver implements IntersectionObserver {
  readonly root = null;
  readonly rootMargin = "0px";
  readonly scrollMargin = "0px";
  readonly thresholds = [0];
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
}

export function renderSettings(options: RenderAppOptions = {}, ui = <SettingsPanel />) {
  const { seed = [], routes = {}, ...rest } = options;
  return renderApp(ui, {
    seed: [[queryKeys.vaultStats, VAULT_STATS], ...seed],
    routes: {
      "GET /api/v1/health/details": json(HEALTH),
      "GET /api/v1/health/releases/latest": json({
        status: "up_to_date",
        update_available: false,
        current_version: "0.12.1",
        latest_version: "0.12.1",
      }),
      "GET /api/v1/config": json(VAULT_CONFIG),
      "GET /api/v1/auth/api-keys": json([]),
      "GET /api/v1/slicing/engines": json({ enabled: false, engines: [] }),
      "GET /api/v1/slicing/settings": json({
        edit_epoch: "d".repeat(32),
        edit_version: 1,
        engines: [],
      }),
      "GET /api/v1/browser-pairings": json([]),
      "GET /api/v1/config/mcp": json({ url: null }),
      "GET /api/v1/config/mcp/access": json({
        enabled: false,
        address: null,
        edit_epoch: "a".repeat(32),
        edit_version: 1,
      }),
      "GET /api/v1/admin/users": json([]),
      "GET /api/v1/admin/user-access": json({ printer_count: 0, users: [] }),
      ...collectionTreeRoutes([aCollection({ id: 5, name: "Parts" })]),
      "GET /api/v1/printers": json([]),
      "GET /api/v1/libraries": json([]),
      "GET /api/v1/notifications": json({ enabled: false, channels: [] }),
      "GET /api/v1/notifications/deliveries": json([]),
      "GET /api/v1/auth/oidc": json({ enabled: false }),
      "GET /api/v1/energy/connections": json({ items: [], next_cursor: null }),
      "GET /api/v1/spoolman/status": json({ enabled: false, url: null, reachable: false }),
      "GET /api/v1/maintenance/audits": json([]),
      "GET /api/v1/models/trash": json([]),
      "GET /api/v1/multipart-models/trash": json([]),
      "GET /api/v1/collections/trash": json([]),
      "GET /api/v1/admin/gc": json(null),
      "GET /api/v1/backups": json([]),
      "GET /api/v1/backups/sources": json([]),
      "GET /api/v1/backups/unowned-local": json([]),
      "GET /api/v1/backups/unowned-remote": json([]),
      "GET /api/v1/snapshots/exports": json([]),
      "GET /api/v1/snapshots": json({
        available: true,
        reason: null,
        root: "/data/repositories",
        retention_enabled: true,
        repositories: [],
      }),
      "GET /api/v1/storage-connections": json([]),
      "GET /api/v1/storage/providers": json([]),
      "GET /api/v1/models/stats": json(VAULT_STATS),
      ...routes,
    },
    ...rest,
  });
}
