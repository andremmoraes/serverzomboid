#!/usr/bin/env python3
"""Resolve Project Zomboid mod IDs (mods/mods.list) to Steam Workshop item IDs.

Strategy (all public, no API key):
  1. Steam Community Workshop text search for every requested mod ID.
  2. Steam Web API `ISteamRemoteStorage/GetPublishedFileDetails` (POST, 100 ids per
     call) for every candidate, which returns the full item description.
  3. A candidate only counts as a match when its description declares
     `Mod ID: <requested id>` (Build 42 convention). Items that ship several mods
     satisfy each id they declare.

All HTTP responses are cached in .cache/ so re-runs are cheap.

Usage:
  python3 scripts/resolve_mods.py fetch     # Workshop search pages
  python3 scripts/resolve_mods.py details   # GetPublishedFileDetails for candidates
  python3 scripts/resolve_mods.py resolve   # write mods/manifest.json
  python3 scripts/resolve_mods.py all       # fetch + details + resolve
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, ".cache", "steam")
STEAM = os.path.join(ROOT, ".cache")
MODS_LIST = os.path.join(ROOT, "mods", "mods.list")
MANIFEST = os.path.join(ROOT, "mods", "manifest.json")
OVERRIDES = os.path.join(ROOT, "mods", "overrides.json")
DETAILS = os.path.join(STEAM, "pfdetails.json")
APPID = 108600
MAX_CANDIDATES = 8
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36"
)

S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})


def cache_path(url: str) -> str:
    return os.path.join(CACHE, hashlib.sha256(url.encode()).hexdigest()[:24] + ".html")


def fetch(url: str, force: bool = False, polite: float = 0.5) -> str:
    p = cache_path(url)
    if os.path.exists(p) and not force and os.path.getsize(p) > 1000:
        with open(p, encoding="utf-8", errors="ignore") as f:
            return f.read()
    last = None
    for attempt in range(6):
        try:
            r = S.get(url, timeout=30)
            if r.status_code == 200:
                os.makedirs(CACHE, exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(r.text)
                time.sleep(polite)
                return r.text
            last = f"HTTP {r.status_code}"
            if r.status_code == 429:
                time.sleep(30 * (attempt + 1))
                continue
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed {url}: {last}")


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def unescape_deep(val: str, levels: int = 4) -> str:
    for _ in range(levels):
        try:
            nxt = json.loads('"' + val + '"')
        except Exception:  # noqa: BLE001
            break
        if nxt == val:
            break
        val = nxt
    return val


def load_mod_list():
    with open(MODS_LIST, encoding="utf-8") as f:
        return [l.strip() for l in f if l.strip() and not l.startswith("#")]


# ------------------------------------------------------------------ workshop search


def search_url(mod_id: str, page: int = 1) -> str:
    q = urllib.parse.quote(mod_id)
    page_part = f"&p={page}" if page > 1 else ""
    return (
        f"https://steamcommunity.com/workshop/browse/?appid={APPID}&searchtext={q}"
        f"&browsesort=textsearch&section=readytouseitems&num_per_page=30{page_part}"
    )


def parse_results(html: str):
    out = []
    txt = html.replace('\\"', '"')
    for chunk in txt.split('{"publishedfileid":"')[1:]:
        wid = chunk.split('"', 1)[0]
        if not wid.isdigit():
            continue
        item = {"workshop_id": wid}
        m = re.search(
            r'"title":"(.*?)","short_description":"(.*?)","workshop_accepted"', chunk, re.S
        )
        if m:
            item["title"] = unescape_deep(m.group(1))
            item["short_description"] = unescape_deep(m.group(2))
        else:
            item["title"] = ""
            item["short_description"] = ""
        m = re.search(r'"time_updated":(\d+)', chunk)
        item["time_updated"] = int(m.group(1)) if m else None
        m = re.search(r'"file_size":"(\d+)"', chunk)
        item["file_size"] = int(m.group(1)) if m else 0
        m = re.search(r'"subscriptions":(\d+)', chunk)
        item["subscriptions"] = int(m.group(1)) if m else 0
        m = re.search(r'"tags":\[(.*?)\],"content_descriptorids"', chunk, re.S)
        item["tags"] = (
            [unescape_deep(t) for t in re.findall(r'"tag":"(.*?)"', m.group(1))] if m else []
        )
        out.append(item)
    return out


def cmd_fetch():
    mods = load_mod_list()

    def one(m):
        try:
            return fetch(search_url(m), polite=0.5) and None
        except Exception as e:  # noqa: BLE001
            return f"FAIL {m}: {e}"

    with ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(one, mods):
            if res:
                print(res, flush=True)
    print("search pages cached")


def candidate_lists():
    """Ranked Workshop candidates per requested mod ID (from cached searches)."""
    out = {}
    for mod_id in load_mod_list():
        try:
            html = fetch(search_url(mod_id))
        except Exception:  # noqa: BLE001
            out[mod_id] = []
            continue
        cands = parse_results(html)
        nm = norm(mod_id)
        nm2 = norm(re.sub(r"(b42|41|42)$", "", mod_id, flags=re.I))
        scored = []
        for c in cands:
            t = norm(c["title"])
            d = norm(c["short_description"])
            b42 = any("42" in (tag or "") for tag in c["tags"])
            score = 0
            if nm in d:
                score += 60
            if t == nm:
                score += 100
            elif nm in t:
                score += 80
            elif nm2 and len(nm2) >= 4 and nm2 in t:
                score += 65
            elif nm2 and len(nm2) >= 4 and nm2 in d:
                score += 35
            if any("ranslation" in (tag or "") for tag in c["tags"]):
                score -= 30
            if b42:
                score += 12
            if c["subscriptions"] > 5000:
                score += 4
            if score > 0:
                scored.append((score, c))
        scored.sort(key=lambda x: -x[0])
        out[mod_id] = [c for _, c in scored[:MAX_CANDIDATES]]
    return out


# ------------------------------------------------------------------ Steam file details


def load_details():
    if os.path.exists(DETAILS):
        with open(DETAILS, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_details(d):
    os.makedirs(STEAM, exist_ok=True)
    with open(DETAILS, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=0, ensure_ascii=False)


def fetch_details(ids):
    """Bulk GetPublishedFileDetails for a list of workshop ids. Returns dict id -> record."""
    out = {}
    ids = [i for i in ids]
    for i in range(0, len(ids), 100):
        batch = ids[i : i + 100]
        data = [("itemcount", str(len(batch)))]
        data += [(f"publishedfileids[{n}]", wid) for n, wid in enumerate(batch)]
        for attempt in range(5):
            try:
                r = S.post(
                    "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/",
                    data=data,
                    timeout=40,
                )
                r.raise_for_status()
                payload = r.json()
                for item in payload.get("response", {}).get("publishedfiledetails", []):
                    wid = str(item.get("publishedfileid"))
                    out[wid] = {
                        "workshop_id": wid,
                        "title": item.get("title", ""),
                        "description": item.get("description", ""),
                        "file_size": int(item.get("file_size") or 0),
                        "time_updated": item.get("time_updated"),
                        "subscriptions": item.get("subscriptions"),
                        "visibility": item.get("visibility"),
                        "result": item.get("result"),
                    }
                break
            except Exception as e:  # noqa: BLE001
                print(f"detail batch {i // 100} attempt {attempt}: {e}", flush=True)
                time.sleep(5 * (attempt + 1))
        time.sleep(0.6)
    return out


BBCODE = re.compile(r"\[/?(?:b|i|u|h1|h2|h3|url|quote|code|list|\*|img)(?:=[^\]]*)?\]")


def declared_mod_ids(description: str):
    """Mod IDs declared by a Workshop item description (`Mod ID: xxx` lines).

    Build 42 mod IDs may contain spaces and brackets (e.g. `[B42] Tatrapan`), so we
    take the rest of the line, strip BBCode tags and expand `A / B` alternatives.
    """
    out = []
    for line in description.replace("\r", "").split("\n"):
        m = re.search(r"Mod\s*ID\s*:?\s*(.+)$", line, re.I)
        if not m:
            continue
        raw = m.group(1)
        raw = BBCODE.sub(" ", raw)
        raw = re.sub(r"\[/?[a-z0-9*]+\]", " ", raw)
        for part in re.split(r"\s*/\s*", raw):
            part = part.strip().strip(".,;")
            if not part or len(part) > 64:
                continue
            if part.lower() in {"is", "in", "the", "here", "of", "and"}:
                continue
            if part not in out:
                out.append(part)
    return out


def cmd_details():
    cand_map = candidate_lists()
    wanted = []
    seen = set()
    for cands in cand_map.values():
        for c in cands:
            if c["workshop_id"] not in seen:
                seen.add(c["workshop_id"])
                wanted.append(c["workshop_id"])
    have = load_details()
    missing = [w for w in wanted if w not in have]
    print(f"candidates: {len(wanted)}, already cached: {len(have)}, to fetch: {len(missing)}")
    if missing:
        have.update(fetch_details(missing))
        save_details(have)
    print(f"details cached: {len(have)}")


def load_overrides():
    if os.path.exists(OVERRIDES):
        with open(OVERRIDES, encoding="utf-8") as f:
            return json.load(f)
    return {}


def cmd_resolve():
    cand_map = candidate_lists()
    have = load_details()
    overrides = load_overrides()
    manifest = {}
    for mod_id in load_mod_list():
        nm = norm(mod_id)
        if mod_id in overrides:
            ov = overrides[mod_id]
            manifest[mod_id] = {
                "mod_id": mod_id,
                "status": "matched",
                "workshop_id": ov["workshop_id"],
                "title": ov.get("title", ""),
                "declared_mod_ids": ov.get("declared_mod_ids", []),
                "file_size": 0,
                "tags": [],
                "time_updated": None,
                "subscriptions": None,
                "via": "override",
                "evidence": ov.get("evidence", ""),
                "needs_download_verification": ov.get("needs_download_verification", False),
            }
            continue
        tried = []
        best = None
        for c in cand_map.get(mod_id, []):
            wid = c["workshop_id"]
            det = have.get(wid)
            if not det:
                continue
            declared = declared_mod_ids(det.get("description", ""))
            tried.append(
                {
                    "workshop_id": wid,
                    "title": det.get("title") or c["title"],
                    "declared": declared,
                }
            )
            if any(norm(d) == nm for d in declared):
                best = {
                    "mod_id": mod_id,
                    "status": "matched",
                    "workshop_id": wid,
                    "title": det.get("title") or c["title"],
                    "declared_mod_ids": declared,
                    "file_size": c["file_size"] or det.get("file_size") or 0,
                    "tags": c["tags"],
                    "time_updated": c["time_updated"],
                    "subscriptions": c["subscriptions"],
                }
                break
        if not best:
            # global fallback: any cached Workshop item whose description declares this id
            for wid, det in have.items():
                declared = declared_mod_ids(det.get("description", ""))
                if any(norm(d) == nm for d in declared):
                    best = {
                        "mod_id": mod_id,
                        "status": "matched",
                        "workshop_id": wid,
                        "title": det.get("title", ""),
                        "declared_mod_ids": declared,
                        "file_size": det.get("file_size") or 0,
                        "tags": [],
                        "time_updated": det.get("time_updated"),
                        "subscriptions": det.get("subscriptions"),
                        "via": "global-scan",
                    }
                    break
        if best:
            manifest[mod_id] = best
        else:
            # fall back: item sharing a similar declared id (variant / bundle)
            near = None
            for t in tried:
                for d in t["declared"]:
                    if len(norm(d)) >= 5 and (nm in norm(d) or norm(d) in nm):
                        near = {**t, "declared_match": d}
                        break
                if near:
                    break
            manifest[mod_id] = {
                "mod_id": mod_id,
                "status": "unresolved",
                "tried": tried[:MAX_CANDIDATES],
                "near": near,
            }
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    print(Counter(v["status"] for v in manifest.values()))


def build_env():
    """Build MODS / WORKSHOP_ITEMS env values from mods/manifest.json."""
    with open(MANIFEST, encoding="utf-8") as f:
        manifest = json.load(f)
    mods = []
    workshops = []
    excluded = []
    for mod_id in load_mod_list():
        e = manifest.get(mod_id)
        if not e or e.get("status") != "matched":
            excluded.append((mod_id, "sem item da Workshop"))
            continue
        mods.append(mod_id)
        wid = e["workshop_id"]
        if wid not in workshops:
            workshops.append(wid)
    return mods, workshops, excluded


def cmd_env():
    mods, workshops, excluded = build_env()
    lines = [
        "# Gerado por scripts/resolve_mods.py env — não editar à mão.",
        "# Lido pelo docker-compose (env_file) e aplicado nas linhas Mods= / WorkshopItems= do .ini do servidor.",
        "MODS=" + ";".join(mods),
        "WORKSHOP_ITEMS=" + ";".join(workshops),
    ]
    os.makedirs(os.path.join(ROOT, "config"), exist_ok=True)
    out = os.path.join(ROOT, "config", "mods.env")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"{len(mods)} mods ativos, {len(workshops)} itens da Workshop, {len(excluded)} excluídos -> {out}")
    for m, why in excluded:
        print(f"  EXCLUÍDO {m}: {why}")


def cmd_all():
    cmd_fetch()
    cmd_details()
    cmd_resolve()


if __name__ == "__main__":
    cmds = {
        "fetch": cmd_fetch,
        "details": cmd_details,
        "resolve": cmd_resolve,
        "env": cmd_env,
        "all": cmd_all,
    }
    cmds[sys.argv[1] if len(sys.argv) > 1 else "resolve"]()
