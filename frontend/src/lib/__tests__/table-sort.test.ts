/** Tables sort by any column, either way, with gaps kept at the bottom. */
// @vitest-environment node
import { setLocale } from "@/lib/locale";
import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { holds } from "@/test-support/properties";

import { nextSort, sortRows } from "@/lib/table-sort";

const rows = [
  { name: "Voron", rate: 0.9 },
  { name: "ender", rate: null },
  { name: "Prusa", rate: 0.95 },
  { name: "Bambu", rate: 0.9 },
];

describe("sortRows", () => {
  it("leaves gaps last in either direction without losing a row", async () => {
    const value = fc.oneof(fc.constant(null), fc.double({ noNaN: true, noDefaultInfinity: true }));
    await holds(
      fc.property(fc.array(value), fc.constantFrom("asc", "desc"), (values, direction) => {
        const figures = values.filter((item) => item !== null).sort((a, b) => a - b);
        const gaps = values.filter((item) => item === null);
        if (direction === "desc") figures.reverse();

        const sorted = sortRows(values, (item) => item, direction);

        expect(sorted.map((item) => (item === null ? null : item + 0))).toEqual(
          [...figures, ...gaps].map((item) => (item === null ? null : item + 0)),
        );
      }),
    );
  });

  it("sorts text rows using Chinese collation", () => {
    setLocale("zh-CN");
    try {
      expect(sortRows(["中", "北"], (name) => name, "asc")).toEqual(["北", "中"]);
    } finally {
      setLocale("en");
    }
  });
  it("orders figures largest first", () => {
    expect(sortRows(rows, (row) => row.rate, "desc").map((row) => row.name)).toEqual([
      "Prusa",
      "Voron",
      "Bambu",
      "ender",
    ]);
  });

  it("keeps rows without a figure last when ascending", () => {
    expect(sortRows(rows, (row) => row.rate, "asc").map((row) => row.name)).toEqual([
      "Voron",
      "Bambu",
      "Prusa",
      "ender",
    ]);
  });

  it("orders names as people read them", () => {
    const names = ["v10", "V9", "v2"].map((name) => ({ name }));

    expect(sortRows(names, (row) => row.name, "asc").map((row) => row.name)).toEqual([
      "v2",
      "V9",
      "v10",
    ]);
  });
});

describe("nextSort", () => {
  it("reverses the column already sorted", () => {
    expect(nextSort({ key: "rate", direction: "desc" }, "rate", "desc")).toEqual({
      key: "rate",
      direction: "asc",
    });
  });

  it("starts a new column from its natural direction", () => {
    expect(nextSort({ key: "rate", direction: "asc" }, "name", "asc")).toEqual({
      key: "name",
      direction: "asc",
    });
  });
});
