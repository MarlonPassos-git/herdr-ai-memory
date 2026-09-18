# Testes end-to-end

Suíte opt-in que exercita **Herdr e AI Memory reais** em sandbox isolado, sem
substituir os testes atuais. Implementada em `scripts/run_e2e.py` com imagem
Docker própria.

Status: 17 cenários implementados e verdes em Docker e no host, cobrindo
todos os entrypoints do manifesto: launcher, picker e seus menus, hooks,
ações de pane, paleta, fechamento de workspace e instalador. Nada aqui roda no
`python3 scripts/run_tests.py`.

## Objetivo

A suíte `unittest` cobre unidade e integração, mas usa fakes nos limites de
subprocess. Isso deixa de fora os contratos que só existem com os binários
reais:

- JSONs do CLI do Herdr (`pane split`, `worktree create`, `process-info` etc.);
- socket, servidor headless e popup do Herdr;
- PTYs, `/proc`, sinais e ancestrais de processo reais;
- HTTP do AI Memory (`/workstream/runs/{id}`, `/cancel`);
- SQLite de workstreams e tabela de runs ativa;
- hooks `startup` e `workspace.closed` disparados pelo servidor.

## Camadas

| Camada | Como roda | O que valida |
|---|---|---|
| Unidade | Módulos puros com fakes injetados | Regras de seleção, config, comandos, modelos |
| Integração | Módulos reais com fakes de subprocess/DB (`*.integration.spec.py`) | Composição do app, lifecycle, database, paleta |
| Integração de processo | `__tests__/processes.integration.spec.py` | Identidade em `/proc` e sinais em grupo real |
| **E2E** | Herdr + AI Memory reais, harness/fzf falsos | Contratos de CLI/socket/HTTP/PTY/popup e ciclo de vida |

## Como rodar

Requisitos: Linux e Docker. Sem Docker, use `--sandbox native` com `herdr` e
`ai-memory` no `PATH` (as mesmas versões do host).

```bash
python3 scripts/run_e2e.py build     # constrói a imagem (uma vez)
python3 scripts/run_e2e.py list      # todos os cenários e o que cada um faz
python3 scripts/run_e2e.py doctor
python3 scripts/run_e2e.py switch-agent   # e qualquer outro nome do list
```

Opções:

| Opção | Efeito |
|---|---|
| `--sandbox docker\|native` | Onde o cenário roda (default `docker`) |
| `--keep` | Preserva o sandbox (native) e logs para inspeção |
| `--timeout S` | Limite do cenário no host (default 300s) |
| `--image TAG` | Imagem do sandbox (default `herdr-ai-memory-e2e:local`) |
| `--herdr-version V` | Versão do Herdr no build (default em `e2e/config.py`) |
| `--ai-memory-version V` | Versão do AI Memory no build (default em `e2e/config.py`) |

O runner é Python stdlib (`argparse` + `subprocess`) e funciona como um
orquestrador de dois papéis: o processo no host constrói/localiza a imagem e
roda o container; dentro dele, o mesmo script roda como `--worker`, cria o
sandbox temporário, executa o cenário e limpa tudo. No modo `native`, o papel
de worker roda direto no host.

## Organização

`scripts/run_e2e.py` é um wrapper fino; a implementação vive no pacote `e2e/`:

```text
e2e/
├── cli.py            # argparse, build da imagem, dispatch docker/native, worker
├── config.py         # ROOT, PLUGIN_ID e versões pinadas
├── fakes.py          # harness e fzf determinísticos
├── registry.py       # decorator @scenario
├── sandbox.py        # Sandbox isolado (HOME/XDG, servidores, waits, popup)
├── support.py        # fixtures e asserções dos cenários de launch
└── scenarios/
    ├── doctor.py
    ├── launch.py     # launch-smoke, popup-smoke
    ├── lifecycle.py  # terminate-*, workspace-closed, startup-restore, close-workspace
    ├── picker.py     # picker-agent, picker-fresh, picker-new
    ├── panes.py      # switch-agent, restart-fresh, palette, actions-disabled
    ├── worktree.py
    └── installer.py  # install-local
```

Responsabilidades separadas: o sandbox e os fakes não conhecem cenários; os
cenários são funções que recebem um `Sandbox` e não conhecem argparse nem
Docker; o CLI não conhece detalhes de Herdr/AI Memory. Um módulo novo de
cenário importa `e2e.registry`/`e2e.support` e é registrado ao ser importado
por `e2e/scenarios/__init__.py`.

## Arquitetura do sandbox

Componentes reais: Herdr (`herdr server` headless), AI Memory (`ai-memory init`
+ `serve` HTTP) e Git (repo temporário com commit).

Isolamento:

| Recurso | Mecanismo |
|---|---|
| Sessão Herdr | `HERDR_SESSION=e2e-<id>` (socket próprio em `$HOME/.config/herdr/sessions/<id>`) |
| Config/estado Herdr | `HOME` e `XDG_*` em diretório temporário |
| Registro do plugin | `herdr plugin link /plugin` no HOME temporário |
| AI Memory | `AI_MEMORY_DATA_DIR` derivado do HOME temporário |
| Porta HTTP | Porta livre efêmera com `AI_MEMORY_BIND` + `AI_MEMORY_SERVER_URL` |
| Repositório | `git init` no sandbox; plugin resolve escopo pelo checkout |

