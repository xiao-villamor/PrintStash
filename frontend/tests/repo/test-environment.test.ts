/*
 * A test that needs no document runs without one.
 *
 * jsdom takes longer to start than most pure tests take to run. A file opts out with
 * `@vitest-environment node`, and the shared setup must then leave it alone: it reads
 * `Element` and `window`, so importing it would fail every one of those files.
 */
// @vitest-environment node
import { globSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const DIRECTIVE = /^\/\/ @vitest-environment node$/m;
const DOM = /@testing-library|\brenderHook\b|\blocalStorage\b|\bdocument\./;

describe("the Node test environment", () => {
  it("starts no document", () => {
    expect("document" in globalThis).toBe(false);
  });

  it("holds no test that renders or reads storage", () => {
    const marked = globSync("{src,tests/repo}/**/*.test.{ts,tsx}")
      .filter((file) => !file.endsWith("test-environment.test.ts"))
      .map((file) => ({ file, source: readFileSync(file, "utf8") }))
      .filter(({ source }) => DIRECTIVE.test(source));

    expect(marked.length).toBeGreaterThan(0);
    expect(marked.filter(({ source }) => DOM.test(source)).map(({ file }) => file)).toEqual([]);
  });
});
