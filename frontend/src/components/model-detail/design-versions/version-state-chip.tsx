import { Chip } from "@/components/ui/chip";
import { uiText } from "@/lib/locale";
import type { VersionState } from "./version-format";

/** The one-word state of a Design Version: active, latest of its branch, or archived. */
export function VersionStateChip({ state }: { state: VersionState }) {
  if (state === null) return null;
  const tone = state === "active" ? "success" : "neutral";
  return (
    <Chip tone={tone} className="shrink-0">
      {uiText(
        state === "active"
          ? "designVersions.active"
          : state === "latest"
            ? "designVersions.latest"
            : "designVersions.archived",
      )}
    </Chip>
  );
}
