import type { Steps } from "../domains.ts";

/**
 * What the explorer does about something that a user can do: the acts that do it, or why there
 * is none. `left` is not covered, `unused` is called by no screen, and `asks` changes nothing.
 */
export type Entry =
  | { acts: (keyof Steps)[] }
  | { left: string }
  | { unused: string }
  | { asks: string };

const by = (...acts: (keyof Steps)[]): Entry => ({ acts });
const left = (reason: string): Entry => ({ left: reason });

const MULTIPART = left("the observer does not hold multipart models yet");
const COVERS = left("the observer does not read pictures");
const DOCUMENTS = left("the observer does not hold documents yet");
const ACCESS = left("needs a user with fewer rights than the administrator");
const HISTORY = left("the observer does not hold the print history of a Model yet");
const BUCKET = left("only an installation with S3 storage asks for it");
const SIMILAR = left("the harness has no search model, without which nothing is similar");
const PROVENANCE = left("only a Model that was imported from a site has one");
const UNUSED: Entry = { unused: "no screen calls it" };

/**
 * Every function of `src/lib/api` that sends a change of the Library, by its module.
 *
 * `tests/repo/explorer-inventory.test.ts` fails when the web application gains one that is not
 * here, so whoever adds it decides whether the explorer does it. A module of another part of the
 * product is in `ELSEWHERE`.
 */
export const WRITES = {
  "artifact-uploads": {
    createArtifactUpload: by("upload"),
    putArtifactUploadChunk: by("upload"),
    finalizeArtifactUpload: by("upload"),
    signArtifactUploadPart: BUCKET,
    recordArtifactUploadPart: BUCKET,
    abortArtifactUpload: left("the files of the explorer are too small to cancel an upload"),
  },
  captions: {
    patchCaption: left("the harness has no model that writes captions"),
  },
  documents: {
    createDocument: DOCUMENTS,
    uploadDocument: DOCUMENTS,
    updateDocument: DOCUMENTS,
    deleteDocument: DOCUMENTS,
    uploadDocumentImage: DOCUMENTS,
  },
  "model-covers": { saveModelCover: COVERS },
  models: {
    starModel: by("favorite"),
    unstarModel: by("favorite"),
    updateModel: by("rename", "describe", "move", "link-source", "edit-details"),
    deleteModel: by("delete"),
    batchMoveModels: by("move-several", "undo-move"),
    batchTagModels: by("tag", "untag", "tag-several", "undo-tag"),
    batchDeleteModels: by("delete-several", "undo-delete"),
    batchSetRevisionLabels: by("label-revisions"),
    restoreModel: by("restore", "restore-several", "undo-delete"),
    purgeModel: by("purge", "purge-several"),
    updateFileRevision: by("judge-revision", "recommend-revision"),
    replaceFileTags: by("tag-file"),
    trashSourceFile: by("trash-file"),
    restoreSourceFile: by("restore-file"),
    deleteFileRevision: by("trash-revision"),
    addGcodeRevision: by("add-revision"),
    createManualPrintJob: HISTORY,
    updatePrintFailureCategory: HISTORY,
    importPrintJobsFromPrinter: HISTORY,
    regenerateModelPreviews: COVERS,
    importLibraryArchive: left("it is done in the settings, with the archive of a whole Library"),
    inspectArchive: left("the explorer has no archives to upload"),
    selectArchiveEntries: left("the explorer has no archives to upload"),
    purgeExpiredTrash: UNUSED,
    ingestOrca: UNUSED,
    ingestModel: UNUSED,
    ingestUrl: UNUSED,
    selectModelFiles: UNUSED,
    selectCollectionMembers: UNUSED,
  },
  "multipart-models": {
    createMultipartModel: MULTIPART,
    saveMultipartModel: MULTIPART,
    moveMultipartModel: MULTIPART,
    deleteMultipartModel: MULTIPART,
    uploadMultipartModelCover: MULTIPART,
    deleteMultipartModelCover: MULTIPART,
    replaceMultipartModelTags: MULTIPART,
    starMultipartModel: MULTIPART,
    unstarMultipartModel: MULTIPART,
    restoreMultipartModel: MULTIPART,
    purgeMultipartModel: MULTIPART,
  },
  outliner: { restoreOutliner: { asks: "it reads the branches of the sidebar that were open" } },
  provenance: {
    putModelSourceCover: PROVENANCE,
    deleteModelSourceCover: PROVENANCE,
    patchModelProvenance: PROVENANCE,
  },
  "saved-views": {
    createSavedView: by("save-view"),
    updateSavedView: by("rename-view"),
    deleteSavedView: by("delete-view"),
  },
  share: {
    createModelShare: left("the observer does not hold share links yet"),
    revokeShare: left("the observer does not hold share links yet"),
  },
  similarity: {
    saveSimilaritySettings: SIMILAR,
    startSimilarityRun: SIMILAR,
    cancelSimilarityRun: SIMILAR,
    decideSimilarity: SIMILAR,
    findModelSimilar: SIMILAR,
    searchSimilarModels: { asks: "it looks for Models like a file" },
    previewSimilaritySelection: { asks: "it counts what a comparison would cover" },
  },
  taxonomy: {
    createCollection: by("create-collection"),
    renameCollection: by("rename-collection"),
    moveCollection: by("move-several"),
    deleteCollection: by("delete-collection", "delete-several"),
    restoreCollection: by("restore-collection"),
    purgeCollection: by("purge-collection"),
    replaceCollectionTags: by("tag-collection"),
    setCollectionReadme: by("describe-collection"),
    setCollectionCover: COVERS,
    uploadCollectionImage: COVERS,
    regenerateCollectionThumbnails: COVERS,
    createTag: left("only the forms to upload and to edit call it, for a tag nobody has"),
    deleteTag: by("delete-tag"),
    updateCollectionPermission: ACCESS,
    grantAllCollectionPermissions: ACCESS,
    deleteCollectionPermission: ACCESS,
  },
} satisfies Record<string, Record<string, Entry>>;

