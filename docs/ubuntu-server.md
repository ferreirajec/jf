# Correr o DataCenter Manager num Ubuntu Server

Este guia põe a aplicação completa a correr num Ubuntu Server com Docker: Postgres, Redis, a API,
o worker, o `beat` e o frontend (nginx). No fim usa-se a aplicação a partir do browser de outra
máquina. Também mostra como experimentar o storage sem arrays reais, com os simuladores HPE do
repositório.

Testado com Ubuntu 22.04 e 24.04, Docker Engine e o plugin `docker compose`.

## 1. Requisitos

- Ubuntu Server 22.04 ou 24.04, com 2 vCPU, 4 GB de RAM e 15 GB livres em disco.
- Acesso à Internet a partir do servidor (imagens Docker, pacotes Python e npm).
- Um IP do servidor que o seu computador alcance. Nos exemplos é `192.168.1.50`.

## 2. Instalar o Docker e as ferramentas

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl git make python3

# Repositório oficial do Docker
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Usar o docker sem sudo (saia da sessão SSH e entre de novo a seguir)
sudo usermod -aG docker "$USER"
```

Depois de entrar de novo, confirme:

```bash
docker run --rm hello-world
docker compose version
```

## 3. Obter o código

```bash
git clone https://github.com/ferreirajec/jf.git
cd jf
git checkout master
```

Para testar um PR ainda aberto, faça checkout do branch dele. Por exemplo, para o PR #28
(histórico de prontidão):

```bash
git fetch origin claude/project-thread-la3lr2
git checkout claude/project-thread-la3lr2
```

## 4. Configurar o `.env`

```bash
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # copie o resultado
nano .env
```

Mude pelo menos estas linhas:

| Variável | Valor |
|---|---|
| `SECRET_KEY` | o valor gerado acima (assina os logins e cifra as credenciais guardadas) |
| `FIRST_ADMIN_PASSWORD` | a password inicial do `admin`. No primeiro login a aplicação pede logo uma nova |
| `POSTGRES_PASSWORD` | uma password para a base de dados. Defina-a antes do primeiro `make up`, porque depois a base de dados já foi criada com a anterior |
| `PUBLIC_URL` | `http://192.168.1.50:8080` (usado nos links das notificações) |
| `LOG_FORMAT` | `console`, se quiser ler os logs no terminal (opcional) |

O `CORS_ORIGINS` não precisa de mudar: o browser fala só com o nginx do frontend, que passa os
pedidos `/api/` à API.

## 5. Arrancar

```bash
make up                   # = docker compose up -d --build
docker compose ps         # espere até backend, postgres e redis estarem "healthy"
```

A primeira vez demora alguns minutos, porque constrói as imagens. As migrações da base de dados
correm sozinhas quando a API arranca, por isso aqui não é preciso o `make migrate` (esse é para
desenvolver sem Docker).

## 6. Smoke test

O `scripts/smoke-test.sh` passa pelo nginx e confirma o frontend, a API, a base de dados e o
worker. Na primeira vez o `admin` ainda tem de trocar a password, por isso há duas opções:

- **Antes de entrar no browser:** o smoke test faz a troca por si.

  ```bash
  NEW_ADMIN_PASSWORD='uma-password-nova-com-12-ou-mais' make smoke
  ```

- **Depois de já ter entrado no browser e trocado a password:**

  ```bash
  ADMIN_PASSWORD='a-sua-password-nova' make smoke
  ```

Deve terminar com `Smoke test passed.` O teste cria um dispositivo de teste e apaga-o no fim.

## 7. Firewall

Com o `ufw` ativo:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 8080/tcp      # a aplicação
sudo ufw enable
```

Atenção: as portas publicadas pelo Docker (`8080` e `8000`) passam ao lado do `ufw`. Ficam
acessíveis na rede mesmo sem uma regra. A `8000` é a API direta (Swagger). Para a fechar à rede,
mude no `docker-compose.yml` a linha `- "8000:8000"` para `- "127.0.0.1:8000:8000"` e corra
`make up` outra vez.

## 8. Abrir no browser

A partir do seu computador:

- Aplicação: `http://192.168.1.50:8080`. Entre com `admin` e o `FIRST_ADMIN_PASSWORD`, ou a
  password nova se o smoke test já a trocou.
- API interativa (Swagger): `http://192.168.1.50:8000/api/v1/docs`. Use **Authorize** com o mesmo
  utilizador.

