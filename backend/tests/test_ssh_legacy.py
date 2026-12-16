"""Old switches that only speak SHA-1 key exchange and ssh-rsa host keys."""

import asyncio

import pytest

from app.discovery import hostkeys
from app.discovery.hostkeys import HostKey
from app.discovery.ssh import SshAuth, SshError, collect
from tests import sshsim

AUTH = SshAuth(sshsim.SSH_USER, sshsim.SSH_PASSWORD, enable_secret=sshsim.ENABLE_SECRET)


@pytest.fixture
async def legacy_ios():
    servers = await sshsim.start(algorithms=sshsim.LEGACY, platforms=("cisco_ios",))
    yield servers[0][1]
    for _, _, server in servers:
        server.close()


async def test_legacy_device_is_discovered(legacy_ios):
    key = HostKey()
    platform, outputs = await asyncio.to_thread(
        collect, "127.0.0.1", legacy_ios, AUTH, "cisco_ios", 5, key
    )
    assert platform == "cisco_ios"
    assert "Cisco IOS" in outputs["show version"]
    # Host key learned (tofu) and pinned for the login, ssh-rsa included.
    assert key.seen.startswith("ssh-rsa ") and key.new

    # The next discovery checks the stored ssh-rsa key.
    again = HostKey(expected=key.seen)
    await asyncio.to_thread(collect, "127.0.0.1", legacy_ios, AUTH, "cisco_ios", 5, again)
    assert again.seen == key.seen and not again.new


async def test_no_shared_algorithm_is_a_clear_error():
    """A key exchange this client lacks: an SSH error with a hint, not an internal error."""
    servers = await sshsim.start(
        algorithms={"kex_algs": ["diffie-hellman-group18-sha512"]}, platforms=("cisco_ios",)
    )
    port = servers[0][1]
    try:
        with pytest.raises(SshError, match="Incompatible ssh peer.*key exchange"):
            await asyncio.to_thread(collect, "127.0.0.1", port, AUTH, "cisco_ios", 5, HostKey())
        with pytest.raises(Exception, match="Incompatible ssh peer"):
            await asyncio.to_thread(hostkeys.fetch, "127.0.0.1", port, 5)
    finally:
        for _, _, server in servers:
            server.close()
