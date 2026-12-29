import type { PrinterRead } from "@/types/printers";

const BAMBU_WIKI = "https://wiki.bambulab.com/en";
const CARBON_2_ERRORS = "https://wiki.elegoo.com/en/centauri-carbon-2-combo#error-code";
const HEALTH_CODE_LENGTH = 19;

export type CodeOwner = Pick<PrinterRead, "provider" | "provider_variant">;
export type CodePage = { maker: string; url: string };

/** Where the maker of a printer lists its codes. Null when it publishes no such page. */
export function codeSearch({ provider, provider_variant }: CodeOwner): CodePage | null {
  if (provider === "bambu_lan") return { maker: "Bambu Lab", url: `${BAMBU_WIKI}/hms/home` };
  if (provider === "elegoo_centauri" && provider_variant === "elegoo_centauri_carbon_2") {
    return { maker: "Elegoo", url: CARBON_2_ERRORS };
  }
  return null;
}

/** The closest page to one code. Bambu gives every health code a page of its own. */
export function codePage(printer: CodeOwner, code: string): CodePage | null {
  const page = codeSearch(printer);
  return page && printer.provider === "bambu_lan" && code.length === HEALTH_CODE_LENGTH
    ? { ...page, url: `${BAMBU_WIKI}/x1/troubleshooting/hmscode/${code}` }
    : page;
}
