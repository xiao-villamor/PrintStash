import type { FilamentSlot, PlateLayout, SliceSettings, SliceStatus } from "@/types/slicing";
import { atPose, origin, type Piece } from "./placement";
import { fields } from "./settings";
import { plateHistory, sliceObjects, type PlateHistory } from "./plate-state";

export const maxPlates = 16;

export interface LoadedPlate {
  number: number;
  items: Piece[];
}

interface EditorPlate {
  number: number;
  history: PlateHistory;
  settings: SliceSettings;
  matchingOverrides: { defaults: SliceSettings; keys: (keyof SliceSettings)[] } | null;
  request: string | null;
  imported: string | null;
}

export interface PlateBook {
  filaments?: FilamentSlot[];
  selected: number;
  plates: EditorPlate[];
}

export function createBook(
  loaded: LoadedPlate[],
  defaults: SliceSettings,
  replay: SliceStatus | null,
): PlateBook {
  const configuration = replay?.plan.configuration;
  const selected = configuration?.plate_number ?? loaded[0].number;
  const plates = loaded.map(({ number, items }) => {
    const sibling = configuration?.other_plates.find((item) => item.number === number);
    const settings = number === selected ? configuration?.settings : sibling?.settings;
    return {
      number,
      history: plateHistory(items),
      settings: settings ?? defaults,
      matchingOverrides: null,
      request: replay && number === selected ? replay.id : null,
      imported: null,
    };
  });
  const filaments = configuration?.filaments;
  return {
    selected,
    plates: plates.sort((a, b) => a.number - b.number),
    ...(filaments?.length && { filaments }),
  };
}

export function activePlate(book: PlateBook) {
  const current = book.plates.find((item) => item.number === book.selected);
  if (!current) throw new RangeError("slicing_invalid_plate");
  return current;
}

export function changePlate(
  book: PlateBook,
  changes: Partial<Omit<EditorPlate, "number" | "matchingOverrides">>,
): PlateBook {
  const plates = book.plates.map((item) => {
    if (item.number !== book.selected) return item;
    const updated = { ...item, ...changes };
    const { settings } = changes;
    const retained = item.matchingOverrides;
    if (settings && retained) {
      const keys = retained.keys.filter((key) => item.settings[key] === settings[key]);
      updated.matchingOverrides =
        !keys.length || settings === retained.defaults || changes.imported
          ? null
          : { ...retained, keys };
    }
    return updated;
  });
  return { ...book, plates };
}

export function clearPrinterSupplies(book: PlateBook): PlateBook {
  const cleaned = new Map<FilamentSlot[], FilamentSlot[]>();
  function palette(slots: FilamentSlot[] | undefined) {
    if (!slots) return;
    const known = cleaned.get(slots);
    if (known) return known;
    if (!slots.some((slot) => slot.supply && "feed_id" in slot.supply)) return slots;
    const next = slots.map((slot) => {
      const { supply, ...base } = slot;
      return supply && "feed_id" in supply ? base : slot;
    });
    cleaned.set(slots, next);
    return next;
  }
  function checkpoint(state: PlateHistory["past"][number]) {
    if (!state.palette) return state;
    const before = palette(state.palette.before);
    const after = palette(state.palette.after);
    return before === state.palette.before && after === state.palette.after
      ? state
      : { ...state, palette: { before, after } };
  }
  const filaments = palette(book.filaments);
  const plates = book.plates.map((plate) => {
    const { history } = plate;
    const past = history.past.map(checkpoint);
    const future = history.future.map(checkpoint);
    return { ...plate, history: { ...history, past, future } };
  });
  return cleaned.size ? { ...book, filaments, plates } : book;
}

export function resetResults(book: PlateBook): PlateBook {
  return { ...book, plates: book.plates.map((item) => ({ ...item, request: null })) };
}

export function changeProcess(
  book: PlateBook,
  previous: SliceSettings,
  defaults: SliceSettings,
): PlateBook {
  const plates = book.plates.map((plate) => {
    const settings = { ...defaults };
    const keys: (keyof SliceSettings)[] = [];
    function preserve<K extends keyof SliceSettings>(key: K) {
      if (plate.settings[key] === previous[key] && !plate.matchingOverrides?.keys.includes(key))
        return;
      settings[key] = plate.settings[key];
      if (settings[key] === defaults[key]) keys.push(key);
    }
    if (plate.number !== book.selected) {
      for (const field of fields) preserve(field.key);
      if (plate.settings.expert) preserve("expert");
    }
    return {
      ...plate,
      settings,
      matchingOverrides: keys.length ? { defaults, keys } : null,
      request: null,
      imported: null,
    };
  });
  return { ...book, plates };
}

export function switchPlate(book: PlateBook, number: number): PlateBook {
  return book.selected !== number && book.plates.some((item) => item.number === number)
    ? { ...book, selected: number }
    : book;
}

export function addPlate(book: PlateBook, kind: "new" | "copy"): PlateBook {
  if (book.plates.length >= maxPlates) return book;
  let number = 1;
  while (book.plates.some((item) => item.number === number)) number++;
  const current = activePlate(book);
  const items = current.history.present.items;
  const source = items.find((item) => !item.source.file);
  if (!source) throw new RangeError("slicing_invalid_source");
  const history = plateHistory(kind === "copy" ? [...items] : [atPose(source.source, origin)]);
  const next = { ...current, number, history, request: null };
  return {
    ...book,
    selected: number,
    plates: [...book.plates, next].sort((a, b) => a.number - b.number),
  };
}

export function dropPlate(book: PlateBook): PlateBook {
  if (book.plates.length === 1) return book;
  const index = book.plates.indexOf(activePlate(book));
  const plates = book.plates.filter((item) => item.number !== book.selected);
  return { ...book, selected: plates[Math.min(index, plates.length - 1)].number, plates };
}

export function snapshot(book: PlateBook) {
  const current = activePlate(book);
  const files: File[] = [];
  function layout(plate: EditorPlate): PlateLayout {
    const { objects } = sliceObjects(plate.history.present.items, files);
    return { number: plate.number, settings: plate.settings, objects };
  }
  const { number: plate_number, objects, settings } = layout(current);
  const other_plates = book.plates.filter((item) => item !== current).map(layout);
  return {
    files,
    plate_number,
    objects,
    settings,
    other_plates,
    ...(book.filaments?.length && { filaments: book.filaments }),
  };
}
