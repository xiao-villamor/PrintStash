import { getErrorMessage } from "@/lib/errors";
import { isMessageKey, uiText } from "@/lib/locale";

/** Why a print failed, in words: printer history carries a stable code or the printer's sentence. */
export function printErrorText(error: string): string {
  const key = `printHistory.error.${error}`;
  if (isMessageKey(key)) return uiText(key);
  if (/^\d+$/.test(error)) return uiText("printHistory.printerError", { code: error });
  return /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(error) ? getErrorMessage(error) : error;
}
