/*
 * The browser suites that own no shared server run in parallel on the pull request.
 *
 * Their tests start their own page or installation, so a lost worker only makes every
 * pull request wait longer, and nothing else would notice.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe("parallel browser suites", () => {
  it.each([
    { suite: "mesh", load: () => import("../../playwright.mesh.config") },
    { suite: "harness", load: () => import("../../playwright.harness.config") },
  ])("$suite uses several workers in CI", async ({ load }) => {
    vi.stubEnv("CI", "true");

    const { default: config } = await load();

    expect(config).toMatchObject({ fullyParallel: true, workers: 3 });
  });

  it("runs a harness test that changes the checkout after the others", async () => {
    const { default: config } = await import("../../playwright.harness.config");

    expect(config.projects).toMatchObject([
      { name: "chromium", grepInvert: /@alone/ },
      { name: "alone", grep: /@alone/, dependencies: ["chromium"] },
    ]);
  });
});
