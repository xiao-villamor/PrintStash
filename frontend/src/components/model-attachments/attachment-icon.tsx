import { File, FileText, FileType2, Film, ImageIcon } from "lucide-react";

import type { AttachmentType } from "@/lib/attachment-type";

const ICONS = {
  image: ImageIcon,
  video: Film,
  pdf: FileType2,
  guide: FileText,
  file: File,
} as const;

export function AttachmentIcon({ type, className }: { type: AttachmentType; className?: string }) {
  const Icon = ICONS[type];
  return <Icon aria-hidden className={className} />;
}
