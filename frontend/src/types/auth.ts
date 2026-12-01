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
  | "library_write";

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
