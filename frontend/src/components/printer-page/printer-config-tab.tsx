import { PrinterConfigWorkspace } from "@/features/printers/config-workspace";
import { printerKeys, type usePrinterResources } from "@/features/printers/queries";
import { copyText } from "@/lib/clipboard";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { ProviderJsonObject } from "@/types/printers";

type PrinterResources = ReturnType<typeof usePrinterResources>;

async function copyProviderJson(data: ProviderJsonObject) {
  try {
    const text = JSON.stringify(data, null, 2);
    if (text === undefined) throw new Error("provider_json_missing");
    await copyText(text);
    toast.success(uiText("migration.copied"));
  } catch {
    toast.error(uiText("Could not copy JSON."));
  }
}

/** The configuration the printer reports for itself. */
export function PrinterConfigTab({
  printerId,
  resources: { config, configError, loadingConfig, refresh },
}: {
  printerId: number;
  resources: PrinterResources;
}) {
  return (
    <PrinterConfigWorkspace
      key={printerId}
      printerId={printerId}
      data={config}
      error={configError ? userMessage(configError) : null}
      loading={loadingConfig}
      onRefresh={() => void refresh(printerKeys.config(printerId))}
      onCopy={(data) => void copyProviderJson(data)}
    />
  );
}
