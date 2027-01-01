import type { SliceProfile } from "@/types/slicing";
import { activePlate, changePlate, type PlateBook } from "./plate-book";
import { canRemove, editPlate, type EditPlate, type PlateHistory } from "./plate-state";
import { printableBed } from "./placement";

type Step = "undo" | "redo";

function checkpoint(history: PlateHistory, step: Step) {
  return step === "undo" ? history.past.at(-1) : history.future[0];
}

function participants(book: PlateBook, step: Step) {
  const active = activePlate(book);
  const target = checkpoint(active.history, step);
  if (!target) return [];
  const transfer = target.transfer;
  if (!transfer) return [active];
  const both = book.plates.filter((p) => checkpoint(p.history, step)?.transfer === transfer);
  return both.length === 2 ? both : [];
}

export function canStep(book: PlateBook, step: Step) {
  return participants(book, step).length > 0;
}

export function editBook(book: PlateBook, action: EditPlate): PlateBook {
  if (action.kind === "undo" || action.kind === "redo") {
    const affected = participants(book, action.kind);
    if (!affected.length) return book;
    const plates = book.plates.map((p) =>
      affected.includes(p) ? { ...p, request: null, history: editPlate(p.history, action) } : p,
    );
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
  return { plates, selected: number };
}
