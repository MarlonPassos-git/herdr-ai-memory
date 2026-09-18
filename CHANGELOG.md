# Changelog

Todas as mudanças notáveis deste projeto serão documentadas neste arquivo.

O formato segue [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), e este
projeto adere a [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.8.0] - 2026-09-18

### Added

- Seletor modal que filtra workstreams do AI Memory pelo checkout atual e abre o
  layout `hdl` (editor, agente e terminal) no Herdr.
- Retomada de sessões existentes ou início de sessão Fresh para Codex, Claude e
  outros harnesses suportados.
- Criação de worktree, branch e workspace Herdr para executar novos workstreams
  em paralelo, com retomada a partir de worktrees vinculadas.
- Encerramento fail-closed pelo seletor (`x`) e pelo atalho de fechamento
  (`prefix+Backspace`), validando processo, pane, workspace e lease antes de
  sinalizar e liberando a lease pela API oficial do AI Memory.
- Ações de pane `Restart AI Agent Fresh` (`prefix+f`) e `Trocar agente`
  (`prefix+a`), com confirmações de uma tecla e continuidade de sessão.
- Paleta de comandos de pane (`prefix+m`).
- Reidratação de panes e workstreams gerenciados após reboot, sem duplicar
  processos em detach/reattach ou live handoff.
- Banco SQLite somente leitura e mutações de lifecycle exclusivamente pela API
  oficial do AI Memory.
- Execução com Python e biblioteca padrão, sem dependências Python de terceiros.