## 9. Experimentar o storage sem arrays reais

O repositório tem simuladores das APIs HPE (Nimble e WSAPI) em `backend/tests/hpesim.py`. Correm
num contentor na mesma rede da aplicação:

```bash
# Simulador Nimble (Alletra 5000/6000) na porta 5392, e WSAPI (Alletra MP / 9000, Primera, 3PAR) na 8443
docker compose run -d --rm --no-deps --name hpesim-nimble \
  -v "$PWD/backend/tests:/app/tests:ro" --entrypoint python backend \
  -m tests.hpesim nimble --host 0.0.0.0 --port 5392
docker compose run -d --rm --no-deps --name hpesim-wsapi \
  -v "$PWD/backend/tests:/app/tests:ro" --entrypoint python backend \
  -m tests.hpesim wsapi --host 0.0.0.0 --port 8443

# Os IPs que vai pôr nos dispositivos
docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' hpesim-nimble
docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' hpesim-wsapi
```

No browser:

1. **Credentials**, nova credencial do tipo **API (storage arrays, vCenter)**, com o utilizador
   `dcm-monitor` e a password `hpe-array-pass-7781`. As duas são do simulador.
2. **Devices**, novo dispositivo:
   - Nimble: hostname `nimble-grp01`, o IP do `hpesim-nimble`, vendor `HPE`, tipo `storage`,
     plataforma *HPE Alletra 5000/6000, Nimble (NimbleOS API)*, a credencial API, porta `5392`, **sem** *Verify
     TLS certificate*.
   - WSAPI: hostname `alletra-mp01`, o IP do `hpesim-wsapi`, plataforma *HPE Alletra MP, 9000, Primera, 3PAR (WSAPI)*,
     porta `8443`, também sem verificar o TLS.
3. Em cada dispositivo, **Discover now**.

O que testar:

- **Storage:** os dois arrays com capacidade, volumes e LUNs, e o badge *Upgrade readiness*
  (*Not checked* até à primeira verificação).
- **Página do dispositivo, bloco Storage:** **Check upgrade readiness** e depois **Check again**.
  Em **History** aparecem os resultados guardados, com *changed* onde o resultado mudou.
- **Verificação agendada:** o `beat` procura de hora a hora os arrays com a última verificação há
  mais de 24 horas. Para não esperar, num array ainda sem verificações:

  ```bash
  docker compose exec worker celery -A app.workers.celery_app call dcm.queue_storage_readiness
  ```

  Ao fim de uns segundos o badge do array passa a mostrar uma verificação *Scheduled*.
- **Provisionamento WSAPI (PR #26):** em Storage, no `alletra-mp01`, **Provision volume**. A dica
  de ocupação fala em "the system" e mostra a mesma percentagem que a página.
- **Alerts:** alertas de capacidade e de prontidão, quando os houver.

Para parar os simuladores: `docker rm -f hpesim-nimble hpesim-wsapi`.

## 10. Atualizar, ver logs, parar

```bash
git pull                  # ou o checkout de outro branch
make up                   # reconstrói e reinicia; as migrações correm sozinhas
make logs                 # logs de todos os serviços (Ctrl+C para sair)
docker compose logs backend worker --tail 100
make down                 # pára; os dados ficam no volume postgres-data
docker compose down -v    # pára e APAGA os dados (volta ao início, com o admin do .env)
```

## Problemas comuns

- **`permission denied ... docker.sock`:** falta sair e entrar de novo depois do `usermod -aG docker`.
- **`toomanyrequests` / `429` ao descarregar imagens:** limite de downloads anónimos do Docker Hub.
  Faça `docker login` com uma conta Docker Hub, ou espere e tente de novo.
- **`port is already allocated`:** outra coisa usa a 8080 ou a 8000 (`sudo ss -ltnp | grep -E
  ':8080|:8000'`). Pare-a, ou mude a porta da esquerda no `docker-compose.yml`, por exemplo
  `"8081:80"`.
- **O login falha com a password do `.env`:** a password inicial só se aplica quando a base de dados
  está vazia. Se já trocou a password, use a nova. Se a esqueceu, `docker compose down -v` apaga
  tudo e o `admin` volta a ser criado.
- **A descoberta de um equipamento real falha:** o worker precisa de chegar ao equipamento (SNMP
  UDP 161, SSH 22, HTTPS 443). Confirme a partir do servidor, por exemplo com `nc -vz <ip> 443`.
