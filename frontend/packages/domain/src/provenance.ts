export type ProvenanceOrigin = "confirmed" | "inferred" | "user";
export type InboxCompletion = "complete" | "partial" | null;

export function provenanceOriginKey(origin: ProvenanceOrigin): ProvenanceOrigin {
  return origin;
}

export function formatInboxCompletion(
  completion: InboxCompletion,
): "Complete" | "Partial" | "In progress" {
  if (completion === "complete") return "Complete";
  if (completion === "partial") return "Partial";
  return "In progress";
}
