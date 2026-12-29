import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { useUiLocale } from "@/lib/i18n";
import { formatMessage, type Locale, type MessageValues } from "@/lib/locale";
import type english from "./messages/en.json";

export type ObservedMessage = keyof typeof english;
type ObservedMessages = Record<ObservedMessage, string>;
export type ObservedText = (key: ObservedMessage, values?: MessageValues) => string;

const loaders = import.meta.glob<ObservedMessages>("./messages/*.json", { import: "default" });

function loadMessages(locale: Locale): Promise<ObservedMessages> {
  const load = loaders[`./messages/${locale}.json`];
  if (!load) throw new Error(`observed_messages_missing: ${locale}`);
  return load();
}

/**
 * What the printer pages say about a printer's condition. The words arrive with the first
 * view that needs them, so they cost nothing at startup. Null until then.
 */
export function useObservedText(): ObservedText | null {
  const locale = useUiLocale();
  const { data } = useQuery({
    queryKey: ["observed-messages", locale],
    queryFn: () => loadMessages(locale),
    staleTime: Infinity,
  });
  const text = useCallback(
    (key: ObservedMessage, values?: MessageValues) =>
      data ? formatMessage(locale, data[key], values) : "",
    [data, locale],
  );
  return data ? text : null;
}
