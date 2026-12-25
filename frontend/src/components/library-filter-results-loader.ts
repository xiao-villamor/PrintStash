import { onDemand } from "@/lib/lazy-component";

export const filterResults = onDemand(() => import("@/components/library-filter-results"));
