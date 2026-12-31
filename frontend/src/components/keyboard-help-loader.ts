import { onDemand } from "@/lib/lazy-component";

export const keyboardHelp = onDemand(() => import("@/components/keyboard-help"));
