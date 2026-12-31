const PREFIX = "user-content-";

interface GuideNode {
  type: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, GuideProperty>;
  children?: GuideNode[];
}
type GuideProperty = string | number | boolean | (string | number)[] | null | undefined;

export function guideAnchorId(anchor: string): string {
  return PREFIX + anchor;
}

function text(node: GuideNode): string {
  return (node.value ?? "") + (node.children ?? []).map(text).join("");
}

function slug(heading: string): string {
  return heading
    .normalize("NFC")
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}\p{Pc}\- ]/gu, "")
    .replaceAll(" ", "-");
}

function loose(anchor: string): string {
  return slug(anchor).normalize("NFD").replace(/\p{M}/gu, "");
}

function decoded(anchor: string): string {
  try {
    return decodeURIComponent(anchor);
  } catch {
    return anchor;
  }
}

function walk(node: GuideNode, visit: (node: GuideNode) => void): void {
  visit(node);
  node.children?.forEach((child) => walk(child, visit));
}

/**
 * Names every heading of a guide and points its internal links at those names. A
 * repeated heading gets `-1`, `-2`… in reading order, so an anchor changes only when
 * a heading with the same words is added before it.
 */
export function rehypeGuideAnchors() {
  return (tree: GuideNode): void => {
    const anchors = new Set<string>();
    const links: Record<string, GuideProperty>[] = [];
    walk(tree, (node) => {
      const { tagName, properties } = node;
      if (tagName && /^h[1-6]$/.test(tagName)) {
        const base = slug(text(node)) || "section";
        let anchor = base;
        for (let copy = 1; anchors.has(anchor); copy += 1) anchor = `${base}-${copy}`;
        anchors.add(anchor);
        node.properties = { ...properties, id: guideAnchorId(anchor) };
      } else if (properties?.id) {
        const id = String(properties.id);
        if (id.startsWith(PREFIX)) anchors.add(id.slice(PREFIX.length));
      }
      if (tagName === "a" && properties?.href && String(properties.href).startsWith("#"))
        links.push(properties);
    });
    for (const properties of links) {
      const found = findGuideAnchor(String(properties.href).slice(1), [...anchors]);
      if (found !== null) properties.href = `#${found}`;
    }
  };
}

/** The anchor that a link or an address names, or null when the guide has none. */
export function findGuideAnchor(wanted: string, anchors: readonly string[]): string | null {
  const exact = decoded(wanted).normalize("NFC");
  if (anchors.includes(exact)) return exact;
  return anchors.find((anchor) => loose(anchor) === loose(exact)) ?? null;
}
