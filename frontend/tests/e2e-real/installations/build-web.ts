import { execFileSync } from "node:child_process";
import { WEB_BUILD } from "./installation";

/** Build the web application once; every installation previews the same bundle. */
export default function buildWeb() {
  const { VITE_API_URL: _proxied, ...env } = process.env;
  execFileSync(
    "node_modules/.bin/vite",
    ["build", "--outDir", WEB_BUILD, "--emptyOutDir", "--logLevel", "error"],
    { env, stdio: ["ignore", "ignore", "inherit"] },
  );
}
