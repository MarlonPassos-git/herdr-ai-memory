# Contribuindo com o Herdr AI Memory

Guia de setup, verificação, arquitetura e publicação do plugin. Para instalar e
usar, consulte o [README](README.md) e a [referência de comandos](docs/comandos.md).

## Requisitos

- Linux;
- Python 3.11+ — o projeto usa apenas a biblioteca padrão, sem dependências de
  terceiros;
- Herdr 0.8+ e AI Memory 2.0.1+ para exercitar o plugin manualmente;
- Neovim, fzf 0.74+ e o harness escolhido no `PATH` (por padrão, `codex`) para os
  fluxos completos.

## Setup

Para o passo a passo completo (AI Memory, Herdr e plugin), veja
[docs/full-setup.md](docs/full-setup.md).

```bash
git clone https://github.com/MarlonPassos-git/herdr-ai-memory.git
cd herdr-ai-memory
python3 scripts/install-local
```

### Instalador local

O que `python3 scripts/install-local` faz:

- vincula checkout com `herdr plugin link` e deixa o plugin habilitado;
- cria `$(herdr plugin config-dir marlonpassos.herdr-ai-memory)/config.toml`
  somente se ausente;
- cria entrypoints `herdr-ai-memory`, `herdr-ai-memory-picker`,
  `herdr-ai-memory-close-workspace` e `herdr-ai-memory-workspace-closed` em
  `~/.local/bin` somente quando os caminhos estão livres ou já apontam
  corretamente;
- não instala nem atualiza o AI Memory e não altera configuração do Omarchy,
  `prefix+c` ou o layout `hdl`.

