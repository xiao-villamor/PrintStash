import { listLibrarySelection } from "@/lib/api/library-browse";
import type { LibraryBrowseParams, SelectedModel, SelectedMultipart } from "@/types/library-browse";

/**
 * Twice the largest supported library. Every item stays in memory until its
 * batch action ends, so a larger view has to be narrowed first.
 */
export const MATCHING_ITEMS_LIMIT = 250_000;

export class TooManyMatchingItems extends Error {
  constructor(readonly total: number) {
    super("too_many_matching_items");
    this.name = "TooManyMatchingItems";
  }
}

/** Reads all items of one library view; a failed `readOn` can be called again and continues. */
export class MatchingItems {
  readonly models: SelectedModel[] = [];
  readonly multipart: SelectedMultipart[] = [];
  total: number | null = null;
  private cursor: string | undefined;
  private readonly view: Omit<LibraryBrowseParams, "limit">;

  constructor({ limit: _cards, ...view }: LibraryBrowseParams) {
    this.view = view;
  }

  get count(): number {
    return this.models.length + this.multipart.length;
  }

  async readOn(signal: AbortSignal, onPage: () => void): Promise<void> {
    do {
      const page = await listLibrarySelection({ ...this.view, cursor: this.cursor }, { signal });
      signal.throwIfAborted();
      if (page.total > MATCHING_ITEMS_LIMIT) throw new TooManyMatchingItems(page.total);
      const paths = new Map(page.collections.map(({ id, path }) => [id, path]));
      const names = new Map(page.tags.map(({ id, name }) => [id, name]));
      const models = page.models.map(({ tag_ids, ...model }) => ({
        ...model,
        edit_epoch: page.edit_epoch,
        collection: model.collection_id === null ? null : label(paths, model.collection_id),
        tags: tag_ids.map((id) => label(names, id)),
      }));
      for (const model of models) this.models.push(model);
      for (const item of page.multipart) this.multipart.push(item);
      this.total = page.total;
      this.cursor = page.next_cursor ?? undefined;
      onPage();
    } while (this.cursor !== undefined);
  }
}

function label(labels: ReadonlyMap<number, string>, id: number): string {
  const text = labels.get(id);
  if (text === undefined) throw new Error("matching_item_label_missing");
  return text;
}
