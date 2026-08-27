# Herdr AI Memory

Plugin Linux para selecionar workstreams do [AI Memory](https://github.com/akitaonrails/ai-memory) dentro do checkout atual e abrir layout de trabalho no [Herdr](https://herdr.dev/).

## Requisitos

- Linux
- Herdr 0.8.0+
- Python 3.11+
- AI Memory 1.32.2
- fzf 0.74+
- Neovim
- harness escolhido no `PATH` (`codex` por padrão)

Runtime Python usa somente biblioteca padrão.

## Instalação local

```bash
git clone https://github.com/MarlonPassos-git/herdr-ai-memory.git
cd herdr-ai-memory
python3 scripts/install-local
```

Instalador:

- vincula checkout com `herdr plugin link` e deixa plugin habilitado;
- cria `$(herdr plugin config-dir marlonpassos.herdr-ai-memory)/config.toml` somente se ausente;
- cria `~/.local/bin/herdr-ai-memory` e `~/.local/bin/herdr-ai-memory-picker` somente quando caminhos estão livres ou já apontam para entrypoints corretos;
- não instala nem atualiza AI Memory e não altera configuração Omarchy, `prefix+c` ou `hdl`.

Config padrão:

```toml
database_path = "/home/marlonpassos/.local/share/ai-memory/db/memory.sqlite"
```

Para outra conta Linux, ajuste caminho no config após instalação.

## Uso

Execute dentro de painel Herdr:

```bash
herdr-ai-memory
herdr-ai-memory --agent claude
```

Launcher abre popup modal 80% × 70%. Workstreams pertencentes a outros worktrees/checkouts ficam ocultos.

Modo normal:

- `j`/`k`: navegar
- `l`/`Enter`: abrir
- `h`/`q`: cancelar
- `n`: novo workstream
- `/`: busca

Na busca, caracteres filtram normalmente e `Esc` retorna ao modo normal.

Retomada executa `ai-memory run --workstream <nome> <agente>`. Criação executa `ai-memory run --new <nome> <agente>`. V1 não encaminha argumentos nativos nem `--yolo`.

Layout reproduz `hdl`: topo 85%, terminal inferior 15%, editor 70% do topo e agente 30%. Painel original inicia `nvim .`; painel direito recebe `HERDR_AGENT=<agente>`; foco permanece no editor.

## Integração Codex opcional

AI Memory funciona sem integração Herdr↔Codex. `HERDR_AGENT` identifica painel; integração oficial apenas melhora estados e notificações `idle`, `working` e `blocked`:

```bash
herdr integration install codex
```

Consulte [AI Memory dentro do Herdr](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#running-inside-herdr). Plugin não instala integração automaticamente.

## Segurança e compatibilidade

- SQLite abre com URI `mode=ro` e `PRAGMA query_only`.
- Schema esperado é validado antes da consulta; mudança incompatível falha explicitamente.
- Consultas usam parâmetros e nenhuma instrução mutável.
- Nome novo precisa corresponder a `^[a-z0-9][a-z0-9._-]{0,63}$` e ser único no checkout.
- Run fica desabilitado somente quando `state = active` e lease ainda não expirou.
- Preflight valida todos os executáveis, config e banco antes de mudar layout.
- Falha pré-processo fecha apenas panes criados pelo plugin, em ordem reversa.

SQLite de workstreams é interface interna do AI Memory. Versão futura deve preferir endpoint/comando oficial quando disponível.

## Desenvolvimento

```bash
python3 scripts/run_tests.py
python3 -m compileall -q src bin scripts
```

Testes usam `unittest`, SQLite temporário e processos simulados. Nunca escrevem no banco real nem iniciam agente.

Auditoria da exceção única usada na instalação local de AI Memory 1.32.2 está em [`docs/dependency-audit-ai-memory-1.32.2.json`](docs/dependency-audit-ai-memory-1.32.2.json).

## Limites da V1

Sem múltiplos checkouts simultâneos, múltiplos repositórios, seletor visual de agente, hotkey própria ou argumentos nativos. Licença MIT.
