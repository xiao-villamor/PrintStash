import { lazy, Suspense, type ReactNode } from "react";
import { ArrowLeft, Box, FolderOpen } from "lucide-react";
import { BrandMark } from "@/components/brand-mark";
import { Skeleton } from "@/components/ui/skeleton";
import { formatMillimeters } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { PublicFileRead } from "@/types";

const MarkdownView = lazy(() =>
  import("@/components/markdown-view").then((m) => ({ default: m.MarkdownView })),
);

type CollectionLink = { href: string; name: string };
type MeshSize = Pick<PublicFileRead, "bbox_x_mm" | "bbox_y_mm" | "bbox_z_mm">;

export function SharedPage({
  children,
  page,
}: {
  children: ReactNode;
  page: "collection" | "model" | CollectionLink;
}) {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b border-border">
        <div className="mx-auto flex h-16 max-w-[94rem] items-center justify-between gap-5 px-4 md:px-8">
          <div className="flex items-center gap-2 text-base font-semibold tracking-tight">
            <BrandMark className="size-6" />
            PrintStash
          </div>
          {page !== "collection" && page !== "model" ? (
            <Link
              href={page.href}
              className="inline-flex min-h-9 min-w-0 items-center gap-2 rounded-md text-sm font-medium hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <ArrowLeft className="size-4 shrink-0" aria-hidden />
              <span className="truncate">{page.name}</span>
            </Link>
          ) : (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              {page === "collection" ? (
                <FolderOpen className="size-4" aria-hidden />
              ) : (
                <Box className="size-4" aria-hidden />
              )}
              {page === "collection"
                ? uiText("sharing.sharedCollection")
                : uiText("sharing.sharedModel")}
            </div>
          )}
        </div>
      </header>
      <main className="mx-auto max-w-[94rem] px-4 py-6 md:p-8">{children}</main>
    </div>
  );
}

export function SharedModelLayout({
  collection,
  name,
  description,
  metadata,
  mesh,
  preview,
  children,
}: {
  collection?: CollectionLink;
  name: string;
  description: string | null;
  metadata?: ReactNode;
  mesh: MeshSize | null;
  preview: ReactNode;
  children: ReactNode;
}) {
  return (
    <SharedPage page={collection ?? "model"}>
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(22rem,30%)] xl:gap-10">
        {preview}
        <section className="min-w-0 space-y-6 wrap-anywhere">
          <div className="space-y-3">
            <h1 className="text-balance text-2xl font-semibold leading-tight tracking-tight xl:text-3xl">
              {name}
            </h1>
            {metadata}
            {description && (
              <Suspense fallback={<Skeleton className="h-16 w-full" />}>
                <MarkdownView
                  source={description}
                  publicImages={!!collection}
                  className="text-muted-foreground"
                />
              </Suspense>
            )}
          </div>
          {mesh && <Dimensions mesh={mesh} />}
          <div className="space-y-3 border-t border-border pt-5">{children}</div>
        </section>
      </div>
    </SharedPage>
  );
}

function Dimensions({ mesh }: { mesh: MeshSize }) {
  const { bbox_x_mm: x, bbox_y_mm: y, bbox_z_mm: z } = mesh;
  if (x == null || y == null || z == null) return null;
  return (
    <dl
      aria-label={uiText("Dimensions")}
      className="grid grid-cols-3 divide-x divide-border rounded-lg border border-border bg-card py-3"
    >
      {Object.entries({ X: x, Y: y, Z: z }).map(([axis, size]) => (
        <div key={axis} className="flex flex-wrap items-baseline justify-center gap-x-2 px-2">
          <dt className="text-xs text-muted-foreground">{axis}</dt>
          <dd className="text-sm font-medium tabular-nums">{formatMillimeters(size)}</dd>
        </div>
      ))}
    </dl>
  );
}
