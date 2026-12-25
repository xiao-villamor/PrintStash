import { useQueryClient } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { useState } from "react";
import {
  activationSuggestion,
  comparisonFor,
  designVersionsKey,
  requestedVersionNumber,
  selectedDesignVersion,
  useActivateDesignVersion,
  useDesignVersions,
  useRemoveDesignVersion,
} from "@/features/library/design-versions";
import { versionFiles } from "@/features/library/version-files";
import { useRouter, useSearchParams } from "@/lib/navigation";
import type { DesignVersionRead, ModelRead } from "@/types";
import type { TabKey } from "../presentation";

const NO_VERSIONS: DesignVersionRead[] = [];

export type DesignVersionView = ReturnType<typeof useDesignVersionView>;

/**
 * Which Design Version the Model page shows, compares or is changing. Until
 * the history arrives the active version stands in, so the page never shows,
 * previews or prints another version's files.
 */
export function useDesignVersionView(
  model: ModelRead,
  canChange: boolean,
  rememberTab: (tab: TabKey) => void,
  onAuthRequired: () => void,
) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const location = useLocation();
  const queryClient = useQueryClient();
  const query = useDesignVersions(model.id, model.design_version_count > 0);
  const versions = query.data?.items ?? NO_VERSIONS;
  const selected = selectedDesignVersion(
    versions,
    model.active_design_version_id,
    requestedVersionNumber(searchParams.get("version")),
  );
  const active = versions.find((version) => version.id === model.active_design_version_id) ?? null;
  const multiple = versions.length > 1;
  const activate = useActivateDesignVersion(model.id);
  const remove = useRemoveDesignVersion(model.id);
  const [newVersionOpen, setNewVersionOpen] = useState(false);
  const [activationTarget, setActivationTarget] = useState<DesignVersionRead | null>(null);
  const [removalTarget, setRemovalTarget] = useState<DesignVersionRead | null>(null);
  const [comparing, setComparing] = useState<{ left: number; right: number } | null>(null);
  const [filesView, setFilesView] = useState<"versions" | "files" | null>(null);
  const left = comparing && versions.find((version) => version.id === comparing.left);
  const right = comparing && versions.find((version) => version.id === comparing.right);

  function showVersion(number: number | null, tab?: TabKey) {
    const params = new URLSearchParams(searchParams);
    if (number === null) params.delete("version");
    else params.set("version", String(number));
    if (tab) {
      rememberTab(tab);
      params.set("tab", tab);
    }
    router.replace(`/models/${model.id}?${params}`, {
      resetScroll: false,
      state: location.state,
    });
  }
  function compare(reference: DesignVersionRead, other: DesignVersionRead) {
    setComparing({ left: reference.id, right: other.id });
  }

  return {
    modelId: model.id,
    versions,
    selected,
    active,
    multiple,
    canChange,
    files: versionFiles(model.files, selected?.id ?? model.active_design_version_id),
    suggested: canChange ? activationSuggestion(versions, model.active_design_version_id) : null,
    filesView: filesView ?? (multiple ? "versions" : "files"),
    setFilesView,
    comparing: comparing !== null,
    compared: left && right ? { left, right } : null,
    compare,
    stopComparing: () => setComparing(null),
    startComparing() {
      const pair = selected && comparisonFor(selected, active, versions);
      if (pair) compare(pair.reference, pair.compare);
    },
    showVersion,
    activate,
    remove,
    newVersionOpen,
    closeNewVersion: () => setNewVersionOpen(false),
    requestNewVersion() {
      if (canChange) setNewVersionOpen(true);
      else onAuthRequired();
    },
    activationTarget,
    setActivationTarget,
    removalTarget,
    setRemovalTarget,
    refresh: () => void queryClient.invalidateQueries({ queryKey: designVersionsKey(model.id) }),
  };
}
