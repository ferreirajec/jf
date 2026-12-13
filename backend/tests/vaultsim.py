"""A small HashiCorp Vault for the tests: token and AppRole login, KV version 1 and 2,
sys/health, token lookup-self, namespaces. Only what DCM uses, with Vault's answers
(status codes and {"errors": [...]})."""

from __future__ import annotations

import asyncio
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

ROOT_TOKEN = "root-token-for-tests"
ROLE_ID = "dcm-role-id"
SECRET_ID = "dcm-secret-id"


@dataclass
class State:
    # mount -> (kv version, {path: data})
    mounts: dict[str, tuple[int, dict[str, dict]]] = field(default_factory=dict)
    tokens: dict[str, float] = field(default_factory=dict)  # token -> expiry (0: never)
    # path prefixes each AppRole token may read (None: everything)
    approle_paths: list[str] | None = None
    token_ttl: int = 3600
    namespace: str | None = None  # when set, requests must carry it
    sealed: bool = False
    reads: list[str] = field(default_factory=list)
    logins: int = 0

    def reset(self) -> None:
        self.mounts = {"secret": (2, {}), "kv1": (1, {})}
        self.tokens = {ROOT_TOKEN: 0}
        self.approle_paths = None
        self.token_ttl = 3600
        self.namespace = None
        self.sealed = False
        self.reads = []
        self.logins = 0

    def put(self, mount: str, path: str, data: dict) -> None:
        self.mounts[mount][1][path] = data


def _error(status: int, *errors: str) -> JSONResponse:
    return JSONResponse({"errors": list(errors)}, status_code=status)


def build_app(state: State) -> FastAPI:
    app = FastAPI()

    def check(request: Request) -> JSONResponse | str:
        if state.namespace and request.headers.get("x-vault-namespace") != state.namespace:
            return _error(403, "permission denied")  # the path is in another namespace
        if state.sealed:
            return _error(503, "Vault is sealed")
        token = request.headers.get("x-vault-token", "")
        expiry = state.tokens.get(token)
        if expiry is None or (expiry and time.time() > expiry):
            return _error(403, "permission denied")
        return token

    @app.get("/v1/sys/health")
    async def health() -> JSONResponse:
        body = {"initialized": True, "sealed": state.sealed, "standby": False, "version": "1.18.0"}
        return JSONResponse(body, status_code=503 if state.sealed else 200)

    @app.post("/v1/auth/approle/login")
    async def login(request: Request) -> JSONResponse:
        body = await request.json()
        if body.get("role_id") != ROLE_ID or body.get("secret_id") != SECRET_ID:
            return _error(400, "invalid role or secret ID")
        token = "s." + secrets.token_hex(8)
        state.tokens[token] = time.time() + state.token_ttl
        state.logins += 1
        return JSONResponse(
            {"auth": {"client_token": token, "lease_duration": state.token_ttl, "renewable": True}}
        )

    @app.get("/v1/auth/token/lookup-self")
    async def lookup(request: Request) -> JSONResponse:
        token = check(request)
        if isinstance(token, JSONResponse):
            return token
        return JSONResponse({"data": {"id": token[:4] + "…", "policies": ["dcm"]}})

    @app.get("/v1/{rest:path}")
    async def read(rest: str, request: Request) -> JSONResponse:
        token = check(request)
        if isinstance(token, JSONResponse):
            return token
        mount, _, path = rest.partition("/")
        if mount not in state.mounts:
            return _error(403, "permission denied")  # no such mount: Vault says the same
        version, data = state.mounts[mount]
        if version == 2:
            if not path.startswith("data/"):
                return _error(404)
            path = path.removeprefix("data/")
        if token != ROOT_TOKEN and state.approle_paths is not None:
            if not any(f"{mount}/{path}".startswith(p) for p in state.approle_paths):
                return _error(403, "permission denied")
        state.reads.append(f"{mount}/{path}")
        if path not in data:
            return _error(404)
        if version == 2:
            if data[path] is None:  # latest version deleted
                return JSONResponse(
                    {"data": {"data": None, "metadata": {"deletion_time": "x"}}},
                    status_code=404,
                )
            return JSONResponse({"data": {"data": data[path], "metadata": {"version": 1}}})
        return JSONResponse({"data": data[path]})

    return app


@dataclass
class Running:
    state: State
    port: int
    server: uvicorn.Server
    thread: threading.Thread

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


def start(host: str = "127.0.0.1", port: int = 0) -> Running:
    if port == 0:
        with socket.socket() as s:
            s.bind((host, 0))
            port = s.getsockname()[1]
    state = State()
    state.reset()
    config = uvicorn.Config(
        build_app(state), host=host, port=port, log_level="warning", lifespan="off"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the Vault simulator did not start")
        time.sleep(0.05)
    return Running(state, port, server, thread)
