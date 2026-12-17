import { Chip } from "@/components/ui/chip";
import { uiText } from "@/lib/locale";
import type { VersionState } from "./version-format";

/** The one-word state of a Design Version: active, untested or archived. */
export function VersionStateChip({ state }: { state: VersionState }) {
  if (state === null) return null;
  const tone = state === "active" ? "success" : state === "untested" ? "warning" : "neutral";
  return (
    <Chip tone={tone} className="shrink-0">
      {uiText(
        state === "active"
          ? "designVersions.active"
          : state === "untested"
            ? "designVersions.untested"
            : "designVersions.archived",
      )}
    </Chip>
  );
}
