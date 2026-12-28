/** What an attachment is, read from its stored kind and file name. */
import { describe, expect, it } from "vitest";

import { attachmentFormat, attachmentType, videoMediaType } from "@/lib/attachment-type";

describe("attachmentType", () => {
  it.each([
    ["markdown", null, "guide", "Markdown"],
    ["pdf", "manual.pdf", "pdf", "PDF"],
    ["other", "PART.JPEG", "image", "JPEG"],
    ["other", "clip.mov", "video", "MOV"],
    ["other", "slices.ctb", "file", "CTB"],
    ["other", "README", "file", "other"],
  ] as const)("reads %s %s as %s", (kind, filename, type, format) => {
    expect(attachmentType({ kind, filename })).toBe(type);
    expect(attachmentFormat({ kind, filename })).toBe(format);
  });
});

describe("videoMediaType", () => {
  it.each([
    ["a.mp4", "video/mp4"],
    ["a.M4V", "video/mp4"],
    ["a.webm", "video/webm"],
    ["a.mov", "video/quicktime"],
    ["a.ogv", "video/ogg"],
    ["a.pdf", null],
    [null, null],
  ])("plays %s as %s", (filename, type) => {
    expect(videoMediaType(filename)).toBe(type);
  });
});
