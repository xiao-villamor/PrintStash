import type { FilamentSlot, SliceProfile } from "@/types/slicing";
import { activePlate, changePlate, resetResults, type PlateBook } from "./plate-book";
import { fitsPalette, maxFilaments } from "./part-options";
import {
  canRemove,
  editPlate,
  recordPalette,
  type EditPlate,
  type PlateHistory,
} from "./plate-state";
import { printableBed } from "./placement";
import { supportSlot } from "./expert";

type Step = "undo" | "redo";
export type BookEdit = EditPlate | { kind: "palette"; filaments: FilamentSlot[] };

export function paletteFits(book: PlateBook, count: number) {
  return book.plates.every(
    (plate) =>
      supportSlot(plate.settings) <= Math.max(1, count) &&
      fitsPalette(plate.history.present.items, count),
  );
}

function checkpoint(history: PlateHistory, step: Step) {
  return step === "undo" ? history.past.at(-1) : history.future[0];
}

function participants(book: PlateBook, step: Step) {
  const active = activePlate(book);
  const target = checkpoint(active.history, step);
  if (!target) return [];
  if (target.palette) {
    const { before, after } = target.palette;
    const expected = step === "undo" ? after : before;
    const next = step === "undo" ? before : after;
    if (book.filaments !== expected || !paletteFits(book, next?.length ?? 0)) return [];
  }
  const transfer = target.transfer;
  const count = book.filaments?.length ?? 0;
  if (!transfer) return target.palette || fitsPalette(target.items, count) ? [active] : [];
  const both = book.plates.filter((p) => {
    const next = checkpoint(p.history, step);
    return next?.transfer === transfer && fitsPalette(next.items, count);
  });
  return both.length === 2 ? both : [];
}

export function canStep(book: PlateBook, step: Step) {
  return participants(book, step).length > 0;
}

export function editBook(book: PlateBook, action: BookEdit): PlateBook {
  if (action.kind === "palette") {
    const { filaments } = action;
    if (filaments.length > maxFilaments || !paletteFits(book, filaments.length)) return book;
    const next = filaments.length ? filaments : undefined;
    const history = recordPalette(activePlate(book).history, book.filaments, next);
    return resetResults({ ...changePlate(book, { history }), filaments: next });
  }
  if (action.kind === "undo" || action.kind === "redo") {
    const affected = participants(book, action.kind);
    if (!affected.length) return book;
    const plates = book.plates.map((p) =>
      affected.includes(p) ? { ...p, request: null, history: editPlate(p.history, action) } : p,
    );
    const palette = checkpoint(affected[0].history, action.kind)?.palette;
    if (palette)
      return resetResults({
        ...book,
        plates,
        filaments: action.kind === "undo" ? palette.before : palette.after,
      });
    return { ...book, plates };
  }
  const current = activePlate(book);
  const history = editPlate(current.history, action);
  const same = history.present.items === current.history.present.items;
  return changePlate(book, { history, request: same ? current.request : null });
}

function paired(history: PlateHistory, transfer: symbol): PlateHistory {
  const latest = history.past.at(-1);
  if (!latest) throw new RangeError("slicing_invalid_plate");
  return { ...history, past: [...history.past.slice(0, -1), { ...latest, transfer }] };
}

export function transferPart(
  book: PlateBook,
  number: number,
  profile: SliceProfile,
): PlateBook | null {
  const source = activePlate(book);
  const destination = book.plates.find((p) => p.number === number);
  const { present } = source.history;
  if (!destination || source === destination || !canRemove(present)) return null;
  const incoming = editPlate(destination.history, {
    kind: "receive",
    piece: present.items[present.selected],
    bed: printableBed(profile, destination.settings),
  });
  if (incoming.issue) return null;
  const outgoing = editPlate(source.history, { kind: "remove" });
  const transfer = Symbol();
  const plates = book.plates.map((p) => {
    if (p === source) return { ...p, request: null, history: paired(outgoing, transfer) };
    if (p === destination) return { ...p, request: null, history: paired(incoming, transfer) };
    return p;
  });
  return { ...book, plates, selected: number };
}
