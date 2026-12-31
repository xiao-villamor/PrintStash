import { useEffect, useEffectEvent, useState } from "react";

const SETTLE_MS = 250;

/** The text of a field that hands over its trimmed value once the typing pauses. */
export function useSettledInput(settled: string, onSettle: (value: string) => void) {
  const [value, setValue] = useState(settled);
  const [shown, setShown] = useState(settled);
  if (shown !== settled) {
    setShown(settled);
    if (value.trim() !== settled) setValue(settled);
  }
  const publish = useEffectEvent(onSettle);
  useEffect(() => {
    const next = value.trim();
    if (next === settled) return;
    const timer = setTimeout(() => publish(next), SETTLE_MS);
    return () => clearTimeout(timer);
  }, [value, settled]);
  return [value, setValue] as const;
}
