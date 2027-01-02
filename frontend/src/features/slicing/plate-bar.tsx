import { useState } from "react";
import { Copy, Ellipsis, Eye, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { Modal } from "@/components/ui/modal";
import { TabBar } from "@/components/ui/tabs";
import { uiText } from "@/lib/locale";
import type { BuildVolume } from "@/types/slicing";
import type { Piece } from "./placement";
import { addPlate, dropPlate, maxPlates, switchPlate, type PlateBook } from "./plate-book";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  bed: BuildVolume;
  book: PlateBook;
  previews?: number[];
  disabled: boolean;
  readOnly: boolean;
  onChange: (book: PlateBook) => void;
}

function PlateThumbnail({ bed, items }: { bed: BuildVolume; items: Piece[] }) {
  const unit = Math.max(bed.width, bed.depth) / 20;
  return (
    <svg
      aria-hidden="true"
      focusable="false"
      width={bed.width / unit}
      height={bed.depth / unit}
      viewBox={`0 0 ${bed.width} ${bed.depth}`}
      overflow="hidden"
      className="pointer-events-none shrink-0 rounded-sm"
    >
      <rect
        width={bed.width}
        height={bed.depth}
        fill="var(--scene-build-plate)"
        stroke="var(--outline)"
        strokeWidth={unit * 1.5}
        rx={unit * 1.5}
      />
      <g
        fill="var(--scene-build-selection)"
        stroke="var(--scene-build-plate)"
        strokeWidth={unit / 2}
      >
        {items.map((piece, index) => {
          const width = Math.max(piece.width, 2 * unit);
          const depth = Math.max(piece.depth, 2 * unit);
          return (
            <rect
              key={index}
              x={(bed.width - width) / 2 + piece.pose.x}
              y={(bed.depth - depth) / 2 - piece.pose.y}
              width={width}
              height={depth}
              rx={unit / 2}
            />
          );
        })}
      </g>
    </svg>
  );
}

export function PlateBar({ text, bed, book, disabled, readOnly, onChange, previews }: Props) {
  const [menu, setMenu] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const full = book.plates.length === maxPlates;
  const tabs = book.plates.map(({ number, history }) => {
    const name = text("plateNumber", { number });
    return {
      key: String(number),
      label:
        book.plates.length === 1 ? (
          name
        ) : (
          <span className="inline-flex items-center gap-1.5">
            <PlateThumbnail bed={bed} items={history.present.items} />
            {name}
            {previews?.includes(number) && (
              <span title={text("preview")}>
                <Eye aria-hidden className="size-3 text-muted-foreground" />
              </span>
            )}
          </span>
        ),
    };
  });
  function apply(next: PlateBook) {
    setMenu(false);
    if (!disabled && next !== book) onChange(next);
  }
  return (
    <div className="flex min-w-0 shrink-0 items-center gap-0.5 max-w-full sm:max-w-92">
      {tabs.length > 1 ? (
        <fieldset disabled={disabled} className="min-w-0 disabled:opacity-50">
          <TabBar
            variant="framed"
            label={text("plates")}
            overflowLabel={text("plates")}
            active={String(book.selected)}
            tabs={tabs}
            className="min-w-0"
            onChange={(key) => apply(switchPlate(book, Number(key)))}
          />
        </fieldset>
      ) : (
        <span className="px-2 text-sm text-muted-foreground">{tabs[0].label}</span>
      )}
      <Button
        size="icon-sm"
        variant="ghost"
        title={text("newPlate")}
        aria-label={text("newPlate")}
        disabled={disabled || readOnly || full}
        onClick={() => apply(addPlate(book, "new"))}
      >
        <Plus className="size-4" />
      </Button>
      <DropdownMenu
        open={menu}
        onOpenChange={setMenu}
        align="start"
        role="menu"
        portal
        aria-label={text("plateOptions")}
        contentClassName="min-w-44 rounded-lg border bg-popover p-1 text-popover-foreground"
        trigger={
          <Button
            size="icon-sm"
            variant="ghost"
            disabled={disabled || readOnly}
            title={text("plateOptions")}
            aria-label={text("plateOptions")}
            aria-haspopup="menu"
            aria-expanded={menu}
            data-menu-trigger
            onClick={() => setMenu(!menu)}
          >
            <Ellipsis className="size-4" />
          </Button>
        }
      >
        <Button
          size="sm"
          role="menuitem"
          className="w-full justify-start"
          variant="ghost"
          disabled={full}
          onClick={() => apply(addPlate(book, "copy"))}
        >
          <Copy className="size-4" /> {text("copyPlate")}
        </Button>
        <Button
          size="sm"
          role="menuitem"
          className="w-full justify-start"
          variant="ghost"
          disabled={tabs.length === 1}
          onClick={() => {
            setMenu(false);
            setConfirm(true);
          }}
        >
          <Trash2 className="size-4" /> {text("removePlate")}
        </Button>
      </DropdownMenu>
      <Modal
        open={confirm}
        onClose={() => setConfirm(false)}
        variant="confirmation"
        title={text("removePlatePrompt", { number: book.selected })}
        description={text("removePlateNote")}
        footer={
          <>
            <Button variant="outline" onClick={() => setConfirm(false)}>
              {uiText("Cancel")}
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                setConfirm(false);
                apply(dropPlate(book));
              }}
            >
              {text("removePlate")}
            </Button>
          </>
        }
      />
    </div>
  );
}
