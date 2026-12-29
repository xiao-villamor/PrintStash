/** A found printer has to land on the integration and listed model the form offers. */
import { describe, expect, it } from "vitest";

import { aDiscoveredPrinter } from "@/test-support/factories";

import { candidateDetail, candidateName, listedModel, setupKindOf } from "../candidate";

describe("setupKindOf", () => {
  it.each([
    ["moonraker", null, "moonraker"],
    ["moonraker", "creality_k2", "creality_k2"],
    ["octoprint", null, "octoprint"],
    ["prusalink", null, "prusalink"],
    ["bambu_lan", null, "bambu_lan"],
    ["creality_lan", null, "creality_lan"],
    ["ultimaker", null, "ultimaker"],
    ["elegoo_centauri", "elegoo_centauri_carbon", "elegoo_centauri_carbon"],
    ["elegoo_centauri", "elegoo_centauri_carbon_2", "elegoo_centauri_carbon_2"],
  ] as const)("connects %s (%s) as %s", (provider, variant, kind) => {
    expect(setupKindOf(aDiscoveredPrinter({ provider, variant }))).toBe(kind);
  });

  it("refuses a printer no integration connects", () => {
    expect(() =>
      setupKindOf(aDiscoveredPrinter({ provider: "elegoo_centauri", variant: null })),
    ).toThrow("No setup");
  });
});

describe("listedModel", () => {
  it.each([
    ["Bambu Lab P1S", "Bambu Lab P1S"],
    ["Centauri Carbon", "Elegoo Centauri Carbon"],
    ["k1 max", "Creality K1 Max"],
    ["Home-made", ""],
    [null, ""],
  ])("reads %s as %s", (said, listed) => {
    expect(listedModel(said)).toBe(listed);
  });
});

describe("candidate text", () => {
  it("names an anonymous printer after its integration", () => {
    const printer = aDiscoveredPrinter({ provider: "octoprint", name: null });

    expect(candidateName(printer)).toBe("OctoPrint");
  });

  it("shows the model next to the address without its scheme", () => {
    expect(candidateDetail(aDiscoveredPrinter({ model: "Creality K1" }))).toBe(
      "Creality K1 · 192.168.1.50:7125",
    );
  });
});
