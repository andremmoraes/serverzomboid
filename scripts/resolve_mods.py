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
PLYSKEN = os.path.join(STEAM, "plysken.json")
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


PLYSKEN_ID_URL = "https://plysken.com/en/modids/{q}"


def plysken_modids(mod_id: str):
    """Catalogue from plysken.com: [(workshop_id, subscribers)] most subscribed first."""
    q = urllib.parse.quote(mod_id, safe="")
    html = fetch(PLYSKEN_ID_URL.format(q=q), polite=0.7)
    rows = re.findall(
        r'<a class="mtitle" href="/en/mods/(\d+)">(.*?)</a>.*?<td class="num r"[^>]*>([\d,]+)</td>',
        html,
        re.S,
    )
    rows = [(title, wid, subs) for wid, title, subs in rows]
    out = []
    seen = set()
    for _title, wid, subs in rows:
        if wid in seen:
            continue
        seen.add(wid)
        out.append((wid, int(subs.replace(",", "") or 0)))
    return out


def load_plysken():
    if os.path.exists(PLYSKEN):
        with open(PLYSKEN, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_plysken(d):
    os.makedirs(STEAM, exist_ok=True)
    with open(PLYSKEN, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=0, ensure_ascii=False)


def cmd_plysken():
    store = load_plysken()
    mods = load_mod_list()
    todo = [m for m in mods if m not in store]

    def one(m):
        try:
            store[m] = plysken_modids(m)
            return None
        except Exception as e:  # noqa: BLE001
            return f"FAIL {m}: {e}"

    with ThreadPoolExecutor(max_workers=3) as ex:
        for res in ex.map(one, todo):
            if res:
                print(res, flush=True)
    save_plysken(store)
    print(f"plysken: {len([m for m in mods if m in store])}/{len(mods)} mod ids mapeados")
    # make sure the description of the top candidates is cached
    have = load_details()
    wanted = []
    for rows in store.values():
        for wid, _subs in rows[:5]:
            if str(wid) not in have and str(wid) not in wanted:
                wanted.append(str(wid))
    if wanted:
        print(f"baixando descricoes de {len(wanted)} itens citados pelo plysken")
        have.update(fetch_details(wanted))
        save_details(have)


PACK_HINTS = re.compile(r"(modpack|mod pack|pack|collection|cole[cç][aã]o|自用|自用包|server|for server|mega)", re.I)


def _item_score(mod_id: str, det: dict, plysken_rank: int | None = None) -> float:
    """Score a Workshop item as the canonical source of a Mod ID.

    Signals: subscriber count (log), plysken catalogue position, how many Mod IDs
    the item declares (packs are penalised), title similarity, size and B41-only
    markers.
    """
    import math

    declared = declared_mod_ids(det.get("description", ""))
    n = max(len(declared), 1)
    subs = det.get("subscriptions") or 0
    score = 100.0
    score += 20.0 * math.log10(subs + 1)  # 3M subs ~ +130, 2k subs ~ +66
    if plysken_rank is not None:
        score += {0: 25.0, 1: 15.0, 2: 8.0, 3: 5.0}.get(plysken_rank, 0.0)
    if n <= 2:
        pass
    elif n <= 5:
        score -= 12
    elif n <= 12:
        score -= 40
    else:
        score -= 100
    title = det.get("title", "") or ""
    nm = norm(mod_id)
    tn = norm(title)
    if tn == nm:
        score += 25
    elif nm and len(nm) > 3 and (nm in tn or (tn and tn in nm)):
        score += 15
    if PACK_HINTS.search(title):
        score -= 30
    if re.search(r"(only for b41|\[b41\]|b41 only|j?ogo b41|b41\.78)", title, re.I):
        score -= 60
    size = det.get("file_size") or 0
    if size > 3_000_000_000:
        score -= 40
    elif size > 1_000_000_000:
        score -= 20
    return score


def cmd_resolve():
    overrides = load_overrides()
    have = load_details()
    plysken = load_plysken()
    # rank lookup: (norm mod id, workshop id) -> position in plysken list
    rank: dict[tuple[str, str], int] = {}
    for mid, rows in plysken.items():
        for pos, (wid, _subs) in enumerate(rows):
            rank[(norm(mid), str(wid))] = pos
    # index: normalized declared mod id -> [(score, det)]
    index: dict[str, list[tuple[float, dict]]] = {}
    for det in have.values():
        for d in declared_mod_ids(det.get("description", "")):
            r = rank.get((norm(d), str(det["workshop_id"])))
            index.setdefault(norm(d), []).append((_item_score(d, det, r), det))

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
        picks = sorted(index.get(nm, []), key=lambda x: -x[0])
        if not picks:
            manifest[mod_id] = {"mod_id": mod_id, "status": "unresolved"}
            continue
        best_score, det = picks[0]
        manifest[mod_id] = {
            "mod_id": mod_id,
            "status": "matched",
            "workshop_id": str(det["workshop_id"]),
            "title": det.get("title", ""),
            "declared_mod_ids": declared_mod_ids(det.get("description", "")),
            "file_size": det.get("file_size") or 0,
            "tags": [],
            "time_updated": det.get("time_updated"),
            "subscriptions": det.get("subscriptions"),
            "via": "declared-id",
            "score": round(best_score, 1),
            "alternatives": [
                {"workshop_id": str(d["workshop_id"]), "title": d.get("title", ""), "score": round(sc, 1)}
                for sc, d in picks[1:4]
            ],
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
    cmd_plysken()
    cmd_resolve()
    cmd_env()


if __name__ == "__main__":
    cmds = {
        "fetch": cmd_fetch,
        "details": cmd_details,
        "resolve": cmd_resolve,
        "plysken": cmd_plysken,
        "env": cmd_env,
        "all": cmd_all,
    }
    cmds[sys.argv[1] if len(sys.argv) > 1 else "resolve"]()
