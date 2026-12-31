import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Box, Printer } from "lucide-react";

import { SharedModelLayout } from "@/components/shared-page";
import { SharedFileCard } from "@/components/shared-file-card";
import { MeshDisplayControls, SharedMesh } from "@/components/shared-mesh";
import { Button } from "@/components/ui/button";
import {
  sharedCollectionDownloadUrl,
  sharedCollectionMeshUrl,
  sharedCollectionStlUrl,
  sharedModelThumbnailUrl,
} from "@/lib/api/sharing";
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
    <>
      <SharedModelLayout
        collection={{ href: listHref, name: collection.name }}
        name={model.name}
        description={model.description}
        mesh={mesh}
        preview={<SharedPreview token={token} model={model} mesh={mesh} />}
      >
        {collection.allow_requests && (
          <Button type="button" className="w-full" onClick={() => setAsking(true)}>
            <Printer className="size-4" aria-hidden />
            {uiText("sharing.askForPrint")}
          </Button>
        )}
        <h2 className="text-base font-semibold">
          {uiText("Files ({value1})", { value1: String(model.files.length) })}
        </h2>
        {model.files.map((file) => (
          <SharedFileCard
            key={file.ref}
            primary={model.files.length === 1 && !collection.allow_requests}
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
      </SharedModelLayout>
      {asking && (
        <PrintRequestDialog
          token={token}
          model={model}
          retentionDays={collection.request_retention_days}
          onClose={() => setAsking(false)}
        />
      )}
    </>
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
      <div className="relative h-[clamp(20rem,68svh,48rem)] bg-muted">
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
        <figcaption className="flex flex-wrap items-center justify-between gap-3 border-t border-border p-3">
          <span className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground wrap-anywhere">
            <Box className="size-4 shrink-0" aria-hidden />
            {mesh.original_filename}
          </span>
          <MeshDisplayControls display={display} />
        </figcaption>
      )}
    </figure>
  );
}
