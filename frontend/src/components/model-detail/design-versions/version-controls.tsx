import { useQueryClient } from "@tanstack/react-query";
import { Files, GitBranch, GitCompareArrows, Loader2, Plus } from "lucide-react";
import { lazy, Suspense } from "react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { designVersionsKey } from "@/features/library/design-versions";
import { uiText } from "@/lib/locale";
import { queryKeys } from "@/lib/query-client";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { DesignVersionPage, DesignVersionRead, FileRead } from "@/types";
import type { DesignVersionView } from "./use-design-version-view";
import { versionName, versionTag } from "./version-format";
import { VersionStateChip } from "./version-state-chip";

const VersionCompare = lazy(() =>
  import("./version-compare").then((m) => ({ default: m.VersionCompare })),
);
const DesignHistory = lazy(() =>
  import("./design-history").then((m) => ({ default: m.DesignHistory })),
);
const ActivateVersionDialog = lazy(() =>
  import("./activate-dialog").then((m) => ({ default: m.ActivateVersionDialog })),
);
const RemoveVersionDialog = lazy(() =>
  import("./remove-version-dialog").then((m) => ({ default: m.RemoveVersionDialog })),
);
const ActivationSuggestion = lazy(() =>
  import("./activation-suggestion").then((m) => ({ default: m.ActivationSuggestion })),
);
const NewVersionDialog = lazy(() =>
  import("./new-version-dialog").then((m) => ({ default: m.NewVersionDialog })),
);

const spinner = <Loader2 className="h-8 w-8 animate-spin text-on-surface-variant" />;

function InactiveVersionNote({
  selected,
  active,
}: {
  selected: DesignVersionRead;
  active: DesignVersionRead | null;
}) {
  if (selected.is_active || !active) return null;
  return (
    <p className="text-xs text-muted-foreground">
      {uiText("designVersions.inspectingInactive", {
        version: versionTag(selected),
        active: versionTag(active),
      })}
    </p>
  );
}

/** The new-version, removal and activation dialogs, each loaded when it opens. */
export function VersionDialogs({ view }: { view: DesignVersionView }) {
  const queryClient = useQueryClient();
  const { selected, active, removalTarget, activationTarget } = view;
  async function created() {
    const previous = new Set(view.versions.map((version) => version.id));
    await queryClient.invalidateQueries({ queryKey: queryKeys.model(view.modelId) });
    const page = queryClient.getQueryData<DesignVersionPage>(designVersionsKey(view.modelId));
    const version = page?.items.find((item) => !previous.has(item.id));
    view.closeNewVersion();
    toast.success(
      uiText("designVersions.created", {
        version: version ? versionTag(version) : "",
        active: active ? versionTag(active) : "",
      }),
    );
    if (version) view.showVersion(version.number, "files");
  }
  return (
    <Suspense fallback={null}>
      {view.newVersionOpen && selected && (
        <NewVersionDialog
          modelId={view.modelId}
          versions={view.versions}
          basedOn={selected}
          active={active}
          onClose={view.closeNewVersion}
          onOpenVersion={(number) => {
            view.closeNewVersion();
            view.showVersion(number);
          }}
          onCreated={created}
        />
      )}
      {removalTarget && (
        <RemoveVersionDialog
          version={removalTarget}
          remove={view.remove}
          onClose={() => view.setRemovalTarget(null)}
          onRemoved={() => {
            view.setRemovalTarget(null);
            view.showVersion(null);
          }}
        />
      )}
      {activationTarget && active && (
        <ActivateVersionDialog
          version={activationTarget}
          active={active}
          activate={view.activate}
          onClose={() => view.setActivationTarget(null)}
          onActivated={() => view.setActivationTarget(null)}
        />
      )}
    </Suspense>
  );
}

/** The version shown beside the Model's name, and a way back to the active one. */
export function VersionSelector({ view }: { view: DesignVersionView }) {
  const { selected, active } = view;
  if (!selected || !view.multiple) return null;
  return (
    <div className="model-detail-version flex shrink-0 items-center gap-3 self-center">
      <select
        aria-label={uiText("designVersions.designVersion")}
        value={selected.id}
        onChange={(event) => {
          const next = view.versions.find((version) => version.id === Number(event.target.value));
          if (next) view.showVersion(next.is_active ? null : next.number);
        }}
        className={cn(inputClasses, "w-auto max-w-72 py-0 text-sm")}
      >
        {view.versions.map((version) => (
          <option key={version.id} value={version.id}>
            {versionName(version)}
            {version.archived_at ? ` (${uiText("designVersions.archived")})` : ""}
          </option>
        ))}
      </select>
      {active && (
        <Button
          type="button"
          variant="link"
          size="sm"
          className="h-auto px-0"
          aria-label={uiText("designVersions.showActive", { version: versionTag(active) })}
          onClick={() => view.showVersion(null)}
        >
          {uiText("designVersions.activeIs", { version: versionTag(active) })}
        </Button>
      )}
    </div>
  );
}

