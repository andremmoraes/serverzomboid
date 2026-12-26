#!/usr/bin/env python3
"""Verify the downloaded Workshop mods against mods/mods.list.

Reads every `mod.info` under workshop/content/108600 and answers:
  * every requested Mod ID exists on disk? (missing = quebra garantida)
  * which Workshop items shipped no mod.info at all?
  * do the active mods' `require=` dependencies resolve inside the active set?
  * which mods declare `versionMax` below the running server version?

Writes mods/verification.json and mods/verification.md.
"""
from __future__ import annotations

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSHOP = os.path.join(ROOT, "workshop", "content", "108600")
MODS_LIST = os.path.join(ROOT, "mods", "mods.list")
MANIFEST = os.path.join(ROOT, "mods", "manifest.json")
OUT_JSON = os.path.join(ROOT, "mods", "verification.json")
OUT_MD = os.path.join(ROOT, "mods", "verification.md")
LOGS = os.path.join(ROOT, "data", "logs")


def parse_mod_info(path: str):
    data = {"id": None, "name": None, "require": [], "versionMax": None}
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip().lower()
                v = v.strip()
                if k == "id" and not data["id"]:
                    data["id"] = v
                elif k == "name" and not data["name"]:
                    data["name"] = v
                elif k == "require":
                    data["require"].append(v)
                elif k in ("versionmax", "version_max"):
                    data["versionMax"] = v
    except OSError:
        pass
    return data


def scan():
    """mod id -> list of entries found on disk."""
    found = {}
    if not os.path.isdir(WORKSHOP):
        return found
    for dirpath, _dirs, files in os.walk(WORKSHOP):
        if "mod.info" not in files:
            continue
        path = os.path.join(dirpath, "mod.info")
        info = parse_mod_info(path)
        if not info["id"]:
            continue
        wid = os.path.relpath(path, WORKSHOP).split(os.sep)[0]
        found.setdefault(info["id"], []).append(
            {
                "workshop_id": wid,
                "folder": os.path.basename(dirpath),
                "path": os.path.relpath(dirpath, ROOT),
                "name": info["name"],
                "require": info["require"],
                "versionMax": info["versionMax"],
            }
        )
    return found


def server_version():
    """Best-effort: read the running server version from the newest log."""
    if not os.path.isdir(LOGS):
        return None
    logs = sorted(
        (os.path.join(LOGS, f) for f in os.listdir(LOGS) if f.endswith(".txt")),
        key=lambda p: os.path.getmtime(p),
        reverse=True,
    )
    for p in logs[:4]:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                head = f.read(20000)
        except OSError:
            continue
        m = re.search(r"version=(\d+\.\d+\.\d+(?:\.\d+)?)", head)
        if m:
            return m.group(1)
    return None


def vtuple(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def main():
    with open(MODS_LIST, encoding="utf-8") as f:
        requested = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    with open(MANIFEST, encoding="utf-8") as f:
        manifest = json.load(f)

    found = scan()
    sv = server_version()

    missing = [m for m in requested if m not in found]
    items_downloaded = set()
    for entries in found.values():
        for e in entries:
            items_downloaded.add(e["workshop_id"])
    expected_items = sorted({e["workshop_id"] for e in manifest.values() if e.get("workshop_id")})
    items_without_modinfo = [w for w in expected_items if w not in items_downloaded]
    # workshop ids that declare the mod id but differ from what manifest points to
    mismatch = []
    for m in requested:
        e = manifest.get(m)
        if not e or not e.get("workshop_id"):
            continue
        if m in found and e["workshop_id"] not in {x["workshop_id"] for x in found[m]}:
            mismatch.append(
                {
                    "mod_id": m,
                    "manifest_item": e["workshop_id"],
                    "downloaded_items": sorted({x["workshop_id"] for x in found[m]}),
                }
            )

    active = set(requested)
    unmet = []
    for m in requested:
        for e in found.get(m, []):
            for req in e["require"]:
                # require may be `modid` or `modid >= 1.0`
                rid = re.split(r"[<>=!\s]", req.strip())[0]
                if rid and rid not in active and rid not in ("true", "false"):
                    unmet.append({"mod_id": m, "requires": rid, "item": e["workshop_id"]})
    too_new = []
    if sv:
        for m in requested:
            for e in found.get(m, []):
                if e["versionMax"] and vtuple(e["versionMax"]) < vtuple(sv):
                    too_new.append(
                        {"mod_id": m, "versionMax": e["versionMax"], "server": sv, "item": e["workshop_id"]}
                    )

    report = {
        "server_version": sv,
        "requested": len(requested),
        "found": len(requested) - len(missing),
        "missing": missing,
        "workshop_items_expected": len(expected_items),
        "workshop_items_downloaded": len(items_downloaded),
        "items_without_modinfo": items_without_modinfo,
        "manifest_mismatch": mismatch,
        "unmet_requirements": unmet,
        "version_max_below_server": too_new,
        "duplicated_ids": {k: v for k, v in found.items() if len(v) > 1},
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)

    lines = [
        "# Verificação dos mods",
        "",
        f"- Versão do servidor: `{sv or 'desconhecida'}`",
        f"- Mod IDs pedidos: **{report['requested']}**",
        f"- Encontrados no disco (mod.info): **{report['found']}**",
        f"- Itens da Workshop esperados/baixados: **{report['workshop_items_expected']}** / **{report['workshop_items_downloaded']}**",
        "",
        "## Mods ausentes (não existem nos itens baixados)",
        "",
    ]
    lines += [f"- `{m}`" for m in missing] or ["- nenhum"]
    lines += ["", "## Itens da Workshop sem nenhum mod.info", ""]
    lines += [f"- `{w}`" for w in items_without_modinfo] or ["- nenhum"]
    lines += ["", "## Dependências não satisfeitas (`require=`)", ""]
    lines += [f"- `{u['mod_id']}` exige `{u['requires']}` (item {u['item']})" for u in unmet] or ["- nenhuma"]
    lines += ["", "## Mods com `versionMax` abaixo do servidor", ""]
    lines += [
        f"- `{t['mod_id']}` versionMax {t['versionMax']} < servidor {t['server']}" for t in too_new
    ] or ["- nenhum"]
    lines += ["", "## Mod IDs duplicados em mais de um local", ""]
    lines += [f"- `{k}`: {[e['path'] for e in v]}" for k, v in report["duplicated_ids"].items()] or ["- nenhum"]
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("\n".join(lines))


if __name__ == "__main__":
    main()
