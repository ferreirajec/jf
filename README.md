# DataCenter Manager

Plataforma de gestão de infraestrutura de datacenter: descoberta e inventário de equipamentos,
topologia, orquestração de firmware, provisionamento de storage e compliance.

Este repositório está na **fase 1 (esqueleto)**: autenticação com JWT e RBAC, inventário de
dispositivos (CRUD) e health checks, com um frontend React para login e gestão de dispositivos.

## Arranque rápido (Docker)

```bash
cp .env.example .env      # e altere SECRET_KEY e FIRST_ADMIN_PASSWORD
make up
```

- Frontend: http://localhost:8080
- API e documentação OpenAPI: http://localhost:8000/api/v1/docs

Na primeira execução é criado o utilizador `FIRST_ADMIN_USERNAME` com `FIRST_ADMIN_PASSWORD`.

## Desenvolvimento local

```bash
make backend-install
cp .env.example backend/.env   # ajuste DATABASE_URL, por exemplo para sqlite+aiosqlite:///./dev.db
make backend-dev               # http://localhost:8000

make frontend-install
make frontend-dev              # http://localhost:5173, faz proxy de /api para o backend
```

## Testes

```bash
make test
```

## Estrutura

```
backend/    FastAPI, SQLAlchemy 2 (async), JWT, testes pytest
frontend/   React 18, TypeScript, Vite, Tailwind, TanStack Query, Zustand
.github/    CI (lint, testes e build)
```

## API (fase 1)

| Método | Caminho | Permissão |
|---|---|---|
| POST | `/api/v1/auth/login` | público |
| POST | `/api/v1/auth/refresh` | público (refresh token) |
| GET | `/api/v1/auth/me` | autenticado |
| POST | `/api/v1/auth/users` | admin |
| GET | `/api/v1/devices` | autenticado (filtros: `search`, `vendor`, `device_type`, `status`) |
| POST/PATCH/DELETE | `/api/v1/devices[/{id}]` | admin, operator, network-engineer, storage-engineer |
| GET | `/api/v1/health`, `/health/live`, `/health/ready` | público |

## Roadmap

1. ~~Esqueleto: auth, RBAC, dispositivos, health~~
2. Migrações Alembic e logging estruturado
3. Framework de plugins e descoberta (SNMP/SSH/API) com Celery
4. Inventário físico e firmware
5. Topologia (LLDP/CDP, React Flow)
6. Orquestração de jobs e upgrades de firmware com aprovações
7. Provisionamento de storage
8. Compliance, auditoria, Vault, LDAP/OIDC
9. Helm, Prometheus/Grafana
