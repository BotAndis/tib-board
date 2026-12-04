"""TIB-Board · Upload Luca / Upload Andis + Changelog.

Ganz oben auf dem Board liegen zwei Sektionen, "Upload · Luca" (links) und "Upload · Andis" (rechts), dazwischen
der Changelog. Jede hochgeladene Datei geht nach Seafile in Neuer Start:/Bachelor Kempe/TIB-Board Uploads/<Wer>/
<YYYY-MM-DD_HHMM>/<Name>, bekommt einen Freigabelink und eine Kachel. Nichts wird überschrieben: jede Version
bleibt mit eigenem Link. Offen liegen nur die 3 neuesten Dateien (neueste Version, Name ohne _vNN), alles
andere kommt in den Stapel "Ältere Uploads", der sich per Klick öffnet. changelog.json ist die Quelle: die Kacheln werden bei jedem Lauf daraus neu gelegt.

  upload.py up DATEI|ORDNER... [-m "was geändert"] [--wer luca|andis]
  upload.py note "Text" [--wer ...]                 Changelog-Eintrag ohne Datei
  upload.py latest [luca|andis] [-n 5]              neueste Einträge zeigen
  upload.py get [luca|andis] [FILTER] [--alle] [--to ORDNER]
                                                    neueste Datei(en) herunterladen (ohne Seafile-Login)
  upload.py remove ID...                            Eintrag wieder vom Board + Changelog nehmen (ids aus latest;
                                                    die Dateien bleiben auf Seafile)
  upload.py refresh                                 nur die Upload-Sektionen neu legen

Wer: --wer, sonst ~/.tib-board.json {"wer": "luca"}.
Python: das Seafile-MCP-venv (httpx, pymupdf, pillow):
  <Root>/Claude_Workspaces/CX-NEA/Seafile-MCP/.venv/Scripts/python.exe <Root>/Claude_Workspaces/TIB-Board-Sync/tools/upload.py ...
Git: eigener Klon <Root>/Claude_Workspaces/TIB-Board-Sync (legt das Skript selbst an, nur es arbeitet darin, jeder
Lauf setzt ihn auf origin/main). Lehnt GitHub den Push ab (Andis, Luca oder der Board-Editor haben gerade
gespeichert), holt das Skript neu, setzt den Eintrag erneut ein und pusht nochmal, bis zu 10x.
"""
import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")
ROOT = next((Path(r) for r in ("C:/", "D:/") if (Path(r) / "Claude_Workspaces/CX-NEA/Seafile-MCP").exists()), Path("C:/"))
WS = ROOT / "Claude_Workspaces"
SYNC = Path(os.environ.get("TIB_SYNC") or WS / "TIB-Board-Sync")  # TIB_SYNC: a second clone (tests)
GIT_URL = "https://github.com/BotAndis/tib-board.git"
LIB = "Neuer Start"
BASE = os.environ.get("TIB_UPLOAD_BASE", "/Bachelor Kempe/TIB-Board Uploads")  # tests: a folder under Transfer
if not BASE.startswith("/Bachelor Kempe/"):  # Git Bash rewrites "/..." env values into C:/Program Files/Git/...
    sys.exit(f"Seafile-Ziel muss unter /Bachelor Kempe/ liegen, nicht {BASE} (Git Bash: MSYS_NO_PATHCONV=1)")
