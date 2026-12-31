import { useRef, useState, type DragEvent } from "react";

function carriesFiles(event: DragEvent) {
  return event.dataTransfer.types.includes("Files");
}

/** Makes an element, with everything inside it, one place to drop files. */
export function useFileDrop({
  enabled,
  onFiles,
}: {
  enabled: boolean;
  onFiles: (files: File[]) => void;
}) {
  const depth = useRef(0);
  const [dragging, setDragging] = useState(false);

  const handlers = {
    onDragEnter(event: DragEvent) {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      event.stopPropagation();
      depth.current += 1;
      if (enabled) setDragging(true);
    },
    onDragOver(event: DragEvent) {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      event.stopPropagation();
      event.dataTransfer.dropEffect = enabled ? "copy" : "none";
    },
    onDragLeave(event: DragEvent) {
      if (!depth.current) return;
      event.stopPropagation();
      depth.current -= 1;
      if (!depth.current) setDragging(false);
    },
    onDrop(event: DragEvent) {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      event.stopPropagation();
      depth.current = 0;
      setDragging(false);
      if (enabled) onFiles(Array.from(event.dataTransfer.files));
    },
  };
  return { dragging, handlers };
}