**Nunca use a porta default (`49374`) no modo native.** O CLI do AI Memory
resolve o servidor por `AI_MEMORY_SERVER_URL`; sem ela, o processo fala com o
servidor real da máquina e pode escrever no banco real. Foi exatamente o que
aconteceu durante o desenvolvimento desta suíte: um `ai-memory run` de teste
criou um projeto/workstream no banco real e a limpeza foi feita com
`ai-memory purge-project`. O sandbox sempre define a porta antes de iniciar
qualquer comando.

## Imagem Docker

`docker/e2e/Dockerfile`:

- base `python:3.13-slim` (Debian trixie, glibc 2.41);
- `git`, `fzf`, `neovim`, `procps`, `curl`, `ca-certificates`;
- Herdr e AI Memory baixados de releases oficiais com **versão pinada** em
  `e2e/config.py` e nos args do `Dockerfile`, com checksum SHA-256 verificado
  para o AI Memory;
- o plugin é montado read-only em `/plugin` pelo runner, então a imagem é
  reutilizada sem rebuild a cada mudança.

Não monte binários do host na imagem: além de não ser reproduzível, o Herdr
exige glibc >= 2.39 (`GLIBC_2.39 not found` em Debian bookworm). A base trixie
resolve. Para testar versões novas antes de mudar os defaults:

```bash
python3 scripts/run_e2e.py build --herdr-version 0.9.1 --ai-memory-version 2.3.1 \
  --image herdr-ai-memory-e2e:0.9.1
python3 scripts/run_e2e.py doctor --image herdr-ai-memory-e2e:0.9.1
```

Os pinos de Herdr e AI Memory são atualizados pelo Renovate (`renovate.json`);
rode os cenários com a nova imagem antes de mesclar o PR.

## Cenários

| Cenário | O que faz | Asserções |
|---|---|---|
| `doctor` | Sobe AI Memory isolado e Herdr headless, cria workspace real e roda comando num pane | Versões, endpoint HTTP, `pane run` + `wait-output`, caminho do SQLite |
| `launch-smoke` | Cria workstream de referência, roda o picker real (fzf fake) e aplica o layout | 3 panes (hdl), `launches.json` com workspace/checkout corretos, workstream listado, harness fake executado |
| `popup-smoke` | Executa o launcher `bin/herdr-ai-memory` → `herdr plugin pane open` → popup real → picker | Mesmas asserções do `launch-smoke`, provando o caminho de produção do popup |
| `terminate-smoke` | Encerra uma run ativa pelo picker (`x` + confirmação `y`) com harness fake que registra sinais | Processo do wrapper sumiu, run deixou de ser `active` no SQLite, registry limpo, `SIGINT` entregue ao harness |
| `terminate-stale` | Mata o wrapper com `SIGKILL` (lease obsoleta) e encerra pelo picker | Lease obsoleta liberada via API oficial (`expired`), registry limpo, sem sinal a processo ausente |
| `workspace-closed` | Fecha o workspace com uma run ativa e deixa o hook `workspace.closed` rodar | Workspace removido, hook registrado com sucesso em `plugin log list`, lease recuperada (`expired`), registry limpo |
| `startup-restore` | Reinicia o servidor Herdr e verifica a reidratação pelo hook `startup` | 3 panes restaurados, hook `startup` com sucesso, lease antiga cancelada e harness reaplicado (novo `start` no log) |
| `worktree` | Cria worktree Git real pelo picker (`w` + novo nome) e lança nela | Workspace novo com 3 panes, checkout em `git worktree list`, registry com o novo checkout, harness executado |
| `switch-agent` | Invoca a Action `Trocar agente` e executa a confirmação direta (`y`) | Log da action `succeeded`, pane reaproveitado, argv do wrapper com `claude`, registry com o novo agente |
| `restart-fresh` | Invoca a Action `Restart AI Agent Fresh` e executa a confirmação direta | Log da action `succeeded`, relaunch no mesmo pane com `--fresh` no argv |
| `palette` | Invoca a Action da paleta e despacha `Restart AI Agent Fresh` pelo entrypoint da paleta | Log da action `succeeded`, comando habilitado executado (`--fresh` no argv) |
| `close-workspace` | Executa `herdr-ai-memory-close-workspace` com o contexto da workspace ativa | Workspace fechado, run finalizada, registry limpo |
| `picker-agent` | Abre o picker, usa `a` para escolher `claude` e retoma o workstream | argv do wrapper com `claude`, registry atualizado |
| `picker-fresh` | Abre o picker, usa `f` para desligar Fresh e retoma | argv do wrapper sem `--fresh` |
| `picker-new` | Abre o picker, usa `n` para criar `extra` no checkout atual | 3 panes, registry com `extra`, workstream listado pelo AI Memory |
| `actions-disabled` | Configura as duas Actions como desabilitadas e invoca cada uma | Logs `failed` com o erro de configuração, paleta sem comandos habilitados |
| `install-local` | Instala e desinstala o wiring local num HOME isolado | Entrypoints simbólicos, bindings `prefix+f/a/m` marcados no config do Herdr, plugin linkado/deslinkado |

