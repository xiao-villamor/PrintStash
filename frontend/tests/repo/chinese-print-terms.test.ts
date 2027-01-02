/** Simplified Chinese keeps one word per printing concept: docs/zh-cn-print-terms.md. */
// @vitest-environment node
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const CATALOGS = [
  "src/locales/zh-CN.json",
  "src/features/slicing/messages/zh-CN.json",
  "src/features/printers/observed/messages/zh-CN.json",
  "src/components/settings/notification-targets/messages/zh-CN.json",
];
const BUILD_PLATE = new Set([
  "Build plate grid",
  "chooseFace",
  "support_on_build_plate_only",
  "volumeHint",
  "fault.wrong_build_plate",
  "viewer.showBed",
  "viewer.hideBed",
]);

function entries(): [string, string][] {
  return CATALOGS.flatMap((path) => {
    const catalog: object = JSON.parse(readFileSync(path, "utf8"));
    return Object.entries(catalog).map(([key, value]): [string, string] => [
      key,
      JSON.stringify(value),
    ]);
  });
}

describe("Chinese print terms", () => {
  it.each([
    ["料卷", "料盘"],
    ["供料口", "料槽"],
    ["供料位", "料槽"],
    ["进料槽", "料槽"],
    ["进料口", "料槽"],
    ["槽位", "料槽"],
    ["打印舱", "机箱"],
    ["打印头", "工具头"],
    ["耗材通道", "工具头"],
  ])("says %s only as %s", (retired) => {
    expect(entries().filter(([, text]) => text.includes(retired))).toEqual([]);
  });

  it("keeps 打印板 for the physical build plate", () => {
    const keys = entries()
      .filter(([, text]) => text.includes("打印板"))
      .map(([key]) => key);
    expect(new Set(keys)).toEqual(BUILD_PLATE);
  });

  it("names LAN Only as the printer's screen does", () => {
    const partial = entries().filter(([, text]) => /仅局域网(?!模式)/.test(text));
    expect(partial).toEqual([]);
  });
});
