# Comandos e atalhos

`prefix` usa valor configurado no Herdr. Exemplo: com `prefix = "ctrl+space"`,
`prefix+f` significa `Ctrl+Space` e depois `f`.

## Atalhos

| Atalho | Origem | Ação |
|---|---|---|
| `prefix+f` | Instalado pelo plugin quando `restart_fresh_action.enabled = true` | Confirma, adota/finaliza a run certificada do workspace e reinicia seu agente Fresh no pane original |
| `prefix+c` | Configuração manual sugerida | Abre launcher `herdr-ai-memory` |
| `prefix+Backspace` | Configuração manual sugerida | Executa `herdr-ai-memory-close-workspace` |

## Comandos públicos

| Comando | Finalidade |
|---|---|
| `herdr-ai-memory` | Abre seletor com agente padrão configurado |
| `herdr-ai-memory --agent claude` | Abre seletor com agente inicial explícito |
| `herdr-ai-memory-close-workspace` | Finaliza run gerenciada e fecha workspace após sucesso |
| `python3 scripts/install-local` | Instala plugin local, entrypoints e binding gerenciado |
| `python3 scripts/install-local refresh` | Reaplica instalação e configuração sem duplicar artefatos |
| `python3 scripts/install-local repair` | Repara links e binding gerenciados |
| `python3 scripts/install-local uninstall` | Remove somente links e binding gerenciados e desvincula plugin local |
| `python3 scripts/run_tests.py` | Executa suíte completa do projeto |

Configuração do recurso:

```toml
[restart_fresh_action]
enabled = true
```

Com `false`, instalador remove binding gerenciado e Action recusa execução. Herdr
plugin v1 mantém Actions declaradas no manifesto visíveis mesmo quando recurso
está desativado.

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
| `herdr-ai-memory-restart-fresh-action` | Plugin Action `restart-codex-fresh` |
| `herdr-ai-memory-restart-fresh-confirm` | Popup modal de confirmação Fresh |
