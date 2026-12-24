import { ArrowRight, Check } from "lucide-react";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ConnectedBrowsersCard } from "@/components/settings/connected-browsers-card";
import { ExtensionSetupCard } from "@/components/settings/extension-setup-card";
import { PairingCodeDialog } from "@/components/settings/pairing-code-dialog";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { SettingsCard } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { accessDenied } from "@/lib/queries/settings-access";
import {
  browserDevicesOptions,
  type BrowserPairingsTransport,
} from "@/lib/queries/settings-browsers";

/** The marketplaces with their own reader in the extension (browser-extension/providers.ts). */
const SUPPORTED_SITES = [
  "MakerWorld",
  "Printables",
  "Thingiverse",
  "MyMiniFactory",
  "Cults",
  "Thangs",
  "Creality Cloud",
  "MakerOnline",
];

function SupportedSites() {
  return (
    <div>
      <SettingsCard
        title={uiText("Works with")}
        description={uiText(
          "Open any Model page on these sites. Printables collections and direct links to files work too.",
        )}
      >
        <ul className="settings-supported">
          {SUPPORTED_SITES.map((site) => (
            <li key={site}>
              <Check className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              {site}
            </li>
          ))}
        </ul>
      </SettingsCard>
      <p className="mt-3.5 text-field text-muted-foreground">
        {uiText(
          "The extension downloads with your own signed-in browser. PrintStash never receives your marketplace passwords or cookies.",
        )}
      </p>
    </div>
  );
}

/** The browser extension: how to get it, which browsers have it, and what it saves. */
export function ExtensionSettings({
  apiKeys,
  api,
}: {
  apiKeys: ApiKeyIssuing;
  api?: BrowserPairingsTransport;
}) {
  useUiLocale();
  const [pairing, setPairing] = useState(false);
  const devicesQuery = useQuery(browserDevicesOptions(api));
  const failed = [devicesQuery, apiKeys.query].find((query) => query.isError);
  if (!failed && (devicesQuery.isPending || apiKeys.query.isPending))
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("Loading…")}
      </p>
    );
  const paired = devicesQuery.isError && accessDenied(devicesQuery.error) ? [] : devicesQuery.data;
  const devices = (paired ?? []).filter((device) => device.revoked_at === null);
  const connected = devices.length + apiKeys.extensionKeys.length > 0;
  const settingUp = apiKeys.receipt?.extension === true;
  return (
    <div className="settings-grouped">
      {pairing && (
        <PairingCodeDialog
          api={api}
          known={devicesQuery.data ?? []}
          onClose={() => setPairing(false)}
          onConnectHere={
            connected && apiKeys.receipt === null
              ? () => {
                  setPairing(false);
                  void apiKeys.issue({ extension: true });
                }
              : undefined
          }
        />
      )}
      {failed && (
        <ErrorState
          layout="inline"
          title={uiText("Connected browsers could not be loaded.")}
          message={userMessage(failed.error)}
          onRetry={() => {
            void devicesQuery.refetch();
            void apiKeys.query.refetch();
          }}
          retrying={devicesQuery.isFetching || apiKeys.query.isFetching}
        />
      )}
      {(settingUp || (!connected && !failed)) && (
        <ExtensionSetupCard apiKeys={apiKeys} onUseCode={() => setPairing(true)} />
      )}
      {connected && (
        <ConnectedBrowsersCard
          api={api}
          devices={devices}
          apiKeys={apiKeys}
          onConnect={() => setPairing(true)}
        />
      )}
      {connected && (
        <SettingsCard title={uiText("After you save a Model")}>
          <div className="settings-list-row">
            <div>
              <p className="text-sm font-medium">{uiText("Models go straight to your library")}</p>
              <p className="text-field text-muted-foreground">
                {uiText(
                  "To check them first, turn on Review before importing in the extension. They then wait in Pending Imports.",
                )}
              </p>
            </div>
            <div>
              <Button asChild variant="outline" size="sm">
                <Link href="/inbox">
                  {uiText("Open Pending Imports")}
                  <ArrowRight className="size-3.5 text-muted-foreground" aria-hidden />
                </Link>
              </Button>
            </div>
          </div>
        </SettingsCard>
      )}
      <SupportedSites />
    </div>
  );
}