# ~/.tib-board.json: {"wer": "luca", "git_name": "...", "git_email": "..."}; the git identity is used only in SYNC
CFG_FILE = Path.home() / ".tib-board.json"
CFG = json.loads(CFG_FILE.read_text(encoding="utf-8")) if CFG_FILE.exists() else {}
SERVER = "https://seafile.cloud.uni-hannover.de"
PAGE = "https://botandis.github.io/tib-board/"
WHO = {"luca": "Luca", "andis": "Andis"}
KIND = {".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".webp": "image", ".stl": "model", ".glb": "model"}

# band above the board (y < 0): Luca in the Grundlagen column, Andis in the Entwurf column, Changelog in the gap
ROW, MAX_W, GAP = 1200, 5200, 60  # cards as big as the current design plans (BIG in build_board.py)
OPEN = 3  # open upload tiles per person
COL = {"luca": 0, "andis": 9200}
LOG_X, LOG_W, LOG_H = 5600, 3200, 2400
LOG_ID = "html/changelog.html"


# ---------- git (own clone) ----------

def git(*a, check=True):
    ident = [x for k in ("name", "email") if CFG.get(f"git_{k}") for x in ("-c", f"user.{k}={CFG[f'git_{k}']}")]
    r = subprocess.run(["git", "-C", str(SYNC), *ident, *a], capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode:
        sys.exit(f"git {' '.join(a)}: {r.stderr.strip()}")
    return r


def fresh():
    """SYNC = origin/main, nothing else. Refuses a folder this script did not clone."""
    mark = SYNC / ".git" / "tib-sync"
    if not (SYNC / ".git").exists():
        subprocess.run(["git", "clone", "-q", GIT_URL, str(SYNC)], check=True)
        mark.write_text("cloned by tools/upload.py; reset to origin/main on every run\n", encoding="utf-8")
    elif not mark.exists():
        sys.exit(f"{SYNC} wurde nicht von upload.py angelegt - dort wird nichts zurückgesetzt.")
    git("fetch", "-q", "origin")
    git("checkout", "-q", "-B", "main", "origin/main")
    git("reset", "-q", "--hard", "origin/main")
    git("clean", "-fdq")  # leftovers of a run that stopped half-way


def load_log():
    p = SYNC / "changelog.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"entries": []}


def publish(change, message, blobs=None, push=True):
    """change(log) edits the changelog in place (idempotent); the band is derived from it; push, retry on races."""
    for n in range(10):
        fresh()
        log = load_log()
        change(log)
        (SYNC / "changelog.json").write_text(json.dumps(log, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        for rel, data in (blobs or {}).items():
            (SYNC / rel).parent.mkdir(parents=True, exist_ok=True)
            (SYNC / rel).write_bytes(data)
        used = {f.get("thumb") for e in log["entries"] for f in e.get("files", [])}
        for t in (SYNC / "thumbs/up").glob("*.webp"):  # previews of removed entries
            if f"thumbs/up/{t.name}" not in used:
                t.unlink()
        bp = SYNC / "board.json"
        board = json.loads(bp.read_text(encoding="utf-8"))
        band(board, log["entries"])
        bp.write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        git("add", "-A", "changelog.json", "board.json", "thumbs", *(blobs or {}))  # thumbs/up may not exist (no previews left)
        if not git("diff", "--cached", "--quiet", check=False).returncode:
            print("nichts zu ändern")
            return
        git("commit", "-q", "-m", message)
        if not push:
            print("committed, nicht gepusht:", git("rev-parse", "--short", "HEAD").stdout.strip())
            return
        if not git("push", "-q", "origin", "HEAD:main", check=False).returncode:
            print(f"auf dem Board: {PAGE} (Pages braucht ~1 min)")
            return
        print(f"Push abgelehnt (jemand hat gerade gespeichert), neuer Versuch {n + 2}/10", flush=True)
        time.sleep(2 + 2 * n)
    sys.exit("Push 10x abgelehnt - später nochmal `upload.py refresh` oder den Upload wiederholen (Seafile-Dateien sind schon oben).")


# ---------- board band ----------

def key(name):
    """version key: TIB_EG_Grundriss_v84.pdf and TIB_EG_Grundriss_v85.pdf are one file"""
    p = Path(name)
    return re.sub(r"[_-](?:v)?\d+$", "", p.stem, flags=re.I).lower() + p.suffix.lower()


def card(e, f, who):
    it = {"id": "up:" + f["path"].removeprefix(BASE + "/"), "kind": f["kind"], "title": Path(f["name"]).stem.replace("_", " "),
          "ext": Path(f["name"]).suffix[1:].lower(), "size": f["size"],
          "date": datetime.fromisoformat(e["time"]).strftime("%d.%m.%Y"),
          "dl": f["dl"], "raw": f["url"], "url": f["url"], "inbox": who, "section": f"Upload · {WHO[who]}"}
    if f.get("thumb"):
        it["thumb"], it["ar"] = f["thumb"], f["ar"]
    if e.get("msg"):
        it["msg"] = e["msg"]
    return it


def band(board, entries):
    """Replace the inbox items/labels of board.json with ones derived from the changelog; keep what was moved online."""
    old = {i["id"]: i for i in board["items"] + board["labels"] if i.get("inbox") and i.get("moved")}
    board["items"] = [i for i in board["items"] if not i.get("inbox")]
    board["labels"] = [l for l in board["labels"] if not l.get("inbox")]
    secs, height = {}, {}
    for who in WHO:
        seen, cards, older = set(), [], []
        for e in entries:  # newest first
            if e["who"] != who:
                continue
            for f in e.get("files", []):
                (older if f["key"] in seen else cards).append(card(e, f, who))
                seen.add(f["key"])
        cards, older = cards[:OPEN], cards[OPEN:] + older  # only the newest few lie open; the rest opens from the stack
        if older:
            cards.append({"id": f"stack:Upload · {WHO[who]}:Ältere Uploads", "kind": "stack", "title": "Ältere Uploads",
                          "items": older, "inbox": who, "section": f"Upload · {WHO[who]}"})
        x = y = 0
        for it in cards:
            w = round(ROW * it.get("ar", 1))
            if x and x + w > MAX_W:
                x, y = 0, y + ROW + 110
            it |= {"x": COL[who] + x, "y": y, "w": w}
            x += w + GAP
        secs[who], height[who] = cards, (y + ROW if cards else ROW)
    top = -(250 + max(LOG_H, *height.values()) + 500)  # label row; the band ends 500 above the board
    labels = [{"id": f"label:Upload · {WHO[w]}", "text": f"Upload · {WHO[w]}", "x": COL[w], "y": top, "inbox": True} for w in WHO]
    labels.append({"id": "label:Changelog", "text": "Changelog", "x": LOG_X, "y": top, "inbox": True})
    items = [it | {"y": it["y"] + top + 250} for w in WHO for it in secs[w]]
    items.append({"id": LOG_ID, "kind": "html", "title": "Changelog · Luca + Andis", "ext": "html", "size": 0,
                  "dl": LOG_ID, "raw": LOG_ID, "url": f"{LOG_ID}?n={len(entries)}",  # new entry -> the live card reloads
                  "live": True, "ar": round(LOG_W / LOG_H, 4), "x": LOG_X, "y": top + 250, "w": LOG_W,
                  "inbox": "log", "section": "Changelog"})
    for it in items + labels:
        o = old.get(it["id"])
        if o:
            it |= {k: o[k] for k in ("x", "y", "w", "text", "moved") if k in o}
    board["items"] += items
    board["labels"] += labels


# ---------- commands ----------

def who_of(a):
    w = a.wer or CFG.get("wer")
    if w not in WHO:
        sys.exit('Wer lädt hoch? --wer luca|andis (oder ~/.tib-board.json {"wer": "luca"})')
    return w


def seafile():
    sys.path.insert(0, str(WS / "CX-NEA/Seafile-MCP"))
    import logging
    logging.getLogger("httpx").setLevel(logging.WARNING)
    import server as sf
    return sf


def thumb(p, kind):
    """(webp bytes, width/height) or (None, None)"""
    try:
        from PIL import Image
        if kind == "pdf":
            import fitz
            page = fitz.open(p)[0]
            z = 1100 / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
            im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        else:
            im = Image.open(p)
            im.thumbnail((900, 900))
            im = im.convert("RGB")
        b = io.BytesIO()
        im.save(b, "WEBP", quality=82)
        return b.getvalue(), round(im.width / im.height, 4)
    except Exception as err:  # no preview is fine: the card shows the file type
        print(f"  keine Vorschau für {p.name}: {err}")
        return None, None


def cmd_up(a):
    who = who_of(a)
    files = []
    for s in map(Path, a.files):
        if s.is_dir():
            files += sorted(p for p in s.rglob("*") if p.is_file())
        elif s.is_file():
            files.append(s)
        else:
            sys.exit(f"gibt es nicht: {s}")
    names = [p.name for p in files]
    if len(set(names)) < len(names):
        sys.exit("zwei Dateien mit gleichem Namen in einem Upload - bitte einzeln hochladen")
    sf = seafile()
    now = datetime.now().astimezone()
    parent = f"{BASE}/{WHO[who]}"
    if not sf._is_dir(sf._repo(LIB), parent):
        sf.mkdir(LIB, parent)
    have = {i["name"] for i in sf.ls(LIB, parent)}
    stamp, n = now.strftime("%Y-%m-%d_%H%M"), 2
    folder = stamp
    while folder in have:
        folder, n = f"{stamp}-{n}", n + 1
    d = sf.mkdir(LIB, f"{parent}/{folder}")
    out, blobs = [], {}
    for p in files:
        path = sf.upload(str(p), LIB, d)[0]
        tok = sf.share_link(LIB, path)["token"]
        kind = KIND.get(p.suffix.lower(), "file")
        f = {"name": Path(path).name, "path": path, "size": p.stat().st_size, "kind": kind, "key": key(p.name),
             "url": f"{SERVER}/seafhttp/f/{tok}/", "dl": f"{SERVER}/f/{tok}/?dl=1"}
        if kind in ("pdf", "image"):
            data, ar = thumb(p, kind)
            if data:
                rel = f"thumbs/up/{hashlib.sha1(path.encode()).hexdigest()[:16]}.webp"
                blobs[rel], f["thumb"], f["ar"] = data, rel, ar
        out.append(f)
        print(f"  Seafile: {path}")
    entry = {"id": f"{who}:{now.isoformat(timespec='seconds')}", "time": now.isoformat(timespec="seconds"),
             "who": who, "msg": a.m or "", "files": out}

    def add(log):
        if not any(e["id"] == entry["id"] for e in log["entries"]):
            log["entries"].insert(0, entry)
    title = a.m or ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
    publish(add, f"Upload {WHO[who]}: {title}", blobs, push=not a.no_push)


def cmd_note(a):
    who, now = who_of(a), datetime.now().astimezone()
    entry = {"id": f"{who}:{now.isoformat(timespec='seconds')}", "time": now.isoformat(timespec="seconds"),
             "who": who, "msg": a.text, "files": []}

    def add(log):
        if not any(e["id"] == entry["id"] for e in log["entries"]):
            log["entries"].insert(0, entry)
    publish(add, f"Changelog {WHO[who]}: {a.text[:60]}", push=not a.no_push)


def cmd_remove(a):
    """Take entries off the changelog + board (a wrong upload). The Seafile files stay; nothing is deleted there."""
    gone = []

    def drop(log):
        gone[:] = [e for e in log["entries"] if e["id"] in a.ids]
        log["entries"] = [e for e in log["entries"] if e["id"] not in a.ids]
    publish(drop, f"Changelog: {len(a.ids)} Eintrag/Einträge entfernt", push=not a.no_push)
    for e in gone:
        print("entfernt:", e["id"], e["msg"], *[f["path"] for f in e["files"]], sep="\n  ")
    if len(gone) < len(a.ids):
        print("nicht gefunden:", *sorted(set(a.ids) - {e["id"] for e in gone}))


def entries_of(a):
    fresh()
    return [e for e in load_log()["entries"] if not a.wer or e["who"] == a.wer]


def cmd_latest(a):
    for e in entries_of(a)[:a.n]:
        t = datetime.fromisoformat(e["time"]).strftime("%d.%m.%Y %H:%M")
        print(f"{t}  {WHO[e['who']]}: {e['msg'] or '(ohne Text)'}   [{e['id']}]")
        for f in e["files"]:
            print(f"    {f['name']}  {f['size'] / 1e6:.1f} MB  {f['dl']}")


def cmd_get(a):
    ents = [e for e in entries_of(a) if e["files"]]
    flt = (a.filter or "").lower()
    pick, seen = [], set()
    for e in ents:  # newest first: the first hit per version key is the newest version
        for f in e["files"]:
            if flt and flt not in f["name"].lower() or f["key"] in seen:
                continue
            seen.add(f["key"])
            pick.append((e, f))
        if pick and not (a.alle or flt):
            break  # plain `get`: the files of the newest upload
    if not pick:
        sys.exit("nichts gefunden")
    to = Path(a.to) if a.to else Path.home() / "Downloads" / "TIB-Board"
    for e, f in pick:
        dest = to / WHO[e["who"]] / Path(f["path"]).parent.name / f["name"]
        if dest.exists() and dest.stat().st_size == f["size"]:
            print(f"schon da: {dest}")
            continue
        q, k = dest, 2
        while q.exists():
            q, k = dest.with_name(f"{dest.stem}_{k}{dest.suffix}"), k + 1
        q.parent.mkdir(parents=True, exist_ok=True)
        with httpx.stream("GET", f["url"], follow_redirects=True, timeout=None) as r:
            r.raise_for_status()
            with open(q, "wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    fh.write(chunk)
        print(f"geladen: {q}   ({WHO[e['who']]}, {datetime.fromisoformat(e['time']):%d.%m.%Y %H:%M}{', ' + e['msg'] if e['msg'] else ''})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("up")
    p.add_argument("files", nargs="+")
    p.add_argument("-m", default="")
    p.add_argument("--wer", choices=list(WHO))
    p.add_argument("--no-push", action="store_true")
    p.set_defaults(f=cmd_up)
    p = sub.add_parser("note")
    p.add_argument("text")
    p.add_argument("--wer", choices=list(WHO))
    p.add_argument("--no-push", action="store_true")
    p.set_defaults(f=cmd_note)
    p = sub.add_parser("latest")
    p.add_argument("wer", nargs="?")
    p.add_argument("-n", type=int, default=5)
    p.set_defaults(f=cmd_latest)
    p = sub.add_parser("get")
    p.add_argument("wer", nargs="?")
    p.add_argument("filter", nargs="?")
    p.add_argument("--alle", action="store_true", help="neueste Version jeder Datei statt nur des letzten Uploads")
    p.add_argument("--to")
    p.set_defaults(f=cmd_get)
    p = sub.add_parser("remove")
    p.add_argument("ids", nargs="+", help="Eintrags-ids aus `latest` (z.B. luca:2026-11-28T19:10:38+01:00)")
    p.add_argument("--no-push", action="store_true")
    p.set_defaults(f=cmd_remove)
    p = sub.add_parser("refresh")
    p.add_argument("--no-push", action="store_true")
    p.set_defaults(f=lambda a: publish(lambda log: None, "Upload-Sektionen neu gelegt", push=not a.no_push))
    a = ap.parse_args()
    if a.cmd in ("latest", "get") and a.wer:
        a.wer = a.wer.lower()
        if a.wer not in WHO:  # `get Grundriss` = filter only
            if a.cmd == "latest" or a.filter:
                sys.exit("wer: luca oder andis")
            a.wer, a.filter = None, a.wer
    a.f(a)


if __name__ == "__main__":
    main()
