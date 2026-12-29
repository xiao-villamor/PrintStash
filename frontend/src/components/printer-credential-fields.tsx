import { useId } from "react";
import type { PrinterSecrets } from "@/components/printer-credentials";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { OctoPrintKeyField, type OctoPrintKey } from "@/features/printers/octoprint-key";
import { uiText } from "@/lib/locale";
import { setupProviderFields, type PrinterSetupKind } from "@/lib/printer-providers";

interface SecretFields {
  value: PrinterSecrets;
  onChange: (value: PrinterSecrets) => void;
}

function MoonrakerKeyField({
  setupKind,
  value,
  onChange,
}: SecretFields & { setupKind: PrinterSetupKind }) {
  return (
    <FormField
      htmlFor="moonraker-api-key"
      label={
        <>
          {setupKind === "elegoo_neptune4" ? uiText("API key") : uiText("Moonraker API key")}{" "}
          <span className="font-normal normal-case tracking-normal opacity-60">
            {uiText("(optional)")}
          </span>
        </>
      }
    >
      <Input
        id="moonraker-api-key"
        type="password"
        value={value.moonrakerKey}
        onChange={(e) => onChange({ ...value, moonrakerKey: e.target.value })}
        placeholder={uiText("Leave blank if auth is disabled")}
      />
    </FormField>
  );
}

function BambuFields({ compact, value, onChange }: SecretFields & { compact: boolean }) {
  const id = useId();
  return (
    <>
      {!compact && (
        <FormField
          htmlFor="bambu-serial"
          label={uiText("Printer serial")}
          hintId={`${id}-serial-hint`}
          hint={uiText("bambuSetup.serialHint")}
        >
          <Input
            id="bambu-serial"
            aria-describedby={`${id}-serial-hint`}
            value={value.bambuSerial}
            onChange={(e) => onChange({ ...value, bambuSerial: e.target.value })}
            required
          />
        </FormField>
      )}
      <FormField
        htmlFor="bambu-access-code"
        label={uiText("LAN access code")}
        hintId={`${id}-code-hint`}
        hint={uiText("bambuSetup.codeHint")}
      >
        <Input
          id="bambu-access-code"
          aria-describedby={`${id}-code-hint`}
          type="password"
          value={value.bambuAccessCode}
          onChange={(e) => onChange({ ...value, bambuAccessCode: e.target.value })}
          required
        />
      </FormField>
      <div className="space-y-1 text-xs text-muted-foreground">
        <p>{uiText("bambuSetup.developerMode")}</p>
        <p>{uiText("bambuSetup.cloudCost")}</p>
      </div>
    </>
  );
}

function PrusaLinkFields({ value, onChange }: SecretFields) {
  return (
    <>
      <FormField htmlFor="prusalink-auth" label={uiText("Authentication")}>
        <select
          id="prusalink-auth"
          value={value.prusaAuthMode}
          onChange={(e) =>
            onChange({
              ...value,
              prusaAuthMode: e.target.value === "api_key" ? "api_key" : "digest",
              prusaSecret: "",
            })
          }
          className={inputClasses}
        >
          <option value="digest">{uiText("Username and password (recommended)")}</option>
          <option value="api_key">{uiText("Legacy API key")}</option>
        </select>
      </FormField>
      {value.prusaAuthMode === "digest" && (
        <FormField htmlFor="prusalink-username" label={uiText("Username")}>
          <Input
            id="prusalink-username"
            value={value.prusaUsername}
            onChange={(e) => onChange({ ...value, prusaUsername: e.target.value })}
            required
          />
        </FormField>
      )}
      <FormField
        htmlFor="prusalink-secret"
        label={value.prusaAuthMode === "digest" ? uiText("Password") : uiText("API key")}
      >
        <Input
          id="prusalink-secret"
          type="password"
          value={value.prusaSecret}
          onChange={(e) => onChange({ ...value, prusaSecret: e.target.value })}
          required
        />
      </FormField>
    </>
  );
}

export function PrinterCredentialFields({
  setupKind,
  compact,
  value,
  onChange,
  octoprint,
  disabled,
}: SecretFields & {
  setupKind: PrinterSetupKind;
  compact: boolean;
  octoprint: OctoPrintKey;
  disabled: boolean;
}) {
  const id = useId();
  const { provider } = setupProviderFields(setupKind);
  return (
    <>
      {provider === "moonraker" && (
        <MoonrakerKeyField setupKind={setupKind} value={value} onChange={onChange} />
      )}
      {provider === "bambu_lan" && (
        <BambuFields compact={compact} value={value} onChange={onChange} />
      )}
      {provider === "prusalink" && <PrusaLinkFields value={value} onChange={onChange} />}
      {provider === "octoprint" && (
        <OctoPrintKeyField
          octoprint={octoprint}
          apiKey={value.octoprintApiKey}
          onApiKeyChange={(octoprintApiKey) => onChange({ ...value, octoprintApiKey })}
          disabled={disabled}
        />
      )}
      {setupKind === "elegoo_centauri_carbon" && !compact && (
        <FormField
          htmlFor="centauri-mainboard-id"
          label={
            <>
              {uiText("Mainboard ID")}{" "}
              <span className="font-normal normal-case tracking-normal opacity-60">
                {uiText("(recommended)")}
              </span>
            </>
          }
          hintId={`${id}-mainboard-hint`}
          hint={uiText("Needed for reliable printer commands while idle, paused, or errored.")}
        >
          <Input
            id="centauri-mainboard-id"
            aria-describedby={`${id}-mainboard-hint`}
            value={value.centauriMainboardId}
            onChange={(e) => onChange({ ...value, centauriMainboardId: e.target.value })}
            placeholder={uiText("From printer discovery or diagnostics")}
          />
        </FormField>
      )}
      {setupKind === "elegoo_centauri_carbon_2" && (
        <>
          <div className="text-xs text-warning">
            {uiText("Enable LAN Only in printer network settings before connecting.")}
          </div>
          <FormField htmlFor="centauri-access-code" label={uiText("Printer access code")}>
            <Input
              id="centauri-access-code"
              type="password"
              value={value.centauriAccessCode}
              onChange={(e) => onChange({ ...value, centauriAccessCode: e.target.value })}
              required
            />
          </FormField>
        </>
      )}
    </>
  );
}
