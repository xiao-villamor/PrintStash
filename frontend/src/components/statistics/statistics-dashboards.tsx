import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { LayoutDashboard, MoreHorizontal, Plus } from "lucide-react";

import { AddPanelsModal } from "@/components/statistics/add-panels-modal";
import { DashboardGrid } from "@/components/statistics/dashboard-grid";
import { ImportDashboard } from "@/components/statistics/import-dashboard";
import { RevealMore } from "@/components/statistics/reveal-more";
import { useScopeChoices } from "@/components/statistics/use-scope-choices";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { TabBar } from "@/components/ui/tabs";
import type { StatsRange } from "@/lib/stats-range";
import {
  createDashboard,
  deleteDashboard,
  exportDashboard,
  listDashboards,
  updateDashboard,
  type Dashboard,
  type DashboardPanel,
} from "@/lib/api/dashboards";
import { placePanels } from "@/lib/dashboard-panels";
import { ApiError, parseApiError, userMessage } from "@/lib/errors";
import { saveJsonFile } from "@/lib/json-file";
import { uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { overviewWindows } from "@/lib/statistics-overview";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";

import "../library-items.css";

// Matches the server's MAX_DASHBOARD_PANELS: a dashboard can hold the whole
// catalog. It draws a batch at a time as the reader scrolls, so only the
// panels near the view read their figures.
const MAX_PANELS = 60;
const BATCH = 12;
const DASHBOARDS = ["statistics-dashboards"] as const;
const SAVE_PANELS = ["save-dashboard-panels"] as const;

function nameError(error: Error) {
  return error instanceof ApiError && error.status === 409
    ? uiText("dashboards.nameTaken")
    : userMessage(error);
}

/** Name a new dashboard, or rename one. */
function NameDialog({
  title,
  initial,
  submitLabel,
  onClose,
  onSubmit,
}: {
  title: string;
  initial: string;
  submitLabel: string;
  onClose: () => void;
  onSubmit: (name: string) => Promise<void>;
}) {
  const [name, setName] = useState(initial);
  const save = useMutation({ mutationFn: () => onSubmit(name.trim()), onSuccess: onClose });
  return (
    <Modal open onClose={onClose} title={title} className="max-w-md">
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (name.trim()) save.mutate();
        }}
      >
        <label className="block space-y-1 text-sm">
          {uiText("dashboards.name")}
          <Input
            value={name}
            onChange={(event) => setName(event.target.value)}
            required
            maxLength={80}
            autoFocus
          />
        </label>
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">
            {nameError(save.error)}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" loading={save.isPending} disabled={!name.trim()}>
            {submitLabel}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

function DashboardMenu({
  onRename,
  onExport,
  onDelete,
}: {
  onRename: () => void;
  onExport: () => void;
  onDelete: () => void;
}) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const label = uiText("dashboards.dashboardActions");
  const item = (key: string, text: string, run: () => void, destructive = false) => (
    <button
      key={key}
      type="button"
      role="menuitem"
      className={cn("library-card-menu-item", destructive && "text-destructive")}
      onClick={() => {
        setOpen(false);
        run();
      }}
    >
      {text}
    </button>
  );
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      portal
      returnFocusRef={opener}
      aria-label={label}
      contentClassName="flex w-48 flex-col border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <Button
          ref={opener}
          data-menu-trigger
          type="button"
          variant="outline"
          size="icon-sm"
          className="size-8 pointer-coarse:size-11"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={label}
          onClick={() => setOpen((shown) => !shown)}
        >
          <MoreHorizontal aria-hidden className="size-4" />
        </Button>
      }
    >
      {item("rename", uiText("Rename"), onRename)}
      {item("export", uiText("Export"), onExport)}
      {item("delete", uiText("dashboards.deleteDashboard"), onDelete, true)}
    </DropdownMenu>
  );
}

/**
 * The Dashboards section of Statistics: each user's own pages of panels,
 * read for the period chosen above and changed in place.
 */
