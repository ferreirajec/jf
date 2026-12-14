from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "DataCenter Manager"
    api_prefix: str = "/api/v1"

    secret_key: str = Field(min_length=32)
    access_token_minutes: int = 15
    refresh_token_days: int = 7

    # Local users
    password_min_length: int = Field(default=12, ge=8)
    login_max_failures: int = 5  # failed logins in a row before the account is locked; 0: never
    login_lockout_minutes: int = 15

    database_url: str = "postgresql+asyncpg://dcm:dcm@localhost:5432/dcm"
    redis_url: str = "redis://localhost:6379/0"

    cors_origins: list[str] = ["http://localhost:5173"]

    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"

    # Key for encrypting stored device credentials (Fernet, 32 url-safe base64 bytes).
    # When unset it is derived from SECRET_KEY, so changing SECRET_KEY then makes
    # stored credentials unreadable.
    encryption_key: str | None = None

    # HashiCorp Vault: credentials can keep their secrets in a KV engine instead of the
    # database. Unset VAULT_ADDR: Vault is not used.
    vault_addr: str | None = None  # e.g. https://vault.example.com:8200
    vault_auth_method: Literal["token", "approle"] = "token"
    vault_token: str | None = None
    vault_role_id: str | None = None
    vault_secret_id: str | None = None
    vault_approle_mount: str = "approle"
    vault_namespace: str | None = None  # Vault Enterprise / HCP
    vault_kv_mount: str = "secret"
    vault_kv_version: int = Field(default=2, ge=1, le=2)
    vault_verify_tls: bool = True
    vault_ca_cert: str | None = None  # path of a CA bundle for Vault's certificate
    vault_timeout_seconds: float = 10
    vault_cache_seconds: int = 300  # secrets read from Vault are kept in memory this long

    # Discovery
    discovery_interval_minutes: int = 60  # 0 disables periodic rediscovery
    snmp_timeout_seconds: float = 3
    snmp_retries: int = 1
    ssh_timeout_seconds: int = 15
    # SSH host keys: tofu remembers the key of the first login and refuses a different one;
    # strict only connects to devices whose key is already known; off accepts any key.
    ssh_host_key_policy: Literal["tofu", "strict", "off"] = "tofu"
    # Hyper-V: WinRM authentication (ntlm for domain or local accounts; basic needs
    # AllowUnencrypted off and Basic on in the WinRM service; kerberos needs a krb5 setup).
    winrm_auth: Literal["ntlm", "basic", "kerberos", "credssp"] = "ntlm"

    # Jobs and firmware upgrades
    job_require_approval: bool = True  # dry runs never need approval
    job_allow_self_approval: bool = False  # four-eyes: the requester cannot approve
    job_time_limit_seconds: int = 6 * 3600
    upgrade_copy_timeout_seconds: int = 3600
    upgrade_reload_wait_seconds: int = 120  # before trying to log in again
    upgrade_poll_interval_seconds: int = 30
    upgrade_reload_timeout_seconds: int = 1800  # until the device must be back
    ontap_update_timeout_seconds: int = 5 * 3600  # ONTAP rolling update, all nodes
    storage_max_pool_usage_percent: float = 90  # refuse to fill an aggregate beyond this
    # How often the worker runs the update-readiness checks of every array; 0: never.
    storage_readiness_interval_hours: int = 24
    storage_readiness_keep: int = 30  # results kept per array

    # Alerts and notifications
    alert_evaluation_seconds: int = 60  # how often the worker evaluates alerts; 0: never
    audit_retention_days: int = 365  # audit events older than this are deleted; 0: keep all
    alert_pool_critical_percent: float = 97  # warning from storage_max_pool_usage_percent
    alert_failed_job_hours: int = 24  # failed jobs older than this raise no alert
    public_url: str | None = None  # e.g. https://dcm.example.com, for links in messages
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "datacenter-manager@localhost"
    notification_timeout_seconds: float = 15

    # Initial admin, created on startup when no user exists yet.
    first_admin_username: str = "admin"
    first_admin_password: str | None = None
    first_admin_must_change_password: bool = True  # the .env password is only a first one


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
