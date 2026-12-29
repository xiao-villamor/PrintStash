import { sourceFileId } from "./source-providers.ts";
import type { BrowserCaptureMessage } from "./capture-adapter.ts";
import { PRINTABLES_MODEL_PACK_NAME } from "./printables-capture.ts";
import { CAPTURE_MAX_FILES } from "./capture-transport.ts";

type Candidate = BrowserCaptureMessage["candidates"][number];

export type CaptureSelection =
  | { kind: "selected"; files: readonly [Candidate, ...Candidate[]] }
  | { kind: "ambiguous"; message: string }
  | { kind: "empty" };

const modelFile = /\.(?:stl|3mf|obj|step|stp|dxf|glb|gltf|ply|3dm|fbx)$/i;
const printFile = /\.(?:gcode|gco|g|bgcode|ctb|goo)$/i;
const supplementalFile = /\.(?:pdf|txt|md|jpe?g|png|gif|webp)$/i;

/** Servers can raise max_archive_entries. Keep the ZIP available, but make
 * the choice explicit when it could exceed the default on a self-hosted server. */
export function archiveNotice(draft: BrowserCaptureMessage): string | undefined {
  const defaultEntries = 500;
  if (
    draft.source.provider !== "printables" ||
    draft.candidates.length <= defaultEntries ||
    !draft.candidates.some((file) => file.fileType === "pack") ||
    draft.candidates.filter((file) => file.fileType !== "pack").length <= defaultEntries
  )
    return undefined;
  return `PrintStash accepts ${defaultEntries} entries per ZIP by default. Choose up to ${CAPTURE_MAX_FILES} files or check your server limit.`;
}

/** A new window reads the catalogue again. A missing choice needs a fresh review. */
export function restoredCaptureSelection(
  draft: BrowserCaptureMessage,
  fileIds: readonly string[],
): CaptureSelection {
  const chosen = new Set(fileIds);
  const [first, ...others] = draft.candidates.filter((file) => chosen.has(file.id));
  if (!chosen.size) return { kind: "empty" };
  if (!first || others.length + 1 !== chosen.size) {
    return {
      kind: "ambiguous",
      message: "A selected file is no longer available. Choose the files to import.",
    };
  }
  return { kind: "selected", files: [first, ...others] };
}

export function defaultCaptureSelection(
  draft: BrowserCaptureMessage,
  pageUrl: string,
): CaptureSelection {
  const [first, ...others] = draft.candidates;
  if (!first) return { kind: "empty" };

  const profile = sourceFileId(pageUrl);
  if (profile) {
    const named = draft.candidates.find(
      (file) => file.id === profile || file.id.endsWith(`:file:${profile}`),
    );
    if (named) return { kind: "selected", files: [named] };
    return {
      kind: "ambiguous",
      message: "Choose a file. The file named by this page is unavailable.",
    };
  }

  if (!others.length) return { kind: "selected", files: [first] };

  const notice = archiveNotice(draft);
  if (notice) return { kind: "ambiguous", message: notice };
  // A ZIP stands for files that are too many to take one by one.
  const modelPack = draft.candidates.find(
    (file) => file.fileType === "pack" && file.filename === PRINTABLES_MODEL_PACK_NAME,
  );
  if (modelPack) return { kind: "selected", files: [modelPack] };

  if (
    draft.source.provider === "makerworld" ||
    draft.source.provider === "makerworld_cn" ||
    draft.source.provider === "crealitycloud" ||
    draft.source.provider === "makeronline"
  ) {
    const [packageFile, ...otherPackages] = draft.candidates.filter((file) =>
      /\.3mf$/i.test(file.filename),
    );
    if (packageFile && !otherPackages.length) return { kind: "selected", files: [packageFile] };
    return {
      kind: "ambiguous",
      message: "Choose a package. This page lists several print options.",
    };
  }

  const [model, ...models] = draft.candidates.filter((file) => modelFile.test(file.filename));
  if (models.length >= CAPTURE_MAX_FILES)
    return {
      kind: "ambiguous",
      message: `Choose up to ${CAPTURE_MAX_FILES} files. Search by name to narrow the list.`,
    };
  if (model) return { kind: "selected", files: [model, ...models] };

  const [print, ...otherPrints] = draft.candidates.filter((file) => printFile.test(file.filename));
  if (print && !otherPrints.length) return { kind: "selected", files: [print] };

  const [packageFile, ...otherFiles] = draft.candidates.filter(
    (file) => !supplementalFile.test(file.filename),
  );
  if (packageFile && !otherFiles.length) return { kind: "selected", files: [packageFile] };
  return {
    kind: "ambiguous",
    message: "Choose which files to import. This page has no default selection.",
  };
}
