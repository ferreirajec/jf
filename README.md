# DataCenter Manager

Plataforma de gestão de infraestrutura de datacenter: descoberta e inventário de equipamentos,
topologia, orquestração de firmware, provisionamento de storage e compliance.

Estado atual: **fase 8 + alertas**. Inclui autenticação com JWT e RBAC, inventário de dispositivos,
descoberta automática por SNMP v2c e v3, por SSH (CLI) e pela API REST dos arrays de storage
(NetApp ONTAP), inventário físico, conformidade de firmware, estado de saúde, topologia, jobs com
aprovação a quatro olhos para upgrades de firmware (Cisco e Arista por SSH, **NetApp ONTAP pela
API, com verificações de prontidão do storage**) e **provisionamento de storage** (criar,
redimensionar e apagar volumes NFS/iSCSI), **alertas com notificações por e-mail e webhook
(Teams, Slack)**, tarefas em segundo plano (Celery), migrações Alembic e
logs JSON.

## Como testar

Há três formas, da mais simples para a mais completa.

### 1. Pela CI do GitHub (sem instalar nada)

Cada pull request corre automaticamente três jobs no separador **Checks** do PR:

| Job | O que verifica |
|---|---|
| `backend` | lint, testes em SQLite e em Postgres 16, incluindo descoberta SNMP v2c e v3 contra um agente simulado |
| `frontend` | TypeScript, testes Vitest e build |
| `docker compose smoke test` | constrói as imagens, levanta a stack completa e, através do nginx, faz login, gere um dispositivo e corre descobertas reais pelo worker contra os simuladores SNMP e SSH (inventário, saúde, firmware, topologia) e uma pré-verificação de upgrade de firmware por SSH |

Se um job falhar, abra-o para ver o passo e os logs (o job de compose mostra os logs de todos os
contentores no fim).

### 2. Com Docker no seu computador

```bash
git clone https://github.com/ferreirajec/jf && cd jf
git checkout feature/fase2-migracoes-logging   # ou master, depois do merge
cp .env.example .env    # altere SECRET_KEY e FIRST_ADMIN_PASSWORD
make up                 # ou: docker compose up -d --build
NEW_ADMIN_PASSWORD='uma-password-nova-sua' make smoke   # teste automático contra a stack
```

No primeiro login o `admin` tem de trocar a password do `.env` (ver *Utilizadores*). O smoke
test faz essa troca quando recebe `NEW_ADMIN_PASSWORD`. Depois disso, use a password nova como
`ADMIN_PASSWORD`.

Depois abra:

- Aplicação: http://localhost:8080 (login com `admin` e o `FIRST_ADMIN_PASSWORD` do `.env`;
  a aplicação pede logo uma password nova)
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
FIRST_ADMIN_MUST_CHANGE_PASSWORD=false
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

Os testes usam dois equipamentos simulados, gerados por `backend/tests/snmpdata/generate.py`: um
switch Cisco (community `cisco-switch`) e um leaf Arista com sensores (community `arista-leaf`). Para o usar à mão, com o stack a correr:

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

## Estado de saúde

Cada descoberta SNMP lê também os sensores do equipamento:

- **ENTITY-SENSOR-MIB** (padrão): temperaturas, ventoinhas (RPM), tensões, correntes, potência
  e estado das fontes. Na Arista os limites de aviso/crítico vêm da ARISTA-ENTITY-SENSOR-MIB.
- **CISCO-ENVMON-MIB** nos Cisco: estado de fontes, ventoinhas e temperaturas como o próprio
  equipamento o avalia. Plataformas que só têm CISCO-ENTITY-SENSOR-MIB também são lidas.

Cada leitura fica `ok`, `warning`, `critical`, `unknown` ou `not-present`. Uma leitura `ok` acima
de um limite passa a `warning` ou `critical`. O estado do equipamento é o pior de todas as
leituras; sem leituras é `unknown`. Se a descoberta falhar, o estado volta a `unknown` e as
últimas leituras ficam visíveis com a hora em que foram feitas.

Onde aparece:
- Na lista **Devices**: quatro cartões com o total por estado (clique para filtrar) e a coluna
  Health.
- Na página de cada equipamento, na secção **Health**, com o valor, os limites e a origem de
  cada leitura.
- Nos logs do worker: uma mudança de estado gera `device health changed`, com as leituras com
  problema.

A saúde é lida a cada descoberta, de hora a hora por omissão (`DISCOVERY_INTERVAL_MINUTES`).
Alertas e métricas para Prometheus ficam para a fase 10.

## Descoberta por SSH (CLI)

Para equipamentos sem SNMP, ou para completar o que o SNMP não dá, a plataforma liga-se por SSH
(Netmiko). Corre `show version`, `show inventory` e `show lldp neighbors detail` e interpreta a
saída com os templates TextFSM da comunidade (ntc-templates).