/** Compare and New version, the header's version commands. */
export function VersionActions({ view }: { view: DesignVersionView }) {
  return (
    <>
      {view.multiple && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          aria-pressed={view.comparing}
          onClick={() => (view.comparing ? view.stopComparing() : view.startComparing())}
        >
          <GitCompareArrows className="size-4" aria-hidden />
          {uiText("designVersions.compare")}
        </Button>
      )}
      {view.selected && view.canChange && (
        <Button type="button" variant="outline" size="sm" onClick={view.requestNewVersion}>
          <Plus className="size-4" aria-hidden />
          {uiText("designVersions.newVersion")}
        </Button>
      )}
    </>
  );
}

/** Two versions read side by side, in place of the Model's detail. */
export function VersionComparison({
  view,
  modelName,
  files,
}: {
  view: DesignVersionView;
  modelName: string;
  files: readonly FileRead[];
}) {
  if (!view.compared) return null;
  return (
    <Suspense fallback={<div className="flex min-h-64 items-center justify-center">{spinner}</div>}>
      <VersionCompare
        modelName={modelName}
        versions={view.versions}
        files={files}
        left={view.compared.left}
        right={view.compared.right}
        onChange={view.compare}
        onActivate={view.canChange ? view.setActivationTarget : undefined}
        onViewDetails={(version) => {
          view.stopComparing();
          view.showVersion(version.is_active ? null : version.number, "files");
        }}
        onClose={view.stopComparing}
      />
    </Suspense>
  );
}

/** The overview's suggestion to activate a version, and which version is shown. */
export function VersionNotices({ view }: { view: DesignVersionView }) {
  const { selected, active, suggested } = view;
  return (
    <>
      {suggested && active && (
        <Suspense fallback={null}>
          <ActivationSuggestion
            modelId={view.modelId}
            suggested={suggested}
            active={active}
            onActivate={view.setActivationTarget}
          />
        </Suspense>
      )}
      {selected && view.multiple && <InactiveVersionNote selected={selected} active={active} />}
    </>
  );
}

/** The version whose Revisions are listed, when the Model has several. */
export function VersionHeading({ view }: { view: DesignVersionView }) {
  const { selected } = view;
  if (!selected || !view.multiple) return null;
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">{versionName(selected)}</h2>
        <VersionStateChip state={selected.is_active ? "active" : null} />
      </div>
      <InactiveVersionNote selected={selected} active={view.active} />
    </div>
  );
}

/** Switches the Files section between the history and the shown version's files. */
export function VersionFilesNav({ view }: { view: DesignVersionView }) {
  const { selected } = view;
  if (!selected) return null;
  return (
    <nav
      aria-label={uiText("designVersions.filesSections")}
      className="flex flex-wrap gap-1 border-b border-border pb-2"
    >
      {(["versions", "files"] as const).map((shown) => (
        <Button
          key={shown}
          type="button"
          variant="ghost"
          size="sm"
          aria-current={view.filesView === shown ? "page" : undefined}
          onClick={() => view.setFilesView(shown)}
          className={
            view.filesView === shown
              ? "bg-foreground/12 px-2.5 text-foreground"
              : "px-2.5 text-muted-foreground"
          }
        >
          {shown === "versions" ? (
            <GitBranch className="size-4" aria-hidden />
          ) : (
            <Files className="size-4" aria-hidden />
          )}
          {shown === "versions"
            ? uiText("designVersions.versionsCount", { count: view.versions.length })
            : uiText("designVersions.filesIn", { version: versionTag(selected) })}
        </Button>
      ))}
    </nav>
  );
}

/** The design history, loaded when the Files section shows it. */
export function VersionHistory({
  view,
  selected,
  onViewGcode,
}: {
  view: DesignVersionView;
  selected: DesignVersionRead;
  onViewGcode: () => void;
}) {
  return (
    <Suspense fallback={<div className="flex min-h-40 items-center justify-center">{spinner}</div>}>
      <DesignHistory
        versions={view.versions}
        selected={selected}
        active={view.active}
        onSelect={(version) => view.showVersion(version.is_active ? null : version.number)}
        onActivate={view.canChange ? view.setActivationTarget : undefined}
        onCompare={view.compare}
        onViewGcode={onViewGcode}
        onRemove={view.canChange ? view.setRemovalTarget : undefined}
      />
    </Suspense>
  );
}
