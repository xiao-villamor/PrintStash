import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type DragEvent } from "react";
import { LayoutDashboard, MoreHorizontal, Plus } from "lucide-react";

import { AddPanelsModal } from "@/components/statistics/add-panels-modal";
import { DashboardPanelCard, type ScopeChoices } from "@/components/statistics/dashboard-panel";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import type { StatsPeriod } from "@/lib/api";
import { getMetricReport } from "@/lib/api/analytics";
import { searchCollections } from "@/lib/api/taxonomy";
import { useAuth } from "@/lib/auth-context";
import {
  createDashboard,
  deleteDashboard,
  listDashboards,
  updateDashboard,
  type Dashboard,
  type DashboardPanel,
} from "@/lib/api/dashboards";
import { movePanel, placePanels, removePanel, replacePanel } from "@/lib/dashboard-panels";
import { ApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { usePrinters } from "@/lib/queries";
import { overviewWindows, type OverviewWindows } from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

import "../library-items.css";

const MAX_PANELS = 24;
const DASHBOARDS = ["statistics-dashboards"] as const;
const SPAN = { 1: "", 2: "lg:col-span-2", 3: "lg:col-span-3" } as const;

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

function DashboardMenu({ onRename, onDelete }: { onRename: () => void; onDelete: () => void }) {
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
          className="size-8"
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
      {item("delete", uiText("dashboards.deleteDashboard"), onDelete, true)}
    </DropdownMenu>
  );
}

/** The printers, collections and materials a panel header can narrow to. */
function useScopeChoices(windows: OverviewWindows | null): ScopeChoices {
  const { user } = useAuth();
  const printers = usePrinters();
  const collections = useQuery({
    queryKey: ["dashboard-collections"],
    queryFn: ({ signal }) => searchCollections("", "view", null, 50, { signal }),
    staleTime: 60_000,
  });
  const from = windows?.current.from.toISOString();
  const to = windows?.current.to.toISOString();
  const materials = useQuery({
    queryKey: ["dashboard-materials", from, to],
    queryFn: ({ signal }) => getMetricReport("material_consumption", { from, to }, signal),
    staleTime: 60_000,
  });
  const observed =
    materials.data && "rows" in materials.data
      ? materials.data.rows.flatMap((row) =>
          row.keys.material_type ? [String(row.keys.material_type)] : [],
        )
      : [];
  return {
    printers: (printers.data ?? []).map(({ id, name }) => ({ id, name })),
    collections: (collections.data?.items ?? []).map((item) => ({
      id: item.id,
      name: item.display_path,
    })),
    materials: [...new Set(observed)].sort((left, right) => left.localeCompare(right)),
    admin: user?.is_superuser ?? false,
  };
}

/**
 * The Dashboards section of Statistics: each user's own pages of panels,
 * read for the period chosen above and changed in place.
 */
export function StatisticsDashboards({
  period,
  currency,
}: {
  period: StatsPeriod;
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
  const [editing, setEditing] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const windows = overviewWindows(period, new Date());
  const choices = useScopeChoices(windows);

  const list = dashboards.data ?? [];
  const wanted = Number(params.get("dashboard"));
  const dashboard = list.find((entry) => entry.id === wanted) ?? list[0] ?? null;

  function select(id: number | null) {
    const target = new URLSearchParams(params);
    if (id === null) target.delete("dashboard");
    else target.set("dashboard", String(id));
    setEditing(null);
    router.replace(`${pathname}?${target}`, { resetScroll: false });
  }

  const store = (next: Dashboard) =>
    client.setQueryData<Dashboard[]>(DASHBOARDS, (current) =>
      current?.map((entry) => (entry.id === next.id ? next : entry)),
    );

  const savePanels = useMutation({
    mutationFn: ({ id, panels }: { id: number; panels: DashboardPanel[] }) =>
      updateDashboard(id, { panels }),
    onMutate: ({ id, panels }) => {
      const current = client.getQueryData<Dashboard[]>(DASHBOARDS)?.find((d) => d.id === id);
      if (current) store({ ...current, panels });
    },
    onSuccess: store,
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

  async function create(name: string) {
    const created = await createDashboard(name);
    client.setQueryData<Dashboard[]>(DASHBOARDS, (current) => [...(current ?? []), created]);
    select(created.id);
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
            <Button type="button" onClick={() => setNaming("create")}>
              <Plus aria-hidden className="size-4" />
              {uiText("dashboards.create")}
            </Button>
          }
        />
        {nameDialog}
      </Card>
    );

  const panels = dashboard.panels;
  const room = MAX_PANELS - panels.length;
  const dropOn = (index: number) => (event: DragEvent<HTMLElement>) => {
    event.preventDefault();
    if (dragging) change(movePanel(panels, dragging, index));
    setDragging(null);
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label={uiText("dashboards.dashboard")}
          className={cn(inputClasses, "h-8 w-auto min-w-48 py-0 font-medium")}
          value={dashboard.id}
          onChange={(event) => select(Number(event.target.value))}
        >
          {list.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.name}
            </option>
          ))}
        </select>
        <DashboardMenu onRename={() => setNaming("rename")} onDelete={() => setDeleting(true)} />
        <div className="ml-auto flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => setNaming("create")}>
            {uiText("dashboards.newDashboard")}
          </Button>
          <Button type="button" size="sm" disabled={room <= 0} onClick={() => setAdding(true)}>
            <Plus aria-hidden className="size-4" />
            {uiText("dashboards.addPanels")}
          </Button>
        </div>
      </div>
      {savePanels.isError && (
        <p role="alert" className="text-sm text-destructive">
          {uiText("dashboards.saveFailed")}
        </p>
      )}

      {panels.length ? (
        <>
          <ol aria-label={dashboard.name} className="grid items-start gap-4 lg:grid-cols-3">
            {panels.map((panel, index) => (
              <li
                key={panel.id}
                className={cn("min-w-0", SPAN[panel.width])}
                onDragOver={(event) => {
                  if (dragging) event.preventDefault();
                }}
                onDrop={dropOn(index)}
              >
                <DashboardPanelCard
                  panel={panel}
                  windows={windows}
                  currency={currency}
                  choices={choices}
                  editing={editing === panel.id}
                  first={index === 0}
                  last={index === panels.length - 1}
                  dragging={dragging === panel.id}
                  onEdit={() => setEditing(panel.id)}
                  onDone={() => setEditing(null)}
                  onChange={(next) => change(replacePanel(panels, next))}
                  onMove={(offset) => change(movePanel(panels, panel.id, index + offset))}
                  onRemove={() => {
                    if (editing === panel.id) setEditing(null);
                    change(removePanel(panels, panel.id));
                  }}
                  onDragStart={(event) => {
                    event.dataTransfer.effectAllowed = "move";
                    event.dataTransfer.setData("text/plain", panel.id);
                    setDragging(panel.id);
                  }}
                  onDragEnd={() => setDragging(null)}
                />
              </li>
            ))}
          </ol>
          <p className="text-sm text-muted-foreground">{uiText("dashboards.reorderHint")}</p>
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
        onAdd={(drafts) => change([...panels, ...placePanels(drafts, panels)])}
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
