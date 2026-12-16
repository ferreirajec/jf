export type Role =
  | "admin"
  | "operator"
  | "viewer"
  | "network-engineer"
  | "storage-engineer"
  | "automation"
  | "auditor";

export interface User {
  id: number;
  username: string;
  full_name: string | null;
  role: Role;
  is_active: boolean;
  must_change_password: boolean;
  locked_until: string | null;
  last_login_at: string | null;
  password_changed_at: string | null;
  created_at: string | null;
}

export interface UserCreate {
  username: string;
  full_name?: string;
  password: string;
  role: Role;
  must_change_password: boolean;
}

export type UserUpdate = Partial<Pick<User, "full_name" | "role" | "is_active">>;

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
  | "hypervisor"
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
  ssh_host_key: string | null;
  ssh_host_key_fingerprint: string | null;
  ssh_host_key_seen_at: string | null;
  ssh_legacy_algorithms: boolean;
  api_credential_id: number | null;
  api_port: number;
  api_platform: string | null;
  api_verify_tls: boolean;
  health_status: HealthStatus;
  health_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

export type DeviceCreate = Pick<Device, "hostname" | "management_ip" | "vendor" | "device_type"> &
  Partial<
    Pick<
      Device,
      | "model"
      | "site"
      | "rack"
      | "credential_id"
      | "snmp_port"
      | "ssh_credential_id"
      | "ssh_port"
      | "ssh_platform"
      | "ssh_legacy_algorithms"
      | "api_credential_id"
      | "api_port"
      | "api_platform"
      | "api_verify_tls"
    >
  >;

export type DeviceUpdate = Partial<DeviceCreate>;

export type ConnectionProtocol = "snmp" | "ssh" | "api";

export interface ConnectionStep {
  name: string;
  ok: boolean;
  detail: string;
  /** Passed, but worth a look (legacy SSH algorithms, host key not stored yet). */
  warning: boolean;
}

export interface ConnectionResult {
  protocol: ConnectionProtocol;
  ok: boolean;
  steps: ConnectionStep[];
  hint: string | null;
  elapsed_ms: number;
}

export interface ConnectionTest {
  ok: boolean;
  tested_at: string;
  results: ConnectionResult[];
}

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

export type CredentialKind = "snmp-v2c" | "snmp-v3" | "ssh" | "api";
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
  secret_source: "database" | "vault";
  vault_mount: string | null;
  vault_path: string | null;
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
  vault_path?: string;
  vault_mount?: string;
}

export interface VaultStatus {
  configured: boolean;
  address: string | null;
  auth_method: string;
  namespace: string | null;
  kv_mount: string;
  kv_version: number;
  reachable: boolean;
  sealed: boolean | null;
  version: string | null;
  authenticated: boolean;
  error: string | null;
}

