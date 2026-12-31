import { useRef, useState } from "react";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { DesignVersionPage, DesignVersionRead } from "@/types";
import { versionTag } from "./version-format";

/**
 * Activation is the only way the version printed by default changes. A version
 * without G-code can be activated, but the operator is told that quick print
 * stops until it has a Revision: no other version's G-code stands in.
 */
export function ActivateVersionDialog({
  version,
  active,
  activate,
  onClose,
  onActivated,
}: {
  version: DesignVersionRead;
  active: DesignVersionRead;
  activate: (versionId: number, expectedActiveVersionId: number) => Promise<DesignVersionPage>;
  onClose: () => void;
  onActivated: (version: DesignVersionRead) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const tag = versionTag(version);
  async function confirm() {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await activate(version.id, active.id);
      toast.success(uiText("designVersions.activated", { version: tag }));
      onActivated(version);
    } catch (cause) {
      const code = parseApiError(cause).code;
      setError(
        code === "design_version_active_changed"
          ? uiText("designVersions.activeChanged")
          : code === "design_version_archived"
            ? uiText("designVersions.archivedRefused")
            : uiText("designVersions.activateFailed"),
      );
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return (
    <ConfirmModal
      open
      variant="default"
      busy={busy}
      onClose={() => {
        if (!busy) onClose();
      }}
      onConfirm={() => void confirm()}
      title={uiText("designVersions.activateTitle", { version: tag })}
      description={uiText("designVersions.activateDescription", {
        version: tag,
        previous: versionTag(active),
      })}
      confirmLabel={uiText("designVersions.activate", { version: tag })}
    >
      {version.gcode_count === 0 && (
        <p role="note" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
          {uiText("designVersions.activateWithoutGcode", { version: tag })}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </ConfirmModal>
  );
}
