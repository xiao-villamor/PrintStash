"use client";

import { useState } from "react";
import {
  Activity,
  Bell,
  CircleDollarSign,
  Cloud,
  Database,
  Download,
  FolderSync,
  Gpu,
  HardDrive,
  HeartPulse,
  Images,
  Info,
  Palette,
  PlugZap,
  Search,
  Server,
  ShieldCheck,
  Users,
} from "lucide-react";
import { AiSearchSettings } from "@/components/ai-search-settings";
import { BackgroundWorkPanel } from "@/components/background-work-panel";
import { ExternalLibrariesPanel } from "@/components/external-libraries-panel";
import { MaintenancePanel } from "@/components/maintenance-panel";
import { NotificationsPanel } from "@/components/notifications-panel";
import { OidcSettingsCard } from "@/components/oidc-settings-card";
import {
  SettingsNav,
  SettingsSectionsDrawer,
  type SettingsNavGroup,
} from "@/components/settings-nav";
import "./settings-panel.css";
import { SettingsToc } from "@/components/settings-toc";
import { AboutSettings } from "@/components/settings/about-settings";
import { AccessSettings } from "@/components/settings/access-settings";
import { AppearanceSettings } from "@/components/settings/appearance-settings";
import { BackupSettings } from "@/components/settings/backup-settings";
import { GpuSettings } from "@/components/settings/gpu-settings";
import { ImportsSettings } from "@/components/settings/imports-settings";
import { OverviewSettings } from "@/components/settings/overview-settings";
import { PreviewsSettings } from "@/components/settings/previews-settings";
import { PricingSettings } from "@/components/settings/pricing-settings";
import { RemoteStorageSettings } from "@/components/settings/remote-storage-settings";
import { StorageSettings } from "@/components/settings/storage-settings";
import { SystemReadErrors } from "@/components/settings/system-read-errors";
import { TrashSettings } from "@/components/settings/trash-settings";
import { useApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { useBackupCatalog } from "@/components/settings/use-backup-catalog";
import { useSystemStatus } from "@/components/settings/use-system-status";
import { useVaultPreferences } from "@/components/settings/use-vault-preferences";
import { useViewerPreferences } from "@/components/settings/use-viewer-preferences";
import { VaultPreferenceReview } from "@/components/settings/vault-preference-review";
import { SpoolmanConnectCard } from "@/components/spoolman-connect-card";
import { SpoolmanConsumptionReview } from "@/components/spoolman-consumption-review";
import { TelemetryRetentionSettingsCard } from "@/components/telemetry-retention-settings";
import { TelemetrySamplingSettingsCard } from "@/components/telemetry-sampling";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { Localized } from "@/components/ui/localized";
import { PageHeader } from "@/components/ui/page-header";
import { TabBar } from "@/components/ui/tabs";
import { useSettingsFrame } from "@/components/use-settings-frame";
import { EnergyConnectionsPanel } from "@/features/printers/energy";
import { useAuth } from "@/lib/auth-context";
import { useI18n, useUiLocale, type MessageKey } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useRouter, useSearchParams } from "@/lib/navigation";
import {
  SETTINGS_SECTION_LABELS,
  settingsSection,
  type SettingsSection,
} from "@/lib/settings-sections";
import { useContentReveal } from "@/lib/use-content-reveal";

const SETTINGS_SECTIONS: {
  id: SettingsSection;
  labelKey: MessageKey;
  icon: typeof Server;
}[] = [
  { id: "overview", labelKey: SETTINGS_SECTION_LABELS["overview"], icon: Server },
  { id: "access", labelKey: SETTINGS_SECTION_LABELS["access"], icon: Users },
  { id: "storage", labelKey: SETTINGS_SECTION_LABELS["storage"], icon: HardDrive },
  { id: "backup", labelKey: SETTINGS_SECTION_LABELS["backup"], icon: Database },
  { id: "remote-storage", labelKey: SETTINGS_SECTION_LABELS["remote-storage"], icon: Cloud },
  { id: "imports", labelKey: SETTINGS_SECTION_LABELS["imports"], icon: Download },
  { id: "ai-search", labelKey: SETTINGS_SECTION_LABELS["ai-search"], icon: Search },
  { id: "pricing", labelKey: SETTINGS_SECTION_LABELS.pricing, icon: CircleDollarSign },
  { id: "maintenance", labelKey: SETTINGS_SECTION_LABELS["maintenance"], icon: HeartPulse },
  { id: "work", labelKey: SETTINGS_SECTION_LABELS["work"], icon: Activity },
  { id: "libraries", labelKey: SETTINGS_SECTION_LABELS["libraries"], icon: FolderSync },
  { id: "notifications", labelKey: SETTINGS_SECTION_LABELS["notifications"], icon: Bell },
  { id: "sso", labelKey: SETTINGS_SECTION_LABELS["sso"], icon: ShieldCheck },
  { id: "energy", labelKey: SETTINGS_SECTION_LABELS.energy, icon: PlugZap },
  { id: "spoolman", labelKey: SETTINGS_SECTION_LABELS["spoolman"], icon: FilamentSpool },
  { id: "design", labelKey: SETTINGS_SECTION_LABELS["design"], icon: Palette },
  { id: "previews", labelKey: SETTINGS_SECTION_LABELS["previews"], icon: Images },
  { id: "gpu", labelKey: SETTINGS_SECTION_LABELS["gpu"], icon: Gpu },
  { id: "about", labelKey: SETTINGS_SECTION_LABELS["about"], icon: Info },
];

