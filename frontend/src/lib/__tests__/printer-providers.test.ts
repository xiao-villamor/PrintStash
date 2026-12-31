/*
 * The catalog that turns "which printer do you have?" into a transport.
 *
 * A setup *kind* is what the user picks in the add-printer form; a *provider* is
 * the protocol that actually talks to the machine, and the two are not one to one:
 * an Elegoo Neptune is Moonraker underneath, and the two Centauri models share a
 * provider but not a variant. Those are exactly the mappings a reader gets wrong
 * from the names alone, and getting one wrong builds a client for the wrong
 * protocol — which surfaces as a printer that never connects, not as a
 * configuration error anyone can see.
 *
 * So the catalog is pinned rather than sampled. Renaming a kind or remapping a
 * transport changes what an existing form submission means, and the coverage row
 * catches the other direction: a supported provider with no setup option is a
 * printer nobody can add, with nothing anywhere saying so.
 */
// @vitest-environment node

import { afterEach, describe, expect, it } from "vitest";
import { setLocale } from "@/lib/locale";

import type { PrinterProvider } from "@/types";
import type { PrinterVariant } from "@/types/printers";

import {
  PRINTER_SETUP_OPTIONS,
  monitoringUrlField,
  providerAddress,
  providerLabel,
  setupProviderFields,
  type PrinterSetupKind,
} from "../printer-providers";

/**
 * One frozen row of the public setup catalog: the setup kind a user picks, the label
 * shown in the picker, the transport it maps to, and the label a printer on that
 * transport displays.
 */
type SetupCatalogRow = readonly [
  kind: PrinterSetupKind,
  setupLabel: string,
  provider: PrinterProvider,
  variant: PrinterVariant | null,
  displayLabel: string,
];

const EXPECTED_SETUP_CATALOG: readonly SetupCatalogRow[] = [
  ["moonraker", "Moonraker / Klipper", "moonraker", null, "Moonraker"],
  [
    "anycubic_rinkhals",
    "Anycubic with Rinkhals",
    "moonraker",
    "anycubic_rinkhals",
    "Anycubic with Rinkhals",
  ],
  ["bambu_lan", "Bambu LAN", "bambu_lan", null, "Bambu LAN"],
  ["creality_k2", "Creality K2 family", "moonraker", "creality_k2", "Creality K2 family"],
  ["creality_lan", "Creality LAN", "creality_lan", null, "Creality LAN"],
  ["duet", "Duet 3 SBC", "duet", null, "Duet 3 SBC"],
  [
    "elegoo_centauri_carbon",
    "Elegoo Centauri Carbon",
    "elegoo_centauri",
    "elegoo_centauri_carbon",
    "Elegoo Centauri Carbon",
  ],
  [
    "elegoo_centauri_carbon_2",
    "Elegoo Centauri Carbon 2",
    "elegoo_centauri",
    "elegoo_centauri_carbon_2",
    "Elegoo Centauri Carbon 2",
  ],
  [
    "elegoo_neptune4",
    "Elegoo Neptune 4 family",
    "moonraker",
    "elegoo_neptune4",
    "Elegoo Neptune 4 / Moonraker",
  ],
  ["flashforge", "Flashforge", "flashforge", null, "Flashforge"],
  ["octoprint", "OctoPrint", "octoprint", null, "OctoPrint"],
  ["prusalink", "PrusaLink", "prusalink", null, "PrusaLink"],
  ["qidi", "QIDI", "moonraker", "qidi", "QIDI"],
  ["raise3d", "Raise3D", "raise3d", null, "Raise3D"],
  ["ratrig_ratos", "RatRig with RatOS", "moonraker", "ratrig_ratos", "RatRig with RatOS"],
  ["snapmaker_u1", "Snapmaker U1", "moonraker", "snapmaker_u1", "Snapmaker U1"],
  [
    "sovol_sv06_ace",
    "Sovol SV06 ACE family",
    "moonraker",
    "sovol_sv06_ace",
    "Sovol SV06 ACE family",
  ],
  ["sovol_sv08", "Sovol SV08 family", "moonraker", "sovol_sv08", "Sovol SV08 family"],
  ["sovol_zero", "Sovol Zero", "moonraker", "sovol_zero", "Sovol Zero"],
  ["ultimaker", "UltiMaker", "ultimaker", null, "UltiMaker"],
  [
    "voron_moonraker",
    "Voron with Moonraker",
    "moonraker",
    "voron_moonraker",
    "Voron with Moonraker",
  ],
];

describe("setupProviderFields", () => {
  it("maps the Elegoo Neptune preset onto the Moonraker transport", () => {
    expect(setupProviderFields("elegoo_neptune4")).toEqual({
      provider: "moonraker",
      provider_variant: "elegoo_neptune4",
    });
  });

  it("maps the first Centauri onto its own provider variant", () => {
    expect(setupProviderFields("elegoo_centauri_carbon")).toEqual({
      provider: "elegoo_centauri",
      provider_variant: "elegoo_centauri_carbon",
    });
  });

  it("maps the second Centauri onto a variant of its own", () => {
    // The two Centauri models share a provider, so a single variant for both would
    // build the right client and then talk to it in the wrong dialect.
    expect(setupProviderFields("elegoo_centauri_carbon_2")).toEqual({
      provider: "elegoo_centauri",
      provider_variant: "elegoo_centauri_carbon_2",
    });
  });
});

