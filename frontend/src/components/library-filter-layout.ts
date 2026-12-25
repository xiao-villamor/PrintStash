/** What places the category list, shared so that its placeholder cannot drift from it. */
export const FILTER_LAYOUT = {
  heading: "px-2 pb-1 pt-1.5 font-mono text-3xs uppercase tracking-wider text-muted-foreground",
  quickSection: "mb-1 border-b border-border px-1 pb-2 pt-1",
  section: "px-1 py-1",
  quickRow: "flex min-h-9 flex-wrap items-center gap-x-2.5 gap-y-1.5 px-2 py-1 text-sm",
  quickLabel: "min-w-0 flex-1 wrap-anywhere",
  quickChoices:
    "flex max-w-full shrink-0 divide-x divide-border overflow-hidden rounded-md border border-border max-sm:w-full",
  quickChoice: "min-h-6 px-2 text-xs max-sm:min-h-9 max-sm:flex-1",
} as const;
