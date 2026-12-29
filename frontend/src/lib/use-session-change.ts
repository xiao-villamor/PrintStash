import { useEffect, useEffectEvent } from "react";
import { onAuthChange } from "@/lib/auth-store";

/** Runs `forget` when another account signs in, here or in another tab. */
export function useSessionChange(forget: () => void): void {
  const changed = useEffectEvent(forget);
  useEffect(() => onAuthChange(() => changed()), []);
}
