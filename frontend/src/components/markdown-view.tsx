"use client";

import ReactMarkdown from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";

import { useLocation } from "@tanstack/react-router";

import { rehypeGuideAnchors } from "@/lib/guide-anchors";
import { Link } from "@/lib/link";
import { getAssetUrl } from "@/lib/api/request";
import { useAuthenticatedAssetUrl } from "@/lib/use-authenticated-asset-url";

/** Renders a markdown <img> by fetching the authenticated blob (same path as
 *  thumbnails — the bearer token can't ride along on a raw <img src>). */
function AuthImage({ src, alt }: { src?: string; alt?: string }) {
  // External (http) images load directly; our own /api/... images need auth.
  const isLocal = !!src && src.startsWith("/api/");
  const blobUrl = useAuthenticatedAssetUrl(isLocal ? src : null);
  const resolved = isLocal ? blobUrl : src;
  if (!resolved) return null;
  return <img src={resolved} alt={alt ?? ""} className="max-w-full rounded" />;
}

function PublicMarkdownImage({ src, alt }: { src?: string; alt?: string }) {
  if (!src) return null;
  return (
    <img
      src={src.startsWith("/api/") ? getAssetUrl(src) : src}
      alt={alt ?? ""}
      className="max-w-full rounded"
    />
  );
}

const components = {
  img: AuthImage,
  // The page owns the only h1; a "# Title" in the body becomes a section heading.
  h1: ({ children }: { children?: React.ReactNode }) => <h2>{children}</h2>,
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow">
      {children}
    </a>
  ),
};
function GuideLink({ href, children }: { href?: string; children?: React.ReactNode }) {
  const page = useLocation({ select: ({ pathname, searchStr }) => pathname + searchStr });
  if (!href?.startsWith("#")) return components.a({ href, children });
  return <Link href={page + href}>{children}</Link>;
}
const guideComponents = { ...components, a: GuideLink };
const publicComponents = { ...components, img: PublicMarkdownImage };

/** Sanitized markdown renderer wrapped in Tailwind `prose`. The single place
 *  untrusted markdown (pasted, scraped, uploaded) is turned into DOM. */
export function MarkdownView({
  source,
  className,
  publicImages = false,
  anchors = false,
}: {
  source: string;
  className?: string;
  publicImages?: boolean;
  anchors?: boolean;
}) {
  return (
    <div
      className={`prose prose-sm dark:prose-invert prose-headings:font-semibold max-w-none ${className ?? ""}`}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={anchors ? [rehypeSanitize, rehypeGuideAnchors] : [rehypeSanitize]}
        components={publicImages ? publicComponents : anchors ? guideComponents : components}
      >
        {source}
      </ReactMarkdown>
    </div>
  );
}
