import { Cloud, Folder, Globe, Server } from "lucide-react";
import { RemoteStorageConnections } from "@/components/remote-storage-connections";
import { SettingsCard } from "@/components/settings-card";
import { useAuth } from "@/lib/auth-context";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export function RemoteStorageSettings() {
  useUiLocale();
  const { user } = useAuth();
  return (
    <div className="settings-grouped">
      <RemoteStorageConnections disabled={!user?.is_superuser} />
      <SettingsCard
        title={uiText("What you can connect")}
        description={uiText("Each connection can serve library sources, backup replicas, or both.")}
      >
        <ul className="grid gap-3 py-4 @min-[32rem]:grid-cols-2">
          {[
            {
              key: "s3",
              Icon: Cloud,
              name: uiText("S3-compatible object storage"),
              detail: uiText("R2, B2, Wasabi, MinIO, Garage"),
            },
            {
              key: "webdav",
              Icon: Globe,
              name: uiText("Nextcloud and WebDAV"),
              detail: uiText("Any WebDAV server"),
            },
            {
              key: "sftp",
              Icon: Server,
              name: uiText("NAS over SFTP"),
              detail: uiText("Synology, TrueNAS, QNAP, Unraid"),
            },
            {
              key: "drive",
              Icon: Folder,
              name: uiText("Google Drive"),
              detail: uiText("Library sources"),
            },
          ].map(({ key, Icon, name, detail }) => (
            <li
              key={key}
              className="flex items-start gap-3 rounded-lg border border-border bg-muted/30 p-3"
            >
              <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
              <div>
                <p className="text-sm font-semibold">{name}</p>
                <p className="text-sm text-muted-foreground">{detail}</p>
              </div>
            </li>
          ))}
        </ul>
      </SettingsCard>
    </div>
  );
}
