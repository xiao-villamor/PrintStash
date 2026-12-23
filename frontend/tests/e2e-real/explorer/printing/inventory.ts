import type { Steps } from "../domains.ts";
import type { Entry } from "../library/inventory.ts";

const by = (...acts: (keyof Steps)[]): Entry => ({ acts });
const left = (reason: string): Entry => ({ left: reason });

const MACHINE = left("it changes how the printer moves or heats, and not what it prints");
const MAINTENANCE = left("the observer does not hold maintenance windows or their log yet");
const SETUP = left("the printers of the harness are added before a journey, and stay");
const ACCESS = left("needs a user with fewer rights than the administrator");
const CAMERAS = left("the emulator has no camera");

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
    createMaintenanceLog: MAINTENANCE,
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
    emergencyStopPrinter: left("the emulator does not restart its firmware after it"),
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
  "wait for the queue to start the next print": by("await-printer"),
  "leave several prints to several printers": by("queue-print", "reroute-print"),
  "leave a page while something prints, and return": by("open-library", "open-printer", "back"),
  "change in the Library what is queued or prints": by("rename", "delete", "trash-file", "purge"),
  "queue several revisions at once": left("the dialog sends the calls of one revision each"),
  "restart PrintStash while something prints": left("a restart takes longer than a journey may"),
} satisfies Record<string, Entry>;
