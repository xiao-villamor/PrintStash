import { MarkdownView } from "@/components/markdown-view";
import { useGuidePlace } from "@/components/use-guide-place";

/**
 * A guide whose headings can be linked to. The address names the heading, so a link
 * opens on it, and going back returns to the place where the reader left.
 */
export function GuideView({ source }: { source: string }) {
  const root = useGuidePlace(source);
  return (
    <div ref={root}>
      <MarkdownView source={source} anchors />
    </div>
  );
}
