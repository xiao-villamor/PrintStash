import { currentLocale, formatMessage, isMessageKey, uiText } from "@/lib/locale";

export function expenseText(source: string, values?: Record<string, string | number>) {
  return isMessageKey(source)
    ? uiText(source, values)
    : formatMessage(currentLocale(), source, values);
}
