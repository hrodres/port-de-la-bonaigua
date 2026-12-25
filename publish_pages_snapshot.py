#!/usr/bin/env python3
"""
Publica una foto (snapshot) de la página en vivo en la rama gh-pages.

GitHub Pages no ejecuta serve.py y el JSON del SCT no envía CORS, así que
la página pública se genera desde un servidor propio que ejecuta serve.py:
se descarga el HTML en vivo, se le quita la cuenta atrás (una foto no se
autoactualiza), se le añade un marcador con la hora de consulta del cartellón
y se sube a gh-pages solo si ha cambiado.

Variables:
  BONAIGUA_URL          origen en vivo (defecto http://127.0.0.1:8100/?f=1)
  BONAIGUA_REPO_URL     remoto git (defecto: este repo)
  BONAIGUA_PAGES_WORK   directorio de trabajo del clon gh-pages
  BONAIGUA_TZ           zona horaria (defecto Europe/Madrid)
"""
import fcntl
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("BONAIGUA_TZ", "Europe/Madrid"))
SOURCE_URL = os.environ.get("BONAIGUA_URL", "http://127.0.0.1:8100/?f=1")
REPO_URL = os.environ.get(
    "BONAIGUA_REPO_URL", "https://github.com/hrodres/port-de-la-bonaigua.git")
WORK = os.path.abspath(os.environ.get(
    "BONAIGUA_PAGES_WORK", "/tmp/bonaigua-pages-work"))


def run(*args, check=True):
    r = subprocess.run(args, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit("fail: %s\n%s" % (" ".join(args), r.stderr[-500:]))
    return r


def fetch_snapshot():
    req = urllib.request.Request(
        SOURCE_URL, headers={"User-Agent": "bonaigua-pages-publisher"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        page = resp.read().decode("utf-8", "ignore")
    words = ("OBERT", "TALLAT", "AMB RESTRICCIONS", "PAS ALTERNATIU", "SENSE DADES")
    if len(page) < 5000 or "Port de la Bonaigua" not in page or not any(w in page for w in words):
        raise SystemExit("snapshot invàlid: no es publica res")
    now = datetime.now(TZ)
    m = re.search(r'<time class="clock">(\d\d:\d\d)</time>', page)
    hm = m.group(1) if m else now.strftime("%H:%M")
    # Una foto no se autoactualiza: fuera cuenta atrás e indicador.
    page = re.sub(
        r"\(function\(\)\{var el=document\.getElementById\('refresh-count'\).*?\}\)\(\);\s*",
        "", page, flags=re.S)
    page = re.sub(r'<span class="refresh-count"[^>]*></span>', "", page)
    page = re.sub(r'<span[^>]*id="refresh-count"[^>]*>.*?</span>', "", page)
    # En una foto, refrescar = recargar esta misma página (nunca la raíz del dominio).
    page = page.replace("location.href='/?f=1'", "location.reload()")
    page = page.replace('location.href="/?f=1"', "location.reload()")
    marker = "<!-- bonaigua-snapshot:%sT%s generat-a:%s -->" % (
        now.strftime("%Y-%m-%d"), hm, now.strftime("%Y-%m-%d %H:%M:%S"))
    meta = ('<meta name="description" content="Estat del Port de la Bonaigua '
            '(C-28) segons el SCT: foto generada des d\'un servidor propi; '
            'l\'hora de consulta és al cartelló.">')
    if "</head>" in page:
        page = page.replace("</head>", marker + "\n" + meta + "\n</head>", 1)
    else:
        page = marker + "\n" + page
    return page, "%s %s" % (now.strftime("%Y-%m-%d"), hm)


def ensure_work():
    git_dir = os.path.join(WORK, ".git")
    if os.path.isdir(git_dir):
        r = run("git", "-C", WORK, "fetch", "-q", "origin", "gh-pages", check=False)
        if r.returncode == 0:
            run("git", "-C", WORK, "checkout", "-q", "gh-pages")
            run("git", "-C", WORK, "reset", "-q", "--hard", "origin/gh-pages")
            return
        run("git", "-C", WORK, "checkout", "-q", "--orphan", "gh-pages")
        run("git", "-C", WORK, "rm", "-rf", "-q", ".")
        return
    if os.path.isdir(WORK):
        shutil.rmtree(WORK)
    r = run("git", "clone", "-q", "--depth", "1", "--branch", "gh-pages",
            "--single-branch", REPO_URL, WORK, check=False)
    if r.returncode == 0:
        return
    os.makedirs(WORK, exist_ok=True)
    run("git", "-C", WORK, "init", "-q", "-b", "gh-pages")
    run("git", "-C", WORK, "remote", "add", "origin", REPO_URL)


def main():
    lock_path = WORK + ".lock"
    os.makedirs(os.path.dirname(WORK) or ".", exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("publisher ja en curs, surto sense fer res")
            return 0
        page, stamp = fetch_snapshot()
        ensure_work()
        with open(os.path.join(WORK, "index.html"), "w", encoding="utf-8") as f:
            f.write(page)
        open(os.path.join(WORK, ".nojekyll"), "w").close()
        run("git", "-C", WORK, "add", "index.html", ".nojekyll")
        if run("git", "-C", WORK, "diff", "--cached", "--quiet", check=False).returncode == 0:
            print("sense canvis (%s)" % stamp)
            return 0
        run("git", "-C", WORK, "commit", "-q", "-m",
            "snapshot: estat a les %s (SCT via servidor propi)" % stamp)
        run("git", "-C", WORK, "push", "-q", "origin", "HEAD:gh-pages")
        print("publicat snapshot %s a gh-pages" % stamp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
