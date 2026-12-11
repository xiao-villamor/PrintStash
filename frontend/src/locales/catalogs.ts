import en from "./en.json" with { type: "json" };
import es from "./es.json" with { type: "json" };
import catalogDe from "./de.json" with { type: "json" };
import catalogZhCn from "./zh-CN.json" with { type: "json" };
import catalogFr from "./fr.json" with { type: "json" };
import catalogJa from "./ja.json" with { type: "json" };

export type MessageKey = keyof typeof en;
export type PluralMessage = { other: string } & Partial<Record<Intl.LDMLPluralRule, string>>;
export type Message = string | PluralMessage;
export type MessageCatalog = Record<MessageKey, Message>;

/** Register a complete catalog and its native display name here. */
export const localeDefinitions = {
  en: { name: "English", direction: "ltr", messages: en },
  es: { name: "Español", direction: "ltr", messages: es },
  de: { name: "Deutsch", direction: "ltr", messages: catalogDe },
  "zh-CN": { name: "简体中文", direction: "ltr", messages: catalogZhCn },
  fr: { name: "Français", direction: "ltr", messages: catalogFr },
  ja: { name: "日本語", direction: "ltr", messages: catalogJa },
} satisfies Record<string, { name: string; direction: "ltr" | "rtl"; messages: MessageCatalog }>;

export type Locale = keyof typeof localeDefinitions;
