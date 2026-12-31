import { uiText, type MessageKey } from "@/lib/locale";

const materialReviewKeys = new Map<string, MessageKey>([
  ["material_source_unavailable", "attempts.materialSourceUnavailable"],
  ["material_source_changed", "attempts.materialSourceChanged"],
  ["material_review", "attempts.materialReview"],
]);

export function materialReviewNotice(missing: readonly string[]) {
  for (const code of missing) {
    const key = materialReviewKeys.get(code);
    if (key !== undefined) return { code, message: uiText(key) };
  }
  return null;
}
