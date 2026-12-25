import type {
  CollectionGrantRead,
  CollectionPermissionRead,
  PrinterPermissionRead,
  UserPrinterAccess,
} from "@/types";

export function aCollectionPermission(
  over: Partial<CollectionPermissionRead> = {},
): CollectionPermissionRead {
  return {
    collection_id: 5,
    user_id: 2,
    username: "maker",
    role: "edit",
    inherited: false,
    include_descendants: true,
    ...over,
  };
}

export function aPrinterPermission(
  over: Partial<PrinterPermissionRead> = {},
): PrinterPermissionRead {
  return {
    id: 11,
    printer_id: 4,
    user_id: 2,
    username: "maker",
    role: "print",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

export function aCollectionGrant(over: Partial<CollectionGrantRead> = {}): CollectionGrantRead {
  return {
    collection_id: 5,
    name: "Functional",
    display_path: "Functional",
    role: "edit",
    include_descendants: true,
    model_count: 12,
    ...over,
  };
}

export function aPrinterAccess(over: Partial<UserPrinterAccess> = {}): UserPrinterAccess {
  return {
    printer_id: 4,
    name: "Voron",
    group: null,
    role: null,
    camera_role: null,
    ...over,
  };
}
