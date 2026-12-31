import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";

const Page = lazyImport(() => import("@/pages/print-requests"));

export const Route = createFileRoute("/_app/requests")({ component: Page });