O popup abre e executa o picker **mesmo sem cliente TUI anexado**: o
`plugin pane open` retorna `ok` e o processo do entrypoint roda. Com um cliente
TUI headless em PTY o comportamento é o mesmo (verificado em probe com
`pty.openpty`), mas isso não é necessário para o cenário automatizado. O que
não é assertado é a interface visual do popup, que não tem pane ID e não
participa das APIs de pane.

Roadmap restante: cenário interativo com fzf/TUI real e execução em CI.

> O E2E já pagou por si: `startup-restore` revelou que o Herdr 0.8 reporta o
> próprio shell em `foreground_processes`, e a checagem antiga de pane ocioso
> (lista vazia) nunca disparava a reconciliação. O fix está em
> `_is_idle_shell`, coberto por teste unitário e pelo cenário.

## Asserções e observabilidade

- JSON dos CLIs (`herdr ...`, `ai-memory ... --json`) em vez de parsear TUI.
- `herdr pane list`, `pane run`, `pane wait-output` para estado real.
- `launches.json` e o SQLite do sandbox para estado do plugin.
- Espera com deadline (`Sandbox.wait_until`) em vez de `sleep` fixo.
- Antes de encerrar/trocar uma run, os cenários esperam o `pane process-info`
  reportar o filho foreground do wrapper: o Herdr atualiza essa lista com
  atraso dentro do container, e o plugin certifica exatamente esse filho.
- Em falha, o runner imprime o tail dos logs do sandbox (Herdr, AI Memory,
  harness).

## Fakes

- **Harness** (`codex` e `claude` no PATH do sandbox): processo Python único
  (sem `sleep`/filhos, porque o plugin certifica exatamente um filho foreground
  com `AI_MEMORY_RUN_ID`/`AI_MEMORY_WORKSTREAM_ID`), registra eventos no log e
  fica vivo até receber sinal. Modos: `stay` (padrão; sai com INT/TERM),
  `stubborn` (ignora INT/TERM) e `exit` (sai na hora, usado para criar o
  workstream de referência já finalizado).
- **fzf**: lê stdin e escolhe a linha indicada por `E2E_FZF_PICK` (ou a
  primeira linha real), respeitando `--expect`. Com `E2E_FZF_PICKS` e
  `E2E_FZF_KEYS` (listas separadas por vírgula e avançadas a cada chamada via
  `E2E_FZF_KEY_FILE`) um mesmo fluxo responde vários seletores — é assim que
  `x`/`q`, `a`/agente, `f`/Fresh e `n`/novo são exercitados. O fzf real fica
  instalado na imagem para um cenário interativo futuro, mas automação não
  depende de TTY.

Herdr, git, PTYs, `/proc`, SQLite e o HTTP do AI Memory permanecem reais.

## Concorrência

Cenários em paralelo exigem sessões Herdr, portas, data dirs e `HOME`s
distintos: o socket da sessão e a porta HTTP são recursos exclusivos, e dois
workers compartilhando qualquer um dos dois interferem entre si (inclusive no
registry `launches.json`, que é por config dir). O runner executa um cenário
por vez; paralelizar seria possível criando um sandbox completo por processo,
mas não há ganho que justifique agora.

## Limpeza

- **Docker**: cada cenário roda em um container efêmero; o runner força
  `docker rm -f` no `finally`, inclusive em timeout. Nada toca o host.
- **Native**: o sandbox é removido no `finally`; servidores são parados e
  processos filhos sinalizados. `--keep` preserva o diretório e imprime o
  caminho.
- O hook `startup` do plugin também roda no sandbox quando o servidor Herdr
  sobe; registros de launch antigos não existem, então ele é no-op.

## Limitações

- Não valida o harness/LLM real; valida transporte, layout, popup e ciclo de
  vida. A acceptance real de harness do AI Memory é outro exercício.
- Teclado real da TUI/popup não está coberto: as Actions são validadas pela
  abertura via `plugin action invoke` (log `succeeded`) e o fluxo de
  confirmação é executado direto no entrypoint com `stdin="y"`. A digitação
  dentro do popup e a navegação visual com `j`/`k` ficam para um cenário
  interativo com TTY.
- Embeddings ficam desligados no sandbox (`embedding_provider = "none"`) para
  evitar o download de ~87 MB do modelo local.
- Plataforma: Linux (manifest do plugin é `linux` only).

## Manutenção

- Ao subir a versão mínima do Herdr no manifesto, rode o E2E com a versão
  pinada correspondente (`--herdr-version`).
- Se o schema do AI Memory mudar, o `doctor` e o `launch-smoke` falham cedo,
  antes de qualquer asserção de layout.
- Logs de falha saem no stderr; use `--keep` no modo native para inspeção
  completa.
- Os cenários são funções `scenario(sandbox)` sem dependência de framework; se
  o projeto adotar pytest no futuro, basta um `conftest.py` expondo
  `@pytest.fixture def sandbox()` sem reescrever a lógica.
