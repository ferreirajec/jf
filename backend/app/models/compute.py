"""What a virtualisation manager (vCenter, Hyper-V, HPE VM Essentials) reports: clusters,
hypervisor hosts, virtual machines, datastores and networks. Replaced at every discovery
of the manager's device."""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class _ComputeOwned:
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    # The manager's own id for the object (vCenter managed object id, Hyper-V GUID...).
    ref: Mapped[str | None] = mapped_column(String(128))
    datacenter: Mapped[str | None] = mapped_column(String(255))
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ComputeCluster(_ComputeOwned, Base):
    __tablename__ = "compute_clusters"

    host_count: Mapped[int | None] = mapped_column(Integer)
    cpu_mhz: Mapped[int | None] = mapped_column(BigInteger)
    memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    ha_enabled: Mapped[bool | None] = mapped_column(Boolean)
    drs_enabled: Mapped[bool | None] = mapped_column(Boolean)


class ComputeHost(_ComputeOwned, Base):
    """A hypervisor host (ESXi, Hyper-V, HPE VME/KVM)."""

    __tablename__ = "compute_hosts"

    cluster: Mapped[str | None] = mapped_column(String(255))
    uuid: Mapped[str | None] = mapped_column(String(64))  # hardware (BIOS) UUID
    vendor: Mapped[str | None] = mapped_column(String(128))
    model: Mapped[str | None] = mapped_column(String(128))
    serial_number: Mapped[str | None] = mapped_column(String(128), index=True)
    cpu_model: Mapped[str | None] = mapped_column(String(128))
    cpu_sockets: Mapped[int | None] = mapped_column(Integer)
    cpu_cores: Mapped[int | None] = mapped_column(Integer)
    cpu_threads: Mapped[int | None] = mapped_column(Integer)
    cpu_mhz: Mapped[int | None] = mapped_column(Integer)
    memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    hypervisor: Mapped[str | None] = mapped_column(String(128))  # "VMware ESXi 8.0.2 build-…"
    version: Mapped[str | None] = mapped_column(String(64))
    connection_state: Mapped[str | None] = mapped_column(String(32))
    power_state: Mapped[str | None] = mapped_column(String(32))
    maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    management_ip: Mapped[str | None] = mapped_column(String(45))
    vm_count: Mapped[int] = mapped_column(Integer, default=0)
    # [{name, mac, speed_mbps, link_up, switch, peer: {protocol, system, port, address,
    #   chassis_id, platform, vlan}}]
    nics: Mapped[list[dict]] = mapped_column(JSON, default=list)
    # [{name, kind (fc|iscsi|...), wwpn, wwnn, iqn, model, status}]
    hbas: Mapped[list[dict]] = mapped_column(JSON, default=list)
    # [{name, ip, portgroup, vlan, switch, mtu, services, uplinks}]
    vmkernels: Mapped[list[dict]] = mapped_column(JSON, default=list)


class ComputeVm(_ComputeOwned, Base):
    __tablename__ = "compute_vms"

    uuid: Mapped[str | None] = mapped_column(String(64), index=True)  # BIOS UUID
    instance_uuid: Mapped[str | None] = mapped_column(String(64))
    host: Mapped[str | None] = mapped_column(String(255), index=True)
    cluster: Mapped[str | None] = mapped_column(String(255))
    folder: Mapped[str | None] = mapped_column(String(512))
    power_state: Mapped[str | None] = mapped_column(String(32), index=True)
    template: Mapped[bool] = mapped_column(Boolean, default=False)
    guest_os: Mapped[str | None] = mapped_column(String(255))
    guest_hostname: Mapped[str | None] = mapped_column(String(255))
    ip_addresses: Mapped[list[str]] = mapped_column(JSON, default=list)
    cpu_count: Mapped[int | None] = mapped_column(Integer)
    memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    provisioned_bytes: Mapped[int | None] = mapped_column(BigInteger)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    tools_status: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[str | None] = mapped_column(String(32))  # virtual hardware version
    # [{label, mac, network, connected, ip_addresses}]
    nics: Mapped[list[dict]] = mapped_column(JSON, default=list)
    # [{label, size_bytes, datastore, path, thin}]
    disks: Mapped[list[dict]] = mapped_column(JSON, default=list)
    datastores: Mapped[list[str]] = mapped_column(JSON, default=list)
    networks: Mapped[list[str]] = mapped_column(JSON, default=list)


class ComputeDatastore(_ComputeOwned, Base):
    __tablename__ = "compute_datastores"

    kind: Mapped[str | None] = mapped_column(String(32))  # VMFS, NFS, NFS41, vsan, CSV, local
    capacity_bytes: Mapped[int | None] = mapped_column(BigInteger)
    free_bytes: Mapped[int | None] = mapped_column(BigInteger)
    url: Mapped[str | None] = mapped_column(String(512))
    accessible: Mapped[bool | None] = mapped_column(Boolean)
    # NFS: the export it mounts
    remote_host: Mapped[str | None] = mapped_column(String(255))
    remote_path: Mapped[str | None] = mapped_column(String(512))
    # Block: the LUNs it sits on (naa.600a0980…)
    devices: Mapped[list[str]] = mapped_column(JSON, default=list)
    hosts: Mapped[list[str]] = mapped_column(JSON, default=list)
    vm_count: Mapped[int] = mapped_column(Integer, default=0)


class ComputeNetwork(_ComputeOwned, Base):
    __tablename__ = "compute_networks"

    kind: Mapped[str | None] = mapped_column(String(32))  # standard, distributed, uplink...
    switch: Mapped[str | None] = mapped_column(String(255))
    vlan: Mapped[str | None] = mapped_column(String(64))  # "120", "100-110", "trunk"
    hosts: Mapped[list[str]] = mapped_column(JSON, default=list)
    vm_count: Mapped[int] = mapped_column(Integer, default=0)
