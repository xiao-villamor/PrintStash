/**
 * A link such as `#ajuste` is written by hand and shared by address, so the name of a
 * heading may not depend on how its accents were typed or on what follows it.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { findGuideAnchor, guideAnchorId, rehypeGuideAnchors } from "@/lib/guide-anchors";

const heading = (words: string) => ({
  type: "element",
  tagName: "h2",
  properties: {},
  children: [{ type: "text", value: words }],
});
const link = (href: string) => ({ type: "element", tagName: "a", properties: { href } });

function named(...children: ReturnType<typeof heading | typeof link>[]) {
  const tree = { type: "root", children };
  rehypeGuideAnchors()(tree);
  return tree.children.map(({ properties }) => properties);
}

describe("rehypeGuideAnchors", () => {
  it.each([
    { words: "Ajuste", anchor: "ajuste" },
    { words: "Ajuste de la boquilla", anchor: "ajuste-de-la-boquilla" },
    { words: "Calibración", anchor: "calibración" },
    { words: "Calibración".normalize("NFD"), anchor: "calibración" },
    { words: "1. ¿Qué hace?", anchor: "1-qué-hace" },
    { words: "設定", anchor: "設定" },
    { words: "!!!", anchor: "section" },
  ])("names $words as $anchor", ({ words, anchor }) => {
    expect(named(heading(words))).toEqual([{ id: guideAnchorId(anchor) }]);
  });

  it("numbers repeated headings without taking a name already in use", () => {
    expect(named(heading("Ajuste 1"), heading("Ajuste"), heading("Ajuste"))).toEqual(
      ["ajuste-1", "ajuste", "ajuste-2"].map((anchor) => ({ id: guideAnchorId(anchor) })),
    );
  });

  it.each([
    { label: "an encoded accent", href: "#calibraci%C3%B3n" },
    { label: "a missing accent", href: "#calibracion" },
    { label: "another case", href: "#Calibración" },
  ])("resolves a link with $label", ({ href }) => {
    expect(named(link(href), heading("Calibración"))[0]).toEqual({ href: "#calibración" });
  });

  it.each(["#nowhere", "#%E0%A4%A", "https://example.test/#calibración"])(
    "leaves %s as it was written",
    (href) => {
      expect(named(link(href), heading("Calibración"))[0]).toEqual({ href });
    },
  );
});

describe("findGuideAnchor", () => {
  it("prefers the exact name over one that differs by its accent", () => {
    expect(findGuideAnchor("ano", ["año", "ano"])).toBe("ano");
  });
});
