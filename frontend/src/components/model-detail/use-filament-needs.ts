import { useQuery } from "@tanstack/react-query";
import type { FilamentNeedsRead } from "@/components/filament-needs";
import { fleetCompatibilityOptions } from "@/features/printers/materials";
import type { checkFleetCompatibility } from "@/lib/api/fleet";
import type { PlateFilament } from "@/lib/api/plates";

/**
 * The filaments the selected G-code declares.
 *
 * A sliced 3MF lists them with each plate, weights included. Any other G-code
 * keeps them with the revision, where only a single filament can own the
 * file's total weight.
 */
export function useFilamentNeeds({
  fileId,
  printerId,
  plate,
  fileWeightG,
  read,
}: {
  fileId: number | null;
  /** The printer to compare with. Without one there is nothing to read. */
  printerId: number | null;
  /** The chosen plate's filaments, or `null` for a file without plates. */
  plate: readonly PlateFilament[] | null;
  fileWeightG: number | null;
  read: typeof checkFleetCompatibility;
}): FilamentNeedsRead {
  const file = useQuery({
    ...fleetCompatibilityOptions(fileId, printerId, null, read),
    enabled: plate === null,
  });
  if (plate !== null) {
    return {
      status: "ready",
      scope: "plate",
      needs: plate.map((filament) => ({
        toolIndex: filament.tool_index,
        materialType: filament.material_type,
        colorHex: filament.color_hex,
        weightG: filament.used_g,
      })),
    };
  }
  if (file.data) {
    const { requirements } = file.data;
    return {
      status: "ready",
      scope: "file",
      needs: requirements.map((requirement) => ({
        toolIndex: requirement.tool_index,
        materialType: requirement.material_type,
        colorHex: requirement.color_hex,
        weightG: requirements.length === 1 ? fileWeightG : null,
      })),
    };
  }
  if (file.isError) {
    return {
      status: "failed",
      error: file.error,
      retry: () => void file.refetch(),
      retrying: file.isFetching,
    };
  }
  return { status: "loading" };
}
