export type StationKind = "job" | "rule" | "printer" | "inlet";

// Each queue lane pairs an input with its routing rule. A running printer
// also needs room for progress and remaining time below its name.
const queueStep = 124;
const printerStep = 164;
const sidePadding = 24;
const columnGap = 96;

const wideHeight = 56;
const wideProgress = 44;
const wideGap = 10;
const wideColumnGap = 72;

export interface Stage {
  width: number;
  height: number;
}

/** The three columns side by side at reading size. The map grows with the farm instead of shrinking. */
function wideLayout(stage: Stage, lanes: number, printers: readonly boolean[], zoom: number) {
  // A farm taller than the stage scrolls, and its scrollbar takes part of the width.
  const width = (stage.width || 1200) - 16;
  const stationWidth = Math.min(290, (width - 2 * sidePadding - 2 * wideColumnGap) / 3);
  const gap = Math.min(200, (width - 2 * sidePadding - 3 * stationWidth) / 2);
  const span = 3 * stationWidth + 2 * gap;
  const tops: number[] = [];
  let bottom = 0;
  for (const running of printers) {
    tops.push(bottom);
    bottom += wideHeight + (running ? wideProgress : 0) + wideGap;
  }
  const farm = bottom - wideGap;
  const queue = lanes * (wideHeight + wideGap) - wideGap;
  const content = Math.max(farm, queue) + 2 * sidePadding;
  const height = Math.max(stage.height, content);
  // A long farm runs past the stage, so the jobs stay with its first printers.
  const queueTop = Math.max(sidePadding, ((stage.height || height) - queue) / 2);
  const canvasWidth = Math.max(width, (span + 2 * sidePadding) * zoom);
  const canvasHeight = Math.max(stage.height, content * zoom);
  return {
    mode: "wide" as const,
    stationWidth,
    contentHeight: content,
    canvas: { width: canvasWidth, height: canvasHeight },
    viewport: {
      x: (canvasWidth - span * zoom) / 2,
      y: (canvasHeight - height * zoom) / 2,
      zoom,
    },
    position(kind: StationKind, index: number) {
      if (kind === "printer") {
        return { x: 2 * (stationWidth + gap), y: (height - farm) / 2 + tops[index] };
      }
      return {
        x: kind === "rule" ? stationWidth + gap : 0,
        y: queueTop + index * (wideHeight + wideGap),
      };
    },
  };
}

export function routingLayout(
  stage: Stage,
  lanes: number,
  /** For each printer, whether it shows the progress of a print. */
  running: readonly boolean[],
  zoom: number,
) {
  const { width } = stage;
  const printers = running.length;
  if (!width || width >= 900) return wideLayout(stage, lanes, running, zoom);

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
