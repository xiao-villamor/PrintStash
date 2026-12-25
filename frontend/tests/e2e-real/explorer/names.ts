/** The path of what a thing is in, or nothing at the root. */
export const parentOf = (path: string) => path.slice(0, Math.max(path.lastIndexOf("/"), 0));

/** A text that a regular expression matches as it is written. */
export const escaped = (text: string) => text.replaceAll(/[.*+?^${}()|[\]\\/]/g, String.raw`\$&`);
