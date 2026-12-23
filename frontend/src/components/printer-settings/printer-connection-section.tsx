import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import { providerLabel } from "@/lib/printer-providers";
import type { PrinterRead } from "@/types";
import { PrinterSettingField, PrinterSettingsSection } from "./printer-settings-layout";
import {
  PrinterMaterialSyncToggle,
  type PrinterSettingsSectionProps,
} from "./printer-settings-sections";

function secretLabel(printer: PrinterRead) {
  switch (printer.provider) {
    case "bambu_lan":
      return "LAN access code";
    case "prusalink":
      return printer.prusalink_auth_mode === "api_key" ? "API key" : "Password";
    case "elegoo_centauri":
      return "Printer access code";
    case "octoprint":
      return "API key";
    default:
      return "Moonraker API key";
  }
}

function hasUrl({ provider }: PrinterRead) {
  return provider === "moonraker" || provider === "prusalink" || provider === "octoprint";
}

/**
 * Where the printer answers and what it asks for. Each provider is addressed its own way, and
 * its credential keeps the provider's name so the operator knows which one to look up.
 */
export function PrinterConnectionSection({
  onDiagnostics,
  ...fields
}: PrinterSettingsSectionProps & { onDiagnostics: (() => void) | undefined }) {
  const { printer, draft, edit, compact, disabled } = fields;
  const hintId = useId();
  return (
    <PrinterSettingsSection
      compact={compact}
      columns
      id="connection"
      title={uiText("Connection")}
      description={providerLabel(printer)}
      action={
        !compact &&
        onDiagnostics && (
          <Button size="xs" variant="outline" type="button" onClick={onDiagnostics}>
            {uiText("Connection checks")}
          </Button>
        )
      }
    >
      <PrinterSettingField
        compact={compact}
        label={hasUrl(printer) ? "URL" : uiText("Host or IP")}
        htmlFor="printer-edit-address"
      >
        <Input
          id="printer-edit-address"
          value={draft.address}
          onChange={(e) => edit({ address: e.target.value })}
          required
          disabled={disabled}
        />
      </PrinterSettingField>
      {printer.provider === "bambu_lan" && (
        <PrinterSettingField
          compact={compact}
          label={uiText("Printer serial")}
          htmlFor="printer-edit-serial"
        >
          <Input
            id="printer-edit-serial"
            value={draft.serial}
            onChange={(e) => edit({ serial: e.target.value })}
            required
            disabled={disabled}
          />
        </PrinterSettingField>
      )}
      {printer.provider === "prusalink" && printer.prusalink_auth_mode !== "api_key" && (
        <PrinterSettingField
          compact={compact}
          label={uiText("Username")}
          htmlFor="printer-edit-username"
        >
          <Input
            id="printer-edit-username"
            value={draft.username}
            onChange={(e) => edit({ username: e.target.value })}
            required
            disabled={disabled}
          />
        </PrinterSettingField>
      )}
      {printer.provider === "elegoo_centauri" &&
        printer.provider_variant === "elegoo_centauri_carbon" && (
          <PrinterSettingField
            compact={compact}
            label={uiText("Mainboard ID")}
            hintId={`${hintId}-mainboard`}
            hint={uiText("Needed for reliable printer commands while idle, paused, or errored.")}
          >
            <Input
              value={draft.mainboardId}
              aria-describedby={compact ? `${hintId}-mainboard` : undefined}
              onChange={(e) => edit({ mainboardId: e.target.value })}
              disabled={disabled}
            />
          </PrinterSettingField>
        )}
      <PrinterSettingField
        compact={compact}
        label={secretLabel(printer)}
        hint={uiText("Leave blank to keep current value")}
        hintId={`${hintId}-secret`}
      >
        <Input
          type="password"
          autoComplete="new-password"
          value={draft.secret}
          aria-describedby={compact ? `${hintId}-secret` : undefined}
          onChange={(e) => edit({ secret: e.target.value })}
          placeholder={uiText("Unchanged")}
          disabled={disabled}
        />
      </PrinterSettingField>
      {!compact &&
        (printer.provider === "moonraker" ||
          printer.provider === "bambu_lan" ||
          printer.capabilities.can_report_material_state) && (
          <PrinterMaterialSyncToggle {...fields} />
        )}
    </PrinterSettingsSection>
  );
}