const SETTINGS_GROUPS: { labelKey: MessageKey; ids: SettingsSection[] }[] = [
  {
    labelKey: "Vault",
    ids: ["overview", "access", "storage", "backup", "remote-storage", "maintenance"],
  },
  { labelKey: "Library", ids: ["imports", "libraries", "previews", "ai-search", "pricing"] },
  { labelKey: "Integrations", ids: ["energy", "spoolman", "notifications", "sso"] },
  { labelKey: "This browser", ids: ["design", "gpu"] },
  { labelKey: "System", ids: ["work", "about"] },
];

const SETTINGS_SUBTITLES = {
  overview: "settings.subtitle.overview",
  access: "settings.subtitle.access",
  storage: "settings.subtitle.storage",
  backup: "settings.subtitle.backup",
  "remote-storage": "settings.subtitle.remoteStorage",
  imports: "settings.subtitle.imports",
  "ai-search": "settings.subtitle.aiSearch",
  pricing: "settings.subtitle.pricing",
  maintenance: "settings.subtitle.maintenance",
  work: "settings.subtitle.work",
  libraries: "settings.subtitle.libraries",
  notifications: "settings.subtitle.notifications",
  sso: "settings.subtitle.sso",
  energy: "energy.settingsHint",
  spoolman: "settings.subtitle.spoolman",
  design: "settings.subtitle.design",
  previews: "settings.subtitle.previews",
  gpu: "settings.subtitle.gpu",
  trash: "settings.subtitle.trash",
  about: "settings.subtitle.about",
} satisfies Record<SettingsSection, MessageKey>;

/**
 * Finds the open section and what more than one section shares.
 *
 * A section that keeps something for its next visit (an unsaved draft, an open
 * confirmation, work in progress) stays mounted and shows itself while `active`;
 * the others are mounted only while they are open.
 */
