import { skipToken, useQuery } from "@tanstack/react-query";
import { listDerivatives } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { derivativeEvidenceKey, UNSETTLED } from "@/lib/queries/derivative-evidence";
import type { DerivativeRead, FileRead } from "@/types";

type MeasurementStatus = "pending" | "unavailable";

function meshDimensions(file: FileRead | null) {
  const metadata = file?.metadata;
  return metadata?.bbox_x_mm != null && metadata.bbox_y_mm != null && metadata.bbox_z_mm != null
    ? [metadata.bbox_x_mm, metadata.bbox_y_mm, metadata.bbox_z_mm]
    : null;
}

function measurementStatus(
  file: FileRead | null,
  evidence: { data?: DerivativeRead[]; isError: boolean },
): MeasurementStatus {
  if (file === null || evidence.isError) return "unavailable";
  if (meshDimensions(file) !== null && file.metadata?.triangle_count != null) return "unavailable";
  if (evidence.data === undefined) return "pending";
  const state = evidence.data.find((row) => row.kind === "metadata")?.state;
  return state !== undefined && UNSETTLED.has(state) ? "pending" : "unavailable";
}

export function useMetadataEvidence(file: FileRead | null, enabled = file !== null) {
  const query = useQuery({
    queryKey: derivativeEvidenceKey(file?.id ?? null, "metadata"),
    queryFn: file === null ? skipToken : () => listDerivatives(file.id),
    enabled,
    retry: false,
    refetchInterval: ({ state }) => {
      const current = state.data?.find((row) => row.kind === "metadata")?.state;
      return current !== undefined && UNSETTLED.has(current) ? 3000 : false;
    },
  });
  return { query, measurement: measurementStatus(file, query) };
}

export function useMeshGeometryMeasurement(file: FileRead | null): MeasurementStatus {
  const measured = meshDimensions(file) !== null && file?.metadata?.triangle_count != null;
  return useMetadataEvidence(file, file !== null && !measured).measurement;
}

export function meshGeometryFacts(file: FileRead | null, status: MeasurementStatus) {
  const metadata = file?.metadata;
  const dimensions = meshDimensions(file);
  const missing = uiText(status === "pending" ? "Measuring geometry…" : "Measurement unavailable");
  const facts: [string, string][] = [
    [
      uiText("Dimensions"),
      dimensions === null
        ? missing
        : uiText("{value1} mm", {
            value1: dimensions.map((value) => formatNumber(value)).join(" × "),
          }),
    ],
    [
      uiText("Volume"),
      metadata?.volume_mm3 != null
        ? uiText("{value} cm³", {
            value: formatNumber(metadata.volume_mm3 / 1000, { maximumFractionDigits: 2 }),
          })
        : missing,
    ],
    [
      uiText("Triangles"),
      metadata?.triangle_count != null ? formatNumber(metadata.triangle_count) : missing,
    ],
  ];
  const empty =
    dimensions === null && metadata?.volume_mm3 == null && metadata?.triangle_count == null;
  return { facts, emptyMessage: empty ? missing : null };
}
