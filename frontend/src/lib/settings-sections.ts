import type { MessageKey } from "@/lib/locale";

export const SETTINGS_SECTION_LABELS = {
  overview: "settings.overview",
  storage: "settings.storage",
  backup: "settings.backup",
  "remote-storage": "settings.remoteStorage",
  maintenance: "settings.maintenance",
  profile: "settings.profile",
  access: "settings.access",
  api: "settings.api",
  sso: "settings.sso",
  imports: "settings.imports",
  libraries: "settings.libraries",
  previews: "settings.previews",
  "ai-search": "aiSearch.settingsTitle",
  energy: "energy.title",
  "printer-discovery": "printerDiscovery.section",
  "failure-alerts": "failureAlerts.title",
  spoolman: "settings.spoolman",
  notifications: "settings.notifications",
  telegram: "settings.telegram",
  design: "settings.design",
  gpu: "settings.gpu",
  work: "settings.backgroundWork",
  about: "settings.about",
  trash: "settings.trash",
} as const satisfies Record<string, MessageKey>;

export type SettingsSection = keyof typeof SETTINGS_SECTION_LABELS;

/** Settings that only an administrator can open. */
export const ADMIN_SECTIONS: readonly SettingsSection[] = [
  "maintenance",
  "access",
  "sso",
  "ai-search",
  "energy",
  "printer-discovery",
  "failure-alerts",
  "work",
];

/**
 * The section an address opens.
 *
 * Accounts and API keys once shared `access`, so a member who follows an old link lands
 * on the part of it that is theirs.
 */
export function settingsSection(value: string | null, superuser: boolean): SettingsSection {
  const section =
    Object.keys(SETTINGS_SECTION_LABELS).find(
      (candidate): candidate is SettingsSection => candidate === value,
    ) ?? "overview";
  return section === "access" && !superuser ? "api" : section;
}
