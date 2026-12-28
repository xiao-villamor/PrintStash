export type StationKind = "job" | "rule" | "printer" | "inlet";

// Each queue lane pairs an input with its routing rule. A running printer
// also needs room for progress and remaining time below its name.
const queueStep = 124;
const printerStep = 164;
const sidePadding = 24;
const columnGap = 96;

const wideStation = 225;
const wideStep = 142;

/** Spread the three columns over a wide stage, which the rows fill in height. */
function wideGap(stage: Stage, rows: number) {
  if (!stage.height) return 100;
  const span = (0.8 * rows * wideStep * stage.width) / stage.height;
  return Math.min(300, Math.max(100, (span - 3 * wideStation) / 2));
}

export interface Stage {
  width: number;
  height: number;
}

export function routingLayout(stage: Stage, lanes: number, printers: number, zoom: number) {
  const { width } = stage;
  if (!width || width >= 900) {
    const rows = Math.max(lanes, printers);
    const column = wideStation + wideGap(stage, rows);
    return {
      mode: "wide" as const,
      position(kind: StationKind, index: number) {
        const count = kind === "printer" ? printers : lanes;
        const x = kind === "printer" ? 2 * column : kind === "rule" ? column : 0;
        return { x, y: ((rows - count) / 2 + index) * wideStep };
      },
    };
  }

  // Keep the text at its natural size. Stack the two inputs in each lane,
  // then place printers beside them on tablets or underneath on phones.
  const stacked = width < 560;
  const innerWidth = width - 2 * sidePadding;
  const stationWidth = Math.min(320, stacked ? innerWidth : (innerWidth - columnGap) / 2);
  const queueHeight = lanes * queueStep * 2;
  const printerHeight = printers * printerStep;
  const height = stacked ? queueHeight + printerHeight : Math.max(queueHeight, printerHeight);
  const span = stacked ? stationWidth : stationWidth * 2 + columnGap;
  const canvasWidth = Math.max(width, (span + 2 * sidePadding) * zoom);
  return {
    mode: stacked ? ("stacked" as const) : ("split" as const),
    stationWidth,
    canvas: { width: canvasWidth, height: (height + 24) * zoom },
    viewport: { x: (canvasWidth - span * zoom) / 2 + (stacked ? 6 * zoom : 0), y: 12 * zoom, zoom },
    position(kind: StationKind, index: number) {
      if (kind === "printer") {
        return {
          x: stacked ? 0 : stationWidth + columnGap,
          y: (stacked ? queueHeight : (height - printerHeight) / 2) + index * printerStep,
        };
      }
      return {
        x: 0,
        y:
          (stacked ? 0 : (height - queueHeight) / 2) +
          (2 * index + Number(kind === "rule")) * queueStep,
      };
    },
  };
}
