/** The address says which part of the fleet a page shows; a broken one shows all of it. */
import { describe, expect, it } from "vitest";

import {
  inFleetScope,
  readFleetScope,
  scopedTargetGroup,
  writeFleetScope,
} from "@/components/fleet-scope";
import { aPrinter } from "@/test-support/factories";

describe("The scope in an address", () => {
  it.each([
    ["printer=35", { printer: "35", group: null }],
    ["printer=unassigned", { printer: "unassigned", group: null }],
    ["group=group:F31-B", { printer: null, group: "group:F31-B" }],
    ["group=ungrouped", { printer: null, group: "ungrouped" }],
    ["printer=0&group=F31-B", { printer: null, group: null }],
    ["printer=nope&group=group:", { printer: null, group: null }],
    ["", { printer: null, group: null }],
  ])("reads %j", (search, scope) => {
    expect(readFleetScope(new URLSearchParams(search))).toEqual(scope);
  });

  it("keeps the rest of the address when it changes", () => {
    const params = new URLSearchParams("tab=queue&printer=35");

    writeFleetScope(params, { printer: null, group: "ungrouped" });

    expect(params.toString()).toBe("tab=queue&group=ungrouped");
  });
});

describe("A printer in the scope", () => {
  const printer = aPrinter({ id: 35, group: " F31-B " });

  it.each([
    [{ printer: null, group: null }, true],
    [{ printer: "35", group: null }, true],
    [{ printer: "3", group: null }, false],
    [{ printer: null, group: "group:F31-B" }, true],
    [{ printer: null, group: "ungrouped" }, false],
    [{ printer: "unassigned", group: null }, true],
  ])("with %j is proposed: %s", (scope, proposed) => {
    expect(inFleetScope(printer, scope)).toBe(proposed);
  });
});

describe("The group a new job may go to", () => {
  const printers = [
    aPrinter({ id: 1, group: null }),
    aPrinter({ id: 2, group: " " }),
    aPrinter({ id: 3, group: " F31-B " }),
  ];

  it.each([
    ["the whole fleet", { printer: null, group: null }, ""],
    [
      "a chosen group, as its printer records it",
      { printer: null, group: "group:F31-B" },
      " F31-B ",
    ],
    ["one printer of a group", { printer: "3", group: "group:F31-B" }, ""],
    ["printers without a group", { printer: null, group: "ungrouped" }, ""],
    ["a group without printers", { printer: null, group: "group:Gone" }, ""],
  ])("for %s", (_label, scope, group) => {
    expect(scopedTargetGroup(printers, scope)).toBe(group);
  });
});
