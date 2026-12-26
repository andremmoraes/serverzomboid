#!/usr/bin/env python3
"""Migra os dados de um servidor Project Zomboid antigo para este servidor Docker.

O que copia (renomeando o perfil para o SERVER_NAME deste projeto):
  Saves/Multiplayer/<antigo>/          -> data/Saves/Multiplayer/<novo>/
  Server/<antigo>.ini                  -> data/Server/<novo>.ini
  Server/<antigo>_SandboxVars.lua      -> data/Server/<novo>_SandboxVars.lua
  Server/<antigo>_spawnregions.lua     -> data/Server/<novo>_spawnregions.lua   (se existir)
  Server/<antigo>_spawnpoints.lua      -> data/Server/<novo>_spawnpoints.lua    (se existir)
  db/<antigo>.db                       -> data/db/<novo>.db

Antes de copiar, compara a lista de mods do servidor antigo (Mods=/WorkshopItems= do .ini
antigo) com a deste projeto (config/mods.env) e mostra as diferenças — mundo gerado com
outro conjunto de mods costuma perder conteúdo ou nem abrir.

Uso:
  # só mostra o que encontrou e as diferenças (não altera nada)
  python3 scripts/migrate_legacy.py --src ~/caminho/para/Zomboid --old-name servertest

  # aplica (exige o container parado: docker compose down)
  python3 scripts/migrate_legacy.py --src ~/caminho/para/Zomboid --old-name servertest --apply

  # se --old-name não for dado, tenta detectar o único perfil em Saves/Multiplayer
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import shutil
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")  # pode ser trocado com --data-dir
ENV = os.path.join(ROOT, ".env")
MODS_ENV = os.path.join(ROOT, "config", "mods.env")


def read_env(path):
    out = {}
    if not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def split_ini_list(value):
    """`\\(69charger;\\damnlib)` -> ['69charger','damnlib']."""
    items = []
    for raw in (value or "").split(";"):
        item = raw.strip().lstrip("\\").strip()
        if item:
            items.append(item)
    return items


def ini_value(ini_text, key):
    m = re.search(rf"^{re.escape(key)}=(.*)$", ini_text, re.MULTILINE)
    return m.group(1).strip() if m else ""


def detect_old_name(src):
    saves = os.path.join(src, "Saves", "Multiplayer")
    if not os.path.isdir(saves):
        return None
    candidates = [d for d in os.listdir(saves) if os.path.isdir(os.path.join(saves, d))]
    if len(candidates) == 1:
        return candidates[0]
    return candidates


def backup_targets(targets):
    backups = os.path.join(ROOT, "backups")
    os.makedirs(backups, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    tar_path = os.path.join(backups, f"pre-migracao-{stamp}.tar.gz")
    with tarfile.open(tar_path, "w:gz") as tf:
        for t in targets:
            if os.path.exists(t):
                tf.add(t, arcname=os.path.relpath(t, ROOT))
    return tar_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="pasta Zomboid do servidor antigo")
    ap.add_argument("--old-name", default="", help="nome do perfil antigo (Saves/Multiplayer/<nome>)")
    ap.add_argument("--apply", action="store_true", help="copia de fato (padrão: dry-run)")
    ap.add_argument("--data-dir", default="", help="pasta data/ de destino (padrão: ./data do projeto)")
    args = ap.parse_args()

    global DATA
    if args.data_dir:
        DATA = os.path.abspath(os.path.expanduser(args.data_dir))

    src = os.path.expanduser(args.src)
    if not os.path.isdir(src):
        sys.exit(f"origem não encontrada: {src}")

    new_name = read_env(ENV).get("SERVER_NAME", "serverzomboid")
    old_name = args.old_name
    if not old_name:
        cand = detect_old_name(src)
        if isinstance(cand, list):
            sys.exit(
                "escolha o perfil antigo com --old-name; encontrados: " + ", ".join(cand or [])
            )
        old_name = cand or new_name
    print(f"perfil antigo: {old_name}  ->  perfil novo: {new_name}")

    plan = []  # (src, dst, is_dir)
    save_src = os.path.join(src, "Saves", "Multiplayer", old_name)
    plan.append((save_src, os.path.join(DATA, "Saves", "Multiplayer", new_name), True))

    ini_src = os.path.join(src, "Server", old_name + ".ini")
    if os.path.exists(ini_src):
        plan.append((ini_src, os.path.join(DATA, "Server", new_name + ".ini"), False))
    else:
        print(f"AVISO: não encontrei {ini_src} (configurações/mods do servidor antigo)")

    sb_src = os.path.join(src, "Server", old_name + "_SandboxVars.lua")
    if os.path.exists(sb_src):
        plan.append(
            (sb_src, os.path.join(DATA, "Server", new_name + "_SandboxVars.lua"), False)
        )
    else:
        print(f"AVISO: não encontrei {sb_src} (opções de sandbox)")

    for suffix in ("_spawnregions.lua", "_spawnpoints.lua"):
        opt = os.path.join(src, "Server", old_name + suffix)
        if os.path.exists(opt):
            plan.append((opt, os.path.join(DATA, "Server", new_name + suffix), False))

    db_src = os.path.join(src, "db", old_name + ".db")
    if os.path.exists(db_src):
        plan.append((db_src, os.path.join(DATA, "db", new_name + ".db"), False))
    else:
        print(f"AVISO: não encontrei {db_src} (contas/whitelist não serão migradas)")

    print("\nArquivos/pastas:")
    for s, d, _ in plan:
        mark = "ok " if os.path.exists(s) else "FALTA"
        print(f"  [{mark}] {os.path.relpath(s, src)} -> {os.path.relpath(d, ROOT)}")

    # --- comparação de mods -------------------------------------------------
    ini_src = os.path.join(src, "Server", old_name + ".ini")
    if os.path.exists(ini_src):
        txt = open(ini_src, encoding="utf-8", errors="replace").read()
        old_mods = split_ini_list(ini_value(txt, "Mods"))
        old_workshop = split_ini_list(ini_value(txt, "WorkshopItems"))
        cur = read_env(MODS_ENV)
        new_mods = split_ini_list(cur.get("MODS", "").replace("\\", ""))
        new_workshop = split_ini_list(cur.get("WORKSHOP_ITEMS", ""))

        only_old = sorted(set(old_mods) - set(new_mods))
        only_new = sorted(set(new_mods) - set(old_mods))
        print(f"\nMods no .ini antigo: {len(old_mods)} | mods neste projeto: {len(new_mods)}")
        print(f"Itens da Workshop antigos: {len(old_workshop)} | atuais: {len(new_workshop)}")
        if only_old:
            print(f"\nSó no servidor antigo ({len(only_old)}) — o mundo pode depender deles:")
            for m in only_old:
                print("  -", m)
        if only_new:
            print(f"\nSó no servidor novo ({len(only_new)}) — não existiam no mundo antigo:")
            for m in only_new[:60]:
                print("  -", m)
            if len(only_new) > 60:
                print(f"  ... e mais {len(only_new) - 60}")
        if not only_old and not only_new:
            print("\nListas de mods idênticas — mundo compatível com a configuração atual.")
        else:
            print(
                "\nPara o mundo abrir sem surpresa, o conjunto de mods precisa ser o mesmo.\n"
                "Caminho recomendado: usar a lista antiga como fonte (mods/mods.list) e rodar\n"
                "  python3 scripts/resolve_mods.py resolve && python3 scripts/resolve_mods.py env"
            )

    # --- cópia --------------------------------------------------------------
    if not args.apply:
        print("\n(dry-run) nada foi alterado. Rode de novo com --apply após `docker compose down`.")
        return

    targets = [os.path.join(DATA, "Saves"), os.path.join(DATA, "Server"), os.path.join(DATA, "db")]
    tar_path = backup_targets(targets)
    print(f"\nbackup do data atual: {os.path.relpath(tar_path, ROOT)}")
    for s, d, is_dir in plan:
        if not os.path.exists(s):
            continue
        os.makedirs(os.path.dirname(d), exist_ok=True)
        if os.path.exists(d):
            if os.path.isdir(d):
                shutil.rmtree(d)
            else:
                os.remove(d)
        if is_dir:
            shutil.copytree(s, d)
        else:
            shutil.copy2(s, d)
        print(f"copiado -> {os.path.relpath(d, ROOT)}")
    print("\npronto. Suba com: docker compose up -d")


if __name__ == "__main__":
    main()
