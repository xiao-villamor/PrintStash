import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { LayoutDashboard, MoreHorizontal, Plus } from "lucide-react";

import { ActionMenu } from "@/components/statistics/action-menu";
import { AddPanelsModal } from "@/components/statistics/add-panels-modal";
import { DashboardGrid } from "@/components/statistics/dashboard-grid";
import { ImportDashboard } from "@/components/statistics/import-dashboard";
import { NewDashboardMenu } from "@/components/statistics/new-dashboard-menu";
import { RevealMore } from "@/components/statistics/reveal-more";
import { DASHBOARDS, useDashboardSaves } from "@/components/statistics/use-dashboard-saves";
import { useExportDashboard } from "@/components/statistics/use-export-dashboard";
import { useImportView } from "@/components/statistics/use-import-view";
import { useScopeChoices } from "@/components/statistics/use-scope-choices";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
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
  listDashboards,
  updateDashboard,
  type Dashboard,
  type DashboardPanel,
} from "@/lib/api/dashboards";
import { placePanels } from "@/lib/dashboard-panels";
import { ApiError, parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { overviewWindows } from "@/lib/statistics-overview";

// Matches the server's MAX_DASHBOARD_PANELS: a dashboard can hold the whole
// catalog. It draws a batch at a time as the reader scrolls, so only the
// panels near the view read their figures.
const MAX_PANELS = 60;
const BATCH = 12;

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
    target.delete("view");
    if (id === null) target.delete("dashboard");
    else target.set("dashboard", String(id));
    router.replace(`${pathname}?${target}`, { resetScroll: false });
  }

  const { store, savePanels } = useDashboardSaves();
  const remove = useMutation({
    mutationFn: (id: number) => deleteDashboard(id),
    onSuccess: async () => {
      setDeleting(false);
      select(null);
      await client.invalidateQueries({ queryKey: DASHBOARDS });
    },
  });

  const exporting = useExportDashboard();
  const importing = useImportView();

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

  if (importing.shown)
    return (
      <ImportDashboard
        choices={choices}
        windows={windows}
        currency={currency}
        onClose={importing.close}
        onImported={open}
      />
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
            <div className="flex flex-wrap-reverse justify-center gap-2">
              <Button
                type="button"
                variant="outline"
                autoFocus={importing.visited}
                onClick={importing.open}
              >
                {uiText("dashboards.importTitle")}
              </Button>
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
      <div className="flex items-center gap-2 max-sm:flex-col max-sm:items-stretch sm:border-b">
        <div className="flex min-w-0 flex-1 items-center gap-2 max-sm:border-b">
          <TabBar
            variant="section"
            label={uiText("dashboards.tab")}
            className="-mb-px min-w-0"
            active={String(dashboard.id)}
            tabs={list.map((entry) => ({
              key: String(entry.id),
              label: entry.name,
            }))}
            onChange={(key) => select(Number(key))}
          />
          <NewDashboardMenu
            autoFocus={importing.visited}
            onCreate={() => setNaming("create")}
            onImport={importing.open}
          />
        </div>
        <div className="flex shrink-0 items-center justify-end gap-2">
          <ActionMenu
            label={uiText("dashboards.dashboardActions")}
            trigger={{
              variant: "outline",
              size: "icon-sm",
              className: "size-8 pointer-coarse:size-11",
              content: <MoreHorizontal aria-hidden className="size-4" />,
            }}
            actions={[
              { label: uiText("Rename"), run: () => setNaming("rename") },
              { label: uiText("Export"), run: () => exporting.mutate(dashboard.id) },
              {
                label: uiText("dashboards.deleteDashboard"),
                run: () => setDeleting(true),
                destructive: true,
              },
            ]}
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