export function StatisticsDashboards({
  range,
  currency,
}: {
  range: StatsRange;
  currency: string | null;
}) {
  const client = useQueryClient();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const dashboards = useQuery({
    queryKey: DASHBOARDS,
    queryFn: ({ signal }) => listDashboards({ signal }),
  });
  const [naming, setNaming] = useState<"create" | "rename" | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [adding, setAdding] = useState(false);
  // How many panels the open dashboard draws; another dashboard starts over.
  const [reveal, setReveal] = useState<{ id: number | null; count: number }>({
    id: null,
    count: BATCH,
  });
  const windows = overviewWindows(range, new Date());
  const choices = useScopeChoices(windows);

  const list = dashboards.data ?? [];
  const wanted = Number(params.get("dashboard"));
  const dashboard = list.find((entry) => entry.id === wanted) ?? list[0] ?? null;

  function select(id: number | null) {
    const target = new URLSearchParams(params);
    if (id === null) target.delete("dashboard");
    else target.set("dashboard", String(id));
    router.replace(`${pathname}?${target}`, { resetScroll: false });
  }

  const store = (next: Dashboard) =>
    client.setQueryData<Dashboard[]>(DASHBOARDS, (current) =>
      current?.map((entry) => (entry.id === next.id ? next : entry)),
    );

  const stored = (id: number) =>
    client.getQueryData<Dashboard[]>(DASHBOARDS)?.find((entry) => entry.id === id);

  const savePanels = useMutation({
    mutationKey: SAVE_PANELS,
    scope: { id: SAVE_PANELS[0] },
    mutationFn: ({ id, panels }: { id: number; panels: DashboardPanel[] }) => {
      const base = stored(id);
      if (!base) throw new Error("The dashboard is no longer listed");
      return updateDashboard(id, { panels, expected_updated_at: base.updated_at });
    },
    onMutate: ({ id, panels }) => {
      const current = stored(id);
      if (current) store({ ...current, panels });
    },
    onSuccess: (next) => {
      const waiting = client.isMutating({ mutationKey: SAVE_PANELS }) > 1;
      store(waiting ? { ...next, panels: stored(next.id)?.panels ?? next.panels } : next);
    },
    onError: () => void client.invalidateQueries({ queryKey: DASHBOARDS }),
  });
  const remove = useMutation({
    mutationFn: (id: number) => deleteDashboard(id),
    onSuccess: async () => {
      setDeleting(false);
      select(null);
      await client.invalidateQueries({ queryKey: DASHBOARDS });
    },
  });

  const exporting = useMutation({
    mutationFn: (id: number) => exportDashboard(id),
    onSuccess: (file) => saveJsonFile(file, file.name),
    onError: (error) => toast.error(error),
  });

  function open(created: Dashboard) {
    client.setQueryData<Dashboard[]>(DASHBOARDS, (current) => [...(current ?? []), created]);
    select(created.id);
  }

  async function create(name: string) {
    open(await createDashboard(name));
    setAdding(true);
  }

  async function rename(name: string) {
    if (!dashboard) return;
    store(await updateDashboard(dashboard.id, { name }));
  }

  function change(panels: DashboardPanel[]) {
    if (dashboard) savePanels.mutate({ id: dashboard.id, panels });
  }

  if (dashboards.isPending)
    return (
      <div className="grid gap-4 lg:grid-cols-3">
        <Skeleton className="h-64 lg:col-span-2" />
        <Skeleton className="h-64" />
      </div>
    );
  if (dashboards.isError)
    return (
      <Card>
        <ErrorState
          layout="block"
          message={uiText("dashboards.loadFailed")}
          retryLabel={uiText("Retry")}
          onRetry={() => void dashboards.refetch()}
        />
      </Card>
    );

  const nameDialog = naming !== null && (
    <NameDialog
      key={naming}
      title={uiText(naming === "rename" ? "dashboards.renameTitle" : "dashboards.newDashboard")}
      initial={naming === "rename" && dashboard ? dashboard.name : ""}
      submitLabel={uiText(naming === "rename" ? "Rename" : "dashboards.create")}
      onClose={() => setNaming(null)}
      onSubmit={naming === "rename" ? rename : create}
    />
  );

  if (!dashboard)
    return (
      <Card className="animate-panel-in">
        <EmptyState
          icon={LayoutDashboard}
          title={uiText("dashboards.noneTitle")}
          description={uiText("dashboards.noneDescription")}
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <ImportDashboard variant="outline" choices={choices} onImported={open} />
              <Button type="button" onClick={() => setNaming("create")}>
                <Plus aria-hidden className="size-4" />
                {uiText("dashboards.create")}
              </Button>
            </div>
          }
        />
        {nameDialog}
      </Card>
    );

  const panels = dashboard.panels;
  const room = MAX_PANELS - panels.length;
  const drawn = Math.min(panels.length, reveal.id === dashboard.id ? reveal.count : BATCH);
  const showMore = (count: number) => setReveal({ id: dashboard.id, count });

  return (
    <div className="flex flex-col gap-4">
      {/* Dashboards switch the region below the Statistics tabs: a section
          switcher on its own rule, with the dashboard actions on that rule. */}
      <div className="flex flex-wrap items-center gap-x-2 border-b">
        <TabBar
          variant="section"
          label={uiText("dashboards.tab")}
          className="-mb-px min-w-0"
          active={String(dashboard.id)}
          tabs={list.map((entry) => ({
            key: String(entry.id),
            label: (
              <>
                {entry.name}{" "}
                <span className="font-mono text-xs tabular-nums text-muted-foreground">
                  {entry.panels.length}
                </span>
              </>
            ),
          }))}
          onChange={(key) => select(Number(key))}
        />
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-muted-foreground pointer-coarse:h-11"
          onClick={() => setNaming("create")}
        >
          <Plus aria-hidden className="size-4" />
          {uiText("dashboards.newDashboard")}
        </Button>
        <ImportDashboard choices={choices} onImported={open} />
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <DashboardMenu
            onRename={() => setNaming("rename")}
            onExport={() => exporting.mutate(dashboard.id)}
            onDelete={() => setDeleting(true)}
          />
          <Button
            type="button"
            size="sm"
            className="pointer-coarse:h-11"
            disabled={room <= 0}
            onClick={() => setAdding(true)}
          >
            <Plus aria-hidden className="size-4" />
            {uiText("dashboards.addPanels")}
          </Button>
        </div>
      </div>
      {savePanels.isError && (
        <p role="alert" className="text-sm text-destructive">
          {uiText(
            parseApiError(savePanels.error).code === "dashboard_changed"
              ? "dashboards.changedElsewhere"
              : "dashboards.saveFailed",
          )}
        </p>
      )}

      {panels.length ? (
        <>
          <DashboardGrid
            key={dashboard.id}
            label={dashboard.name}
            panels={panels}
            shown={drawn}
            windows={windows}
            currency={currency}
            choices={choices}
            onChange={change}
          />
          {drawn < panels.length && (
            <RevealMore shown={drawn} onReach={() => showMore(drawn + BATCH)} />
          )}
        </>
      ) : (
        <Card className="animate-panel-in">
          <EmptyState
            icon={LayoutDashboard}
            title={uiText("dashboards.emptyTitle")}
            description={uiText("dashboards.emptyDescription")}
            action={
              <Button type="button" onClick={() => setAdding(true)}>
                <Plus aria-hidden className="size-4" />
                {uiText("dashboards.addPanels")}
              </Button>
            }
          />
        </Card>
      )}

      <AddPanelsModal
        open={adding}
        room={room}
        admin={choices.admin}
        windows={windows}
        currency={currency}
        onClose={() => setAdding(false)}
        onAdd={(drafts) => {
          const next = [...panels, ...placePanels(drafts, panels)];
          change(next);
          // New panels join the end: draw through them so they show.
          showMore(next.length);
        }}
      />
      {nameDialog}
      <ConfirmModal
        open={deleting}
        onClose={() => setDeleting(false)}
        onConfirm={() => remove.mutate(dashboard.id)}
        busy={remove.isPending}
        variant="destructive"
        title={uiText("dashboards.deleteTitle", { name: dashboard.name })}
        description={uiText("dashboards.deleteDescription")}
        confirmLabel={uiText("dashboards.deleteDashboard")}
      >
        {remove.isError && (
          <p role="alert" className="text-sm text-destructive">
            {userMessage(remove.error)}
          </p>
        )}
      </ConfirmModal>
    </div>
  );
}
