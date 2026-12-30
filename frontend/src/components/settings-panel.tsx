"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  Bell,
  Bot,
  ChevronRight,
  CircleDollarSign,
  Cloud,
  Database,
  FolderSync,
  Gpu,
  HardDrive,
  HeartPulse,
  Images,
  Info,
  KeyRound,
  Palette,
  PlugZap,
  Puzzle,
  Radar,
  ScanEye,
  Search,
  Server,
  ShieldCheck,
  UserRound,
  Users,
} from "lucide-react";
import { AiSearchSettings } from "@/components/ai-search-settings";
import { BackgroundWorkPanel } from "@/components/background-work-panel";
import { ExternalLibrariesPanel } from "@/components/external-libraries-panel";
import { MaintenancePanel } from "@/components/maintenance-panel";
import { NotificationsPanel } from "@/components/notifications-panel";
import { TelegramCard } from "@/components/settings/telegram/telegram-card";
import { OidcSettingsCard } from "@/components/oidc-settings-card";
import {
  SettingsNav,
  SettingsSectionsDrawer,
  type SettingsNavGroup,
} from "@/components/settings-nav";
import "./settings-panel.css";
import { SettingsToc } from "@/components/settings-toc";
import { AboutSettings } from "@/components/settings/about-settings";
import { ApiSettings } from "@/components/settings/api-settings";
import { AppearanceSettings } from "@/components/settings/appearance-settings";
import { BackupSettings } from "@/components/settings/backup-settings";
import { GpuSettings } from "@/components/settings/gpu-settings";
import { ExtensionSettings } from "@/components/settings/extension-settings";
import { OverviewSettings } from "@/components/settings/overview-settings";
import { PreviewsSettings } from "@/components/settings/previews-settings";
import { RemoteStorageSettings } from "@/components/settings/remote-storage-settings";
import { StorageSettings } from "@/components/settings/storage-settings";
import { SystemReadErrors } from "@/components/settings/system-read-errors";
import { TrashSettings } from "@/components/settings/trash-settings";
import { ProfileSettings } from "@/components/settings/profile-settings";
import { UsersSettings } from "@/components/settings/users-settings";
import { useApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { useBackupArchives } from "@/components/settings/use-backup-archives";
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
import { PrinterDiscoverySettings } from "@/features/printers/discovery";
import { EnergyConnectionsPanel } from "@/features/printers/energy";
import { FailureDetectorSettings } from "@/features/printers/failure-alerts";
import { useAuth } from "@/lib/auth-context";
import { useI18n, useUiLocale, type MessageKey } from "@/lib/i18n";
import { localeDefinitions, SUPPORTED_LOCALES, uiText } from "@/lib/locale";
import { Link } from "@/lib/link";
import { useRouter, useSearchParams } from "@/lib/navigation";
import {
  ADMIN_SECTIONS,
  SETTINGS_SECTION_LABELS,
  settingsSection,
  type SettingsSection,
} from "@/lib/settings-sections";
import { useContentReveal } from "@/lib/use-content-reveal";

type ListedSection = Exclude<SettingsSection, "trash">;

const SECTION_ICONS = {
  overview: Server,
  storage: HardDrive,
  backup: Database,
  "remote-storage": Cloud,
  maintenance: HeartPulse,
  profile: UserRound,
  access: Users,
  api: KeyRound,
  sso: ShieldCheck,
  imports: Puzzle,
  libraries: FolderSync,
  previews: Images,
  "ai-search": Search,
  energy: PlugZap,
  "printer-discovery": Radar,
  "failure-alerts": ScanEye,
  spoolman: FilamentSpool,
  notifications: Bell,
  telegram: Bot,
  design: Palette,
  gpu: Gpu,
  work: Activity,
  about: Info,
} satisfies Record<ListedSection, typeof Server>;

const SECTION_KEYWORDS = {
  overview: "settings.keywords.overview",
  storage: "settings.keywords.storage",
  backup: "settings.keywords.backup",
  "remote-storage": "settings.keywords.remoteStorage",
  maintenance: "settings.keywords.maintenance",
  profile: "settings.keywords.profile",
  access: "settings.keywords.access",
  api: "settings.keywords.api",
  sso: "settings.keywords.sso",
  imports: "settings.keywords.imports",
  libraries: "settings.keywords.libraries",
  previews: "settings.keywords.previews",
  "ai-search": "settings.keywords.aiSearch",
  energy: "settings.keywords.energy",
  "printer-discovery": "printerDiscovery.keywords",
  "failure-alerts": "failureAlerts.keywords",
  spoolman: "settings.keywords.spoolman",
  notifications: "settings.keywords.notifications",
  telegram: "settings.keywords.telegram",
  design: "settings.keywords.design",
  gpu: "settings.keywords.gpu",
  work: "settings.keywords.work",
  about: "settings.keywords.about",
} satisfies Record<ListedSection, MessageKey>;

const SETTINGS_GROUPS: { labelKey: MessageKey; ids: ListedSection[] }[] = [
  { labelKey: "Vault", ids: ["overview", "storage", "backup", "remote-storage", "maintenance"] },
  { labelKey: "Access", ids: ["profile", "access", "api", "sso"] },
  { labelKey: "Library", ids: ["imports", "libraries", "previews", "ai-search"] },
  {
    labelKey: "Integrations",
    ids: ["energy", "printer-discovery", "failure-alerts", "spoolman", "notifications", "telegram"],
  },
  { labelKey: "This browser", ids: ["design", "gpu"] },
  { labelKey: "System", ids: ["work", "about"] },
];

const CONFIGURED: readonly SettingsSection[] = [
  "overview",
  "design",
  "previews",
  "backup",
  "trash",
];

const SETTINGS_SUBTITLES = {
  overview: "settings.subtitle.overview",
  profile: "settings.subtitle.profile",
  access: "settings.subtitle.access",
  api: "settings.subtitle.api",
  storage: "settings.subtitle.storage",
  backup: "settings.subtitle.backup",
  "remote-storage": "settings.subtitle.remoteStorage",
  imports: "settings.subtitle.imports",
  "ai-search": "settings.subtitle.aiSearch",
  maintenance: "settings.subtitle.maintenance",
  work: "settings.subtitle.work",
  libraries: "settings.subtitle.libraries",
  notifications: "settings.subtitle.notifications",
  telegram: "settings.subtitle.telegram",
  sso: "settings.subtitle.sso",
  energy: "energy.settingsHint",
  "printer-discovery": "printerDiscovery.subtitle",
  "failure-alerts": "failureAlerts.hint",
  spoolman: "settings.subtitle.spoolman",
  design: "settings.subtitle.design",
  previews: "settings.subtitle.previews",
  gpu: "settings.subtitle.gpu",
  trash: "settings.subtitle.trash",
  about: "settings.subtitle.about",
} satisfies Record<SettingsSection, MessageKey>;

const PRICING_PAGE = "/profiles?tab=pricing";

const languageNames = SUPPORTED_LOCALES.map((locale) => localeDefinitions[locale].name);

function keywordList(message: string): string[] {
  return message.split(",").map((word) => word.trim());
}

function personId(value: string | null): number | null {
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

/** Pricing lived in Settings once; its address still leads to it. */
export function SettingsPanel() {
  const router = useRouter();
  const moved = useSearchParams().get("section") === "pricing";
  useEffect(() => {
    if (moved) router.replace(PRICING_PAGE);
  }, [moved, router]);
  return moved ? null : <SettingsSections />;
}

function NotificationSettings({
  section,
  canEdit,
}: {
  section: "notifications" | "telegram";
  canEdit: boolean;
}) {
  const { t } = useI18n();
  const related = section === "notifications" ? "telegram" : "notifications";
  return (
    <div className="space-y-6">
      {section === "notifications" ? (
        <NotificationsPanel canEdit={canEdit} />
      ) : (
        <TelegramCard canEdit={canEdit} />
      )}
      <Link
        href={`/settings?section=${related}`}
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        {t(SETTINGS_SECTION_LABELS[related])}
        <ChevronRight className="size-4" aria-hidden />
      </Link>
    </div>
  );
}

function SettingsSections() {
  useUiLocale();
  const { user } = useAuth();
  const { t } = useI18n();
  const [headerActionHost, setHeaderActionHost] = useState<HTMLDivElement | null>(null);
  const router = useRouter();
  const searchParams = useSearchParams();
  // `?section=` is the single source of truth for the open section, so it is read
  // during render; mirroring it into state needed an effect to re-sync on every
  // deep link, back button, and replace.
  const superuser = user?.is_superuser ?? false;
  const activeSection = settingsSection(searchParams.get("section"), superuser);
  const person = activeSection === "access" ? personId(searchParams.get("user")) : null;
  const sectionMotion = useContentReveal<HTMLElement>(activeSection, { scroll: "self" });
  const frame = useSettingsFrame(
    activeSection,
    searchParams.get("ai-view"),
    searchParams.get("server"),
    searchParams.get("user"),
  );
  const trashPage = activeSection === "trash";
  const system = useSystemStatus(!trashPage);
  const apiKeys = useApiKeyIssuing(activeSection === "api" || activeSection === "imports");
  const preferences = useVaultPreferences(CONFIGURED.includes(activeSection));
  const archives = useBackupArchives(
    activeSection === "backup",
    useBackupCatalog(activeSection === "backup" || activeSection === "overview"),
  );
  const viewer = useViewerPreferences();
  const settingsNavGroups: SettingsNavGroup[] = SETTINGS_GROUPS.map((group) => ({
    id: group.labelKey,
    label: uiText(group.labelKey),
    sections: group.ids
      .filter((id) => superuser || !ADMIN_SECTIONS.includes(id))
      .map((id) => ({
        id,
        label: t(SETTINGS_SECTION_LABELS[id]),
        icon: SECTION_ICONS[id],
        keywords:
          id === "design"
            ? [...keywordList(t(SECTION_KEYWORDS[id])), ...languageNames]
            : keywordList(t(SECTION_KEYWORDS[id])),
      })),
  }));
  const shortcuts = [
    {
      id: "pricing",
      label: uiText("Pricing"),
      place: t("nav.profiles"),
      icon: CircleDollarSign,
      keywords: keywordList(t("settings.keywords.pricing")),
      onOpen: () => router.push(PRICING_PAGE),
    },
  ];

  function changeSection(section: SettingsSection) {
    const params = new URLSearchParams(searchParams.toString());
    if (section === "overview") params.delete("section");
    else params.set("section", section);
    params.delete("view");
    params.delete("ai-view");
    params.delete("server");
    params.delete("user");
    const query = params.toString();
    router.replace(query ? `/settings?${query}` : "/settings");
  }

  function openPerson(id: number | null) {
    router.push(id === null ? "/settings?section=access" : `/settings?section=access&user=${id}`);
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
              shortcuts={shortcuts}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id, superuser))}
            />
            <TabBar
              label={uiText("Settings sections")}
              tabs={settingsNavGroups
                .flatMap((group) => group.sections)
                .map((section) => {
                  const Icon = section.icon;
                  return {
                    key: section.id,
                    label: (
                      <>
                        <Icon
                          className="hidden size-4 shrink-0 @min-[32rem]/page:block"
                          aria-hidden
                        />
                        <span className="min-w-min text-balance">{section.label}</span>
                      </>
                    ),
                  };
                })}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id, superuser))}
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
              shortcuts={shortcuts}
              active={activeSection}
              onChange={(id) => changeSection(settingsSection(id, superuser))}
              account={
                user
                  ? {
                      user,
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
              archives={archives}
              onOpenSection={changeSection}
            />
            {user && activeSection === "profile" && (
              <ProfileSettings key={`profile-${user.id}`} user={user} />
            )}
            {superuser && (
              <UsersSettings
                active={activeSection === "access"}
                userId={person}
                onOpenUser={openPerson}
              />
            )}
            {user && (
              <ApiSettings
                key={user.id}
                active={activeSection === "api"}
                userId={user.id}
                admin={superuser}
                apiKeys={apiKeys}
              />
            )}
            <StorageSettings active={activeSection === "storage"} system={system} />
            <BackupSettings
              active={activeSection === "backup"}
              preferences={preferences}
              archives={archives}
              onAddStorage={() => changeSection("remote-storage")}
            />
            {activeSection === "remote-storage" && <RemoteStorageSettings />}
            {activeSection === "imports" && <ExtensionSettings apiKeys={apiKeys} />}
            {activeSection === "ai-search" && superuser && <AiSearchSettings />}
            {activeSection === "maintenance" && superuser && (
              <div className="settings-grouped">
                <MaintenancePanel />
                <TelemetrySamplingSettingsCard />
                <TelemetryRetentionSettingsCard />
              </div>
            )}

            {activeSection === "work" && superuser && <BackgroundWorkPanel />}

            {activeSection === "libraries" && (
              <div className="space-y-6">
                <ExternalLibrariesPanel canEdit={superuser} />
              </div>
            )}

            {(activeSection === "notifications" || activeSection === "telegram") && (
              <NotificationSettings section={activeSection} canEdit={superuser} />
            )}

            {activeSection === "sso" && superuser && <OidcSettingsCard />}

            {activeSection === "energy" && superuser && <EnergyConnectionsPanel />}

            {activeSection === "printer-discovery" && superuser && <PrinterDiscoverySettings />}
            {activeSection === "failure-alerts" && superuser && <FailureDetectorSettings />}

            {activeSection === "spoolman" && (
              <div className="space-y-6">
                <SpoolmanConsumptionReview />
                <SpoolmanConnectCard canEdit={superuser} />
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
