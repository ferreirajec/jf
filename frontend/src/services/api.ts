import { useAuth } from "../store/auth";
import type {
  Baseline,
  BaselineInput,
  ComplianceReport,
  ComplianceStatus,
  Credential,
  CredentialCreate,
  Device,
  DeviceCreate,
  DeviceFirmware,
  DeviceHealth,
  DeviceUpdate,
  DiscoveryRun,
  HealthStatus,
  HealthSummary,
  InventoryItem,
  Neighbor,
  Page,
  TokenPair,
  Topology,
  User,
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

export const api = {
  login: (username: string, password: string) =>
    request<TokenPair>("/auth/login", {
      method: "POST",
      body: new URLSearchParams({ username, password }),
    }),
  me: () => request<User>("/auth/me"),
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
  discoverDevice: (id: number) => request<DiscoveryRun>(`/devices/${id}/discover`, { method: "POST" }),
  discoverAll: () => request<{ queued: number }>("/devices/discover-all", { method: "POST" }),
  discoveryRuns: (id: number) => request<DiscoveryRun[]>(`/devices/${id}/discovery-runs`),
  neighbors: (id: number) => request<Neighbor[]>(`/devices/${id}/neighbors`),
  deviceHealth: (id: number) => request<DeviceHealth>(`/devices/${id}/health`),
  healthSummary: () => request<HealthSummary>("/devices/health-summary"),
  sshPlatforms: () => request<string[]>("/devices/ssh-platforms"),
  topology: (params: { site?: string; external?: boolean } = {}) => {
    const qs = new URLSearchParams();
    if (params.site) qs.set("site", params.site);
    if (params.external === false) qs.set("external", "false");
    return request<Topology>(`/topology?${qs}`);
  },
  saveTopologyPositions: (positions: { key: string; x: number; y: number }[]) =>
    request<void>("/topology/positions", { method: "PUT", body: JSON.stringify({ positions }) }),
  resetTopologyPositions: () => request<void>("/topology/positions", { method: "DELETE" }),

  listCredentials: () => request<Credential[]>("/credentials"),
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
};
