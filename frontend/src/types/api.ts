export type Role =
  | "admin"
  | "operator"
  | "viewer"
  | "network-engineer"
  | "storage-engineer"
  | "automation";

export interface User {
  id: number;
  username: string;
  full_name: string | null;
  role: Role;
  is_active: boolean;
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export type DeviceType =
  | "switch"
  | "router"
  | "firewall"
  | "san-switch"
  | "storage"
  | "server"
  | "other";

export type DeviceStatus = "unknown" | "online" | "unreachable" | "maintenance";

export interface Device {
  id: number;
  hostname: string;
  management_ip: string;
  vendor: string;
  model: string | null;
  device_type: DeviceType;
  status: DeviceStatus;
  firmware_version: string | null;
  serial_number: string | null;
  site: string | null;
  rack: string | null;
  created_at: string;
  updated_at: string;
}

export type DeviceCreate = Pick<Device, "hostname" | "management_ip" | "vendor" | "device_type"> &
  Partial<Pick<Device, "model" | "site" | "rack">>;

export interface Page<T> {
  items: T[];
  total: number;
}
