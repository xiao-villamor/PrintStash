import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArtifactCacheCard } from "@/components/artifact-cache-card";
import { SettingsCard } from "@/components/settings-card";
import type { SystemStatus } from "@/components/settings/use-system-status";
import { StorageConfigCard } from "@/components/storage-config-card";
import { StorageInventoryPanel } from "@/components/storage-inventory-panel";
import { Button } from "@/components/ui/button";
import { TabBar } from "@/components/ui/tabs";
import { VaultMigrationPanel } from "@/components/vault-migration-panel";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { useI18n } from "@/lib/i18n";

/** Where the Vault keeps its files. The open tab and migration plan outlast a visit elsewhere. */
export function StorageSettings({ active, system }: { active: boolean; system: SystemStatus }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const [storageTab, setStorageTab] = useState<"location" | "usage" | "cache">("location");
  const [migrationOpen, setMigrationOpen] = useState(false);
  const migrationTrigger = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (migrationOpen) migrationTrigger.current?.scrollIntoView({ block: "start" });
  }, [migrationOpen]);
  useEffect(
    () =>
      onAuthChange(() => {
        setStorageTab("location");
        setMigrationOpen(false);
      }),
    [],
  );
  if (!active) return null;
  return (
    <div className="settings-storage space-y-5">
      <TabBar
        variant="framed"
        tabs={[
          { key: "location", label: t("Location") },
          ...(user?.is_superuser
            ? [
                { key: "usage" as const, label: t("Usage") },
                { key: "cache" as const, label: t("Remote cache") },
              ]
            : []),
        ]}
        active={storageTab}
        onChange={setStorageTab}
      />
      <div className="settings-storage-pane" hidden={storageTab !== "location"}>
        <StorageConfigCard storageHealth={system.storageHealth} migrationManaged />
        {user?.is_superuser && (
          <SettingsCard
            title={t("migration.title")}
            description={t("migration.description")}
            action={
              <Button
                variant="outline"
                size="sm"
                ref={migrationTrigger}
                aria-expanded={migrationOpen}
                onClick={() => setMigrationOpen((open) => !open)}
              >
                {t("Plan migration")}
              </Button>
            }
          >
            <div hidden={!migrationOpen}>
              <VaultMigrationPanel />
            </div>
          </SettingsCard>
        )}
      </div>
      <div className="settings-storage-pane" hidden={storageTab !== "usage"}>
        {user?.is_superuser && <StorageInventoryPanel />}
      </div>
      <div className="settings-storage-pane" hidden={storageTab !== "cache"}>
        {user?.is_superuser && <ArtifactCacheCard />}
      </div>
    </div>
  );
}
