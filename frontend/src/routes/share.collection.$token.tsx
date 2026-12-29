import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";
const SharedCollection = lazyImport(() => import("@/pages/shared-collection"));

export const Route = createFileRoute("/share/collection/$token")({ component: SharedCollection });
