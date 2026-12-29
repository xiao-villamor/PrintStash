import { useQuery } from "@tanstack/react-query";
import { getFleetOverview } from "@/lib/api/fleet";
import { getHomeLayout } from "@/lib/api/home";
import { listInboxAttention } from "@/lib/api/inbox";
import { listLibraryPage } from "@/lib/api/library-browse";
import { searchCollections } from "@/lib/api/taxonomy";
import { useAuth } from "@/lib/auth-context";
import { useFleetSummary, useVaultConfig } from "@/lib/queries";
import { filamentProfilesOptions } from "@/lib/queries/profiles";
import { adminUsersOptions } from "@/lib/queries/settings-account";
import { printStatisticsOptions } from "@/lib/queries/statistics";
import { storageWriteStateOptions } from "@/lib/queries/storage-write-state";
import type { StatsRange } from "@/lib/stats-range";
import type { ModelSort } from "@/types";
import { useWorkshopCollection } from "./collection-read";

// Twelve fills whole rows at two, three, four and six columns.
export const RECENT_MODEL_LIMIT = 12;
/** Home summarizes the rolling month Statistics opens on, so both share one read. */
const WORKSHOP_RANGE: StatsRange = { kind: "preset", preset: "30d" };

/** The two model lists Home offers: newest in the library, and newest on a printer. */
export type WorkshopModelsView = "added" | "printed";
const MODEL_SORT = {
  added: "date-desc",
  printed: "printed-desc",
} as const satisfies Record<WorkshopModelsView, ModelSort>;

/**
 * The workshop's incidents and whether it has printers. The page asks once per
 * visit; a widget that joins later shares that read and its polling instead of
 * asking again.
 */
export function useWorkshopFleet(enabled = true, { joining = false } = {}) {
  const { user, verified } = useAuth();
  return useQuery({
    queryKey: ["fleet", "overview", user?.id],
    queryFn: ({ signal }) => getFleetOverview({ signal }),
    enabled: enabled && user !== null && verified === true,
    refetchInterval: 5_000,
    staleTime: 0,
    refetchOnMount: joining ? false : "always",
  });
}

/** Every printer the viewer may see, with its job and loaded filament. */
export function useWorkshopPrinters() {
  const { user, verified } = useAuth();
  return useFleetSummary({ enabled: user !== null && verified === true, refetchInterval: 10_000 });
}

export function useWorkshopModels(view: WorkshopModelsView, enabled = true) {
  const { user, verified } = useAuth();
  const userId = user?.id;
  return useQuery({
    queryKey: ["models", "workshop-recent", userId, view],
    queryFn: ({ signal }) =>
      listLibraryPage(
        { view: "all", sort: MODEL_SORT[view], limit: RECENT_MODEL_LIMIT, direct: false },
        { signal },
      ),
    enabled: enabled && userId !== undefined && verified === true,
    staleTime: 0,
    refetchOnMount: "always",
  });
}

/**
 * What the setup checklist checks off. Only an administrator sets up the
 * workshop, and only while the checklist is still on Home.
 */
export function useWorkshopSetupReads(enabled: boolean) {
  const { user, verified } = useAuth();
  const admin = enabled && verified === true && !!user?.is_superuser;
  return {
    filaments: useQuery({ ...filamentProfilesOptions(), enabled: admin, retry: false }),
    users: useQuery({ ...adminUsersOptions(admin && user ? user.id : null) }),
    printed: useWorkshopModels("printed", admin),
    config: useVaultConfig({ enabled: admin, retry: false }),
  };
}

/**
 * The month's print totals. The server answers them for administrators only,
 * so other accounts never send the read and Home leaves the summary out.
 */
export function useWorkshopPrintSummary() {
  const { user, verified } = useAuth();
  const enabled = verified === true && !!user?.is_superuser;
  const stats = useQuery({ ...printStatisticsOptions(WORKSHOP_RANGE), enabled, staleTime: 30_000 });
  const config = useVaultConfig({ enabled, retry: false });
  const currency = config.isError ? null : (config.data?.currency ?? null);
  return { enabled, stats, currency };
}

/** Whether the viewer may add files somewhere: every administrator, and members with an edit grant. */
export function useWorkshopUploadAccess() {
  const { user, verified } = useAuth();
  const grants = useQuery({
    queryKey: ["collections", "workshop-upload-access", user?.id],
    queryFn: ({ signal }) => searchCollections("", "edit", null, 1, { signal }),
    enabled: user !== null && verified === true && !user.is_superuser,
  });
  const admin = verified === true && !!user?.is_superuser;
  return {
    allowed: admin || (verified === true && !grants.isError && !!grants.data?.items.length),
    settled: admin || !grants.isPending,
  };
}

/**
 * Whether storage takes new files. Asked again while Home is open until the
 * answer is a known `ready`, so a restart clears the notice by itself; after
 * that only entering or refocusing Home asks.
 */
export function useWorkshopStorageWrites(enabled: boolean) {
  const { user } = useAuth();
  return useQuery({
    ...storageWriteStateOptions(user?.id),
    enabled,
    refetchInterval: ({ state }) =>
      state.status === "success" && state.data === "ready" ? false : 15_000,
    staleTime: 0,
    refetchOnMount: "always",
  });
}

export function useWorkshopReads() {
  const { user, verified } = useAuth();
  const userId = user?.id;
  const enabled = userId !== undefined && verified === true;
  const last = useWorkshopCollection(true);
  const inbox = useQuery({
    queryKey: ["inbox", "attention", userId],
    queryFn: ({ signal }) => listInboxAttention({ signal }),
    enabled,
    refetchInterval: 15_000,
    staleTime: 0,
    refetchOnMount: "always",
  });
  return {
    inbox,
    collection: last.query,
    collectionUnavailable: last.unavailable,
    lastCollection: last.collection,
  };
}

/** The account's Home arrangement; the server answers the default until it is customized. */
export function useHomeLayout() {
  const { user, verified } = useAuth();
  return useQuery({
    queryKey: homeLayoutKey(user?.id),
    queryFn: ({ signal }) => getHomeLayout({ signal }),
    enabled: user !== null && verified === true,
    // The default follows the workshop, such as a first printer, so each visit asks again.
    staleTime: 0,
    refetchOnMount: "always",
  });
}

export function homeLayoutKey(userId: number | undefined) {
  return ["home", "layout", userId] as const;
}
