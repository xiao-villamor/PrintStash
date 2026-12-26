/**
 * Catalog interpolation handles CLDR plurals without interpreting user values,
 * and a locale's messages are fetched only when that locale is shown.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  SUPPORTED_LOCALES,
  formatMessage,
  getLocale,
  knownUiText,
  parseLocale,
  setLocale,
  translate,
  uiText,
} from "../locale";

afterEach(() => {
  vi.restoreAllMocks();
  setLocale("en");
});

describe("formatMessage", () => {
  it.each([
    { locale: "en", count: 1, expected: "one" },
    { locale: "es", count: 2, expected: "other" },
    { locale: "ar", count: 0, expected: "zero" },
    { locale: "ar", count: 1, expected: "one" },
    { locale: "ar", count: 2, expected: "two" },
    { locale: "ar", count: 3, expected: "few" },
    { locale: "ar", count: 11, expected: "many" },
    { locale: "ar", count: 100, expected: "other" },
  ])("selects $locale plural for $count", ({ locale, count, expected }) => {
    const result = formatMessage(
      locale,
      { zero: "zero", one: "one", two: "two", few: "few", many: "many", other: "other" },
      { count },
    );

    expect(result).toBe(expected);
  });

  it("uses the other form when a category has no explicit translation", () => {
    expect(formatMessage("ar", { other: "{count} pieces" }, { count: 3 })).toBe("3 pieces");
  });

  it("preserves parameter text containing placeholders", () => {
    const name = "Files {count} $& <b>";

    const result = formatMessage("es", "{name}: {count}", { name, count: 2 });

    expect(result).toBe("Files {count} $& <b>: 2");
  });
});

describe("uiText", () => {
  it("uses the selected catalog for a plural message", () => {
    setLocale("es");

    expect(uiText("counts.files", { count: 1 })).toBe("1 archivo");
    expect(uiText("counts.files", { count: 2 })).toBe("2 archivos");
  });
});

describe("added catalogs", () => {
  it.each([
    { locale: "de" as const, count: 1, expected: "1 Datei" },
    { locale: "de" as const, count: 2, expected: "2 Dateien" },
    { locale: "zh-CN" as const, count: 1, expected: "1 个文件" },
    { locale: "zh-CN" as const, count: 2, expected: "2 个文件" },
    { locale: "fr" as const, count: 1, expected: "1 fichier" },
    { locale: "fr" as const, count: 2, expected: "2 fichiers" },
    { locale: "ja" as const, count: 1, expected: "ファイル 1 件" },
    { locale: "ja" as const, count: 2, expected: "ファイル 2 件" },
  ])("counts $count files in $locale", ({ locale, count, expected }) => {
    expect(translate(locale, "counts.files", { count })).toBe(expected);
  });

  it.each([
    ["es", "Home all", "Llevar todos los ejes al origen"],
    ["de", "emergency_stop", "Not-Aus"],
    ["fr", "Jog toolhead", "Déplacer la tête d’impression"],
    ["ja", "Home all", "全軸を原点に戻す"],
    ["zh-CN", "Home all", "所有轴回零"],
  ] as const)("names the printer operation in %s", (locale, key, expected) => {
    expect(translate(locale, key)).toBe(expected);
  });

  it.each([
    ["en", "1 planned piece", "2 planned pieces"],
    ["es", "1 pieza prevista", "2 piezas previstas"],
    ["de", "1 Teil geplant", "2 Teile geplant"],
    ["fr", "1 pièce prévue", "2 pièces prévues"],
    ["ja", "計画済み部品1個", "計画済み部品2個"],
    ["zh-CN", "计划打印 1 件", "计划打印 2 件"],
  ] as const)("counts planned pieces in %s", (locale, one, two) => {
    expect(translate(locale, "build.planned", { count: "1" })).toBe(one);
    expect(translate(locale, "build.planned", { count: "2" })).toBe(two);
  });

  it("distinguishes a G-code Revision from a Design Version in Simplified Chinese", () => {
    expect(translate("zh-CN", "G-code Revision")).toBe("G-code 修订版");
    expect(translate("zh-CN", "designVersions.designVersion")).toBe("设计版本");
  });

  it("confirms a single extra piece in a build", () => {
    expect(translate("en", "build.excess", { count: 1 })).toBe(
      "I confirm 1 extra piece beyond the unreserved requirement.",
    );
  });

  it.each(["es", "de", "fr", "ja", "zh-CN"] as const)(
    "uses the same verified status on cards and revisions in %s",
    (locale) => {
      expect(translate(locale, "revision.ready")).toBe(translate(locale, "Known good"));
    },
  );

  it("explains the scope of missing-file approval in Japanese", () => {
    const message = translate(
      "ja",
      'Only approve this if the files were deleted from "{value1}" on purpose. Models left without files move to the trash; nothing in the folder is touched. A full scan applies exactly these removals and stops again if more files are missing by then.',
      { value1: "studio" },
    );
    expect(message).toContain("フォルダー内のファイルは変更されません");
    expect(message).toContain("承認した項目だけをカタログから削除");
  });

  it("names Settings in the Spanish empty scan instructions", () => {
    expect(translate("es", "setup.scanEmpty")).toContain(translate("es", "nav.settings"));
  });

  it("names the dismissal action in the Chinese collection warning", () => {
    expect(
      translate(
        "zh-CN",
        "A Pending Import still targets this collection. Finish, retarget or dismiss it first.",
      ),
    ).toContain(translate("zh-CN", "inbox.dismissConfirm"));
  });

  it("uses the Spanish Vault name in the backup warning", () => {
    expect(translate("es", "This Vault has never been backed up")).toContain(
      translate("es", "Vault").toLowerCase(),
    );
  });

  it.each(SUPPORTED_LOCALES)("names the available no-spool option in %s", (locale) => {
    expect(translate(locale, "spoolman.selection.required")).toContain(
      translate(locale, "No spool"),
    );
  });

  it.each(["fr", "ja"] as const)("preserves the Authorization header name in %s", (locale) => {
    expect(translate(locale, "Authorization")).toBe("Authorization");
  });

  it("places the saved-view name before the Japanese copy suffix", () => {
    expect(translate("ja", "{value1} copy", { value1: "PETG" })).toBe("PETGのコピー");
    expect(translate("ja", "{value1} copy {value2}", { value1: "PETG", value2: 2 })).toBe(
      "PETGのコピー 2",
    );
  });

  it("uses the supplied Japanese comparison multiplier once", () => {
    expect(
      translate("ja", "insights.headlineTimes", { reference: "他のプリンター", times: "2.5×" }),
    ).toBe("失敗頻度は他のプリンターの2.5×");
  });

  it("shows a single spool balance in French", () => {
    expect(translate("fr", " ({value1} left)", { value1: "125 g" })).toBe(" (reste : 125 g)");
  });
});

describe("parseLocale", () => {
  it("rejects unsupported stored values", () => {
    expect(parseLocale("not-a-locale")).toBeNull();
  });
});

describe("getLocale", () => {
  it("defaults an unsupported stored value to English", () => {
    localStorage.setItem("printstash.locale", "not-a-locale");

    expect(getLocale()).toBe("en");
  });

  it("defaults to English when locale persistence cannot be read", () => {
    vi.spyOn(window.localStorage, "getItem").mockImplementation(() => {
      throw new Error("storage blocked");
    });

    expect(getLocale()).toBe("en");
  });
});

describe("knownUiText", () => {
  it("retains an unrecognized external label verbatim", () => {
    expect(knownUiText("Custom provider label", "es")).toBe("Custom provider label");
  });
});

/** A fresh module graph: nothing loaded, as in a tab that has not rendered yet. */
describe("catalog loading", () => {
  type LocaleModule = typeof import("../locale");
  let locale: LocaleModule;
  let catalogOf: LocaleModule["getMessageCatalog"];
  const loads: string[] = [];

  async function fresh(failing: readonly string[] = []): Promise<void> {
    vi.resetModules();
    loads.length = 0;
    const loaded = await import("../locale");
    const registry = await import("@/locales/registry");
    loaded.setLocaleCatalogLoader((requested) => {
      loads.push(requested);
      return failing.includes(requested)
        ? Promise.reject(new Error("offline"))
        : registry.loadLocaleCatalog(requested);
    });
    locale = loaded;
    catalogOf = loaded.getMessageCatalog;
  }

  afterEach(() => {
    localStorage.clear();
  });

  it("refuses the messages of a locale that was never loaded", async () => {
    await fresh();

    expect(() => catalogOf("es")).toThrow("locale_catalog_not_loaded: es");
  });

  it("starts with only the requested locale's catalog", async () => {
    await fresh();
    localStorage.setItem("printstash.locale", "es");

    await locale.activateLocale();

    expect(loads).toEqual(["es"]);
  });

  it("starts in English when nothing was chosen", async () => {
    await fresh();

    expect(await locale.activateLocale()).toBe("en");
  });

  it("starts in English when the requested catalog cannot be fetched", async () => {
    await fresh(["es"]);
    localStorage.setItem("printstash.locale", "es");

    expect(await locale.activateLocale()).toBe("en");
  });

  it("keeps the requested locale stored when it could not be fetched", async () => {
    await fresh(["es"]);
    localStorage.setItem("printstash.locale", "es");

    await locale.activateLocale();

    expect(localStorage.getItem("printstash.locale")).toBe("es");
  });

  it("fails to start when even English cannot be fetched", async () => {
    await fresh(["en"]);

    await expect(locale.activateLocale()).rejects.toThrow("offline");
  });

  it("shares one request between concurrent callers", async () => {
    await fresh();

    await Promise.all([locale.ensureLocaleCatalog("es"), locale.ensureLocaleCatalog("es")]);

    expect(loads).toEqual(["es"]);
  });

  it("fetches again after a failed request", async () => {
    await fresh(["es"]);
    await locale.ensureLocaleCatalog("es").catch(() => {});

    await locale.ensureLocaleCatalog("es").catch(() => {});

    expect(loads).toEqual(["es", "es"]);
  });

  it("keeps showing the current locale until the chosen one has loaded", async () => {
    await fresh();
    await locale.activateLocale();

    locale.setLocale("es");

    expect(locale.currentLocale()).toBe("en");
  });

  it("announces a chosen locale once its catalog has loaded", async () => {
    await fresh();
    await locale.activateLocale();
    const announced = vi.fn<() => void>();
    const stop = locale.subscribeLocale(announced);

    locale.setLocale("es");
    await vi.waitFor(() => expect(announced).toHaveBeenCalled());
    stop();

    expect(locale.uiText("counts.files", { count: 2 })).toBe("2 archivos");
  });

  it("switches at once to a locale that is already loaded", async () => {
    await fresh();
    await locale.activateLocale();
    await locale.ensureLocaleCatalog("es");

    locale.setLocale("es");

    expect(locale.currentLocale()).toBe("es");
  });

  it("stays on the current locale when the chosen catalog cannot be fetched", async () => {
    await fresh(["es"]);
    await locale.activateLocale();
    const warned = vi.spyOn(console, "warn").mockImplementation(() => {});

    locale.setLocale("es");
    await vi.waitFor(() => expect(warned).toHaveBeenCalled());

    expect(locale.currentLocale()).toBe("en");
  });

  it("loads the locale another tab chose before showing it", async () => {
    await fresh();
    await locale.activateLocale();
    const announced = vi.fn<() => void>();
    const stop = locale.subscribeLocale(announced);

    localStorage.setItem("printstash.locale", "es");
    window.dispatchEvent(new StorageEvent("storage", { key: "printstash.locale" }));
    await vi.waitFor(() => expect(announced).toHaveBeenCalled());
    stop();

    expect(locale.currentLocale()).toBe("es");
  });

  it("recognizes message keys from the catalog on screen", async () => {
    await fresh();
    localStorage.setItem("printstash.locale", "es");
    await locale.activateLocale();

    expect(locale.isMessageKey("counts.files")).toBe(true);
  });
});
