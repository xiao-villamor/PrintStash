/** Nobody chose a language on a phone that only ever scanned a label, so it uses its own. */
import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LOCALE_STORAGE_KEY } from "@/lib/locale";
import { usePhoneLanguage } from "../use-phone-language";

describe("usePhoneLanguage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it.each([
    { languages: ["es-ES", "en"], chosen: null, locale: "es" },
    { languages: ["pt-BR", "de-AT"], chosen: null, locale: "de" },
    { languages: ["zh-TW"], chosen: null, locale: "zh-CN" },
    { languages: ["pt-BR"], chosen: null, locale: null },
    { languages: ["es-ES"], chosen: "en", locale: "en" },
  ])("a phone in $languages that chose $chosen gets $locale", ({ languages, chosen, locale }) => {
    vi.spyOn(navigator, "languages", "get").mockReturnValue(languages);
    if (chosen) localStorage.setItem(LOCALE_STORAGE_KEY, chosen);

    renderHook(() => usePhoneLanguage());

    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe(locale);
  });
});
