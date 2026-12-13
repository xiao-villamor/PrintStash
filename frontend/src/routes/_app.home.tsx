import { createFileRoute } from "@tanstack/react-router";
import { lazyImport } from "@/lib/lazy-component";

const Page = lazyImport(() => import("@/pages/workshop-home"));

export const Route = createFileRoute("/_app/home")({ component: Page });
