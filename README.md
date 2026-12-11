# DataCenter Manager

Plataforma de gestão de infraestrutura de datacenter: descoberta e inventário de equipamentos,
topologia, orquestração de firmware, provisionamento de storage e compliance.

Estado atual: **fase 2**. Inclui autenticação com JWT e RBAC, inventário de dispositivos (CRUD),
health checks, migrações Alembic e logs estruturados em JSON com `request_id`. O frontend React
faz login e gestão de dispositivos.

## Como testar

Há três formas, da mais simples para a mais completa.

### 1. Pela CI do GitHub (sem instalar nada)

Cada pull request corre automaticamente três jobs no separador **Checks** do PR:

| Job | O que verifica |
|---|---|
| `backend` | lint, testes em SQLite e os mesmos testes em Postgres 16 |
| `frontend` | TypeScript, testes Vitest e build |
| `docker compose smoke test` | constrói as imagens, levanta a stack completa e faz login, cria, lista e apaga um dispositivo através do nginx |

Se um job falhar, abra-o para ver o passo e os logs (o job de compose mostra os logs de todos os
contentores no fim).

### 2. Com Docker no seu computador

```bash
git clone https://github.com/ferreirajec/jf && cd jf
git checkout feature/fase2-migracoes-logging   # ou master, depois do merge
cp .env.example .env    # altere SECRET_KEY e FIRST_ADMIN_PASSWORD
make up                 # ou: docker compose up -d --build
make smoke              # teste automático contra a stack
```

Depois abra:

- Aplicação: http://localhost:8080 (login com `admin` e o `FIRST_ADMIN_PASSWORD` do `.env`)
- API interativa (Swagger): http://localhost:8000/api/v1/docs. Use **Authorize** com o mesmo
  utilizador para experimentar os endpoints.
- Logs: `make logs`
- Parar: `make down` (os dados ficam no volume `postgres-data`; `docker compose down -v` apaga-os)

Sem `make` (Windows): use os comandos `docker compose ...` equivalentes no `Makefile`.

### 3. Desenvolvimento local, sem Docker

Requer Python 3.11+ e Node 22.

```bash
make backend-install
cat > backend/.env <<'ENV'
SECRET_KEY=uma-chave-de-desenvolvimento-com-32-caracteres-ou-mais
DATABASE_URL=sqlite+aiosqlite:///./dev.db
FIRST_ADMIN_PASSWORD=admin-dev-123
LOG_FORMAT=console
ENV
make backend-dev        # aplica as migrações e arranca em http://localhost:8000

make frontend-install
make frontend-dev       # http://localhost:5173, com proxy de /api para o backend

make test               # testes do backend e do frontend
```

## Migrações (Alembic)

O esquema da base de dados é gerido por migrações em `backend/alembic/versions`. No Docker são
aplicadas automaticamente no arranque do backend.

```bash
make migrate                              # aplicar
make migration m="adicionar tabela racks" # gerar depois de alterar um modelo
```

Um teste (`test_models_match_migrations`) falha se um modelo mudar sem a migração correspondente.

## Logs

Cada pedido gera uma linha JSON com método, caminho, status, duração e `request_id`. O
`request_id` vem do header `X-Request-ID` (ou é gerado) e é devolvido na resposta, para
correlacionar pedidos entre serviços. `LOG_FORMAT=console` dá uma saída legível no terminal.

```json
{"method": "POST", "path": "/api/v1/devices", "status": 201, "duration_ms": 13.3, "event": "request", "request_id": "demo-42", "level": "info", "logger": "dcm.http", "timestamp": "2026-12-11T18:32:39.996691Z"}
```

## Estrutura

```
backend/    FastAPI, SQLAlchemy 2 (async), Alembic, structlog, testes pytest
frontend/   React 18, TypeScript, Vite, Tailwind, TanStack Query, Zustand
scripts/    smoke-test.sh
.github/    CI (lint, testes SQLite e Postgres, build, smoke test com docker compose)
```

## API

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
2. ~~Migrações Alembic e logging estruturado~~
3. Framework de plugins e descoberta (SNMP/SSH/API) com Celery
4. Inventário físico e firmware
5. Topologia (LLDP/CDP, React Flow)
6. Orquestração de jobs e upgrades de firmware com aprovações
7. Provisionamento de storage
8. Compliance, auditoria, Vault, LDAP/OIDC
9. Helm, Prometheus/Grafana
