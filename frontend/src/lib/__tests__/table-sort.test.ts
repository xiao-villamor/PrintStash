/** Tables sort by any column, either way, with gaps kept at the bottom. */
// @vitest-environment node
import { setLocale } from "@/lib/locale";
import { describe, expect, it } from "vitest";

import { nextSort, sortRows } from "@/lib/table-sort";

const rows = [
  { name: "Voron", rate: 0.9 },
  { name: "ender", rate: null },
  { name: "Prusa", rate: 0.95 },
  { name: "Bambu", rate: 0.9 },
];

describe("sortRows", () => {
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
