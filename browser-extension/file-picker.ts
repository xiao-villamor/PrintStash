import type { BrowserCaptureMessage } from "./capture-adapter.ts";
import type { CaptureSelection } from "./capture-selection.ts";
import { profileSummary } from "./print-profile.ts";

type Candidate = BrowserCaptureMessage["candidates"][number];
const PAGE_SIZE = 100;

interface FileOption {
  candidate: Candidate;
  selected: boolean;
  summary: string;
  searchText: string;
}

function sizeLabel(bytes: number) {
  return bytes >= 1024 * 1024
    ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function fileRow(row: FileOption, changed: () => void) {
  const { candidate, summary } = row;
  const label = document.createElement("label");
  label.className = "candidate-option";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = row.selected;
  input.addEventListener("change", () => {
    row.selected = input.checked;
    changed();
  });
  const copy = document.createElement("span");
  copy.className = "candidate-copy";
  const filename = document.createElement("span");
  filename.className = "candidate-filename";
  filename.textContent = candidate.filename;
  filename.title = candidate.filename;
  copy.append(filename);
  const size = document.createElement("span");
  size.className = "candidate-size";
  const bytes = candidate.sizeBytes ?? candidate.listedBytes;
  size.textContent = bytes ? sizeLabel(bytes) : "";
  if (summary) {
    const name = candidate.profile?.name;
    if (name && name !== candidate.filename && name !== candidate.filename.replace(/\.3mf$/i, "")) {
      const profile = document.createElement("span");
      profile.textContent = name;
      profile.className = "candidate-profile";
      copy.append(profile);
    }
    const facts = document.createElement("small");
    facts.className = "candidate-facts";
    facts.textContent = summary;
    facts.title = facts.textContent;
    copy.append(facts);
  }
  label.append(input, copy, size);
  return label;
}

interface FileControls {
  viewport: HTMLElement;
  list: HTMLElement;
  search: HTMLInputElement;
  toggle: HTMLButtonElement;
  empty: HTMLElement;
  outside: HTMLElement;
  count: HTMLElement;
  showAll: HTMLButtonElement;
  paging: HTMLElement;
  range: HTMLElement;
  previous: HTMLButtonElement;
  next: HTMLButtonElement;
}

/** Filtering scopes the bulk action. The summary and upload always use every checked row. */
export function filePicker(controls: FileControls, onChange: () => void) {
  const { list, search, toggle, empty, outside, count, showAll } = controls;
  const { paging, range, previous, next } = controls;
  let rows: FileOption[] = [];
  let matches: FileOption[] = [];
  let first = 0;
  // The DOM contains only one page. Selection belongs to the whole catalogue.
  function renderPage() {
    const page = matches.slice(first, first + PAGE_SIZE);
    list.replaceChildren(...page.map((row) => fileRow(row, changed)));
    paging.hidden = matches.length <= PAGE_SIZE;
    previous.disabled = first === 0;
    next.disabled = first + page.length >= matches.length;
    range.textContent = paging.hidden
      ? ""
      : `${first + 1}–${first + page.length} of ${matches.length}`;
  }
  function moveTo(start: number) {
    first = start;
    renderPage();
    controls.viewport.scrollTop = 0;
  }
  previous.addEventListener("click", () => moveTo(first - PAGE_SIZE));
  next.addEventListener("click", () => moveTo(first + PAGE_SIZE));
  function update() {
    const filtered = search.value.trim() !== "";
    const allChecked = matches.length > 0 && matches.every((row) => row.selected);
    empty.hidden = !rows.length || matches.length > 0;
    toggle.disabled = !matches.length;
    const selectLabel = filtered ? "Select matches" : "Select all";
    const clearLabel = filtered ? "Clear matches" : "Select none";
    toggle.textContent = allChecked ? clearLabel : selectLabel;
    const hidden = filtered
      ? rows.filter((row) => row.selected).length - matches.filter((row) => row.selected).length
      : 0;
    outside.hidden = hidden === 0;
    count.textContent = hidden ? `${hidden} selected outside this search` : "";
  }
  function filter() {
    const query = search.value.trim().toLowerCase();
    matches = query ? rows.filter((row) => row.searchText.includes(query)) : rows;
    moveTo(0);
    update();
  }
  function clearSearch() {
    search.value = "";
    filter();
    search.focus();
  }
  function changed() {
    update();
    onChange();
  }
  search.addEventListener("input", filter);
  showAll.addEventListener("click", clearSearch);
  search.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !search.value) return;
    event.preventDefault();
    event.stopPropagation();
    clearSearch();
  });
  toggle.addEventListener("click", () => {
    const select = matches.some((row) => !row.selected);
    for (const row of matches) row.selected = select;
    renderPage();
    changed();
  });
  return {
    setFiles(candidates: readonly Candidate[], defaults: CaptureSelection) {
      const selected = new Set(
        defaults.kind === "selected" ? defaults.files.map((file) => file.id) : [],
      );
      search.value = "";
      search.hidden = candidates.length < 2;
      rows = candidates.map((candidate) => {
        const summary = candidate.profile ? profileSummary(candidate.profile) : "";
        return {
          candidate,
          summary,
          selected: selected.has(candidate.id),
          searchText: [candidate.filename, candidate.profile?.name, summary]
            .join(" ")
            .toLowerCase(),
        };
      });
      filter();
    },
    clear() {
      rows = [];
      search.value = "";
      filter();
    },
    focus() {
      if (search.hidden) list.querySelector("input")?.focus();
      else search.focus();
    },
    selectedFiles: () => rows.filter((row) => row.selected).map((row) => row.candidate),
  };
}
