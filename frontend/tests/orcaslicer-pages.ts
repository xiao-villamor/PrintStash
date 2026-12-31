/*
 * Opens a page of the OrcaSlicer plugin as its web view does.
 *
 * The pages are single files without a framework or a build, so nothing else compiles
 * or renders them. Their only link to the plugin is `window.orca`, stood in for here.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runInThisContext } from "node:vm";

import { vi } from "vitest";

const root = resolve(import.meta.dirname, "../../integrations/orcaslicer/printstash");
const read = (name: string) => readFileSync(resolve(root, name), "utf8");
const texts: Record<string, string> = JSON.parse(read("messages.json")).en;

export function openPage<Message>(name: string) {
  const sent = vi.fn<(message: { type: string }) => void>();
  let receive: (message: Message) => void = () => {};
  vi.stubGlobal("orca", {
    postMessage: sent,
    onMessage: (handler: typeof receive) => {
      receive = handler;
    },
  });
  const [markup, script] = read(name)
    .match(/<body>([\s\S]*)<script>([\s\S]*)<\/script>/)!
    .slice(1);
  const code = script!
    .replace("__SCRIPT__", () => read("shared.js"))
    .replace("__MESSAGES__", () => JSON.stringify(texts));
  document.documentElement.lang = "en";
  document.body.innerHTML = markup!;
  runInThisContext(`{${code}}`);
  return { sent, receive: (message: Message) => receive(message) };
}

export function closePage() {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
}

/** The texts a page asks for by name and `messages.json` does not have. */
export function missingTexts(name: string): string[] {
  const used = `${read(name)}${read("shared.js")}`.matchAll(/(?:say\(|data-text=)"([\w.]+)"/g);
  return [...used].map(([, text]) => text!).filter((text) => !(text in texts));
}
