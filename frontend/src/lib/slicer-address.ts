export const SLICER_GUIDE = "https://github.com/xiao-villamor/PrintStash/blob/main/docs/slicers.md";

/** Where a slicer sends its G-code: the library, or one printer's queue. */
export function slicerAddress(printerId: number | null): string {
  const library = `${window.location.origin}/slicer`;
  return printerId === null ? library : `${library}/printers/${printerId}`;
}