export function SettingsPanel() {
  useUiLocale();
  const { user } = useAuth();
  const { t } = useI18n();
  const [headerActionHost, setHeaderActionHost] = useState<HTMLDivElement | null>(null);
  const router = useRouter();
  const searchParams = useSearchParams();
  // `?section=` is the single source of truth for the open section, so it is read
  // during render; mirroring it into state needed an effect to re-sync on every
  // deep link, back button, and replace.
  const activeSection = settingsSection(searchParams.get("section"));
  const sectionMotion = useContentReveal<HTMLElement>(activeSection, { scroll: "self" });
  const frame = useSettingsFrame(
    activeSection,
    searchParams.get("ai-view"),
    searchParams.get("server"),
  );
  const trashPage = activeSection === "trash";
  const system = useSystemStatus(!trashPage);
  const apiKeys = useApiKeyIssuing(activeSection === "access" || activeSection === "imports");
  const preferences = useVaultPreferences(activeSection);
  const catalog = useBackupCatalog(activeSection === "backup" || activeSection === "overview");
  const viewer = useViewerPreferences();
  const visibleSettingsSections = SETTINGS_SECTIONS.filter(
    (section) =>
      !["sso", "maintenance", "work", "ai-search", "pricing", "energy"].includes(section.id) ||
      user?.is_superuser,
  );

  const settingsNavGroups: SettingsNavGroup[] = SETTINGS_GROUPS.flatMap((group) => {
    const sections = group.ids.flatMap((id) => {
      const section = visibleSettingsSections.find((item) => item.id === id);
      return section ? [{ id: section.id, label: t(section.labelKey), icon: section.icon }] : [];
    });
    return sections.length ? [{ id: group.labelKey, label: uiText(group.labelKey), sections }] : [];
  });

  function changeSection(section: SettingsSection) {
    const params = new URLSearchParams(searchParams.toString());
    if (section === "overview") params.delete("section");
    else params.set("section", section);
    params.delete("view");
    params.delete("ai-view");
    params.delete("server");
    const query = params.toString();
    router.replace(query ? `/settings?${query}` : "/settings");
  }

  return (
    <Localized>
      <div ref={frame} className="settings-frame">
        <PageHeader
          title={t(
            activeSection === "overview"
              ? "settings.title"
              : SETTINGS_SECTION_LABELS[activeSection],
          )}
          description={
            trashPage
              ? uiText(
                  "Review trashed items by name before restoring or permanently removing them.",
                )
              : t(SETTINGS_SUBTITLES[activeSection])
          }
          actions={
            trashPage ? (
              <div key="trash" ref={setHeaderActionHost} className="contents" />
            ) : activeSection === "spoolman" ? (
              <div
                key="spoolman"
                ref={setHeaderActionHost}
                className="flex flex-wrap items-center gap-2"
              />
            ) : undefined
          }
        />

        {!trashPage && (
          <div className="settings-section-picker flex items-center gap-2 border-b border-border pb-3 @min-[56rem]/page:hidden">
            <SettingsSectionsDrawer
              groups={settingsNavGroups}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id))}
            />
            <TabBar
              label={uiText("Settings sections")}
              tabs={visibleSettingsSections.map((section) => {
                const Icon = section.icon;
                return {
                  key: section.id,
                  label: (
                    <>
                      <Icon
                        className="hidden size-4 shrink-0 @min-[32rem]/page:block"
                        aria-hidden
                      />
                      <span className="min-w-min text-balance">{t(section.labelKey)}</span>
                    </>
                  ),
                };
              })}
              active={activeSection}
              onChange={changeSection}
              className="min-w-0 flex-1 snap-x snap-mandatory overflow-x-auto [mask-image:none] [scrollbar-width:none]"
              tabClassName="inline-flex min-h-10 min-w-min shrink-0 basis-1/2 snap-start items-center justify-center gap-1.5 rounded-md px-1 py-1 text-field font-medium text-muted-foreground hover:bg-popover-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset @min-[30rem]/page:basis-1/3 @min-[42rem]/page:basis-1/4"
              activeTabClassName="bg-accent text-accent-foreground"
              showIndicator={false}
            />
          </div>
        )}

        <div
          className={
            trashPage
              ? "settings-layout settings-layout-single flex flex-col"
              : "settings-layout flex flex-col @min-[56rem]/page:grid @min-[56rem]/page:grid-cols-[14.5rem_minmax(0,1fr)] @min-[56rem]/page:grid-rows-[minmax(0,1fr)] @min-[56rem]/page:gap-8 @min-[70rem]/page:grid-cols-[14.5rem_minmax(0,1fr)_10.5rem]"
          }
        >
          {!trashPage && (
            <SettingsNav
              groups={settingsNavGroups}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id))}
              account={
                user
                  ? {
                      name: user.username,
                      role: user.is_superuser ? uiText("Administrator") : uiText("Member"),
                    }
                  : undefined
              }
              onBack={() => router.push("/")}
            />
          )}

          <main ref={sectionMotion} className="settings-main min-w-0">
            <VaultPreferenceReview preferences={preferences} />
            <SystemReadErrors system={system} />
            <OverviewSettings
              active={activeSection === "overview"}
              system={system}
              preferences={preferences}
              catalog={catalog}
              onOpenSection={changeSection}
            />
            <AccessSettings active={activeSection === "access"} apiKeys={apiKeys} />
            <StorageSettings active={activeSection === "storage"} system={system} />
            <BackupSettings
              active={activeSection === "backup"}
              preferences={preferences}
              catalog={catalog}
            />
            {activeSection === "remote-storage" && <RemoteStorageSettings />}
            {activeSection === "imports" && <ImportsSettings apiKeys={apiKeys} />}
            {activeSection === "ai-search" && user?.is_superuser && <AiSearchSettings />}
            {activeSection === "pricing" && user?.is_superuser && (
              <PricingSettings preferences={preferences} />
            )}
            {activeSection === "maintenance" && user?.is_superuser && (
              <div className="settings-grouped">
                <MaintenancePanel />
                <TelemetrySamplingSettingsCard />
                <TelemetryRetentionSettingsCard />
              </div>
            )}

            {activeSection === "work" && user?.is_superuser && <BackgroundWorkPanel />}

            {activeSection === "libraries" && (
              <div className="space-y-6">
                <ExternalLibrariesPanel canEdit={!!user?.is_superuser} />
              </div>
            )}

            {activeSection === "notifications" && (
              <div className="space-y-6">
                <NotificationsPanel canEdit={!!user?.is_superuser} />
              </div>
            )}

            {activeSection === "sso" && user?.is_superuser && <OidcSettingsCard />}

            {activeSection === "energy" && user?.is_superuser && <EnergyConnectionsPanel />}

            {activeSection === "spoolman" && (
              <div className="space-y-6">
                <SpoolmanConsumptionReview />
                <SpoolmanConnectCard canEdit={!!user?.is_superuser} actionHost={headerActionHost} />
              </div>
            )}
            <AppearanceSettings
              active={activeSection === "design"}
              preferences={preferences}
              viewer={viewer}
            />
            <GpuSettings active={activeSection === "gpu"} viewer={viewer} />
            <PreviewsSettings
              active={activeSection === "previews"}
              preferences={preferences}
              viewer={viewer}
            />
            <TrashSettings
              active={trashPage}
              preferences={preferences}
              actionHost={headerActionHost}
            />
            {activeSection === "about" && <AboutSettings system={system} />}
          </main>
          {!trashPage && <SettingsToc scope=".settings-main" section={activeSection} />}
        </div>
      </div>
    </Localized>
  );
}
