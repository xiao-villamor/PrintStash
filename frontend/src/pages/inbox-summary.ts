import type { InboxItem, InboxManifestFile } from "@/types";

const providers = new Map([
  ["cults", "Cults3D"],
  ["cults3d", "Cults3D"],
  ["makerworld", "MakerWorld"],
  ["makerworld_cn", "MakerWorld China"],
  ["makerworld.com.cn", "MakerWorld China"],
  ["myminifactory", "MyMiniFactory"],
  ["printables", "Printables"],
  ["thingiverse", "Thingiverse"],
  ["thangs", "Thangs"],
  ["crealitycloud", "Creality Cloud"],
  ["makeronline", "MakerOnline"],
]);

export function inboxProviderLabel(item: InboxItem): string | null {
  const host = item.source_hostname;
  const provider =
    item.manifest.schema_version === 2 || item.manifest.schema_version === 3
      ? item.manifest.source.provider
      : host?.replace(/^www\./, "").replace(/\.(com|co)$/, "");
  return (provider && providers.get(provider.toLowerCase())) || host || null;
}

export function inboxFiles(item: InboxItem): InboxManifestFile[] {
  const manifest = item.manifest;
  if (manifest.kind === "direct" || manifest.kind === "browser_file") {
    const name = manifest.filename ?? manifest.title ?? item.display_title;
    return name
      ? [
          {
            id: "direct",
            name,
            size: manifest.size ?? null,
            file_type: name.split(".").at(-1) ?? "",
          },
        ]
      : [];
  }
  if (manifest.kind === "archive") return manifest.entries ?? [];
  if (manifest.kind === "model_files") return manifest.files ?? [];
  if (manifest.kind === "collection") {
    return (manifest.members ?? []).map((member) => ({
      id: member.id,
      name: member.title,
      size: null,
      file_type: "",
    }));
  }
  return [];
}

/** Whether these files can make more than one Model, so grouping them means something. */
export function inboxCanGroup(item: InboxItem, files: InboxManifestFile[]): boolean {
  if (item.manifest.kind === "collection") return false;
  return files.length > 1 || files.some((file) => /\.zip$/i.test(file.name));
}

/** How many of these files are print profiles of the captured design. */
export function inboxProfileCount(item: InboxItem, files: InboxManifestFile[]): number {
  if (item.manifest.schema_version !== 3) return 0;
  const { profiles } = item.manifest;
  return files.filter((file) => file.id in profiles).length;
}

/** Where a finished import opens: its Multipart Model, or else its Model. */
export function inboxResultPath(item: InboxItem): string | null {
  if (item.state !== "completed") return null;
  if (item.resulting_multipart_model_id !== null)
    return `/multipart-models/${item.resulting_multipart_model_id}`;
  return item.resulting_model_id === null ? null : `/models/${item.resulting_model_id}`;
}

const EXTENSION_REQUIRED = new Set([
  "makerworld_extension_required",
  "thingiverse_extension_required",
]);

/** The site only gives its files to the browser extension, so running this again cannot work. */
export function inboxNeedsExtension(item: InboxItem): boolean {
  return (
    item.state === "failed" && item.error_code !== null && EXTENSION_REQUIRED.has(item.error_code)
  );
}

/**
 * What a retry runs again: the failed files, or the import itself. Every file can be in
 * the library while a step after them failed.
 */
export function inboxRetryScope(item: InboxItem): "files" | "import" | null {
  if (!item.retryable || item.error_code === "staging_expired" || inboxNeedsExtension(item))
    return null;
  if (item.state === "failed") return "import";
  if (item.completion !== "partial") return null;
  return item.results.some((result) => result.state === "failed" && result.retryable)
    ? "files"
    : "import";
}

export function inboxCanImport(item: InboxItem): boolean {
  if (item.state !== "review" || item.review_reason) return false;
  if (item.manifest.kind === "collection" || item.manifest.kind === "archive") return false;
  const files = inboxFiles(item);
  return files.length === 1 || (files.length > 0 && Boolean(item.manifest.selected_ids?.length));
}
