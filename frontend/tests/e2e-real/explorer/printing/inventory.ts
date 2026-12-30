import type { Steps } from "../domains.ts";
import type { Entry } from "../library/inventory.ts";

const by = (...acts: (keyof Steps)[]): Entry => ({ acts });
const left = (reason: string): Entry => ({ left: reason });

const MACHINE = left("it changes how the printer moves or heats, and not what it prints");
const MAINTENANCE = left("a choice for now: windows and their log come with their own model");
const SETUP = left(
  "a choice for now: the printers are added before a journey, and stay as they are",
);
const ACCESS = left("needs a user with fewer rights than the administrator");
const CAMERAS = left("the emulator has no camera");
const BAMBU = left("only a Bambu Lab printer has it, and the emulator is not one");

/**
 * Every function of `src/lib/api` that sends a change of printers, of the queue or of prints, by
 * its module, and what sends one without such a function, by its path in `src`. The rule is that of
 * the inventory of the Library, and so is the test.
 */
export const PRINTING_WRITES = {
  fleet: {
    enqueueFleetJob: by("queue-print"),
    createFleetBatch: by("queue-print"),
    decideFleetOperatorGate: by("release-printer", "hold-printer"),
    updateFleetJob: by("move-print", "reroute-print", "prioritize-print"),
    deleteFleetJob: by("remove-print"),
    retryFleetJob: by("retry-print"),
    resolveFleetJob: by("resolve-print"),
    resolveDispatchOutcome: by("confirm-print"),
    updatePrinterRouting: by("drain-printer", "undrain-printer"),
    createMaintenanceWindow: MAINTENANCE,
    deleteMaintenanceWindow: MAINTENANCE,
    recordService: MAINTENANCE,
    updateCareIntervals: MAINTENANCE,
    deleteMaintenanceLog: MAINTENANCE,
    checkFleetCompatibility: { asks: "it says which printers fit a file" },
  },
  printers: {
    createPrinter: SETUP,
    updatePrinter: SETUP,
    deletePrinter: SETUP,
    updatePrinterManualMaterialState: left("the observer does not hold materials yet"),
    updatePrinterPermission: ACCESS,
    deletePrinterPermission: ACCESS,
    sendToPrinter: by("send-file", "send-print"),
    startPrinterFile: by("start-file"),
    pausePrinter: by("pause-print"),
    resumePrinter: by("resume-print"),
    cancelPrinter: by("cancel-print"),
    emergencyStopPrinter: left("a choice for now: it needs a firmware that is restarted after it"),
    setPrinterTemperature: MACHINE,
    homePrinter: MACHINE,
    jogPrinter: MACHINE,
    extrudePrinter: MACHINE,
    tunePrinter: MACHINE,
    syncPrinterFiles: left("the pages about files read them again by themselves"),
    deletePrinterFile: by("delete-file"),
    openPrinterWS: { asks: "it asks for the ticket of the live connection" },
  },
  "printer-cameras": {
    addCamera: CAMERAS,
    editCamera: CAMERAS,
    removeCamera: CAMERAS,
    setCameraGrant: CAMERAS,
    snapshotCamera: CAMERAS,
    testSavedCamera: CAMERAS,
    testDraftCamera: CAMERAS,
    setFinishPhoto: CAMERAS,
  },
  "printer-card": {
    deleteCardFile: BAMBU,
    printRecording: BAMBU,
  },
  "printer-controls": {
    setPrinterLight: BAMBU,
    setPrinterSpeedProfile: BAMBU,
    skipPrintObject: left("the files of the explorer name no objects"),
  },
  "printer-config-files": {
    saveConfigFile: left("the emulator has no configuration that changes a print"),
  },
  "components/printer-console.tsx": {
    PrinterConsole: left("a console may do anything that a screen can"),
  },
  "features/printers/inspection.ts": {
    usePrinterBedMesh: left("the emulator has no bed to measure"),
  },
} satisfies Record<string, Record<string, Entry>>;

/** What happens to printers and prints that is not one call of the web application. */
export const PRINTING_HABITS = {
  "a print finishes": by("printer-finishes"),
  "a print fails, and somebody clears the printer": by("printer-fails", "printer-is-cleared"),
  "somebody works at the screen of a printer": by(
    "printer-pauses",
    "printer-resumes",
    "printer-cancels",
    "printer-starts",
  ),
  "a printer goes out of reach and returns": by("printer-goes-offline", "printer-returns"),
  "a printer answers slowly": by("printer-gets-slow", "printer-returns"),
  "the answer of a printer to a start is lost": by("printer-goes-mute"),
  "say that a print whose start got no answer was printed": by("confirm-print"),
  "say that it was not printed": left("only Printed is pressed, and Did not print never is yet"),
  "wait for the queue to start the next print": by("await-printer"),
  "leave several prints to several printers": by("queue-print", "reroute-print"),
  "leave a page while something prints, and return": by("open-library", "open-printer", "back"),
  "change in the Library what is queued or prints": by("rename", "delete", "trash-file", "purge"),
  "print from a Model with several G-code files": left(
    "such a Model is never sent or queued yet, because the dialog has to be told which one",
  ),
  "import the history of a printer": left("a choice for now: a Model is given old runs by it"),
  "restart PrintStash while something prints": left(
    "a choice for now: it takes 28 seconds, and would need a wait of its own as the queue has",
  ),
} satisfies Record<string, Entry>;
