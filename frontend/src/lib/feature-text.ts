import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { useUiLocale } from "@/lib/i18n";
import { formatMessage, type Locale, type MessageValues } from "@/lib/locale";

export type FeatureText<Key extends string> = (key: Key, values?: MessageValues) => string;

type Loaders<Key extends string> = Record<string, () => Promise<Record<Key, string>>>;

function loadMessages<Key extends string>(name: string, loaders: Loaders<Key>, locale: Locale) {
  const load = loaders[`./messages/${locale}.json`];
  if (!load) throw new Error(`${name}_messages_missing: ${locale}`);
  return load();
}

/**
 * The words of one feature, from the catalog in its own `messages` folder. They arrive
 * with the first view that needs them, so they cost nothing at startup. Null until then.
 */
export function useFeatureText<Key extends string>(
  name: string,
  loaders: Loaders<Key>,
): FeatureText<Key> | null {
  const locale = useUiLocale();
  const { data } = useQuery({
    queryKey: ["feature-messages", name, locale],
    queryFn: () => loadMessages(name, loaders, locale),
    staleTime: Infinity,
  });
  const text = useCallback(
    (key: Key, values?: MessageValues) => (data ? formatMessage(locale, data[key], values) : ""),
    [data, locale],
  );
  return data ? text : null;
}
