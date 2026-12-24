import { ExternalLink, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { BrowserDeviceRow, BrowserSummary } from "@/components/settings/browser-device-row";
import { SettingsCard } from "@/components/settings-card";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { captureEditingBase } from "@/lib/api/editing";
import { onAuthChange } from "@/lib/auth-store";
import { CHROME_EXTENSION_URL } from "@/lib/browser-extension-setup";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  useBrowserDeviceCommands,
  type BrowserPairingsTransport,
} from "@/lib/queries/settings-browsers";
import { getSessionVersion } from "@/lib/session-transport";
import type { ApiKeyRead, BrowserDeviceRead } from "@/types";

/** A browser holds its access through a pairing or through its own key. */
type Disconnecting =
  | { kind: "device"; device: BrowserDeviceRead }
  | { kind: "key"; key: ApiKeyRead };

/** The browsers that can save to this library, and how to take that away. */
export function ConnectedBrowsersCard({
  api,
  devices,
  apiKeys,
  onConnect,
}: {
  api?: BrowserPairingsTransport;
  devices: readonly BrowserDeviceRead[];
  apiKeys: ApiKeyIssuing;
  onConnect: () => void;
}) {
  const { t } = useI18n();
  const commands = useBrowserDeviceCommands(api);
  const [busy, setBusy] = useState<string | null>(null);
  const [disconnecting, setDisconnecting] = useState<Disconnecting | null>(null);
  const [error, setError] = useState("");
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    const release = onAuthChange(() => {
      setBusy(null);
      setDisconnecting(null);
      setError("");
    });
    return () => {
      live.current = false;
      release();
    };
  }, []);

  async function during<T>(name: string, work: (session: number) => Promise<T>): Promise<T> {
    const session = getSessionVersion();
    setBusy(name);
    try {
      return await work(session);
    } finally {
      if (live.current && session === getSessionVersion()) setBusy(null);
    }
  }

  async function disconnect(target: Disconnecting) {
    setError("");
    if (target.kind === "key") {
      setDisconnecting(null);
      await apiKeys.revoke(target.key.id);
      return;
    }
    const session = getSessionVersion();
    const current = () => live.current && session === getSessionVersion();
    try {
      await during("disconnect", () => commands.revoke(target.device.id, session));
      if (current()) setDisconnecting(null);
    } catch (cause) {
      if (current()) setError(userMessage(cause));
    }
  }

  function ask(target: Disconnecting) {
    setError("");
    setDisconnecting(target);
  }

  const name =
    disconnecting?.kind === "device" ? disconnecting.device.name : disconnecting?.key.name;
  return (
    <SettingsCard
      title={uiText("Connected browsers")}
      action={
        <>
          <Button asChild variant="outline" size="sm">
            <a href={CHROME_EXTENSION_URL} target="_blank" rel="noopener noreferrer">
              {uiText("Get the extension")}
              <ExternalLink className="size-3.5 text-muted-foreground" aria-hidden />
            </a>
          </Button>
          <Button size="sm" onClick={onConnect}>
            <Plus className="size-4" aria-hidden />
            {uiText("Connect a browser")}
          </Button>
        </>
      }
    >
      <div role="list" aria-label={uiText("Connected browsers")} className="settings-list">
        {devices.map((device) => (
          <BrowserDeviceRow
            key={`device-${device.id}`}
            device={device}
            busy={busy}
            onSave={(base, next) =>
              during(`rename-${base.id}`, (session) =>
                commands.rename(base.id, next, captureEditingBase(base), session),
              )
            }
            onReview={(id) =>
              during(`review-${id}`, (session) => commands.reviewDevice(id, session))
            }
            onRevoke={(target) => ask({ kind: "device", device: target })}
          />
        ))}
        {apiKeys.extensionKeys.map((key) => (
          <div key={`key-${key.id}`} role="listitem" className="settings-list-item">
            <BrowserSummary
              name={key.name}
              lastUsedAt={key.last_used_at}
              busy={apiKeys.busy}
              onDisconnect={() => ask({ kind: "key", key })}
            />
          </div>
        ))}
      </div>
      <ConfirmModal
        open={disconnecting !== null}
        onClose={() => {
          if (busy === null) setDisconnecting(null);
        }}
        onConfirm={() => {
          if (disconnecting) void disconnect(disconnecting);
        }}
        title={t("settings.disconnectBrowser", { name: name ?? "" })}
        description={uiText(
          "It can no longer save Models to this library. You can connect it again later.",
        )}
        confirmLabel={uiText("Disconnect")}
        busy={busy === "disconnect"}
      >
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </ConfirmModal>
    </SettingsCard>
  );
}
