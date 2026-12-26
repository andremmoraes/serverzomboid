# serverzomboid

Servidor dedicado de **Project Zomboid (Build 42)** em Docker, com 8 GB de RAM e um pacote de 199 mods da Steam Workshop (170 itens) resolvido e validado.

- Imagem: [`ghcr.io/meshi-team/project-zomboid-server`](https://github.com/meshi-team/project-zomboid-server)
- Memória: `SERVER_MEMORY=8g` (heap da JVM; `mem_limit: 10g` no container)
- Portas: `16261/udp` e `16262/udp` (jogo), `27015/tcp` só em `127.0.0.1` (RCON)
- Build 42 estável (branch pública atual do Steam)

## Estrutura

```
docker-compose.yml          # serviço zomboid-server (env_file: .env + config/mods.env)
.env.example                # modelo de configuração (copie para .env e troque as senhas)
config/mods.env             # GERADO: MODS= e WORKSHOP_ITEMS= (não editar à mão)
mods/mods.list              # lista original dos 199 Mod IDs pedidos
mods/manifest.json           # resolução Mod ID -> item da Workshop (+ evidência)
mods/overrides.json          # ajustes manuais com justificativa (itens sem "Mod ID:" na descrição)
scripts/resolve_mods.py     # busca na Workshop, confere "Mod ID:" e gera config/mods.env
scripts/verify_mods.py      # confere os mod.info baixados + log do servidor
data/                       # volume: saves, servertest.ini, logs (não versionado)
workshop/                   # volume: itens da Workshop baixados (não versionado)
```

## Como usar

```bash
cp .env.example .env            # e troque ADMIN_PASSWORD / RCON_PASSWORD
docker compose up -d            # primeira subida baixa servidor + 170 itens da Workshop (lento)
docker compose logs -f zomboid-server
```

Entrar no jogo: `127.0.0.1:16261` (ou IP da máquina), usuário admin definido em `ADMIN_USERNAME`.

Console de admin (RCON local):

```bash
docker run --rm --network host itzg/rcon-cli -a 127.0.0.1:27015 -p "$RCON_PASSWORD"
```

## Mods

`mods/mods.list` lista os 199 Mod IDs pedidos. `scripts/resolve_mods.py` procura cada um na
Steam Workshop (busca pública), baixa a descrição do item via `ISteamRemoteStorage/GetPublishedFileDetails`
e só aceita o par quando a descrição declara `Mod ID: <id>`. Itens que trazem vários mods
(ex.: `HBVCEFb42`, `HBTacReload`, `HBAmmoCraft`) satisfazem todos os IDs que declaram.

```bash
python3 scripts/resolve_mods.py all    # busca + descrições + manifest (usa cache em .cache/)
python3 scripts/resolve_mods.py env    # reescreve config/mods.env a partir de manifest.json
python3 scripts/verify_mods.py         # confere mod.info baixados e log do servidor
```

Resultado da verificação e a lista de mods removidos por quebra: ver
[`mods/verification.md`](mods/verification.md).
