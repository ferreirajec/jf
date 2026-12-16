import { useAuth } from "../store/auth";
import type {
  Alert,
  AlertEvaluation,
  AlertList,
  AlertSummary,
  AuditFilters,
  AuditList,
  Baseline,
  BaselineInput,
  ChannelWrite,
  ComplianceReport,
  ComplianceStatus,
  ComputeCluster,
  ComputeConnection,
  ComputeDatastore,
  ComputeHost,
  ComputeNetwork,
  ComputeSummary,
  ComputeVm,
  ComputeVmFilters,
  ComputeVmList,
  Credential,
  CredentialCreate,
  Datacenter,
  ConnectionTest,
  Device,
  DeviceCreate,
  DeviceFirmware,
  DeviceHealth,
  DeviceJob,
  DeviceUpdate,
  DiscoveryRun,
  FirmwareImage,
  FirmwareImageInput,
  HciOverview,
  HealthStatus,
  HealthSummary,
  ImageDevice,
  InventoryItem,
  Job,
  JobDetail,
  JobStatus,
  JobSummary,
  MacEntryRow,
  Neighbor,
  NotificationChannel,
  Page,
  ReadinessReport,
  SanFabric,
  SanLogin,
  SanRedundancy,
  SanSwitch,
  SanSwitchDetail,
  SanZone,
  StorageJobCreate,
  StorageSummary,
  StorageSystemDetail,
  StorageVolume,
  SwitchPortRow,
  TokenPair,
  Topology,
  UpgradeJobCreate,
  User,
  UserCreate,
  UserUpdate,
  VaultCheck,
  VaultStatus,
} from "../types/api";

const BASE = "/api/v1";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function parseError(res: Response): Promise<ApiError> {
  let message = res.statusText;
  try {
    const body = await res.json();
    if (typeof body.detail === "string") message = body.detail;
    else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg).join("; ");
  } catch {
    /* body was not JSON */
  }
  return new ApiError(res.status, message);
}

let refreshing: Promise<boolean> | null = null;

async function tryRefresh(): Promise<boolean> {
  const { refreshToken, setTokens, logout } = useAuth.getState();
  if (!refreshToken) return false;
  refreshing ??= fetch(`${BASE}/auth/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refreshToken }),
  })
    .then(async (res) => {
      if (!res.ok) {
        logout();
        return false;
      }
      setTokens((await res.json()) as TokenPair);
      return true;
    })
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

async function request<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const token = useAuth.getState().accessToken;
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !(init.body instanceof URLSearchParams)) headers.set("Content-Type", "application/json");

  const res = await fetch(`${BASE}${path}`, { ...init, headers });
  if (res.status === 401 && retry && (await tryRefresh())) return request<T>(path, init, false);
  if (!res.ok) throw await parseError(res);
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/** A file download that needs the access token (a plain link would not send it). */
async function download(path: string, filename: string, retry = true): Promise<void> {
  const token = useAuth.getState().accessToken;
  const res = await fetch(`${BASE}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (res.status === 401 && retry && (await tryRefresh())) return download(path, filename, false);
  if (!res.ok) throw await parseError(res);
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

/** Query string of the parameters that are set. */
function query(params: Record<string, string | undefined>): string {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value) qs.set(key, value);
  return qs.toString();
}

function auditQuery(filters: AuditFilters): string {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) if (value) qs.set(key, value);
  return qs.toString();
}

