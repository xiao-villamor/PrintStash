import type { useI18n } from "@/lib/i18n";
import { parseApiError } from "@/lib/errors";
import type { MultipartModelCandidate, MultipartPartRead } from "@/types";

/**
 * Keep server details behind the same error translation seam as the rest of
 * the app. Multipart endpoints also have a few domain-specific detail codes;
 * those should get useful, localised copy instead of exposing the code itself.
 */
export function multipartError(
  cause: unknown,
  t: ReturnType<typeof useI18n>["t"],
  fallback: Parameters<ReturnType<typeof useI18n>["t"]>[0],
): string {
  const parsed = parseApiError(cause);
  // Multipart operations need copy from the active catalog. The global
  // userMessage seam intentionally stays locale-neutral, so map the boundary
  // categories here instead of exposing a server detail code or English copy
  // in a Spanish vault.
  if (parsed.code === "network_unreachable") return t("multipart.networkError");
  if (parsed.status === 403 || parsed.code.endsWith("_permission_denied")) {
    return t("multipart.permissionError");
  }
  if (parsed.code === "multipart_model_slug_exists") return t("multipart.nameTaken");
  if (parsed.code === "multipart_part_name_duplicate") return t("multipart.partNameTaken");
  if (parsed.status === 422) return t("multipart.invalidValues");
  if (parsed.status === 404 || parsed.code.endsWith("_not_found")) {
    return t("multipart.notFoundError");
  }
  if (parsed.code === "unknown" || parsed.code === "offline") return t(fallback);
  if (parsed.code.startsWith("multipart_") || parsed.code.startsWith("part_")) {
    return t(fallback);
  }
  if (parsed.code.endsWith("_failed")) return t(fallback);
  // Unknown details must remain operation-specific and localized. Do not fall
  // through to userMessage(), whose generic catalog is deliberately English.
  return t(fallback);
}

/** Indexes of the parts whose name an earlier part already has, as the server compares them. */
export function repeatedPartNames(names: readonly string[]): ReadonlySet<number> {
  const seen = new Set<string>();
  const repeated = new Set<number>();
  names.forEach((name, index) => {
    const key = name.trim().split(/\s+/).join(" ").toLowerCase();
    if (key && seen.has(key)) repeated.add(index);
    seen.add(key);
  });
  return repeated;
}

/** The parts once a Model leaves one of them. A part goes with its last Model. */
export function withoutMember(
  parts: MultipartPartRead[],
  index: number,
  choiceId: number | undefined,
  modelId: number,
): MultipartPartRead[] {
  return parts.flatMap((part, position) => {
    if (position !== index) return [part];
    if (part.models.length === 1) return [];
    const models = part.models.filter((member) =>
      choiceId === undefined ? member.id !== modelId : member.choice_id !== choiceId,
    );
    return [{ ...part, models }];
  });
}

export function modelLabel(model: MultipartModelCandidate, unavailable: string): string {
  return model.available && model.name ? model.name : unavailable;
}

export function detailHref(id: number, returnTo?: string): string {
  if (!returnTo) return `/multipart-models/${id}`;
  const search = new URLSearchParams({ return: returnTo });
  return `/multipart-models/${id}?${search.toString()}`;
}

/** What a part still needs before it can be printed, from the Models it links. */
export type PartReadiness =
  | "validated"
  | "has-gcode"
  | "choose-variant"
  | "no-gcode"
  | "unavailable";

function isPrintable(model: MultipartPartRead["models"][number]): boolean {
  return model.available && model.gcode_revision_count > 0;
}

function isValidated(model: MultipartPartRead["models"][number]): boolean {
  return isPrintable(model) && model.known_good_revision_count > 0;
}

export function partReadiness(part: MultipartPartRead): PartReadiness {
  if (part.models.every((model) => !model.available)) return "unavailable";
  if (!part.models.some(isPrintable)) return "no-gcode";
  if (part.models.length > 1) return "choose-variant";
  return part.models.some(isValidated) ? "validated" : "has-gcode";
}

/** Parts with at least one linked Model that already has a G-code revision. */
export function printablePartCount(parts: MultipartPartRead[]): number {
  return parts.filter((part) => part.models.some(isPrintable)).length;
}

/** Parts with at least one linked Model whose G-code somebody marked Known good. */
export function validatedPartCount(parts: MultipartPartRead[]): number {
  return parts.filter((part) => part.models.some(isValidated)).length;
}

/** Most Models a multipart set can start with. */
export const MULTIPART_INITIAL_LIMIT = 100;
