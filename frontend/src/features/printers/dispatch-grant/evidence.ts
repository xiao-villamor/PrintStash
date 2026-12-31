import { EVIDENCE_LEVELS, type ActionEvidence } from "@/lib/api/dispatch-grant";
import { currentLocale, uiText } from "@/lib/locale";

/** One line while every action has been tried the same way, otherwise one line per level. */
export function describeEvidence(evidence: readonly ActionEvidence[]): string[] {
  const levels = EVIDENCE_LEVELS.map((level) => ({
    level,
    actions: evidence.filter((item) => item.level === level).map((item) => item.action),
  })).filter(({ actions }) => actions.length > 0);
  if (levels.length === 1) return levels.map(({ level }) => uiText(`dispatchGrant.all.${level}`));
  const list = new Intl.ListFormat(currentLocale(), { style: "short", type: "unit" });
  return levels.map(({ level, actions }) =>
    uiText(`dispatchGrant.some.${level}`, {
      actions: list.format(actions.map((action) => uiText(`dispatchGrant.action.${action}`))),
    }),
  );
}
