import { discoveryText as t } from "./text";

/** Why a printer's connection test failed, in words its owner can act on. */
export function connectionProblem(code: string): string {
  if (code.endsWith("authentication_failed")) return t("test.refused");
  if (code.endsWith("host_unresolved")) return t("test.unresolved");
  return t("test.failed", { code });
}
