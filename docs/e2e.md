# Testes end-to-end

Suíte opt-in que exercita **Herdr e AI Memory reais** em sandbox isolado, sem
substituir os testes atuais. Implementada em `scripts/run_e2e.py` com imagem
Docker própria.

Status: `doctor`, `launch-smoke`, `popup-smoke`, `terminate-smoke`,
`terminate-stale`, `workspace-closed`, `startup-restore` e `worktree`
implementados e verdes em Docker e no host. Nada aqui roda no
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
python3 scripts/run_e2e.py list
python3 scripts/run_e2e.py doctor
python3 scripts/run_e2e.py launch-smoke
python3 scripts/run_e2e.py popup-smoke
python3 scripts/run_e2e.py terminate-smoke
python3 scripts/run_e2e.py terminate-stale
python3 scripts/run_e2e.py workspace-closed
python3 scripts/run_e2e.py startup-restore
python3 scripts/run_e2e.py worktree
```

Opções:

| Opção | Efeito |
|---|---|
| `--sandbox docker\|native` | Onde o cenário roda (default `docker`) |
| `--keep` | Preserva o sandbox (native) e logs para inspeção |
| `--timeout S` | Limite do cenário no host (default 300s) |
| `--image TAG` | Imagem do sandbox (default `herdr-ai-memory-e2e:local`) |
| `--herdr-version V` | Versão do Herdr no build (default `0.8.2`) |
| `--ai-memory-version V` | Versão do AI Memory no build (default `2.2.2`) |

O runner é Python stdlib (`argparse` + `subprocess`) e funciona como um
orquestrador de dois papéis: o processo no host constrói/localiza a imagem e
roda o container; dentro dele, o mesmo script roda como `--worker`, cria o
sandbox temporário, executa o cenário e limpa tudo. No modo `native`, o papel
de worker roda direto no host.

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
- Herdr e AI Memory baixados de releases oficiais com **versão pinada**
  (`0.8.2` e `2.2.2` por padrão) e checksum SHA-256 verificado para o
  AI Memory;
- o plugin é montado read-only em `/plugin` pelo runner, então a imagem é
  reutilizada sem rebuild a cada mudança.

Não monte binários do host na imagem: além de não ser reproduzível, o Herdr
exige glibc >= 2.39 (`GLIBC_2.39 not found` em Debian bookworm). A base trixie
resolve. Para atualizar as versões:

```bash
python3 scripts/run_e2e.py build --herdr-version 0.9.1 --ai-memory-version 2.3.1 \
  --image herdr-ai-memory-e2e:0.9.1
python3 scripts/run_e2e.py doctor --image herdr-ai-memory-e2e:0.9.1
```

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
- Em falha, o runner imprime o tail dos logs do sandbox (Herdr, AI Memory,
  harness).

## Fakes

- **Harness** (`codex` no PATH do sandbox): processo Python único (sem
  `sleep`/filhos, porque o plugin certifica exatamente um filho foreground com
  `AI_MEMORY_RUN_ID`/`AI_MEMORY_WORKSTREAM_ID`), registra eventos no log e fica
  vivo até receber sinal. Modos: `stay` (padrão; sai com INT/TERM),
  `stubborn` (ignora INT/TERM) e `exit` (sai na hora, usado para criar o
  workstream de referência já finalizado).
- **fzf**: lê stdin e escolhe a linha indicada por `E2E_FZF_PICK` (ou a
  primeira linha real), respeitando `--expect`. A tecla vem de `E2E_FZF_KEYS`
  (lista avançada a cada chamada via `E2E_FZF_KEY_FILE`), o que permite
  `x` para encerrar e `q` para sair no mesmo fluxo. O fzf real fica instalado
  na imagem para um cenário interativo futuro, mas automação não depende de TTY.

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
- Teclado real da TUI/popup (navegar com `j`/`k`, confirmar encerramento) não
  está coberto.
- O workstream do cenário é criado fora do picker; a criação via tecla `n`
  ainda não é exercitada.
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