export const api = {
  login: (username: string, password: string) =>
    request<TokenPair>("/auth/login", {
      method: "POST",
      body: new URLSearchParams({ username, password }),
    }),
  me: () => request<User>("/auth/me"),
  changePassword: (current_password: string, new_password: string) =>
    request<TokenPair>("/auth/password", { method: "POST", body: JSON.stringify({ current_password, new_password }) }),
  listUsers: () => request<User[]>("/auth/users"),
  createUser: (body: UserCreate) => request<User>("/auth/users", { method: "POST", body: JSON.stringify(body) }),
  updateUser: (id: number, body: UserUpdate) =>
    request<User>(`/auth/users/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  resetPassword: (id: number, password: string, must_change_password = true) =>
    request<User>(`/auth/users/${id}/password`, { method: "POST", body: JSON.stringify({ password, must_change_password }) }),
  unlockUser: (id: number) => request<User>(`/auth/users/${id}/unlock`, { method: "POST" }),
  signOutUser: (id: number) => request<User>(`/auth/users/${id}/sign-out`, { method: "POST" }),
  listDevices: (params: { search?: string; health?: HealthStatus } = {}) => {
    const qs = new URLSearchParams();
    if (params.search) qs.set("search", params.search);
    if (params.health) qs.set("health", params.health);
    return request<Page<Device>>(`/devices?${qs}`);
  },
  createDevice: (body: DeviceCreate) =>
    request<Device>("/devices", { method: "POST", body: JSON.stringify(body) }),
  getDevice: (id: number) => request<Device>(`/devices/${id}`),
  updateDevice: (id: number, body: DeviceUpdate) =>
    request<Device>(`/devices/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteDevice: (id: number) => request<void>(`/devices/${id}`, { method: "DELETE" }),
  forgetSshHostKey: (id: number) => request<Device>(`/devices/${id}/ssh-host-key`, { method: "DELETE" }),
  testConnection: (id: number) =>
    request<ConnectionTest>(`/devices/${id}/connection-test`, { method: "POST", body: "{}" }),
  discoverDevice: (id: number) => request<DiscoveryRun>(`/devices/${id}/discover`, { method: "POST" }),
  discoverAll: () => request<{ queued: number }>("/devices/discover-all", { method: "POST" }),
  discoveryRuns: (id: number) => request<DiscoveryRun[]>(`/devices/${id}/discovery-runs`),
  neighbors: (id: number) => request<Neighbor[]>(`/devices/${id}/neighbors`),
  switchports: (id: number) => request<SwitchPortRow[]>(`/devices/${id}/switchports`),
  macTable: (id: number) => request<MacEntryRow[]>(`/devices/${id}/mac-table`),
  deviceHealth: (id: number) => request<DeviceHealth>(`/devices/${id}/health`),
  healthSummary: () => request<HealthSummary>("/devices/health-summary"),
  sshPlatforms: () => request<string[]>("/devices/ssh-platforms"),
  apiPlatforms: () => request<string[]>("/devices/api-platforms"),
  topology: (params: { site?: string; external?: boolean } = {}) => {
    const qs = new URLSearchParams();
    if (params.site) qs.set("site", params.site);
    if (params.external === false) qs.set("external", "false");
    return request<Topology>(`/topology?${qs}`);
  },
  saveTopologyPositions: (positions: { key: string; x: number; y: number }[]) =>
    request<void>("/topology/positions", { method: "PUT", body: JSON.stringify({ positions }) }),
  resetTopologyPositions: (map?: "network" | "datacenter") =>
    request<void>(`/topology/positions${map ? `?map=${map}` : ""}`, { method: "DELETE" }),
  datacenter: (site?: string) =>
    request<Datacenter>(`/topology/datacenter${site ? `?site=${encodeURIComponent(site)}` : ""}`),

  listCredentials: () => request<Credential[]>("/credentials"),
  vaultStatus: () => request<VaultStatus>("/vault/status"),
  vaultCheck: (id: number) => request<VaultCheck>(`/credentials/${id}/vault-check`, { method: "POST" }),
  createCredential: (body: CredentialCreate) =>
    request<Credential>("/credentials", { method: "POST", body: JSON.stringify(body) }),
  deleteCredential: (id: number) => request<void>(`/credentials/${id}`, { method: "DELETE" }),

  inventory: (id: number) => request<InventoryItem[]>(`/devices/${id}/inventory`),
  deviceFirmware: (id: number) => request<DeviceFirmware>(`/devices/${id}/firmware`),
  compliance: (status?: ComplianceStatus) =>
    request<ComplianceReport>(`/firmware/compliance${status ? `?status=${status}` : ""}`),
  listBaselines: () => request<Baseline[]>("/firmware/baselines"),
  createBaseline: (body: BaselineInput) =>
    request<Baseline>("/firmware/baselines", { method: "POST", body: JSON.stringify(body) }),
  updateBaseline: (id: number, body: Partial<BaselineInput>) =>
    request<Baseline>(`/firmware/baselines/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteBaseline: (id: number) => request<void>(`/firmware/baselines/${id}`, { method: "DELETE" }),

  listImages: () => request<FirmwareImage[]>("/firmware/images"),
  createImage: (body: FirmwareImageInput) =>
    request<FirmwareImage>("/firmware/images", { method: "POST", body: JSON.stringify(body) }),
  updateImage: (id: number, body: Partial<FirmwareImageInput>) =>
    request<FirmwareImage>(`/firmware/images/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteImage: (id: number) => request<void>(`/firmware/images/${id}`, { method: "DELETE" }),
  imageDevices: (id: number) => request<ImageDevice[]>(`/firmware/images/${id}/devices`),

  listJobs: (params: { status?: JobStatus; active?: boolean; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.active !== undefined) qs.set("active", String(params.active));
    if (params.limit) qs.set("limit", String(params.limit));
    return request<Page<Job>>(`/jobs?${qs}`);
  },
  jobSummary: () => request<JobSummary>("/jobs/summary"),
  getJob: (id: number) => request<JobDetail>(`/jobs/${id}`),
  createUpgradeJob: (body: UpgradeJobCreate) =>
    request<JobDetail>("/jobs/firmware-upgrade", { method: "POST", body: JSON.stringify(body) }),
  approveJob: (id: number, comment?: string) =>
    request<JobDetail>(`/jobs/${id}/approve`, { method: "POST", body: JSON.stringify({ comment: comment || null }) }),
  rejectJob: (id: number, comment: string) =>
    request<JobDetail>(`/jobs/${id}/reject`, { method: "POST", body: JSON.stringify({ comment }) }),
  cancelJob: (id: number, comment?: string) =>
    request<JobDetail>(`/jobs/${id}/cancel`, { method: "POST", body: JSON.stringify({ comment: comment || null }) }),
  deviceJobs: (id: number) => request<DeviceJob[]>(`/devices/${id}/jobs`),

  storageSummary: () => request<StorageSummary>("/storage/summary"),
  storageSystem: (deviceId: number) => request<StorageSystemDetail>(`/storage/systems/${deviceId}`),
  storageVolumes: (params: { deviceId?: number; search?: string } = {}) => {
    const qs = new URLSearchParams();
    if (params.deviceId) qs.set("device_id", String(params.deviceId));
    if (params.search) qs.set("search", params.search);
    return request<StorageVolume[]>(`/storage/volumes?${qs}`);
  },
  listAlerts: (params: { status?: string; category?: string; deviceId?: number; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.category) qs.set("category", params.category);
    if (params.deviceId) qs.set("device_id", String(params.deviceId));
    qs.set("limit", String(params.limit ?? 200));
    return request<AlertList>(`/alerts?${qs}`);
  },
  alertSummary: () => request<AlertSummary>("/alerts/summary"),
  acknowledgeAlert: (id: number) => request<Alert>(`/alerts/${id}/acknowledge`, { method: "POST" }),
  resolveAlert: (id: number) => request<Alert>(`/alerts/${id}/resolve`, { method: "POST" }),
  evaluateAlerts: () => request<AlertEvaluation>("/alerts/evaluate", { method: "POST" }),
  listChannels: () => request<NotificationChannel[]>("/notification-channels"),
  createChannel: (body: ChannelWrite) =>
    request<NotificationChannel>("/notification-channels", { method: "POST", body: JSON.stringify(body) }),
  updateChannel: (id: number, body: ChannelWrite) =>
    request<NotificationChannel>(`/notification-channels/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteChannel: (id: number) => request<void>(`/notification-channels/${id}`, { method: "DELETE" }),
  testChannel: (id: number) =>
    request<{ ok: boolean; error: string | null }>(`/notification-channels/${id}/test`, { method: "POST" }),
  storageReadiness: (deviceId: number) =>
    request<ReadinessReport>(`/storage/systems/${deviceId}/readiness`, { method: "POST" }),
  /** The latest stored check, or null when the array has not been checked yet. */
  lastStorageReadiness: async (deviceId: number) => {
    try {
      return await request<ReadinessReport>(`/storage/systems/${deviceId}/readiness`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
  },
  storageReadinessHistory: (deviceId: number) =>
    request<ReadinessReport[]>(`/storage/systems/${deviceId}/readiness/history`),
  sanFabrics: () => request<SanFabric[]>("/san/fabrics"),
  sanSwitches: () => request<SanSwitch[]>("/san/switches"),
  sanSwitch: (deviceId: number) => request<SanSwitchDetail>(`/san/switches/${deviceId}`),
  sanLogins: (params: { q?: string; kind?: string } = {}) => {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.kind) qs.set("kind", params.kind);
    return request<SanLogin[]>(`/san/logins?${qs}`);
  },
  sanZones: (q?: string) => request<SanZone[]>(`/san/zones${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  sanRedundancy: () => request<SanRedundancy>("/san/redundancy"),
  computeSummary: () => request<ComputeSummary>("/compute/summary"),
  computeClusters: (deviceId?: string) =>
    request<ComputeCluster[]>(`/compute/clusters${deviceId ? `?device_id=${deviceId}` : ""}`),
  computeHosts: (params: { device_id?: string; cluster?: string; q?: string } = {}) =>
    request<ComputeHost[]>(`/compute/hosts?${query(params)}`),
  computeHost: (id: number) => request<ComputeHost>(`/compute/hosts/${id}`),
  computeVms: (filters: ComputeVmFilters, limit: number, offset: number) =>
    request<ComputeVmList>(`/compute/vms?${query({ ...filters } as Record<string, string | undefined>)}&limit=${limit}&offset=${offset}`),
  computeVm: (id: number) => request<ComputeVm>(`/compute/vms/${id}`),
  computeDatastores: (deviceId?: string) =>
    request<ComputeDatastore[]>(`/compute/datastores${deviceId ? `?device_id=${deviceId}` : ""}`),
  computeNetworks: (deviceId?: string) =>
    request<ComputeNetwork[]>(`/compute/networks${deviceId ? `?device_id=${deviceId}` : ""}`),
  hciOverview: (deviceId?: string) =>
    request<HciOverview>(`/compute/hci${deviceId ? `?device_id=${deviceId}` : ""}`),
  computeConnections: (params: { device_id?: string; kind?: string; host?: string } = {}) =>
    request<ComputeConnection[]>(`/compute/connections?${query(params)}`),
  createStorageJob: (body: StorageJobCreate) =>
    request<JobDetail>("/jobs/storage", { method: "POST", body: JSON.stringify(body) }),

  listAudit: (filters: AuditFilters, limit: number, offset: number) =>
    request<AuditList>(`/audit?${auditQuery(filters)}&limit=${limit}&offset=${offset}`),
  auditActions: () => request<string[]>("/audit/actions"),
  exportAudit: (filters: AuditFilters) =>
    download(`/audit/export.csv?${auditQuery(filters)}`, `audit-${new Date().toISOString().slice(0, 10)}.csv`),
};
