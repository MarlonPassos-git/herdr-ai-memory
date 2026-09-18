# Comandos e atalhos

`prefix` usa valor configurado no Herdr. Exemplo: com `prefix = "ctrl+space"`,
`prefix+f` significa `Ctrl+Space` e depois `f`.

Os seletores usam teclas no estilo Vim: `j`/`k` navegam, `l` abre, `h`/`q`
cancelam e `/` busca.

## Atalhos

| Atalho | Origem | Ação |
|---|---|---|
| `prefix+f` | Instalado pelo plugin quando `restart_fresh_action.enabled = true` | Confirma, adota/finaliza a run certificada do workspace e reinicia seu agente Fresh no pane original |
| `prefix+a` | Instalado pelo plugin quando `switch_agent_action.enabled = true` | Lista harnesses disponíveis, encerra a run certificada e inicia o alvo no mesmo pane |
| `prefix+m` | Instalado pelo plugin | Abre a paleta com os comandos de pane habilitados |
| `prefix+c` | Configuração manual sugerida | Abre launcher `herdr-ai-memory` |
| `prefix+Backspace` | Configuração manual sugerida | Executa `herdr-ai-memory-close-workspace` |

## Instalação

| Comando | Finalidade |
|---|---|
| `herdr plugin install MarlonPassos-git/herdr-ai-memory` | Instala a versão publicada pelo marketplace do Herdr |
| `python3 scripts/install-local` | Instala plugin local, entrypoints e bindings gerenciados |
| `python3 scripts/install-local refresh` | Reaplica instalação e configuração sem duplicar artefatos |
| `python3 scripts/install-local repair` | Repara links e bindings gerenciados |
| `python3 scripts/install-local uninstall` | Remove somente links e bindings gerenciados e desvincula plugin local |

## Comandos públicos

| Comando | Finalidade |
|---|---|
| `herdr-ai-memory` | Abre seletor com agente padrão configurado |
| `herdr-ai-memory --agent claude` | Abre seletor com agente inicial explícito |
| `herdr-ai-memory-close-workspace` | Finaliza run gerenciada e fecha workspace após sucesso |
| `python3 scripts/run_tests.py` | Executa suíte completa do projeto |
| `python3 scripts/run_e2e.py {list,build,<cenário>}` | Executa cenários E2E com Herdr e AI Memory reais em Docker (ver `docs/e2e.md`) |
| `python3 scripts/run_e2e.py <cenário> --sandbox native` | Executa os mesmos cenários sem Docker, com os binários do host |

## Seletor de trabalho

| Tecla | Ação |
|---|---|
| `j`/`k` | Navegar na lista |
| `l`/`Enter` | Abrir |
| `a` | Escolher agente disponível |
| `f` | Alternar `Fresh: OFF/ON` |
| `w` | Alternar criação no checkout atual ou em nova worktree |
| `x` | Encerrar execução da linha `[em uso]` |
| `h`/`q` | Cancelar |
| `n` | Novo workstream |
| `/` | Busca |

O cabeçalho mostra o agente atual. `a` abre uma segunda lista sem perder linha ou
estado Fresh; cancelar mantém o agente anterior. Na busca, caracteres filtram
normalmente e `Esc` retorna ao modo normal.

O picker inicia com `Fresh: ON`. Nesse modo, um workstream disponível executa
`--fresh`: mantém o mesmo workstream e a memória, mas inicia uma sessão nova do
Codex/Claude/outro harness. Em linha `[em uso]`, `l`/`Enter` pede confirmação,
encerra e sincroniza a execução atual e só abre a sessão Fresh após sucesso.
Falha volta à lista sem iniciar processo duplicado. `Fresh: OFF` retoma a sessão
nativa existente e mantém linhas em uso bloqueadas. A seleção permanece na mesma
linha ao alternar. Novo workstream ignora o toggle porque já começa com sessão
nova.

Runs `expired` já estão encerradas pelo AI Memory; não existe sessão viva para
finalizar. Fresh pode iniciar a próxima sessão, mas não recupera transcript que
nunca foi sincronizado antes da expiração.

`x` pede confirmação com nome e agente, finaliza a execução e retorna à lista.
`prefix+Backspace` executa a mesma finalização e só fecha o workspace depois do
sucesso. Falha mantém o workspace aberto com erro. Cancelar a confirmação de `x`
não altera processo, pane, banco ou layout.

