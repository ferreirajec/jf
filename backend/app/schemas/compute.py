from datetime import datetime

from pydantic import BaseModel, ConfigDict


class _Owned(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    manager: str | None = None  # hostname of the manager device
    name: str
    ref: str | None
    datacenter: str | None
    discovered_at: datetime


class ClusterOut(_Owned):
    host_count: int | None
    cpu_mhz: int | None
    memory_bytes: int | None
    ha_enabled: bool | None
    drs_enabled: bool | None
    vm_count: int = 0


class HostOut(_Owned):
    cluster: str | None
    uuid: str | None
    vendor: str | None
    model: str | None
    serial_number: str | None
    cpu_model: str | None
    cpu_sockets: int | None
    cpu_cores: int | None
    cpu_threads: int | None
    cpu_mhz: int | None
    memory_bytes: int | None
    hypervisor: str | None
    version: str | None
    connection_state: str | None
    power_state: str | None
    maintenance: bool
    management_ip: str | None
    vm_count: int
    nics: list[dict]
    hbas: list[dict]
    vmkernels: list[dict] = []
    server_device_id: int | None = None  # the physical server in the inventory


class VmOut(_Owned):
    uuid: str | None
    instance_uuid: str | None
    host: str | None
    cluster: str | None
    folder: str | None
    power_state: str | None
    template: bool
    guest_os: str | None
    guest_hostname: str | None
    ip_addresses: list[str]
    cpu_count: int | None
    memory_bytes: int | None
    provisioned_bytes: int | None
    used_bytes: int | None
    tools_status: str | None
    version: str | None
    nics: list[dict]
    disks: list[dict]
    datastores: list[str]
    networks: list[str]


class VmList(BaseModel):
    items: list[VmOut]
    total: int


class DatastoreOut(_Owned):
    kind: str | None
    capacity_bytes: int | None
    free_bytes: int | None
    url: str | None
    accessible: bool | None
    remote_host: str | None
    remote_path: str | None
    devices: list[str]
    hosts: list[str]
    vm_count: int


class NetworkOut(_Owned):
    kind: str | None
    switch: str | None
    vlan: str | None
    hosts: list[str]
    vm_count: int


class ConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    manager_id: int
    source: str
    source_port: str | None
    source_detail: str | None
    target_device_id: int | None
    target_name: str | None
    target_port: str | None
    target_detail: str | None
    via: list[str]
    status: str
    vlans: list[str] = []
    roles: list[str] = []
    switch_port: dict | None = None
    issues: list[str] = []


class ManagerSummary(BaseModel):
    device_id: int
    hostname: str
    management_ip: str
    platform: str | None
    model: str | None
    version: str | None
    status: str
    last_discovered_at: datetime | None
    last_discovery_error: str | None
    clusters: int
    hosts: int
    vms: int
    vms_on: int


class ComputeSummary(BaseModel):
    managers: list[ManagerSummary]
    clusters: int
    hosts: int
    hosts_maintenance: int
    hosts_disconnected: int
    vms: int
    vms_on: int
    templates: int
    cpu_cores: int
    memory_bytes: int
    vm_memory_bytes: int  # configured on powered-on VMs
    vcpus: int  # on powered-on VMs
    datastores: int
    datastore_capacity_bytes: int
    datastore_free_bytes: int
    networks: int


# --- HPE SimpliVity -----------------------------------------------------------------------


class _HciOwned(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    federation: str | None = None  # hostname of the federation's device
    name: str
    ref: str | None
    discovered_at: datetime


class HciClusterOut(_HciOwned):
    datacenter: str | None
    version: str | None
    hypervisor_type: str | None
    members: list[str]
    arbiter_address: str | None
    arbiter_configured: bool | None
    arbiter_required: bool | None
    arbiter_connected: bool | None
    upgrade_state: str | None
    allocated_bytes: int | None
    used_bytes: int | None
    free_bytes: int | None
    stored_vm_data_bytes: int | None
    capacity_savings_bytes: int | None
    efficiency_ratio: str | None
    deduplication_ratio: str | None
    compression_ratio: str | None
    time_zone: str | None


class HciHostOut(_HciOwned):
    cluster: str | None
    model: str | None
    version: str | None
    state: str | None
    upgrade_state: str | None
    can_rollback: bool | None
    current_feature_level: int | None
    potential_feature_level: int | None
    management_ip: str | None
    storage_ip: str | None
    federation_ip: str | None
    virtual_controller_name: str | None
    hypervisor_management_system: str | None
    hypervisor_management_system_name: str | None
    compute_cluster_name: str | None
    allocated_bytes: int | None
    used_bytes: int | None
    free_bytes: int | None
    serial_number: str | None
    manufacturer: str | None
    firmware_revision: str | None
    hardware_status: str | None
    raid_status: str | None
    battery_status: str | None
    disks: list[dict]
    hardware_error: str | None
    # The same node as a hypervisor host of a virtualisation manager, when found.
    compute_host_id: int | None = None
    compute_host: str | None = None


class HciDatastoreOut(_HciOwned):
    cluster: str | None
    size_bytes: int | None
    policy: str | None
    single_replica: bool | None
    mount_directory: str | None


class HciFinding(BaseModel):
    severity: str  # error | warning | ok
    area: str  # version | arbiter | controller | federation | storage | hardware
    target: str
    message: str
    check: str


class HciFederation(BaseModel):
    device_id: int
    hostname: str
    management_ip: str
    version: str | None  # lowest OmniStack version of its nodes
    versions: list[str]
    status: str
    last_discovered_at: datetime | None
    last_discovery_error: str | None
    clusters: int
    hosts: int
    errors: int
    warnings: int
    checks: list[HciFinding]


class HciOverview(BaseModel):
    federations: list[HciFederation]
    clusters: list[HciClusterOut]
    hosts: list[HciHostOut]
    datastores: list[HciDatastoreOut]
