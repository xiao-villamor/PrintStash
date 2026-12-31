import { onDemand } from "@/lib/lazy-component";

export const sendDialog = onDemand(() => import("./send-to-buttons"));
