# Configuração

O plugin lê `config.toml` do diretório retornado por
`herdr plugin config-dir marlonpassos.herdr-ai-memory`. O instalador local cria
o arquivo com os valores padrão quando ele não existe.

## Arquivo completo

```toml
database_path = "/home/marlonpassos/.local/share/ai-memory/db/memory.sqlite"

[agent_selector]
default = "codex"
auto_detect = true

[restart_fresh_action]
enabled = true

[switch_agent_action]
enabled = true
```

### `database_path`

Caminho do SQLite do AI Memory usado para listar workstreams. O plugin abre o
banco em modo somente leitura; ajuste o caminho para outra conta Linux após a
instalação.

### `[agent_selector]`

- `default`: agente inicial do seletor (`codex` por padrão). O `--agent` da
  linha de comando sobrepõe este valor.
- `auto_detect = true`: oferece somente agentes suportados cujo executável está
  no `PATH`.
- `agents = ["codex", "claude"]`: allowlist e ordem manual. Exige os executáveis
  instalados e que o `default` pertença à lista.

Aliases aceitos são normalizados para os nomes oficiais do AI Memory.

### `[restart_fresh_action]` e `[switch_agent_action]`

`enabled = false` remove o binding gerenciado (`prefix+f` ou `prefix+a`) e faz a
Action recusar execução; no caso do switch, o item também some da paleta. O
Herdr plugin v1 mantém as Actions declaradas no manifesto visíveis mesmo quando
o recurso está desativado.

## Atalhos do Herdr

Os bindings `prefix+f`, `prefix+a` e `prefix+m` são gerenciados pelo instalador
local em `~/.config/herdr/config.toml`, em blocos marcados
`herdr-ai-memory`. Sugestões de configuração manual:

| Atalho | Comando |
|---|---|
| `prefix+c` | `herdr-ai-memory` |
| `prefix+Backspace` | `herdr-ai-memory-close-workspace` |

## Ambiente

URL e bearer do AI Memory usam primeiro variáveis de ambiente `AI_MEMORY_*`
(por exemplo, `AI_MEMORY_SERVER_URL`), depois o `config.toml` ao lado do data
dir. Na v2, o bearer também pode vir de `<data-dir>/auth-token`, com precedência
menor. Detalhes de segurança em
[CONTRIBUTING.md](../CONTRIBUTING.md#segurança-e-compatibilidade).
