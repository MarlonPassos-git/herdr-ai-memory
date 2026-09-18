# Herdr AI Memory

Plugin Herdr que abre workstreams do AI Memory no checkout atual.

## Fronteiras do projeto

- Python 3.11+ e biblioteca padrão apenas; não adicione dependências de
  terceiros.
- `herdr-plugin.toml` é o contrato com o Herdr; mudanças no manifesto exigem
  atualização de `__tests__/manifest.integration.spec.py`.
- O SQLite de workstreams é somente leitura; mutações de lifecycle passam pela
  API HTTP oficial do AI Memory.
- Encerramento é fail-closed: nunca relaxe validações de processo, pane,
  workspace e lease.

## Comandos

```bash
python3 scripts/run_tests.py        # suíte completa (unittest)
python3 -m compileall -q src bin scripts
python3 scripts/run_e2e.py list     # E2E opt-in (Docker ou --sandbox native)
```

## Verificação

- Rode `python3 scripts/run_tests.py` após mudanças em `src/`, `scripts/` ou no
  manifesto.
- Mudanças de comportamento de pane ou lifecycle exigem teste unitário ou de
  integração em `__tests__/`.
- E2E não roda na suíte normal; veja [docs/e2e.md](docs/e2e.md).

## Restrições

- Versão sincronizada em `herdr-plugin.toml`,
  `src/herdr_ai_memory/__init__.py`, badge do README e `CHANGELOG.md`.
- Texto para o usuário em português; identificadores, docstrings e commits em
  inglês.
- Guia de contribuição e internals em [CONTRIBUTING.md](CONTRIBUTING.md);
  comandos em [docs/comandos.md](docs/comandos.md) e configuração em
  [docs/configuracao.md](docs/configuracao.md).
