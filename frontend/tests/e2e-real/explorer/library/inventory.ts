import type { Steps } from "../domains.ts";

/**
 * What the explorer does about something that a user can do: the acts that do it, or why there
 * is none. `left` is not covered, `unused` is called by no screen, and `asks` changes nothing.
 * `untried` names what may go wrong with a call that is made and that no journey provokes.
 */
export type Entry =
  | { acts: (keyof Steps)[]; untried?: string }
  | { left: string }
  | { unused: string }
  | { asks: string };

const by = (...acts: (keyof Steps)[]): Entry => ({ acts });
const FIRST_ONLY = "its answer is never lost: a trouble meets only the first call of an act";
const left = (reason: string): Entry => ({ left: reason });

const PREVIEWS = left("it draws pictures again and changes nothing that the observer reads");
const BUCKET = left("only an installation with S3 storage asks for it");
const SIMILAR = left("the observer does not hold which Models are similar yet");
const PROVENANCE = left("only a Model that was imported from a site has one");
const UNUSED: Entry = { unused: "no screen calls it" };
const SLICING = left(
  "the explorer has no engine. installations/slicing.spec.ts covers the optional runner",
);
const SINGLE_VERSION = left("the explorer keeps each Model at one Design Version");

/**
 * Every function of `src/lib/api` that sends a change of the Library, by its module.
 *
 * `tests/repo/explorer-inventory.test.ts` fails when the web application gains one that is not
 * here, so whoever adds it decides whether the explorer does it. Printers have
 * [their own](../printing/inventory.ts), and what changes another part of the product is in
 * [elsewhere.ts](../elsewhere.ts).
 */
export const WRITES = {
  "artifact-uploads": {
    findKnownFiles: { asks: "it checks which files the Library has before an upload is sent" },
    createArtifactUpload: by("upload"),
    putArtifactUploadChunk: { acts: ["upload"], untried: FIRST_ONLY },
    finalizeArtifactUpload: { acts: ["upload"], untried: FIRST_ONLY },
    signArtifactUploadPart: BUCKET,
    recordArtifactUploadPart: BUCKET,
    abortArtifactUpload: left("the files of the explorer are too small to cancel an upload"),
  },
  auth: { grantUserCollections: by("grant") },
  captions: {
    patchCaption: left("the harness has no model that writes captions"),
  },
  "design-versions": {
    activateDesignVersion: SINGLE_VERSION,
    updateDesignVersion: SINGLE_VERSION,
    removeDesignVersion: SINGLE_VERSION,
    preflightDesignVersion: { asks: "it checks a new version before its upload is sent" },
  },
  documents: {
    createDocument: by("write-document"),
    uploadDocument: {
      acts: ["attach-file"],
      untried: "nobody sends the file again after its answer was lost",
    },
    updateDocument: by("edit-document", "rename-document"),
    deleteDocument: by("trash-document"),
    uploadDocumentImage: {
      acts: ["add-image"],
      untried: "its answer is never lost: the picture is sent before a trouble begins",
    },
  },
  "model-covers": { saveModelCover: by("cover-model", "uncover-model") },
  models: {
    starModel: by("favorite"),
    unstarModel: by("favorite"),
    updateModel: by("rename", "describe", "move", "link-source", "edit-details", "undo-tag"),
    deleteModel: by("delete"),
    batchMoveModels: by("move-several", "undo-move"),
    batchTagModels: by("tag", "untag", "tag-several", "undo-tag"),
    batchDeleteModels: by("delete-several", "undo-delete"),
    batchSetRevisionLabels: by("label-revisions"),
    batchRestoreModels: by("undo-delete"),
    restoreModel: by("restore", "restore-several"),
    purgeModel: by("purge", "purge-several"),
    updateFileRevision: by("judge-revision", "recommend-revision"),
    replaceFileTags: {
      acts: ["tag-file"],
      untried: "two people never change the tags of one file at once",
    },
    readTrashImpact: { asks: "it reads which sets lose a part before anything is deleted" },
    trashSourceFile: by("trash-file"),
    restoreSourceFile: by("restore-file"),
    deleteFileRevision: by("trash-revision"),
    addGcodeRevision: by("add-revision"),
    createManualPrintJob: by("record-print"),
    updatePrintFailureCategory: left("the observer does not hold why a print failed yet"),
    reviewPrintJob: left("the observer does not hold how a print came out yet"),
    importPrintJobsFromPrinter: left("the history of these printers is read without it"),
    regenerateModelPreviews: PREVIEWS,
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
  "multipart-exports": {
    planMultipartExport: { asks: "it reads which copies fit the bed" },
    createMultipartExport: left("it writes a file to download and changes nothing in the Library"),
  },
  "multipart-models": {
    createMultipartModel: by("new-set"),
    saveMultipartModel: by(
      "rename-set",
      "describe-set",
      "add-part",
      "add-variant",
      "remove-part",
      "raise-part",
      "count-part",
      "move-set",
    ),
    moveMultipartModel: left("only something that is dragged in the tree is moved by it"),
    deleteMultipartModel: by("trash-set"),
    uploadMultipartModelCover: by("cover-set"),
    deleteMultipartModelCover: by("uncover-set"),
    replaceMultipartModelTags: by("tag-set"),
    starMultipartModel: by("star-set"),
    unstarMultipartModel: by("star-set"),
    restoreMultipartModel: by("restore-set"),
    purgeMultipartModel: by("purge-set"),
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
  "slicing-settings": {
    switchEngine: left(
      "installation switches require an administrator in slicing-settings.spec.ts",
    ),
  },
  slicing: {
    stageSliceSource: SLICING,
    validateSlice: { asks: "it checks the plate before submission" },
    startSlice: SLICING,
    sendBrowserSlice: SLICING,
    cancelSlice: SLICING,
    saveSlice: SLICING,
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
    setCollectionCover: {
      acts: ["cover-collection", "uncover-collection"],
      untried: "its answer is never lost after a picture was sent, which is the first call",
    },
    uploadCollectionImage: by("cover-collection"),
    regenerateCollectionThumbnails: PREVIEWS,
    createTag: left("only the forms to upload and to edit call it, for a tag nobody has"),
    deleteTag: by("delete-tag"),
    updateCollectionPermission: by("grant"),
    grantAllCollectionPermissions: by("grant-all"),
    deleteCollectionPermission: by("withdraw"),
  },
} satisfies Record<string, Record<string, Entry>>;

/** What a user can do in the Library that is not one call, and that journeys are made of. */
export const HABITS = {
  "act on several Models at once": by("move-several", "tag-several", "delete-several"),
  "act on Models and folders at once": by("move-several", "delete-several"),
  "rename several folders at once": left("each is renamed by the call that renames one alone"),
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
  "change who uses the browser": by("come-in"),
  "drag things to a folder": left("the dialog to move sends the same calls"),
  "open a saved view": left("the observer does not know the filters of a view"),
  "update the filters of a saved view": left("the observer does not know the filters of a view"),
  "duplicate a saved view": left("the observer does not know the filters of a view"),
  "undo with the keyboard": left("it runs the same command as the button"),
} satisfies Record<string, Entry>;

/** What no page of the web application does, and somebody with an account can ask of the API. */
export const BESIDES = {
  "try what one has no right to": by("overstep"),
  "take a document out of Trash or delete it for good": by("restore-document", "purge-document"),
} satisfies Record<string, Entry>;
