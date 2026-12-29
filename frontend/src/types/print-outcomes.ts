export type FailureCategory =
  | "adhesion"
  | "spaghetti"
  | "clog"
  | "layer_shift"
  | "filament_runout"
  | "power_loss"
  | "firmware_error"
  | "user_cancelled"
  | "unknown";

/** Whether a completed print came out well, as the person at the printer said. */
export type PrintVerdict = "good" | "bad";

export type PrintReviewWrite =
  | { verdict: "good" }
  | { verdict: "bad"; failure_category?: FailureCategory };

export interface PrintReviewRead {
  verdict: PrintVerdict;
  failure_category: FailureCategory | null;
  reviewed_at: string;
}

/** How a listed print came out: its camera photo and what a person said about it. */
export interface PrintOutcomeFields {
  finish_photo_id: number | null;
  review: PrintReviewRead | null;
  can_review: boolean;
}
