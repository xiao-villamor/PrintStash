/*
 * UI consistency guards from the 2026-11 UI/UX audit. Each rule is a
 * DESIGN.md rule that drifted; reading the source keeps it from drifting again.
 */
// @vitest-environment node

import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const root = path.resolve(__dirname, "../../src");
const uiPackage = path.resolve(__dirname, "../../packages/ui/src");

function sourceFiles(dir: string, extension = ".tsx"): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "__tests__" ? [] : sourceFiles(full, extension);
    return entry.name.endsWith(extension) ? [full] : [];
  });
}

function offenders(pattern: RegExp): string[] {
  return sourceFiles(root).flatMap((file) => {
    const lines = fs.readFileSync(file, "utf8").split("\n");
    return lines.flatMap((line, i) =>
      pattern.test(line) ? [`${path.relative(root, file)}:${i + 1}`] : [],
    );
  });
}

/**
 * Motion that DESIGN.md forbids in a stylesheet. Times come from a
 * `--duration-*` token of at most 300ms, and no animation repeats forever.
 * Every declaration is read, not only `animation` and `transition`, so a
 * shorthand, a longhand or a custom property cannot carry a raw time.
 */
function motionProblems(css: string): string[] {
  const source = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(["'])(?:\\.|(?!\1).)*\1/g, '""');
  return [...source.matchAll(/(?<![\w-])([\w-]+)\s*:\s*([^;{}]+)(?=[;}])/g)].flatMap(
    ([, property, value]) => {
      const times = [
        ...value.matchAll(/(?<![\w.-])-?(\d*\.?\d+(?:e[+-]?\d+)?)(m?s)(?![\w-])/gi),
      ].map(([, amount, unit]) => Number(amount) * (unit.toLowerCase() === "s" ? 1000 : 1));
      const allowed = property.startsWith("--duration-") ? 300 : 0;
      const endless =
        /^(?:-webkit-)?animation(?:-iteration-count)?$/i.test(property) &&
        /(?<![\w-])infinite(?![\w-])/i.test(value);
      return endless || times.some((time) => time > allowed)
        ? [`${property}: ${value.trim().replace(/\s+/g, " ")}`]
        : [];
    },
  );
}

describe("design consistency", () => {
  it("has no <details>/<summary> disclosure triangles", () => {
    expect(offenders(/<(details|summary)\b/)).toEqual([]);
  });

  it("sizes a label stacked over its control with field-label", () => {
    const stacked =
      /<label\b(?=[^>]*\b(?:space-y-|flex-col|grid gap-))(?![^>]*\b(?:field-label|cursor-action)\b)/g;
    const found = sourceFiles(root).flatMap((file) =>
      [...fs.readFileSync(file, "utf8").matchAll(stacked)].map(
        ({ index }) => `${path.relative(root, file)}@${index}`,
      ),
    );
    expect(found).toEqual([]);
  });

  it("uses the text-field token, not text-[13px]", () => {
    expect(offenders(/text-\[13px\]/)).toEqual([]);
  });

  it("gives every field the same fill and edge", () => {
    const files = [".tsx", ".ts", ".css"].flatMap((extension) => [
      ...sourceFiles(root, extension),
      ...sourceFiles(uiPackage, extension),
    ]);
    const fields = files.flatMap((file) =>
      fs
        .readFileSync(file, "utf8")
        .split("\n")
        .filter((line) => line.includes("bg-field-surface"))
        .map((line) => ({
          file: path.relative(root, file),
          edge: line.includes("border-field-edge"),
        })),
    );
    expect(fields.length).toBeGreaterThan(10);
    expect(fields.filter(({ edge }) => !edge)).toEqual([]);

    const globals = fs.readFileSync(path.resolve(root, "globals.css"), "utf8");
    const dropdown = /\.dropdown-field\)\s*\{[^}]*\}/.exec(globals)?.[0];
    expect(dropdown).toContain("background-color: var(--field-surface)");
    expect(dropdown).toContain("border: 1px solid var(--field-edge)");
  });

  it("uses named z-index layers or local stacking (z-10/z-20), not ad hoc values", () => {
    expect(offenders(/\bz-(30|40|50|60|\[\d+\])\b/)).toEqual([]);
  });

  describe("side stripes", () => {
    const stripe =
      /\bborder-[lrse]-(?:[2-9]|\[)|border-(?:left|right|inline-start|inline-end):\s*[2-9]px|(?:before|after):w-\[[2-9]px\]/;

    it("puts no thick bar on one side of anything but a quotation", () => {
      const striped = [root, uiPackage]
        .flatMap((dir) => [".tsx", ".ts", ".css"].flatMap((ext) => sourceFiles(dir, ext)))
        .flatMap((file) =>
          fs
            .readFileSync(file, "utf8")
            .split("\n")
            .filter((line) => stripe.test(line) && !line.includes("blockquote"))
            .map((line) => `${path.relative(root, file)}: ${line.trim()}`),
        );
      expect(striped).toEqual([]);
    });

    it.each([
      "border-s-2 border-foreground",
      "border-l-[3px]",
      "border-inline-start: 3px solid var(--warning);",
      "before:w-[3px] before:bg-primary",
    ])("recognizes %j", (source) => {
      expect(source).toMatch(stripe);
    });

    it("allows a hairline divider", () => {
      expect("border-l border-border").not.toMatch(stripe);
    });
  });

  it("does not hand-size chrome with arbitrary pixel heights", () => {
    expect(offenders(/\bh-\[(30|34|38|57)px\]/)).toEqual([]);
  });

  it("uses semantic color tokens, not raw Tailwind palette colors", () => {
    expect(
      offenders(
        /\b(?:text|bg|border|ring|fill|stroke|divide|outline)-(?:red|green|amber|blue|emerald|yellow|orange|rose|sky|slate|gray|zinc|neutral|stone)-\d{2,3}\b/,
      ),
    ).toEqual([]);
  });

  it("does not force a menu radius that the floating primitive owns", () => {
    expect(offenders(/contentClassName="[^"]*\brounded(?:-md)?(?=[\s"])/)).toEqual([]);
  });

  it("transitions the property that an entrance or exit moves", () => {
    const moves = /data-\[state=closed\]:-?(?:scale|translate)-/;
    const transitionsTransform = /\btransition-\[[^\]]*\btransform\b/;
    const snapping = [...sourceFiles(root), ...sourceFiles(uiPackage)].filter((file) => {
      const source = fs.readFileSync(file, "utf8");
      return moves.test(source) && transitionsTransform.test(source);
    });
    expect(
      snapping.map((file) => path.relative(root, file)),
      "Tailwind moves `scale` and `translate`, never `transform`",
    ).toEqual([]);
  });

  it("never draws a bordered box with square corners", () => {
    // A class string that borders a box (`border` + a border colour) must also
    // round it: panels 8px (rounded-lg), controls 6px (rounded-md). Popover
    // content is rounded by the floating primitive and is exempt.
    const colour =
      /^border-(?:border|input|border-strong|dashed|dotted|outline-variant|destructive|warning|success|primary)(?:\/\d+)?$/;
    const square: string[] = [];
    for (const file of sourceFiles(root)) {
      const text = fs.readFileSync(file, "utf8");
      for (const match of text.matchAll(/(["`])((?:(?!\1)[^\n])*?)\1/g)) {
        const tokens = match[2].split(/\s+/);
        if (!tokens.includes("border")) continue;
        if (!tokens.some((token) => colour.test(token))) continue;
        if (tokens.some((token) => token.startsWith("rounded") || token.startsWith("[&"))) continue;
        if (tokens.includes("bg-popover") || tokens.includes("border-0")) continue;
        square.push(`${path.relative(root, file)}: ${match[2].slice(0, 80)}`);
      }
    }
    expect(square).toEqual([]);
  });

  it("keeps the Card primitive rounded", () => {
    const card = fs.readFileSync(
      path.resolve(root, "../packages/ui/src/components/card.tsx"),
      "utf8",
    );
    expect(card).toContain("rounded-lg");
    expect(card).not.toContain("rounded-none");
  });

  it("keeps hover visibly different from selection", () => {
    const globals = fs.readFileSync(path.resolve(root, "globals.css"), "utf8");
    expect(offenders(/hover:bg-accent\b/)).toEqual([]);
    const accent = /--accent: ([^;]+);/.exec(globals)?.[1];
    const muted = /--muted: ([^;]+);/.exec(globals)?.[1];
    expect(accent).not.toBe(muted);
  });

  it("rounds every CSS rule that draws a 1px border box", () => {
    // Tag chips take their radius from a later, more specific rule.
    const exempt = new Set([
      ".collection-header-tag",
      ".collection-header-tags .collection-add-tag",
      ".collection-header-tag-input",
    ]);
    const square: string[] = [];
    for (const file of sourceFiles(root, ".css")) {
      const css = fs.readFileSync(file, "utf8");
      for (const rule of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        const selector = rule[1].trim().replace(/\s+/g, " ");
        if (exempt.has(selector)) continue;
        if (
          /(?:^|[;\n])\s*border:\s*1px\s+(?:solid|dashed|dotted)/.test(rule[2]) &&
          !rule[2].includes("radius")
        ) {
          square.push(`${path.relative(root, file)}: ${selector}`);
        }
      }
    }
    expect(square).toEqual([]);
  });

  describe("type scale", () => {
    const files = [root, uiPackage].flatMap((dir) => [
      ...sourceFiles(dir),
      ...sourceFiles(dir, ".ts"),
    ]);
    const stylesheets = [root, uiPackage].flatMap((dir) => sourceFiles(dir, ".css"));
    const found = (pattern: RegExp) =>
      files.flatMap((file) =>
        fs
          .readFileSync(file, "utf8")
          .split("\n")
          .flatMap((line, i) =>
            pattern.test(line) ? [`${path.relative(root, file)}:${i + 1}`] : [],
          ),
      );
    const declarations = (property: string) =>
      stylesheets.flatMap((file) =>
        [
          ...fs
            .readFileSync(file, "utf8")
            .replace(/::first-letter\s*\{[^}]*\}/g, "")
            .matchAll(new RegExp(`(?<![\\w-])${property}:\\s*([^;{}]+)[;}]`, "g")),
        ].map(([, value]) => ({ file: path.relative(root, file), value: value.trim() })),
      );

    it("uses no weight besides regular, medium, semibold", () => {
      expect(
        found(/(?<![\w-])font-(?:thin|extralight|light|bold|extrabold|black|\[\d+\])(?![\w-])/),
      ).toEqual([]);
      expect(
        declarations("font-weight").filter(
          ({ file, value }) =>
            file !== "fonts.css" && /^\d|bold/.test(value) && !/^[456]00$/.test(value),
        ),
      ).toEqual([]);
    });

    it("sets no text below 12px", () => {
      expect(found(/(?<![\w-])text-(?:2xs|3xs)(?![\w-])/)).toEqual([]);
      expect(found(/(?<![\w-])text-\[(?:\d|1[01])(?:\.\d+)?px\]/)).toEqual([]);
      expect(
        declarations("font-size").filter(({ value }) => {
          const size = /^(\d*\.?\d+)(px|rem)$/.exec(value);
          return size !== null && Number(size[1]) * (size[2] === "rem" ? 16 : 1) < 12;
        }),
      ).toEqual([]);
    });

    it("writes capitals only where the value itself is in capitals", () => {
      const initialsOrCodes = new Set([
        "components/settings-nav.tsx",
        "components/settings/user-identity.tsx",
        "components/statistics/cost-dashboard-panel.tsx",
        "features/printers/cost-reports/period-picker.tsx",
      ]);
      expect(
        found(/(?<![\w-])(?<!first-letter:)uppercase(?![\w-])/).filter(
          (hit) => !initialsOrCodes.has(hit.replace(/:\d+$/, "")),
        ),
      ).toEqual([]);
      expect(declarations("text-transform").filter(({ value }) => value === "uppercase")).toEqual(
        [],
      );
    });
  });

  describe("icons", () => {
    const icons = [...sourceFiles(root), ...sourceFiles(uiPackage)].flatMap((file) => {
      const source = fs.readFileSync(file, "utf8");
      const imported = [
        ...source.matchAll(/import\s*\{([^}]*)\}\s*from\s*"lucide-react"/g),
      ].flatMap(([, names]) =>
        names
          .split(",")
          .map((name) => name.trim())
          .filter((name) => name && !name.startsWith("type "))
          .map((name) => {
            const [original, alias = original] = name.split(/\s+as\s+/);
            return { original, alias };
          }),
      );
      return imported.map(({ original, alias }) => ({
        file: path.relative(root, file),
        name: original,
        tags: [...source.matchAll(new RegExp(`<${alias}(?=[\\s/>])[^>]*>`, "g"))].map(
          ([tag]) => tag,
        ),
      }));
    });
    const tags = icons.flatMap(({ file, name, tags }) =>
      tags.map((tag) => ({ use: `${file}: ${name}`, tag })),
    );

    it("reads the icons the app draws", () => {
      expect(tags.length).toBeGreaterThan(300);
    });

    it("gives every icon the same line, whatever its size", () => {
      expect(tags.filter(({ tag }) => /\bstrokeWidth\b/.test(tag)).map(({ use }) => use)).toEqual(
        [],
      );
      const globals = fs.readFileSync(path.resolve(root, "globals.css"), "utf8");
      expect(globals).toMatch(/\.lucide\s*\{[^}]*stroke-width:\s*1\.333px/);
      expect(globals).toMatch(/\.lucide \*\s*\{[^}]*vector-effect:\s*non-scaling-stroke/);
    });

    it("keeps icons at 12, 16 or 20px unless they replace a missing picture", () => {
      const steps = new Set(["3", "4", "5", "6", "8", "10", "12"]);
      expect(
        tags
          .filter(({ tag }) =>
            [...tag.matchAll(/(?<![\w-])(?:size|h|w)-(\d+(?:\.\d+)?)(?![\w-])/g)].some(
              ([, step]) => !steps.has(step),
            ),
          )
          .map(({ use }) => use),
      ).toEqual([]);
    });

    it("uses a single icon per meaning", () => {
      const replaced = new Set(["RotateCw", "ExternalLink", "SquareArrowOutUpRight"]);
      expect(
        icons.filter(({ name }) => replaced.has(name)).map(({ file, name }) => `${file}: ${name}`),
      ).toEqual([]);
    });
  });

  describe("stylesheet motion", () => {
    it("uses duration tokens without endless loops in every stylesheet", () => {
      const problems = [root, path.resolve(root, "../packages/ui/src")]
        .flatMap((dir) => sourceFiles(dir, ".css"))
        .flatMap((file) =>
          motionProblems(fs.readFileSync(file, "utf8")).map(
            (problem) => `${path.relative(root, file)}: ${problem}`,
          ),
        );
      expect(problems).toEqual([]);
    });

    it.each([
      "animation: flow 900ms linear",
      "animation: flow 0.9s linear",
      "animation: flow .9s linear",
      "animation: 9E2MS flow",
      "animation: fade var(--duration-fast), flow 0.9s",
      "animation-duration: 900ms",
      "animation-delay: -0.9s",
      "-webkit-animation: flow 0.9s",
      "transition: opacity 0.9s var(--ease-out)",
      "transition:\n opacity var(--duration-fast),\n transform 900ms",
      "transition-duration: var(--duration-fast), 900ms",
      "animation-duration: var(--duration-missing, 900ms)",
      "--flow-time: 900ms",
      "--duration-flow: 900ms",
      "animation: flow var(--duration-slow) linear infinite",
      "animation-iteration-count: infinite",
    ])("rejects %j", (declaration) => {
      expect(motionProblems(`.route { color: red; ${declaration}; }`)).toHaveLength(1);
      expect(motionProblems(`@media print { .route:hover { ${declaration} } }`)).toHaveLength(1);
    });

    it.each([
      "stroke-dasharray: 9 7",
      "animation: none",
      "animation-delay: 0ms",
      "transition-duration: 0s",
      "animation: fade-in var(--duration-press) var(--ease-out) backwards",
      "transition: opacity var(--duration-fast) var(--ease-out)",
      "--duration-slow: 300ms",
      "/* once 900ms infinite */ opacity: 1",
      'content: "900ms"',
      "animation-name: infinite-900ms",
    ])("accepts %j", (declaration) => {
      expect(motionProblems(`.route { ${declaration}; }`)).toEqual([]);
    });
  });

  it("keeps one baseline focus indicator for elements without their own ring", () => {
    const globals = fs.readFileSync(path.resolve(root, "globals.css"), "utf8");
    expect(globals).toMatch(/:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--ring\)/);
  });

  describe("Tierra palette", () => {
    const uiRoot = path.resolve(root, "../packages/ui/src");
    const styleFiles = (dir: string): string[] =>
      fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory())
          return ["__tests__", "test-support"].includes(entry.name) ? [] : styleFiles(full);
        return /\.(tsx?|css)$/.test(entry.name) ? [full] : [];
      });
    const files = [...styleFiles(root), ...styleFiles(uiRoot)];
    const relative = (file: string) => path.relative(path.resolve(root, ".."), file);
    const hits = (pattern: RegExp, skip: (file: string) => boolean) =>
      files.flatMap((file) =>
        skip(file)
          ? []
          : fs
              .readFileSync(file, "utf8")
              .split("\n")
              .flatMap((line, i) => (pattern.test(line) ? [`${relative(file)}:${i + 1}`] : [])),
      );

    // Colours that are data, not interface: each names its reason.
    const dataColours = new Set([
      // Named physical filament colours and the colour picker's default.
      "src/features/printers/spool-display.ts",
      // Slicer feature identity in the toolpath preview, one per feature type.
      "src/lib/gcode-features.ts",
      // Generated from printstash-core; the backend renders thumbnails with it.
      "src/lib/thumbnail-profile.generated.ts",
      // Compares a computed background against the transparent keyword.
      "src/lib/thumbnail-camera.ts",
    ]);

    it("paints with palette roles, not colour literals", () => {
      const literal =
        /["'`]#[0-9a-f]{3,8}["'`]|^\s*[\w-]+\s*:[^;]*#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(|\b(?:bg|text|border|fill|stroke)-(?:white|black)\b/i;
      expect(
        hits(literal, (file) => file.endsWith("globals.css") || dataColours.has(relative(file))),
      ).toEqual([]);
    });

    it("fades a chart colour by opacity, since its token takes no alpha step", () => {
      expect(hits(/-chart-(?:\d|neutral)[\w-]*\/\d/, () => false)).toEqual([]);
    });

    it("reads Tierra primitives only in the stylesheet that defines the roles", () => {
      expect(hits(/--tierra-/, (file) => file.endsWith("globals.css"))).toEqual([]);
    });

    it("writes colour literals in globals.css only as Tierra primitives", () => {
      const globals = fs.readFileSync(path.resolve(root, "globals.css"), "utf8");
      const strays = globals
        .split("\n")
        .filter((line) => /#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(/i.test(line))
        .filter((line) => !/^\s*--tierra-[\w-]+:\s*#[0-9a-f]{6};$/i.test(line));
      expect(strays).toEqual([]);
    });
  });

  describe("token contrast", () => {
    const globals = fs.readFileSync(path.resolve(root, "globals.css"), "utf8");
    const block = (selector: RegExp) =>
      [...globals.matchAll(selector)].map((m) => m[0]).find((css) => css.includes("--accent:")) ??
      "";
    const light = block(/:root,\s*\[data-preview-theme="light"\]\s*\{[^}]*\}/g);
    const dark = block(/\.dark,\s*\[data-preview-theme="dark"\]\s*\{[^}]*\}/g);
    const primitives = /:root\s*\{[^}]*--tierra-[^}]*\}/.exec(globals)?.[0] ?? "";
    const aliases = /:root,\s*\[data-preview-theme\]\s*\{[^}]*\}/.exec(globals)?.[0] ?? "";
    const token = (css: string, name: string) =>
      css.match(new RegExp(`(?<![\\w-])${name}:\\s*([^;]+);`))?.[1].trim() ?? "";
    // A role names a Tierra primitive or another role: follow it to the hex.
    // A theme block declares what differs; the rest is shared with light.
    const resolve = (css: string, name: string): string => {
      const value =
        token(css, name) || token(aliases, name) || token(light, name) || token(primitives, name);
      const role = /^var\((--[\w-]+)\)$/.exec(value);
      return role ? resolve(css, role[1]) : value;
    };
    const rgb = (css: string, name: string): number[] => {
      const hex = resolve(css, name).match(/^#([0-9a-f]{6})$/i);
      if (!hex) throw new Error(`unreadable colour: ${name}`);
      return [0, 2, 4].map((i) => parseInt(hex[1].slice(i, i + 2), 16));
    };
    const luminance = (c: number[]) => {
      const [r, g, b] = c.map((v) => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const ratio = (a: number[], b: number[]) => {
      const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
      return (hi + 0.05) / (lo + 0.05);
    };

    for (const [name, css] of [
      ["light", light],
      ["dark", dark],
    ] as const) {
      it(`keeps secondary text readable on the selected fill in the ${name} theme`, () => {
        const text = rgb(css, "--muted-foreground");
        expect(ratio(text, rgb(css, "--accent"))).toBeGreaterThanOrEqual(4.5);
        expect(ratio(text, rgb(css, "--background"))).toBeGreaterThanOrEqual(4.5);
      });

      it(`keeps a field and its hint apart from the panel in the ${name} theme`, () => {
        const fill = rgb(css, "--field-surface");
        expect(fill).not.toEqual(rgb(css, "--card"));
        expect(fill).not.toEqual(rgb(css, "--background"));
        expect(ratio(rgb(css, "--foreground"), fill)).toBeGreaterThanOrEqual(7);
        expect(ratio(rgb(css, "--muted-foreground"), fill)).toBeGreaterThanOrEqual(4.5);
      });

      it(`keeps primary-coloured text readable in the ${name} theme`, () => {
        expect(ratio(rgb(css, "--primary"), rgb(css, "--background"))).toBeGreaterThanOrEqual(4.5);
        expect(ratio(rgb(css, "--primary"), rgb(css, "--card"))).toBeGreaterThanOrEqual(4.5);
      });

      it(`keeps the label of a destructive confirmation high-contrast in the ${name} theme`, () => {
        const label = rgb(css, "--destructive-action-foreground");
        expect(ratio(label, rgb(css, "--destructive-action"))).toBeGreaterThanOrEqual(7);
        expect(ratio(label, rgb(css, "--destructive-action-hover"))).toBeGreaterThanOrEqual(7);
      });

      it(`keeps the switch thumb visible on either track in the ${name} theme`, () => {
        // The thumb is bg-background; the track is bg-primary on, bg-input off.
        const thumb = rgb(css, "--background");
        expect(ratio(thumb, rgb(css, "--primary"))).toBeGreaterThanOrEqual(3);
        expect(ratio(thumb, rgb(css, "--input"))).toBeGreaterThanOrEqual(3);
      });
    }
  });
});