describe("providerLabel", () => {
  it("labels a printer by its transport when it has no variant", () => {
    expect(providerLabel({ provider: "prusalink", provider_variant: null })).toBe("PrusaLink");
  });

  it.each(EXPECTED_SETUP_CATALOG)(
    "keeps the display label for %s stable",
    (_kind, _setupLabel, provider, variant, displayLabel) => {
      expect(providerLabel({ provider, provider_variant: variant })).toBe(displayLabel);
    },
  );
});

describe("providerAddress", () => {
  it("reads the address out of the field its transport uses", () => {
    expect(
      providerAddress({
        provider: "prusalink",
        moonraker_url: "",
        bambu_host: null,
        prusalink_url: "http://mk4.local",
        elegoo_centauri_host: null,
        octoprint_url: null,
      }),
    ).toBe("http://mk4.local");
  });
});

describe("PRINTER_SETUP_OPTIONS", () => {
  afterEach(() => setLocale("en"));

  it.each([
    ["en", "Elegoo Neptune 4 family"],
    ["es", "Serie Elegoo Neptune 4"],
    ["de", "Elegoo Neptune 4-Serie"],
    ["fr", "Gamme Elegoo Neptune 4"],
    ["ja", "Elegoo Neptune 4シリーズ"],
    ["zh-CN", "Elegoo Neptune 4 系列"],
  ] as const)("names the Neptune family in %s", (locale, expected) => {
    setLocale(locale);
    expect(PRINTER_SETUP_OPTIONS.find((option) => option.value === "elegoo_neptune4")?.label).toBe(
      expected,
    );
  });

  it("keeps setup kinds, labels, and transport mappings stable", () => {
    expect(
      PRINTER_SETUP_OPTIONS.map(({ value, label }) => {
        const fields = setupProviderFields(value);
        return [value, label, fields.provider, fields.provider_variant ?? null];
      }),
    ).toEqual(EXPECTED_SETUP_CATALOG.map((entry) => entry.slice(0, 4)));
  });

  it("keeps every direct provider represented by a setup option", () => {
    const providers = [
      "moonraker",
      "bambu_lan",
      "prusalink",
      "elegoo_centauri",
      "octoprint",
      "flashforge",
      "creality_lan",
      "duet",
      "ultimaker",
      "raise3d",
    ] satisfies PrinterProvider[];

    const mappedProviders = new Set(
      PRINTER_SETUP_OPTIONS.map(({ value }) => setupProviderFields(value).provider),
    );

    expect(mappedProviders).toEqual(new Set(providers));
  });
});

describe("monitoringUrlField", () => {
  it.each([
    { provider: "creality_lan", value: "ws://printer:1" },
    { provider: "creality_lan", value: "ws://192.168.1.50:80/" },
    { provider: "creality_lan", value: " ws://[::1]:65535 " },
    { provider: "duet", value: "http://duet.local" },
    { provider: "ultimaker", value: "https://[::1]:8443/" },
    { provider: "raise3d", value: "http://printer.local:10800" },
    { provider: "flashforge", value: "https://[::1]:8443/" },
    { provider: "flashforge", value: "http://printer.local:27700" },
    { provider: "flashforge", value: "https://printer.local" },
    { provider: "duet", value: "http://" + "a".repeat(505) },
    { provider: "duet", value: "https://[::1]:8443/" },
  ] as const)("accepts $provider origin $value", ({ provider, value }) => {
    expect(monitoringUrlField(provider, value)?.problem).toBe("");
  });

  it.each([
    ...[
      "  ",
      "ws://printer",
      "ws://printer:0",
      "ws://printer:000",
      "ws://printer:65536",
      "ws://:9999",
      "wss://printer:9999",
      "http://printer:9999",
      "ws://user@printer:9999",
      "ws://printer:9999/status",
      "ws://printer:9999?",
      "ws://printer:9999#state",
      "ws://printer:9999/..",
    ].map((value) => ({
      provider: "creality_lan" as const,
      value,
      example: "ws://192.168.1.50:9999",
    })),
    {
      provider: "raise3d" as const,
      value: "http://user:pass@printer",
      example: "http://192.168.1.50:10800",
    },
    { provider: "ultimaker" as const, value: "ws://printer", example: "http://192.168.1.50" },
    ...[
      " ",
      "printer",
      "ws://printer:9999",
      "http://user:pass@printer",
      "https://printer/path",
      "http://printer#",
      "https://printer?token=secret",
      "http://printer/..",
      "http://printer:65536",
      "http://printer:",
      "http:///printer",
      "http://printer\\status",
      "http://%70rinter",
      "http://printer:0",
      "http://" + "a".repeat(506),
    ].map((value) => ({ provider: "duet" as const, value, example: "http://192.168.1.50" })),
  ])("rejects $provider address $value", ({ provider, value, example }) => {
    expect(monitoringUrlField(provider, value)?.problem).toBe(`Enter an address like ${example}`);
  });
});
