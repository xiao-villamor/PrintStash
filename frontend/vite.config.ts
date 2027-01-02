import { defineConfig } from "vitest/config";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { localizationAssets } from "./scripts/localization-assets.ts";
import { oauthConsentAssets } from "./scripts/oauth-consent-assets.ts";
import { startupPreload } from "./scripts/startup-preload.ts";

const API_TARGET = process.env.VITE_API_URL || "http://localhost:8000";

// Client SPA. Dev-server proxy replaces the old next.config rewrites; in prod
// the built `dist/` is served behind the same reverse proxy as the API.
export default defineConfig(({ mode }) => ({
  plugins: [
    tanstackRouter({ target: "react", autoCodeSplitting: true }),
    localizationAssets(),
    oauthConsentAssets(),
    startupPreload(),
    tailwindcss(),
    // Only measured tree components opt in with "use memo". Broad compilation
    // remains a separate diagnostic mode for unsupported component patterns.
    react({ compiler: mode === "react-compiler" ? true : { compilationMode: "annotation" } }),
  ],
  resolve: {
    tsconfigPaths: true,
  },
  // The 3D/G-code viewers (`stl-viewer`, `gcode-viewer`) are lazy-loaded, so
  // their heavy `three` stack isn't reachable from the initial entry. Without
  // this, Vite only discovers these deps the *first* time a model is opened,
  // then pre-bundles ~2 MB of `drei` + `three` with esbuild and forces a full
  // reload — a one-off ~30s stall on the first viewer open (worse on WSL2).
  // Listing them here pre-bundles at dev-server startup instead.
  optimizeDeps: {
    // Scan the application only. Standalone HTML experiments have their own
    // build roots and cannot resolve the app's TypeScript-scoped aliases.
    entries: ["index.html"],
    include: [
      "three",
      "three/webgpu",
      "three/addons/loaders/STLLoader.js",
      "meshoptimizer/decoder",
      "three-stdlib",
      "@react-three/fiber",
      "@react-three/drei",
    ],
  },
  // Workers are module workers (`{ type: "module" }`), so their bundles may
  // split: the mesh worker loads three's STL reader only for an STL.
  worker: {
    format: "es",
  },
  server: {
    port: 3000,
    proxy: {
      "^/(?:mcp(?:/consent/[A-Za-z0-9_-]+)?|authorize|register|token|revoke)(?:\\?|$)": {
        target: API_TARGET,
        changeOrigin: false,
      },
      "^/\\.well-known/oauth-(?:protected-resource/mcp|authorization-server)$": {
        target: API_TARGET,
        changeOrigin: false,
      },
      "^/slicer/(?:printers/\\d+/)?api/": {
        target: API_TARGET,
        changeOrigin: false,
      },
      "/api/v1": {
        target: API_TARGET,
        changeOrigin: false,
        ws: true,
      },
    },
  },
  build: {
    outDir: "dist",
    rolldownOptions: {
      output: {
        // Route splitting left ~95 sub-2 KB chunks on the Library's first load
        // (one per icon or helper); over HTTP/1.1's six connections they queued
        // for ~300 ms. The icons (most of them, ~200 bytes each) share one chunk.
        codeSplitting: {
          groups: [
            {
              // Every private route mounts this shell. Keep its existing static
              // dependency graph together instead of requesting dozens of tiny
              // shared chunks. Owning the whole graph before the vendor groups
              // also prevents initialization cycles between shell and UI code.
              // Dynamic feature imports remain separate.
              name: "shell",
              test: /src[\\/]root-layout\.tsx$/,
              priority: 10,
              includeDependenciesRecursively: true,
            },
            {
              name: "icons",
              minShareCount: 2,
              test: /node_modules[\\/].*lucide-react/,
              includeDependenciesRecursively: false,
            },
            {
              // The app re-exports these primitives from its UI package. Keep
              // the wrappers with their implementation instead of fetching a
              // separate, often empty module for each button/input/dialog.
              name: "ui",
              test: /(?:src[\\/]components[\\/]ui[\\/]|packages[\\/]ui[\\/]src[\\/])/,
              includeDependenciesRecursively: false,
            },
            {
              // The gallery needs React, routing and queries together. Keep
              // their runtime dependencies in the same chunk so small shared
              // framework modules do not queue behind one another at startup.
              name: "runtime",
              test: /[\\/]node_modules[\\/](?:react|react-dom|scheduler|use-sync-external-store|@tanstack[\\/](?:react-router|router-core|history|react-query|query-core))[\\/]/,
              includeDependenciesRecursively: true,
            },
          ],
        },
      },
    },
  },
  test: {
    // Unit tests run in jsdom (localStorage, window) and exclude the Playwright
    // suites, which have their own runner.
    //
    // `tests/repo/` is the frontend's `backend/tests/repo/`: invariants over the
    // repository itself — the suite's own shape, translation coverage, the ban on
    // native dialogs — which mirror no production module and so have no home under
    // `src/`. It is listed explicitly rather than by widening to `tests/**`, which
    // would swallow the Playwright specs.
    globals: true,
    environment: "jsdom",
    setupFiles: ["./vitest.environment.ts", "./vitest.locale.ts"],
    include: ["src/**/*.{test,spec}.{ts,tsx}", "tests/repo/**/*.{test,spec}.{ts,tsx}"],
    exclude: ["tests/e2e/**", "tests/e2e-real/**", "tests/performance/**", "node_modules/**"],
    coverage: {
      provider: "v8",
      // `json-summary` is what scripts/coverage-gate.mjs reads; `html` is what you
      // read. `text` keeps the number in the terminal where the run happened.
      reporter: ["text", "html", "json-summary"],
      reportsDirectory: "coverage",
      // All of `src/`, not just `src/lib/`. The old include was `src/lib/**`, which
      // measured 1,655 of the 7,900 statements this app ships and reported 86% —
      // a number about 21% of the code. Widening it does not make the app worse
      // tested; it makes the gap visible, which is the only way it gets closed.
      //
      // `packages/**` is excluded because its `src/` directories match `src/**` and
      // each workspace package runs its own suite: measured from here they look
      // half-covered purely because the app imports some of them.
      include: ["src/**/*.{ts,tsx}"],
      exclude: [
        "packages/**",
        "src/**/*.{test,spec}.{ts,tsx}",
        "src/**/__tests__/**",
        "src/**/*.d.ts",
        // Generated from the backend contract; its source of truth is the generator.
        "src/generated/**",
        // Helpers that exist only for tests.
        "src/test-support/**",
        // The bootstrap. Running it *is* starting the app, so a unit test of it
        // would assert that `createRoot` was called.
        "src/main.tsx",
      ],
      // Floors live in scripts/coverage-gate.mjs, not here: vitest thresholds can
      // only enforce a lower bound, and a floor nobody is forced to raise stops
      // being a gate. That script ratchets in both directions and carries a floor
      // per area of the tree.
    },
  },
}));
