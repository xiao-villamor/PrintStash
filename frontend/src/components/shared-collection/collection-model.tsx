import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Box } from "lucide-react";

import { MarkdownView } from "@/components/markdown-view";
import { SharedFileCard } from "@/components/shared-file-card";
import { MeshDisplayControls, SharedMesh } from "@/components/shared-mesh";
import { Button } from "@/components/ui/button";
import {
  sharedCollectionDownloadUrl,
  sharedCollectionMeshUrl,
  sharedCollectionStlUrl,
  sharedModelThumbnailUrl,
} from "@/lib/api/sharing";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import { MESH_TYPES, useMeshDisplay } from "@/lib/mesh-display";
import { sharedCollectionModelOptions } from "@/lib/queries/sharing";
import { useDocumentTitle } from "@/lib/use-document-title";
import { usePageScroll } from "@/lib/use-page-scroll";
import type { SharedCollectionRead, SharedFileRead, SharedModelRead } from "@/types/sharing";
import { SharedLinkFailure, SharedLinkLoading } from "./link-state";
import { PrintRequestDialog } from "./print-request-dialog";
import { PublicImage } from "@/components/public-image";

export function SharedCollectionModel({
  token,
  model: ref,
  collection,
  listSearch,
}: {
  token: string;
  model: string;
  collection: SharedCollectionRead;
  listSearch: string;
}) {
  usePageScroll(0);
  const query = useQuery(sharedCollectionModelOptions(token, ref));
  if (query.isPending) return <SharedLinkLoading />;
  if (query.isError)
    return (
      <SharedLinkFailure
        error={query.error}
        retrying={query.isFetching}
        onRetry={() => void query.refetch()}
        title={uiText("sharing.modelUnavailable")}
        refusal={uiText("sharing.modelUnavailableHelp")}
      />
    );
  return (
    <SharedModelPage
      token={token}
      model={query.data}
      collection={collection}
      listHref={`/share/collection/${encodeURIComponent(token)}${listSearch}`}
    />
  );
}

function SharedModelPage({
  token,
  model,
  collection,
  listHref,
}: {
  token: string;
  model: SharedModelRead;
  collection: SharedCollectionRead;
  listHref: string;
}) {
  const [asking, setAsking] = useState(false);
  const mesh = model.files.find((file) => MESH_TYPES.has(file.file_type)) ?? null;
  useDocumentTitle(`${model.name} · ${collection.name} · PrintStash`);
  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b border-border bg-card px-4 py-4 md:px-6">
        <Link
          href={listHref}
          className="inline-flex min-h-8 max-w-full items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ArrowLeft className="size-4 shrink-0" aria-hidden />
          <span className="truncate">{collection.name}</span>
        </Link>
        <div className="mt-1 flex flex-wrap items-start justify-between gap-3">
          <h1 className="min-w-0 flex-[1_1_16rem] text-balance wrap-anywhere text-2xl font-semibold leading-tight tracking-tight">
            {model.name}
          </h1>
          {collection.allow_requests && (
            <Button type="button" onClick={() => setAsking(true)}>
              {uiText("sharing.askForPrint")}
            </Button>
          )}
        </div>
        {model.description && (
          <div className="mt-2 max-w-[75ch]">
            <MarkdownView source={model.description} publicImages />
          </div>
        )}
      </header>
      <main className="grid grid-cols-1 items-start gap-4 p-3 md:gap-6 md:p-6 lg:grid-cols-[minmax(0,1fr)_360px]">
        <SharedPreview token={token} model={model} mesh={mesh} />
        <aside className="min-w-0 space-y-3 wrap-anywhere">
          <h2 className="text-base font-semibold">
            {uiText("Files ({value1})", { value1: String(model.files.length) })}
          </h2>
          {model.files.map((file) => (
            <SharedFileCard
              key={file.ref}
              name={file.original_filename}
              type={file.file_type}
              sizeBytes={file.size_bytes}
              triangles={file.triangle_count}
              downloadUrl={
                collection.allow_download ? sharedCollectionDownloadUrl(token, file.ref) : null
              }
            />
          ))}
          {!collection.allow_download && model.files.length > 0 && (
            <p className="text-sm text-muted-foreground">
              {uiText("Downloads are disabled for this link — view only.")}
            </p>
          )}
        </aside>
      </main>
      {asking && (
        <PrintRequestDialog
          token={token}
          model={model}
          retentionDays={collection.request_retention_days}
          onClose={() => setAsking(false)}
        />
      )}
    </div>
  );
}

function SharedPreview({
  token,
  model,
  mesh,
}: {
  token: string;
  model: SharedModelRead;
  mesh: SharedFileRead | null;
}) {
  const display = useMeshDisplay();
  return (
    <figure className="min-w-0 overflow-hidden rounded-lg border border-border bg-card">
      {mesh && (
        <div className="flex flex-wrap justify-end border-b border-border p-2">
          <MeshDisplayControls display={display} />
        </div>
      )}
      <div className="relative h-[clamp(20rem,62svh,48rem)] bg-muted">
        {mesh ? (
          <SharedMesh
            display={display}
            stlUrl={sharedCollectionStlUrl(token, mesh.ref)}
            meshUrl={sharedCollectionMeshUrl(token, mesh)}
            sizeBytes={mesh.size_bytes}
            look={model.preview_look}
            name={model.name}
          />
        ) : (
          <div className="grid h-full place-items-center p-4">
            <PublicImage
              path={model.has_thumbnail ? sharedModelThumbnailUrl(token, model.ref) : null}
              placeholder={
                <p className="flex flex-col items-center gap-2 text-center text-sm text-muted-foreground">
                  <Box className="size-8" aria-hidden />
                  {uiText("sharing.noPreview")}
                </p>
              }
            />
          </div>
        )}
      </div>
      {mesh && (
        <figcaption className="border-t border-border px-3 py-2 text-xs text-muted-foreground wrap-anywhere">
          {mesh.original_filename}
        </figcaption>
      )}
    </figure>
  );
}
