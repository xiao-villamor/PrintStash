/**
 * Read the layout of an assistant's link, written as `widget-x-y-w-h` cells
 * separated by commas. A malformed cell stays malformed: the server checks the
 * whole layout before Home draws any of it.
 */
export function layoutFromLink(value: string) {
  return {
    format: "printstash.home-layout",
    version: 1,
    widgets: value.split(",").map((cell) => {
      const [widget, ...numbers] = cell.split("-");
      const [x, y, w, h] = numbers.map(Number);
      return { widget, x, y, w, h };
    }),
  };
}
