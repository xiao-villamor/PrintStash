import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";

const Page = lazyImport(() => import("@/pages/materials"));

export const Route = createFileRoute("/_app/materials")({ component: Page });
