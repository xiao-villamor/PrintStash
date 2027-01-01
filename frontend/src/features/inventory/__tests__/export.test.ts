/** Exported spool metadata remains one cell even in spreadsheets that evaluate formulas. */
import { describe, expect, it } from "vitest";
import { aLocalSpool } from "@/test-support/factories";
import { inventoryCsv } from "../export";

describe("inventoryCsv", () => {
  it("escapes spreadsheet cells on archived rolls", () => {
    const csv = inventoryCsv([
      aLocalSpool({ name: 'Blue, "silk"', vendor: " =1+1", location: "@shelf", archived: true }),
    ]);
    expect(csv).toContain(
      '"Blue, ""silk""","PLA","\' =1+1","0000FF","\'@shelf",1000,1000,200,true',
    );
  });
});
