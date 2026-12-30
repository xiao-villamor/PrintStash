import { useEffect } from "react";

import { LOCALE_STORAGE_KEY, setLocale, SUPPORTED_LOCALES, type Locale } from "@/lib/locale";

const base = (language: string) => language.toLowerCase().split("-")[0];

function preferredLocale(languages: readonly string[]): Locale | null {
  for (const language of languages) {
    const locale = SUPPORTED_LOCALES.find((supported) => base(supported) === base(language));
    if (locale) return locale;
  }
  return null;
}

function choseNoLanguage(): boolean {
  try {
    return localStorage.getItem(LOCALE_STORAGE_KEY) === null;
  } catch {
    return true;
  }
}

/** A phone that never opened PrintStash reads the label in its own language. */
export function usePhoneLanguage(): void {
  useEffect(() => {
    const locale = choseNoLanguage() ? preferredLocale(navigator.languages) : null;
    if (locale) setLocale(locale);
  }, []);
}
