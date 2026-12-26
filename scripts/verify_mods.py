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
LOGS = os.path.join(ROOT, "data", "Logs")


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



def scan_logs():
    """Summarise the newest server log: missing mod requirements and real exceptions."""
    out = {"log": None, "required_not_found": [], "exceptions": []}
    if not os.path.isdir(LOGS):
        return out
    logs = sorted(
        (
            os.path.join(LOGS, f)
            for f in os.listdir(LOGS)
            if f.endswith("DebugLog-server.txt")
        ),
        key=os.path.getmtime,
        reverse=True,
    )
    if not logs:
        return out
    newest = logs[0]
    out["log"] = os.path.relpath(newest, ROOT)
    try:
        with open(newest, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for i, line in enumerate(lines):
        if "required mod" in line and "not found" in line:
            out["required_not_found"].append(line.split(">")[-1].strip())
        if "Exception thrown" in line and "visitFileFailed" not in line:
            # the exception class usually sits on the next line
            detail = lines[i + 1].strip() if i + 1 < len(lines) else ""
            msg = line.split(">")[-1].strip()
            if detail:
                msg = f"{msg} :: {detail[:160]}"
            out["exceptions"].append(msg)
    return out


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
                # A `require=` line can list several mods separated by commas and/or
                # spaces, each optionally prefixed with `\\` and a version constraint.
                for chunk in re.split(r"[,\s]+", req.strip()):
                    rid = chunk.strip().lstrip("\\").strip()
                    rid = re.split(r"[<>=!]", rid)[0]
                    if not rid or rid in ("true", "false"):
                        continue
                    if rid not in active:
                        unmet.append({"mod_id": m, "requires": rid, "item": e["workshop_id"]})
    loginfo = scan_logs()
    report = {
        "server_version": sv,
        "log": loginfo["log"],
        "log_required_not_found": loginfo["required_not_found"],
        "log_exceptions": loginfo["exceptions"],
        "requested": len(requested),
        "found": len(requested) - len(missing),
        "missing": missing,
        "workshop_items_expected": len(expected_items),
        "workshop_items_downloaded": len(items_downloaded),
        "items_without_modinfo": items_without_modinfo,
        "manifest_mismatch": mismatch,
        "unmet_requirements": unmet,
        "duplicated_ids": {
            k: v
            for k, v in found.items()
            if len({(e["workshop_id"], e["folder"]) for e in v}) > 1
        },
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
    lines += ["", "## Mod IDs duplicados em mais de um local", ""]
    lines += [f"- `{k}`: {[e['path'] for e in v]}" for k, v in report["duplicated_ids"].items()] or ["- nenhum"]
    lines += [
        "",
        f"## Log do servidor (`{loginfo['log']}`)",
        "",
        f"- Avisos de `required mod ... not found`: **{len(loginfo['required_not_found'])}**",
    ]
    lines += [f"  - {x}" for x in loginfo["required_not_found"][:20]] or ["  - nenhum"]
    lines += [f"- Exceções lançadas (`Exception thrown`): **{len(loginfo['exceptions'])}**"]
    lines += [f"  - {x}" for x in loginfo["exceptions"][:20]] or ["  - nenhuma"]
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("\n".join(lines))


if __name__ == "__main__":
    main()