| Plataforma | Netmiko | Lê |
|---|---|---|
| Cisco IOS / IOS-XE | `cisco_ios`, `cisco_xe` | versão, modelo, série, uptime, inventário, LLDP, CDP, portas (VLANs) e tabela de MACs |
| Cisco NX-OS | `cisco_nxos` | idem |
| Arista EOS | `arista_eos` | idem, sem CDP (+ `show hostname`) |
| Brocade Fabric OS | `brocade_fos` | ver [SAN Fibre Channel](#san-fibre-channel) |
| Cisco MDS (NX-OS e SAN-OS) | `cisco_nxos` ou `cisco_mds` | idem; `cisco_mds` para SAN-OS antigo |

Como usar:
1. Em **Credentials**, crie uma credencial **SSH (CLI)** com utilizador e password e/ou chave
   privada (Ed25519, ECDSA ou RSA, com passphrase opcional). Se o equipamento entra em `>`,
   indique também o enable secret.
2. No equipamento, escolha a **SSH credential**, a porta e a plataforma. Com `autodetect` a
   plataforma é descoberta a partir do `show version`, o que demora mais uns segundos.
3. Pode ter só SNMP, só SSH, ou os dois:
   - Com os dois, o SNMP responde primeiro e o SSH preenche o que faltar. O plugin aparece como
     `cisco+ssh_cisco_ios`.
   - Se só um responder, a descoberta conta como sucesso e o erro do outro fica visível no
     histórico.
   - O estado de saúde vem sempre do SNMP.

Teste manual:

```bash
ssh netops@10.0.0.1 "show version"
```

O utilizador só precisa de privilégio de leitura (`show`). Não é feita nenhuma alteração de
configuração.

> **Segurança:** por agora a chave do servidor SSH é aceite sem verificação (como o
> `StrictHostKeyChecking=no`). A verificação das host keys fica para a fase 9, com o Vault.

### Portas dos switches: VLANs e tabela de MACs

Nos switches Ethernet (IOS/IOS-XE, NX-OS e EOS) a descoberta SSH lê também:

| Comando | Para quê |
|---|---|
| `show interfaces switchport` (`show interface switchport` no NX-OS) | modo de cada porta (access, trunk, routed), VLAN de acesso, VLAN nativa, VLANs permitidas e voice VLAN |
| `show mac address-table` | que MACs o switch aprendeu e em que porta e VLAN |

- Se o switch não tiver um destes comandos, a descoberta continua e fica guardado o que já havia.
- Num MDS estes comandos não são enviados.

A página do switch mostra a secção **Switch ports**. Para cada porta aparece:
- o modo e as VLANs;
- o que lá está ligado (vizinho LLDP/CDP ou NIC de um host);
- as VLANs que esse host usa;
- o número de MACs;
- o resultado da verificação.

Por baixo está a tabela de MACs, com pesquisa.

**Verificação de VLANs host ↔ switch.** Para cada NIC de um host (vCenter, Hyper-V, VME)
ligada a uma porta conhecida, as VLANs que o host marca (port groups e VMkernel) são
comparadas com a configuração da porta. A verificação assinala:
- **porta trunk sem uma das VLANs** do host. Exemplo: o host usa a VLAN 110 e a porta tem
  `switchport trunk allowed vlan 10,20,100`;
- **VLAN do host igual à VLAN nativa do trunk.** O switch envia essa VLAN sem tag, mas o host
  espera-a com tag;
- **host a marcar VLANs numa porta access** (ou numa porta routed).

Port groups em trunk (`0-4094`) e NICs sem VLAN não são verificados.

As diferenças aparecem em quatro sítios:
- nas ligações em **Compute**;
- na porta do host e no cabo do **Data center diagram**, com o cabo a magenta;
- na secção **Switch ports**;
- num alerta da categoria **VLANs**, um por porta do switch.

**Tabela de MACs como alternativa ao CDP/LLDP.** Quando nem o host nem o switch veem a ligação
por CDP/LLDP, procura-se o MAC da NIC nas tabelas de MACs dos switches. O mesmo MAC é aprendido
em todos os switches pelo caminho, por isso a escolha é feita assim:
1. ficam de fora as portas que ligam a outro switch conhecido (vizinho LLDP/CDP);
2. das que sobram, fica a porta com menos MACs, que é a porta de acesso onde o host está.

A ligação aparece com o método "MAC table (switch)".

Sem equipamentos, há um simulador SSH com as três CLIs (saída gravada em
`backend/tests/sshdata/`):

```bash
cd backend && python -m tests.sshsim --host 0.0.0.0 --base-port 2200
# cisco_ios em 2200 (enable secret enablepass123), cisco_nxos em 2201, arista_eos em 2202,
# Brocade FOS (fabric A) em 2203 e Cisco MDS (fabric B) em 2204
# utilizador netops, password sshpass123
```

## SAN Fibre Channel

Os switches FC Brocade e Cisco MDS são descobertos por SSH, só com comandos de leitura. A
descoberta não altera nada no switch: nem zoning, nem portas, nem configuração.

Os parsers leem as tabelas pelos cabeçalhos e por padrões, não por colunas fixas. Assim a mesma
descoberta serve modelos e versões diferentes. Um comando que uma versão não tenha
(`% Invalid command`, `command not found`) conta como saída vazia e não faz falhar a descoberta.

| | Brocade Fabric OS | Cisco MDS |
|---|---|---|
| Versões | FOS 5.x a 9.x (switches e diretores com slots) | SAN-OS 3.x, NX-OS 5.x a 9.x |
| Comandos | `version`, `switchshow`, `chassisshow`, `fabricshow`, `islshow`, `nsshow`, `cfgshow`, `porterrshow`, `uptime` | `show version`, `show inventory`, `show interface brief`, `show interface`, `show flogi database`, `show fcns database`, `show zoneset active`, `show topology`, `show fcdomain`, `show cdp neighbors detail` |
| Modelo | pelo `switchType` (300, 5100, 6505, 6510, 6520, G610, G620, G630, G720, G730, DCX, DCX 8510, X6, X7, 7810, 7840…); os desconhecidos aparecem como `switchType N` | pelo `show version` / `show inventory` (MDS 9124, 9148S, 9396T, 9706…) |
| Fabric | WWN do switch principal (`fabricshow`) e nome do fabric | `Running fabric name` de cada VSAN (`show fcdomain`) |

O que fica guardado em cada descoberta:
- **Portas:** estado, tipo (F, E, TE…), velocidade, VSAN, vizinho do ISL, port-channel e
  contadores de erros (CRC, link failures, loss of sync e loss of signal).
- **Dispositivos com login no switch:** WWPN, WWNN, FCID, porta e alias.
  - Tipo `initiator` ou `target`. No FOS anterior à 7, deduz-se do FC4 e dos dados de inquiry.
  - Fabricante, pelo nome simbólico ou pelo `fcns`.
  - Zonas onde entra.
- **Zoning ativo:** a configuração efetiva no Brocade, o zoneset ativo no MDS. Os membros
  `device-alias` passam a WWPN.
- **ISLs:** aparecem na **Topology** como ligações `fc`, a violeta.

Como usar:
1. Crie uma credencial **SSH (CLI)**. Basta um utilizador só de leitura (`user` no FOS,
   `network-operator` no MDS).
2. Adicione cada switch como equipamento, com a credencial SSH. Pode indicar a plataforma ou
   deixar a deteção automática:
   - Brocade: reconhecido pelo prompt (`switch:FID128:admin>`);
   - SAN-OS antigo: reconhecido pela resposta a `show version`.
3. Corra a descoberta. O equipamento passa a `san-switch` e ganha a secção **Fibre Channel**,
   com portas, logins e zonas.

A página **SAN** mostra:
- **Fabrics:** switches, principal, domain ID, initiators, targets e portas online.
- **Redundância de fabric:** cada host e cada array deve chegar a dois fabrics.
  - Hosts agrupados pelo nome que o driver da HBA regista (`HN:esx01`) ou pelo alias sem o
    sufixo da porta (`esx01_hba0` e `esx01_hba1` dão `esx01`).
  - Arrays agrupados pelo node WWN.
  - Os que só chegam a um fabric aparecem primeiro e abrem um alerta **SAN fabrics** (warning),
    desde que haja pelo menos dois fabrics conhecidos.
- **Pesquisa:** em que switch e porta está um WWPN, alias ou host.

**Prontidão do storage.** Quando há switches descobertos, as verificações de prontidão do ONTAP
ganham a área **SAN fabrics**:
- os iniciadores de cada igroup FC com LUNs têm de chegar a dois fabrics;
- as portas FC de cada nó também.

Mudanças nos switches FC ficam para depois:
- primeiro, upgrade de firmware (`firmwaredownload` no FOS, `install all` no MDS), com as mesmas
  aprovações dos outros jobs;
- por fim, zoning.

## Topologia

A página **Topology** desenha a rede a partir dos vizinhos que cada descoberta encontra:

- **LLDP** (LLDP-MIB ou `show lldp neighbors detail`) em todos os fabricantes.
- **CDP** nos Cisco: CISCO-CDP-MIB por SNMP (as portas locais vêm da IF-MIB) ou
  `show cdp neighbors detail` por SSH. Se o LLDP e o CDP virem o mesmo vizinho na mesma porta,
  fica um só, do LLDP, com a plataforma que o CDP indicou.

Como o mapa é construído:
- Cada equipamento do inventário é um nó, mesmo sem ligações.
- Os vizinhos que não estão no inventário aparecem como nós a tracejado ("not in inventory"),
  com IP e plataforma quando conhecidos. Um vizinho visto por vários equipamentos é um só nó.
- Os vizinhos são associados a equipamentos do inventário pelo nome (com ou sem domínio, e sem
  o número de série que o NX-OS acrescenta) ou pelo IP de gestão. A associação é refeita sempre
  que o mapa abre, por isso um equipamento acrescentado depois liga-se sem nova descoberta.
- Um cabo visto pelas duas pontas conta como uma ligação. Os nomes das portas são comparados
  já normalizados (`Te1/1/1` = `TenGigabitEthernet1/1/1`). Uma ligação vista só por uma ponta
  fica a tracejado. Várias ligações entre os mesmos dois nós são uma linha mais grossa ("2
  links").

Na página:
- **Site** mostra um site e os vizinhos diretos dos seus equipamentos, mesmo que estejam noutro
  site.
- **Colour by** pinta os nós pelo estado (online, unreachable…) ou pela saúde.
- **Unmanaged neighbours** e **Port labels** mostram ou escondem os vizinhos fora do
  inventário e as portas.
- Clique num nó ou numa ligação para ver as portas; duplo clique abre a página do equipamento.
- A disposição é automática, com os equipamentos com mais ligações em cima. Pode arrastar os
  nós e usar **Save layout** (admin, operator, engineers): a disposição é partilhada por todos.
  **Auto layout** volta a calcular e **Reset saved** esquece a disposição guardada.

### Diagrama do data center

Na mesma página, o separador **Data center diagram** junta todo o inventário num só desenho.
Também se abre pelo botão **Data center diagram** na página **Devices**, ao lado de
**Discover all**. O desenho tem quatro faixas, de cima para baixo:

| Faixa | O que mostra |
|---|---|
| Network | switches, routers e firewalls, e os vizinhos LLDP/CDP fora do inventário |
| Compute | hosts dos gestores de virtualização (vCenter, Hyper-V, Morpheus) agrupados por cluster, com VMs, cores e memória; nós SimpliVity (versão OmniStack, estado do OVC), dentro do host quando o gestor também o reporta; servidores do inventário que não são hosts |
| SAN | switches Fibre Channel agrupados por fabric |
| Storage | arrays de storage |

As ligações entre faixas vêm do que a DCM já correlaciona:

- **Ethernet** (cinzento): switch a switch (LLDP/CDP) e placa de rede do host à porta do switch
  (CDP/LLDP do hipervisor ou do switch, ou o MAC), com as VLANs e as funções que a placa leva
  (management, vMotion, vSAN, VMs…).
- **iSCSI** (azul): as placas de rede do host que levam tráfego iSCSI (port binding do adaptador
  iSCSI, ou um VMkernel num port group iSCSI), à porta do switch, com a VLAN no rótulo.
- **Fibre Channel** (violeta): ISLs, HBA do host à porta do switch SAN (login no fabric) e porta
  de destino do array ao switch SAN. O array é reconhecido pelo WWPN da sua LIF FC (ONTAP) ou,
  na falta dela, pelo alias da porta.
- **Datastore / iSCSI target → array** (verde-azulado, pontilhado): do cluster ao array que serve
  os seus datastores (export NFS ou LUN) e às LIFs iSCSI a que os adaptadores dos hosts se ligam
  (endereço do send/static target = endereço da LIF).

Ao clicar num host, o painel mostra cada porta (NIC, HBA FC, adaptador iSCSI): o que leva
(funções, VLANs, port groups), onde está ligada (switch e porta, switch SAN e porta, ou os targets
iSCSI e a LIF/SVM do array) e as portas VMkernel (IP, VLAN, MTU, serviços e uplinks). A página
**Compute** mostra o mesmo nos detalhes do host, e o separador **Connections** tem o tipo
*iSCSI adapter → array target (LIF)*.

As VLANs vêm do lado do host: port groups standard e distribuídos (vCenter), VMkernel e a VLAN
nativa que o switch anuncia por CDP/LLDP. A configuração de VLANs das portas do switch ainda não
é lida, e no Hyper-V e no Morpheus ainda não são recolhidas as VLANs nem o port binding iSCSI.

Uma ligação vista só por uma ponta fica a tracejado; uma ligação em baixo fica a vermelho. As
caixas tomam a cor do pior estado: equipamento inacessível, saúde em aviso, host desligado ou em
manutenção, e as verificações da SimpliVity (Arbiter, OVC, capacidade…). Um gestor de
virtualização não aparece como caixa, mas dá o nome ao grupo dos seus hosts. Um host que é um
servidor do inventário (mesmo número de série ou nome) é uma só caixa, com ligação à página do
servidor.

Os filtros são o site, as faixas, os tipos de ligação (Ethernet, iSCSI, FC, Storage), os vizinhos
fora do inventário e os rótulos das portas. A disposição pode
ser guardada como a do mapa de rede, mas à parte: **Reset saved** só esquece a deste desenho.

## Tarefas e upgrades de firmware

A página **Jobs** coordena os upgrades de firmware. Cada upgrade precisa da aprovação de uma segunda
pessoa antes de mexer nos equipamentos.

**1. Imagens.** Em **Firmware → Images**, registe cada imagem:
- fabricante e plataforma;
- versão, escrita como a descoberta a mostra (`17.12.4`, `10.3(5)`, `4.32.2F`);
- nome do ficheiro no flash e URL do servidor de ficheiros de onde os equipamentos a copiam
  (http, https, ftp, sftp, tftp ou scp);
- opcionalmente, o tamanho, para verificar o espaço livre, e o MD5, para verificar a cópia.

A aplicação não guarda os ficheiros. Os equipamentos vão buscá-los diretamente ao servidor de
ficheiros.

**2. Pedido.** Há duas formas de pedir um upgrade:
- **Upgrade** numa linha não conforme da tabela de conformidade, que escolhe já a imagem da versão
  alvo;
- **Jobs → New upgrade**, onde escolhe os equipamentos. Só pode escolher os compatíveis: com
  credencial SSH, do mesmo fabricante e plataforma e com o modelo certo.

Opções do pedido:
- hora de início e fim da janela de manutenção;
- quantos equipamentos de cada vez;
- parar após N falhas;
- só copiar e preparar o boot, sem reload;
- VRF da cópia, no NX-OS.

**3. Aprovação (quatro olhos).**
- Quem aprova ou rejeita: admin, network-engineer ou storage-engineer, mas nunca quem fez o pedido.
- A rejeição exige um motivo.
- O menu Jobs mostra quantos pedidos esperam pela sua aprovação.
- Um **dry run** (só pré-verificações) não precisa de aprovação, porque só lê dos equipamentos.
- `JOB_REQUIRE_APPROVAL=false` e `JOB_ALLOW_SELF_APPROVAL=true` desligam estas regras, por exemplo
  num laboratório.

**4. Execução.** O worker liga-se por SSH (Netmiko) a cada equipamento e faz estes passos:

| Passo | Cisco IOS / IOS-XE | Cisco NX-OS | Arista EOS |
|---|---|---|---|
| pré-verificações | `show version`, `dir flash:` (espaço, ficheiro já presente) | `dir bootflash:` | `dir flash:` |
| cópia | `copy <url> flash:<ficheiro>` | `copy <url> bootflash:<ficheiro> [vrf]` | `copy <url> flash:<ficheiro>` |
| verificação | `verify /md5` | `show file … md5sum` | `verify /md5` |
| boot | `boot system flash:…` + `write memory` | `boot nxos bootflash:…` + `copy run start` | `boot system flash:…` + `write memory` |
| reload | `reload` | `reload` | `reload` |
| pós-verificação | espera que volte e confirma a versão com `show version` | idem | idem |

- Um equipamento que já corre a versão alvo é saltado.
- Depois do upgrade corre uma descoberta, que atualiza o firmware, o inventário e o histórico de
  firmware.
- Enquanto é atualizado, o equipamento fica em `maintenance` e a descoberta periódica não lhe toca.
- Pode parar um job a correr: o equipamento em curso termina o passo atual e os restantes ficam
  cancelados. Um cancelamento antes da cópia, do boot ou do reload não chega a mudar nada.
- A página do job mostra o passo em curso, o registo completo dos comandos de cada equipamento e o
  histórico de quem pediu, aprovou, rejeitou ou cancelou.

O IOS-XE é suportado em modo *bundle* (`boot system flash:<imagem>`). O modo *install* fica para
mais tarde.

Tempos de espera (`.env`):

| Variável | Valor por omissão | Para quê |
|---|---|---|
| `UPGRADE_COPY_TIMEOUT_SECONDS` | 3600 | duração máxima da cópia |
| `UPGRADE_RELOAD_WAIT_SECONDS` | 120 | espera antes de voltar a tentar o login |
| `UPGRADE_POLL_INTERVAL_SECONDS` | 30 | intervalo entre tentativas |
| `UPGRADE_RELOAD_TIMEOUT_SECONDS` | 1800 | prazo para o equipamento voltar |
| `ONTAP_UPDATE_TIMEOUT_SECONDS` | 18000 | prazo para o update de um array pela API: cluster ONTAP (todos os nós) ou grupo NimbleOS |

O `beat` arranca os jobs agendados à hora marcada e falha os que perderam a janela. Também volta a
enviar jobs que o worker nunca recebeu e marca como falhados os jobs cujo worker morreu a meio, o que
se deteta porque o job deixa de dar sinal de vida.

Para experimentar sem equipamentos, o simulador SSH (`python -m tests.sshsim`) também imita um
upgrade:
- o servidor de ficheiros oferece `cat9k_iosxe.17.12.04.SPA.bin` (IOS, 17.12.4),
  `nxos64-cs.10.3.5.M.bin` (NX-OS, 10.3(5)) e `EOS-4.32.2F.swi` (EOS, 4.32.2F), com qualquer URL;
- o MD5 é o MD5 do nome do ficheiro;
- depois do reload, o equipamento fica 2 s indisponível e volta com a versão nova.

## Alertas e notificações

O worker avalia os alertas a cada minuto (`ALERT_EVALUATION_SECONDS`). Para isso o serviço
`beat` do docker compose tem de estar a correr.

| Categoria | Quando abre | Severidade | Quando resolve |
|---|---|---|---|
| Reachability | a última descoberta não chegou ao equipamento | critical | a descoberta volta a ter sucesso |
| Health | sensores em warning ou critical; o alerta lista os sensores | warning / critical | a saúde volta a ok |
| Firmware compliance | a versão não está aprovada na baseline que se aplica | warning | a versão passa a estar aprovada |
| Storage capacity | agregado (ONTAP), pool (Nimble) ou sistema (Alletra 9000/MP, Primera, 3PAR, onde os CPGs partilham o espaço livre) acima de `STORAGE_MAX_POOL_USAGE_PERCENT`; o título usa o termo da plataforma, por exemplo `nimble-grp01: pool default 95% used` ou `alletra-mp01: system 96% used` | warning; critical a partir de `ALERT_POOL_CRITICAL_PERCENT` (97) | a ocupação desce abaixo do limite |
| Upgrade readiness | a última verificação de prontidão de um array (manual ou agendada) tem erros; o alerta lista-os | warning | uma verificação seguinte sem erros; uma verificação que não conseguiu ler o array também o resolve, porque já não se sabe o estado |
| SAN fabrics | host ou array FC com login num só fabric (com dois ou mais fabrics conhecidos) | warning | passa a ter login nos dois fabrics |
| VLANs (host vs switch) | a porta do switch onde está uma NIC de um host não transporta as VLANs que o host usa (trunk sem a VLAN, VLAN igual à nativa, porta access); um alerta por porta | warning | a porta passa a transportar as VLANs (ou o host deixa de as usar) |
| HCI (SimpliVity) | uma verificação da federação SimpliVity em erro ou aviso (versões, Arbiter, OVC, federação, storage, hardware); um alerta por verificação e alvo | critical (erro) / warning (aviso) | a descoberta seguinte já não mostra o problema |
| Jobs | job à espera de aprovação | info | o job é aprovado ou rejeitado |
| Jobs | job falhado nas últimas `ALERT_FAILED_JOB_HOURS` (24) | warning | resolvido à mão (**Resolve**) |

Cada alerta tem uma de três situações:
- **Aberto:** à espera que alguém o veja. Todos os papéis menos `viewer` e `auditor` podem fazer
  **Acknowledge**.
- **Reconhecido:** alguém já o viu, mas continua ativo. Se piorar (por exemplo, de warning para
  critical), volta a ficar aberto e é notificado outra vez.
- **Resolvido:** a condição desapareceu. Um equipamento apagado também resolve os seus alertas,
  e o alerta guarda o nome do equipamento.

Onde aparecem:
- página **Alerts**, com um contador na barra de navegação (vermelho se houver críticos);
- secção **Active alerts** na página de cada equipamento.

O admin tem ainda o botão **Check now**, que faz a avaliação de imediato.

### Canais de notificação

Configuram-se em **Alerts → Notification channels** (só admin). Cada canal recebe **uma mensagem
por avaliação** com todos os alertas novos, piorados e, se o canal quiser, resolvidos. Assim, 50
equipamentos fora da baseline dão uma mensagem e não 50.

Cada canal filtra por severidade mínima e por categorias. O botão **Send test** envia uma mensagem
de teste, e a lista mostra a última mensagem enviada ou o último erro.

- **E-mail:** usa o servidor SMTP das definições.

  ```
  SMTP_HOST=smtp.example.com
  SMTP_PORT=587
  SMTP_SECURITY=starttls        # starttls | ssl | none
  SMTP_USERNAME=dcm
  SMTP_PASSWORD=...
  SMTP_FROM=dcm@example.com
  PUBLIC_URL=https://dcm.example.com   # link "Alerts" nas mensagens
  ```

- **Webhook:**
  - **Microsoft Teams:** cartão Adaptive Card, para um webhook de um *workflow* do Teams
    ("Post to a channel when a webhook request is received").
  - **Slack / Mattermost:** campo `text`.
  - **Genérico:** JSON com `title`, `text`, `url` e a lista `alerts`, cada um com `event`,
    `severity`, `category`, `title`, `detail`, `hostname`, etc.

  O URL do webhook costuma levar um token, por isso fica cifrado na base de dados. A API devolve
  só o host.

## Utilizadores

Os utilizadores são locais: ficam na base de dados do DCM, com a password guardada em bcrypt.
Os administradores gerem-nos no menu **Users**:

- **Criar:** com papel e password. Por omissão a password é *temporária*: no primeiro login a
  pessoa só pode escolher a sua, e o resto da aplicação fica bloqueado até lá. Para contas de
  serviço (scripts, papel `automation`), desmarque essa opção.
- **Mudar o papel, desativar ou reativar.** Os utilizadores não se apagam: desativados, deixam
  de entrar e a auditoria continua a mostrar o nome. O último admin ativo não pode ser
  desativado nem despromovido, e ninguém se pode desativar a si próprio.
- **Repor a password** (esquecida): uma temporária, a trocar no login seguinte.
- **Desbloquear e terminar sessões.** Depois de `LOGIN_MAX_FAILURES` falhas seguidas (5), a
  conta fica bloqueada `LOGIN_LOCKOUT_MINUTES` (15). A resposta ao login é sempre a mesma, não
  diz se o utilizador existe nem se está bloqueado. **Sign out** termina todas as sessões
  (por exemplo, num portátil perdido).

Cada pessoa muda a sua password clicando no nome, no canto superior direito (*My account*).

**Regras das passwords:**
- pelo menos `PASSWORD_MIN_LENGTH` caracteres (12);
- não pode conter o nome de utilizador;
- não pode ser só algarismos;
- não pode ser uma palavra comum (`Password123!`, `Welcome2026`, …).

Uma frase funciona bem.

**Sessões:** mudar a password, mudar o papel, desativar ou repor a password termina logo
todas as sessões desse utilizador. Os tokens antigos deixam de funcionar sem esperar que
expirem.

**Primeiro arranque:** o admin criado com `FIRST_ADMIN_PASSWORD` tem de a trocar no primeiro
login (`FIRST_ADMIN_MUST_CHANGE_PASSWORD=true`).

Tudo isto fica na auditoria, com as passwords mascaradas.

## Auditoria

Todas as alterações feitas pela API ou pela interface ficam registadas na tabela
`audit_events`: quem (utilizador e papel), quando, de que IP (e `X-Forwarded-For`, se houver),
o quê (ação, método e caminho), sobre que objeto (tipo, id e nome — por exemplo o hostname do
dispositivo), o resultado (`success`, `failure` ou `denied`, com o código HTTP) e o corpo do
pedido. Os logins também ficam registados, incluindo os falhados. As leituras (GET) não.

- **Segredos mascarados:** passwords, chaves privadas, passphrases, communities SNMP, tokens e
  URLs de webhook aparecem como `***`. No login só fica o nome de utilizador.
- **Quem vê:** `admin` e o novo papel `auditor`. O `auditor` só lê: vê tudo o que o `viewer`
  vê e, além disso, a auditoria.
- **Interface:** menu *Audit*, com pesquisa, filtros (utilizador, ação, resultado, objeto,
  intervalo de datas) e exportação para CSV dos eventos filtrados. Clique numa linha para ver
  o detalhe.
- **Retenção:** `AUDIT_RETENTION_DAYS` (365 por omissão; 0 guarda tudo). O worker apaga os
  eventos mais antigos a cada 6 horas.
- Cada evento também é escrito no log (`logger: dcm.audit`), para quem envia os logs para um
  SIEM.

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/audit?outcome=denied&since=2026-12-01T00:00:00Z"
curl -s -H "Authorization: Bearer $TOKEN" -o audit.csv \
  "http://localhost:8000/api/v1/audit/export.csv?user=maria"
```

## Credenciais no HashiCorp Vault

Em vez de guardar as passwords, communities e chaves na base de dados (cifradas), uma
credencial pode apontar para um segredo do Vault. O DCM lê-o quando precisa: descoberta,
upgrades, jobs de storage, verificações de prontidão. Nada desse segredo fica na base de dados.
Assim, a rotação de passwords é feita no Vault e o DCM usa a nova sem alterar nada.

**Configuração** (`.env`):

| Variável | |
|---|---|
| `VAULT_ADDR` | ex. `https://vault.example.com:8200`. Vazio: Vault não é usado |
| `VAULT_AUTH_METHOD` | `approle` (recomendado) ou `token` |
| `VAULT_ROLE_ID`, `VAULT_SECRET_ID` | AppRole. O token é renovado sozinho antes de expirar |
| `VAULT_TOKEN` | com `token` |
| `VAULT_NAMESPACE` | Vault Enterprise / HCP |
| `VAULT_KV_MOUNT`, `VAULT_KV_VERSION` | o motor KV (por omissão `secret`, versão 2) |
| `VAULT_CA_CERT`, `VAULT_VERIFY_TLS` | certificado do Vault |
| `VAULT_CACHE_SECONDS` | os segredos ficam em memória este tempo (300 s) para não ler o Vault por cada equipamento |

**No Vault** — uma política só de leitura, só para o caminho do DCM:

```bash
vault auth enable approle
vault policy write dcm - <<'HCL'
path "secret/data/dcm/*" { capabilities = ["read"] }
HCL
vault write auth/approle/role/dcm token_policies=dcm token_ttl=1h
vault read -field=role_id auth/approle/role/dcm/role-id           # VAULT_ROLE_ID
vault write -f -field=secret_id auth/approle/role/dcm/secret-id   # VAULT_SECRET_ID

# Um segredo por credencial, com as chaves do tipo:
vault kv put -mount=secret dcm/network/ios username=netops password='...' enable_secret='...'
vault kv put -mount=secret dcm/storage/ontap username=admin password='...'
vault kv put -mount=secret dcm/snmp/core community='...'
```

| Tipo | Chaves lidas |
|---|---|
| SNMP v2c | `community` |
| SNMP v3 | `username`, `auth_password`, `priv_password` |
| SSH | `username`, `password` e/ou `private_key`, `passphrase`, `enable_secret` |
| API (storage) | `username`, `password` |

Se o segredo tiver `username`, este prevalece sobre o da credencial.

**No DCM**, em *Credentials → Add credential*:

1. Escolha *Secrets: in HashiCorp Vault*.
2. Indique o caminho (ex. `dcm/network/ios`) e, se não for o de omissão, o mount.
3. Ao gravar, o DCM lê o segredo e recusa-o se faltar alguma chave obrigatória.

O botão **Check** volta a lê-lo, sem cache, e mostra as chaves encontradas, nunca os valores.
O estado da ligação aparece no topo da página. Na API: `GET /api/v1/vault/status`.

Se o Vault estiver em baixo, a descoberta falha com `SSH: Vault: …` e os jobs falham com
`Vault: …`. As credenciais guardadas no DCM continuam a funcionar.

Para experimentar sem um Vault, há um Vault em modo dev (em memória, não usar em produção):

```bash
docker compose --profile vault up -d vault
# no .env: VAULT_ADDR=http://vault:8200  VAULT_AUTH_METHOD=token  VAULT_TOKEN=dev-only-token
docker compose exec -e VAULT_TOKEN=dev-only-token -e VAULT_ADDR=http://127.0.0.1:8200 vault \
  vault kv put -mount=secret dcm/network/ios username=netops password=...
docker compose up -d backend worker beat
```

## Host keys SSH

Antes de enviar qualquer credencial, o DCM lê a host key do equipamento, sem autenticação, e
compara-a com a chave guardada no dispositivo. Depois faz o login com essa chave fixada, por
isso uma segunda ligação atendida por outra máquina também é recusada. A verificação aplica-se
à descoberta SSH e aos upgrades de firmware, incluindo a ligação depois do reload.

`SSH_HOST_KEY_POLICY`:

- `tofu` (por omissão, *trust on first use*): a primeira descoberta SSH com sucesso guarda a
  chave. A partir daí, uma chave diferente é recusada com a mensagem
  `SSH host key changed … expected SHA256:…, got SHA256:…`.
- `strict`: só liga a equipamentos com a chave já guardada. Útil depois de todos os
  equipamentos terem sido descobertos uma vez.
- `off`: aceita qualquer chave, como antes. Não é recomendado.

A fingerprint aparece na página do dispositivo, em *Discovery settings*. Se o equipamento foi
substituído ou teve a chave regenerada, confirme a nova fingerprint na consola do equipamento
e use **Forget**: a próxima
descoberta guarda a chave nova. Mudar o IP ou a porta SSH do dispositivo também esquece a
chave. As duas ações ficam na auditoria.

## Testar as ligações

O botão **Test connections** na página do dispositivo experimenta cada protocolo com
credencial (SNMP, SSH e API) passo a passo e mostra onde falha, com uma sugestão do que
verificar. Não guarda nada: nem inventário, nem host key, nem uma corrida de descoberta.

| Protocolo | Passos |
|---|---|
| SNMP | GET de `sysName`, `sysDescr` e `sysObjectID` |
| SSH | ligação TCP; banner e algoritmos que o equipamento oferece; host key (comparada com a guardada); login e prompt; modo enable, se a credencial tiver enable secret |
| API | ligação TCP; login e versão (cluster ONTAP, grupo Nimble, sistema WSAPI, vCenter, PowerShell no Hyper-V, Morpheus, OmniStack) |

`POST /api/v1/devices/{id}/connection-test` aceita no corpo os mesmos campos do dispositivo
(credenciais, portas, plataformas, `ssh_legacy_algorithms`) para testar valores que ainda não
foram guardados. Os campos omitidos usam os do dispositivo.

### Switches antigos: algoritmos SSH legacy

Switches antigos (IOS 12.x/15.x, NX-OS e SAN-OS antigos, Fabric OS antigo) só conhecem
algoritmos SHA-1 e dão o erro `Incompatible ssh peer (no acceptable kex algorithm)`. Para
esses equipamentos, ative **Allow legacy SSH algorithms** em *Discovery settings*. A opção
permite troca de chaves SHA-1 (`diffie-hellman-group1/14/group-exchange-sha1`), host keys
`ssh-rsa`, 3DES e MD5. Os algoritmos modernos continuam a ser tentados primeiro. A opção é por
dispositivo e vale para a descoberta, os testes e os upgrades de firmware.

Sem a opção, estes algoritmos estão desligados. O teste de ligação e o erro da descoberta dizem
quando o equipamento só oferece algoritmos legacy. Quando possível, atualize o firmware do
switch.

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

### Upgrade de NetApp ONTAP (pela API)

Os clusters ONTAP são atualizados pela API REST, com a mesma credencial API da descoberta, e não
por SSH. O pedido, a aprovação, a janela de manutenção e o registo funcionam como nos switches.

1. Em **Firmware → Images**, registe o pacote com:
   - fabricante `NetApp` e plataforma **NetApp ONTAP (REST API)**;
   - a versão como o ONTAP a mostra (`9.15.1`, `9.14.1P6`);
   - o nome do pacote (`9151_q_image.tgz`);
   - o URL http(s) de onde o cluster o descarrega. O URL fica vazio se o pacote já estiver no
     cluster.

   O MD5 não se usa: o ONTAP verifica a assinatura do pacote.
2. Com uma baseline `NetApp`, os clusters aparecem na conformidade e o botão **Upgrade** abre o
   pedido já com o pacote certo.
3. O job executa estes passos:

| Passo | Pedido à API | O que verifica ou faz |
|---|---|---|
| pré-verificações | `GET /api/cluster/software`, `/cluster/nodes`, `/cluster/software/packages` | versão atual, nenhum update já em curso, todos os nós `up`, se o pacote já está no cluster |
| download | `POST /api/cluster/software/download` | o cluster descarrega o pacote do URL |
| verificações do ONTAP | `PATCH /api/cluster/software?validate_only=true` | as verificações do próprio ONTAP |
| update | `PATCH /api/cluster/software {version}` | update automático sem paragem, nó a nó (takeover/giveback), acompanhado até terminar |
| pós-verificação | `GET /api/cluster/software` | todos os nós com a versão nova |

O que acontece em cada caso:
- **Erros e avisos das verificações do ONTAP:** um erro para o job antes do update. Os avisos ficam
  no registo e o update avança. O aviso mais comum pede verificações manuais.
- **Dry run:** só lê do cluster. Se o pacote já estiver lá, também corre as verificações do ONTAP,
  que não mudam nada.
- **Sem "Start the update":** o job descarrega o pacote e corre as verificações. O update fica pronto
  para outra janela.
- **Pausa por erro:** se o ONTAP pausar o update (`paused_on_error`), o job falha com a mensagem do
  array. Um job novo recusa arrancar enquanto houver um update pausado. Retome-o ou cancele-o no
  ONTAP.
- **Parar o job durante o update:** o update fica **pausado** no array (`action=pause`).
- **Fim do job:** uma descoberta regista a versão nova e o histórico de firmware. Também corre depois
  de um update que parou a meio.
- **Jobs no mesmo array:** um array com um upgrade ativo não aceita jobs de storage, e vice-versa.

O simulador ONTAP também imita o update. Descarrega `9151_q_image.tgz` (9.15.1), `9141P6_q_image.tgz`
(9.14.1P6) e `9131P8_q_image.tgz` (9.13.1P8, recusado por ser anterior), de qualquer URL. Cada nó demora
`--seconds-per-node` segundos (5 por omissão). Com `--scenario degraded`, o simulador arranca com problemas
para as verificações de prontidão: caminhos SAN só por um nó, LIF fora de casa, sessão SMB sem CA e disco avariado.

### Verificações de prontidão do storage antes do upgrade

São verificações só de leitura, pela API REST, para saber se um cluster ONTAP está em condições de
ser atualizado. Correm de três formas:

- **No job de upgrade.** Correm nas pré-verificações, também em dry run. Qualquer erro para o job
  antes de mudar alguma coisa. Depois do update correm de novo, até 5 vezes com intervalo
  `UPGRADE_POLL_INTERVAL_SECONDS`, para confirmar o giveback, as LIFs em casa e os caminhos
  repostos. Se houver erro nessa altura, o job fica `failed` mas com a versão nova registada.
- **Na página do array.** No bloco Storage, o botão **Check upgrade readiness** está disponível
  para todos os papéis menos `viewer` e `auditor`.
  - Na API: `POST /api/v1/storage/systems/{id}/readiness`.
- **Agendadas.** O worker (`beat`) verifica de hora a hora quais os arrays com credencial de API
  cuja última verificação tem mais de `STORAGE_READINESS_INTERVAL_HOURS` (24) horas, e corre-as um
  a um. Ficam de fora os arrays em manutenção e os que estão num job a correr. Com `0` não há
  verificações agendadas.

Os resultados ficam guardados (os últimos `STORAGE_READINESS_KEEP`, 30 por omissão, por array),
tanto os manuais como os agendados, incluindo os que não conseguiram ler o array:
- a página Storage mostra em cada array o último resultado (**Ready**, **Not ready · N errors**,
  **Check failed** ou **Not checked**), e o bloco do array mostra o detalhe;
- `GET /api/v1/storage/systems/{id}/readiness` devolve o último resultado (404 se nunca foi
  verificado) e `GET /api/v1/storage/systems/{id}/readiness/history` o histórico, do mais recente
  para o mais antigo, sem o detalhe das verificações;
- um resultado com erros abre um alerta **Upgrade readiness** (ver [Alertas](#alertas-e-notificações)).

Variáveis (`.env`): `STORAGE_READINESS_INTERVAL_HOURS` (24) e `STORAGE_READINESS_KEEP` (30).
- **Como script, sem a aplicação.** Útil antes de registar o array:

  ```bash
  docker compose exec backend python -m app.storage.readiness 10.0.0.10 --user admin --insecure
  ```

  - A palavra-passe vem de `ONTAP_PASSWORD` ou é pedida no terminal.
  - Use `--insecure` só se o certificado do cluster não for de confiança.
  - Código de saída: `0` sem erros, `1` com erros, `2` se o array não respondeu ou recusou o login.

| Área | O que verifica | Erro | Aviso |
|---|---|---|---|
| Cluster | nós `up` e membros, mesma versão, nenhum update em curso | nó em baixo, update em curso | versões diferentes, cluster de um nó |
| HA | storage failover, parceiro, estado do takeover e do giveback, interconnect, service processor | failover desligado, takeover feito ou impossível, giveback pendente ou falhado, interconnect em baixo | SP offline |
| Agregados | online e no nó de origem (`home_node`) | offline, agregado no parceiro (giveback incompleto) | — |
| Volumes e LUNs | estado | volume em erro | volume offline, LUN não online |
| Discos | avarias e reconstruções | reconstrução ou cópia RAID em curso | disco avariado |
| Rede | LIFs `up` e na porta de origem; LIFs NAS com failover e porta `up` no parceiro no mesmo broadcast domain; portas | LIF em baixo, LIF NAS sem porta no parceiro, porta de cluster em baixo | LIF fora de casa, LIF NAS sem failover, porta de dados em baixo |
| Fabrics SAN | só se houver switches FC descobertos: iniciadores dos igroups FC com LUNs e portas FC de cada nó em dois fabrics | — | igroup ou nó só num fabric |
| Caminhos SAN | cada iniciador de um igroup com LUNs mapeados tem sessões iSCSI ou logins FC pelos **dois nós** do par HA dono dos LUNs | caminhos só por um nó (o host perde os LUNs no takeover) | iniciador sem sessões, só um caminho por nó |
| SMB | sessões sem continuous availability | — | há sessões que caem por momentos em cada takeover |
| SnapMirror | relações saudáveis e sem transferências | — | relação não saudável, transferência em curso |
| Eventos | EMS `emergency` e `alert` das últimas 24 h | — | há eventos |
| AutoSupport | ligado | — | desligado |

Notas:
- O array vê as sessões de cada host, não o multipathing do host. Em cada host confirme que todos
  os caminhos estão ativos e as definições das NetApp Host Utilities:
  - Linux: `multipath -ll`;
  - Windows: `mpclaim -s -d`;
  - ESXi: `esxcli storage nmp device list`.
- Com SnapMirror, atualize primeiro os clusters de destino e confirme a compatibilidade de versões.
- As verificações do próprio ONTAP (`validate_only`) correm à parte no job, quando o pacote já está
  no cluster.
- Se a API não deixar ler uma área, essa área aparece como "could not be checked". É um erro nas
  áreas Cluster, HA, Agregados, Rede e Caminhos SAN, e um aviso nas restantes.

### Upgrade de HPE Alletra 5000/6000 e Nimble (pela API)

Os grupos NimbleOS (HPE Alletra 5000 e 6000, HPE Nimble) são atualizados pela API REST, com a
credencial API da descoberta. Esta credencial precisa do papel `poweruser` ou `administrator`. O
pedido, a aprovação, a janela de manutenção e o registo funcionam como no ONTAP.

1. Em **Firmware → Images**, registe a versão com:
   - fabricante `HPE` e plataforma **HPE Alletra 5000/6000, Nimble (REST API)**;
   - a versão como o NimbleOS a mostra (`6.1.2.300`). A versão completa
     (`6.1.2.300-1045123-opt`) também serve;
   - um nome qualquer como nome do ficheiro (`NOS-6.1.2.300`).

   O URL e o MD5 não se usam: o array descarrega o pacote da HPE (InfoSight) e verifica-o.
   Por isso, a versão tem de estar entre as que a HPE oferece ao grupo (*Software Versions*).
2. O job executa estes passos:

| Passo | Pedido à API | O que verifica ou faz |
|---|---|---|
| pré-verificações | `GET /v1/groups`, `/v1/software_versions` | versão atual, nenhum update nem download em curso, a versão oferecida ao grupo e não bloqueada (`blacklist_reason`), as verificações de prontidão |
| download | `POST /v1/groups/{id}/actions/software_download {version}` | o array descarrega o pacote, acompanhado até `downloaded` |
| verificações do NimbleOS | `POST .../actions/software_update_precheck` | as verificações do próprio NimbleOS |
| update | `POST .../actions/software_update_start` | update sem paragem, uma controladora de cada vez (failover), acompanhado até o grupo correr a versão nova |
| pós-verificação | `GET /v1/groups`, `/v1/arrays` | todos os arrays com a versão nova, e as verificações de prontidão de novo |

O que acontece em cada caso:
- **Dry run:** só lê do array. Se o pacote já estiver descarregado, também corre as verificações
  do NimbleOS, que não mudam nada.
- **Sem "Start the update":** o job descarrega o pacote e corre as verificações.
- **Durante o failover** o endereço de gestão muda de controladora e a API deixa de responder
  por momentos. O job tenta de novo, com uma sessão nova, até `ONTAP_UPDATE_TIMEOUT_SECONDS`.
- **Update falhado ou parado:** o job falha com o estado e o código de erro do array. Retome o
  update no array (`software_update_resume`) ou contacte o suporte HPE.
- **Parar o job:** durante o download, o download é cancelado no array. Durante o update, o DCM
  deixa de o acompanhar, mas o update continua: o NimbleOS não o deixa pausar.
- **Fim do job:** uma descoberta regista a versão nova e o histórico de firmware.

**Alletra MP / 9000, Primera e 3PAR.** A WSAPI não tem nenhuma chamada para atualizar o OS. Estes
arrays atualizam-se pelo Service Processor / SSMC (3PAR, Primera, Alletra 9000) ou pelo DSCC
(Alletra MP). O DCM recusa imagens para `hpe_alletra` e explica porquê. As verificações de
prontidão estão disponíveis: corra-as antes e depois do update.

### Verificações de prontidão dos arrays HPE

São as mesmas três formas de correr que no ONTAP: no job de upgrade (só Nimble), no botão
**Check upgrade readiness** da página do array, e como script:

```bash
docker compose exec backend python -m app.storage.hpe_readiness nimble 10.0.0.20 --user admin --insecure
docker compose exec backend python -m app.storage.hpe_readiness wsapi 10.0.0.30 --user 3paradm --insecure
```

A palavra-passe vem de `HPE_PASSWORD` ou é pedida no terminal. Os códigos de saída são os do ONTAP.

| Área | Nimble / Alletra 5000/6000 | Erro | Aviso |
|---|---|---|---|
| Group | arrays alcançáveis, mesma versão, nenhum update nem download em curso | array inalcançável, update em curso ou parado a meio | download em curso, versões diferentes |
| Controllers / Shelves | uma controladora `active` e uma `standby` por array; fontes, ventoinhas e temperatura | outro estado, componente `failed` | componente `degraded` |
| Pools | ocupação | — | acima de 90 % |
| Volumes | online, com hosts ligados | — | volume offline com acessos, volume sem nenhuma ligação |
| Network | portas de dados iSCSI das duas controladoras (a standby recebe os IPs no failover) e portas FC | porta de dados em baixo, controladora sem portas FC online | porta FC offline |
| SAN paths | cada iniciador FC de um initiator group com volumes tem login pelas **duas controladoras** | login só por uma controladora | iniciador sem login |
| SAN fabrics | como no ONTAP, se houver switches FC descobertos | — | porta ou host só num fabric |
| Alarms | alarmes abertos | `critical` | `warning` |

| Área | Alletra MP / 9000 / Primera / 3PAR | Erro | Aviso |
|---|---|---|---|
| System | todos os nós online | nó offline | — |
| Host ports | portas host FC e iSCSI configuradas `ready`, e a porta parceira (mesmo slot:porta no outro nó do par) pronta para a assumir (persistent ports) enquanto o nó reinicia | porta em baixo, porta sem parceira pronta | — |
| CPGs | estado | `failed` | `degraded` |
| Volumes | estado dos volumes de utilizador | `failed` | `degraded` ou desconhecido |
| SAN paths | cada host com VLUNs tem caminhos por **dois nós** | — | caminhos só por um nó (depende das persistent ports), host sem caminhos |
| SAN fabrics | como no ONTAP, se houver switches FC descobertos | — | porta ou host só num fabric |

Como no ONTAP, o array vê as sessões e não o multipathing de cada host. Confirme nos hosts que
todos os caminhos estão ativos (no Windows, também no Nimble Connection Manager). As áreas
essenciais que não se consigam ler contam como erro: Group, Controllers, Network e SAN paths no
Nimble; System, Host ports e SAN paths na WSAPI. As outras contam como aviso. Por exemplo, um
papel sem acesso aos alarmes dá um aviso.

## Storage (NetApp ONTAP)

A página **Storage** mostra a capacidade dos arrays e permite pedir alterações de volumes, que
correm como jobs com a mesma aprovação a quatro olhos dos upgrades.

**1. Ligar o array.**
- Em **Credentials**, crie uma credencial do tipo **API** com um utilizador da API REST do ONTAP
  (ONTAP 9.6 ou mais recente). A password é guardada cifrada.
- Crie o equipamento (tipo `storage`) com o IP de gestão do cluster e escolha essa credencial em
  **API credential**. A porta por omissão é 443.
- **Verify TLS certificate** está ligado por omissão. Desligue-o só se o array usar um certificado
  autoassinado e confiar na rede de gestão.
- **Discover now** lê pela API o cluster (nome, versão, nós, modelo e número de série), os
  agregados, as SVMs e os protocolos ativos, os volumes e os LUNs com os seus igroups.

**2. Ver.** A página Storage mostra:
- a capacidade física, livre e provisionada de todos os arrays;
- os agregados, com uma barra de ocupação e uma linha no limite de provisionamento;
- as SVMs, os volumes (com export NFS ou número de LUNs) e os LUNs.

A página de cada equipamento também tem uma secção Storage com os agregados.

**3. Pedir uma alteração.** Quem pode pedir: admin, operator, engineers e automation.

| Operação | O que faz no array |
|---|---|
| **Provision volume**, NFS | cria a export policy `<volume>_export` com os clientes indicados e o volume montado em `/<volume>` |
| **Provision volume**, iSCSI | cria o volume, um LUN `/vol/<volume>/lun0` (por omissão 90% do volume), o igroup `<volume>_ig` com os IQN indicados e o mapeamento |
| **Provision volume**, nenhum | só o volume |
| **Resize** | muda o tamanho, para cima ou para baixo, mas nunca abaixo do espaço usado |
| **Delete** | desmapeia e apaga os LUNs, desmonta, põe offline e apaga o volume; depois remove o igroup e a export policy `<volume>_ig` / `<volume>_export` se mais nada os usar |

**4. Verificações.**
- No pedido, contra o último inventário:
  - nome válido e ainda não usado;
  - SVM a correr e com o protocolo ativo;
  - agregado com espaço livre;
  - nunca o volume raiz de uma SVM;
  - um só job ativo por volume.
- No worker, de novo contra o array, antes de mudar alguma coisa. Por exemplo, recusa um agregado
  que ficaria acima de `STORAGE_MAX_POOL_USAGE_PERCENT` (90% por omissão).
- Um **dry run** corre só estas verificações e não precisa de aprovação.
- Um pedido para apagar exige escrever o nome do volume.

**5. Execução.**
- O registo do job mostra cada pedido à API que altera o array (método, caminho e corpo).
- As operações assíncronas do ONTAP são acompanhadas até terminarem.
- No fim, uma descoberta atualiza o inventário. Também corre se uma falha deixou parte da alteração
  feita.
- Parar um job antes da alteração não muda nada no array.

Para experimentar sem array, o simulador ONTAP imita a API REST por HTTPS, com um certificado
autoassinado:

```bash
cd backend && python -m tests.ontapsim --port 8443
# cluster ontap-lab (2 nós AFF-A250, ONTAP 9.14.1), agregados aggr1_n1 e aggr1_n2,
# SVMs svm_nfs, svm_san e svm_old (parada); utilizador admin, password netapp123!
```

Crie o equipamento com IP `127.0.0.1` (ou o IP da máquina, se a aplicação correr em Docker), porta
API `8443` e **Verify TLS certificate** desligado.

## Storage HPE (Alletra, Nimble, Primera, 3PAR)

O inventário dos arrays HPE é lido pela API de cada família, e os volumes podem ser criados,
aumentados e apagados por jobs, como no ONTAP. O Nimble também é atualizado por jobs, e todos têm
verificações de prontidão (ver *Upgrade de HPE Alletra 5000/6000 e Nimble*).

| API platform | Modelos | API | Porta |
|---|---|---|---|
| `hpe_nimble` | HPE Alletra 5000 e 6000; HPE Nimble Storage AF, HF, CS e SF | REST do NimbleOS (5.0 ou mais recente) | 5392 |
| `hpe_alletra` | HPE Alletra Storage MP B10000; HPE Alletra 9000; HPE Primera; HPE 3PAR StoreServ 7000, 8000, 9000, 10000 e 20000 | WSAPI | 443 (3PAR: 8080) |

**Ligar o array.**
- Crie uma credencial **API** com um utilizador local do array:
  - para o inventário basta só leitura: `guest` no NimbleOS, `browse` na WSAPI;
  - para provisionar é preciso `poweruser` no NimbleOS, `edit` na WSAPI.
- No 3PAR, a WSAPI tem de ter sido ligada uma vez (`startwsapi`). Use a porta 8080 ou a que
  `showwsapi` indicar.
- Crie o equipamento (tipo `storage`) com o IP de gestão e escolha a **API platform**. A porta por
  omissão muda com a plataforma.
- A sessão é aberta no início de cada descoberta e fechada no fim.

**O que é lido.**

| | Nimble / Alletra 5000/6000 | Alletra MP / 9000 / Primera / 3PAR |
|---|---|---|
| Equipamento | grupo, array líder (modelo, número de série), versão do NimbleOS | sistema, modelo, número de série, versão do OS |
| Hardware | arrays, controladoras A/B, prateleiras de expansão | chassis e nós |
| Saúde | fontes, ventoinhas e temperatura das controladoras e das prateleiras | nós online / offline |
| Pools | pools (capacidade, uso, livre) | CPGs (uso; livre = capacidade livre do sistema, partilhada) |
| Volumes / LUNs | volumes, com initiator groups (ACR) | volumes de utilizador (sem snapshots nem os volumes internos), com os hosts das VLUNs |
| Portas de destino | IP de descoberta iSCSI, IPs de dados das controladoras, portas FC (WWPN) | portas host FC/FCoE (WWPN) e iSCSI (IP), por `nó:slot:porta` |

Na página Storage, os nomes seguem o array: *Pools* e *Group* no Nimble; *CPGs* e *System* nos
outros. Na tabela de LUNs aparece o identificador SCSI que os hosts veem.

**Ligações.**
- Os datastores dos hipervisores são ligados aos volumes pelo identificador SCSI:
  - `eui.<número de série>` no Nimble;
  - `naa.<WWN>` na WSAPI.
  - O Hyper-V dá o mesmo identificador sem prefixo, e também é reconhecido.
- No diagrama do datacenter, as portas FC do array são reconhecidas pelo WWPN nos logins de
  destino dos switches SAN (por exemplo `ctrl A fc1` ou `node 0 0:2:1`).

**Provisionamento.** Usa a página Storage e a mesma aprovação a quatro olhos do ONTAP. A
credencial precisa de um papel com escrita: `poweruser` no NimbleOS, `edit` na WSAPI.

| Operação | Nimble / Alletra 5000/6000 | Alletra MP / 9000 / Primera / 3PAR |
|---|---|---|
| **Provision volume**, iSCSI ou FC | volume thin no pool. Cria o initiator group `<volume>-ig` com os IQN/WWPN e dá-lhe acesso (ACR) | volume thin (TPVV) no CPG. Exporta (VLUN) para os hosts que o array já conhece pelos IQN/WWPN; os outros iniciadores vão para um host novo `dcm-<volume>` |
| **Provision volume**, nenhum | só o volume | só o volume |
| **Resize** | só aumentar | só aumentar (a WSAPI não reduz volumes) |
| **Delete** | tira os acessos, põe offline, apaga; remove `<volume>-ig` se nada mais o usar | desexporta, apaga; remove `dcm-<volume>` se nada mais lhe estiver exportado |

Verificações:
- **Nomes dos volumes:**
  - Nimble: letras, algarismos, `-`, `.` e `:`;
  - WSAPI: letras, algarismos, `.`, `-` e `_`, até 31 caracteres.
- **Protocolo:** tem de estar ativo no array. NFS não é oferecido.
- **Limite de ocupação:** os volumes são thin, por isso o limite (`STORAGE_MAX_POOL_USAGE_PERCENT`)
  aplica-se à ocupação atual do pool. Na WSAPI aplica-se à do sistema, porque os CPGs partilham o
  espaço livre: o espaço usado pelos CPGs a dividir por esse espaço mais o livre. É o mesmo número
  que a página Storage e o formulário mostram.
- **Snapshots:** um volume com snapshots não é apagado. É preciso apagá-las no array primeiro.
- **Objetos do array:** os initiator groups e hosts que o DCM não criou nunca são apagados.

Para experimentar sem array:

```bash
cd backend && python -m tests.hpesim nimble --port 5392
# grupo nimble-grp01 (Alletra 6030), pool default, 4 volumes, iSCSI e FC; aceita
# criar, aumentar e apagar volumes, initiator groups e ACRs; oferece o NimbleOS
# 6.1.2.300 (e 6.2.0.0, bloqueado) e simula o download e o update
cd backend && python -m tests.hpesim wsapi --port 8443
# alletra-mp01 (Alletra Storage MP B10240), CPGs SSD_r6 e SSD_r1, 3 volumes, hosts esx01,
# esx02 e sql-host; aceita criar, aumentar e apagar volumes, hosts e VLUNs
# utilizador dcm-monitor, password hpe-array-pass-7781, certificado autoassinado
```

## Inventário de computação (VMware vCenter, Microsoft Hyper-V, HPE Morpheus VM Essentials, HPE SimpliVity)

A página **Compute** mostra o que os gestores de virtualização reportam e como os hosts estão
ligados ao resto do datacenter. É só de leitura: a DCM nunca altera nada no vCenter, nos
hosts Hyper-V nem no Morpheus.

**1. Ligar o vCenter** (ou um ESXi isolado).
- Em **Credentials**, crie uma credencial do tipo **API** com um utilizador do vSphere. Chega um
  utilizador com o papel *Read-only* propagado a partir da raiz do inventário. A password é guardada
  cifrada (ou no Vault).
- Crie o equipamento do tipo `hypervisor` com o IP ou nome do vCenter, escolha a credencial em
  **API credential** e a plataforma **VMware vCenter / ESXi** (`vmware_vcenter`). A porta é a 443.
- **Verify TLS certificate** está ligado por omissão. O vCenter usa muitas vezes o certificado da
  própria VMCA: instale essa CA no servidor da DCM ou desligue a verificação só numa rede de gestão
  de confiança.
- **Discover now** lê pela API do vSphere (pyVmomi, uma leitura paginada por tipo de objeto e por
  datacenter, por isso aguenta vCenters grandes):

| O quê | Dados |
|---|---|
| Clusters | hosts, CPU e memória totais, HA e DRS |
| Hosts ESXi | fabricante, modelo, número de série, CPU, memória, versão do ESXi, estado (ligado, manutenção, desligado do vCenter), IP de gestão, NICs físicas (MAC, velocidade, link, vSwitch/DVS e o vizinho CDP/LLDP), HBAs (FC com WWPN/WWNN, iSCSI com IQN, locais) |
| VMs | estado, host, cluster, pasta, sistema operativo, nome e IPs do guest (com VMware Tools), vCPU, memória, discos (tamanho, datastore, thin/thick), placas de rede (MAC, port group), espaço usado e provisionado, templates à parte |
| Datastores | tipo (VMFS, NFS, vSAN, local), capacidade e ocupação, export NFS, LUNs (naa.…) do VMFS, hosts que o montam |
| Redes | port groups standard e distribuídos, switch, VLAN (ou trunk) |

**2. Ligações.** O separador **Connections** cruza o inventário do vCenter com o que já foi
descoberto noutros equipamentos:

| Ligação | Como é encontrada |
|---|---|
| NIC do host → porta do switch | CDP/LLDP visto pelo ESXi; e/ou a tabela de vizinhos LLDP/CDP do switch (pelo nome do host e vmnic, ou pelo MAC). ✓✓ quando os dois lados concordam |
| HBA FC → porta do switch SAN | o WWPN da HBA no name server (FLOGI) dos switches Brocade/MDS |
| Datastore NFS → volume | o caminho da export igual ao junction path de um volume ONTAP |
| Datastore VMFS → LUN | o id do disco `naa.600a0980…` é o número de série do LUN ONTAP |
| Host → servidor físico | o número de série do host igual ao de um equipamento do tipo `server` |

Cada linha mostra *matched*, *unmatched* (o outro lado ainda não foi descoberto), *down* (NIC
sem link, HBA offline) ou *ambiguous* (o mesmo caminho NFS em vários volumes). Para o ESXi ver os
vizinhos, o CDP ou LLDP tem de estar ativo nos vSwitches/DVS (por omissão o vSwitch standard só
escuta CDP).

Para experimentar sem vCenter, use o vcsim, o simulador oficial do govmomi (um binário Go:
`vcsim_Linux_x86_64.tar.gz` em github.com/vmware/govmomi/releases, versão v0.56.2 na CI):

```bash
cd backend && python -m tests.vcsim --port 8989
# datacenter DC0, cluster DC0_C0 (2 hosts), host isolado DC0_H0, 4 VMs, DVS0
# utilizador svc-dcm-reader, password vcsim-pass-7731, certificado autoassinado
```

Os testes do backend que usam o vcsim procuram-no em `$VCSIM`, no `PATH` ou em
`/var/tmp/vcsim/vcsim` e são ignorados se não existir (na CI é obrigatório).

### Microsoft Hyper-V

A DCM fala com os hosts Hyper-V (Windows Server 2016 ou mais recente) por **WinRM**, o
PowerShell remoting, e corre neles um único script de leitura
(`backend/app/compute/scripts/hyperv_inventory.ps1`) que devolve tudo em JSON. Não instala nada
nos hosts.

**1. Preparar os hosts.**
- WinRM por HTTPS na porta **5986** (recomendado): `winrm quickconfig -transport:https` com um
  certificado do servidor, ou por GPO. A porta 5985 (HTTP) também funciona; a autenticação NTLM
  cifra as mensagens mesmo assim.
- Uma conta de domínio (ou local) para a DCM. Tem de pertencer, em cada host, aos grupos
  **Hyper-V Administrators** e **Remote Management Users**. Num cluster também precisa de ler
  o cluster (`Grant-ClusterAccess -User LAB\svc-dcm -ReadOnly`).
- Por omissão a autenticação é **NTLM**. Outras opções em `WINRM_AUTH`: `basic` (contas locais,
  só sobre HTTPS), `kerberos` (precisa de krb5 configurado no servidor da DCM), `credssp`.

**2. Ligar o host ou o cluster.**
- Em **Credentials**, crie uma credencial do tipo **API** com o utilizador no formato
  `DOMINIO\utilizador` (ou `utilizador@dominio`).
- Crie o equipamento do tipo `hypervisor` com o IP ou nome de um host, a credencial em
  **API credential** e a plataforma **Microsoft Hyper-V (WinRM)** (`microsoft_hyperv`). A porta
  passa para 5986.
- Se o host for nó de um failover cluster, a DCM lê o cluster inteiro: pede a lista de nós e
  liga-se diretamente a cada um (pelo IP na rede de cluster *ClusterAndClient*, senão pelo nome).
  Assim evita a delegação de credenciais (o "double hop"). Um nó que não responde aparece como
  *unreachable*; um nó parado aparece como *down*.
- **Verify TLS certificate**: os certificados do WinRM vêm normalmente da CA interna. Instale essa
  CA no servidor da DCM (`update-ca-certificates`) ou desligue a verificação.

| O quê | Dados |
|---|---|
| Cluster | nome, domínio, nós, CPU e memória totais |
| Hosts | fabricante, modelo, número de série, UUID, CPU (sockets, cores, threads), memória, versão do Windows, NICs físicas (MAC, velocidade, link e o vSwitch que servem, também através de equipas LBFO ou SET), com as VLANs e funções do que sai por cada uma (VMs, gestão, live migration, cluster, SMB, iSCSI); adaptadores do próprio host (vNICs `-ManagementOS` com VLAN e IP, e NICs com IP próprio e VLAN definida no driver); HBAs (FC com WWPN/WWNN, iSCSI com IQN, alvos e NICs usadas pelas sessões iSCSI) |
| VMs | estado, host, se é *clustered*, geração e versão, vCPU, memória (atribuída ou de arranque), SO e FQDN do guest (pelos integration services), IPs, placas de rede (MAC, vSwitch, VLAN de acesso ou trunk), discos (VHDX dinâmico/fixo/diferencial, tamanho, espaço usado, onde está, discos pass-through) |
| Datastores | Cluster Shared Volumes (CSV), volumes locais e de SAN de cada host, shares SMB onde há VMs; o id `naa.…` do LUN por baixo de cada CSV ou volume de SAN |
| Redes | vSwitches (external, internal, private) e uma rede por vSwitch e VLAN que as VMs usam |

As ligações (separador **Connections**) funcionam como no vCenter: HBA FC → switch SAN pelo WWPN,
CSV → LUN ONTAP pelo `naa.600a0980…`, host → servidor físico pelo número de série. O Windows não
envia nem guarda LLDP/CDP por omissão, por isso a NIC → porta do switch só aparece pelo lado do
switch, quando a placa de rede envia LLDP (muitas placas fazem-no no firmware) e o MAC aparece na
tabela de vizinhos, ou pela tabela de MACs dos switches (ver
[Portas dos switches](#portas-dos-switches-vlans-e-tabela-de-macs)).

**VLANs e iSCSI.** A verificação de VLANs host ↔ switch e as ligações iSCSI ao storage usam estes
dados.
- O script lê também:
  - `Get-VMNetworkAdapter -ManagementOS` e `Get-VMNetworkAdapterVlan`: os vNICs do host;
  - `Get-NetIPAddress`;
  - `Get-NetAdapterAdvancedProperty -RegistryKeyword VlanID`: a VLAN no driver de uma NIC usada
    sozinha;
  - `Get-IscsiConnection`: o endereço local e o alvo de cada sessão iSCSI.
- A função de cada vNIC vem do nome (`Management`, `LiveMigration`, `Cluster`, `SMB`, `iSCSI`…). Um
  adaptador por onde passa uma sessão iSCSI fica sempre com a função `iscsi`.

Para experimentar sem Hyper-V, há um simulador WinRM (HTTPS e NTLM) que corre o script verdadeiro
no PowerShell 7 (`pwsh`) com cmdlets de Hyper-V simulados:

```bash
cd backend && python -m tests.winrmsim --port 5986
# 127.0.0.1 e 127.0.0.2: nós do cluster HVCLU01; 127.0.0.3: host isolado HV10;
# 127.0.0.4: Windows sem Hyper-V. Utilizador LAB\svc-dcm-hv, password winrm-pass-5512
```

Os testes que o usam são ignorados sem `pwsh` (na CI é obrigatório).

### HPE Morpheus VM Essentials

A DCM lê o gestor do HPE Morpheus VM Essentials (a mesma API REST do HPE Morpheus Enterprise)
por HTTPS, só com pedidos GET depois do login.

**1. Ligar o gestor.**
- No Morpheus, crie um utilizador para a DCM com um papel que só dê leitura à infraestrutura
  (clusters, hosts, VMs e redes).
- Em **Credentials**, crie uma credencial do tipo **API** com esse utilizador e a password. A DCM
  pede um token OAuth (`/oauth/token`, cliente `morph-api`) a cada descoberta e não o guarda.
- Crie o equipamento do tipo `hypervisor` com o IP ou nome do gestor, a credencial em
  **API credential** e a plataforma **HPE Morpheus VM Essentials** (`hpe_morpheus`). A porta é a
  443.
- **Verify TLS certificate**: o gestor traz normalmente um certificado autoassinado. Instale um
  certificado de uma CA em que a DCM confie ou desligue a verificação.

| O quê | Dados |
|---|---|
| Clusters | clusters HVM (`mvm-cluster`) e KVM, os hosts e a memória total; clusters de Kubernetes ou Docker no mesmo gestor ficam de fora |
| Hosts | nome, cloud, cluster, CPU (sockets e cores), memória, sistema operativo, estado, IP de gestão, NICs físicas com MAC, bond, VLANs e funções do que sai por cada uma; endereços do próprio host (por exemplo `bond0.10` de gestão ou uma NIC de iSCSI) |
| VMs | estado, host, cluster, sistema operativo, hostname, IPs, vCPU, memória, discos (tamanho e datastore), placas de rede (MAC e rede), agente do Morpheus |
| Datastores | dos clusters: tipo (GFS2, NFS…), capacidade e espaço livre, hosts |
| Redes | nome, tipo e VLAN |

A API do Morpheus não dá números de série nem HBAs. Por isso:
- as ligações vêm do lado dos switches: o MAC das interfaces dos hosts na tabela de vizinhos
  LLDP/CDP ou na tabela de MACs;
- o host só é ligado a um servidor físico se tiver o mesmo nome.

**VLANs de cada NIC.** As interfaces de um host incluem as NICs físicas e o que o Linux constrói
por cima delas: bonds, bridges e sub-interfaces de VLAN como `bond0.10`.
- **Membros de um bond:** a API não os indica. São as NICs com o MAC do bond (o Linux dá o MAC do
  bond a todos os membros) ou, se não houver, as NICs sem endereço próprio.
- **VLANs que saem por cada NIC:**
  - as das redes das VMs do host, pela `bridgeInterface` da rede; se a rede não a indicar, pelo
    único bond do host;
  - as dos endereços do próprio host (pelo nome `X.N` ou pela VLAN da rede).
- **Funções:** vêm do nome da rede ou da interface (gestão, iSCSI, storage…). O endereço de gestão
  do host é sempre `management`.
- **iSCSI:** a API não dá as sessões iSCSI. A NIC de iSCSI aparece pela função, mas não há ligação
  aos alvos.

Para experimentar sem Morpheus, há um simulador da API (as respostas seguem o SDK Go e a CLI
oficiais da Morpheus, com listas paginadas):

```bash
cd backend && python -m tests.morpheussim --port 9443
# cluster hvm-prod (hvm01, hvm02), host KVM isolado, 5 VMs, datastores GFS2 e NFS
# utilizador dcm-reader, password morpheus-pass-4417, certificado autoassinado
```

### HPE SimpliVity (hiperconvergência)

Nos clusters HPE SimpliVity, tanto com o HPE VM Essentials (Morpheus) como com o vSphere ou o
Hyper-V, a DCM lê a federação inteira pela API REST de um OmniStack Virtual Controller (OVC). Basta
um OVC qualquer: ele responde pela federação toda. Só usa pedidos GET depois do login.

**1. Ligar a federação.**
- Crie uma credencial do tipo **API** com um utilizador que o OVC aceite. No vSphere é um
  utilizador do vCenter; no HPE VM Essentials e no Hyper-V é o administrador do OVC. A DCM pede um
  token OAuth (`/api/oauth/token`) a cada descoberta e não o guarda.
- Crie o equipamento do tipo `hypervisor` com o IP de gestão de um OVC, a credencial em
  **API credential** e a plataforma **HPE SimpliVity (OVC)** (`hpe_simplivity`). A porta é a 443.
- A versão do equipamento é a versão OmniStack mais baixa dos nós. Assim, as baselines de firmware
  (**Firmware**) também se aplicam à federação.

**2. O que se vê.** Na página **Compute**, separador **HCI (SimpliVity)**:

| O quê | Dados |
|---|---|
| Clusters OmniStack | versão, nós, Arbiter (endereço, configurado, ligado), capacidade física usada, eficiência, deduplicação e compressão, hipervisor |
| Nós | versão OmniStack, estado do upgrade, nível de funcionalidades, OVC (nome e estado), IPs de gestão, storage e federação, modelo e número de série, estado do hardware, da controladora RAID e da bateria, discos (estado, saúde, vida restante) |
| Datastores | cluster, tamanho, política de backup, réplica única ou HA |

Cada nó é associado ao host do gestor de virtualização (Morpheus, vCenter, Hyper-V) com o mesmo
nome, nome curto ou IP de gestão.

**3. As verificações.** Correm a cada pedido sobre o último inventário e geram alertas da
categoria **HCI (SimpliVity)**: erro → critical, aviso → warning. O alerta resolve-se sozinho
quando a descoberta seguinte já não mostra o problema.

| Área | Erro | Aviso |
|---|---|---|
| Versões | upgrade falhado (nó ou cluster) | versões diferentes entre clusters ou entre um nó e o seu cluster; upgrade a decorrer; upgrade por confirmar (*commit*): rollback ainda possível ou nível de funcionalidades abaixo do potencial |
| Arbiter | cluster de 2 nós (ou que o exija) sem Arbiter; Arbiter desligado | — |
| Controladores virtuais | OVC que não está `ALIVE` (FAULTY, SUSPECTED…) | OVC `MANAGED` ou `REMOVED` |
| Federação | — | cluster de um só nó; datastore com uma só réplica |
| Storage | capacidade física usada ≥ `ALERT_POOL_CRITICAL_PERCENT` (97 %); disco avariado | ≥ `STORAGE_MAX_POOL_USAGE_PERCENT` (90 %); disco degradado; SSD com ≤ 10 % de vida |
| Hardware | nó, controladora RAID ou bateria em falha | estado diferente de bom; hardware que não se conseguiu ler |

Para experimentar sem SimpliVity, há um simulador da API (os campos seguem os SDKs da HPE):

```bash
cd backend && python -m tests.simplivitysim --port 9444
# SVT-Lisboa (hvm01, hvm02, os hosts do simulador do Morpheus): tudo bem
# SVT-Porto: upgrade a meio, OVC FAULTY, Arbiter desligado, 92 % usado, disco avariado
# utilizador svc-dcm-svt, password svt-pass-7731, certificado autoassinado
```

## Estrutura

```
backend/    FastAPI, SQLAlchemy 2 (async), Alembic, structlog, Celery, pysnmp, testes pytest
  app/plugins/     sistema de plugins e plugins por fabricante
  app/discovery/   cliente SNMP e serviço de descoberta
  app/jobs/        jobs, aprovações e upgrades de firmware por SSH
  app/storage/     cliente REST do ONTAP, inventário de storage e jobs de provisionamento
  app/compute/     gestores de virtualização (vCenter, Hyper-V, Morpheus), SimpliVity, inventário de computação e ligações
  app/workers/     tarefas Celery (descoberta, redescoberta periódica, jobs)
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
| POST | `/api/v1/auth/password` (a própria: `current_password`, `new_password`; devolve tokens novos) | autenticado |
| GET/POST | `/api/v1/auth/users` | admin |
| PATCH | `/api/v1/auth/users/{id}` (`full_name`, `role`, `is_active`) | admin |
| POST | `/api/v1/auth/users/{id}/password`, `/auth/users/{id}/unlock`, `/auth/users/{id}/sign-out` | admin |
| GET | `/api/v1/devices` | autenticado (filtros: `search`, `vendor`, `device_type`, `status`, `health`) |
| GET | `/api/v1/devices/health-summary`, `/devices/{id}/health` | autenticado |
| GET | `/api/v1/devices/ssh-platforms`, `/devices/api-platforms` | autenticado |
| GET | `/api/v1/topology` | autenticado (filtros: `site`, `external=false`) |
| GET | `/api/v1/topology/datacenter` | autenticado (filtro: `site`) |
| PUT/DELETE | `/api/v1/topology/positions` (DELETE: `map=network` ou `map=datacenter`) | admin, operator, network-engineer, storage-engineer |
| POST/PATCH/DELETE | `/api/v1/devices[/{id}]` | admin, operator, network-engineer, storage-engineer |
| POST | `/api/v1/devices/{id}/discover`, `/devices/discover-all`, `/devices/{id}/connection-test` | admin, operator, engineers, automation |
| DELETE | `/api/v1/devices/{id}/ssh-host-key` (esquecer a host key guardada) | admin, operator, network-engineer, storage-engineer |
| GET | `/api/v1/devices/{id}/neighbors`, `/devices/{id}/discovery-runs` | autenticado |
| GET | `/api/v1/devices/{id}/switchports` (portas, VLANs, hosts ligados, diferenças), `/devices/{id}/mac-table` | autenticado |
| GET | `/api/v1/credentials` | autenticado (sem segredos) |
| POST | `/api/v1/credentials/{id}/vault-check` (ler o segredo do Vault agora) | admin, operator, network-engineer, storage-engineer |
| GET | `/api/v1/vault/status` | autenticado |
| POST/PATCH/DELETE | `/api/v1/credentials[/{id}]` | admin, operator, network-engineer, storage-engineer |
| GET | `/api/v1/plugins` | autenticado |
| GET | `/api/v1/devices/{id}/inventory`, `/devices/{id}/firmware` | autenticado |
| GET | `/api/v1/firmware/compliance` | autenticado (filtros: `status`, `baseline_id`) |
| GET | `/api/v1/firmware/baselines` | autenticado |
| POST/PATCH/DELETE | `/api/v1/firmware/baselines[/{id}]` | admin, network-engineer, storage-engineer |
| GET | `/api/v1/firmware/images`, `/firmware/images/{id}/devices` | autenticado |
| POST/PATCH/DELETE | `/api/v1/firmware/images[/{id}]` | admin, network-engineer, storage-engineer |
| GET | `/api/v1/jobs` (filtros: `status`, `active`, `device_id`), `/jobs/summary`, `/jobs/{id}`, `/devices/{id}/jobs` | autenticado |
| POST | `/api/v1/jobs/firmware-upgrade` | admin, operator, engineers, automation |
| GET | `/api/v1/storage/summary`, `/storage/systems/{id}`, `/storage/volumes` (filtros: `device_id`, `search`) | autenticado |
| POST | `/api/v1/jobs/storage` | admin, operator, engineers, automation |
| POST | `/api/v1/jobs/{id}/approve`, `/jobs/{id}/reject` | admin, network-engineer, storage-engineer (nunca quem pediu) |
| POST | `/api/v1/jobs/{id}/cancel` | quem pediu, admin, engineers |
| GET | `/api/v1/alerts` (filtros: `status`=active\|open\|acknowledged\|resolved\|all, `category`, `severity`, `device_id`), `/alerts/summary` | autenticado |
| POST | `/api/v1/alerts/{id}/acknowledge`, `/alerts/{id}/resolve` | admin, operator, engineers, automation |
| POST | `/api/v1/alerts/evaluate` | admin |
| GET/POST/PATCH/DELETE | `/api/v1/notification-channels[/{id}]`, POST `/notification-channels/{id}/test` | admin |
| POST | `/api/v1/storage/systems/{id}/readiness` | admin, operator, engineers, automation |
| GET | `/api/v1/san/fabrics`, `/san/switches`, `/san/switches/{id}`, `/san/logins` (filtros: `q`, `kind`), `/san/zones` (filtro: `q`), `/san/redundancy` | autenticado |
| GET | `/api/v1/compute/summary`, `/compute/clusters`, `/compute/hosts[/{id}]` (filtros: `device_id`, `cluster`, `q`), `/compute/vms[/{id}]` (filtros: `device_id`, `cluster`, `host`, `datastore`, `network`, `power_state`, `templates`, `q`, `limit`, `offset`), `/compute/datastores`, `/compute/networks`, `/compute/connections` (filtros: `device_id`, `kind`, `host`) | autenticado |
| GET | `/api/v1/audit` (filtros: `user`, `action`, `outcome`, `target_type`, `target_id`, `since`, `until`, `q`, `limit`, `offset`), `/audit/actions`, `/audit/export.csv` | admin, auditor |
| GET | `/api/v1/health`, `/health/live`, `/health/ready` | público |

## Roadmap

1. ~~Esqueleto: auth, RBAC, dispositivos, health~~
2. ~~Migrações Alembic e logging estruturado~~
3. ~~Framework de plugins e descoberta SNMP (v2c e v3) com Celery~~
4. ~~Inventário físico (módulos, PSUs, transceivers) e conformidade de firmware~~
5. ~~Descoberta por SSH (Netmiko/TextFSM) e estado de saúde (fontes, ventoinhas, temperatura)~~
6. ~~Topologia (LLDP/CDP, React Flow)~~
7. ~~Orquestração de jobs e upgrades de firmware com aprovações~~
8. ~~Provisionamento de storage (NetApp ONTAP)~~
9. ~~Alertas e notificações (e-mail, Teams, Slack)~~
9b. ~~SAN Fibre Channel (Brocade, Cisco MDS): portas, logins, zoning, redundância de fabric~~
10. ~~Auditoria e verificação das host keys SSH; credenciais no HashiCorp Vault; gestão de utilizadores locais~~ (LDAP/OIDC fica para mais tarde)
10b. ~~Inventário de computação: VMware vCenter, Hyper-V, HPE Morpheus VM Essentials; hiperconvergência HPE SimpliVity~~
10c. ~~Diagrama do data center (rede, computação, SAN e storage num só desenho)~~
11. HTTPS, Helm, Prometheus/Grafana
