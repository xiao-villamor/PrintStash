export type ExportRefusal = "no_mesh" | "unsupported_format";
export type LeftOutReason = "unreadable" | "too_detailed" | "too_large" | "no_room";

export interface ExportFileRead {
  id: number;
  model_name: string;
  filename: string;
  width_mm: number | null;
  depth_mm: number | null;
}

export interface ExportPartRead {
  id: number;
  name: string;
  quantity: number;
  files: ExportFileRead[];
  reason: ExportRefusal | null;
}

export interface ExportOptionsRead {
  parts: ExportPartRead[];
  unavailable_parts: number;
}

export interface ExportLayoutRequest {
  parts: { part_id: number; file_id: number; quantity: number }[];
  bed_width_mm: number;
  bed_depth_mm: number;
  spacing_mm: number;
}

export interface PlannedLeftOut {
  part_id: number;
  quantity: number;
  reason: Extract<LeftOutReason, "too_large" | "no_room">;
}

export interface ExportPlanRead {
  placed: number;
  left_out: PlannedLeftOut[];
  unmeasured: number[];
}

export interface LeftOutPieces {
  part: string;
  quantity: number;
  reason: LeftOutReason;
}
