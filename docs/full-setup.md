# Full Setup

Guia para configurar AI Memory, Herdr e o plugin do zero. Para os comandos do
dia a dia, veja [Comandos e atalhos](comandos.md); para o arquivo de
configuração do plugin, veja [Configuração](configuracao.md).

## 1. AI Memory

O plugin não substitui o AI Memory: ele lista e retoma workstreams que já
existem no projeto. Configure o AI Memory primeiro, seguindo o
[README do projeto](https://github.com/akitaonrails/ai-memory).

```bash
ai-memory init          # inicializa o data dir
ai-memory status        # confere versão, banco e caminhos
```

Instale os hooks dos agentes que você usa. Com `--project-strategy repo-root`,
linked worktrees compartilham o mesmo projeto:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
ai-memory install-hooks --agent claude-code --apply --project-strategy repo-root
```

O jeito recomendado de iniciar um harness é `ai-memory run`, que instala os
hooks automaticamente na primeira execução e mantém a continuidade entre
harnesses. Veja
[workstreams gerenciados](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md).

## 2. Herdr

1. Instale o Herdr: [herdr.dev/docs/install](https://herdr.dev/docs/install/).
2. Instale a integração com o seu agente para ter estados `idle`, `working` e
   `blocked` no painel:

```bash
herdr integration install codex
herdr integration install claude
```

Veja [Integrações do Herdr](https://herdr.dev/docs/integrations/) e
[AI Memory dentro do Herdr](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#running-inside-herdr).

## 3. Plugin

```bash
herdr plugin install MarlonPassos-git/herdr-ai-memory
```

O Herdr clona o checkout gerenciado e valida o manifesto. Para desenvolver a
partir do código, veja o
[guia de contribuição](../CONTRIBUTING.md#instalador-local).

## 4. Atalhos

O instalador local registra `prefix+f`, `prefix+a` e `prefix+m` em
`~/.config/herdr/config.toml`. Sugestões de configuração manual:

| Atalho | Comando |
|---|---|
| `prefix+c` | `herdr-ai-memory` |
| `prefix+Backspace` | `herdr-ai-memory-close-workspace` |

Detalhes em [Configuração](configuracao.md#atalhos-do-herdr).

## 5. Primeiro uso

Dentro de um painel Herdr:

```bash
herdr-ai-memory
```

- `n` cria um workstream no checkout atual (ou em nova worktree com `w`).
- `l`/`Enter` retoma a sessão do agente ou inicia Fresh.
- `a` troca o agente e `f` alterna Fresh.

O layout `hdl` abre editor (`nvim .`), agente e terminal. Veja
[Comandos e atalhos](comandos.md).

## 6. Diagnóstico

```bash
ai-memory status
herdr plugin config-dir marlonpassos.herdr-ai-memory
herdr plugin log list --plugin marlonpassos.herdr-ai-memory
```

Se o seletor não listar nada, confirme que o AI Memory tem workstreams no
checkout (`ai-memory workstreams --json`) e que o `database_path` do
`config.toml` aponta para o banco certo.

## Referências

- [AI Memory](https://github.com/akitaonrails/ai-memory) e
  [managed workstreams](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md)
- [Herdr: plugins](https://herdr.dev/docs/plugins/) e
  [integrações](https://herdr.dev/docs/integrations/)
- [Comandos e atalhos](comandos.md) e [Configuração](configuracao.md)
