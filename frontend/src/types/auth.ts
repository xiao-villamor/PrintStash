import type { CollectionRole } from "./models";
import type { CameraRole, PrinterRole } from "./printers";

export interface LoginRequest {
  username: string;
  password?: string;
  remember_me?: boolean;
  api_key?: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token?: string | null;
  scope?: string;
  token_type: string;
}

export interface UserRead {
  id: number;
  username: string;
  email: string | null;
  is_superuser: boolean;
  is_active: boolean;
  oidc_managed?: boolean;
  avatar_version?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AuthProvidersRead {
  oidc_enabled: boolean;
  oidc_display_name: string;
}

export interface UserCreate {
  username: string;
  password: string;
  email?: string | null;
}

export interface UserUpdate {
  email?: string | null;
  is_superuser?: boolean;
  is_active?: boolean;
}

export interface UserPasswordUpdate {
  password: string;
}

export type ApiKeyAccess =
  | "account"
  | "library_read"
  | "library_upload"
  | "library_edit"
  | "library_write"
  | "slicer_print";

export interface ApiKeyOptions {
  access?: ApiKeyAccess;
  expires_at?: string;
}

export interface ApiKeyRead {
  id: number;
  name: string;
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  access: ApiKeyAccess;
  expires_at: string | null;
}

export interface ApiKeyCreateResponse extends ApiKeyRead {
  api_key: string;
}

export interface UserAccessCounts {
  user_id: number;
  collections: number;
  printers: number;
}

export interface UserAccessOverview {
  printer_count: number;
  users: UserAccessCounts[];
}

export interface UserPrinterAccess {
  printer_id: number;
  name: string;
  group: string | null;
  role: PrinterRole | null;
  camera_role: CameraRole | null;
}

export interface CollectionGrantRead {
  collection_id: number;
  name: string;
  display_path: string;
  role: CollectionRole;
  include_descendants: boolean;
  model_count: number;
}

export interface CollectionGrantPage {
  items: CollectionGrantRead[];
  next_cursor: string | null;
}

export interface CollectionGrantCreate {
  collection_ids: number[];
  role: CollectionRole;
  include_descendants: boolean;
}
