# serverzomboid

Servidor dedicado de **Project Zomboid (Build 42, 42.23.0)** em Docker, com 8 GB de RAM e um pacote de mods da Steam Workshop resolvido, baixado e verificado contra o servidor de verdade.

- Imagem: [`ghcr.io/meshi-team/project-zomboid-server`](https://github.com/meshi-team/project-zomboid-server)
- Memória: `SERVER_MEMORY=8g` (heap da JVM) + `mem_limit: 10g` no container
- Portas: `16261/udp` e `16262/udp` (jogo), `27015/tcp` só em `127.0.0.1` (RCON)
- **198 Mod IDs ativos** (164 itens da Workshop) — 1 mod removido por quebra, ver abaixo

## Estrutura

```
docker-compose.yml            # serviço zomboid-server (env_file: .env + config/mods.env)
.env.example                  # modelo de configuração (copie para .env e troque as senhas)
config/mods.env               # GERADO: MODS= e WORKSHOP_ITEMS= (não editar à mão)
mods/mods.requested.list      # lista original dos 199 Mod IDs pedidos
mods/mods.list                # lista ativa (199 - removidos)
mods/manifest.json            # resolução Mod ID -> item da Workshop (+ evidência)
mods/overrides.json           # ajustes manuais com justificativa
mods/removed.json             # mods removidos por quebra + motivo
mods/verification.md|json     # resultado de scripts/verify_mods.py
scripts/resolve_mods.py       # resolve Mod IDs (Workshop + Steam API + plysken) e gera config/mods.env
scripts/verify_mods.py        # confere mod.info baixados, dependências e o log do servidor
data/                         # volume: saves, .ini, logs (não versionado)
workshop/                     # volume: itens da Workshop baixados (não versionado)
```

## Como usar

```bash
cp .env.example .env            # e troque ADMIN_PASSWORD / RCON_PASSWORD
docker compose up -d            # primeira subida baixa o servidor e os itens da Workshop (lento)
docker compose logs -f zomboid-server
```

Entrar no jogo: `127.0.0.1:16261` (ou IP da máquina). Admin em `ADMIN_USERNAME`.

Console de admin (RCON local):

```bash
docker run --rm --network host itzg/rcon-cli -a 127.0.0.1:27015 -p "$RCON_PASSWORD"
```

> Depois de mudar `config/mods.env`: `docker compose down && docker compose up -d`
> (recriar em cima de um container rodando deixou o serviço em estado `Dead` neste host).

## Mods

`mods/mods.requested.list` traz os 199 Mod IDs pedidos. `scripts/resolve_mods.py` procura cada
um na Steam Workshop (busca pública), lê a descrição do item via
`ISteamRemoteStorage/GetPublishedFileDetails`, cruza com o catálogo público plysken.com e só
aceita o par quando o item declara `Mod ID: <id>`. Itens que trazem vários mods
(ex.: `HBVCEFb42`/`HBTacReload`/`HBAmmoCraft`, `BackpackSystemB42`/`BladesmithSystemB42`/
`ItemSpawnBlocker`/`ModernFirearmsSystem*`) satisfazem todos os IDs que declaram.

```bash
python3 scripts/resolve_mods.py all    # busca + descrições + plysken + manifest + mods.env (cache em .cache/)
python3 scripts/resolve_mods.py env    # reescreve config/mods.env a partir de manifest.json
python3 scripts/verify_mods.py         # confere mod.info baixados, requires e log do servidor
```

### Mod removido por quebra

| Mod ID | Item | Motivo |
|---|---|---|
| `ArcheryNexus` | 3617854007 — *Archery Nexus* | `PZXmlParserException` / `FileNotFoundException` em `media/AnimSets/player/aim/aim.xml`: o mod só publica a pasta `42.16` e, no 42.23.0, o arquivo não existe — a exceção é lançada no boot (`AnimNode.Parse > Exception thrown`). Existe um *Archery Nexus [Fixed] (B42)* (3731579266) da comunidade, não incluído porque não estava na lista pedida. |

Detalhes e evidências: [`mods/removed.json`](mods/removed.json).

### Observações do log (não fatais, mantidos)

- `ModernFirearmsSystem` (`Escape from Kentucky4215`): `ISPlace3DItemCursor_Fix.lua` referencia
  `ISPlace3DItemCursor.render` no servidor (classe de cliente) → erro de Lua no boot, sem
  efeito em servidor dedicado.
- Propriedades de tile não resolvidas (`IsVerticalPipe`, `IsDrainPipe`, `IsGutterPipe` —
  FunctionalGutters; `SweatWorkz*` — SweatWorkz; `TunaRackPiece`/`TunaERPiece` — Tuna racks;
  `FlatTextureOffset`): `IsoPropertyTypeNotFoundException` registradas no boot.
- Strings de tradução com `% f` / flags inválidas em tooltips de sandbox
  (`Sandbox_ExplosivesOptions_FireDamageMultiplier_tooltip`,
  `Sandbox_ModernFirearmsSystemDamageSandbox_FirearmDamage_tooltip`).
- `ExcavationIndoorPatch` declara `require=\Excavation` (maiúscula) enquanto o mod `excavation`
  é minúsculo — no log **não** houve aviso de `required mod ... not found`, então o jogo casou.

Verificação completa: [`mods/verification.md`](mods/verification.md).

## Migrar um mundo de um servidor antigo

O script `scripts/migrate_legacy.py` traz a progressão de um servidor antigo (nativo ou de
outro container) para este `data/`:

```bash
docker compose down                                  # servidor parado
python3 scripts/migrate_legacy.py --src /caminho/para/Zomboid --old-name servertest          # dry-run
python3 scripts/migrate_legacy.py --src /caminho/para/Zomboid --old-name servertest --apply  # copia
docker compose up -d
```

Ele copia (renomeando para o `SERVER_NAME` deste projeto):

| Origem (servidor antigo) | Destino |
|---|---|
| `Saves/Multiplayer/<antigo>/` | `data/Saves/Multiplayer/serverzomboid/` |
| `Server/<antigo>.ini` | `data/Server/serverzomboid.ini` |
| `Server/<antigo>_SandboxVars.lua` | `data/Server/serverzomboid_SandboxVars.lua` |
| `Server/<antigo>_spawnregions.lua` / `_spawnpoints.lua` | idem com o nome novo |
| `db/<antigo>.db` | `data/db/serverzomboid.db` (contas/whitelist) |

Antes de copiar, ele lista o que existe, compara `Mods=`/`WorkshopItems=` do `.ini` antigo
com `config/mods.env` e faz backup do `data/` em `backups/pre-migracao-<data>.tar.gz`.

Requisitos para o mundo abrir:

- **Mesmo build**: mundo de Build 41 não abre em Build 42 (formato de save mudou). O servidor aqui roda 42.23.0.
- **Mesmo conjunto de mods**: itens/veículos/tiles de mods somem (ou quebram) se o mod sair;
  se o `.ini` antigo tinha mods diferentes, troque `mods/mods.list` pela `Mods=` antiga e rode
  `python3 scripts/resolve_mods.py resolve && python3 scripts/resolve_mods.py env`.
- `SERVER_NAME` do `.env` define o nome do perfil: o script já renomeia tudo para ele.
- O entrypoint reescreve as chaves controladas por variáveis de ambiente do `.ini`
  (`Public`, `MaxPlayers`, `Mods`, `WorkshopItems`, ...); o resto do `.ini` antigo é preservado.
