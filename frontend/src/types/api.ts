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
  credential_id: number | null;
  snmp_port: number;
  sys_name: string | null;
  sys_description: string | null;
  sys_object_id: string | null;
  sys_location: string | null;
  uptime_seconds: number | null;
  discovery_plugin: string | null;
  last_discovered_at: string | null;
  last_discovery_error: string | null;
  created_at: string;
  updated_at: string;
}

export type DeviceCreate = Pick<Device, "hostname" | "management_ip" | "vendor" | "device_type"> &
  Partial<Pick<Device, "model" | "site" | "rack" | "credential_id" | "snmp_port">>;

export type DeviceUpdate = Partial<DeviceCreate>;

export type CredentialKind = "snmp-v2c" | "snmp-v3";
export const AUTH_PROTOCOLS = ["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"] as const;
export const PRIV_PROTOCOLS = ["DES", "3DES", "AES", "AES192", "AES256"] as const;
export type AuthProtocol = (typeof AUTH_PROTOCOLS)[number];
export type PrivProtocol = (typeof PRIV_PROTOCOLS)[number];

export interface Credential {
  id: number;
  name: string;
  kind: CredentialKind;
  description: string | null;
  snmp_username: string | null;
  auth_protocol: AuthProtocol | null;
  priv_protocol: PrivProtocol | null;
  context_name: string | null;
  device_count: number;
  created_at: string;
  updated_at: string;
}

export interface CredentialCreate {
  name: string;
  kind: CredentialKind;
  description?: string;
  community?: string;
  snmp_username?: string;
  auth_protocol?: AuthProtocol | null;
  auth_password?: string;
  priv_protocol?: PrivProtocol | null;
  priv_password?: string;
  context_name?: string;
}

export type RunStatus = "pending" | "running" | "success" | "failed";

export interface DiscoveryRun {
  id: number;
  device_id: number;
  status: RunStatus;
  trigger: string;
  plugin: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Neighbor {
  id: number;
  local_port: string | null;
  remote_system_name: string | null;
  remote_port: string | null;
  remote_port_description: string | null;
  remote_chassis_id: string | null;
  remote_management_ip: string | null;
  remote_system_description: string | null;
  remote_device_id: number | null;
  discovered_at: string;
}

export interface Page<T> {
  items: T[];
  total: number;
}
