/** Application dependency discovery must not scan standalone experimental build roots. */
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { build, resolveConfig } from "vite";

const FRONTEND_ROOT = resolve(__dirname, "../..");
async function applicationConfig() {
  return resolveConfig(
    { root: FRONTEND_ROOT, configFile: resolve(FRONTEND_ROOT, "vite.config.ts") },
    "serve",
  );
}
describe("application dependency discovery", () => {
  it("scans only the application HTML entry", async () => {
    const config = await applicationConfig();

    expect(config.optimizeDeps.entries).toEqual(["index.html"]);
  });
  it("keeps the scale tool in the lazy slicer bundle", async () => {
    const config = await applicationConfig();
    const entries = new Map([
      [
        "library.js",
        'import { Layers, Printer } from "lucide-react"; window.menu = [Layers, Printer]; window.edit = () => import("slicer.js");',
      ],
      [
        "slicer.js",
        'import { Scaling, Layers } from "lucide-react"; export const tools = [Scaling, Layers];',
      ],
    ]);
    const owners: string[] = [];
    await build({
      configFile: false,
      publicDir: false,
      logLevel: "error",
      build: {
        write: false,
        rolldownOptions: { input: "library.js", output: config.build.rolldownOptions.output },
      },
      plugins: [
        {
          name: "plate-tools",
          resolveId: (id) => (entries.has(id) ? id : null),
          load: (id) => entries.get(id),
          generateBundle(_, bundle) {
            for (const chunk of Object.values(bundle)) {
              if (
                chunk.type === "chunk" &&
                chunk.moduleIds.some((id) => id.endsWith("/scaling.mjs"))
              )
                owners.push(chunk.name);
            }
          },
        },
      ],
    });
    expect(owners).toEqual(["slicer"]);
  });

  it("prebundles every lazy mesh dependency", async () => {
    const config = await applicationConfig();

    expect(config.optimizeDeps.include).toEqual(
      expect.arrayContaining([
        "three/webgpu",
        "three/addons/loaders/STLLoader.js",
        "@react-three/fiber",
        "@react-three/drei",
      ]),
    );
  });
});
