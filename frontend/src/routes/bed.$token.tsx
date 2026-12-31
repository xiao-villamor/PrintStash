import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";
const PrinterBed = lazyImport(() => import("@/pages/printer-bed"));

export const Route = createFileRoute("/bed/$token")({ component: PrinterBed });
