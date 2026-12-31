import { ArrowUpRight } from "lucide-react";
import { useState } from "react";
import { NEW_KEY, type KeyDraft } from "@/components/settings/api-key-access";
import { CopyField } from "@/components/settings/copy-field";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useSearchParams } from "@/lib/navigation";
import { isDispatchDestination } from "@/lib/printer-providers";
import { usePrinters } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { ORCA_PLUGIN, ORCA_PLUGIN_GUIDE, SLICER_GUIDE, slicerAddress } from "@/lib/slicer-address";

const LIBRARY = "library";

function SetupSteps() {
  return (
    <ol className="-mx-5 list-decimal space-y-1 border-b border-border py-4 ps-10 pe-5 text-sm text-muted-foreground">
      <li>{uiText("slicer.stepHost")}</li>
      <li>{uiText("slicer.stepTest")}</li>
      <li>{uiText("slicer.stepUpload")}</li>
    </ol>
  );
}

function OrcaPlugin() {
  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{uiText("slicer.pluginTitle")}</p>
        <p className="text-field text-muted-foreground">{uiText("slicer.pluginHint")}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button asChild variant="ghost" size="sm">
          <a href={ORCA_PLUGIN_GUIDE} target="_blank" rel="noopener noreferrer">
            {uiText("slicer.pluginGuide")}
          </a>
        </Button>
        <Button asChild variant="outline" size="sm">
          <a href={ORCA_PLUGIN}>{uiText("slicer.pluginDownload")}</a>
        </Button>
      </div>
    </div>
  );
}

/** What to paste in a slicer so that its Upload button files G-code here. */
export function SlicerCard({
  apiKeys,
  onCreateKey,
}: {
  apiKeys: ApiKeyIssuing;
  onCreateKey: (draft: KeyDraft) => void;
}) {
  useUiLocale();
  const searchParams = useSearchParams();
  const [chosen, setChosen] = useState(searchParams.get("printer") ?? LIBRARY);
  const printers = usePrinters();
  const destinations = (printers.data ?? []).filter(isDispatchDestination);
  const printer = destinations.find(({ id }) => String(id) === chosen);
  const { busy, query, receipt } = apiKeys;
  return (
    <SettingsCard
      id="slicer"
      title={uiText("slicer.title")}
      description={uiText("slicer.description")}
      action={
        <Button asChild variant="outline" size="sm">
          <a href={SLICER_GUIDE} target="_blank" rel="noopener noreferrer">
            {uiText("Setup guide")}
            <ArrowUpRight className="size-4 text-muted-foreground" aria-hidden />
          </a>
        </Button>
      }
    >
      <SetupSteps />
      <div className="settings-list-row">
        <div>
          <label htmlFor="slicer-destination" className="text-sm font-medium">
            {uiText("slicer.destination")}
          </label>
          <p className="text-field text-muted-foreground">{uiText("slicer.destinationHint")}</p>
        </div>
        <select
          id="slicer-destination"
          value={printer ? chosen : LIBRARY}
          onChange={(event) => setChosen(event.target.value)}
          disabled={printers.isPending}
          className={cn(SETTINGS_FIELD, "w-auto min-w-60 max-w-xl")}
        >
          <option value={LIBRARY}>{uiText("slicer.libraryOnly")}</option>
          {destinations.map(({ id, name }) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
      </div>
      {printers.isError && (
        <ErrorState
          layout="inline"
          className="my-4"
          title={uiText("slicer.printersFailed")}
          message={userMessage(printers.error)}
          onRetry={() => void printers.refetch()}
          retrying={printers.isFetching}
        />
      )}
      <CopyField
        label={uiText("Address")}
        detail={uiText("slicer.addressHint")}
        value={slicerAddress(printer?.id ?? null)}
        copyLabel={uiText("slicer.copyAddress")}
        failed={uiText("slicer.copyFailed")}
      />
      <div className="settings-list-row">
        <div>
          <p className="text-sm font-medium">{uiText("Key")}</p>
          <p className="text-field text-muted-foreground">
            {printer ? uiText("slicer.keyPrints") : uiText("slicer.keyUploads")}
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          disabled={busy || query.isError || query.isPending || receipt !== null}
          onClick={() =>
            onCreateKey({
              ...NEW_KEY,
              name: uiText("slicer.keyName"),
              access: printer ? "slicer_print" : "library_upload",
              lifetime: "365",
            })
          }
        >
          {uiText("slicer.createKey")}
        </Button>
      </div>
      <OrcaPlugin />
    </SettingsCard>
  );
}
