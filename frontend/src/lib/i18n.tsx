/* eslint-disable react-refresh/only-export-components */
import type { DndContextProps } from "@dnd-kit/core";
import { createContext, useContext, useEffect, useMemo, useSyncExternalStore } from "react";

import {
  currentLocale,
  localeDefinitions,
  setLocale,
  subscribeLocale,
  translate,
  type Locale,
  type MessageKey,
  type MessageValues,
} from "./locale";

export { getMessageCatalog, SUPPORTED_LOCALES, localeDefinitions } from "./locale";
export type { Locale, MessageKey, MessageCatalog } from "./locale";

type I18nValue = {
  locale: Locale;
  setLocale: (locale: Locale) => void;
  t: (key: MessageKey, values?: MessageValues) => string;
};
const I18nContext = createContext<I18nValue | null>(null);

/** Subscribe surfaces using imperative display helpers, including portals. */
export function useUiLocale(): Locale {
  return useSyncExternalStore(subscribeLocale, currentLocale, () => "en");
}

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const locale = useUiLocale();
  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = localeDefinitions[locale].direction;
  }, [locale]);
  const value = useMemo<I18nValue>(
    () => ({ locale, setLocale, t: (key, values) => translate(locale, key, values) }),
    [locale],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nValue {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n must be used within I18nProvider");
  return value;
}

export function useOptionalI18n(): I18nValue | null {
  return useContext(I18nContext);
}

/** Both collection drag surfaces use a mouse sensor with the same drop semantics. */
export function useCollectionDragAccessibility(): DndContextProps["accessibility"] {
  const locale = useUiLocale();
  return useMemo(
    () => ({
      screenReaderInstructions: { draggable: translate(locale, "drag.pointerInstructions") },
      announcements: {
        onDragStart: () => translate(locale, "drag.started"),
        onDragOver: ({ over }) =>
          translate(locale, over ? "drag.overCollection" : "drag.outsideCollection"),
        onDragEnd: ({ over }) =>
          translate(locale, over ? "drag.droppedOverCollection" : "drag.droppedOutsideCollection"),
        onDragCancel: () => translate(locale, "drag.cancelled"),
      },
    }),
    [locale],
  );
}
