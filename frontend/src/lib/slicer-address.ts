export const SLICER_GUIDE = "https://github.com/xiao-villamor/PrintStash/blob/main/docs/slicers.md";
export const ORCA_PLUGIN_GUIDE =
  "https://github.com/xiao-villamor/PrintStash/blob/main/docs/orcaslicer.md";
export const ORCA_PLUGIN =
  "https://github.com/xiao-villamor/PrintStash/releases/latest/download/PrintStash.whl";

/** Where a slicer sends its G-code: the library, or one printer's queue. */
export function slicerAddress(printerId: number | null): string {
  const library = `${window.location.origin}/slicer`;
  return printerId === null ? library : `${library}/printers/${printerId}`;
}