`Worktree: ON` vale somente para `Novo workstream`; os detalhes estão em
[Criação em worktree](#criação-em-worktree).

## Seletor de agente

| Tecla | Ação |
|---|---|
| `a` | Abre lista de agentes disponíveis no `PATH` |
| `j`/`k` | Navega na lista |
| `Enter` | Confirma agente |
| `q`/`Esc` | Cancela e mantém agente atual |

`agents = ["codex", "claude", "opencode"]` define allowlist e ordem manual.
Aliases aceitos são normalizados para nomes oficiais do AI Memory. Agentes sem
executável correspondente no `PATH` não aparecem. `--agent` precisa pertencer à
allowlist configurada e estar disponível.

## Criação em worktree

`Worktree: ON` vale somente para `Novo workstream`. Após informar o nome do
workstream, o seletor sugere o mesmo nome para a branch; Enter aceita a sugestão
ou o texto digitado escolhe outra branch válida (pode conter segmentos como
`fix/login`, desde que `git check-ref-format --branch` aceite). O Herdr cria o
checkout a partir de `HEAD` em seu `worktrees.directory`, abre o workspace sem
roubar foco, o plugin monta o layout e só então foca o novo workspace.
Workstream e branch podem ter nomes diferentes. Workstreams existentes não são
movidos.

Falha após o Herdr criar a worktree preserva checkout/workspace para inspeção; o
plugin não remove branch nem executa remoção forçada automaticamente. Alterações
não commitadas do checkout de origem não entram na worktree, cuja base padrão é o
`HEAD` atual.

O picker também lista workstreams salvos nas worktrees vinculadas. O checkout
aparece entre colchetes; abrir linha remota reutiliza a worktree pelo caminho
existente.

Hooks de cada agente devem usar `repo-root` para linked worktrees compartilharem
o mesmo projeto AI Memory:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
```

## Ações de pane

### Restart AI Agent Fresh

`prefix+f` mantém a Action `Restart AI Agent Fresh`: finaliza a run certificada e
reinicia o mesmo harness com `--fresh`.

### Trocar agente

`prefix+a` abre lista com os mesmos harnesses do seletor (`agent_selector`), com o
agente atual marcado `(atual)`. `f` alterna `Fresh: OFF/ON` (padrão OFF), `Enter`
confirma, escolher o agente atual cancela e `q`/`Esc` cancela. Trocar para outro
harness pede confirmação quando existe run ativa, encerra a run certificada e
inicia o alvo no mesmo pane. Sem run ativa mas com registro no workspace, inicia
o alvo direto. Com `Fresh: OFF`, o AI Memory retoma a sessão nativa do harness
alvo ou injeta o histórico portável do workstream; `Fresh: ON` força sessão nova.

### Paleta de comandos

`prefix+m` abre a paleta com os comandos de pane habilitados. `Enter` executa e
`q`/`Esc` cancela. A paleta não tem flag própria: lista somente comandos
habilitados e mostra mensagem quando nenhum está ativo.

## Confirmações

Prompt `[y/N]` responde com uma tecla, sem Enter: `y`/`Y` confirma, `n`/`N`
cancela e `Esc` cancela. Outras teclas e combinações de terminal são ignoradas.
Entrada por pipe continua aceitando uma linha `y`. Vale para as confirmações do
seletor (Fresh e `x`), do Restart AI Agent Fresh e da Troca de agente.

## Configuração

O arquivo `config.toml` do plugin (banco, agente, allowlist e toggles das
Actions) está documentado em [Configuração](configuracao.md), junto com os
atalhos do Herdr e a precedência de ambiente.

## Identidade do repositório e retomada

Workstreams nomeados pertencem a `(workspace, project, fingerprint do
repositório, fingerprint da worktree)`, e o fingerprint do repositório deriva dos
remotes Git. Se o remote mudar durante a sessão (por exemplo, o agente adiciona
`origin`), o nome antigo passa a responder 404 em `--workstream`. Antes de
relançar, Fresh e Trocar agente consultam `ai-memory workstreams --json` no
checkout; quando o nome não está mais selecionável, o plugin recria a workstream
com `--new` no mesmo pane e avisa no popup, em vez de encerrar o agente e deixar o
pane sem processo.

Retomada executa `ai-memory run --workspace <workspace> --project <project>
--workstream <nome> [--fresh] <agente>`. Criação usa os mesmos argumentos de
escopo com `--new <nome>`. O agente escolhido vale para novo, retomada e Fresh,
inclusive troca após encerramento confirmado de run ativa. `--agent` define a
seleção inicial; sem argumento, a configuração decide. O plugin não encaminha
argumentos nativos nem `--yolo`.

O layout reproduz `hdl`: topo 85%, terminal inferior 15%, editor 70% do topo e
agente 30%. O painel original inicia `nvim .`; o painel direito recebe
`HERDR_AGENT=<agente>`; o foco permanece no editor.

## Entrypoints internos

| Comando | Uso pelo Herdr |
|---|---|
| `herdr-ai-memory-picker` | Processo do popup do seletor |
| `herdr-ai-memory-workspace-closed` | Evento `workspace.closed` |
| `herdr-ai-memory-restore` | Hook `startup` que reidrata panes ociosos após reboot |
| `herdr-ai-memory-restart-fresh-action` | Plugin Action `restart-codex-fresh` |
| `herdr-ai-memory-restart-fresh-confirm` | Popup modal de confirmação Fresh |
| `herdr-ai-memory-switch-agent-action` | Plugin Action `switch-agent` |
| `herdr-ai-memory-switch-agent-confirm` | Popup de seleção e confirmação da troca de agente |
| `herdr-ai-memory-palette-action` | Plugin Action `command-palette` |
| `herdr-ai-memory-palette` | Processo do popup da paleta de comandos |
