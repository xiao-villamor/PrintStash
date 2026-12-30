import { useState, type ReactNode } from "react";

import { getAssetUrl } from "@/lib/api";
import { cn } from "@/lib/utils";

/** An image read without an account. It gives way to `placeholder` when there is none. */
export function PublicImage({
  path,
  placeholder,
  alt = "",
  className,
}: {
  path: string | null;
  placeholder: ReactNode;
  alt?: string;
  className?: string;
}) {
  const [failed, setFailed] = useState<string | null>(null);
  if (path === null || failed === path) return placeholder;
  return (
    <img
      src={getAssetUrl(path)}
      alt={alt}
      loading="lazy"
      decoding="async"
      onError={() => setFailed(path)}
      className={cn("size-full object-contain", className)}
    />
  );
}
