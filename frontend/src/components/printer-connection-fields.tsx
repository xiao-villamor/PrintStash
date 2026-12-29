import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import {
  MONITOR_PASSWORD_PATTERN,
  monitoringUrlField,
  type setupProviderFields,
} from "@/lib/printer-providers";
import type { PrinterCreate } from "@/types";

export type MonitorCredentials = Pick<
  PrinterCreate,
  "flashforge_serial" | "flashforge_check_code" | "duet_password" | "raise3d_password"
>;

function looksLikePrinterAddress(value: string): boolean {
  const rest = value.trim().replace(/^[a-z][a-z0-9+.-]*:\/\//i, "");
  return /^[a-z0-9]([a-z0-9._-]*[a-z0-9])?(:\d{1,5})?(\/\S*)?$/i.test(rest);
}

function printerAddressField({
  provider,
  provider_variant,
}: ReturnType<typeof setupProviderFields>) {
  switch (provider) {
    case "prusalink":
      return { label: uiText("PrusaLink URL"), placeholder: "http://192.168.1.50" };
    case "octoprint":
      return { label: uiText("OctoPrint URL"), placeholder: "http://192.168.1.50" };
    case "moonraker":
      return {
        label:
          provider_variant === "elegoo_neptune4" ? uiText("Printer URL") : uiText("Moonraker URL"),
        placeholder: "http://192.168.1.50:7125",
      };
    default:
      return { label: uiText("Printer host or IP"), placeholder: "192.168.1.50" };
  }
}

export function PrinterConnectionFields({
  setup,
  url,
  setUrl,
  onUrlSettled,
  credentials,
  setCredentials,
}: {
  setup: ReturnType<typeof setupProviderFields>;
  url: string;
  setUrl: (url: string) => void;
  onUrlSettled: () => void;
  credentials: MonitorCredentials;
  setCredentials: (credentials: MonitorCredentials) => void;
}) {
  const monitoring = monitoringUrlField(setup.provider, url);
  const address = monitoring ?? printerAddressField(setup);
  const addressId = monitoring?.id ?? "printer-address";
  const addressProblem =
    monitoring?.problem ??
    (url.trim() !== "" && !looksLikePrinterAddress(url)
      ? uiText("Enter an address like http://192.168.1.20:7125")
      : "");
  return (
    <>
      <FormField
        key={addressId}
        htmlFor={addressId}
        label={address.label}
        hint={
          setup.provider === "flashforge"
            ? uiText("Monitoring only. Use the printer’s IP address with HTTP and port 8898.")
            : uiText(
                "Use the printer's IP address. A name ending in .local works only when PrintStash runs directly on your network.",
              )
        }
        hintId="printer-address-hint"
      >
        <Input
          id={addressId}
          ref={(input) => input?.setCustomValidity(addressProblem)}
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onBlur={onUrlSettled}
          aria-describedby="printer-address-hint"
          placeholder={address.placeholder}
          required
        />
      </FormField>
      {setup.provider === "flashforge" && (
        <>
          <FormField htmlFor="flashforge-serial" label={uiText("Printer serial")}>
            <Input
              id="flashforge-serial"
              value={credentials.flashforge_serial ?? ""}
              onChange={(e) =>
                setCredentials({ ...credentials, flashforge_serial: e.target.value })
              }
              pattern=".*\S.*"
              required
            />
          </FormField>
          <FormField htmlFor="flashforge-check-code" label={uiText("Check code")}>
            <Input
              id="flashforge-check-code"
              type="password"
              autoComplete="new-password"
              value={credentials.flashforge_check_code ?? ""}
              onChange={(e) =>
                setCredentials({ ...credentials, flashforge_check_code: e.target.value })
              }
              pattern=".*\S.*"
              required
            />
          </FormField>
        </>
      )}
      {setup.provider === "raise3d" && (
        <FormField htmlFor="raise3d-password" label={uiText("Raise3D password")}>
          <Input
            id="raise3d-password"
            pattern={MONITOR_PASSWORD_PATTERN}
            type="password"
            autoComplete="new-password"
            value={credentials.raise3d_password ?? ""}
            onChange={(e) => setCredentials({ ...credentials, raise3d_password: e.target.value })}
            required
          />
        </FormField>
      )}
      {setup.provider === "duet" && (
        <FormField htmlFor="duet-password" label={uiText("Duet password")} optional>
          <Input
            id="duet-password"
            pattern={MONITOR_PASSWORD_PATTERN}
            type="password"
            autoComplete="new-password"
            value={credentials.duet_password ?? ""}
            onChange={(e) => setCredentials({ ...credentials, duet_password: e.target.value })}
          />
        </FormField>
      )}
    </>
  );
}
