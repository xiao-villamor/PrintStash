/** A picked file is parsed as JSON or refused; it is never sent on as text. */
import { describe, expect, it } from "vitest";
import { readJsonFile, UnreadableJsonFile } from "@/lib/json-file";

const file = (content: string) => new File([content], "layout.json");

describe("readJsonFile", () => {
  it("returns the document", async () => {
    await expect(readJsonFile(file('{"version":1}'))).resolves.toEqual({ version: 1 });
  });

  it("accepts a file at the size limit", async () => {
    const content = `"${"a".repeat(999_998)}"`;

    await expect(readJsonFile(file(content))).resolves.toHaveLength(999_998);
  });

  it("refuses a file over the size limit", async () => {
    const content = `"${"a".repeat(999_999)}"`;

    await expect(readJsonFile(file(content))).rejects.toBeInstanceOf(UnreadableJsonFile);
  });

  it("refuses text that is not JSON", async () => {
    await expect(readJsonFile(file("{"))).rejects.toBeInstanceOf(UnreadableJsonFile);
  });
});
