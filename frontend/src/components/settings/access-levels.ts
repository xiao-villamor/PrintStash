import type { AccessLevel } from "@/components/settings/access-menu";
import { uiText } from "@/lib/locale";
import type { CameraRole, CollectionRole, PrinterRole } from "@/types";

export function collectionLevels(): AccessLevel<CollectionRole>[] {
  return [
    { value: "view", label: uiText("View"), detail: uiText("Open and download Models") },
    { value: "edit", label: uiText("Edit"), detail: uiText("Also upload and change Models") },
    { value: "admin", label: uiText("Admin"), detail: uiText("Also manage the collection itself") },
  ];
}

export function collectionRoleName(role: CollectionRole): string {
  return collectionLevels().find((level) => level.value === role)?.label ?? role;
}

export type PrinterChoice = PrinterRole | "none";

export function printerLevels(): AccessLevel<PrinterChoice>[] {
  return [
    { value: "none", label: uiText("No access"), detail: uiText("Hidden from this person") },
    { value: "view", label: uiText("View"), detail: uiText("Status and history") },
    { value: "print", label: uiText("Print"), detail: uiText("Send and start jobs") },
    {
      value: "control",
      label: uiText("Control"),
      detail: uiText("Pause, cancel, temperatures, homing, emergency stop"),
    },
    {
      value: "admin",
      label: uiText("Admin"),
      detail: uiText("Settings, files, routing and maintenance"),
    },
  ];
}

export type CameraChoice = CameraRole | "none";

export function cameraChoices(): { value: CameraChoice; label: string }[] {
  return [
    { value: "none", label: uiText("No access") },
    { value: "view", label: uiText("View") },
    { value: "manage", label: uiText("Manage") },
  ];
}
