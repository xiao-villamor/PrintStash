/** A disposable worker owns all geometry parsing and transfers its typed arrays. */
import { parseGcode } from "./gcode";
import type { ToolpathWorkerRequest, ToolpathWorkerReply } from "./gcode-worker-protocol";

declare const self: {
  onmessage: ((event: MessageEvent<ToolpathWorkerRequest>) => void) | null;
  postMessage: (message: ToolpathWorkerReply, transfer: Transferable[]) => void;
};

self.onmessage = (event) => {
  try {
    const data = parseGcode(
      event.data.text,
      event.data.heightRamp,
      undefined,
      event.data.trackFilaments,
    );
    self.postMessage({ kind: "ready", data }, [
      data.extrudePositions.buffer,
      data.extrudeColors.buffer,
      data.extrudeFeatures.buffer,
      data.travelPositions.buffer,
      data.cumulativeVertices.buffer,
      ...(data.filaments ? [data.filaments.slots.buffer] : []),
    ]);
  } catch (error) {
    self.postMessage(
      {
        kind: "error",
        code:
          error instanceof Error && error.message === "toolpath_segment_limit"
            ? "limit"
            : "invalid",
      },
      [],
    );
  }
};
