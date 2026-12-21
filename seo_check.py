#!/usr/bin/env python3
"""Prueft die SEO-Zusagen von mieterverwaltung.org gegen den echten Code.

Liegt bewusst AUSSERHALB von live/, damit rsync es nicht mit auf den Server
nimmt. Vor jedem Deploy laufen lassen:

    python3 seo_check.py

Geprueft wird, was am 31.08.2026 tatsaechlich kaputt war:
  1. Jede URL aus sitemap.xml antwortet mit 200 und OHNE noindex-Header.
     (/notion-mieterverwaltung stand in der Sitemap und schickte noindex.)
  2. Kein interner Link einer oeffentlichen Seite laeuft ins Leere.
     (Der Startseiten-CTA zeigte auf eine nie angelegte Seite.)
  3. Eine unbekannte URL liefert 404 und keine Weiterleitung auf den Login.
     (_demo_auth laeuft vor dem Routing und schickte alles zum Login.)
"""
import os
import re
import sys

HIER = os.path.dirname(os.path.abspath(__file__))
LIVE = os.path.join(HIER, "live")
sys.path.insert(0, LIVE)
os.chdir(LIVE)
os.environ["LOCAL_ONLY"] = "1"

import app as mv  # noqa: E402  (Pfad muss vorher stehen)

BASIS = "https://mieterverwaltung.org"

# Seiten, die oeffentlich erreichbar sein sollen — ihre Links werden geprueft.
OEFFENTLICH = [
    "homepage.html", "faq.html", "ratgeber_fuer_private_vermieter.html",
    "mieterverwaltung_vs_excel.html", "notion_vs_mieterverwaltung.html",
    "mietzahlungen_verwalten.html", "excel_alternative_fuer_vermieter.html",
    "mieter_zahlt_nicht.html", "nebenkostenabrechnung_software.html", "anlage_v_umgelegte_kosten.html",
    "vermieter_software.html", "vermieter_software_kostenlos.html", "vermieter_software_mac.html", "notion_mieterverwaltung.html",
]
# /live richtet die Sandbox-Session ein und leitet dabei absichtlich um.
ERLAUBTE_UMLEITUNGEN = {"/download", "/download/mac", "/download/mac-intel", "/download/windows",
                        "/download/windows-zip", "/live"}


def main():
    c = mv.app.test_client()
    fehler = []

    # 1. Sitemap: alles erreichbar und indexierbar
    with open("sitemap.xml") as f:
        urls = re.findall(rf"<loc>{re.escape(BASIS)}(/[^<]*)</loc>", f.read())
    if not urls:
        fehler.append("sitemap.xml enthaelt keine URLs — Regex oder Datei kaputt?")
    for u in urls:
        r = c.get(u or "/", base_url=BASIS)
        robots = r.headers.get("X-Robots-Tag", "")
        if r.status_code != 200:
            fehler.append(f"Sitemap-URL {u} antwortet {r.status_code} statt 200")
        elif "noindex" in robots:
            fehler.append(
                f"Sitemap-URL {u} schickt '{robots}' — Sitemap und _indexable "
                f"in app.py sind auseinandergelaufen"
            )

    # 2. Interne Links der oeffentlichen Seiten
    ziele = {}
    for name in OEFFENTLICH:
        pfad = os.path.join("templates", name)
        if not os.path.exists(pfad):
            fehler.append(f"Template fehlt: {name}")
            continue
        with open(pfad) as f:
            for treffer in re.findall(r'href="(/[^"#?]*)', f.read()):
                ziele.setdefault(treffer, set()).add(name)
    for ziel in sorted(ziele):
        if ziel.startswith("/static/") or ziel in ERLAUBTE_UMLEITUNGEN:
            continue
        code = c.get(ziel, base_url=BASIS).status_code
        if code != 200:
            quellen = ", ".join(sorted(ziele[ziel]))
            fehler.append(f"Toter interner Link {ziel} ({code}) in: {quellen}")

    # 3. Unbekannte URL -> 404, nicht Login
    r = c.get("/diese-seite-gibt-es-nicht-xyz", base_url=BASIS)
    if r.status_code != 404:
        fehler.append(
            f"Unbekannte URL antwortet {r.status_code} statt 404 "
            f"(Ziel: {r.headers.get('Location', '-')}) — _demo_auth faengt sie "
            f"wieder vor dem Routing ab"
        )

    if fehler:
        print(f"FEHLGESCHLAGEN — {len(fehler)} Problem(e):")
        for f_ in fehler:
            print(f"  - {f_}")
        return 1
    print(f"OK — {len(urls)} Sitemap-URLs, {len(ziele)} interne Linkziele, 404 sitzt.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
