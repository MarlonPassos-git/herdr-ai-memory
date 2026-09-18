<div align="center">
  <img src="https://placehold.co/96x96?text=ICON" alt="Herdr AI Memory icon" width="96" height="96" />

  <h1>Herdr AI Memory</h1>

  <p>Seleciona workstreams do AI Memory no checkout atual e abre o layout de trabalho no Herdr.</p>

  <p>
    <img alt="Version" src="https://img.shields.io/badge/version-0.7.0-2088FF" />
    <img alt="License" src="https://img.shields.io/badge/license-MIT-111111" />
  </p>
</div>

## Features

- Filtra workstreams do [AI Memory](https://github.com/akitaonrails/ai-memory) pelo checkout atual.
- Abre seletor modal no [Herdr](https://herdr.dev/) com busca, navegação por teclado e criação de workstreams.
- Retoma sessões existentes ou inicia sessões Fresh para Codex, Claude e outros harnesses.
- Cria worktree, branch e workspace Herdr para executar novos workstreams em paralelo.
- Reproduz layout `hdl` com editor, agente e terminal, mantendo foco no editor.
- Reidrata Neovim e o workstream gerenciado após reboot, sem duplicar processos em live handoff.
- Troca o harness de uma run gerenciada no mesmo pane, com continuidade de sessão ou `Fresh` opcional.
- Expõe paleta de comandos de pane habilitados com atalho gerenciado.
- Encerra runs de forma fail-closed, validando processo, pane, workspace e lease antes de cada ação.
- Mantém banco SQLite em modo somente leitura e usa API oficial do AI Memory para mutações de lifecycle.
- Executa com Python e biblioteca padrão, sem dependências Python de terceiros.

## Installation

### Requisitos

- Linux
- Herdr 0.8.0+
- Python 3.11+
- AI Memory 2.0.1+
- fzf 0.74+
- Neovim
- harness escolhido no `PATH` (`codex` por padrão)

### Instalação local

```bash
git clone https://github.com/MarlonPassos-git/herdr-ai-memory.git
cd herdr-ai-memory
python3 scripts/install-local
```

Instalador:

- vincula checkout com `herdr plugin link` e deixa plugin habilitado;
- cria `$(herdr plugin config-dir marlonpassos.herdr-ai-memory)/config.toml` somente se ausente;
- cria entrypoints `herdr-ai-memory`, `herdr-ai-memory-picker`,
  `herdr-ai-memory-close-workspace` e `herdr-ai-memory-workspace-closed` em
  `~/.local/bin` somente quando caminhos estão livres ou já apontam corretamente;
- não instala nem atualiza AI Memory e não altera configuração Omarchy, `prefix+c` ou `hdl`.

Config padrão:

```toml
database_path = "/home/marlonpassos/.local/share/ai-memory/db/memory.sqlite"

[agent_selector]
default = "codex"
auto_detect = true
```

Para outra conta Linux, ajuste caminho no config após instalação. Com
`auto_detect = true`, seletor oferece somente agentes suportados cujo executável
está no `PATH`. Para limitar lista e ordem manualmente, adicione, por exemplo,
`agents = ["codex", "claude", "opencode"]`; lista configurada funciona como
allowlist e também exige executáveis instalados.

Para capturar sessão ao fechar workspace, associe atalho de fechamento do Herdr
a `herdr-ai-memory-close-workspace`. Comando encerra execução verificada antes de
fechar; workspace sem launch do plugin fecha normalmente.

## Usage

Execute dentro de painel Herdr:

```bash
herdr-ai-memory
herdr-ai-memory --agent claude
```

Launcher abre popup modal 80% × 70%. Workstreams pertencentes a outros
worktrees/checkouts ficam ocultos.

### Controles

- `j`/`k`: navegar
- `l`/`Enter`: abrir
- `a`: escolher agente disponível
- `f`: alternar `Fresh: OFF/ON`
- `w`: alternar criação no checkout atual ou em nova worktree
- `x`: encerrar execução da linha `[em uso]`
- `h`/`q`: cancelar
- `n`: novo workstream
- `/`: busca

Cabeçalho mostra agente atual. `a` abre segunda lista sem perder linha ou estado
Fresh; cancelar mantém agente anterior. Na busca, caracteres filtram normalmente
e `Esc` retorna ao modo normal.

`Worktree: ON` vale somente para `Novo workstream`. Após informar nome do
workstream, seletor sugere mesmo nome para branch; Enter aceita sugestão ou texto
digitado escolhe outra branch válida. Herdr cria checkout a partir de `HEAD` em
seu `worktrees.directory`, abre workspace sem roubar foco, plugin monta layout e
só então foca novo workspace. Workstream e branch podem ter nomes diferentes.
Workstreams existentes não são movidos. Picker reúne checkouts retornados por
`git worktree list`; cada linha mostra checkout entre colchetes. Selecionar linha
de outra worktree reabre workspace Herdr naquele checkout antes de lançar agente.

Worktrees compartilham memória do projeto, mas mantêm workstreams e sessões
separados pelo fingerprint do checkout. Para hooks não fragmentarem projeto por
nome da pasta, instale estratégia `repo-root` para cada agente usado:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
ai-memory install-hooks --agent claude-code --apply --project-strategy repo-root
```

Falha após Herdr criar worktree preserva checkout/workspace para inspeção; plugin
não remove branch nem executa remoção forçada automaticamente. Alterações não
commitadas do checkout de origem não entram na worktree, cuja base padrão é o
`HEAD` atual.

Picker inicia com `Fresh: ON`. Nesse modo, workstream disponível executa
`--fresh`: mantém mesmo workstream e memória, mas inicia sessão nova do
Codex/Claude/outro harness. Em linha `[em uso]`, `l`/`Enter` pede confirmação,
encerra e sincroniza execução atual e só abre sessão Fresh após sucesso. Falha
volta à lista sem iniciar processo duplicado. `Fresh: OFF` retoma sessão nativa
existente e mantém linhas em uso bloqueadas. Seleção permanece na mesma linha ao
alternar. Novo workstream ignora toggle porque já começa com sessão nova.

Runs `expired` já estão encerradas pelo AI Memory; não existe sessão viva para
finalizar. Fresh pode iniciar próxima sessão, mas não recupera transcript que
nunca foi sincronizado antes da expiração.

`x` pede confirmação com nome e agente, finaliza execução e retorna à lista.
`prefix+Backspace` executa mesma finalização e só fecha workspace depois do
sucesso. Falha mantém workspace aberto com erro. Cancelar confirmação de `x` não
altera processo, pane, banco ou layout.

Confirmações `[y/N]` respondem com uma tecla, sem Enter: `y`/`Y` confirma,
`n`/`N` cancela e `Esc` cancela. Outras teclas e combinações de terminal são
ignoradas, e entrada por pipe continua aceitando uma linha.

### Ações de pane

`prefix+f` mantém a Action `Restart AI Agent Fresh`: finaliza a run certificada e
reinicia o mesmo harness com `--fresh`. `prefix+a` abre `Trocar agente`: lista os
mesmos harnesses do seletor com o agente atual marcado `(atual)`, tecla `f`
alterna `Fresh: OFF/ON` (padrão OFF) e `Enter` confirma; escolher o agente atual
ou `q`/`Esc` cancela. Ao trocar com run ativa, plugin pede confirmação (`y`
confirma, `n`/`Esc` cancela), encerra a run com o mesmo fluxo fail-closed e
inicia o alvo no pane do agente preservando
`editor_pane_id`, workspace e escopo AI Memory. Sem run ativa mas com registro no
workspace, o alvo inicia direto. Com `Fresh: OFF`, o AI Memory retoma a sessão
nativa do harness alvo ou injeta o histórico portável do workstream; `Fresh: ON`
força sessão nova.

`prefix+m` abre a paleta com os comandos de pane habilitados (`Restart AI Agent
Fresh` e `Trocar agente`), reaproveitando o contexto do pane original. A paleta
não tem flag própria: lista somente comandos habilitados e mostra mensagem quando
nenhum está ativo. `switch_agent_action.enabled = false` esconde o item, remove o
binding `prefix+a` e faz a Action recusar execução.

Retomada executa `ai-memory run --workspace <workspace> --project <project>
--workstream <nome> [--fresh] <agente>`. Criação usa mesmos argumentos de escopo
com `--new <nome>`. Agente escolhido vale para
novo, retomada e Fresh, inclusive troca após encerramento confirmado de run ativa.
`--agent` define seleção inicial; sem argumento, configuração decide. Plugin não
encaminha argumentos nativos nem `--yolo`.

Antes de relançar, o plugin confere com `ai-memory workstreams --json` se o nome
ainda é selecionável no checkout. A identidade da workstream inclui o remote Git;
se ela mudou durante a sessão (por exemplo, o agente adicionou `origin`), o nome
antigo passa a responder 404 e o plugin recria a workstream com `--new` no mesmo
pane, avisando no popup — em vez de encerrar o agente e deixar o pane sem
processo. Se a listagem oficial não responder (CLI ou servidor indisponível), o
plugin avisa no popup e relança com o comando registrado, preservando o
comportamento anterior.

Layout reproduz `hdl`: topo 85%, terminal inferior 15%, editor 70% do topo e
agente 30%. Painel original inicia `nvim .`; painel direito recebe
`HERDR_AGENT=<agente>`; foco permanece no editor.

### Ciclo de vida

Plugin registra launches feitos por ele, vinculando workstream, checkout,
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
outro workspace, erro informa ID e comando para focá-lo. Processo ausente é
tratado como lease obsoleto pela identidade oficial da run e checkout atual,
mesmo quando registro local antigo não existe.

Se `Ctrl-C` encerrar o agente mas deixar o wrapper e lease ativos, launch ainda
registrado permite recuperar estado: plugin valida argv, checkout, pane,
ancestralidade e PID, finaliza sessão nativa exata pelo ID e só então sinaliza
grupo órfão. Processo foreground atual do shell não recebe interrupção. Sem
registro, recuperação continua fail-closed.

Herdr 0.8 expõe hook oficial pós-evento `workspace.closed`. Plugin usa hook
somente como recuperação de lease depois do teardown feito pelo próprio Herdr.
Hook não é encerramento gracioso e não importa transcript. Fechar/desanexar
janela e `Super+W` não emitem `workspace.closed`; portanto não acionam recovery.

Limitação Herdr: hook é posterior ao fechamento. Herdr já aplica sua sequência
HUP → TERM → KILL aos runtimes; hook não pode adiar ou vetar fechamento para dar
prazo adicional ao wrapper. Encerramento realmente gracioso fica disponível no
`x`, enquanto pane ainda existe. Hook pós-fechamento apenas confirma que processo
sumiu e libera lease; se processo persistir, falha fechado em vez de sinalizar
alvo não verificável.

Após reinício completo, o Herdr restaura somente workspaces, panes, diretórios e
layout; processos arbitrários não sobrevivem. O hook oficial `startup` do plugin
reconcilia os launches registrados depois dessa restauração. Ele só executa
`nvim .` e `ai-memory run --workstream ... <agente>` quando os panes esperados
existem no mesmo workspace/checkout e estão comprovadamente em um shell ocioso.
Antes de retomar, lease ativo cujo PID local já desapareceu é cancelado pela API
oficial do AI Memory. Em detach/reattach e live handoff, processos vivos tornam a
reconciliação um no-op. Registros antigos sem `editor_pane_id` são migrados pela
relação espacial do layout `hdl` (painel à esquerda do agente).

### Integração Codex opcional

AI Memory funciona sem integração Herdr↔Codex. `HERDR_AGENT` identifica painel;
integração oficial apenas melhora estados e notificações `idle`, `working` e
`blocked`:

```bash
herdr integration install codex
```

Consulte [AI Memory dentro do Herdr](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#running-inside-herdr).
Plugin não instala integração automaticamente.

### Segurança e compatibilidade

- SQLite abre com URI `mode=ro` e `PRAGMA query_only`.
- Schema esperado é validado antes da consulta; mudança incompatível falha explicitamente.
- Consultas usam parâmetros e nenhuma instrução mutável.
- Nome novo precisa corresponder a `^[a-z0-9][a-z0-9._-]{0,63}$` e ser único no checkout.
- Run fica desabilitado somente quando `state = active` e lease ainda não expirou.
- Toda liberação usa endpoint HTTP oficial do AI Memory; não existe `UPDATE` ou
  `DELETE` no código do plugin.
- URL e bearer usam primeiro ambiente `AI_MEMORY_*`, depois `config.toml` ao lado
  do data dir correspondente ao SQLite configurado. Na v2, bearer também pode
  vir de `<data-dir>/auth-token`, com precedência menor e sem aparecer no argv.
- Preflight valida todos os executáveis, config e banco antes de mudar layout.
- Falha pré-processo fecha apenas panes criados pelo plugin, em ordem reversa.

SQLite de workstreams continua interface interna somente para leitura e seleção.
A listagem oficial `ai-memory workstreams --json` confirma se o nome registrado
ainda é selecionável antes de relançar. Ela não inclui estado/identidade da run
ativa exigidos pelo encerramento fail-closed; descoberta e encerramento continuam
usando SQLite somente leitura e o endpoint oficial de cancelamento.

### Upgrade para AI Memory 2

AI Memory migra wiki 1.x automaticamente no primeiro `serve` da v2, depois de
criar e verificar backup completo. Plugin não escreve wiki e não participa dessa
migração. Após upgrade, atualize hooks dos agentes usados pelo Herdr; isso também
move bearer de hooks para arquivos privados da v2:

```bash
ai-memory install-hooks --agent codex --apply
ai-memory install-hooks --agent claude-code --apply
```

Confira `ai-memory status` antes de abrir seletor. Banco v2 mantém colunas de
managed workstreams consumidas em modo somente leitura pelo plugin.

### Limites

Actions de pane `Restart AI Agent Fresh`, `Trocar agente` e a paleta de comandos
reutilizam o pane original e não encaminham argumentos nativos nem `--yolo`. A
paleta lista apenas comandos habilitados de pane. Runs abertas antes da versão
0.2.0 não possuem registro de provenance e são recusadas pelo encerramento manual
até terminarem ou expirarem normalmente.

## Contributing

Valide mudanças com comando único do projeto:

```bash
python3 scripts/run_tests.py
```

Para verificar bytecode dos módulos e entrypoints:

```bash
python3 -m compileall -q src bin scripts
```

Testes usam `unittest`, SQLite temporário e processos simulados. Nunca escrevem
no banco real nem iniciam agente.

Testes end-to-end são opt-in e separados: usam Herdr e AI Memory reais em
imagem Docker com versões pinadas (ou `--sandbox native`). Veja
[docs/e2e.md](docs/e2e.md).

Projeto distribuído sob [licença MIT](LICENSE).
