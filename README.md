# DataCenter Manager

Plataforma de gestão de infraestrutura de datacenter: descoberta e inventário de equipamentos,
topologia, orquestração de firmware, provisionamento de storage e compliance.

Estado atual: **fase 4**. Inclui autenticação com JWT e RBAC, inventário de dispositivos,
descoberta automática por SNMP v2c e v3 (sistema, vizinhos LLDP e **inventário físico**: chassis,
módulos, fontes, ventoinhas e transceivers), **conformidade de firmware** com baselines e histórico
de versões, um sistema de plugins por fabricante, tarefas em segundo plano (Celery), migrações
Alembic e logs JSON.

## Como testar

Há três formas, da mais simples para a mais completa.

### 1. Pela CI do GitHub (sem instalar nada)

Cada pull request corre automaticamente três jobs no separador **Checks** do PR:

| Job | O que verifica |
|---|---|
| `backend` | lint, testes em SQLite e em Postgres 16, incluindo descoberta SNMP v2c e v3 contra um agente simulado |
| `frontend` | TypeScript, testes Vitest e build |
| `docker compose smoke test` | constrói as imagens, levanta a stack completa e, através do nginx, faz login, gere um dispositivo e corre uma descoberta SNMP real pelo worker contra o simulador |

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

## Descoberta SNMP

1. Em **Credentials**, crie uma credencial:
   - **SNMP v2c:** a community.
   - **SNMP v3:** utilizador e nível de segurança (`authPriv` recomendado), com protocolo e
     password de autenticação (MD5, SHA, SHA224–512) e de encriptação (DES, 3DES, AES,
     AES192, AES256). O "context name" fica normalmente vazio.

   Communities e passwords são guardadas cifradas e nunca voltam a ser mostradas.
2. Em **Devices**, adicione o equipamento com o IP de gestão e escolha a credencial (ou
   atribua-a na página do equipamento).
3. Clique em **Discover** (lista) ou **Discover now** (página do equipamento).

A descoberta preenche fabricante, modelo, número de série, firmware, nome e localização SNMP,
uptime e os vizinhos LLDP. Vizinhos que já existem no inventário ficam ligados. Os equipamentos
com credencial são redescobertos automaticamente a cada `DISCOVERY_INTERVAL_MINUTES` (60 por
omissão; 0 desliga).

| Plugin | Fabricante | Detalhe |
|---|---|---|
| `generic_snmp` | qualquer | SNMPv2-MIB, ENTITY-MIB, LLDP-MIB |
| `cisco` | Cisco | firmware de IOS, IOS-XE e NX-OS |
| `arista` | Arista | firmware de EOS |
| `juniper` | Juniper | firmware de Junos |
| `fortinet` | Fortinet | firmware via FORTINET-FORTIGATE-MIB, tipo firewall |
| `brocade` | Brocade | firmware via SW-MIB, tipo san-switch |
| `netapp` | NetApp | firmware de ONTAP, tipo storage |

### Testar com um equipamento real

- O servidor onde corre o `docker compose` tem de chegar aos equipamentos em **UDP 161**: é o
  contentor `worker` que faz os pedidos SNMP.
- No equipamento, o SNMP tem de estar ativo e a permitir o IP do servidor (ACL ou lista de
  managers). Para confirmar fora da aplicação, a partir do servidor:

  ```bash
  sudo apt install -y snmp
  snmpget -v2c -c COMMUNITY IP_DO_EQUIPAMENTO 1.3.6.1.2.1.1.5.0
  snmpget -v3 -l authPriv -u UTILIZADOR -a SHA -A PASS_AUTH -x AES -X PASS_PRIV IP_DO_EQUIPAMENTO 1.3.6.1.2.1.1.5.0
  ```

- Se a descoberta falhar, a página do equipamento mostra o erro: `No SNMP response received
  before timeout` (sem resposta: rede, ACL ou community errada), `Wrong SNMP PDU digest`
  (password de autenticação errada), `Unknown USM user` (utilizador v3 errado).
