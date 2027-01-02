/** Preset JSON is untrusted until its size, keys and scalar values pass the import boundary. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { presetDocument, presetFile, maxPresetBytes } from "../preset-source";

describe("Import boundary", () => {
  it("rejects executable preset content", () => {
    for (const entry of [
      { post_process: "touch result" },
      { before_layer_change_gcode: "M112" },
      { filename_format: "../../benchy" },
      { output_path: "local" },
      { script: "code" },
      { host: "https://printer.invalid/command" },
      { settings: { postProcess: "cmd" } },
      { extra: ["C:\\printer\\start.cmd"] },
      { inherits: "/home/user/default.json" },
    ]) {
      expect(() =>
        presetDocument(JSON.stringify({ type: "process", name: "Draft", ...entry })),
      ).toThrow("presetUnsafe");
    }
  });
  it("rejects ambiguous JSON documents", () => {
    for (const raw of [
      "null",
      "[]",
      "invalid",
      "{",
      '{"type":"process","type":"filament"}',
      '{"name":"X","na\\u006de":"Y"}',
      '{"settings":{"wall_loops":2,"wall_loops":4}}',
      '{"settings":{"__proto__":{}}}',
      '{"prototype":"x"}',
      '{"nested":{"nested":{"nested":{"nested":{}}}}}',
      JSON.stringify({ big: "日".repeat(maxPresetBytes / 2) }),
    ])
      expect(() => presetDocument(raw)).toThrow(/preset(?:Invalid|Unsafe|Size)/);
    expect(
      presetDocument('{"name":"Printer {Draft}","settings":{"key":1},"inherits":{"key":2}}'),
    ).toEqual({ name: "Printer {Draft}", settings: { key: 1 }, inherits: { key: 2 } });
  });
  it("checks the file budget before reading JSON", async () => {
    await expect(
      presetFile(new File(["x".repeat(maxPresetBytes + 1)], "preset.json")),
    ).rejects.toThrow("presetSize");
    await expect(presetFile(new File([new Uint8Array([0xc3, 0x28])], "bad.json"))).rejects.toThrow(
      "presetInvalid",
    );
    await expect(presetFile(new File(["{}"], "script.py"))).rejects.toThrow("presetInvalid");
    await expect(presetFile(new File(["\ufeff{}"], "preset.JSON"))).resolves.toBe("{}");
  });
});
