<div align="center">
  <h1>Herdr AI Memory</h1>

  <p>Resolva várias features em paralelo com agentes diferentes compartilhando o mesmo contexto, com integração fácil com worktrees.</p>

  <p>
    <img alt="Version" src="https://img.shields.io/badge/version-0.8.0-2088FF" />
    <img alt="License" src="https://img.shields.io/badge/license-MIT-111111" />
  </p>
</div>

![Seletor de workstreams do Herdr AI Memory](docs/assets/picker.gif)

## Features

- Abre uma TUI com os workstreams do checkout atual: busca, navegação por teclado e confirmações.
- Navegação e ações no estilo Vim: `j`/`k`, `l`/`Enter`, `h`/`q` e `/` para buscar.
- Troca de agente no mesmo pane, mantendo o layout e a instância do Neovim aberta.
- Começa uma sessão nova do agente mantendo o workstream e a memória, com um comando de Fresh
  ([o que é Fresh?](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#first-managed-launch)).
- Cria worktree, branch e workspace Herdr para rodar vários workstreams em paralelo.
- Retoma sessões de Codex, Claude e outros harnesses, com histórico portável entre eles.
- Encerra runs somente depois de verificar o processo, liberando a lease com segurança.

## Requisitos

- Linux
- [Herdr](https://herdr.dev/) >= 0.8.0
- [Python](https://www.python.org/) >= 3.11
- [AI Memory](https://github.com/akitaonrails/ai-memory) >= 2.0.1
- [fzf](https://github.com/junegunn/fzf) >= 0.74
- [Neovim](https://neovim.io/)

> **Recomendado:** tenha o AI Memory já configurado no projeto (projeto, hooks e
> servidor ativos). O setup completo, do zero, está em
> [Full Setup](docs/full-setup.md).

## Instalação

<details>
<summary><strong>Via Herdr (recomendado)</strong></summary>

```bash
herdr plugin install MarlonPassos-git/herdr-ai-memory
```

O Herdr clona o checkout gerenciado e valida o manifesto do plugin.

</details>

<details>
<summary><strong>Via Git (desenvolvimento)</strong></summary>

```bash
git clone https://github.com/MarlonPassos-git/herdr-ai-memory.git
cd herdr-ai-memory
python3 scripts/install-local
```

O instalador vincula o checkout com `herdr plugin link`, cria o `config.toml` e
instala os entrypoints em `~/.local/bin`. Detalhes em
[CONTRIBUTING.md](CONTRIBUTING.md#instalador-local).

</details>

## Uso

Dentro de um painel Herdr:

```bash
herdr-ai-memory
```

O launcher abre um popup com os workstreams do checkout atual. Controles,
seleção de agente, Fresh e criação em worktree estão em
[Comandos e atalhos](docs/comandos.md).

## Roadmap

- [ ] Corrigir a reidratação do layout e dos workstreams após reboot.
- [ ] Repassar parâmetros nativos dos harnesses, incluindo o modo YOLO (`--yolo`).
- [ ] Aprofundar a integração com a CLI/API oficial do AI Memory.

## Integração com o agente

O plugin funciona sem integração, mas recomendamos ativar a integração do Herdr
com o seu agente (por exemplo, Codex) para ver os estados `idle`, `working` e
`blocked` no painel:

- [Integrações do Herdr](https://herdr.dev/docs/integrations/)
- [AI Memory dentro do Herdr](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#running-inside-herdr)

## Limites

Dá para fazer tudo manualmente com o CLI do AI Memory e do Herdr, mas são
muitos parâmetros para decorar — os atalhos e a TUI existem para deixar isso
rápido.

Actions de pane `Restart AI Agent Fresh`, `Trocar agente` e a paleta de comandos
reutilizam o pane original e não encaminham argumentos nativos nem `--yolo`. A
paleta lista apenas comandos habilitados de pane. Runs abertas antes da versão
0.2.0 não possuem registro de provenance e são recusadas pelo encerramento manual
até terminarem ou expirarem normalmente.

Encontrou outro problema? Abra uma
[issue](https://github.com/MarlonPassos-git/herdr-ai-memory/issues).

## Documentação

- [Full Setup](docs/full-setup.md)
- [Comandos e atalhos](docs/comandos.md)
- [Configuração](docs/configuracao.md)
- [Guia de contribuição](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## Contribuição

Sugestões e correções são bem-vindas; veja o
[guia de contribuição](CONTRIBUTING.md).

## Licença

Distribuído sob a [licença MIT](LICENSE).