export interface VaultCheck {
  ok: boolean;
  fields: string[];
  error: string | null;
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
  protocol: "lldp" | "cdp" | "fc";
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

// --- jobs and firmware upgrades ---------------------------------------------------------

export const UPGRADE_PLATFORMS = ["cisco_ios", "cisco_xe", "cisco_nxos", "arista_eos", "netapp_ontap", "hpe_nimble"] as const;
export type UpgradePlatform = (typeof UPGRADE_PLATFORMS)[number];

export interface FirmwareImage {
  id: number;
  vendor: string;
  platform: UpgradePlatform;
  model_pattern: string | null;
  version: string;
  filename: string;
  source_url: string | null;
  size_bytes: number | null;
  md5: string | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export type FirmwareImageInput = Omit<FirmwareImage, "id" | "created_at" | "updated_at">;

export interface ImageDevice {
  device_id: number;
  hostname: string;
  vendor: string;
  model: string | null;
  site: string | null;
  firmware_version: string | null;
  ssh_platform: string | null;
  eligible: boolean;
  reason: string | null;
  up_to_date: boolean;
  busy_job_id: number | null;
}

export type JobStatus =
  | "pending-approval"
  | "scheduled"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "rejected";
export const ACTIVE_JOB_STATUSES: JobStatus[] = ["pending-approval", "scheduled", "queued", "running"];
export type TargetStatus = "pending" | "running" | "succeeded" | "failed" | "skipped" | "cancelled";
export type JobAction = "approve" | "reject" | "cancel";

export interface UpgradeParams {
  vendor: string;
  platform: string;
  version: string;
  filename: string;
  source_url: string | null;
  size_bytes: number | null;
  md5: string | null;
  reload: boolean;
  copy_vrf: string | null;
}

export type StorageOperation = "create-volume" | "resize-volume" | "delete-volume";
export type StorageProtocol = "nfs" | "iscsi" | "fc" | "none";

export interface StorageParams {
  operation: StorageOperation;
  platform: string;
  svm: string;
  name: string;
  pool: string | null;
  size_bytes: number | null;
  protocol: StorageProtocol | null;
  nfs_clients: string[];
  initiators: string[];
  os_type: string | null;
  lun_size_bytes: number | null;
}

export type JobKind = "firmware-upgrade" | "storage-provision";

export interface Job {
  id: number;
  kind: JobKind;
  name: string;
  status: JobStatus;
  dry_run: boolean;
  /** UpgradeParams for firmware-upgrade jobs, StorageParams for storage-provision: see jobParams(). */
  params: UpgradeParams & StorageParams;
  image_id: number | null;
  concurrency: number;
  max_failures: number;
  scheduled_at: string | null;
  window_end: string | null;
  comment: string | null;
  created_by: string | null;
  approved_by: string | null;
  approved_at: string | null;
  cancel_requested: boolean;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  target_count: number;
  target_status: Partial<Record<TargetStatus, number>>;
  actions: JobAction[];
}

export interface JobTarget {
  id: number;
  device_id: number | null;
  hostname: string;
  position: number;
  status: TargetStatus;
  step: string | null;
  message: string | null;
  version_before: string | null;
  version_after: string | null;
  started_at: string | null;
  finished_at: string | null;
  log: string;
}

export interface JobEvent {
  id: number;
  action: string;
  detail: string | null;
  username: string | null;
  created_at: string;
}

export interface JobDetail extends Job {
  targets: JobTarget[];
  events: JobEvent[];
}

export interface JobSummary {
  by_status: Partial<Record<JobStatus, number>>;
  active: number;
  awaiting_my_approval: number;
}

export interface UpgradeJobCreate {
  image_id: number;
  device_ids: number[];
  name?: string | null;
  reload: boolean;
  dry_run: boolean;
  copy_vrf?: string | null;
  concurrency: number;
  max_failures: number;
  scheduled_at?: string | null;
  window_end?: string | null;
  comment?: string | null;
}

export interface DeviceJob {
  job_id: number;
  job_name: string;
  job_status: JobStatus;
  dry_run: boolean;
  status: TargetStatus;
  message: string | null;
  version_before: string | null;
  version_after: string | null;
  created_at: string;
  finished_at: string | null;
}

// --- storage ----------------------------------------------------------------------------

export interface StoragePool {
  name: string;
  state: string | null;
  node: string | null;
  size_bytes: number | null;
  used_bytes: number | null;
  available_bytes: number | null;
}

export interface StorageSvm {
  name: string;
  state: string | null;
  protocols: string[];
  interfaces?: SvmInterface[];
}

export interface SvmInterface {
  name: string;
  kind: "ip" | "fc";
  address: string | null;
  wwpn: string | null;
  protocols: string[];
  node: string | null;
  port: string | null;
  state: string | null;
}

export interface StorageVolume {
  id: number;
  device_id: number;
  hostname: string | null;
  name: string;
  state: string | null;
  svm: string | null;
  pool: string | null;
  size_bytes: number | null;
  used_bytes: number | null;
  available_bytes: number | null;
  nas_path: string | null;
  export_policy: string | null;
  is_svm_root: boolean;
  lun_count: number;
  busy_job_id: number | null;
}

export interface StorageLun {
  name: string;
  state: string | null;
  svm: string | null;
  volume: string | null;
  size_bytes: number | null;
  os_type: string | null;
  igroups: string[];
  naa?: string | null; // the SCSI id hosts see, when not derived from the serial (HPE)
}

export interface StorageSystem {
  device_id: number;
  hostname: string;
  management_ip: string;
  vendor: string | null;
  model: string | null;
  firmware_version: string | null;
  site: string | null;
  status: DeviceStatus;
  api_platform: string | null;
  has_api_credential: boolean;
  discovered_at: string | null;
  pool_count: number;
  svm_count: number;
  volume_count: number;
  lun_count: number;
  size_bytes: number;
  used_bytes: number;
  available_bytes: number;
  provisioned_bytes: number;
  readiness?: ReadinessBrief | null; // the latest upgrade readiness check, null if never checked
}

export type ReadinessTrigger = "manual" | "scheduled";

export interface ReadinessBrief {
  checked_at: string;
  trigger: ReadinessTrigger;
  ready: boolean;
  errors: number;
  warnings: number;
  summary: string;
  failure: string | null; // set when the array could not be read
}

export interface StorageSummary {
  systems: StorageSystem[];
  size_bytes: number;
  used_bytes: number;
  available_bytes: number;
  provisioned_bytes: number;
  volume_count: number;
  lun_count: number;
  active_jobs: number;
  max_pool_usage_percent: number;
}

export interface StorageSystemDetail extends StorageSystem {
  pools: StoragePool[];
  svms: StorageSvm[];
  volumes: StorageVolume[];
  luns: StorageLun[];
}

export type ReadinessStatus = "ok" | "info" | "warning" | "error";

export interface ReadinessCheck {
  area: string;
  status: ReadinessStatus;
  detail: string;
}

export interface ReadinessReport {
  device_id: number;
  hostname: string;
  checked_at: string;
  trigger?: ReadinessTrigger;
  ready: boolean;
  errors?: number;
  warnings?: number;
  summary: string;
  failure?: string | null;
  checks: ReadinessCheck[];
}

export interface StorageJobCreate {
  device_id: number;
  operation: StorageOperation;
  svm: string;
  name: string;
  pool?: string | null;
  size_gib?: number | null;
  protocol?: StorageProtocol;
  nfs_clients?: string[];
  initiators?: string[];
  os_type?: string;
  lun_size_gib?: number | null;
  dry_run: boolean;
  scheduled_at?: string | null;
  window_end?: string | null;
  comment?: string | null;
}

export type AlertSeverity = "info" | "warning" | "critical";
export type AlertCategory = "compliance" | "health" | "reachability" | "capacity" | "job" | "san" | "hci" | "vlan" | "readiness";
export type AlertStatus = "open" | "acknowledged" | "resolved";
export const ALERT_CATEGORIES: AlertCategory[] = ["reachability", "health", "compliance", "capacity", "san", "hci", "vlan", "readiness", "job"];

export interface Alert {
  id: number;
  key: string;
  category: AlertCategory;
  severity: AlertSeverity;
  status: AlertStatus;
  device_id: number | null;
  job_id: number | null;
  hostname: string | null;
  title: string;
  detail: string | null;
  first_seen_at: string;
  last_seen_at: string;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  resolved_at: string | null;
  resolved_by: string | null;
  can_resolve: boolean;
}

export interface AlertList {
  items: Alert[];
  total: number;
}

export interface AlertSummary {
  critical: number;
  warning: number;
  info: number;
  open: number;
}

export interface AlertEvaluation {
  opened: number;
  escalated: number;
  resolved: number;
  notifications: number;
}

export type ChannelKind = "email" | "webhook";
export type WebhookFormat = "generic" | "slack" | "teams";

export interface NotificationChannel {
  id: number;
  name: string;
  kind: ChannelKind;
  enabled: boolean;
  min_severity: AlertSeverity;
  categories: AlertCategory[];
  notify_resolved: boolean;
  recipients: string[];
  webhook_format: WebhookFormat | null;
  has_webhook_url: boolean;
  webhook_host: string | null;
  last_sent_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface ChannelWrite {
  name?: string;
  kind?: ChannelKind;
  enabled?: boolean;
  min_severity?: AlertSeverity;
  categories?: AlertCategory[];
  notify_resolved?: boolean;
  recipients?: string[];
  webhook_format?: WebhookFormat | null;
  webhook_url?: string;
}

// --- Fibre Channel SAN ---------------------------------------------------------------------

export interface SanFabricSwitch {
  device_id: number;
  hostname: string;
  model: string | null;
  firmware_version: string | null;
  principal: boolean;
  domain_id: number | null;
  switch_wwn: string | null;
}

export interface SanFabric {
  key: string;
  name: string;
  vsan: number | null;
  zoneset: string | null;
  switches: SanFabricSwitch[];
  initiators: number;
  targets: number;
  logins: number;
  ports_online: number;
  ports_total: number;
}

export interface SanSwitch {
  device_id: number;
  hostname: string;
  management_ip: string;
  vendor: string | null;
  model: string | null;
  firmware_version: string | null;
  status: DeviceStatus;
  switch_wwn: string | null;
  domain_id: number | null;
  zoneset: string | null;
  fabrics: string[];
  ports_total: number;
  ports_online: number;
  ports_with_errors: number;
  logins: number;
  zones: number;
  discovered_at: string | null;
}

export interface SanPort {
  name: string;
  index: number | null;
  state: string | null;
  online: boolean;
  port_type: string | null;
  speed: string | null;
  wwpn: string | null;
  vsan: number | null;
  neighbor: string | null;
  port_channel: string | null;
  detail: string | null;
  crc_errors: number | null;
  link_failures: number | null;
  sync_losses: number | null;
  signal_losses: number | null;
}

export type SanLoginKind = "initiator" | "target" | "initiator+target" | "unknown";

export interface SanLogin {
  device_id: number;
  hostname: string | null;
  fabric_name: string | null;
  port: string | null;
  wwpn: string;
  wwnn: string | null;
  fcid: string | null;
  vsan: number | null;
  kind: SanLoginKind;
  alias: string | null;
  symbolic: string | null;
  vendor: string | null;
  zones: string[];
}

export interface SanZone {
  device_id: number;
  hostname: string | null;
  zoneset: string | null;
  name: string;
  vsan: number | null;
  members: string[];
}

export interface SanSwitchDetail {
  switch: SanSwitch;
  ports: SanPort[];
  logins: SanLogin[];
  zones: SanZone[];
}

export interface SanRedundancyGroup {
  name: string;
  kind: "host" | "storage";
  fabrics: string[];
  wwpns: string[];
  status: "ok" | "single-fabric";
}

export interface SanRedundancy {
  fabrics: number;
  groups: SanRedundancyGroup[];
  ungrouped: string[];
}

// --- audit trail ---

export type AuditOutcome = "success" | "failure" | "denied";

export interface AuditEvent {
  id: number;
  at: string;
  user_id: number | null;
  username: string | null;
  role: string | null;
  action: string;
  method: string;
  path: string;
  status_code: number;
  outcome: AuditOutcome;
  target_type: string | null;
  target_id: string | null;
  target_name: string | null;
  detail: Record<string, unknown> | null;
  source_ip: string | null;
  user_agent: string | null;
  request_id: string | null;
}

export interface AuditList {
  items: AuditEvent[];
  total: number;
}

export interface AuditFilters {
  user?: string;
  action?: string;
  outcome?: AuditOutcome;
  target_type?: string;
  since?: string;
  until?: string;
  q?: string;
}

// --- compute (virtualisation managers: vCenter, Hyper-V, HPE VM Essentials) ---------------

export interface ComputeOwned {
  id: number;
  device_id: number;
  manager: string | null;
  name: string;
  ref: string | null;
  datacenter: string | null;
  discovered_at: string;
}

export interface ComputeCluster extends ComputeOwned {
  host_count: number | null;
  cpu_mhz: number | null;
  memory_bytes: number | null;
  ha_enabled: boolean | null;
  drs_enabled: boolean | null;
  vm_count: number;
}

export interface NicPeer {
  protocol: "cdp" | "lldp";
  system: string | null;
  port: string | null;
  address: string | null;
  chassis_id: string | null;
  platform: string | null;
  vlan: number | null;
}

export interface HostNic {
  name: string;
  mac: string | null;
  speed_mbps: number | null;
  link_up: boolean | null;
  switch: string | null;
  peer: NicPeer | null;
  portgroups?: string[];
  vlans?: string[];
  roles?: string[];
}

export interface VmkernelInfo {
  name: string;
  ip: string | null;
  portgroup: string | null;
  vlan: string | null;
  switch: string | null;
  mtu: number | null;
  services: string[];
  uplinks: string[];
}

export interface HostHba {
  name: string;
  kind: "fc" | "fcoe" | "iscsi" | "local" | string;
  wwpn: string | null;
  wwnn: string | null;
  iqn: string | null;
  model: string | null;
  status: string | null;
  targets?: string[];
  bound_nics?: string[];
}

export interface ComputeHost extends ComputeOwned {
  cluster: string | null;
  uuid: string | null;
  vendor: string | null;
  model: string | null;
  serial_number: string | null;
  cpu_model: string | null;
  cpu_sockets: number | null;
  cpu_cores: number | null;
  cpu_threads: number | null;
  cpu_mhz: number | null;
  memory_bytes: number | null;
  hypervisor: string | null;
  version: string | null;
  connection_state: string | null;
  power_state: string | null;
  maintenance: boolean;
  management_ip: string | null;
  vm_count: number;
  nics: HostNic[];
  hbas: HostHba[];
  vmkernels?: VmkernelInfo[];
  server_device_id: number | null;
}

export type PowerState = "on" | "off" | "suspended" | "unknown";

export interface ComputeVm extends ComputeOwned {
  uuid: string | null;
  instance_uuid: string | null;
  host: string | null;
  cluster: string | null;
  folder: string | null;
  power_state: PowerState | null;
  template: boolean;
  guest_os: string | null;
  guest_hostname: string | null;
  ip_addresses: string[];
  cpu_count: number | null;
  memory_bytes: number | null;
  provisioned_bytes: number | null;
  used_bytes: number | null;
  tools_status: string | null;
  version: string | null;
  nics: { label: string; mac: string | null; network: string | null; connected: boolean | null; ip_addresses: string[] }[];
  disks: { label: string; size_bytes: number | null; datastore: string | null; path: string | null; thin: boolean | null }[];
  datastores: string[];
  networks: string[];
}

export interface ComputeVmList {
  items: ComputeVm[];
  total: number;
}

export interface ComputeVmFilters {
  device_id?: string;
  cluster?: string;
  host?: string;
  datastore?: string;
  network?: string;
  power_state?: string;
  templates?: string;
  q?: string;
}

export interface ComputeDatastore extends ComputeOwned {
  kind: string | null;
  capacity_bytes: number | null;
  free_bytes: number | null;
  url: string | null;
  accessible: boolean | null;
  remote_host: string | null;
  remote_path: string | null;
  devices: string[];
  hosts: string[];
  vm_count: number;
}

export interface ComputeNetwork extends ComputeOwned {
  kind: string | null;
  switch: string | null;
  vlan: string | null;
  hosts: string[];
  vm_count: number;
}

export type ConnectionKind = "network" | "san" | "iscsi" | "storage";
export type ConnectionStatus = "matched" | "unmatched" | "ambiguous" | "down";

export interface ComputeConnection {
  kind: ConnectionKind;
  manager_id: number;
  source: string;
  source_port: string | null;
  source_detail: string | null;
  target_device_id: number | null;
  target_name: string | null;
  target_port: string | null;
  target_detail: string | null;
  via: string[];
  status: ConnectionStatus;
  vlans?: string[];
  roles?: string[];
  switch_port?: SwitchPortConfig | null;
  issues?: string[];
}

/** The layer-2 configuration of the switch port a host NIC is plugged into. */
export interface SwitchPortConfig {
  name: string;
  mode: SwitchPortMode | null;
  access_vlan: number | null;
  native_vlan: number | null;
  allowed_vlans: string | null;
}

export type SwitchPortMode = "access" | "trunk" | "routed" | "other";

export interface SwitchPortRow {
  name: string;
  mode: SwitchPortMode | null;
  access_vlan: number | null;
  native_vlan: number | null;
  allowed_vlans: string | null;
  voice_vlan: number | null;
  mac_count: number;
  neighbor: string | null;
  hosts: string[];
  host_vlans: string[];
  issues: string[];
}

export interface MacEntryRow {
  mac: string;
  port: string;
  vlan: number | null;
  static: boolean;
}

export interface ComputeManager {
  device_id: number;
  hostname: string;
  management_ip: string;
  platform: string | null;
  model: string | null;
  version: string | null;
  status: DeviceStatus;
  last_discovered_at: string | null;
  last_discovery_error: string | null;
  clusters: number;
  hosts: number;
  vms: number;
  vms_on: number;
}

export interface ComputeSummary {
  managers: ComputeManager[];
  clusters: number;
  hosts: number;
  hosts_maintenance: number;
  hosts_disconnected: number;
  vms: number;
  vms_on: number;
  templates: number;
  cpu_cores: number;
  memory_bytes: number;
  vm_memory_bytes: number;
  vcpus: number;
  datastores: number;
  datastore_capacity_bytes: number;
  datastore_free_bytes: number;
  networks: number;
}

// --- HCI (HPE SimpliVity) ------------------------------------------------------------------

export type HciSeverity = "error" | "warning" | "ok";
export type HciArea = "version" | "arbiter" | "controller" | "federation" | "storage" | "hardware";

export interface HciFinding {
  severity: HciSeverity;
  area: HciArea;
  target: string;
  message: string;
  check: string;
}

export interface HciFederation {
  device_id: number;
  hostname: string;
  management_ip: string;
  version: string | null;
  versions: string[];
  status: DeviceStatus;
  last_discovered_at: string | null;
  last_discovery_error: string | null;
  clusters: number;
  hosts: number;
  errors: number;
  warnings: number;
  checks: HciFinding[];
}

interface HciOwned {
  id: number;
  device_id: number;
  federation: string | null;
  name: string;
  ref: string | null;
  discovered_at: string;
}

export interface HciCluster extends HciOwned {
  datacenter: string | null;
  version: string | null;
  hypervisor_type: string | null;
  members: string[];
  arbiter_address: string | null;
  arbiter_configured: boolean | null;
  arbiter_required: boolean | null;
  arbiter_connected: boolean | null;
  upgrade_state: string | null;
  allocated_bytes: number | null;
  used_bytes: number | null;
  free_bytes: number | null;
  stored_vm_data_bytes: number | null;
  capacity_savings_bytes: number | null;
  efficiency_ratio: string | null;
  deduplication_ratio: string | null;
  compression_ratio: string | null;
  time_zone: string | null;
}

export interface HciDisk {
  slot: number | string | null;
  serial_number: string | null;
  model: string | null;
  firmware: string | null;
  status: string | null;
  health: string | null;
  capacity_bytes: number | null;
  life_remaining: number | null;
  media_type: string | null;
}

export interface HciHost extends HciOwned {
  cluster: string | null;
  model: string | null;
  version: string | null;
  state: string | null;
  upgrade_state: string | null;
  can_rollback: boolean | null;
  current_feature_level: number | null;
  potential_feature_level: number | null;
  management_ip: string | null;
  storage_ip: string | null;
  federation_ip: string | null;
  virtual_controller_name: string | null;
  hypervisor_management_system: string | null;
  hypervisor_management_system_name: string | null;
  compute_cluster_name: string | null;
  allocated_bytes: number | null;
  used_bytes: number | null;
  free_bytes: number | null;
  serial_number: string | null;
  manufacturer: string | null;
  firmware_revision: string | null;
  hardware_status: string | null;
  raid_status: string | null;
  battery_status: string | null;
  disks: HciDisk[];
  hardware_error: string | null;
  compute_host_id: number | null;
  compute_host: string | null;
}

export interface HciDatastore extends HciOwned {
  cluster: string | null;
  size_bytes: number | null;
  policy: string | null;
  single_replica: boolean | null;
  mount_directory: string | null;
}

export interface HciOverview {
  federations: HciFederation[];
  clusters: HciCluster[];
  hosts: HciHost[];
  datastores: HciDatastore[];
}

// --- data center diagram -------------------------------------------------------------------

export type DcLayer = "network" | "compute" | "san" | "storage";
export type DcStatus = "ok" | "warning" | "error" | "down" | "unknown";
export type DcEdgeKind = "ethernet" | "iscsi" | "fc" | "storage";

export interface DcLink {
  source_port: string | null;
  target_port: string | null;
  detail: string | null;
  status: "ok" | "down" | "one-end";
  vlans?: string[];
  roles?: string[];
  switch_vlans?: string | null;
  issues?: string[];
}

export interface DcEdge {
  id: string;
  source: string;
  target: string;
  kind: DcEdgeKind;
  links: DcLink[];
}

export interface DcNode {
  id: string;
  layer: DcLayer;
  kind: "device" | "host" | "server" | "hci-node" | "external";
  label: string;
  group: string | null;
  device_id: number | null;
  compute_host_id: number | null;
  management_ip: string | null;
  vendor: string | null;
  model: string | null;
  device_type: string | null;
  status: DcStatus;
  lines: string[];
  ports?: DcPort[];
  vmkernels?: VmkernelInfo[];
  x: number | null;
  y: number | null;
}

export interface DcPort {
  name: string;
  kind: "nic" | "fc" | "iscsi";
  address: string | null;
  speed_mbps: number | null;
  roles: string[];
  vlans: string[];
  portgroups: string[];
  switch: string | null;
  switch_port: string | null;
  switch_vlans?: string | null;
  issues?: string[];
  targets?: string[];
  status: "ok" | "down";
}

export interface DcGroup {
  id: string;
  layer: DcLayer;
  label: string;
  kind: "cluster" | "hci-cluster" | "fabric";
  detail: string | null;
  status: DcStatus;
  x: number | null;
  y: number | null;
}

export interface Datacenter {
  nodes: DcNode[];
  groups: DcGroup[];
  edges: DcEdge[];
  sites: string[];
  counts: Record<string, number>;
}
