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
  ssh_credential_id: number | null;
  ssh_port: number;
  ssh_platform: string | null;
  health_status: HealthStatus;
  health_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

export type DeviceCreate = Pick<Device, "hostname" | "management_ip" | "vendor" | "device_type"> &
  Partial<
    Pick<
      Device,
      "model" | "site" | "rack" | "credential_id" | "snmp_port" | "ssh_credential_id" | "ssh_port" | "ssh_platform"
    >
  >;

export type DeviceUpdate = Partial<DeviceCreate>;

export type HealthStatus = "ok" | "warning" | "critical" | "unknown";
export const HEALTH_STATUSES: HealthStatus[] = ["critical", "warning", "ok", "unknown"];
export type SensorStatus = HealthStatus | "not-present";

export interface HealthSensor {
  id: number;
  kind: string;
  name: string;
  status: SensorStatus;
  source: string;
  value: number | null;
  unit: string | null;
  threshold_warning: number | null;
  threshold_critical: number | null;
  collected_at: string;
}

export interface DeviceHealth {
  status: HealthStatus;
  checked_at: string | null;
  sensors: HealthSensor[];
}

export type HealthSummary = Record<HealthStatus, number>;

export type CredentialKind = "snmp-v2c" | "snmp-v3" | "ssh";
export const AUTH_PROTOCOLS = ["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"] as const;
export const PRIV_PROTOCOLS = ["DES", "3DES", "AES", "AES192", "AES256"] as const;
export type AuthProtocol = (typeof AUTH_PROTOCOLS)[number];
export type PrivProtocol = (typeof PRIV_PROTOCOLS)[number];

export interface Credential {
  id: number;
  name: string;
  kind: CredentialKind;
  description: string | null;
  username: string | null;
  auth_protocol: AuthProtocol | null;
  priv_protocol: PrivProtocol | null;
  context_name: string | null;
  secret_fields: string[];
  device_count: number;
  created_at: string;
  updated_at: string;
}

export interface CredentialCreate {
  name: string;
  kind: CredentialKind;
  description?: string;
  community?: string;
  username?: string;
  auth_protocol?: AuthProtocol | null;
  auth_password?: string;
  priv_protocol?: PrivProtocol | null;
  priv_password?: string;
  context_name?: string;
  password?: string;
  private_key?: string;
  passphrase?: string;
  enable_secret?: string;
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
  remote_platform: string | null;
  protocol: "lldp" | "cdp";
  remote_device_id: number | null;
  discovered_at: string;
}

export interface Page<T> {
  items: T[];
  total: number;
}

export interface InventoryItem {
  id: number;
  category: string;
  ent_index: number;
  parent_index: number | null;
  name: string | null;
  description: string | null;
  model: string | null;
  serial_number: string | null;
  hardware_rev: string | null;
  firmware_rev: string | null;
  software_rev: string | null;
  manufacturer: string | null;
  is_fru: boolean | null;
  port: string | null;
  discovered_at: string;
}

export interface FirmwareChange {
  id: number;
  previous_version: string | null;
  new_version: string;
  detected_at: string;
}

export type ComplianceStatus = "compliant" | "non-compliant" | "unknown" | "no-baseline";
export const COMPLIANCE_STATUSES: ComplianceStatus[] = ["non-compliant", "unknown", "compliant", "no-baseline"];

export interface DeviceCompliance {
  device_id: number;
  hostname: string;
  vendor: string;
  model: string | null;
  device_type: DeviceType;
  firmware_version: string | null;
  status: ComplianceStatus;
  baseline_id: number | null;
  baseline_name: string | null;
  target_version: string | null;
  last_discovered_at: string | null;
}

export interface ComplianceReport {
  summary: Record<ComplianceStatus, number>;
  devices: DeviceCompliance[];
}

export interface DeviceFirmware {
  compliance: DeviceCompliance;
  history: FirmwareChange[];
}

export interface Baseline {
  id: number;
  name: string;
  vendor: string;
  model_pattern: string | null;
  device_type: DeviceType | null;
  approved_versions: string[];
  notes: string | null;
  device_count: number;
  non_compliant_count: number;
  created_at: string;
  updated_at: string;
}

export interface BaselineInput {
  name: string;
  vendor: string;
  model_pattern: string | null;
  device_type: DeviceType | null;
  approved_versions: string[];
  notes: string | null;
}

export interface TopologyNode {
  id: string;
  kind: "device" | "external";
  label: string;
  device_id: number | null;
  management_ip: string | null;
  vendor: string | null;
  model: string | null;
  device_type: DeviceType | null;
  status: DeviceStatus | null;
  health_status: HealthStatus | null;
  site: string | null;
  platform: string | null;
  description: string | null;
  x: number | null;
  y: number | null;
}

export interface TopologyLink {
  source_port: string | null;
  target_port: string | null;
  protocols: string[];
  confirmed: boolean;
}

export interface TopologyEdge {
  id: string;
  source: string;
  target: string;
  links: TopologyLink[];
}

export interface Topology {
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  sites: string[];
}
