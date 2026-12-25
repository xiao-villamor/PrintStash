import { useEffect, useId } from "react";
import { useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { printerProfilesOptions, subscribeToPrinterProfileChanges } from "@/lib/queries/profiles";
import type { PrinterProfileRead } from "@/types";
import { PrinterSettingField, PrinterSettingsSection } from "./printer-settings-layout";
import type { PrinterSettingsSectionProps } from "./printer-settings-sections";

function usePrinterProfiles() {
  const profiles = useQuery({ ...printerProfilesOptions(), refetchOnWindowFocus: "always" });
  const { refetch } = profiles;
  useEffect(() => subscribeToPrinterProfileChanges(() => void refetch()), [refetch]);
  return profiles;
}

function profileHelp(
  profiles: ReturnType<typeof usePrinterProfiles>,
  assigned: PrinterProfileRead | undefined,
) {
  if (profiles.isError) return uiText("Could not load printer profiles.");
  if (profiles.isPending) return uiText("Checking…");
  if (profiles.data.length === 0) return uiText("Create a printer profile to assign it here.");
  if (!assigned) return uiText("Choose a saved printer profile for machine cost tracking.");
  return assigned.expenses
    ? uiText("This profile supplies machine costs for new prints.")
    : uiText("Add operating costs to this profile to start tracking machine costs.");
}

/**
 * Which profile prices this machine's prints. "Manage profiles" opens another browser tab,
 * so the list is read again when a profile changes there or this window regains focus.
 */
export function PrinterCostingSection({
  draft: { costProfile },
  edit,
  compact,
  disabled,
}: Omit<PrinterSettingsSectionProps, "printer">) {
  const helpId = useId();
  const profiles = usePrinterProfiles();
  const catalog = profiles.data ?? [];
  const priced = catalog.filter((profile) => profile.expenses != null);
  const unpriced = catalog.filter((profile) => profile.expenses == null);
  const assigned = catalog.find((profile) => profile.id === costProfile);
  return (
    <PrinterSettingsSection
      compact={compact}
      id="costing"
      title={uiText("Print costing")}
      description={uiText("Used to estimate production cost for prints on this machine.")}
    >
      <div className="col-span-full grid items-start gap-3 sm:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0 space-y-2">
          <PrinterSettingField compact={compact} label={uiText("Cost profile")}>
            <select
              className={inputClasses}
              value={costProfile ?? ""}
              disabled={disabled || profiles.isPending || profiles.isError}
              aria-describedby={helpId}
              onChange={(event) =>
                edit({ costProfile: event.target.value ? Number(event.target.value) : null })
              }
            >
              <option value="">{uiText("No cost profile")}</option>
              {costProfile != null && !assigned && (
                <option value={costProfile}>
                  {profiles.isSuccess ? uiText("Profile no longer available") : uiText("Checking…")}
                </option>
              )}
              {priced.length > 0 && (
                <optgroup label={uiText("Operating costs configured")}>
                  {priced.map((profile) => (
                    <option key={profile.id} value={profile.id}>
                      {profile.name}
                    </option>
                  ))}
                </optgroup>
              )}
              {unpriced.length > 0 && (
                <optgroup label={uiText("Operating costs missing")}>
                  {unpriced.map((profile) => (
                    <option key={profile.id} value={profile.id}>
                      {profile.name}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </PrinterSettingField>
          <p
            id={helpId}
            role={profiles.isError ? "alert" : undefined}
            className="max-w-prose text-xs text-muted-foreground"
          >
            {profileHelp(profiles, assigned)}
          </p>
        </div>
        <Button asChild size="sm" variant="outline" className="h-9 justify-self-start sm:mt-6">
          <Link
            href={
              assigned ? `/profiles?tab=printers&profile=${assigned.id}` : "/profiles?tab=printers"
            }
            target="_blank"
            rel="noreferrer"
          >
            {uiText("Manage profiles")}
          </Link>
        </Button>
      </div>
    </PrinterSettingsSection>
  );
}
