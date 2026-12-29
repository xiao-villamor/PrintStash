import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";
const PrintRequestStatus = lazyImport(() => import("@/pages/print-request-status"));

export const Route = createFileRoute("/share/request/$token")({ component: PrintRequestStatus });
