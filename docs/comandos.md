# Comandos e atalhos

`prefix` usa valor configurado no Herdr. Exemplo: com `prefix = "ctrl+space"`,
`prefix+f` significa `Ctrl+Space` e depois `f`.

## Atalhos

| Atalho | Origem | Ação |
|---|---|---|
| `prefix+f` | Instalado pelo plugin quando `restart_fresh_action.enabled = true` | Confirma, adota/finaliza a run certificada do workspace e reinicia seu agente Fresh no pane original |
| `prefix+a` | Instalado pelo plugin quando `switch_agent_action.enabled = true` | Lista harnesses disponíveis, encerra a run certificada e inicia o alvo no mesmo pane |
| `prefix+m` | Instalado pelo plugin | Abre a paleta com os comandos de pane habilitados |
| `prefix+c` | Configuração manual sugerida | Abre launcher `herdr-ai-memory` |
| `prefix+Backspace` | Configuração manual sugerida | Executa `herdr-ai-memory-close-workspace` |

## Comandos públicos

| Comando | Finalidade |
|---|---|
| `herdr-ai-memory` | Abre seletor com agente padrão configurado |
| `herdr-ai-memory --agent claude` | Abre seletor com agente inicial explícito |
| `herdr-ai-memory-close-workspace` | Finaliza run gerenciada e fecha workspace após sucesso |
| `python3 scripts/install-local` | Instala plugin local, entrypoints e bindings gerenciados |
| `python3 scripts/install-local refresh` | Reaplica instalação e configuração sem duplicar artefatos |
| `python3 scripts/install-local repair` | Repara links e bindings gerenciados |
| `python3 scripts/install-local uninstall` | Remove somente links e bindings gerenciados e desvincula plugin local |
| `python3 scripts/run_tests.py` | Executa suíte completa do projeto |
| `python3 scripts/run_e2e.py {list,build,<cenário>}` | Executa cenários E2E com Herdr e AI Memory reais em Docker (ver `docs/e2e.md`) |
| `python3 scripts/run_e2e.py <cenário> --sandbox native` | Executa os mesmos cenários sem Docker, com os binários do host |

Configuração do recurso:

```toml
[restart_fresh_action]
enabled = true

[switch_agent_action]
enabled = true
```

Com `restart_fresh_action` `false`, instalador remove o binding `prefix+f` e a
Action recusa execução. Com `switch_agent_action` `false`, remove `prefix+a`, a
paleta esconde o item e a Action recusa execução. Herdr plugin v1 mantém Actions
declaradas no manifesto visíveis mesmo quando o recurso está desativado.

## Trocar agente

`prefix+a` abre lista com os mesmos harnesses do seletor (`agent_selector`), com o
agente atual marcado `(atual)`. `f` alterna `Fresh: OFF/ON` (padrão OFF), `Enter`
confirma, escolher o agente atual cancela e `q`/`Esc` cancela. Trocar para outro
harness pede confirmação quando existe run ativa, encerra a run certificada e
inicia o alvo no mesmo pane. Sem run ativa mas com registro no workspace, inicia
o alvo direto. Com `Fresh: OFF`, o AI Memory retoma a sessão nativa do harness
alvo ou injeta o histórico portável do workstream; `Fresh: ON` força sessão nova.

## Confirmações

Prompt `[y/N]` responde com uma tecla, sem Enter: `y`/`Y` confirma, `n`/`N`
cancela e `Esc` cancela. Outras teclas e combinações de terminal são ignoradas.
Entrada por pipe continua aceitando uma linha `y`. Vale para as confirmações do
seletor (Fresh e `x`), do Restart AI Agent Fresh e da Troca de agente.

## Identidade do repositório e retomada

Workstreams nomeados pertencem a `(workspace, project, fingerprint do
repositório, fingerprint da worktree)`, e o fingerprint do repositório deriva dos
remotes Git. Se o remote mudar durante a sessão (por exemplo, o agente adiciona
`origin`), o nome antigo passa a responder 404 em `--workstream`. Antes de
relançar, Fresh e Trocar agente consultam `ai-memory workstreams --json` no
checkout; quando o nome não está mais selecionável, o plugin recria a workstream
com `--new` no mesmo pane e avisa no popup, em vez de encerrar o agente e deixar o
pane sem processo.

## Paleta de comandos

`prefix+m` abre a paleta com os comandos de pane habilitados. `Enter` executa e
`q`/`Esc` cancela. A paleta não tem flag própria: lista somente comandos
habilitados e mostra mensagem quando nenhum está ativo.

## Seletor de agente

| Tecla | Ação |
|---|---|
| `a` | Abre lista de agentes disponíveis no `PATH` |
| `j`/`k` | Navega na lista |
| `Enter` | Confirma agente |
| `q`/`Esc` | Cancela e mantém agente atual |

Configuração padrão:

```toml
[agent_selector]
default = "codex"
auto_detect = true
```

`agents = ["codex", "claude", "opencode"]` define allowlist e ordem manual.
Aliases aceitos são normalizados para nomes oficiais do AI Memory. Agentes sem
executável correspondente no `PATH` não aparecem. `--agent` precisa pertencer à
allowlist configurada e estar disponível.

## Criação em worktree

| Tecla | Ação |
|---|---|
| `w` | Alterna `Worktree: OFF/ON` sem perder linha, agente ou estado Fresh |
| `n` com Worktree OFF | Cria workstream no checkout atual |
| `n` com Worktree ON | Solicita workstream e branch, cria checkout/workspace e inicia agente nele |

Branch sugerida usa nome do workstream. Enter aceita; valor digitado pode conter
segmentos como `fix/login`, desde que `git check-ref-format --branch` aceite.
Base é `HEAD` do checkout atual. Recurso não move workstreams existentes.
Picker também lista workstreams salvos nas worktrees vinculadas. Checkout aparece
entre colchetes; abrir linha remota reutiliza worktree pelo caminho existente.

Hooks de cada agente devem usar `repo-root` para linked worktrees compartilharem
mesmo projeto AI Memory:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
```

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
