import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Input, inputClasses } from "@/components/ui/input";
import { useAuth } from "@/lib/auth-context";
import { uiText } from "@/lib/locale";
import {
  MONITOR_PASSWORD_PATTERN,
  interchangeableSetups,
  isMonitoringOnly,
  monitoringUrlField,
  providerAddress,
  providerCredential,
  providerLabel,
} from "@/lib/printer-providers";
import type { PrinterRead } from "@/types";
import {
  PrinterSettingField,
  PrinterSettingsSection,
  PrinterSettingToggle,
} from "./printer-settings-layout";
import {
  PrinterMaterialSyncToggle,
  type PrinterSettingsSectionProps,
} from "./printer-settings-sections";

const NON_BLANK = String.raw`.*\S.*`;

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
  const { printer, draft, edit, compact } = fields;
  const { user } = useAuth();
  const flashforge = printer.provider === "flashforge";
  const monitoring = monitoringUrlField(printer.provider, draft.address);
  const restricted = monitoring !== undefined && !user?.is_superuser;
  const disabled = fields.disabled || restricted;
  const hintId = useId();
  return (
    <PrinterSettingsSection
      compact={compact}
      columns
      id="connection"
      title={uiText("Connection")}
      description={
        isMonitoringOnly(printer)
          ? `${providerLabel(printer)} · ${uiText("Read-only")}`
          : providerLabel(printer)
      }
      action={
        !compact &&
        onDiagnostics && (
          <Button size="xs" variant="outline" type="button" onClick={onDiagnostics}>
            {uiText("Connection checks")}
          </Button>
        )
      }
    >
      {restricted && (
        <p className="col-span-full text-xs text-muted-foreground">
          {uiText("Only a PrintStash administrator can change this connection.")}
        </p>
      )}
      <PrinterSetupField {...fields} />
      <PrinterSettingField
        compact={compact}
        label={monitoring || hasUrl(printer) ? "URL" : uiText("Host or IP")}
        htmlFor="printer-edit-address"
      >
        <Input
          id="printer-edit-address"
          ref={(input) => input?.setCustomValidity(monitoring?.problem ?? "")}
          placeholder={monitoring?.placeholder}
          value={draft.address}
          onChange={(e) => edit({ address: e.target.value })}
          required
          disabled={disabled}
        />
      </PrinterSettingField>
      {(printer.provider === "bambu_lan" || flashforge) && (
        <PrinterSettingField
          compact={compact}
          label={uiText("Printer serial")}
          htmlFor="printer-edit-serial"
        >
          <Input
            id="printer-edit-serial"
            pattern={flashforge ? NON_BLANK : undefined}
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
      <PrinterCredentialFields {...fields} disabled={disabled} restricted={restricted} />
      {!compact &&
        (printer.provider === "moonraker" ||
          printer.provider === "bambu_lan" ||
          printer.capabilities.can_report_material_state) && (
          <PrinterMaterialSyncToggle {...fields} />
        )}
    </PrinterSettingsSection>
  );
}

function PrinterSetupField({
  printer,
  draft,
  edit,
  compact,
  disabled,
}: PrinterSettingsSectionProps) {
  const hintId = useId();
  const { user } = useAuth();
  const setups = interchangeableSetups(printer.provider);
  if (setups.length === 0) return null;
  const administrator = Boolean(user?.is_superuser);
  return (
    <PrinterSettingField
      compact={compact}
      label={uiText("Integration")}
      htmlFor="printer-edit-setup"
      hint={uiText(administrator ? "Print history is kept" : "Administrators only")}
      hintId={hintId}
    >
      <select
        id="printer-edit-setup"
        className={inputClasses}
        value={draft.variant ?? ""}
        aria-describedby={compact ? hintId : undefined}
        disabled={disabled || !administrator}
        onChange={({ target }) => {
          const chosen = setups.find(({ variant }) => (variant ?? "") === target.value);
          if (chosen) edit({ variant: chosen.variant });
        }}
      >
        {setups.map(({ variant, label }) => (
          <option key={label} value={variant ?? ""}>
            {label}
          </option>
        ))}
      </select>
    </PrinterSettingField>
  );
}

function PrinterCredentialFields({
  printer,
  draft,
  edit,
  compact,
  disabled,
  restricted,
}: PrinterSettingsSectionProps & { restricted: boolean }) {
  const hintId = useId();
  const flashforge = printer.provider === "flashforge";
  const credential = providerCredential(printer);
  if (!credential) return null;
  const missingCode = isMonitoringOnly(printer) && !credential.configured;
  const needsCredential = missingCode && (flashforge || printer.provider === "raise3d");
  const connectionChanged =
    draft.address.trim() !== providerAddress(printer) ||
    (flashforge && draft.serial.trim() !== (printer.flashforge_serial ?? ""));
  return (
    <>
      <PrinterSettingField
        compact={compact}
        label={credential.label}
        htmlFor="printer-edit-secret"
        hint={
          missingCode || draft.secret === null
            ? undefined
            : uiText("Leave blank to keep current value")
        }
        hintId={`${hintId}-secret`}
      >
        <Input
          id="printer-edit-secret"
          pattern={
            printer.provider === "duet" || printer.provider === "raise3d"
              ? MONITOR_PASSWORD_PATTERN
              : flashforge
                ? NON_BLANK
                : undefined
          }
          type="password"
          autoComplete="new-password"
          value={draft.secret ?? ""}
          aria-describedby={
            needsCredential && !restricted
              ? `${hintId}-recovery`
              : compact && !missingCode && draft.secret !== null
                ? `${hintId}-secret`
                : undefined
          }
          onChange={(e) => edit({ secret: e.target.value })}
          placeholder={uiText(
            missingCode || draft.secret === null ? "Not configured" : "Unchanged",
          )}
          required={Boolean(needsCredential && connectionChanged)}
          disabled={disabled || draft.secret === null}
        />
      </PrinterSettingField>
      {needsCredential && !restricted && (
        <p id={`${hintId}-recovery`} className="col-span-full text-xs text-muted-foreground">
          {flashforge
            ? uiText("Enter the check code to reconnect.")
            : uiText("Enter the API password to reconnect.")}
        </p>
      )}
      {printer.provider === "duet" && credential.configured && !restricted && (
        <div className="col-span-full">
          <PrinterSettingToggle
            compact={compact}
            title={uiText("Remove saved password")}
            description={uiText("Save changes to connect without a password.")}
            checked={draft.secret === null}
            onChange={(remove) => edit({ secret: remove ? null : "" })}
            disabled={disabled || Boolean(draft.secret)}
          />
        </div>
      )}
    </>
  );
}
