import { useQueryClient } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { useState } from "react";
import {
  activationSuggestion,
  designVersionsKey,
  requestedRevisionId,
  requestedVersionNumber,
  selectedDesignVersion,
  useActivateDesignVersion,
  useDesignVersions,
  useRemoveDesignVersion,
} from "@/features/library/design-versions";
import { versionFiles } from "@/features/library/version-files";
import { useRouter, useSearchParams } from "@/lib/navigation";
import type { DesignVersionRead, FileRead, ModelRead } from "@/types";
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
  const requestedRevision = model.files.find(
    (file) => file.id === requestedRevisionId(searchParams.get("revision")),
  );
  const selected = selectedDesignVersion(
    versions,
    requestedRevision?.design_version_id ?? model.active_design_version_id,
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
    params.delete("revision");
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
  function showFile(file: FileRead) {
    const version = versions.find((item) => item.id === file.design_version_id);
    const params = new URLSearchParams(searchParams);
    for (const name of ["revision", "version", "artifact"]) params.delete(name);
    if (file.file_type === "gcode") params.set("revision", String(file.id));
    else params.set("artifact", String(file.id));
    if (version) params.set("version", String(version.number));
    router.push(`/models/${model.id}?${params}`, { resetScroll: false, state: location.state });
  }
  function compare(reference: DesignVersionRead, other: DesignVersionRead) {
    setComparing({ left: reference.id, right: other.id });
  }

  return {
    modelId: model.id,
    versions,
    requestedRevisionId: requestedRevision?.id ?? null,
    selected,
    active,
    multiple,
    canChange,
    files: versionFiles(model.files, selected?.id ?? model.active_design_version_id),
    suggested: canChange ? activationSuggestion(versions, model.active_design_version_id) : null,
    filesView: filesView ?? (multiple ? "versions" : "files"),
    setFilesView,
    compared: left && right ? { left, right } : null,
    compare,
    stopComparing: () => setComparing(null),
    showVersion,
    showFile,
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
