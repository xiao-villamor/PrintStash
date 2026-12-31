import { Eye, FileText } from "lucide-react";
import { useDeferredValue, type RefObject } from "react";

import { MarkdownView } from "@/components/markdown-view";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

export function MarkdownEditor({
  source,
  textareaRef,
  readOnly,
  disabled,
  onChange,
  onFiles,
}: {
  source: string;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  readOnly: boolean;
  disabled: boolean;
  onChange: (source: string) => void;
  onFiles: (files: FileList) => void;
}) {
  useUiLocale();
  const previewed = useDeferredValue(source);
  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 @min-[60rem]/document:grid-cols-2">
      <section
        className="flex min-h-0 min-w-0 flex-col bg-background"
        aria-label={uiText("Markdown source")}
      >
        <div className="flex items-center gap-2 border-b border-border bg-card px-4 py-2 text-xs font-medium text-muted-foreground">
          <FileText className="size-4" aria-hidden />
          {uiText("Markdown source")}
        </div>
        <textarea
          aria-label={uiText("Markdown source")}
          readOnly={readOnly}
          disabled={disabled}
          ref={textareaRef}
          value={source}
          onChange={(event) => onChange(event.target.value)}
          onPaste={(event) => {
            if (event.clipboardData.files.length) {
              event.preventDefault();
              onFiles(event.clipboardData.files);
            }
          }}
          onDrop={(event) => {
            if (event.dataTransfer.files.length) {
              event.preventDefault();
              onFiles(event.dataTransfer.files);
            }
          }}
          placeholder={uiText("# Document\n\nWrite markdown. Paste or drop images to embed them.")}
          className="min-h-0 w-full flex-1 resize-none bg-surface-container-lowest px-5 py-4 font-mono text-sm leading-6 text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-6"
        />
      </section>
      <section
        aria-label={uiText("Live preview")}
        className="hidden min-h-0 min-w-0 flex-col border-s border-border bg-card @min-[60rem]/document:flex"
      >
        <div className="flex items-center gap-2 border-b border-border px-4 py-2 text-xs font-medium text-muted-foreground">
          <Eye className="size-4" aria-hidden />
          {uiText("Live preview")}
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-5 py-4 sm:px-6">
          {previewed.trim() ? (
            <MarkdownView source={previewed} className="mx-auto max-w-3xl" />
          ) : (
            <p className="text-sm text-muted-foreground">
              {uiText("The preview updates as you write.")}
            </p>
          )}
        </div>
      </section>
    </div>
  );
}