/** The modules of `src/lib/api` that change another part of the product, and which one. */
export const ELSEWHERE = {
  analytics: "statistics",
  "artifact-cache": "settings",
  "attempt-receipts": "costs",
  auth: "accounts",
  backup: "backups",
  config: "settings",
  "cost-lots": "costs",
  dashboards: "statistics",
  "energy-alerts": "energy",
  "energy-tariffs": "energy",
  energy: "energy",
  "expense-catalog": "costs",
  filaments: "materials",
  fleet: "printers",
  gc: "storage",
  home: "home page",
  inbox: "pending imports",
  insights: "statistics",
  jobs: "background work",
  libraries: "library sources",
  maintenance: "storage",
  "mesh-workers": "settings",
  "multipart-builds": "builds",
  notifications: "settings",
  "printer-cameras": "printers",
  "printer-config-files": "printers",
  "printer-profiles": "profiles",
  printers: "printers",
  "production-costing": "costs",
  "provider-connections": "pending imports",
  search: "search settings",
  shipments: "materials",
  "spool-reservations": "materials",
  spoolman: "materials",
  "storage-connections": "storage",
  "storage-inventory": "storage",
  system: "settings",
  "vault-migration": "storage",
  work: "background work",
} satisfies Record<string, string>;

/** What a user can do in the Library that is not one call, and that journeys are made of. */
export const HABITS = {
  "act on several Models at once": by("move-several", "tag-several", "delete-several"),
  "act on Models and folders at once": by("move-several", "delete-several"),
  "act on several things in Trash at once": by("restore-several", "purge-several"),
  "take back what was just done": by("undo-move", "undo-tag", "undo-delete"),
  "take back a deletion later": by("restore", "restore-several", "restore-collection"),
  "save several fields at once": by("edit-details"),
  "give up an edit": by("abandon-edit"),
  "do again what got no answer": by("upload", "create-collection", "describe"),
  "go back and forward": by("back", "forward"),
  "load a page again": by("reload"),
  "work in two tabs": by("open-tab", "switch-tab"),
  "log out and in again": by("sign-in-again"),
  "carry a filter from page to page": by("filter-favorites", "clear-filters"),
  "act on a tab of a Model and go on from there": by("judge-revision", "trash-file", "tag-file"),
  "change who uses the browser": left("the observer reads as the administrator only"),
  "drag things to a folder": left("the dialog to move sends the same calls"),
  "open a saved view": left("the observer does not know the filters of a view"),
  "undo with the keyboard": left("it runs the same command as the button"),
} satisfies Record<string, Entry>;
