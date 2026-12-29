import { Suspense } from "react";
import { lazyImport } from "@/lib/lazy-component";
import type { ReadyResultsProps } from "./library-ready";
import { ModelGridSkeleton } from "./library-skeletons";

const ReadyResults = lazyImport(() =>
  import("./library-ready").then((module) => ({ default: module.ReadyResults })),
);

/** The Ready to print results, whose code arrives with the filter. */
export function LibraryReadyResults(props: ReadyResultsProps) {
  return (
    <Suspense fallback={<ModelGridSkeleton compact={props.surface.compact} />}>
      <ReadyResults {...props} />
    </Suspense>
  );
}
