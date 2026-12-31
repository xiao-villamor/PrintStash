import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";

type Shortcut = { labelKey: MessageKey; keys: string[]; alternativeKeys?: string[] };

export function KeyboardHelp() {
  useUiLocale();
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  const mod = mac ? "⌘" : "Ctrl";
  const shift = mac ? "⇧" : "Shift";
  const alt = mac ? "⌥" : "Alt";
  const groups: { titleKey: MessageKey; noteKey?: MessageKey; rows: Shortcut[] }[] = [
    {
      titleKey: "Find and move around",
      rows: [
        { labelKey: "Search", keys: ["/"] },
        { labelKey: "Search panel", keys: [mod, shift, "F"] },
        { labelKey: "Find in collection", keys: [mod, "F"] },
        { labelKey: "Collections panel", keys: [mod, shift, "E"] },
        { labelKey: "Show or hide the sidebar", keys: [mod, "B"] },
        { labelKey: "Show or hide details", keys: [mod, alt, "B"] },
        {
          labelKey: "Move in the collection tree",
          keys: ["↑", "↓", "←", "→"],
          alternativeKeys: ["W", "A", "S", "D"],
        },
        { labelKey: "Focus Library results", keys: ["G"] },
        { labelKey: "Move between Library results", keys: ["↑", "↓", "←", "→"] },
      ],
    },
    {
      titleKey: "In the find bar",
      noteKey: "With the find bar open",
      rows: [
        { labelKey: "Next match", keys: ["Enter"] },
        { labelKey: "Previous match", keys: [shift, "Enter"] },
        { labelKey: "Close the find bar", keys: ["Esc"] },
      ],
    },
    {
      titleKey: "Models",
      rows: [
        { labelKey: "Close details, then clear the selection", keys: ["Esc"] },
        { labelKey: "Open the actions menu", keys: [shift, "F10"] },
        { labelKey: "Rename this collection", keys: ["F2"] },
        { labelKey: "Undo the last change", keys: [mod, "Z"] },
        { labelKey: "Show this list", keys: ["?"] },
      ],
    },
    {
      titleKey: "Print results",
      noteKey: "With focus in a model's G-code revisions",
      rows: [
        { labelKey: "Choose a revision", keys: ["↑", "↓"] },
        { labelKey: "Log a print that came out OK", keys: ["1"] },
        { labelKey: "Log a failed print, with a note", keys: ["2"] },
        { labelKey: "Save the failure note", keys: [mod, "Enter"] },
      ],
    },
  ];
  return (
    <div className="keyboard-help-grid min-h-0 overflow-y-auto px-6 pb-6 pt-2">
      {groups.map(({ titleKey, noteKey, rows }) => (
        <section key={titleKey} className="min-w-0">
          <h3 className="mb-1.5 pt-4 text-xs font-medium text-muted-foreground">
            {uiText(titleKey)}
          </h3>
          {noteKey && <p className="mb-1.5 text-xs text-muted-foreground">{uiText(noteKey)}</p>}
          <dl>
            {rows.map(({ labelKey, keys, alternativeKeys }) => (
              <div
                key={labelKey}
                className="flex min-h-8 items-center gap-3 border-b border-border py-1.25"
              >
                <dt className="min-w-0 flex-1 text-field leading-[1.4]">{uiText(labelKey)}</dt>
                <dd className="m-0 flex shrink-0 flex-col items-end gap-1">
                  {(alternativeKeys ? [keys, alternativeKeys] : [keys]).map((keySet) => (
                    <span key={keySet.join(" ")} className="flex gap-1">
                      {keySet.map((key, index) => (
                        <kbd
                          key={`${index}:${key}`}
                          className="h-6 min-w-6 rounded-md border border-border border-b-2 bg-muted px-1.5 text-center font-mono text-xs leading-[21px] text-foreground"
                        >
                          {key}
                        </kbd>
                      ))}
                    </span>
                  ))}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      ))}
    </div>
  );
}