Os subcomandos `refresh`, `repair` e `uninstall` estão em
[docs/comandos.md](docs/comandos.md#instalação).

### Hooks do AI Memory

Para exercitar os fluxos com AI Memory, instale os hooks com estratégia
`repo-root`:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
ai-memory install-hooks --agent claude-code --apply --project-strategy repo-root
```

## Estrutura

```text
src/herdr_ai_memory/   # implementação: config, banco somente leitura, lifecycle,
                       # processos, registry, agentes, seletores e ações de pane
bin/                   # launcher público herdr-ai-memory
scripts/               # entrypoints do manifesto, instalador e runners
__tests__/             # suíte unittest (unit e integration)
e2e/                   # suíte opt-in com Herdr e AI Memory reais
docs/                  # referência de comandos e documentação do E2E
```

O contrato com o Herdr está em `herdr-plugin.toml` e é validado por
`__tests__/manifest.integration.spec.py`.

## Verificação

```bash
python3 scripts/run_tests.py
python3 -m compileall -q src bin scripts
```

A suíte usa `unittest`, banco SQLite temporário e fakes nos limites de
subprocess; ela nunca escreve no banco real nem inicia agente. O CI
reproduz esses dois comandos em Python 3.11 e 3.13.

Testes end-to-end são opt-in e separados: usam Herdr e AI Memory reais em imagem
Docker com versões pinadas (ou `--sandbox native`). Consulte
[docs/e2e.md](docs/e2e.md):

```bash
python3 scripts/run_e2e.py list      # cenários disponíveis
python3 scripts/run_e2e.py build     # constrói a imagem (uma vez)
python3 scripts/run_e2e.py doctor    # valida o sandbox
```

## Convenções

- Python 3.11+ e biblioteca padrão apenas; não adicione dependências de
  terceiros.
- Testes em `__tests__/{nome}.{unit|integration}.spec.py`, no menor nível que
  comprove o comportamento alterado.
- Texto exibido ao usuário (popups, mensagens, README, docs) em português;
  identificadores, docstrings e commits em inglês.
- Commits seguem Conventional Commits.
- O SQLite de workstreams é somente leitura; mutações de lifecycle usam a API
  HTTP oficial do AI Memory.
- Erros de validação informam campo, valor inválido e formato esperado, sem
  expor credenciais.

## Arquitetura e garantias

### Ciclo de vida fail-closed

O plugin registra cada launch feito por ele, vinculando workstream, checkout,
workspace, pane e agente. Registro ausente de versão anterior só é reconstruído
quando processo e pane do workspace atual passam pela validação completa. Isso
permite encerramento fail-closed:

1. confirma registro do launch e identidade completa da run ativa;
2. valida hostname/PID do lease, `/proc`, CWD, argv, grupo de processos,
   ancestralidade do shell do pane e IDs exportados pelo AI Memory ao agente;
3. envia `Ctrl-C` ao pane e aguarda encerramento normal do wrapper;
4. se necessário, revalida identidade antes de `SIGTERM` e novamente antes de
   `SIGKILL`;
5. consulta identidade no endpoint oficial e usa
   `POST /workstream/runs/{run_id}/cancel` para liberar lease;
6. mantém popup aberto com progresso ou erro e atualiza lista após sucesso.

PID reutilizado, processo ilegível, pane divergente, outro workspace ou outro
checkout são recusados sem enviar sinais. Quando processo verificado pertence a
outro workspace, o erro informa ID e comando para focá-lo. Processo ausente é
tratado como lease obsoleto pela identidade oficial da run e checkout atual,
mesmo quando registro local antigo não existe.

Se `Ctrl-C` encerrar o agente mas deixar o wrapper e lease ativos, launch ainda
registrado permite recuperar estado: o plugin valida argv, checkout, pane,
ancestralidade e PID, finaliza a sessão nativa exata pelo ID e só então sinaliza
o grupo órfão. Processo foreground atual do shell não recebe interrupção. Sem
registro, a recuperação continua fail-closed.

### Recuperação e restauração

Herdr 0.8 expõe o hook oficial pós-evento `workspace.closed`. O plugin usa o
hook somente como recuperação de lease depois do teardown feito pelo próprio
Herdr. O hook não é encerramento gracioso e não importa transcript.
Fechar/desanexar janela e `Super+W` não emitem `workspace.closed`; portanto não
acionam recovery.

Limitação Herdr: o hook é posterior ao fechamento. O Herdr já aplica sua
sequência HUP → TERM → KILL aos runtimes; o hook não pode adiar ou vetar o
fechamento para dar prazo adicional ao wrapper. Encerramento realmente gracioso
fica disponível no `x`, enquanto o pane ainda existe. O hook pós-fechamento
apenas confirma que o processo sumiu e libera a lease; se o processo persistir,
falha fechado em vez de sinalizar alvo não verificável.

Após reinício completo, o Herdr restaura somente workspaces, panes, diretórios e
layout; processos arbitrários não sobrevivem. O hook oficial `startup` do plugin
reconcilia os launches registrados depois dessa restauração. Ele só executa
`nvim .` e `ai-memory run --workstream ... <agente>` quando os panes esperados
existem no mesmo workspace/checkout e estão comprovadamente em um shell ocioso.
Antes de retomar, lease ativo cujo PID local já desapareceu é cancelado pela API
oficial do AI Memory. Em detach/reattach e live handoff, processos vivos tornam a
reconciliação um no-op. Registros antigos sem `editor_pane_id` são migrados pela
relação espacial do layout `hdl` (painel à esquerda do agente).

### Segurança e compatibilidade

- SQLite abre com URI `mode=ro` e `PRAGMA query_only`.
- O schema esperado é validado antes da consulta; mudança incompatível falha
  explicitamente.
- Consultas usam parâmetros e nenhuma instrução mutável.
- Nome novo precisa corresponder a `^[a-z0-9][a-z0-9._-]{0,63}$` e ser único no
  checkout.
- Run fica desabilitado somente quando `state = active` e a lease ainda não
  expirou.
- Toda liberação usa endpoint HTTP oficial do AI Memory; não existe `UPDATE` ou
  `DELETE` no código do plugin.
- URL e bearer usam primeiro ambiente `AI_MEMORY_*`, depois `config.toml` ao
  lado do data dir correspondente ao SQLite configurado. Na v2, o bearer também
  pode vir de `<data-dir>/auth-token`, com precedência menor e sem aparecer no
  argv.
- O preflight valida todos os executáveis, config e banco antes de mudar o
  layout.
- Falha pré-processo fecha apenas panes criados pelo plugin, em ordem reversa.

O SQLite de workstreams continua interface interna somente para leitura e
seleção. A listagem oficial `ai-memory workstreams --json` confirma se o nome
registrado ainda é selecionável antes de relançar. Ela não inclui
estado/identidade da run ativa exigidos pelo encerramento fail-closed;
descoberta e encerramento continuam usando SQLite somente leitura e o endpoint
oficial de cancelamento.

## Publicação e releases

1. Atualize a versão em `herdr-plugin.toml`, em
   `src/herdr_ai_memory/__init__.py` e no badge do README; registre a mudança no
   [CHANGELOG](CHANGELOG.md).
2. Rode `python3 scripts/run_tests.py` e commite como
   `chore(release): bump version to X.Y.Z`.
3. O marketplace do Herdr indexa automaticamente repositórios públicos com o
   tópico `herdr-plugin` e um `herdr-plugin.toml` válido na branch default; a
   atualização leva até 30 minutos e não existe fila de revisão.

Ao subir `min_herdr_version`, rode o E2E com a versão pinada correspondente
(`--herdr-version`) e atualize as versões do sandbox. O Renovate propõe essas
atualizações (veja `renovate.json`).
