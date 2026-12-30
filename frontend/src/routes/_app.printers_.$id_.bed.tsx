import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";

const Page = lazyImport(() => import("@/pages/printer-bed"));

export const Route = createFileRoute("/_app/printers_/$id_/bed")({ component: Page });
