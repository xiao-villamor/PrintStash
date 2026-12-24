import { useLayoutEffect, useRef } from "react";
import type { SettingsSection } from "@/lib/settings-sections";

/** On narrow screens the frame scrolls the heading, picker and cards together. */
export function useSettingsFrame(
  section: SettingsSection,
  aiView: string | null,
  server: string | null,
  person: string | null,
) {
  const frame = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const panel = frame.current;
    if (!panel) return;
    panel.scrollTop = 0;
    let width = panel.clientWidth;
    let atEnd = false;
    const rememberEnd = () => {
      if (panel.clientWidth !== width) return;
      atEnd = panel.scrollTop > 0 && panel.scrollHeight - panel.clientHeight - panel.scrollTop <= 1;
    };

    // Rotation reflows the same cards to different heights. Keep the last
    // control in sight without following live updates or a virtual keyboard.
    const keepEnd = () => {
      if (panel.clientWidth === width) return;
      width = panel.clientWidth;
      if (atEnd) panel.scrollTop = panel.scrollHeight;
      rememberEnd();
    };

    panel.addEventListener("scroll", rememberEnd);
    window.addEventListener("resize", keepEnd);
    return () => {
      panel.removeEventListener("scroll", rememberEnd);
      window.removeEventListener("resize", keepEnd);
    };
  }, [section, aiView, server, person]);

  return frame;
}
