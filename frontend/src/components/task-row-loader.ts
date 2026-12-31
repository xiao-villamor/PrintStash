import { onDemand } from "@/lib/lazy-component";

export const taskRow = onDemand(() => import("@/components/task-row"));
