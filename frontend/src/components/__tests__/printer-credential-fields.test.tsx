/*
 * What a person needs to know before they type a Bambu serial and access code.
 *
 * Status needs only the code. Printing needs two settings on the printer that
 * also cut it off from Bambu's cloud, so the form says both before the printer
 * is added, not after a start is refused.
 */

import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrinterCredentialFields } from "@/components/printer-credential-fields";
import { NO_PRINTER_SECRETS } from "@/components/printer-credentials";
import { useOctoPrintKey } from "@/features/printers/octoprint-key";
import { renderApp } from "@/test-support/render";

function BambuForm({ compact }: { compact: boolean }) {
  const octoprint = useOctoPrintKey("");
  return (
    <PrinterCredentialFields
      setupKind="bambu_lan"
      compact={compact}
      value={NO_PRINTER_SECRETS}
      onChange={() => {}}
      octoprint={octoprint}
      disabled={false}
    />
  );
}

function renderBambu(compact: boolean) {
  renderApp(<BambuForm compact={compact} />);
}

describe("PrinterCredentialFields for Bambu", () => {
  it("says where the serial and the access code are", () => {
    renderBambu(false);
    expect(screen.getByLabelText("Printer serial")).toHaveAccessibleDescription(
      "Shown in the device information on the printer.",
    );
    expect(screen.getByLabelText("LAN access code")).toHaveAccessibleDescription(
      "Shown in the network settings on the printer.",
    );
  });

  it.each([
    { form: "the full form", compact: false },
    { form: "a discovered printer", compact: true },
  ])("says what printing needs and costs in $form", ({ compact }) => {
    renderBambu(compact);
    expect(screen.getByText(/turn on LAN Only and Developer Mode/)).toBeVisible();
    expect(screen.getByText(/Bambu Cloud and Bambu Handy stop working/)).toBeVisible();
  });
});