- Logs do worker: `docker compose logs -f worker`.

### Sem equipamentos: simulador

Os testes usam um switch Cisco simulado (`backend/tests/snmpdata/cisco-switch.snmprec`, gerado
por `generate.py` na mesma pasta). Para o usar à mão, com o stack a correr:

```bash
pip install snmpsim
snmpsim-command-responder --data-dir=backend/tests/snmpdata --agent-udpv4-endpoint=0.0.0.0:1161
```

Depois crie uma credencial v2c com community `cisco-switch` e um equipamento com o IP do servidor
(visto do contentor, normalmente `172.17.0.1` ou o gateway da rede do compose) e porta SNMP 1161.

## Inventário físico e firmware

Cada descoberta lê a ENTITY-MIB e guarda os componentes do equipamento: chassis, módulos, fontes
de alimentação, ventoinhas, CPUs e transceivers (SFP, QSFP…), com modelo, número de série,
revisão de hardware e fabricante. Os transceivers mostram a porta onde estão ligados. Portas,
contentores e sensores não são guardados. Aparecem na secção **Hardware** da página do
equipamento.

A página **Firmware** compara o firmware de cada equipamento com as **baselines**:

- Uma baseline indica o fabricante, opcionalmente um padrão de modelo (`WS-C3750X-*`) e um tipo
  de equipamento, e a lista de versões aprovadas. A primeira é a versão alvo.
- Aplica-se a baseline mais específica: modelo exato, depois padrão mais longo, depois só
  fabricante.
- Estados: `compliant`, `non-compliant` (mostra a versão alvo), `firmware unknown` (há baseline
  mas o firmware não é conhecido) e `no baseline`.
- Criar e editar baselines: admin, network-engineer e storage-engineer.

Cada descoberta que encontra uma versão diferente regista-a no histórico de firmware do
equipamento.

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
backend/    FastAPI, SQLAlchemy 2 (async), Alembic, structlog, Celery, pysnmp, testes pytest
  app/plugins/     sistema de plugins e plugins por fabricante
  app/discovery/   cliente SNMP e serviço de descoberta
  app/workers/     tarefas Celery (descoberta e redescoberta periódica)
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
| POST | `/api/v1/devices/{id}/discover`, `/devices/discover-all` | admin, operator, engineers, automation |
| GET | `/api/v1/devices/{id}/neighbors`, `/devices/{id}/discovery-runs` | autenticado |
| GET | `/api/v1/credentials` | autenticado (sem segredos) |
| POST/PATCH/DELETE | `/api/v1/credentials[/{id}]` | admin, operator, network-engineer, storage-engineer |
| GET | `/api/v1/plugins` | autenticado |
| GET | `/api/v1/devices/{id}/inventory`, `/devices/{id}/firmware` | autenticado |
| GET | `/api/v1/firmware/compliance` | autenticado (filtros: `status`, `baseline_id`) |
| GET | `/api/v1/firmware/baselines` | autenticado |
| POST/PATCH/DELETE | `/api/v1/firmware/baselines[/{id}]` | admin, network-engineer, storage-engineer |
| GET | `/api/v1/health`, `/health/live`, `/health/ready` | público |

## Roadmap

1. ~~Esqueleto: auth, RBAC, dispositivos, health~~
2. ~~Migrações Alembic e logging estruturado~~
3. ~~Framework de plugins e descoberta SNMP (v2c e v3) com Celery~~
4. ~~Inventário físico (módulos, PSUs, transceivers) e conformidade de firmware~~
5. Descoberta por SSH/API (Netmiko/NAPALM) e estado de saúde (fontes, ventoinhas, temperatura)
6. Topologia (LLDP/CDP, React Flow)
7. Orquestração de jobs e upgrades de firmware com aprovações
8. Provisionamento de storage
9. Compliance, auditoria, Vault, LDAP/OIDC
10. HTTPS, Helm, Prometheus/Grafana
