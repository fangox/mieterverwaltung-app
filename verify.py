#!/usr/bin/env python3
"""Test-/Sicherheitsnetz fuer mieterverwaltung.org — vor JEDEM Deploy laufen lassen:

    python3 verify.py

Liegt bewusst AUSSERHALB von live/, damit rsync es nicht mit auf den Server nimmt.
Arbeitet ausschliesslich auf frisch geseedeten Temp-Datenbanken in einem
Wegwerf-Ordner — fasst NIE echte Daten oder den Live-Server an (keine Netz-
zugriffe, alles ueber den Flask-Test-Client in-process).

Geprueft wird in Stufen (bei erstem Fehler wird NICHT abgebrochen, es laeuft
alles durch und meldet am Ende gesammelt):

  A. Kompiliert alles?      live/*.py + alle Jinja-Templates
  M. Miet-Report: Faelligkeit, Berechnung, Termine, Versand, Seite
  L. Desktop-App             ohne Lizenz/Grenzen, leerer Start, Beispieldaten, Update-Hinweis
  B. Bootet die App?        Import in Demo- und LOCAL_ONLY-Modus
  C. Seed & Rechenkern      Demodaten datumsrelativ, NK-Verteilung, Invarianten
  D. Smoke aller Routen     oeffentliche Seiten + App-Seiten (Sandbox-Session)
  E. Sandbox/Demo-Logik     Reservierung, Cron-Token, Beispiel-CSV, Import-Deckel
  P. Demo-Aufraeumen        Ablauf loescht Konto, DB, Belege, Briefe; Waisen; reservierte Namen
  F. Text-/Modell-Zusagen   kein "Online-Demo", keine Preise/Zusagen (Open Source), klickbare Namen
  G. seo_check.py           die bestehende SEO-Pruefung wird mitgezogen
  O. Oeffentliches Repo     keine privaten Adressen/Server, Matomo nur auf der Website
  S. Sicherheit             Host/Origin-Guard, Formulare, Redirects, DATEV, Sperren
  W. Uebernahme privat      Einheiten-Akte, Leerstand, Filter, Vorgaenge, Dokumente, Zaehler, Suche

Exit-Code 0 = alles gruen, 1 = mindestens ein Fehler (taugt als Deploy-Gate).
"""
import os
import sys
import json
import time
import shutil
import tempfile
import re
import subprocess
from pathlib import Path
from datetime import date

HIER = Path(__file__).resolve().parent
LIVE = HIER / "live"

fehler = []
_stufe = ""


def stufe(name):
    global _stufe
    _stufe = name
    print(f"\n=== {name} ===")


def pruef(bedingung, text, detail=""):
    ok = bool(bedingung)
    print(("  ok   " if ok else "  FEHL ") + text + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fehler.append(f"{_stufe}: {text}" + (f" ({detail})" if detail else ""))
    return ok


def _monat_offset(y, m, d):
    i = y * 12 + (m - 1) + d
    return i // 12, i % 12 + 1


# ─────────────────────────────────────────────────────────────────────────────
# A. Kompiliert alles?
# ─────────────────────────────────────────────────────────────────────────────
def stufe_a_kompilieren():
    stufe("A. Kompilieren")
    pyfiles = sorted(LIVE.glob("*.py"))
    r = subprocess.run([sys.executable, "-m", "py_compile", *map(str, pyfiles)],
                       capture_output=True, text=True)
    pruef(r.returncode == 0, f"{len(pyfiles)} Python-Module kompilieren", r.stderr.strip()[:200])
    # Jedes Modul in live/ muss mit update.sh hochgehen, sonst ImportError auf dem Server.
    # update.conf gibt es nur im Entwicklungs-Repo, nicht im oeffentlichen (export.sh).
    if (HIER / "update.conf").exists():
        dsh = (HIER / "update.conf").read_text()
        m_dp = re.search(r"\nPFADE=\((.*?)\)", dsh, re.S)
        dp = set(m_dp.group(1).split()) if m_dp else set()
        fehlt = [f.name for f in pyfiles if f.name not in dp]
        pruef(m_dp and not fehlt, "update.conf: alle live/*.py stehen in PFADE", ", ".join(fehlt))

    # Templates ueber Jinja parsen (faengt Syntaxfehler, nicht Renderfehler)
    sys.path.insert(0, str(LIVE))
    os.chdir(LIVE)
    import app as mv  # noqa: E402
    tpls = sorted((LIVE / "templates").glob("*.html"))
    kaputt = []
    for t in tpls:
        try:
            mv.app.jinja_env.get_template(t.name)
        except Exception as e:
            kaputt.append(f"{t.name}: {e}")
    pruef(not kaputt, f"{len(tpls)} Templates kompilieren", "; ".join(kaputt[:3]))

    # Druck-Templates loesen robust aus (kein leerer Erst-Ausdruck)
    for t in ("nk_drucken.html", "nk_mieterausdruck.html"):
        tp = LIVE / "templates" / t
        if tp.exists():
            txt = tp.read_text()
            pruef("nkDruck" in txt and "requestAnimationFrame" in txt,
                  f"{t}: robuster Druck-Trigger vorhanden")
    # VZ-Erhoehungsvorschlag nur bei Gesamt-Nachzahlung (NK+HK als Einheit)
    nkedit = (LIVE / "templates" / "nk_edit.html").read_text()
    pruef("keine Erhöhung nötig" in nkedit and "a.saldo < -0.01" in nkedit,
          "VZ-Vorschlag erscheint nur bei Gesamt-Nachzahlung")
    appsrc = (LIVE / "app.py").read_text()
    pruef('(a["nk_anteil"] or 0) - (a["techem"]' in appsrc,
          "VZ-Vorschlag beruecksichtigt das Techem-Ergebnis (Zielwert = NK-Anteil - Techem)")
    pruef("30.44" not in appsrc and "_t * 12 / 365" in appsrc,
          "VZ-Vorschlag rechnet Monate ueber 365/12 (kein 30.44-Konstante-Bug)")
    pruef("vz_erhoehung" in appsrc and "vz_erhoehung=vz_erhoehung" in appsrc,
          "VZ-Vorschlag liefert die monatliche Erhoehung ans Template")
    pruef("€/Monat" in nkedit and "vz_erhoehung.get" in nkedit,
          "VZ-Vorschlag zeigt den monatlichen Erhoehungsbetrag an")
    pruef('class="mieter-link"' in nkedit and "mieter_edit" in nkedit,
          "NK-Abrechnung: Mieternamen klickbar (Sprung zum Mieter)")
    medit = (LIVE / "templates" / "mieter_edit.html").read_text()
    pruef('tagvorher' in appsrc and "|tagvorher|dedeu" in medit
          and "(Tag vorher)" not in medit,
          "Kondition 'gueltig bis' zeigt das echte Ende-Datum (Vortag), nicht den Folgestart")
    pruef("_jahr_plausibel" in appsrc and 'min="2000-01-01"' in medit,
          "Kondition: unplausible Jahre (Tippfehler wie 0025) werden abgefangen")
    pruef("_gueltig_ab_belegt" in appsrc and "dublette" in medit,
          "Kondition: doppeltes 'gueltig ab' wird abgewiesen und markiert")
    pruef('backup_db("cleanup' in appsrc and "DELETE FROM zahlung WHERE" in appsrc
          and "sonst würde alles gelöscht" in appsrc,
          "Zahlungen-Cleanup: Backup vor dem Loeschen + Schutz gegen Leerfilter")
    aufr = (LIVE / "templates" / "zahlungen_aufraeumen.html").read_text()
    pruef("kaution_behalten" in appsrc and "ist_kaution = 0" in appsrc
          and "Kautionszahlungen" in aufr,
          "Cleanup behaelt standardmaessig Kautionszahlungen")
    zliste = (LIVE / "templates" / "zahlungen.html").read_text()
    pruef("def zahlung_kaution_toggle" in appsrc and "zahlung_kaution_toggle" in zliste,
          "Zahlung: Kaution-Umschalter vorhanden (Miete<->Kaution korrigierbar)")
    dash = (LIVE / "templates" / "_nk_offen.html").read_text()
    pruef('include "_nk_offen.html"' in (LIVE / "templates" / "dashboard.html").read_text()
          and "def nk_abrechnung_erledigt" in appsrc and "offene=offene" in appsrc
          and "Du bekommst noch" in dash and "Du zahlst noch aus" in dash
          and "nk_abrechnung_erledigt" in dash,
          "Dashboard: Offene-Posten-Block (NK-Forderungen + Rueckzahlungen) mit Abhaken")
    dbsrc = (LIVE / "db.py").read_text()
    pruef("faellig_am" in dbsrc and "faellig_am=?" in appsrc
          and "op-faellig" in dash and "i.wohnung" in dash and "i.objekt" not in dash
          and "Ziel setzen" in dash and "+30 days" not in appsrc,
          "Offene Posten: Faelligkeit nur wenn gesetzt (kein Auto-Datum) + einheitliche Wohnung")
    pruef("def _nk_auto_abhaken" in appsrc
          and appsrc.count("_nk_auto_abhaken(c,") >= 2
          and "automatisch als erhalten markiert" in appsrc,
          "NK-Nachzahlung wird bei NK-Zahlung automatisch abgehakt (zuordnen + nk_toggle)")
    # Misch-Zahlung "Mietzahlung + Kaution" darf NICHT als reine Kaution gelten
    ik = mv.ist_kaution_zahlung
    pruef(ik("Rita Mietzahlung für September (610) + Kaution der Wohnung (900)") is False
          and ik("Kaution Wohnung") is True
          and ik("Miete Januar") is False
          and ik("Mietsicherheit") is True,
          "Kaution-Erkennung behandelt 'Mietzahlung+Kaution' als Misch-Zahlung")
    return mv


# ─────────────────────────────────────────────────────────────────────────────
# Hilfs: frische Umgebung (Temp-DATA_DIR, geseedete DBs)
# ─────────────────────────────────────────────────────────────────────────────
def frische_umgebung(mv, tmp):
    import db
    import demo_seed
    data = Path(tmp)
    (data).mkdir(parents=True, exist_ok=True)
    mv.DATA_DIR = data
    db.DB_PATH = data / "demo.db"
    demo_seed.seed(data / "demo.db")
    demo_seed.seed(data / "preview.db")
    mv.app.config["TESTING"] = True
    return db, demo_seed


# ─────────────────────────────────────────────────────────────────────────────
# B. Bootet die App? (LOCAL_ONLY-Pfad separat im Subprozess)
# ─────────────────────────────────────────────────────────────────────────────
def stufe_b_boot(tmp):
    stufe("B. Boot")
    code = (
        "import os,sys; os.environ['MIETVERWALTUNG_LOCAL_ONLY']='1'; os.environ['MIETVERWALTUNG_KEIN_NETZ']='1';"
        f"sys.path.insert(0, {str(LIVE)!r}); os.chdir({str(LIVE)!r});"
        "import app, db; from pathlib import Path;"
        f"app.DATA_DIR=Path({tmp!r}); db.DB_PATH=Path({tmp!r})/'lokal.db';"
        "import demo_seed; demo_seed.seed(db.DB_PATH);"
        "c=app.app.test_client(); r=c.get('/dashboard');"
        "print('STATUS', r.status_code);"
        "print('DEMOHINWEIS', 'Demo-Version' in r.get_data(as_text=True))"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    ok = r.returncode == 0 and "STATUS 200" in r.stdout
    pruef(ok, "App bootet im LOCAL_ONLY-Modus, /dashboard liefert 200",
          (r.stderr.strip() or r.stdout.strip())[:200])
    pruef("DEMOHINWEIS False" in r.stdout, "Desktop-App zeigt keinen 'Demo-Version'-Hinweis")


# ─────────────────────────────────────────────────────────────────────────────
# L. Desktop-App: frei ohne Lizenz, leerer Start, Beispieldaten, Update-Hinweis
# ─────────────────────────────────────────────────────────────────────────────
def stufe_l_desktop(mv, tmp):
    """Desktop-App (LOCAL_ONLY): frei ohne Lizenz, leerer Start, Beispieldaten nur bei leerer DB,
    keine Demo-Seiten, Demo-Reset gesperrt, eigene DB-Datei, Update-Hinweis."""
    stufe("L. Desktop-App (Open Source, ohne Lizenz)")
    pruef(not (LIVE / "lizenz.py").exists(), "lizenz.py ist entfernt")
    stmp = Path(tmp) / "desktop"
    stmp.mkdir(parents=True, exist_ok=True)
    code = r"""
import os, sys, json
os.environ['MIETVERWALTUNG_LOCAL_ONLY'] = '1'; os.environ['MIETVERWALTUNG_KEIN_NETZ'] = '1'
os.environ['MIETVERWALTUNG_DB_DATEI'] = TMP + '/meine.db'
sys.path.insert(0, LIVE); os.chdir(LIVE)
import app, db
from pathlib import Path
app.DATA_DIR = Path(TMP); db.DB_PATH = Path(TMP) / 'meine.db'; db.init()
c = app.app.test_client()
r = {}
d = c.get('/dashboard'); r['dash'] = d.status_code
r['dash_bsp'] = 'Beispieldaten' in d.get_data(as_text=True)
r['db_datei'] = str(db.DB_PATH).endswith('meine.db')
r['start'] = c.get('/').headers.get('Location', '')
r['demo_login'] = c.get('/demo/login').headers.get('Location', '')
r['live'] = c.get('/live').headers.get('Location', '')
for n in 'ABCDE':
    c.post('/liegenschaften/neu', data={'name': 'Haus ' + n})
for i in range(8):
    c.post('/wohneinheiten', data={'action': 'neu', 'liegenschaft': 'Haus A', 'bezeichnung': f'W{i}'})
with db.conn() as k:
    r['lg'] = k.execute('SELECT COUNT(*) FROM liegenschaft').fetchone()[0]
    r['we'] = k.execute('SELECT COUNT(*) FROM wohneinheit').fetchone()[0]
for p in ('/vv', '/upload', '/belege', '/datev'):
    x = c.get(p)
    r['frei' + p] = x.status_code == 200 and 'gehört zu Pro' not in x.get_data(as_text=True)
r['lizenz_404'] = c.get('/lizenz').status_code
r['ueber'] = c.get('/ueber').status_code
r['bsp_voll'] = c.post('/beispieldaten').status_code
with db.conn() as k:
    r['we_nach_bsp'] = k.execute('SELECT COUNT(*) FROM wohneinheit').fetchone()[0]
r['reset'] = c.post('/demo/reset').status_code
with db.conn() as k:
    r['we_nach_reset'] = k.execute('SELECT COUNT(*) FROM wohneinheit').fetchone()[0]
# leere zweite DB: Beispieldaten erlaubt
os.environ['MIETVERWALTUNG_DB_DATEI'] = TMP + '/leer.db'
c.post('/beispieldaten')
with db.conn() as k:
    r['bsp_leer'] = k.execute('SELECT COUNT(*) FROM mieter').fetchone()[0]
# Update-Hinweis
(Path(TMP) / 'update.json').write_text(json.dumps({'neueste': 'v2999.01.01-01', 'geprueft': 9e12}))
h = c.get('/dashboard').get_data(as_text=True)
r['update'] = 'v2999.01.01-01' in h and '/ueber#update' in h
(Path(TMP) / 'update.json').write_text(json.dumps({'neueste': 'v2000.01.01-01', 'geprueft': 9e12}))
r['kein_update'] = 'Neue Version' not in c.get('/dashboard').get_data(as_text=True)
# Update-Abfrage abschaltbar (SignPath: Netzverbindung nur mit Abschaltmoeglichkeit)
(Path(TMP) / 'update.json').write_text(json.dumps({'neueste': 'v2999.01.01-01', 'geprueft': 9e12}))
r['aus_post'] = c.post('/ueber/update-pruefung', data={'aus': '1'}).status_code
u = json.loads((Path(TMP) / 'update.json').read_text())
r['aus'] = u.get('aus') is True and 'neueste' not in u and 'Neue Version' not in c.get('/dashboard').get_data(as_text=True)
r['aus_text'] = 'Wieder einschalten' in c.get('/ueber').get_data(as_text=True)
c.post('/ueber/update-pruefung', data={'aus': '0'})
r['an'] = json.loads((Path(TMP) / 'update.json').read_text()).get('aus') is False
print('ERG', r)
"""
    r = subprocess.run([sys.executable, "-c", f"LIVE={str(LIVE)!r}; TMP={str(stmp)!r}\n" + code],
                       capture_output=True, text=True)
    erg = {}
    if "ERG " in r.stdout:
        erg = eval(r.stdout.split("ERG ", 1)[1].strip())
    fehl = (r.stderr.strip()[-400:] or r.stdout.strip()[-400:])
    pruef(erg.get("dash") == 200 and erg.get("dash_bsp") is True,
          "Leerer Start: Dashboard bietet Beispieldaten an", fehl)
    pruef(erg.get("db_datei") is True, "Desktop nutzt die vom Launcher vorgegebene DB-Datei")
    pruef(all("/dashboard" in erg.get(k, "") for k in ("start", "demo_login", "live")),
          "Startseite, Demo-Login und Sandbox leiten auf /dashboard", str(erg))
    pruef(erg.get("lg") == 5 and erg.get("we") == 8, "Keine Grenzen: 5 Liegenschaften, 8 Einheiten",
          f"{erg.get('lg')}/{erg.get('we')}")
    pruef(all(erg.get("frei" + p) for p in ("/vv", "/upload", "/belege", "/datev")),
          "Anlage V, Import, Belege, DATEV ohne Sperre erreichbar", str(erg))
    pruef(erg.get("lizenz_404") == 404 and erg.get("ueber") == 200, "/lizenz weg, /ueber da")
    pruef(erg.get("bsp_voll") == 302 and erg.get("we_nach_bsp") == 8,
          "Beispieldaten ueberschreiben keine vorhandenen Daten")
    pruef(erg.get("we_nach_reset") == 8, "Demo-Reset kann Desktop-Daten nicht loeschen")
    pruef((erg.get("bsp_leer") or 0) > 0, "Beispieldaten in leere DB laden geht")
    pruef(erg.get("aus_post") == 302 and erg.get("aus") is True and erg.get("aus_text") is True and erg.get("an") is True,
          "Update-Abfrage in Ueber die App ab- und wieder einschaltbar", str(erg))
    pruef(erg.get("update") is True and erg.get("kein_update") is True,
          "Update-Hinweis nur bei neuerer Version")


# ─────────────────────────────────────────────────────────────────────────────
# Q. Was ist neu (neuigkeiten.py): Datei, Popup nur in der Desktop-App, gesehen-Stand
# ─────────────────────────────────────────────────────────────────────────────
def stufe_q_update(mv):
    """Update-Suche der Desktop-App: Knopf, passende Datei je Rechner. Ohne Netz."""
    alt = (mv.LOCAL_ONLY, mv._RECHNER, mv._update_lesen, mv._update_pruefen)
    tag = "v2099.01.01-01"
    namen = [f"Mieterverwaltung-{tag}-{e}" for e in mv.DOWNLOAD_DATEIEN.values()]
    stand = {"geprueft": time.time()}   # sonst stoesst die Tagesabfrage im Hintergrund die Suche an
    try:
        c = mv.app.test_client()
        mv.LOCAL_ONLY = False
        pruef(c.post("/ueber/update-suchen").status_code in (302, 403, 404) and "neueste" not in stand,
              "Update-Suche: auf der Website nicht verfuegbar")
        mv.LOCAL_ONLY = True
        mv._update_lesen = lambda: dict(stand)
        mv._update_pruefen = lambda: stand.update(neueste=tag, dateien=namen) or tag
        seite = c.get("/ueber").get_data(as_text=True)
        pruef("Jetzt nach Updates suchen" in seite and 'id="update"' not in seite, "Update-Suche: Knopf da, ohne Update kein Angebot")
        seite = c.post("/ueber/update-suchen", follow_redirects=True).get_data(as_text=True)
        pruef("Es gibt eine neue Version" in seite and 'id="update"' in seite, "Update-Suche: neue Version wird gemeldet")
        for ziel in mv.DOWNLOAD_DATEIEN:
            mv._RECHNER = (ziel, "Testrechner")
            seite = c.get("/ueber").get_data(as_text=True)
            pruef(f'href="https://mieterverwaltung.org/download/{ziel}"' in seite and "/releases/download/" not in seite,
                  f"Update: Knopf laedt ueber die Website, passende Datei fuer {ziel}")
        stand["dateien"] = []
        seite = c.get("/ueber").get_data(as_text=True)
        pruef("mieterverwaltung.org/download/" not in seite and "Zur Downloadseite" in seite,
              "Update: fehlt die Datei im Release, fuehrt der Link auf die Release-Seite")
        mv._update_pruefen = lambda: None
        seite = c.post("/ueber/update-suchen", follow_redirects=True).get_data(as_text=True)
        pruef("GitHub hat nicht geantwortet" in seite, "Update-Suche: offline verstaendliche Meldung")
        stand["neueste"] = mv._app_version()
        mv._update_pruefen = mv._app_version
        seite = c.post("/ueber/update-suchen", follow_redirects=True).get_data(as_text=True)
        pruef("Du hast die neueste Version" in seite, "Update-Suche: meldet, wenn alles aktuell ist")
    finally:
        mv.LOCAL_ONLY, mv._RECHNER, mv._update_lesen, mv._update_pruefen = alt


def stufe_q_neuigkeiten(mv, tmp):
    stufe("Q. Was ist neu (Desktop)")
    import re as _re
    import neuigkeiten as N
    roh = json.loads((LIVE / "CHANGELOG.json").read_text(encoding="utf-8"))
    vs = [e.get("version", "") for e in roh]
    version = (LIVE / "VERSION.txt").read_text(encoding="utf-8").split("\n", 1)[0].strip()
    pruef(len(N.alle()) == len(roh) > 0 and vs == sorted(set(vs), reverse=True),
          "CHANGELOG.json: gueltige Versionen, neueste zuerst, keine doppelt", str(vs[:3]))
    pruef(vs[0] <= version, "CHANGELOG.json ist nicht neuer als VERSION.txt", f"{vs[0]} / {version}")
    schlecht = [e["version"] for e in roh if not 3 <= len(e.get("titel", "")) <= 70
                or not 10 <= len(e.get("text", "")) <= 300 or not isinstance(e.get("popup"), bool)
                or _re.search("[\u2013\u2014]", e["titel"] + e["text"])]
    pruef(not schlecht, "CHANGELOG.json: Laengen, popup true/false, keine Gedankenstriche", str(schlecht))
    for skript in ("build.sh", "build_windows.sh"):
        t = (HIER / "desktop" / skript).read_text(encoding="utf-8")
        pruef("VERSION.txt CHANGELOG.json templates" in t and "appsrc/CHANGELOG.json" in t,
              f"desktop/{skript} packt CHANGELOG.json ein")
    if (HIER / "update.conf").exists():
        m = _re.search(r"\nPFADE=\((.*?)\)", (HIER / "update.conf").read_text(), _re.S)
        pruef("CHANGELOG.json" not in m.group(1).split(), "CHANGELOG.json geht nicht auf den Webserver")
    # Website und Demo: weder Seite noch Menuepunkt noch Popup
    c = mv.app.test_client()
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    h = {"X-Forwarded-For": "10.0.0.9"}
    mv._sandbox_lock_file().unlink(missing_ok=True)  # Reservierung aus frueheren Stufen
    d = c.get("/dashboard", headers=h)
    pruef(d.status_code == 200 and "neuigkeiten" not in d.get_data(as_text=True).lower()
          and c.get("/neuigkeiten", headers=h).status_code == 404
          and c.post("/neuigkeiten/gesehen", data={"version": vs[0]}, headers=h).status_code == 404,
          "Demo: kein Popup, kein Menuepunkt, /neuigkeiten 404",
          f"{d.status_code} {'neuigkeiten' in d.get_data(as_text=True).lower()} {c.get('/neuigkeiten', headers=h).status_code}"
          f" {c.post('/neuigkeiten/gesehen', headers=h).status_code}")
    mv._sandbox_lock_file().unlink(missing_ok=True)
    qtmp = Path(tmp) / "neues"
    qtmp.mkdir(parents=True, exist_ok=True)
    code = r"""
import os, sys, json
from pathlib import Path
os.environ['MIETVERWALTUNG_LOCAL_ONLY'] = '1'; os.environ['MIETVERWALTUNG_KEIN_NETZ'] = '1'
T = Path(TMP); os.environ['MIETVERWALTUNG_DB_DATEI'] = str(T / 'q.db')
sys.path.insert(0, LIVE); os.chdir(LIVE)
import app, db, neuigkeiten as N
alt, neu, still = 'v2026.01.01-01', 'v2026.02.01-01', 'v2026.03.01-01'
def datei(*e):
    (T / 'c.json').write_text(json.dumps([{'version': v, 'titel': 'Titel ' + v, 'text': 'Text </script> ' + v, 'popup': p} for v, p in e]))
N.DATEI = T / 'c.json'; datei((neu, True), (alt, False))
app.DATA_DIR = T; db.DB_PATH = T / 'q.db'; db.init()
stand = T / 'neuigkeiten.json'
c = app.app.test_client(); r = {}
def popup(): return 'zeigeNeuigkeiten({' in c.get('/dashboard').get_data(as_text=True)
r['frisch_kein_popup'] = not popup() and N.stand_lesen(T) == neu
stand.unlink()
c.post('/liegenschaften/neu', data={'name': 'Haus Q'})
stand.unlink(missing_ok=True)
h = c.get('/dashboard').get_data(as_text=True)
r['bestand_popup'] = 'Titel ' + neu in h and 'Titel ' + alt not in h and 'Was ist neu' in h
r['maskiert'] = 'Text </script>' not in h
r['fremd'] = c.post('/neuigkeiten/gesehen', data={'version': neu}, headers={'Origin': 'https://evil.example'}).status_code == 403 and popup()
r['unbekannt'] = c.post('/neuigkeiten/gesehen', data={'version': 'v2999.01.01-01'}).status_code == 400 and popup()
r['gesehen'] = c.post('/neuigkeiten/gesehen', data={'version': neu}).status_code == 204 and not popup()
c.post('/neuigkeiten/gesehen', data={'version': alt}); r['nie_zurueck'] = N.stand_lesen(T) == neu
datei((still, False), (neu, True)); r['ohne_popup_flag'] = not popup()
datei((still, True), (neu, True)); r['naechste'] = popup()
s = c.get('/neuigkeiten').get_data(as_text=True)
r['seite_gilt_als_gelesen'] = 'Titel ' + still in s and '01.03.2026' in s and 'zeigeNeuigkeiten({' not in s and not popup()
stand.write_text('kaputt'); r['stand_kaputt'] = popup()
N.DATEI.write_text('{kaputt'); r['datei_kaputt'] = c.get('/dashboard').status_code == 200 and not popup() and c.get('/neuigkeiten').status_code == 200
N.DATEI.unlink(); r['datei_fehlt'] = c.get('/dashboard').status_code == 200 and not popup()
print('ERG', r)
"""
    r = subprocess.run([sys.executable, "-c", f"LIVE={str(LIVE)!r}; TMP={str(qtmp)!r}\n" + code],
                       capture_output=True, text=True)
    erg = eval(r.stdout.split("ERG ", 1)[1].strip()) if "ERG " in r.stdout else {}
    falsch = [k for k, v in erg.items() if v is not True]
    pruef(len(erg) == 13 and not falsch, "Popup je Neuerung einmal, Stand im Datenordner, kaputte Dateien stoeren nicht",
          str(falsch) if erg else r.stderr.strip()[-500:])


# ─────────────────────────────────────────────────────────────────────────────
# M. Miet-Report (mietbericht.py): Faelligkeit, Berechnung, Termine, Versand
# ─────────────────────────────────────────────────────────────────────────────
def stufe_m_mietbericht(mv, tmp):
    stufe("M. Miet-Report")
    import mietbericht as M
    import db as dbm
    from datetime import date as _d

    pruef(M.dritter_werktag(2026, 10) == _d(2026, 10, 5) and M.dritter_werktag(2026, 1) == _d(2026, 1, 6)
          and M.dritter_werktag(2027, 4) == _d(2027, 4, 5) and M._ostersonntag(2027) == _d(2027, 3, 28),
          "Faelligkeit: 3. Werktag ohne Wochenende und bundesweite Feiertage")

    # Eigene kleine Datenbank mit fuenf typischen Faellen, Stichtag 07.10.2026
    alt = dbm.DB_PATH
    dbm.DB_PATH = Path(tmp) / "mietbericht.db"
    try:
        dbm.init()
        with dbm.conn() as c:
            def mieter(name, lg, ende=None):
                return c.execute("INSERT INTO mieter (name, liegenschaft, mietbeginn, mietende, aktiv) VALUES (?,?,?,?,1)",
                                 (name, lg, "2025-01-01", ende)).lastrowid
            def zahlt(mid, ym, betrag, kaution=0):
                c.execute("INSERT INTO zahlung (buchungsdatum, betrag, mieter_id, zugeordnet_monat, ist_kaution, hash) VALUES (?,?,?,?,?,?)",
                          (ym + "-02", betrag, mid, ym, kaution, f"{mid}-{ym}-{betrag}-{kaution}"))
            alle = [f"2025-{m:02d}" for m in range(10, 13)] + [f"2026-{m:02d}" for m in range(1, 11)]
            ids = {}
            for name, lg in (("Anna", "Haus Nord"), ("Bernd", "Haus Nord"), ("Carla", "Haus Sued"),
                             ("Dora", "Haus Sued"), ("Emil", "Haus Sued")):
                ids[name] = mieter(name, lg, "2026-08-31" if name == "Emil" else None)
                c.execute("INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung) VALUES (?,?,?,?,?)",
                          (ids[name], "2025-01-01", 800, 150, 50))
            for ym in alle:
                zahlt(ids["Anna"], ym, 1000)                       # immer puenktlich
                if ym != "2026-10": zahlt(ids["Bernd"], ym, 1000)  # Oktober fehlt
                if ym != "2026-10": zahlt(ids["Carla"], ym, 1000)
                if ym != "2026-09": zahlt(ids["Dora"], ym, 1000)   # September fehlt, Oktober da
            zahlt(ids["Carla"], "2026-10", 600)                    # Oktober nur teilweise
            zahlt(ids["Anna"], "2026-10", 900, kaution=1)          # Kaution zaehlt nicht als Miete
        with dbm.conn() as c:
            b = M.berechnen(c, _d(2026, 10, 7), kondition_fuer_monat=mv.kondition_fuer_monat,
                            mieter_aktiv_im_monat=mv.mieter_aktiv_im_monat)
    finally:
        dbm.DB_PATH = alt
    off = {z["name"]: z for z in b["offene"]}
    pruef(b["gesamt"] == 4 and b["bezahlt"] == 1 and set(off) == {"Bernd", "Carla", "Dora"},
          "Bericht: 1 von 4 bezahlt, beendetes Mietverhaeltnis zaehlt nicht mit", str((b["gesamt"], b["bezahlt"], sorted(off))))
    pruef(off["Bernd"]["status"] == "offen" and off["Bernd"]["offen_monat"] == 1000
          and off["Carla"]["status"] == "teilweise" and off["Carla"]["offen_monat"] == 400
          and off["Dora"]["offen_monat"] == 0 and off["Dora"]["rueckstand_vorher"] == 1000,
          "Offen, teilweise und Rueckstand aus Vormonaten richtig erkannt")
    pruef(b["summe_offen"] == 2400 and b["ueberfaellig"] and b["faellig"] == _d(2026, 10, 5),
          "Summe offen 2.400 EUR, ueberfaellig seit dem 05.10.")
    t = M.text(b, "http://127.0.0.1:5055/dashboard")
    pruef("1 von 4 Mieten" in t and "noch 400,00 € von 1.000,00 €" in t and "Oktober bezahlt, aber 1.000,00 € aus Vormonaten" in t
          and "fällig: 05.10.2026" in t and "http://127.0.0.1:5055/dashboard" in t and "/dashboard/dashboard" not in t,
          "Berichtstext mit Betraegen, Faelligkeit und Link")
    h = M.html(b, "http://127.0.0.1:5055/dashboard")
    pruef("Deine Mieten im Oktober 2026" in h and "Mittwoch, 7. Okt. 2026" in h and "<script" not in h,
          "HTML-Bericht wie gewuenscht, ohne Skripte")

    # Termine: zweimal im Monat, verpasste werden einmal nachgeholt, nie doppelt
    e = {**M.STANDARD, "aktiv": True, "tage": [7, 21]}
    pruef(M.faelliger_termin(e, _d(2026, 10, 6)) is None and M.faelliger_termin(e, _d(2026, 10, 7)) == "2026-10-07"
          and M.faelliger_termin({**e, "gesendet": {"2026-10-07": "x"}}, _d(2026, 10, 15)) is None
          and M.faelliger_termin(e, _d(2026, 10, 25)) == "2026-10-21"
          and M.faelliger_termin({**e, "aktiv": False}, _d(2026, 10, 7)) is None,
          "Termine 7./21.: rechtzeitig, kein Doppelversand, verpasster wird durch spaeteren ersetzt")
    einst = M.Einstellungen(Path(tmp) / "mb-einst")
    einst.aendern(**{**e, "smtp_host": "smtp.example", "absender": "a@b.de", "empfaenger": "a@b.de", "smtp_passwort": "geheim"})
    pruef(oct((Path(tmp) / "mb-einst" / "mietbericht.json").stat().st_mode)[-3:] == "600",
          "Einstellungen mit SMTP-Passwort nur fuer den Nutzer lesbar")
    gesendet = []
    M.pruefen_und_senden(einst, lambda h: b, _d(2026, 10, 8), sende_fn=lambda e, b: gesendet.append(1))
    M.pruefen_und_senden(einst, lambda h: b, _d(2026, 10, 9), sende_fn=lambda e, b: gesendet.append(1))
    pruef(len(gesendet) == 1 and "2026-10-07" in einst.lesen()["gesendet"], "Hintergrund verschickt genau einmal je Termin")
    einst.aendern(nur_bei_offenen=True, gesendet={})
    leer = {**b, "offene": []}
    M.pruefen_und_senden(einst, lambda h: leer, _d(2026, 10, 8), sende_fn=lambda e, b: gesendet.append(2))
    pruef(gesendet == [1] and "übersprungen" in einst.lesen()["gesendet"]["2026-10-07"],
          "'Nur bei offenen Mieten': kein Versand, wenn alles bezahlt ist")

    # Versand: Schein-Postfach statt echtem SMTP
    import smtplib as _smtp
    erhalten = {}
    class SchenSMTP:
        def __init__(self, host, port, timeout=None): erhalten["host"] = (host, port)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, context=None): erhalten["tls"] = True
        def login(self, u, p): erhalten["login"] = u
        def send_message(self, msg): erhalten["msg"] = msg
    alt_smtp = _smtp.SMTP
    _smtp.SMTP = SchenSMTP
    try:
        M.senden({**e, "smtp_host": "smtp.example", "smtp_port": 587, "smtp_benutzer": "a@b.de",
                  "smtp_passwort": "x", "absender": "a@b.de", "empfaenger": "c@d.de"}, b)
    finally:
        _smtp.SMTP = alt_smtp
    msg = erhalten.get("msg")
    pruef(msg is not None and erhalten.get("tls") and msg["To"] == "c@d.de" and "1 von 4 bezahlt" in msg["Subject"]
          and {p.get_content_type() for p in msg.iter_parts()} == {"text/plain", "text/html"},
          "Versand: STARTTLS, Login, Text- und HTML-Teil, Betreff mit Stand")

    # Seite: Demo zeigt Vorschau ohne Formular, Aenderungen verboten
    (Path(mv.DATA_DIR) / "sandbox_lock.json").unlink(missing_ok=True)
    c = mv.app.test_client()
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    r = c.get("/mietbericht", headers={"X-Forwarded-For": "1.1.1.3"})
    pruef(r.status_code == 200 and "Vorschau" in r.get_data(as_text=True) and 'name="smtp_host"' not in r.get_data(as_text=True),
          "Demo: Miet-Report-Seite mit Vorschau, ohne Postfach-Formular")
    pruef(c.post("/mietbericht", data={"aktion": "test"}, headers={"X-Forwarded-For": "1.1.1.3"}).status_code == 403,
          "Demo: kein Versand ueber die Demo")

    # Desktop-Modus: Einstellungen speichern, Passwort nie zurueck in die Seite
    mtmp = Path(tmp) / "mb-local"; mtmp.mkdir()
    code = (
        "import os,sys; os.environ['MIETVERWALTUNG_LOCAL_ONLY']='1'; os.environ['MIETVERWALTUNG_KEIN_NETZ']='1';"
        f"sys.path.insert(0, {str(LIVE)!r}); os.chdir({str(LIVE)!r});"
        "import app, db; from pathlib import Path;"
        f"app.DATA_DIR=Path({str(mtmp)!r}); db.DB_PATH=Path({str(mtmp)!r})/'lokal.db';"
        "import demo_seed; demo_seed.seed(db.DB_PATH);"
        "c=app.app.test_client();"
        "r=c.post('/mietbericht', data={'aktion':'speichern','aktiv':'1','tag1':'5','tag2':'20','smtp_host':'smtp.example','smtp_port':'465','smtp_sicherheit':'ssl','smtp_benutzer':'a@b.de','smtp_passwort':'SuperGeheim123','absender':'a@b.de','empfaenger':'a@b.de'});"
        "s=c.get('/mietbericht').get_data(as_text=True); import json;"
        "e=json.loads((app.DATA_DIR/'mietbericht.json').read_text());"
        "print('ERG', r.status_code, e['tage'], e['smtp_sicherheit'], e['smtp_passwort']=='SuperGeheim123', 'SuperGeheim123' in s, 'Miet-Report' in s)"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    pruef("ERG 302 [5, 20] ssl True False True" in r.stdout, "Desktop: Einstellungen gespeichert, Passwort taucht nie in der Seite auf",
          (r.stderr.strip()[-300:] or r.stdout.strip()))


# ─────────────────────────────────────────────────────────────────────────────
# Z. Zahlungs-Zuordnung: umlaut-tolerant, Wohnung + Garage nach Betrag (05.11.2026)
# ─────────────────────────────────────────────────────────────────────────────
def stufe_z_zuordnung(mv, tmp):
    stufe("Z. Zahlungs-Zuordnung")
    import db as dbm
    alt = dbm.DB_PATH
    dbm.DB_PATH = Path(tmp) / "zuordnung.db"
    try:
        dbm.init()
        with dbm.conn() as c:
            w = c.execute("INSERT INTO mieter (name, liegenschaft, mietbeginn, aktiv, typ) VALUES "
                          "('Bernd Müller', 'Haus Test', '2026-10-01', 1, 'wohnung')").lastrowid
            g = c.execute("INSERT INTO mieter (name, liegenschaft, mietbeginn, aktiv, typ, parent_mieter_id) VALUES "
                          "('Bernd Müller (Garage)', 'Haus Test', '2026-10-02', 1, 'garage', ?)", (w,)).lastrowid
            c.execute("INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung) VALUES (?, '2026-10-01', 1180, 150, 150)", (w,))
            c.execute("INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung) VALUES (?, '2026-10-02', 20, 0, 0)", (g,))
            c.execute("INSERT INTO mieter (name, liegenschaft, aktiv, typ) VALUES ('Jürgen Weiß', 'Haus Test', 1, 'wohnung')")
            am = mv.auto_match_mieter
            erg = {
                "wohnung": am(c, "Bernd Muller", None, 1480.0, "2026-11-03"),
                "garage": am(c, "Bernd Muller", None, 20.0, "2026-11-03"),
                "garage_vorab": am(c, "BERND MUELLER", None, 20.0, "2026-09-29"),
                "fremder_betrag": am(c, "Bernd Müller", None, 999.0, "2026-11-03"),
                "ohne_betrag": am(c, "Bernd Muller", None),
                "weiss": am(c, "Juergen Weiss", None),
                "unbekannt": am(c, "Bernhard Mill", None),
            }
    finally:
        dbm.DB_PATH = alt
    pruef(erg["wohnung"] == w and erg["ohne_betrag"] == w and erg["fremder_betrag"] == w,
          "Bank ohne Umlaut ('Bernd Muller') trifft 'Bernd Müller', Standard ist die Wohnung", str(erg))
    pruef(erg["garage"] == g and erg["garage_vorab"] == g,
          "Separat ueberwiesene Garagenmiete landet bei der Garage, auch im Voraus bezahlt", str(erg))
    pruef(erg["weiss"] is not None and erg["unbekannt"] is None,
          "ue/ss-Schreibweise trifft, fremder Name bleibt unzugeordnet", str(erg))
    tests = {"2026-06": "2026-06", "06-2026": "2026-06", "6/2026": "2026-06", "06.2026": "2026-06", "": None}
    pruef(all(mv.monat_norm(k) == v for k, v in tests.items()),
          "Monatsangaben aus Formularen werden auf JJJJ-MM gebracht")
    try:
        mv.monat_norm("13-2026"); ok = False
    except ValueError:
        ok = True
    pruef(ok and mv.ymlabel("06-2026") == "Jun 26" and mv.ymlabel("Quatsch") == "Quatsch",
          "Unlesbarer Monat wird abgelehnt; Anzeige stuerzt bei Altwerten nicht ab")


def stufe_z_dashboard(mv):
    """Rechenkern des Dashboards: Rueckstand je Monat, Frist zum 5., Kaution und NK zaehlen nicht."""
    o = mv._offen_je_monat
    pruef(o([500, 500, 500], [500, 0, 1000]) == [0, 0, 0] and o([500, 500], [700, 300]) == [0, 0]
          and o([500, 500, 500], [0, 600, 500]) == [400, 0, 0] and o([500], [499.995]) == [0]
          and o([0, 500], [200, 100]) == [0, 200],
          "Dashboard: Ueberzahlung tilgt aelteste Rueckstaende, Rest ist Guthaben")
    pruef(all(mv._achse(w)[-1] >= w and 3 <= len(mv._achse(w)) <= 6 for w in (90, 760, 1000, 10705, 25500, 99999)),
          "Dashboard: Diagrammachse deckt den Hoechstwert", str([mv._achse(w) for w in (760, 10705, 99999)]))
    with mv.db.conn() as c:
        mid = c.execute("INSERT INTO mieter (name, liegenschaft, aktiv, typ, mietbeginn) VALUES ('Dash Test','Haus Test',1,'wohnung','2025-01-01')").lastrowid
        c.execute("INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung) VALUES (?, '2025-01-01', 600, 100)", (mid,))
        for ym in ("2026-01", "2026-02", "2026-03"):
            c.execute("INSERT INTO zahlung (mieter_id, betrag, buchungsdatum, zugeordnet_monat) VALUES (?, 700, ?, ?)", (mid, ym + "-03", ym))
        c.execute("INSERT INTO zahlung (mieter_id, betrag, buchungsdatum, zugeordnet_monat, ist_kaution) VALUES (?, 700, '2026-04-03', '2026-04', 1)", (mid,))
        zweit = c.execute("INSERT INTO mieter (name, aktiv, typ) VALUES ('Dash Zwei',1,'wohnung')").lastrowid
        c.execute("INSERT INTO zahlung (mieter_id, betrag, buchungsdatum, zugeordnet_monat) VALUES (?, 500, '2026-04-02', '2026-04')", (zweit,))
        from datetime import date as _d
        erg = {}
        for tag in (5, 6):
            with mv.app.test_request_context("/"):
                d = mv._dashboard_mieten(c, _d(2026, 4, tag))
            z = next(z for z in d["liste"] if z["id"] == mid)
            erg[tag] = (z["zellen"][-1]["status"], [m for m in z["monate_offen"] if m.startswith("2026")])
        # Aufteilung: Kaution und NK-Nachzahlung stehen getrennt, im Monat des Geldeingangs
        c.execute("UPDATE mieter SET kaution_soll=1800, kaution_ist_manuell=600 WHERE id=?", (mid,))
        c.execute("INSERT INTO zahlung (mieter_id, betrag, buchungsdatum, zugeordnet_monat, ist_nk_abrechnung) VALUES (?, 80, '2026-03-20', '2026-03', 1)", (mid,))
        njs = [c.execute("INSERT INTO nk_jahr (jahr, liegenschaft) VALUES (?, 'Haus Aufteilung')", (j,)).lastrowid for j in (2023, 2024, 2025)]
        for nj, saldo, bez in zip(njs, (-50, 30, -80), (1, 0, 1)):
            c.execute("INSERT INTO nk_abrechnung (nk_jahr_id, mieter_id, saldo, bezahlt) VALUES (?,?,?,?)", (nj, mid, saldo, bez))
        with mv.app.test_request_context("/"):
            z = next(z for z in mv._dashboard_mieten(c, _d(2026, 4, 6))["liste"] if z["id"] == mid)
        erg["aufteilung"] = (z["netto"], z["nk"], z["miete"], z["kaution_offen"], z["zellen"][-1]["extras"], z["zellen"][-2]["extras"],
                             z["zellen"][-2]["status"], [(a["jahr"], a["saldo"]) for a in z["abrechnungen"]])
        for nj in njs:
            c.execute("DELETE FROM nk_abrechnung WHERE nk_jahr_id=?", (nj,)); c.execute("DELETE FROM nk_jahr WHERE id=?", (nj,))
        c.execute("DELETE FROM zahlung WHERE mieter_id=? AND ist_nk_abrechnung=1", (mid,))
        with mv.app.test_request_context("/"):   # niemand hat im Mai gezahlt: Kontoauszug fehlt
            d = mv._dashboard_mieten(c, _d(2026, 5, 20))
        erg["auszug"] = (d["auszug_fehlt"], next(z for z in d["liste"] if z["id"] == mid)["zellen"][-1]["status"])
        # Zahlungen vor der ersten hinterlegten Miete sind kein Guthaben (sonst verdecken sie Rueckstaende)
        c.execute("UPDATE kondition SET gueltig_ab='2026-03-01' WHERE mieter_id=?", (mid,))
        with mv.app.test_request_context("/"):
            z = next(z for z in mv._dashboard_mieten(c, _d(2026, 4, 20))["liste"] if z["id"] == mid)
        erg["kein_guthaben"] = (z["rueckstand"], z["monate_offen"])
        # Finanzuebersicht: auch Mieter ohne eingetragenen Mietbeginn duerfen nicht fehlen
        c.execute("UPDATE mieter SET mietbeginn=NULL WHERE id=?", (mid,))
        with mv.app.test_request_context("/"):
            vorher = mv._offene_posten(c)["summe"]
            c.execute("DELETE FROM zahlung WHERE mieter_id=? AND zugeordnet_monat='2026-03'", (mid,))
            erg["ohne_beginn"] = round(mv._offene_posten(c)["summe"] - vorher, 2)
        c.execute("DELETE FROM zahlung WHERE mieter_id IN (?,?)", (mid, zweit)); c.execute("DELETE FROM kondition WHERE mieter_id=?", (mid,))
        c.execute("DELETE FROM mieter WHERE id IN (?,?)", (mid, zweit))
    pruef(erg[5] == ("wartet", []) and erg[6] == ("offen", ["2026-04"]) and erg["auszug"] == (True, "wartet") and erg["ohne_beginn"] == 700
          and erg["kein_guthaben"] == (700, ["2026-04"]),
          "Dashboard: laufende Miete erst ab dem 6. im Rueckstand, Kaution zaehlt nicht als Miete", str(erg))
    pruef(erg["aufteilung"] == (600, 100, 700, 500, {"Kaution": 700}, {"NK": 80}, "ok", [(2024, 30)]),
          "Dashboard: Nettomiete, Nebenkosten, Kaution und NK-Abrechnung getrennt, offene Abrechnung zuerst", str(erg["aufteilung"]))


def stufe_z_nk_vorschlag(mv, tmp):
    """NK-Nachzahlung wird am Betrag erkannt, aber erst nach Bestaetigung umgebucht."""
    import db as dbm
    alt = dbm.DB_PATH
    dbm.DB_PATH = Path(tmp) / "nkvorschlag.db"
    try:
        dbm.init()
        with dbm.conn() as c:
            m = c.execute("INSERT INTO mieter (name, liegenschaft, aktiv, typ) VALUES ('Test Mieter', 'Haus Test', 1, 'wohnung')").lastrowid
            c.execute("INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung) VALUES (?, '2024-01-01', 400, 50, 50)", (m,))
            ab = {}
            for jahr, saldo in ((2023, -80.0), (2024, -500.0), (2025, -114.53)):
                j = c.execute("INSERT INTO nk_jahr (jahr, liegenschaft) VALUES (?, 'Haus Test')", (jahr,)).lastrowid
                ab[jahr] = c.execute("INSERT INTO nk_abrechnung (nk_jahr_id, mieter_id, saldo, bezahlt) VALUES (?,?,?,0)", (j, m, saldo)).lastrowid

            def z(datum, betrag, zweck, nk=0, kaution=0):
                return c.execute("INSERT INTO zahlung (buchungsdatum, betrag, zweck, mieter_id, zugeordnet_monat, ist_nk_abrechnung, ist_kaution, hash) "
                                 "VALUES (?,?,?,?,?,?,?,?)", (datum, betrag, zweck, m, datum[:7], nk, kaution, f"{datum}{betrag}{zweck}")).lastrowid
            z("2025-06-02", 500.0, "Miete")               # wie Monatsmiete: kein Vorschlag
            z("2024-06-02", 80.0, "NK 2023", nk=1)        # schon markiert
            z("2024-07-02", 80.0, "Nochmal 80")           # Abrechnung 2023 ist damit erledigt
            z("2025-03-01", 114.53, "vor Zeitraumende")
            z("2026-02-01", 114.53, "Kaution", kaution=1)
            z("2026-03-01", 114.53, "Sonstiges")
            richtig = z("2026-09-25", 114.53, "Nebenkosten Nachzahlung")
            with mv.app.test_request_context("/"):
                vor = mv._nk_vorschlaege(c)
        pruef([v["zid"] for v in vor] == [richtig],
              "NK-Nachzahlung erkannt: nur exakter Betrag, nach dem Zeitraum, nicht Miete/Kaution/schon markiert", str(vor))
        with mv.app.test_request_context("/zahlungen/nk-vorschlaege", method="POST", data={"zid": ["999999"]}):
            mv.nk_vorschlaege_uebernehmen()
        with dbm.conn() as c:
            vorher = c.execute("SELECT ist_nk_abrechnung FROM zahlung WHERE id=?", (richtig,)).fetchone()[0]
        with mv.app.test_request_context("/zahlungen/nk-vorschlaege", method="POST", data={"zid": [str(richtig)]}):
            mv.nk_vorschlaege_uebernehmen()
        with dbm.conn() as c:
            zr = c.execute("SELECT ist_nk_abrechnung, bestaetigt FROM zahlung WHERE id=?", (richtig,)).fetchone()
            offen = [r[0] for r in c.execute("SELECT id FROM nk_abrechnung WHERE bezahlt=0 ORDER BY id")]
            with mv.app.test_request_context("/"):
                rest = mv._nk_vorschlaege(c)
        pruef(vorher == 0 and tuple(zr) == (1, 1) and offen == [ab[2023], ab[2024]] and not rest,
              "NK-Vorschlag: erst nach Bestaetigung markiert, genau die passende Abrechnung abgehakt", f"{tuple(zr)} {offen} {rest}")
        with dbm.conn() as c:
            for name, etage in (("Anna Zorn", "EG"), ("Zoe Adler", "3")):
                we = c.execute("INSERT INTO wohneinheit (liegenschaft, bezeichnung, etage, qm) VALUES ('Haus Test', ?, ?, 50)", (name, etage)).lastrowid
                c.execute("INSERT INTO mieter (name, liegenschaft, aktiv, typ, mietbeginn, wohneinheit_id) VALUES (?, 'Haus Test', 1, 'wohnung', '2024-01-01', ?)", (name, we))
        seite = {}
        for art in ("etage", "name"):
            with mv.app.test_request_context(f"/monatsuebersicht?sort={art}"):
                h = mv.monatsuebersicht()
            seite[art] = h[h.index('class="matrix"'):]
        pruef(seite["etage"].index("Zorn, Anna") < seite["etage"].index("Adler, Zoe")
              and seite["name"].index("Adler, Zoe") < seite["name"].index("Zorn, Anna"),
              "Mieten je Monat: Sortierung umschaltbar, nach Nachname oder Etage")
        with mv.app.test_request_context("/monatsuebersicht"):
            h = mv.monatsuebersicht()
        with mv.app.test_request_context("/statistik"):
            st = mv.statistik()
        pruef(h.index("Adler, Zoe") < h.index("Zorn, Anna") and st.index("Adler, Zoe") < st.index("Zorn, Anna"),
              "Nachname ist die Voreinstellung, auch in der Statistik")
        stufe_z_dashboard(mv)
    finally:
        dbm.DB_PATH = alt


# ─────────────────────────────────────────────────────────────────────────────
# C. Seed & Rechenkern
# ─────────────────────────────────────────────────────────────────────────────
def stufe_c_seed_rechenkern(mv, db, tmp):
    stufe("C. Seed & Rechenkern")
    import sqlite3
    dbf = str(Path(tmp) / "preview.db")
    con = sqlite3.connect(dbf); con.row_factory = sqlite3.Row

    t = date.today()
    ey, em = _monat_offset(t.year, t.month, -1)
    ende = f"{ey:04d}-{em:02d}"
    akt = f"{t.year:04d}-{t.month:02d}"
    mx = con.execute("SELECT MAX(zugeordnet_monat) FROM zahlung "
                     "WHERE zugeordnet_monat IS NOT NULL").fetchone()[0]
    pruef(mx == ende, "Demodaten datumsrelativ: letzter Zahlungsmonat = Vormonat",
          f"mx={mx} erwartet {ende}")
    offen = con.execute("SELECT COUNT(*) FROM zahlung WHERE zugeordnet_monat=?", (akt,)).fetchone()[0]
    pruef(offen == 0, "Aktueller Monat offen (Import-Ziel)", f"{offen} Zahlungen im akt. Monat")

    # NK-Verteilung: Rechenkern laeuft, verteilt sinnvoll
    nk = con.execute("SELECT id, jahr FROM nk_jahr WHERE gesamt_kosten>0 LIMIT 1").fetchone()
    con.close()
    if not pruef(nk is not None, "Demo enthaelt eine NK-Abrechnung mit Kosten"):
        return
    with db.conn() as c:
        mv._nk_berechnen(c, nk["id"], nk["jahr"])
        kosten = c.execute("SELECT gesamt_kosten FROM nk_jahr WHERE id=?", (nk["id"],)).fetchone()[0]
        summe = c.execute("SELECT COALESCE(SUM(nk_anteil),0) FROM nk_abrechnung WHERE nk_jahr_id=?",
                          (nk["id"],)).fetchone()[0]
        pruef(abs(summe - kosten) < 0.5, "Ohne Inklusivmieter wird alles verteilt",
              f"verteilt {summe:.2f} von {kosten:.2f}")
        # vz_neu ist per Default NULL (kein automatischer Anpassungstext)
        offene = c.execute("SELECT COUNT(*) FROM nk_abrechnung WHERE nk_jahr_id=? AND vz_neu IS NULL",
                           (nk["id"],)).fetchone()[0]
        gesamt = c.execute("SELECT COUNT(*) FROM nk_abrechnung WHERE nk_jahr_id=?", (nk["id"],)).fetchone()[0]
        pruef(offene == gesamt and gesamt > 0, "VZ-neu ist ueberall leer (keine Auto-Freigabe)")

        # Invariante: Inklusivmieter (nk_pflichtig=0) wird NICHT abgerechnet und
        # sein Anteil NICHT auf die anderen umgelegt (Leerstand-Logik).
        m = c.execute("SELECT id, name FROM mieter WHERE liegenschaft="
                      "(SELECT liegenschaft FROM nk_jahr WHERE id=?) AND qm>0 LIMIT 1",
                      (nk["id"],)).fetchone()
        andere = c.execute("SELECT mieter_id, nk_anteil FROM nk_abrechnung WHERE nk_jahr_id=? "
                           "AND mieter_id!=?", (nk["id"], m["id"])).fetchall()
        vorher = {r["mieter_id"]: r["nk_anteil"] for r in andere}
        c.execute("UPDATE mieter SET nk_pflichtig=0 WHERE id=?", (m["id"],))
        mv._nk_berechnen(c, nk["id"], nk["jahr"])
        weg = c.execute("SELECT COUNT(*) FROM nk_abrechnung WHERE nk_jahr_id=? AND mieter_id=?",
                        (nk["id"], m["id"])).fetchone()[0]
        pruef(weg == 0, "Inklusivmieter bekommt keine Abrechnungszeile")
        nachher = {r["mieter_id"]: r["nk_anteil"] for r in
                   c.execute("SELECT mieter_id, nk_anteil FROM nk_abrechnung WHERE nk_jahr_id=?",
                             (nk["id"],)).fetchall()}
        unveraendert = all(abs(nachher.get(mid, 0) - a) < 0.01 for mid, a in vorher.items())
        pruef(unveraendert, "Anteil der uebrigen Mieter bleibt gleich (kein Umlegen des Leerstands)")
        vermieteranteil = kosten - sum(nachher.values())
        pruef(vermieteranteil > 0.01, "Nicht umlagefaehiger Anteil laeuft beim Vermieter auf",
              f"{vermieteranteil:.2f}")

        # vz_manuell schuetzt von Hand gesetzte Vorauszahlung
        row = c.execute("SELECT id FROM nk_abrechnung WHERE nk_jahr_id=? LIMIT 1", (nk["id"],)).fetchone()
        c.execute("UPDATE nk_abrechnung SET nk_vz=777.0, vz_manuell=1 WHERE id=?", (row["id"],))
        mv._nk_berechnen(c, nk["id"], nk["jahr"])
        behalten = c.execute("SELECT nk_vz FROM nk_abrechnung WHERE id=?", (row["id"],)).fetchone()[0]
        pruef(abs(behalten - 777.0) < 0.01, "Manuelle Vorauszahlung ueberlebt Neuberechnung")

        # Rueckgaengig-Stapel: Snapshot -> Aenderung -> Undo stellt wieder her
        u = c.execute("SELECT id, mieter_id, techem FROM nk_abrechnung WHERE nk_jahr_id=? LIMIT 1",
                      (nk["id"],)).fetchone()
        alt = u["techem"] or 0
        mv._nk_undo_push(c, nk["id"])
        c.execute("UPDATE nk_abrechnung SET techem=55.5 WHERE id=?", (u["id"],))
        wieder = mv._nk_undo_pop(c, nk["id"])
        zurueck = c.execute("SELECT techem FROM nk_abrechnung WHERE nk_jahr_id=? AND mieter_id=?",
                            (nk["id"], u["mieter_id"])).fetchone()[0]
        pruef(wieder and abs((zurueck or 0) - alt) < 0.01, "NK-Undo stellt vorherigen Zustand wieder her")
        pruef(mv._nk_undo_count(c, nk["id"]) == 0, "Undo entfernt den benutzten Snapshot")

        # Umlageschluessel je Position (Personen, je Einheit, eigener Wert)
        c.execute("UPDATE mieter SET nk_pflichtig=1")
        basis, s, e = mv._nk_basis(c, nk["id"], nk["jahr"])
        mv._nk_berechnen(c, nk["id"], nk["jahr"])
        nur_qm = {r["mieter_id"]: r["nk_anteil"] for r in c.execute(
            "SELECT mieter_id, nk_anteil FROM nk_abrechnung WHERE nk_jahr_id=?", (nk["id"],))}
        pos = c.execute("SELECT id FROM nk_kostenpos WHERE nk_jahr_id=? AND betrag_gesamt>0 "
                        "ORDER BY sort_order, id LIMIT 3", (nk["id"],)).fetchall()
        if pruef(len(pos) == 3 and len(basis) >= 2, "Demo hat >=3 Positionen und >=2 Mieter fuer Schluessel-Test"):
            for p, sch in zip(pos, ["personen", "einheit", "wert"]):
                c.execute("UPDATE nk_kostenpos SET schluessel=? WHERE id=?", (sch, p["id"]))
            for i, m in enumerate(basis):
                c.execute("INSERT OR REPLACE INTO nk_verteiler (nk_jahr_id, mieter_id, personen, wert) "
                          "VALUES (?,?,?,?)", (nk["id"], m["id"], 1 + i % 3, 10.0 + i))
            mv._nk_berechnen(c, nk["id"], nk["jahr"])
            rows = c.execute("SELECT mieter_id, nk_anteil, anteil_detail FROM nk_abrechnung "
                             "WHERE nk_jahr_id=?", (nk["id"],)).fetchall()
            summe = sum(r["nk_anteil"] for r in rows)
            pruef(abs(summe - kosten) < 0.5, "Gemischte Schluessel verteilen die Gesamtkosten vollstaendig",
                  f"{summe:.2f} vs {kosten:.2f}")
            pruef(any(abs(r["nk_anteil"] - nur_qm.get(r["mieter_id"], 0)) > 0.01 for r in rows),
                  "Schluesselwechsel veraendert die Anteile")
            tage = {m["id"]: mv._tage_im_zeitraum(m["mietbeginn"], m["mietende"], s, e) for m in basis}
            wp = {m["id"]: (1 + i % 3) * tage[m["id"]] for i, m in enumerate(basis)}
            ww = {m["id"]: 10.0 + i for i, m in enumerate(basis)}
            det = {r["mieter_id"]: {d["kp_id"]: d for d in json.loads(r["anteil_detail"])} for r in rows}
            pruef(all(abs(det[mid][pos[0]["id"]]["quote"] - wp[mid] / sum(wp.values())) < 1e-9 for mid in det),
                  "Personen-Quote = Personen x Tage / Summe")
            pruef(all(abs(det[mid][pos[2]["id"]]["quote"] - ww[mid] / sum(ww.values())) < 1e-9 for mid in det),
                  "Eigener Wert wird ohne Zeitgewichtung verteilt")
            pruef(all(abs(sum(d["mieter_anteil"] for d in det[r["mieter_id"]].values()) - r["nk_anteil"]) < 0.05
                      for r in rows), "Positionsanteile summieren sich zum NK-Anteil")
            mv._nk_undo_push(c, nk["id"])
            c.execute("UPDATE nk_kostenpos SET schluessel='qm' WHERE nk_jahr_id=?", (nk["id"],))
            c.execute("DELETE FROM nk_verteiler WHERE nk_jahr_id=?", (nk["id"],))
            mv._nk_undo_pop(c, nk["id"])
            n_s = c.execute("SELECT COUNT(*) FROM nk_kostenpos WHERE nk_jahr_id=? AND schluessel!='qm'",
                            (nk["id"],)).fetchone()[0]
            n_v = c.execute("SELECT COUNT(*) FROM nk_verteiler WHERE nk_jahr_id=?", (nk["id"],)).fetchone()[0]
            pruef(n_s == 3 and n_v == len(basis), "Undo stellt Umlageschluessel und Verteilerwerte wieder her")


# ─────────────────────────────────────────────────────────────────────────────
# D. Smoke aller Routen (oeffentlich + App-Seiten via Sandbox-Session)
# ─────────────────────────────────────────────────────────────────────────────
OEFFENTLICH = ["/", "/faq", "/impressum", "/datenschutz", "/ratgeber-fuer-private-vermieter",
               "/mieterverwaltung-vs-excel", "/notion-vs-mieterverwaltung", "/mietzahlungen-verwalten",
               "/excel-alternative-fuer-vermieter", "/mieter-zahlt-nicht",
               "/nebenkostenabrechnung-software", "/anlage-v-umgelegte-kosten", "/vermieter-software", "/vermieter-software-kostenlos", "/vermieter-software-mac", "/notion-mieterverwaltung",
               "/ratgeber", "/techem-heizkostenabrechnung-einlesen"]
APP_SEITEN = ["/dashboard", "/monatsuebersicht", "/mieter", "/mieter/drucken", "/zahlungen", "/zahlungen/aufraeumen", "/zahlungen/abschliessen",
              "/vorauszahlungen?jahr=2025", "/nk", "/hk",
              "/vv?jahr=2025", "/liegenschaften", "/mandanten", "/upload", "/absender", "/statistik",
              "/wohneinheiten", "/leerstand", "/vorgaenge", "/vorgaenge?status=alle",
              "/vorgaenge?status=erledigt", "/dokumente", "/zaehler", "/suche", "/suche?q=a",
              "/suche?q=Rosenweg"]


def stufe_d_smoke(mv):
    stufe("D. Route-Smoke")
    c = mv.app.test_client()
    # Download-Knoepfe: direkte Datei des neuesten Releases (Tag ohne Netz vorgegeben)
    echt = mv._neuester_tag
    mv._neuester_tag = lambda: "v2026.01.01-01"
    try:
        for ziel, datei in (("mac", "arm64.dmg"), ("mac-intel", "x86_64.dmg"),
                            ("windows", "windows-x64-setup.exe"), ("windows-zip", "windows-x64.zip")):
            r = c.get(f"/download/{ziel}", base_url="https://mieterverwaltung.org")
            pruef(r.status_code == 302 and r.headers.get("Location", "").endswith(
                  f"/releases/download/v2026.01.01-01/Mieterverwaltung-v2026.01.01-01-{datei}"),
                  f"/download/{ziel} -> {datei}")
        pruef(c.get("/download/linux", base_url="https://mieterverwaltung.org").status_code == 404,
              "/download/<unbekannt> -> 404")
        mv._neuester_tag = lambda: None
        r = c.get("/download/windows", base_url="https://mieterverwaltung.org")
        pruef(r.status_code == 302 and r.headers.get("Location", "").endswith("/releases/latest"),
              "/download/windows ohne GitHub-Antwort -> Release-Seite")
    finally:
        mv._neuester_tag = echt
    start = (HIER / "live" / "templates" / "homepage.html").read_text(encoding="utf-8")
    pruef('href="/download/mac"' in start and 'href="/download/windows"' in start
          and 'href="/download/mac-intel"' in start, "Startseite: Download-Knoepfe Mac, Intel, Windows")
    pruef("Welche Datei passt?" in start and "getHighEntropyValues" in start and "/download/mac-intel" in start
          and "Über diesen Mac" in start, "Startseite: Systemerkennung und Hilfe zur passenden Datei")
    pruef(start.count('class="btn btn-ink" href="/download/mac"') == start.count('class="btn btn-ink" href="/download/mac-intel"') == 3,
          "Startseite: neben jedem Mac-Knopf steht der Intel-Knopf")
    # "Projekt unterstuetzen": nur PayPal-Adressen, ohne Link nirgends sichtbar, mit Link auf Startseite + Datenschutz
    pruef(mv._unterstuetzen_url("https://paypal.me/beispiel") == "https://paypal.me/beispiel"
          and mv._unterstuetzen_url("https://example.com/paypal.me/x") == ""
          and mv._unterstuetzen_url("javascript:alert(1)") == "", "Unterstuetzen-Link: nur PayPal-Adressen")
    alt_u = mv.UNTERSTUETZEN_URL
    try:
        mv.UNTERSTUETZEN_URL = ""
        leer = c.get("/", base_url="https://mieterverwaltung.org").data.decode()
        mv.UNTERSTUETZEN_URL = "https://paypal.me/beispiel"
        mit = c.get("/", base_url="https://mieterverwaltung.org").data.decode()
        ds_mit = c.get("/datenschutz", base_url="https://mieterverwaltung.org").data.decode()
        pruef("btn-paypal" not in leer and 'class="btn btn-pp"' in mit and 'class="btn-paypal gross"' in mit
              and "https://paypal.me/beispiel" in mit and "Spendenquittung" in mit
              and "Projekt unterstützen über PayPal" in ds_mit,
              "Unterstuetzen-Knopf: nur mit Link, dann oben + unten auf der Startseite und im Datenschutz")
    finally:
        mv.UNTERSTUETZEN_URL = alt_u
    # Auffindbarkeit "kostenlose Mieterverwaltung" (Suche + KI) nicht still verlieren
    hp = (HIER / "live" / "templates" / "homepage.html").read_text(encoding="utf-8")
    rb = (HIER / "live" / "robots.txt").read_text(encoding="utf-8")
    pruef("<title>Kostenlose Mieterverwaltung" in hp and '"isAccessibleForFree": true' in hp
          and "Ist die Mieterverwaltung kostenlos?" in hp and "Claude-SearchBot" in rb and "OAI-SearchBot" in rb
          and "kostenlose Mieterverwaltung" in (HIER / "live" / "llms.txt").read_text(encoding="utf-8"),
          "SEO/KI: Titel, Schema, FAQ, robots und llms.txt tragen 'kostenlose Mieterverwaltung'")
    # Die herunterladbare App hat keinen Techem-PDF-Import (nicht aus der privaten Fassung uebernommen):
    # keine Seite darf ihn versprechen.
    tpl = HIER / "live" / "templates"
    verboten = ("Techem-PDF eingelesen", "Techem ohne Abtippen", "automatisch je Mieter einlesen",
                "Techem-Gesamtabrechnung als PDF hoch", "Texterkennung läuft lokal auf deinem Rechner. Techem",
                "Nachweisseite ausgeschnitten", "liest sich von selbst ein")
    treffer = [f"{f.name}: {v}" for f in tpl.glob("*.html") for v in verboten
               if v in f.read_text(encoding="utf-8")]
    pruef(not treffer, "Website verspricht keinen Techem-PDF-Import", "; ".join(treffer[:3]))
    for u in OEFFENTLICH:
        r = c.get(u, base_url="https://mieterverwaltung.org")
        pruef(r.status_code == 200, f"oeffentlich {u}", f"HTTP {r.status_code}")
    # App-Seiten in einer Sandbox-Session
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    for u in APP_SEITEN:
        r = c.get(u, headers={"X-Forwarded-For": "10.0.0.1"})
        pruef(r.status_code in (200, 302), f"App-Seite {u}", f"HTTP {r.status_code}")
    # Zahlungsverlauf pro Mieter/Jahr
    import sqlite3
    # Druckbare Mieterliste
    md = c.get("/mieter/drucken", headers={"X-Forwarded-For": "10.0.0.1"})
    mdh = md.data.decode()
    pruef(md.status_code == 200 and "Mieterliste" in mdh and "Mietzeitraum" in mdh
          and "aktive" in mdh,
          "Mieterliste-Druckansicht rendert (Kondition + Summenzeile)")
    mid = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db")).execute(
        "SELECT id FROM mieter LIMIT 1").fetchone()
    if mid:
        r = c.get(f"/mieter/{mid[0]}/zahlungsverlauf?jahr=2025",
                  headers={"X-Forwarded-For": "10.0.0.1"})
        html = r.data.decode()
        pruef(r.status_code == 200, "App-Seite /mieter/<id>/zahlungsverlauf",
              f"HTTP {r.status_code}")
        pruef("Zahlungsverlauf" in html and "Soll" in html and "Differenz" in html,
              "Zahlungsverlauf zeigt die Soll/Ist-Monatstabelle")
    # Aufraeumen: Vorschau zeigt eine Trefferzahl (nicht-destruktiv)
    rv = c.get("/zahlungen/aufraeumen?vor_jahr=2100", headers={"X-Forwarded-For": "10.0.0.1"})
    pruef(rv.status_code == 200 and "würden" in rv.data.decode(),
          "Aufraeumen-Vorschau rendert eine Trefferzahl")
    # Zahlung aufteilen: Formular + Guard (Summe muss stimmen) + Ausfuehrung
    zr = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db")).execute(
        "SELECT id, betrag FROM zahlung WHERE betrag > 1 LIMIT 1").fetchone()
    if zr:
        zid, betrag = zr[0], round(zr[1], 2)
        hdr = {"X-Forwarded-For": "10.0.0.1"}
        rg = c.get(f"/zahlung/{zid}/aufteilen", headers=hdr)
        pruef(rg.status_code == 200 and "Originalbetrag" in rg.data.decode(),
              "Aufteilen-Formular rendert")
        # falsche Summe -> Original bleibt bestehen
        c.post(f"/zahlung/{zid}/aufteilen", headers=hdr,
               data={"betrag": ["1.00", "1.00"], "monat": ["", ""], "kaution": ["1"]})
        noch_da = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db")).execute(
            "SELECT 1 FROM zahlung WHERE id=?", (zid,)).fetchone() is not None
        pruef(noch_da, "Aufteilen lehnt falsche Summe ab (Original bleibt)")
        # richtige Summe -> Original wird ersetzt
        h1 = round(betrag / 2, 2); h2 = round(betrag - h1, 2)
        c.post(f"/zahlung/{zid}/aufteilen", headers=hdr,
               data={"betrag": [str(h1), str(h2)], "monat": ["2025-01", ""], "kaution": ["1"]})
        weg = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db")).execute(
            "SELECT 1 FROM zahlung WHERE id=?", (zid,)).fetchone() is None
        pruef(weg, "Aufteilen ersetzt das Original bei korrekter Summe")
        # Sandbox-Lock freigeben, damit Stufe E sauber reservieren kann
        try:
            (Path(mv.DATA_DIR) / "sandbox_lock.json").unlink()
        except OSError:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# E. Sandbox / Demo-Logik
# ─────────────────────────────────────────────────────────────────────────────
def stufe_e_sandbox(mv, tmp):
    stufe("E. Sandbox & Demo-Logik")
    c = mv.app.test_client()
    # /live richtet Sandbox ein und leitet auf /dashboard
    r = c.get("/live")
    pruef(r.status_code in (301, 302) and "/dashboard" in r.headers.get("Location", ""),
          "/live richtet Sandbox ein und leitet auf /dashboard")
    # Direktaufruf /dashboard ohne Session -> /live
    c2 = mv.app.test_client()
    r = c2.get("/dashboard")
    pruef(r.status_code in (301, 302) and "/live" in r.headers.get("Location", ""),
          "Direktes /dashboard ohne Session -> /live")
    # Banner auf /dashboard mit Session
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    h = c.get("/dashboard", headers={"X-Forwarded-For": "1.1.1.1"}).data.decode()
    pruef("Live-Demo zum Ausprobieren" in h, "Sandbox-Banner erscheint auf /dashboard")
    pruef("sb-reset-t" in h and "data-reset-in" in h, "Reset-Countdown im Banner")
    pruef("Willkommen in der Live-Demo" in h, "Willkommens-Overlay vorhanden")
    # Reservierung: IP1 darf, IP2 blockiert
    r1 = c.post("/mieter/neu", data={}, headers={"X-Forwarded-For": "1.1.1.1"}, follow_redirects=True)
    pruef("testet jemand anderes" not in r1.data.decode(), "IP1 reserviert die Sandbox")
    cc = mv.app.test_client()
    with cc.session_transaction() as s:
        s["readonly_demo"] = True
    r2 = cc.post("/mieter/neu", data={}, headers={"X-Forwarded-For": "2.2.2.2"}, follow_redirects=True)
    pruef("testet jemand anderes" in r2.data.decode(), "IP2 wird waehrend Reservierung blockiert")
    # Cron-Reset: ohne Token 403
    pruef(mv.app.test_client().get("/cron/reset-demo").status_code == 403,
          "/cron/reset-demo ohne Token -> 403")
    # Beispiel-CSV: aktueller Monat, ein Mieter drin
    t = date.today()
    csvt = c.get("/beispiel-kontoauszug.csv").data.decode("utf-8-sig")
    pruef(f"{t.month:02d}/{t.year}" in csvt and "Betrag" in csvt,
          "Beispiel-CSV trifft aktuellen Monat")
    # Import-Deckel im Demo: max 10 Buchungen
    rows = ["Datum;Valuta;Betrag;Waehrung;Name;Nummer;Bank;Zweck;Konto"]
    for i in range(14):
        rows.append(f"0{(i%9)+1}.01.2026;0{(i%9)+1}.01.2026;{500+i};EUR;Zahler {i};"
                    f"DE1250010517064848989{i};INGDDEFF;Miete;DE00")
    import io as _io
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    c.post("/mieter/neu", data={}, headers={"X-Forwarded-For": "1.1.1.1"})  # Reservierung sichern
    c.post("/upload", data={"csv": (_io.BytesIO("\n".join(rows).encode()), "k.csv")},
           headers={"X-Forwarded-For": "1.1.1.1"}, content_type="multipart/form-data")
    import sqlite3
    con = sqlite3.connect(str(Path(tmp) / "preview.db"))
    log = con.execute("SELECT n_neu, n_ausgaben FROM import_log ORDER BY id DESC LIMIT 1").fetchone()
    con.close()
    tot = (log[0] + log[1]) if log else -1
    pruef(0 < tot <= mv.DEMO_MAX_IMPORT, f"Demo-Import kappt bei {mv.DEMO_MAX_IMPORT}", f"importiert {tot}")


# ─────────────────────────────────────────────────────────────────────────────
# H. Login per E-Mail + Passwort vergessen (eigene Wegwerf-demo_users.json)
# ─────────────────────────────────────────────────────────────────────────────
def stufe_h_login_reset(mv, tmp):
    stufe("H. Login & Passwort-Reset")
    import json as _json, re as _re
    from werkzeug.security import generate_password_hash
    alt_file, alt_mail = mv.DEMO_USERS_FILE, mv._send_mail
    mv.DEMO_USERS_FILE = Path(tmp) / "demo_users.json"
    mv.DEMO_USERS_FILE.write_text(_json.dumps({
        "secret_key": "x", "admin_email": "admin@example.org",
        "admin_pw_hash": generate_password_hash("altes-admin-pw"),
        "users": {"anna": {"pw_hash": generate_password_hash("anna-pw-123"),
                           "email": "anna@example.org", "created": date.today().isoformat()}}}))
    post = []
    mv._send_mail = lambda to, subj, body: post.append((to, body))
    try:
        c = mv.app.test_client()
        pruef("Passwort vergessen" in c.get("/login").data.decode(), "/login zeigt 'Passwort vergessen'")
        r = c.post("/login", data={"username": "Admin@Example.org", "password": "altes-admin-pw"})
        pruef(r.status_code in (301, 302) and "/demo/admin" in r.headers.get("Location", ""),
              "Admin-Login per E-Mail -> /demo/admin")
        r = mv.app.test_client().post("/login", data={"username": "admin@example.org", "password": "falsch"})
        pruef("falsch" in r.data.decode(), "Admin mit falschem Passwort abgewiesen")
        r = mv.app.test_client().post("/login", data={"username": "anna@example.org", "password": "anna-pw-123"})
        pruef(r.status_code in (301, 302), "Demo-Nutzer-Login per E-Mail")
        # Reset: unbekannte Adresse -> gleiche Antwort, keine Mail
        c = mv.app.test_client()
        h1 = c.post("/login/passwort-vergessen", data={"email": "nix@example.org"}).data.decode()
        pruef("unterwegs" in h1 and not post, "Unbekannte Adresse: neutrale Antwort, keine Mail")
        c.post("/login/passwort-vergessen", data={"email": "admin@example.org"})
        m = _re.search(r"t=([A-Za-z0-9_-]+)", post[-1][1]) if post else None
        pruef(bool(m) and post[-1][0] == "admin@example.org", "Reset-Mail mit Link an Admin")
        tok = m.group(1) if m else ""
        pruef("https://" in (post[-1][1] if post else ""), "Reset-Link ist https")
        pruef(tok not in mv.DEMO_USERS_FILE.read_text(), "Token nur gehasht gespeichert")
        r = c.post("/login/neues-passwort", data={"t": tok, "pw1": "kurz", "pw2": "kurz"})
        pruef("10 Zeichen" in r.data.decode(), "Zu kurzes Passwort abgelehnt")
        r = c.post("/login/neues-passwort", data={"t": tok, "pw1": "neues-admin-pw", "pw2": "neues-admin-pw"})
        pruef(r.status_code in (301, 302), "Neues Passwort gespeichert")
        r = mv.app.test_client().post("/login", data={"username": "admin@example.org", "password": "neues-admin-pw"})
        pruef("/demo/admin" in r.headers.get("Location", ""), "Login mit neuem Admin-Passwort")
        r = c.get("/login/neues-passwort?t=" + tok)
        pruef("abgelaufen" in r.data.decode(), "Reset-Link ist nur einmal verwendbar")
        for _ in range(5):
            mv.app.test_client().post("/login/passwort-vergessen", data={"email": "anna@example.org"})
        n = sum(1 for to, _ in post if to == "anna@example.org")
        pruef(n == mv.RESET_MAX_PRO_STUNDE, f"Reset-Mails gedeckelt auf {mv.RESET_MAX_PRO_STUNDE}/h", f"{n} Mails")
        r = mv.app.test_client().get("/login/passwort-vergessen")
        pruef(r.status_code == 200 and "noindex" in r.headers.get("X-Robots-Tag", ""),
              "Reset-Seite oeffentlich erreichbar und noindex")
    finally:
        mv.DEMO_USERS_FILE, mv._send_mail = alt_file, alt_mail


# ─────────────────────────────────────────────────────────────────────────────
# P. Demo-Konten aufraeumen: Ablauf nach 7 Tagen loescht ALLES (Zusage an Kunden)
# ─────────────────────────────────────────────────────────────────────────────
def stufe_p_aufraeumen(mv, tmp):
    stufe("P. Demo-Konten aufraeumen")
    import json as _json
    from datetime import timedelta
    from werkzeug.security import generate_password_hash
    data = Path(tmp) / "aufraeumen"
    data.mkdir(parents=True, exist_ok=True)
    alt_file, alt_dir = mv.DEMO_USERS_FILE, mv.DATA_DIR
    mv.DEMO_USERS_FILE = data / "demo_users.json"
    mv.DATA_DIR = data
    heute = date.today()
    alt = (heute - timedelta(days=mv.DEMO_ACCOUNT_LIFETIME_DAYS)).isoformat()
    users = {
        "frisch":   {"pw_hash": "x", "created": heute.isoformat()},
        "alt":      {"pw_hash": "x", "created": alt},
        "gesperrt": {"pw_hash": "x", "created": alt, "locked": True},
        "verl":     {"pw_hash": "x", "created": alt,
                     "expires": (heute + timedelta(days=30)).isoformat()},
    }
    mv.DEMO_USERS_FILE.write_text(_json.dumps({"secret_key": "x", "users": users,
        "admin_pw_hash": generate_password_hash("a")}))
    for u in list(users) + ["waise"]:
        (data / f"demo_{u}.db").write_text("x")
        for sub in ("belege", "briefe", "dokumente"):
            (data / sub / u).mkdir(parents=True, exist_ok=True)
            (data / sub / u / "datei.pdf").write_text("x")
    (data / "demo_alt.db-journal").write_text("x")
    for sub in ("belege", "briefe", "dokumente"):
        (data / sub / "preview").mkdir(parents=True, exist_ok=True)
    (data / "demo.db").write_text("x")
    try:
        entfernt = mv._demo_aufraeumen()
        rest = _json.loads(mv.DEMO_USERS_FILE.read_text())["users"]
        pruef(set(rest) == {"frisch", "verl"}, "Abgelaufene Konten (auch gesperrte) entfernt",
              str(sorted(rest)))
        for u in ("alt", "gesperrt", "waise"):
            weg = not (data / f"demo_{u}.db").exists() and not any(
                (data / sub / u).exists() for sub in ("belege", "briefe", "dokumente"))
            pruef(weg, f"Daten von '{u}' komplett geloescht (DB, Belege, Briefe, Dokumente)")
        pruef(not (data / "demo_alt.db-journal").exists(), "SQLite-Nebendateien mitgeloescht")
        for u in ("frisch", "verl"):
            da = (data / f"demo_{u}.db").exists() and (data / "belege" / u / "datei.pdf").exists() \
                and (data / "dokumente" / u / "datei.pdf").exists()
            pruef(da, f"Daten von aktivem Konto '{u}' bleiben")
        pruef((data / "belege" / "preview").exists() and (data / "demo.db").exists(),
              "Sandbox-Daten (preview, demo.db) bleiben")
        pruef(len(entfernt) >= 3, "Rueckgabe nennt die Loeschungen", str(entfernt))
        # Cron mit Token raeumt auf
        (data / "cron_token.txt").write_text("tok123")
        import demo_seed
        demo_seed.seed(data / "preview.db")
        (data / "demo_waise2.db").write_text("x")
        r = mv.app.test_client().get("/cron/reset-demo?token=tok123")
        pruef(r.status_code == 200 and not (data / "demo_waise2.db").exists(),
              "/cron/reset-demo raeumt verwaiste Demo-DBs auf", r.get_data(as_text=True)[:80])
        pruef(not (data / "dokumente" / "preview").exists(),
              "/cron/reset-demo leert die Dokumentablage der Sandbox")
        # Reservierte Namen: Registrierung als "Preview" bekommt nicht die Sandbox-Ordner
        alt_mail = mv._send_demo_credentials_mail
        mv._send_demo_credentials_mail = lambda *a, **k: None
        alt_bot, alt_erl = mv._bot_verdacht, mv._formular_erlaubt
        mv._bot_verdacht = lambda *a, **k: False
        mv._formular_erlaubt = lambda *a, **k: True
        try:
            mv.app.test_client().post("/demo/registrieren",
                                      data={"name": "Preview", "email": "p@example.org"})
        finally:
            mv._send_demo_credentials_mail = alt_mail
            mv._bot_verdacht, mv._formular_erlaubt = alt_bot, alt_erl
        rest = _json.loads(mv.DEMO_USERS_FILE.read_text())["users"]
        neu = [u for u in rest if u.startswith("preview")]
        pruef(neu and "preview" not in rest, "Registrierung als 'Preview' bekommt eigene Kennung", str(neu))
    finally:
        mv.DEMO_USERS_FILE, mv.DATA_DIR = alt_file, alt_dir


# ─────────────────────────────────────────────────────────────────────────────
# O. Oeffentliches Repo: keine privaten Adressen/Server im Code, Matomo nur auf der Website
# ─────────────────────────────────────────────────────────────────────────────
def stufe_u_update_sicherung(mv, tmp):
    stufe("U. Sicherung vor Update (Desktop)")
    d = Path(tmp) / "upd"
    d.mkdir(parents=True, exist_ok=True)
    dbf = d / "mietverwaltung.db"
    pruef(mv._sicherung_vor_update(d, dbf, "v1") is None, "Erster Start ohne Datenbank: keine Sicherung")
    dbf.write_bytes(b"alt-stand")
    pruef(mv._sicherung_vor_update(d, dbf, "v1") is None, "Gleiche Version: keine Sicherung")
    s = mv._sicherung_vor_update(d, dbf, "v2")
    pruef(s is not None and s.read_bytes() == b"alt-stand" and "vor-v2_bisher-v1" in s.name,
          "Versionswechsel: Datenbank vor der Anpassung kopiert", str(s))
    for i in range(3, 3 + mv.SICHERUNGEN_VOR_UPDATE + 2):
        mv._sicherung_vor_update(d, dbf, f"v{i}")
    pruef(len(list((d / "sicherungen").glob("*_vor-*.db"))) == mv.SICHERUNGEN_VOR_UPDATE,
          f"Hoechstens {mv.SICHERUNGEN_VOR_UPDATE} Sicherungen bleiben")
    launcher = (HIER / "desktop" / "launcher.py").read_text(encoding="utf-8")
    pruef(launcher.index("_sicherung_vor_update(") < launcher.index("db.init()"),
          "Launcher sichert VOR db.init()")
    pruef("protokoll.txt" in launcher and "excepthook" in launcher and "MessageBoxW" in launcher,
          "Launcher: Startprotokoll und Fehlerfenster (Windows startet ohne Konsole)")
    pruef("APPDATA" in launcher and "laufend.port" in launcher and "pystray" in launcher,
          "Launcher: Windows-Datenordner, Einzelinstanz, Infobereich")
    pruef("laufend.lock" in launcher and "msvcrt.locking" in launcher and "fcntl.flock" in launcher,
          "Launcher: Startsperre auch waehrend eines langsamen Starts")
    pruef("icon.notify(" in launcher and "BEENDEN_BEKANNT" in launcher and "run(setup=" in launcher,
          "Launcher: Start-Hinweis zum Infobereich, bis einmal ueber das Symbol beendet wurde")
    bw = (HIER / "desktop" / "build_windows.sh").read_text(encoding="utf-8")
    pruef("Datenschutz-Sperre" in bw and "ls-files" in bw and "pystray._win32" in bw,
          "Windows-Build: nur Git-Dateien, Datensperre, Infobereich-Modul")
    iss = (HIER / "desktop" / "installer.iss").read_text(encoding="utf-8")
    pruef("PrivilegesRequired=lowest" in iss and "taskkill" in iss and "{app}\\_internal" in iss
          and "ISCC" in bw and "-setup.exe" in bw,
          "Windows-Installer: ohne Adminrechte, beendet laufende App, raeumt Vorversion")
    hinweis = HIER / "desktop" / "installer-hinweis.txt"
    pruef("--version-file version_info.txt" in bw and "ProductName" in bw and "ProductVersion" in bw
          and "VersionInfoProductName=" in iss and "InfoBeforeFile=installer-hinweis.txt" in iss
          and hinweis.exists() and hinweis.read_bytes().startswith(b"\xef\xbb\xbf")
          and "Nicht mehr nach Updates fragen" in hinweis.read_text(encoding="utf-8-sig"),
          "Windows (SignPath): Produktname/Version in exe und Setup, Datenschutzhinweis im Installer")
    readme = (HIER / "oeffentlich" / "README.md")
    if readme.exists():
        rd = readme.read_text(encoding="utf-8")
        pruef("## Code signing policy" in rd and "## Datenschutz" in rd and "Rollen" in rd
              and "#code-signing-policy" in (HIER / "live" / "templates" / "homepage.html").read_text(encoding="utf-8")
              and "#code-signing-policy" in (HIER / "oeffentlich" / "release-notes.md").read_text(encoding="utf-8"),
              "SignPath: Code signing policy + Datenschutz im README, verlinkt von Startseite und Release")
    wf = HIER / "oeffentlich" / "github" / "workflows" / "windows.yml"
    if wf.exists():  # nur im Entwicklungs-Repo; im oeffentlichen liegt sie unter .github
        w = wf.read_text(encoding="utf-8")
        pruef("build_windows.sh" in w and "Starttest" in w and "gh release upload" in w and "Server bereit" in w and "windows-vorschau" in w and "unins000.exe" in w and "-setup.exe" in w,
              "Windows-Workflow: bauen, Starttest, ans Release haengen")


def stufe_n_datenordner(tmp):
    """Desktop: Datenordner waehlbar (iCloud usw.), Sperre gegen zwei Rechner gleichzeitig,
    taegliche Sicherung lokal, Umzug ohne Datenverlust, App sperrt sich nach Uebernahme."""
    stufe("N. Datenordner, Sperre, Umzug (Desktop)")
    ntmp = Path(tmp) / "datenordner"
    ntmp.mkdir(parents=True, exist_ok=True)
    code = r"""
import os, sys, json, sqlite3
from datetime import date, timedelta
from pathlib import Path
os.environ['MIETVERWALTUNG_LOCAL_ONLY'] = '1'; os.environ['MIETVERWALTUNG_KEIN_NETZ'] = '1'
T = Path(TMP); lokal = T / 'lokal'; cloud = T / 'cloud' / 'Mieterverwaltung'; lokal.mkdir()
os.environ['MIETVERWALTUNG_DB_DATEI'] = str(lokal / 'mietverwaltung.db')
sys.path.insert(0, LIVE); os.chdir(LIVE)
import datenordner as d
r = {}
# Zeiger
r['std'] = d.datenordner(lokal) == (lokal, False)
d.zeiger_schreiben(lokal, cloud)
r['fehlt'] = d.datenordner(lokal) == (cloud, True)
d.zeiger_schreiben(lokal, None)
r['zurueck'] = d.zeiger_lesen(lokal) is None
# Sperre
x = T / 'sp'; x.mkdir()
d.sperre_setzen(x, 'iMac')
r['eigen'] = d.sperre_fremd(x, 'iMac') is None
r['fremd'] = (d.sperre_fremd(x, 'MacBook Air') or {}).get('rechner') == 'iMac'
r['hs_ok'] = d.herzschlag(x, 'iMac') is True
d.sperre_setzen(x, 'MacBook Air')
r['hs_weg'] = d.herzschlag(x, 'iMac') is False
d.sperre_freigeben(x, 'iMac'); r['frei_fremd_bleibt'] = d.sperre_lesen(x) is not None
d.sperre_freigeben(x, 'MacBook Air'); r['frei'] = d.sperre_lesen(x) is None
# Tagessicherung: einmal pro Tag, hoechstens 14
import db, app
db.DB_PATH = lokal / 'mietverwaltung.db'; db.init()
with db.conn() as k:
    k.execute("INSERT INTO liegenschaft (name) VALUES ('Haus Test')")
sich = T / 'sich'
r['ts1'] = d.tagessicherung(db.DB_PATH, sich) is not None
r['ts2'] = d.tagessicherung(db.DB_PATH, sich) is None
for i in range(1, 20):
    d.tagessicherung(db.DB_PATH, sich, heute=date.today() - timedelta(days=i))
r['ts_max'] = len(list(sich.glob('*_mietverwaltung.db'))) == d.TAGESSICHERUNGEN
k2 = sqlite3.connect(sorted(sich.glob('*.db'))[-1])
r['ts_inhalt'] = k2.execute('SELECT name FROM liegenschaft').fetchone()[0] == 'Haus Test'; k2.close()
# Zielpruefung
for name, ziel in (('rel', 'relativ/ordner'), ('innen', str(lokal / 'unter')), ('leer', ''), ('gleich', str(lokal))):
    try:
        d.ziel_pruefen(lokal, ziel); r['zp_' + name] = False
    except d.UmzugFehler:
        r['zp_' + name] = True
# App: Umzug ueber die Seite
(lokal / 'belege' / 'lokal').mkdir(parents=True); (lokal / 'belege' / 'lokal' / 'b.pdf').write_bytes(b'%PDF')
(lokal / 'mietbericht.json').write_text('{}')
app.DATA_DIR = lokal
c = app.app.test_client()
r['404_ohne_launcher'] = c.post('/ueber/datenordner', data={'ziel': str(cloud)}).status_code
app.DATENORDNER_LOKAL = lokal; app.DATENORDNER_RECHNER = 'iMac'
u = c.get('/ueber').get_data(as_text=True)
r['ueber_form'] = 'Datenordner umstellen' in u and 'Zurück in den Standardordner' not in u
r['umzug'] = c.post('/ueber/datenordner', data={'ziel': str(cloud)}).status_code
r['zeiger'] = d.zeiger_lesen(lokal) == cloud
k3 = sqlite3.connect(cloud / 'mietverwaltung.db')
r['kopie_db'] = k3.execute('SELECT name FROM liegenschaft').fetchone()[0] == 'Haus Test'; k3.close()
r['kopie_beleg'] = (cloud / 'belege' / 'lokal' / 'b.pdf').exists() and (cloud / 'mietbericht.json').exists()
r['alt_bleibt'] = (lokal / 'mietverwaltung.db').exists() and (d.umzug_lesen(lokal) or {}).get('nach') == str(cloud)
n = c.get('/dashboard'); r['neustart'] = n.status_code == 409 and 'neu starten' in n.get_data(as_text=True)
app.DATENORDNER_NEUSTART = None
# Zweiter Rechner: Ordner hat schon Daten -> nur umstellen, nichts kopieren
lokal2 = T / 'lokal2'; lokal2.mkdir()
r['vorhanden'] = d.umziehen(lokal2, cloud, 'MacBook Air') == 'vorhanden'
# veralteter Ordner als Ziel abgelehnt
try:
    d.ziel_pruefen(cloud, lokal); r['zp_veraltet'] = False
except d.UmzugFehler:
    r['zp_veraltet'] = True
# zurueck in den Standardordner: alter Stand geht in die Sicherungen
app.DATA_DIR = cloud; db.DB_PATH = cloud / 'mietverwaltung.db'
with db.conn() as k:
    k.execute("INSERT INTO liegenschaft (name) VALUES ('Haus Neu')")
r['rueck'] = c.post('/ueber/datenordner', data={'standard': '1'}).status_code
k4 = sqlite3.connect(lokal / 'mietverwaltung.db')
r['rueck_aktuell'] = k4.execute("SELECT COUNT(*) FROM liegenschaft WHERE name='Haus Neu'").fetchone()[0] == 1; k4.close()
r['rueck_alt_gesichert'] = any((lokal / 'sicherungen').glob('*_veraltet_mietverwaltung.db'))
r['rueck_zeiger'] = d.zeiger_lesen(lokal) is None
app.DATENORDNER_NEUSTART = None
# Uebernahme durch anderen Rechner sperrt die App
app.DATENORDNER_GESPERRT = 'MacBook Air'
g = c.get('/dashboard'); r['gesperrt'] = g.status_code == 423 and 'MacBook Air' in g.get_data(as_text=True)
r['gesperrt_post'] = c.post('/liegenschaften/neu', data={'name': 'X'}).status_code == 423
r['gesperrt_ohne_knopf'] = 'App beenden' not in g.get_data(as_text=True)
app.DATENORDNER_GESPERRT = None
# Knopf "App beenden": ohne Launcher-Haken 404 und unsichtbar, mit Haken Abschiedsseite + Ende
import time as _t
r['beenden_404'] = c.post('/app/beenden').status_code == 404
r['beenden_unsichtbar'] = '/app/beenden' not in c.get('/dashboard').get_data(as_text=True)
geklickt = []
app.BEENDEN = lambda: geklickt.append(1)
r['beenden_seitenleiste'] = 'App beenden' in c.get('/dashboard').get_data(as_text=True)
app.DATENORDNER_GESPERRT = 'MacBook Air'
r['gesperrt_mit_knopf'] = 'action="/app/beenden"' in c.get('/dashboard').get_data(as_text=True)
b = c.post('/app/beenden')
r['beenden_auch_gesperrt'] = b.status_code == 200 and 'beendet' in b.get_data(as_text=True)
_t.sleep(1.5); r['beenden_ausgeloest'] = geklickt == [1]
app.DATENORDNER_GESPERRT = None
app.BEENDEN = None
# Konfliktkopien werden angezeigt
(cloud / 'mietverwaltung 2.db').write_bytes(b'')
app.DATA_DIR = cloud
r['konflikt'] = 'mietverwaltung 2.db' in c.get('/ueber').get_data(as_text=True)
print('ERG', r)
"""
    r = subprocess.run([sys.executable, "-c", f"LIVE={str(LIVE)!r}; TMP={str(ntmp)!r}\n" + code],
                       capture_output=True, text=True)
    erg = {}
    if "ERG " in r.stdout:
        erg = eval(r.stdout.split("ERG ", 1)[1].strip())
    fehl = (r.stderr.strip()[-600:] or r.stdout.strip()[-400:])
    pruef(bool(erg), "Datenordner-Test lief durch", fehl)
    falsch = [k for k, v in erg.items() if v is not True and not k.startswith(("404", "umzug", "rueck"))]
    pruef(not falsch, "Zeiger, Sperre, Tagessicherung, Zielpruefung, Kopie, Sperrseiten", str(falsch))
    pruef(erg.get("404_ohne_launcher") == 404, "Datenordner-Wechsel nur in der Desktop-App (Website: 404)")
    pruef(erg.get("umzug") == 302 and erg.get("rueck") == 302, "Umzug und Rueckweg ueber die Seite Ueber", str(erg))
    launcher = (HIER / "desktop" / "launcher.py").read_text(encoding="utf-8")
    pruef("applicationWillTerminate_" in launcher and "atexit.register(sperre_freigeben)" in launcher
          and launcher.count("sperre_freigeben()") >= 2,
          "Launcher: Sperre wird beim Beenden freigegeben (Mac Cmd+Q, Windows, atexit)")
    pruef(launcher.count("appmod.BEENDEN = ") == 3 and "AppHelper.callAfter(nsapp.terminate_" in launcher,
          "Launcher: Knopf \"App beenden\" auf Mac, Windows und ohne Oberflaeche angebunden")
    pruef('tagessicherung(db.DB_PATH, LOKAL' in launcher and "_sicherung_vor_update(LOKAL" in launcher,
          "Launcher: Sicherungen landen lokal, nicht im (Cloud-)Datenordner")
    pruef(launcher.index("datenordner_klaeren()\n    import atexit") < launcher.index("import db  # noqa"),
          "Launcher: Datenordner und Sperre vor dem Laden der Datenbank geklaert")


def stufe_v_schema_migration(db, tmp):
    """Bestehende Nutzer-DB (Schema 17, Stand Release v2026.12.09-06/-09) muss beim
    Update auf die Funktionen aus der privaten Fassung migrieren, ohne Datenverlust."""
    stufe("V. Schema-Migration bestehender Datenbanken")
    import sqlite3
    alt_pfad = db.DB_PATH
    ziel = Path(tmp) / "migration.db"
    try:
        db.DB_PATH = ziel
        db.init(force=True)
        c = sqlite3.connect(ziel)
        for t in ("ablesung", "zaehler", "dokument", "vorgang"):
            c.execute(f"DROP TABLE {t}")
        for t, sp in (("mieter", "vertragsart"), ("mieter", "sprache"), ("mieter", "anrede"),
                      ("mieter", "techem_nutzer"), ("mieter", "stromzaehler_nr"),
                      ("wohneinheit", "zimmer"), ("wohneinheit", "einheit_typ"),
                      ("nk_jahr", "briefe_ordner"), ("nk_abrechnung", "techem_bild")):
            c.execute(f"ALTER TABLE {t} DROP COLUMN {sp}")
        for t in ("ausgabe", "vv_buchung", "vv_regel"):
            c.execute(f"ALTER TABLE {t} DROP COLUMN umlage")
        c.execute("DROP TABLE vv_hausgeld")
        c.execute("INSERT INTO ausgabe(buchungsdatum, betrag, name, kategorie, hash) VALUES('2025-03-01', 77, 'Stadt', 'wk_grundsteuer', 'alt1')")
        c.execute("INSERT INTO mieter(name, mietende) VALUES('Alt Mieterin', '2099-12-31')")
        for i, ym in enumerate(("06-2026", "6/2025", "2024.3", "2026-05", "Quatsch")):
            c.execute("INSERT INTO zahlung(buchungsdatum, betrag, zugeordnet_monat, hash) VALUES('2026-06-02', 1, ?, ?)",
                      (ym, f"ym{i}"))
        c.execute("PRAGMA user_version = 17")
        c.commit(); c.close()
        db.init()
        c = sqlite3.connect(ziel)
        tabellen = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        pruef({"vorgang", "dokument", "zaehler", "ablesung", "vv_hausgeld"} <= tabellen,
              "Migration legt Vorgaenge, Dokumente, Zaehler, Ablesungen an")
        zeile = c.execute("SELECT name, vertragsart, sprache FROM mieter WHERE name='Alt Mieterin'").fetchone()
        pruef(zeile == ("Alt Mieterin", "befristet", "de"),
              "Migration behaelt Mieter und setzt Vertragsart/Sprache", str(zeile))
        monate = [r[0] for r in c.execute("SELECT zugeordnet_monat FROM zahlung WHERE hash LIKE 'ym%' ORDER BY hash")]
        pruef(monate == ["2026-06", "2025-06", "2024-03", "2026-05", "Quatsch"],
              "Migration bringt Monatsangaben wie 06-2026 auf JJJJ-MM (Unlesbares bleibt)", str(monate))
        pruef(c.execute("SELECT betrag, kategorie, umlage FROM ausgabe WHERE hash='alt1'").fetchone() == (77, "wk_grundsteuer", ""),
              "Migration behaelt zugeordnete Ausgaben, umgelegt folgt der Vorgabe")
        pruef(c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION,
              "Schema-Version nach Migration aktuell")
        c.close()
    finally:
        db.DB_PATH = alt_pfad


def stufe_o_oeffentlich(mv, tmp):
    stufe("O. Oeffentliches Repo")
    code = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in list(LIVE.glob("*.py")) + [LIVE / "requirements.txt"])
    # zusammengesetzt, damit die Begriffe selbst nicht im (oeffentlichen) Code stehen
    verboten = ["1@" + "fangox.com", "kas" + "server", "w021" + "a093", "mv_" + "deploy"]
    treffer = [w for w in verboten if w in code]
    pruef(not treffer, "Kein privates Postfach / Server-Detail im Code", str(treffer))
    app_tpl = [p for p in (LIVE / "templates").glob("*.html")
               if p.name in ("mieterhoehung.html", "base.html", "ueber.html", "dashboard.html", "monatsuebersicht.html", "_nk_offen.html")]
    pruef(not any("Mülheim" in p.read_text(encoding="utf-8") for p in app_tpl),
          "App-Formulare ohne Ortsvorgabe des Betreibers")
    alt = mv.DATA_DIR
    mv.DATA_DIR = Path(tmp) / "oeff"
    mv.DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        pruef(mv._anfrage_empfaenger() == "info@mieterverwaltung.org", "Anfragen ohne Konfig an info@")
        (mv.DATA_DIR / "anfrage_an.txt").write_text("x@example.org\n")
        pruef(mv._anfrage_empfaenger() == "x@example.org", "Anfrage-Empfaenger aus data/anfrage_an.txt")
    finally:
        mv.DATA_DIR = alt
    c = mv.app.test_client()
    fremd = c.get("/", headers={"Host": "localhost"}).get_data(as_text=True)
    echt = c.get("/", base_url="https://mieterverwaltung.org").get_data(as_text=True)
    pruef("stats.fangmeier.net" not in fremd and "stats.fangmeier.net" in echt,
          "Matomo nur auf mieterverwaltung.org, nicht in Kopien")
    ov = HIER / "oeffentlich" / "overlay" / "live" / "templates"
    if ov.is_dir():  # nur im Entwicklungs-Repo: neutrale Impressum/Datenschutz fuer Export und App
        import re as _re
        probleme = []
        for name in ("impressum.html", "datenschutz.html"):
            o = (ov / name).read_text(encoding="utf-8")
            l = (LIVE / "templates" / name).read_text(encoding="utf-8")
            if _re.sub(r"<main.*?</main>", "", o, flags=_re.S) != _re.sub(r"<main.*?</main>", "", l, flags=_re.S):
                probleme.append(name + ": Kopf/Fuss weicht von live ab")
            # Anschrift zusammengesetzt, damit sie nicht selbst im (oeffentlichen) Code steht
            for w in ("54&nbsp;€", "Kostenlos starten", "App anfordern", "Föhren" + "kamp", "454" + "81"):
                if w in o:
                    probleme.append(f"{name}: {w}")
        pruef(not probleme, "Neutrale Impressum/Datenschutz (Export, App): aktueller Kopf/Fuss, ohne Anschrift und Abo-Reste",
              "; ".join(probleme))


# ─────────────────────────────────────────────────────────────────────────────
# S. Sicherheit (Audit 2026-10-08): Host/Origin-Guard, Formulare, Redirects, DATEV
# ─────────────────────────────────────────────────────────────────────────────
def stufe_s_sicherheit(mv, tmp):
    stufe("S. Sicherheit")
    import datev, herkunft
    c = mv.app.test_client()
    # Host-Pruefung (DNS-Rebinding)
    r = c.get("/", headers={"Host": "evil.example"})
    pruef(r.status_code == 421, "Fremder Host-Header -> 421", str(r.status_code))
    r = c.get("/", headers={"Host": "mieterverwaltung.org"}, base_url="https://mieterverwaltung.org")
    pruef(r.status_code == 200, "mieterverwaltung.org wird bedient", str(r.status_code))
    pruef(not herkunft.host_erlaubt("rebind.evil.example:5099", True), "LOCAL_ONLY: nur Loopback-Hosts")
    pruef(herkunft.host_erlaubt("127.0.0.1:5099", True) and herkunft.host_erlaubt("[::1]:5051", True),
          "LOCAL_ONLY: 127.0.0.1 und [::1] erlaubt")
    pruef(herkunft.host_erlaubt("192.168.1.20:5051", False) and herkunft.host_erlaubt("mac.tail1.ts.net", False)
          and not herkunft.host_erlaubt("evil.example", False), "Mobil-Modus: IP/Tailscale ja, fremde Namen nein")
    # CSRF: fremde Herkunft bei POST
    r = c.post("/anfrage", data={"name": "Max", "email": "max@example.org"}, headers={"Origin": "https://evil.example"})
    pruef(r.status_code == 403, "POST mit fremdem Origin -> 403", str(r.status_code))
    r = c.post("/anfrage", data={"name": "Max", "email": "max@example.org"}, headers={"Origin": "null"})
    pruef(r.status_code == 403, "POST mit Origin null -> 403", str(r.status_code))
    r = c.post("/liegenschaft/wechseln", data={"name": "x", "next": "/"}, headers={"Origin": "http://localhost"})
    pruef(r.status_code != 403, "POST mit eigenem Origin passiert den Guard", str(r.status_code))
    pruef(herkunft.herkunft_ok("POST", "127.0.0.1:5099", None, "https://evil.example/x") is False,
          "Referer fremder Herkunft wird ebenfalls abgewiesen")
    pruef("X-Frame-Options" in c.get("/").headers, "X-Frame-Options gesetzt")
    # Formulare: Header-Injection / Listen
    alt_mail, alt_notion = mv._send_anfrage_mail, mv._send_notion_mail
    post = []
    mv._send_anfrage_mail = lambda *a, **k: post.append(a)
    mv._send_notion_mail = lambda *a, **k: post.append(a)
    try:
        for boese in ("a@b.de\r\nBcc: opfer@x.de", "a@b.de, opfer@x.de", "a@b.de;opfer@x.de"):
            mv.app.test_client().post("/anfrage", data={"name": "Max", "email": boese})
            mv.app.test_client().post("/notion-anfrage", data={"name": "Max", "email": boese})
        pruef(not post, "Anfrage/Notion: keine Mail bei manipulierter Adresse", str(len(post)))
        mv.app.test_client().post("/anfrage", data={"name": "Max\r\nBcc: x@y.de", "email": "max@example.org"})
        pruef(not post, "Anfrage: kein Umbruch im Namen")
        # Spamschutz (Honeypot + Pflicht-Zeitstempel, Vorfall 2026-11-16 "FeedbackForm"-Werbung)
        ok_ts = str(int((time.time() - 30) * 1000))
        bots = (
            ({"name": "Max", "email": "bot1@example.org"}, "ohne Zeitstempel"),
            ({"name": "Max", "email": "bot2@example.org", "ts": str(int(time.time() * 1000))}, "zu schnell"),
            ({"name": "Max", "email": "bot3@example.org", "ts": "1000"}, "Zeitstempel uralt"),
            ({"name": "Max", "email": "bot4@example.org", "ts": "abc"}, "Zeitstempel Unsinn"),
            ({"name": "Max", "email": "bot5@example.org", "ts": ok_ts, "website_url": "http://x"}, "Honeypot gefuellt"),
        )
        for daten, warum in bots:
            for pfad in ("/anfrage", "/notion-anfrage"):
                r = mv.app.test_client().post(pfad, data=daten)
                pruef(r.status_code == 302 and "danke=1" in r.headers.get("Location", ""),
                      f"{pfad} Bot ({warum}): stilles Danke", r.headers.get("Location", ""))
        pruef(not post, "Spamschutz: keine Mail an Bots", str(len(post)))
        for i in range(4):
            mv.app.test_client().post("/anfrage", data={"name": "Max", "email": "max@example.org", "ts": ok_ts})
        pruef(len(post) == 2, "Anfrage je Adresse gedrosselt (2/Tag)", f"{len(post)} Mails")
        mv.app.test_client().post("/notion-anfrage", data={"name": "Max", "email": "nina@example.org", "ts": ok_ts})
        pruef(len(post) == 3, "Notion: Mensch mit Zeitstempel bekommt Mail", f"{len(post)} Mails")
    finally:
        mv._send_anfrage_mail, mv._send_notion_mail = alt_mail, alt_notion
    # Passwort vergessen: IP-Drossel (RESET_MAX_JE_IP je Stunde), zusaetzlich zur Grenze je Adresse
    import json as _json
    from werkzeug.security import generate_password_hash
    alt_file, alt_send, alt_max = mv.DEMO_USERS_FILE, mv._send_mail, mv.RESET_MAX_PRO_STUNDE
    drossel = Path(mv.DATA_DIR) / "drossel.json"
    mv.DEMO_USERS_FILE = Path(tmp) / "demo_users_s.json"
    mv.DEMO_USERS_FILE.write_text(_json.dumps({
        "secret_key": "x", "admin_email": "admin@example.org", "admin_pw_hash": generate_password_hash("x" * 12),
        "users": {"ida": {"pw_hash": generate_password_hash("ida-pw-12345"), "email": "ida@example.org",
                          "created": date.today().isoformat()}}}))
    reset_post = []
    mv._send_mail = lambda to, subj, body: reset_post.append(to)
    mv.RESET_MAX_PRO_STUNDE = 100   # Adressgrenze aus dem Weg, damit nur die IP-Drossel greift
    drossel.unlink(missing_ok=True)
    try:
        for i in range(mv.RESET_MAX_JE_IP + 4):
            r = mv.app.test_client().post("/login/passwort-vergessen", data={"email": "ida@example.org"})
        pruef(len(reset_post) == mv.RESET_MAX_JE_IP, f"Passwort vergessen je IP gedrosselt ({mv.RESET_MAX_JE_IP}/h)",
              f"{len(reset_post)} Mails")
        pruef("unterwegs" in r.data.decode(), "Passwort vergessen gedrosselt: dieselbe neutrale Antwort")
        r = mv.app.test_client().post("/login/passwort-vergessen", data={"email": "ida@example.org"},
                                      environ_base={"REMOTE_ADDR": "198.51.100.7"})
        pruef(len(reset_post) == mv.RESET_MAX_JE_IP + 1, "Passwort vergessen: andere IP unabhaengig")
    finally:
        mv.DEMO_USERS_FILE, mv._send_mail, mv.RESET_MAX_PRO_STUNDE = alt_file, alt_send, alt_max
        drossel.unlink(missing_ok=True)
    r = mv.app.test_client().post("/demo/registrieren", data={"name": "Max", "email": "a@b.de, opfer@x.de"})
    pruef("gültige E-Mail" in r.data.decode(), "Registrierung: Adressliste abgelehnt")
    vorher = set(mv._load_users().get("users", {}))
    r = mv.app.test_client().post("/demo/registrieren", data={"name": "Bot", "email": "bot9@example.org"})
    pruef(r.status_code == 200 and set(mv._load_users().get("users", {})) == vorher,
          "Registrierung ohne Zeitstempel: kein Konto, keine Mail")
    for vorlage in ("homepage.html", "notion_mieterverwaltung.html", "demo_registrieren.html"):
        t = (LIVE / "templates" / vorlage).read_text()
        pruef('{% include "_spamschutz.html" %}' in t, f"{vorlage}: Spamschutz-Felder eingebunden")
    for name in ("Hallo {vorname}", "$d['name']"):
        pruef(name not in (LIVE / "app.py").read_text(), f"Kein Besuchername in Mails an Besucher ({name})")
    # Offene Weiterleitung
    for ziel in ("//evil.example", "https://evil.example", "/\\evil.example"):
        pruef(mv._sicheres_ziel(ziel, "/dashboard") == "/dashboard", f"next={ziel!r} wird verworfen")
    pruef(mv._sicheres_ziel("/zahlungen?x=1", "/d") == "/zahlungen?x=1", "Relativer next-Pfad bleibt")
    # DATEV: Formel-Injection aus Bank-Verwendungszwecken
    pruef(not datev._feld('=HYPERLINK("https://evil")', "Buchungstext").startswith('"='),
          "DATEV-Buchungstext ohne fuehrendes =")
    pruef(datev._feld("Miete Oktober", "Buchungstext") == '"Miete Oktober"', "DATEV-Text sonst unveraendert")
    # Briefe je Demo-Nutzer, Webroot-Sperren
    mv._beleg_archiv_setzen("anna")
    pruef(str(mv.BRIEFE_DIR).startswith(str(mv.DATA_DIR)) and mv.BRIEFE_DIR.name == "anna",
          "Mieterhoehungsbriefe gehostet je Nutzer unter data/")
    ht = (LIVE / ".htaccess").read_text()
    for muster in ("^/briefe(/|$)", "(requirements|VERSION)", "^/data(/|$)"):
        pruef(muster in ht, f".htaccess sperrt {muster}")
    src = (LIVE / "app.py").read_text()
    pruef(src.index("herkunft.einbauen(") < src.index("@app.before_request"),
          "Herkunfts-Guard ist der erste before_request-Handler")

# ─────────────────────────────────────────────────────────────────────────────
# F. Parser + Text-/Modell-Zusagen
# ─────────────────────────────────────────────────────────────────────────────
def stufe_f_texte(mv):
    stufe("F. Parser & Text-Zusagen")
    import parser as p
    sk = ("Auftragskonto;Buchungstag;Valutadatum;Buchungstext;Verwendungszweck;"
          "Beguenstigter/Zahlungspflichtiger;Kontonummer/IBAN;BIC (SWIFT-Code);Betrag;Waehrung\n"
          "DE0099;01.02.2025;01.02.2025;GUTSCHRIFT;Miete;Mieter A;DE12500105170648489890;INGDDEFF;650,00;EUR")
    pruef(p.detect_format(sk.encode()) == "Sparkasse (CAMT-CSV)", "Parser erkennt Sparkasse-CAMT")
    ob = ("Datum;Valuta;Betrag;Waehrung;Name;Nummer;Bank;Zweck;Konto\n"
          "15.01.25;15.01.25;780,00;EUR;Mieter B;DE12500105170648489890;INGDDEFF;Miete;DE00")
    pruef(p.detect_format(ob.encode()) == "Outbank", "Parser erkennt Outbank")

    # nnvn-Filter: 'Nachname, Vorname' mit Schutzregeln
    pruef(mv.nnvn("Lena Hartmann") == "Hartmann, Lena"
          and mv.nnvn("Hans Peter Meier") == "Meier, Hans Peter"
          and mv.nnvn("Familie Yilmaz") == "Familie Yilmaz"
          and mv.nnvn("Brandt, Sabine Brandt") == "Brandt, Sabine Brandt"
          and mv.nnvn("Meier Immobilien GmbH") == "Meier Immobilien GmbH",
          "nnvn-Filter dreht normale Namen, schont Familie/Paare/Firmen")
    pruef(mv.nnvn("Marco Rossi 2") == "Rossi, Marco 2" and mv.nnvn("Max Muster (Garage)") == "Muster, Max (Garage)"
          and mv.nnvn("Stellplatz 3") == "Stellplatz 3" and mv.nnvn("Garage – Birkenstr. 7a") == "Garage – Birkenstr. 7a",
          "nnvn-Filter: Laufnummer und Klammerzusatz gelten nicht als Nachname")
    pruef([r["name"] for r in mv._nach_nachname([{"name": n} for n in ("Zoe Adler", "Anna Zorn", "Bea Adler")])]
          == ["Bea Adler", "Zoe Adler", "Anna Zorn"], "Mieterlisten: nach Nachname, dann Vorname")

    # --- Einheitliches Design (seit 28.09.2026 im praxtakt-Stil): alle oeffentlichen
    #     Seiten laden basis.css, die Unterseiten zusaetzlich seite.css ---
    oeffentlich = ["faq", "impressum", "datenschutz", "hilfe", "notion_mieterverwaltung",
                   "ratgeber", "ratgeber_fuer_private_vermieter", "mieterverwaltung_vs_excel",
                   "notion_vs_mieterverwaltung", "mietzahlungen_verwalten", "excel_alternative_fuer_vermieter",
                   "mieter_zahlt_nicht", "nebenkostenabrechnung_software", "anlage_v_umgelegte_kosten",
                   "techem_heizkostenabrechnung_einlesen", "vermieter_software", "vermieter_software_kostenlos", "vermieter_software_mac",
                   "demo_registrieren", "demo_login"]
    tdir = LIVE / "templates"
    ohne_design, mit_altdesign, mit_cdn = [], [], []
    for name in oeffentlich:
        q = (tdir / f"{name}.html").read_text(encoding="utf-8")
        if "/static/basis.css" not in q or "/static/seite.css" not in q or "akte." in q:
            ohne_design.append(name)
        if "homepage.css" in q:      mit_altdesign.append(name)
        if "fonts.googleapis" in q:  mit_cdn.append(name)
    pruef(not ohne_design, "Alle oeffentlichen Unterseiten laden basis.css + seite.css (kein akte.*)", ", ".join(ohne_design))
    ohne_kopf = [n for n in oeffentlich if not n.startswith("demo_")
                 and 'class="top"' not in (tdir / f"{n}.html").read_text(encoding="utf-8")]
    pruef(not ohne_kopf, "Unterseiten tragen die Kopfleiste der Startseite", ", ".join(ohne_kopf))
    # Startseite seit 28.09.2026 im praxtakt-Stil mit eigenem Stylesheet
    hq = (tdir / "homepage.html").read_text(encoding="utf-8")
    pruef("/static/basis.css" in hq and "/static/start.css" in hq
          and all((LIVE / "static" / c).exists() for c in ("basis.css", "start.css", "seite.css"))
          and "fonts.googleapis" not in hq, "Startseite laedt basis.css + start.css (lokal, ohne CDN)")
    for anker in ("features", "vv", "preise", "kontakt"):
        pruef(f'id="{anker}"' in hq, f"Startseite hat Anker #{anker} (Ziel der Unterseiten-Links)")
    pruef(not mit_altdesign, "Keine Seite haengt mehr am alten homepage.css", ", ".join(mit_altdesign))
    pruef(not mit_cdn, "Keine Seite laedt Webfonts vom Google-CDN (DSGVO)", ", ".join(mit_cdn))

    c = mv.app.test_client()
    home = c.get("/", base_url="https://mieterverwaltung.org").data.decode()
    pruef("Online-Demo vereinbaren" not in home, "Homepage: keine 'Online-Demo vereinbaren'-Reste")
    # Nach dem Speichern einer Kondition zurueck zum Abschnitt statt an den Seitenanfang (08.10.2026)
    (Path(mv.DATA_DIR) / "sandbox_lock.json").unlink(missing_ok=True)
    ck = mv.app.test_client()
    with ck.session_transaction() as s_:
        s_["readonly_demo"] = True
    import sqlite3
    kd = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db"))
    kd.row_factory = sqlite3.Row
    kz = kd.execute("SELECT k.* FROM kondition k JOIN mieter m ON m.id = k.mieter_id LIMIT 1").fetchone()
    if kz:
        rk = ck.post(f"/mieter/{kz['mieter_id']}", headers={"X-Forwarded-For": "1.1.1.4"}, data={
            "action": "kondition_save", "kondition_id": kz["id"], "gueltig_ab": kz["gueltig_ab"],
            "kaltmiete": kz["kaltmiete"], "nk_vorauszahlung": kz["nk_vorauszahlung"],
            "hk_vorauszahlung": kz["hk_vorauszahlung"], "notiz": kz["notiz"] or ""})
        pruef((rk.headers.get("Location") or "").endswith("#konditionen"),
              "Kondition speichern springt zurueck zum Abschnitt (#konditionen)", str(rk.headers.get("Location")))
    pruef("Anpassung anfragen" in home and 'action="/anfrage"' in home,
          "Homepage: Formular 'Anpassung anfragen' vorhanden")
    # (Pruefung "kein GitHub/Quellcode auf der Website" entfernt: seit 09.12.2026 Open Source)
    # Techem-Content
    pruef("Techem" in home and "/techem-heizkostenabrechnung-einlesen" in home,
          "Homepage verlinkt den Techem-Highlight/-Artikel")
    tech = c.get("/techem-heizkostenabrechnung-einlesen",
                 base_url="https://mieterverwaltung.org").data.decode()
    pruef("Techem" in tech and "Spalte „Techem“" in tech and "Marke der Techem GmbH" in tech,
          "Techem-Artikel rendert inkl. Marken-Disclaimer")
    pruef("API" not in tech or "keine offene" in tech,
          "Techem-Artikel behauptet keine Techem-API als Fakt")
    rat = c.get("/ratgeber", base_url="https://mieterverwaltung.org").data.decode()
    pruef("Ratgeber" in rat and "/techem-heizkostenabrechnung-einlesen" in rat,
          "Ratgeber-Index listet den Techem-Artikel")
    faq = c.get("/faq", base_url="https://mieterverwaltung.org").data.decode()
    pruef("Open Source" in faq and "54 €" not in faq and "499" not in faq, "FAQ: kostenlos und Open Source, keine Preisstufen")
    # Stufenmodell seit 29.09.2026: kein Einmalpreis mehr auf oeffentlichen Seiten
    alt = [n for n in oeffentlich + ["homepage"]
           if re.search(r"199\s*(&nbsp;|\s)?€|Einmal-Lizenz|Kaufpreis von", (tdir / f"{n}.html").read_text(encoding="utf-8"))]
    pruef(not alt, "Kein alter Einmalpreis (199 EUR) mehr auf oeffentlichen Seiten", ", ".join(alt))
    # Seit 09.12.2026 Open Source: Download statt Formular, keine Preise, keine Zusagen
    pruef(all(x in home for x in ('id="preise"', 'href="/download"', "AGPL", "Ohne Gewähr")),
          "Startseite: Download-Knopf, AGPL, Abschnitt ohne Gewaehr")
    zusagen = [x for x in ("54&nbsp;€", "108&nbsp;€", "konto.mieterverwaltung.org", "Werktag", "für immer",
                           "GoBD-konform", "revisionssicher", "DSGVO-konform") if x in home]
    pruef(not zusagen, "Startseite ohne Abo-Preise und ohne Zusagen", ", ".join(zusagen))
    dl = c.get("/download", base_url="https://mieterverwaltung.org")
    pruef(dl.status_code == 302 and dl.headers.get("Location") == mv.RELEASES_URL,
          "/download leitet auf das neueste GitHub-Release", str(dl.headers.get("Location")))
    ab = c.get("/abo-bedingungen", base_url="https://mieterverwaltung.org")
    pruef(ab.status_code == 301 and ab.headers.get("Location", "").endswith("/#preise"),
          "/abo-bedingungen leitet dauerhaft auf 'Kostenlos und Open Source' um", str(ab.status_code))
    # Keine Seite der Website verkauft noch Pro/Abo oder macht Zusagen
    reste = []
    for n in oeffentlich + ["homepage"]:
        txt = (tdir / f"{n}.html").read_text(encoding="utf-8")
        for x in ("54 €", "54&nbsp;€", "108 €", "Kostenlos starten", "App anfordern", "30 Tage kostenlos",
                  "GoBD-konform", "revisionssicher", "24 Stunden", "Werktag", "WISO", "Lexware",
                  "mit 3 Einheiten kostenlos"):
            if x in txt:
                reste.append(f"{n}: {x}")
        if "konto.mieterverwaltung" in txt:
            reste.append(f"{n}: konto.mieterverwaltung")
    pruef(not reste, "Website: keine Abo-Preise, keine alten Knoepfe, keine Zusagen", "; ".join(reste))
    pruef("a[href^=\"/download\"]" in (tdir / "_matomo.html").read_text(encoding="utf-8"), "Statistik zaehlt Klicks auf Download-Knoepfe")
    llms = (LIVE / "llms.txt").read_text(encoding="utf-8")
    pruef("AGPL" in llms and "54 EUR" not in llms and "konto.mieterverwaltung" not in llms,
          "llms.txt beschreibt Open Source statt Abo")
    ds = c.get("/datenschutz", base_url="https://mieterverwaltung.org").get_data(as_text=True)
    if "Vorlage:" in ds:  # oeffentliches Repo: neutrale Vorlage statt der Erklaerung der Website
        pruef(("Föhren" + "kamp") not in ds, "Datenschutz-Vorlage ohne Anschrift des Entwicklers")
    else:
        pruef(all(x in ds for x in ("api.github.com", "Download über GitHub", "7 Tagen", "Matomo", "keine echten Unterlagen"))
              and not any(x in ds for x in ("Lizenzabgleich", "Partnerhinweis", "konto.mieterverwaltung", "PayPal-Abo", "Abonnement")),
              "Datenschutz: GitHub-Download und Update-Abfrage, Demo-Ablauf; kein Lizenzabgleich, kein Kundenkonto mehr")
    pruef("Webspace" not in faq or "weder Server noch Webspace" in faq,
          "FAQ: kein Hosting-Angebot mehr")
    # Vorauszahlungen: Mieternamen klickbar
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    vz = c.get("/vorauszahlungen?jahr=2025", headers={"X-Forwarded-For": "1.1.1.1"}).data.decode()
    pruef('class="mieter-link"' in vz and "/mieter/" in vz, "Vorauszahlungen: Mieternamen klickbar")
    # Kondition-Tabelle zeigt die NK+HK-Summe pro Periode
    import sqlite3
    row = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db")).execute(
        "SELECT mieter_id FROM kondition LIMIT 1").fetchone()
    if row:
        me = c.get(f"/mieter/{row[0]}", headers={"X-Forwarded-For": "1.1.1.1"}).data.decode()
        pruef("vz-nkhk" in me and "NK+HK" in me, "Kondition-Zeile zeigt NK+HK-Summe je Periode")
    # NK-Einzelabrechnungen alphabetisch nach Anzeige (Nachname, Vorname)
    nkid = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db")).execute(
        "SELECT id FROM nk_jahr WHERE gesamt_kosten>0 LIMIT 1").fetchone()
    if nkid:
        hn = c.get(f"/nk/{nkid[0]}", headers={"X-Forwarded-For": "1.1.1.1"}).data.decode()
        namen = [x.strip() for x in re.findall(
            r"<strong><a\b[^>]*>([^<]+)</a></strong>", hn)]
        namen = [n for n in namen if "," in n]
        pruef(len(namen) >= 3 and namen == sorted(namen, key=str.casefold),
              "NK-Einzelabrechnungen alphabetisch nach Nachname")
        pruef("nkConfirmDelete" in hn, "Loeschen der NK-Abrechnung verlangt Jahreszahl-Bestaetigung")
        pruef("nk_rueckzahlungen_csv" in hn or "rueckzahlungen.csv" in hn,
              "NK-Seite verlinkt den Rueckzahlungen-CSV-Export")
        rz = c.get(f"/nk/{nkid[0]}/rueckzahlungen.csv", headers={"X-Forwarded-For": "1.1.1.1"})
        rzt = rz.data.decode("utf-8-sig")
        pruef(rz.status_code == 200
              and "text/csv" in rz.headers.get("Content-Type", "")
              and rzt.splitlines()[0] == "Empfänger;IBAN;BIC;Betrag;Verwendungszweck",
              "Rueckzahlungen-CSV liefert korrekten Kopf (Guthaben-Empfaenger/IBAN/Betrag)")


# ─────────────────────────────────────────────────────────────────────────────
# W. Uebernahme aus der privaten Fassung (Akte, Vorgaenge, Dokumente, Zaehler, Suche)
# ─────────────────────────────────────────────────────────────────────────────
def _w_client(mv):
    """Sandbox-Session mit frei gemachter Reservierung."""
    try:
        (Path(mv.DATA_DIR) / "sandbox_lock.json").unlink()
    except OSError:
        pass
    c = mv.app.test_client()
    with c.session_transaction() as s:
        s["readonly_demo"] = True
    return c


def _w_db(mv):
    import sqlite3
    con = sqlite3.connect(str(Path(mv.DATA_DIR) / "preview.db"))
    con.row_factory = sqlite3.Row
    return con


def stufe_w_uebernahme(mv, tmp):
    stufe("W. Uebernahme aus der privaten Fassung")
    hdr = {"X-Forwarded-For": "10.9.9.9"}
    c = _w_client(mv)
    fremd = mv.app.test_client()   # ohne Session

    # --- Einheiten-Akte, Leerstand, Liegenschaften-Filter ---
    con = _w_db(mv)
    we = con.execute("SELECT id FROM wohneinheit WHERE bezeichnung='Rosenweg 12, EG links'").fetchone()
    dg = con.execute("SELECT id FROM wohneinheit WHERE bezeichnung='Rosenweg 12, DG'").fetchone()
    con.close()
    pruef(we and dg, "Seed legt Wohneinheiten an und verknuepft die Mieter")
    if we and dg:
        r = c.get(f"/wohneinheit/{we['id']}", headers=hdr)
        h = r.get_data(as_text=True)
        pruef(r.status_code == 200 and "Bergmann" in h and "Saldo 12 Monate" in h,
              "Einheiten-Akte zeigt aktuellen Mieter und Zahlungslage", f"HTTP {r.status_code}")
        pruef("ctx-item" in h, "Akte: Kontextspalte listet die Nachbar-Einheiten")
        c.post(f"/wohneinheit/{we['id']}", headers=hdr,
               data={"bezeichnung": "Rosenweg 12, EG links", "qm": "78,5", "zimmer": "3,5",
                     "einheit_typ": "gewerbe", "ausstattung": "Terrasse"})
        con = _w_db(mv)
        row = con.execute("SELECT zimmer, einheit_typ, qm FROM wohneinheit WHERE id=?",
                          (we["id"],)).fetchone()
        con.close()
        pruef(row and row["zimmer"] == 3.5 and row["einheit_typ"] == "gewerbe" and row["qm"] == 78.5,
              "Akte speichert Zimmer (deutsche Zahl), Art und Flaeche", str(dict(row) if row else None))
        c.post("/wohneinheiten", headers=hdr,
               data={"action": "save", "we_id": str(we["id"]), "bezeichnung": "Rosenweg 12, EG links",
                     "qm": "78.5", "zimmer": "", "einheit_typ": "quatsch"})
        con = _w_db(mv)
        row = con.execute("SELECT zimmer, einheit_typ FROM wohneinheit WHERE id=?", (we["id"],)).fetchone()
        con.close()
        pruef(row and row["zimmer"] is None and row["einheit_typ"] == "wohnung",
              "Wohneinheiten-Liste: Zimmer leer -> NULL, unbekannte Art -> wohnung")
        pruef(c.get("/wohneinheit/999999", headers=hdr).status_code == 404,
              "Akte: unbekannte Einheit -> 404")
        pruef(c.post("/wohneinheit/999999", headers=hdr, data={"qm": "1"}).status_code == 404,
              "Akte: Speichern unbekannter Einheit -> 404")
        r = fremd.get(f"/wohneinheit/{we['id']}")
        pruef(r.status_code in (301, 302) and "/wohneinheit" not in r.headers.get("Location", "")[:20],
              "Akte ohne Sitzung nicht erreichbar (Weiterleitung zum Login)", f"HTTP {r.status_code}")
        con = _w_db(mv)
        lg_id = con.execute("SELECT id FROM liegenschaft WHERE name='Rosenweg 12'").fetchone()[0]
        con.close()
        h = c.get(f"/liegenschaften/{lg_id}", headers=hdr).get_data(as_text=True)
        pruef("ctx-item" in h and f"/wohneinheit/{we['id']}" in h,
              "Liegenschaftsseite: Kontextspalte verlinkt die Einheiten-Akten")
        h = c.get("/leerstand", headers=hdr).get_data(as_text=True)
        pruef("Rosenweg 12, DG" in h and "leer seit" in h and "Steinberg" in h,
              "Leerstand: DG steht leer, Vormieterin und Datum genannt")
        pruef(fremd.get("/leerstand").status_code in (301, 302), "Leerstand ohne Sitzung -> Login")
        # Liegenschaften-Mehrfachfilter
        c.post("/liegenschaften/filter", headers=hdr,
               data={"lg": ["Rosenweg 12", "gibt-es-nicht"], "next": "/leerstand"})
        with c.session_transaction() as s:
            sel = s.get("aktive_liegenschaften")
        h = c.get("/leerstand", headers=hdr).get_data(as_text=True)
        pruef(sel == ["Rosenweg 12"] and "Birkenstr. 7a, EG" not in h and "Rosenweg 12, DG" in h,
              "Liegenschaften-Filter: nur gewaehlte (gueltige) Objekte sichtbar", str(sel))
        d = c.get("/dashboard", headers=hdr).get_data(as_text=True)
        pruef("lg-chips" in d and "chip-on" in d, "Dashboard zeigt die Objekt-Chips mit Auswahl")
        r = c.post("/liegenschaften/filter", headers=hdr, data={"next": "https://evil.example/"})
        with c.session_transaction() as s:
            sel = s.get("aktive_liegenschaften")
        pruef(sel is None and "evil.example" not in r.headers.get("Location", ""),
              "Filter aufheben; fremdes Weiterleitungsziel wird ignoriert")

    # --- Vorgaenge ---
    h = c.get("/vorgaenge", headers=hdr).get_data(as_text=True)
    pruef("Nachmieter für das DG suchen" in h and "Dachrinne" not in h and "überfällig" in h,
          "Vorgaenge: Seed zeigt offene, blendet erledigte aus, markiert Ueberfaelliges")
    pruef("Dachrinne" in c.get("/vorgaenge?status=erledigt", headers=hdr).get_data(as_text=True),
          "Vorgaenge: Filter 'erledigt' zeigt Erledigtes")
    boese = "X');alert(1);('"
    c.post("/vorgang/neu", headers=hdr,
           data={"titel": boese, "kategorie": "Reparatur", "faellig_am": "kein-datum",
                 "wohneinheit_id": str(we["id"]) if we else "", "mieter_id": "999999"})
    con = _w_db(mv)
    v = con.execute("SELECT * FROM vorgang WHERE titel=?", (boese,)).fetchone()
    con.close()
    pruef(v and v["status"] == "offen" and v["faellig_am"] is None and v["mieter_id"] is None
          and (not we or v["wohneinheit_id"] == we["id"]),
          "Vorgang anlegen: offen, Datum-Unsinn verworfen, unbekannter Mieter -> kein Bezug")
    if v:
        h = c.get("/vorgaenge", headers=hdr).get_data(as_text=True)
        pruef("confirm('Vorgang „X" not in h and "confirm('Vorgang „' + this.dataset.titel" in h,
              "Loeschen-Rueckfrage nimmt den Titel nicht ins JavaScript (kein XSS)")
        if we:
            h = c.get(f"/wohneinheit/{we['id']}", headers=hdr).get_data(as_text=True)
            pruef("X&#39;);alert(1)" in h, "Vorgang erscheint (escaped) auf der Einheiten-Akte")
        c.post(f"/vorgang/{v['id']}/status", headers=hdr, data={"status": "erledigt"})
        con = _w_db(mv)
        v2 = con.execute("SELECT status, erledigt_am FROM vorgang WHERE id=?", (v["id"],)).fetchone()
        con.close()
        pruef(v2["status"] == "erledigt" and v2["erledigt_am"] == date.today().isoformat(),
              "Vorgang-Status 'erledigt' setzt das Erledigt-Datum")
        c.post(f"/vorgang/{v['id']}/status", headers=hdr, data={"status": "offen"})
        c.post(f"/vorgang/{v['id']}/bearbeiten", headers=hdr,
               data={"titel": "Neuer Titel", "faellig_am": "2030-01-31", "dringend": "1"})
        con = _w_db(mv)
        v2 = con.execute("SELECT * FROM vorgang WHERE id=?", (v["id"],)).fetchone()
        con.close()
        pruef(v2["status"] == "offen" and v2["erledigt_am"] is None and v2["titel"] == "Neuer Titel"
              and v2["faellig_am"] == "2030-01-31" and v2["dringend"] == 1,
              "Vorgang wieder oeffnen und bearbeiten")
        pruef(c.post(f"/vorgang/{v['id']}/status", headers=hdr, data={"status": "quatsch"}).status_code == 400,
              "Unbekannter Status -> 400")
        c.post(f"/vorgang/{v['id']}/loeschen", headers=hdr)
        con = _w_db(mv)
        weg = con.execute("SELECT 1 FROM vorgang WHERE id=?", (v["id"],)).fetchone() is None
        con.close()
        pruef(weg, "Vorgang loeschen")
    for u in ("/vorgang/999999/status", "/vorgang/999999/bearbeiten", "/vorgang/999999/loeschen"):
        pruef(c.post(u, headers=hdr, data={"status": "offen"}).status_code == 404, f"{u} -> 404")
    pruef(fremd.get("/vorgaenge").status_code in (301, 302)
          and fremd.post("/vorgang/neu", data={"titel": "x"}).status_code in (301, 302, 400, 403),
          "Vorgaenge ohne Sitzung nicht erreichbar")

    # --- Dokumente ---
    import io as _io
    dok_dir = Path(mv.DATA_DIR) / "dokumente" / "preview"
    pdf = b"%PDF-1.4\n% Testdokument\n%%EOF\n"

    def hoch(name, inhalt, **felder):
        daten = {"datei": (_io.BytesIO(inhalt), name), "titel": felder.pop("titel", ""),
                 "kategorie": "Mietvertrag"}
        if we and "ohne_bezug" not in felder:
            daten["wohneinheit_id"] = str(we["id"])
        felder.pop("ohne_bezug", None)
        daten.update(felder)
        return c.post("/dokument/neu", headers=hdr, data=daten,
                      content_type="multipart/form-data", follow_redirects=True)

    def n_dok():
        con = _w_db(mv)
        n = con.execute("SELECT COUNT(*) FROM dokument").fetchone()[0]
        con.close()
        return n

    n0 = n_dok()
    r = hoch("../../Mietvertrag Müller.pdf", pdf, titel="Mietvertrag EG links", dokument_datum="2021-02-15")
    con = _w_db(mv)
    d = con.execute("SELECT * FROM dokument ORDER BY id DESC LIMIT 1").fetchone()
    con.close()
    pruef(n_dok() == n0 + 1 and d and d["titel"] == "Mietvertrag EG links"
          and d["dateiname_original"] == "Mietvertrag Müller.pdf" and d["groesse"] == len(pdf),
          "Dokument-Upload legt Datensatz an (Originalname nur in der DB)")
    if d:
        pfad = dok_dir / d["datei"]
        pruef(pfad.is_file() and "/" not in d["datei"] and "ller" not in d["datei"]
              and re.fullmatch(r"\d{8}_[0-9a-f]{16}\.pdf", d["datei"]),
              "Datei liegt unter data/dokumente/<konto>/ mit eigenem Namen", d["datei"])
        r = c.get(f"/dokument/{d['id']}/datei", headers=hdr)
        pruef(r.status_code == 200 and r.data == pdf
              and r.headers.get("Content-Type", "").startswith("application/pdf")
              and "attachment" in r.headers.get("Content-Disposition", "")
              and r.headers.get("X-Content-Type-Options") == "nosniff",
              "Download: Anhang, richtiger Content-Type, nosniff",
              f"{r.status_code} {r.headers.get('Content-Type')} {r.headers.get('Content-Disposition')}")
        h = c.get(f"/wohneinheit/{we['id']}", headers=hdr).get_data(as_text=True) if we else ""
        pruef("Mietvertrag EG links" in h, "Dokument erscheint auf der Einheiten-Akte")
        r = fremd.get(f"/dokument/{d['id']}/datei")
        pruef(r.status_code in (301, 302) and r.data != pdf, "Download ohne Sitzung -> Login")
        c.post(f"/dokument/{d['id']}/loeschen", headers=hdr)
        pruef(n_dok() == n0 and not pfad.exists(), "Dokument loeschen entfernt Datensatz und Datei")
    for name, inhalt, text in (
        ("shell.php", b"<?php echo 1; ?>", ".php abgelehnt"),
        ("rechnung.pdf.php", pdf, "Doppelendung .pdf.php abgelehnt"),
        ("tarnung.pdf", b"<?php echo 1; ?>", "PHP-Inhalt mit .pdf-Endung abgelehnt"),
        ("seite.html", b"<html></html>", ".html abgelehnt"),
        ("riesig.pdf", b"%PDF-" + b"0" * (mv.DOK_MAX_BYTES + 10), "Datei ueber 10 MB abgelehnt"),
    ):
        hoch(name, inhalt)
        pruef(n_dok() == n0, f"Upload: {text}")
    hoch("ok.pdf", pdf, ohne_bezug=True)
    pruef(n_dok() == n0, "Upload ohne Bezug abgelehnt")
    hoch("bild.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20, mieter_id="999999")
    pruef(n_dok() == n0 + 1, "PNG mit passender Signatur angenommen (unbekannter Mieter verworfen)")
    alt = mv.DEMO_DOK_MAX_ANZAHL
    mv.DEMO_DOK_MAX_ANZAHL = n_dok()
    try:
        hoch("noch.pdf", pdf)
        pruef(n_dok() == n0 + 1, "Demo-Deckel: weitere Uploads je Konto werden abgelehnt")
    finally:
        mv.DEMO_DOK_MAX_ANZAHL = alt
    pruef(c.get("/dokument/999999/datei", headers=hdr).status_code == 404
          and c.post("/dokument/999999/loeschen", headers=hdr).status_code == 404,
          "Dokumente: unbekannte ID -> 404")
    pruef(fremd.post("/dokument/neu", data={"datei": (_io.BytesIO(pdf), "x.pdf")},
                     content_type="multipart/form-data").status_code in (301, 302, 403)
          and n_dok() == n0 + 1, "Upload ohne Sitzung nicht moeglich")
    # --- Zaehler und Ablesungen ---
    abl = [{"datum": "2024-01-01", "stand": 100.0}, {"datum": "2024-12-31", "stand": 465.0}]
    pruef(mv._zaehler_verbrauch(abl, "2024-01-01", "2024-12-31") == 365.0
          and mv._zaehler_verbrauch(abl, "2024-01-01", "2024-07-01") == 182.0,
          "Zaehlerverbrauch: exakt an Ablesungen, linear interpoliert dazwischen")
    pruef(mv._zaehler_verbrauch(abl, "2023-12-01", "2024-06-01") is None
          and mv._zaehler_verbrauch(abl, "2024-06-01", "2025-01-31") is None,
          "Zaehlerverbrauch: keine Hochrechnung ueber erste/letzte Ablesung hinaus")
    h = c.get("/zaehler", headers=hdr).get_data(as_text=True)
    pruef("1ESY0000004711" in h and "GZ-4471100" in h, "Zaehlerliste zeigt die Seed-Zaehler")
    c.post("/zaehler/neu", headers=hdr,
           data={"nummer": "TEST-1", "typ": "wasser_warm", "einheit": "",
                 "wohneinheit_id": str(we["id"]) if we else "", "liegenschaft_id": "999999",
                 "datum": "2025-01-01", "stand": "1.000,5"})
    con = _w_db(mv)
    z = con.execute("SELECT * FROM zaehler WHERE nummer='TEST-1'").fetchone()
    a0 = con.execute("SELECT * FROM ablesung WHERE zaehler_id=?", (z["id"],)).fetchall() if z else []
    con.close()
    pruef(z and z["einheit"] == "m³" and z["liegenschaft_id"] is None and len(a0) == 1
          and a0[0]["stand"] == 1000.5,
          "Zaehler anlegen: Einheit nach Art, Anfangsstand (deutsche Zahl) erfasst")
    if z:
        zid = z["id"]
        c.post(f"/zaehler/{zid}/ablesung", headers=hdr, data={"datum": "2025-12-31", "stand": "1100,5"})
        c.post(f"/zaehler/{zid}/ablesung", headers=hdr, data={"datum": "2025-12-31", "stand": "1120,5",
                                                             "quelle": "abrechnung"})
        c.post(f"/zaehler/{zid}/ablesung", headers=hdr, data={"datum": "2026-01-31", "stand": "abc"})
        c.post(f"/zaehler/{zid}/ablesung", headers=hdr, data={"datum": "31.01.2026", "stand": "5"})
        con = _w_db(mv)
        rows = con.execute("SELECT datum, stand, quelle FROM ablesung WHERE zaehler_id=? ORDER BY datum",
                           (zid,)).fetchall()
        con.close()
        pruef([(r["datum"], r["stand"], r["quelle"]) for r in rows]
              == [("2025-01-01", 1000.5, "manuell"), ("2025-12-31", 1120.5, "abrechnung")],
              "Ablesung: gleicher Tag ueberschreibt, Text/falsches Datum abgelehnt",
              str([tuple(r) for r in rows]))
        h = c.get(f"/zaehler/{zid}", headers=hdr).get_data(as_text=True)
        pruef("120,00" in h and "364 Tagen" in h, "Zaehlerseite zeigt Verbrauch je Abschnitt (120 m³ in 364 Tagen)")
        c.post(f"/zaehler/{zid}/ablesung", headers=hdr, data={"datum": "2026-02-28", "stand": "10"})
        h = c.get(f"/zaehler/{zid}", headers=hdr).get_data(as_text=True)
        pruef("Zählertausch" in h, "Ruecklaufender Zaehler wird markiert")
        if we:
            h = c.get(f"/wohneinheit/{we['id']}", headers=hdr).get_data(as_text=True)
            pruef("TEST-1" in h, "Zaehler erscheint auf der Einheiten-Akte")
        con = _w_db(mv)
        aid = con.execute("SELECT id FROM ablesung WHERE zaehler_id=? AND datum='2026-02-28'",
                          (zid,)).fetchone()[0]
        con.close()
        c.post(f"/ablesung/{aid}/loeschen", headers=hdr)
        c.post(f"/zaehler/{zid}", headers=hdr, data={"nummer": "TEST-1b", "typ": "quatsch"})
        con = _w_db(mv)
        z2 = con.execute("SELECT nummer, typ, aktiv FROM zaehler WHERE id=?", (zid,)).fetchone()
        n_abl = con.execute("SELECT COUNT(*) FROM ablesung WHERE zaehler_id=?", (zid,)).fetchone()[0]
        con.close()
        pruef(tuple(z2) == ("TEST-1b", "strom", 0) and n_abl == 2,
              "Ablesung loeschen; Stammdaten speichern (unbekannte Art -> strom, aktiv aus)")
        c.post(f"/zaehler/{zid}/loeschen", headers=hdr)
        con = _w_db(mv)
        weg = con.execute("SELECT COUNT(*) FROM zaehler WHERE id=?", (zid,)).fetchone()[0] == 0 \
            and con.execute("SELECT COUNT(*) FROM ablesung WHERE zaehler_id=?", (zid,)).fetchone()[0] == 0
        con.close()
        pruef(weg, "Zaehler loeschen entfernt auch seine Ablesungen")
    for u, m in (("/zaehler/999999", "get"), ("/zaehler/999999", "post"),
                 ("/zaehler/999999/ablesung", "post"), ("/zaehler/999999/loeschen", "post"),
                 ("/ablesung/999999/loeschen", "post")):
        r = getattr(c, m)(u, headers=hdr, data={"datum": "2025-01-01", "stand": "1"} if m == "post" else None)
        pruef(r.status_code == 404, f"{m.upper()} {u} -> 404", f"HTTP {r.status_code}")
    pruef(fremd.get("/zaehler").status_code in (301, 302), "Zaehler ohne Sitzung -> Login")
    # NK: Verbrauch aus Zaehlern als eigenen Wert uebernehmen (Seed: Rosenweg 2024)
    con = _w_db(mv)
    nk = con.execute("SELECT id FROM nk_jahr WHERE liegenschaft='Rosenweg 12' AND jahr=2024").fetchone()
    con.close()
    if nk:
        h = c.get(f"/nk/{nk['id']}", headers=hdr).get_data(as_text=True)
        pruef('value="vert_zaehler"' in h and "Wasser kalt (3 Zähler)" in h,
              "NK-Abrechnung bietet 'Verbrauch übernehmen' fuer vorhandene Zaehlerarten")
        c.post(f"/nk/{nk['id']}", headers=hdr, data={"action": "vert_zaehler", "zaehler_typ": "wasser_kalt"})
        con = _w_db(mv)
        wert = con.execute("""SELECT v.wert FROM nk_verteiler v JOIN mieter m ON m.id=v.mieter_id
                              WHERE v.nk_jahr_id=? AND m.name='Sandra Hoffmann'""", (nk["id"],)).fetchone()
        ohne = con.execute("""SELECT v.wert FROM nk_verteiler v JOIN mieter m ON m.id=v.mieter_id
                              WHERE v.nk_jahr_id=? AND m.name='Peter Grabowski'""", (nk["id"],)).fetchone()
        con.close()
        pruef(wert and 29.5 < wert[0] < 30.5 and (ohne is None or ohne[0] is None),
              "NK: Kaltwasser-Verbrauch 2024 je Mieter uebernommen, ohne Zaehler kein Wert",
              str(tuple(wert) if wert else None))
    else:
        pruef(False, "Seed hat NK-Abrechnung Rosenweg 2024")

    # --- Globale Suche ---
    h = c.get("/suche?q=bergm", headers=hdr).get_data(as_text=True)
    pruef(r'/mieter/' in h and "Bergmann" in h and "Treffer" in h,
          "Suche findet Mieter (Teilwort, gross/klein egal)")
    h = c.get("/suche?q=GZ-4471", headers=hdr).get_data(as_text=True)
    pruef("/zaehler/" in h, "Suche findet Zaehler ueber die Nummer")
    h = c.get("/suche?q=Gastherme", headers=hdr).get_data(as_text=True)
    pruef("Vorgänge" in h and "Gastherme warten lassen" in h, "Suche findet Vorgaenge")
    h = c.get("/suche?q=Balkon", headers=hdr).get_data(as_text=True)
    pruef("/wohneinheit/" in h, "Suche findet Wohneinheiten ueber die Ausstattung")
    h = c.get("/suche?q=%25%25", headers=hdr).get_data(as_text=True)
    pruef("Nichts gefunden" in h, "Suche: % ist kein Platzhalter (findet nicht alles)")
    h = c.get("/suche?q=x", headers=hdr).get_data(as_text=True)
    pruef("mindestens zwei Zeichen" in h, "Suche: zu kurze Eingabe wird erklaert")
    h = c.get("/suche?q=<script>alert(1)</script>", headers=hdr).get_data(as_text=True)
    pruef("<script>alert(1)</script>" not in h, "Suche: Eingabe wird escaped")
    h = c.get("/dashboard", headers=hdr).get_data(as_text=True)
    pruef('class="side-search"' in h and 'action="/suche"' in h, "Suchfeld in der Seitenleiste")
    pruef(fremd.get("/suche?q=Bergmann").status_code in (301, 302), "Suche ohne Sitzung -> Login")

    # --- Mieter-Stammdaten: Vertragsart, Anrede, Sprache, Zaehlernummern ---
    c.post("/mieter/neu", headers=hdr,
           data={"name": "Testmieter Stammdaten", "typ": "wohnung", "liegenschaft": "Rosenweg 12",
                 "mietbeginn": "2025-01-01", "vertragsart": "index", "anrede": "herr",
                 "sprache": "de_en", "stromzaehler_nr": " 1ESY-TEST ", "wasserzaehler_nr": ""})
    con = _w_db(mv)
    m = con.execute("SELECT * FROM mieter WHERE name='Testmieter Stammdaten'").fetchone()
    con.close()
    pruef(m and (m["vertragsart"], m["anrede"], m["sprache"], m["stromzaehler_nr"], m["wasserzaehler_nr"])
          == ("index", "herr", "de_en", "1ESY-TEST", None),
          "Mieter anlegen speichert Vertragsart, Anrede, Sprache, Zaehlernummern",
          str(tuple(m[k] for k in ("vertragsart", "anrede", "sprache", "stromzaehler_nr")) if m else None))
    if m:
        h = c.get(f"/mieter/{m['id']}", headers=hdr).get_data(as_text=True)
        pruef('name="vertragsart"' in h and 'value="index" selected' in h and 'name="anrede"' in h
              and 'value="de_en" selected' in h and "1ESY-TEST" in h,
              "Mieterformular zeigt die neuen Stammdaten")
        c.post(f"/mieter/{m['id']}", headers=hdr,
               data={"action": "save", "name": "Testmieter Stammdaten", "typ": "wohnung",
                     "liegenschaft": "Rosenweg 12", "aktiv": "1", "vertragsart": "quatsch",
                     "anrede": "<b>", "sprache": "fr", "stromzaehler_nr": ""})
        con = _w_db(mv)
        m2 = con.execute("SELECT vertragsart, anrede, sprache, stromzaehler_nr FROM mieter WHERE id=?",
                         (m["id"],)).fetchone()
        con.close()
        pruef(tuple(m2) == ("unbefristet", None, "de", None),
              "Mieter bearbeiten: unbekannte Werte fallen auf Standard zurueck", str(tuple(m2)))
    h = c.get("/monatsuebersicht", headers=hdr).get_data(as_text=True)
    pruef("Kommende Mietänderungen" in h and "Staffelmiete" in h,
          "Mieten je Monat: kommende Staffelstufe mit Vertragsart")
    con = _w_db(mv)
    we_k = con.execute("SELECT wohneinheit_id FROM mieter WHERE name='Julia Krause'").fetchone()
    con.close()
    if we_k and we_k[0]:
        h = c.get(f"/wohneinheit/{we_k[0]}", headers=hdr).get_data(as_text=True)
        pruef("Staffelmiete" in h, "Einheiten-Akte nennt die Vertragsart")

    # --- Mieteranschreiben zur NK-Abrechnung ---
    import anschreiben as anschr
    pruef(anschr.anrede_zeile("frau", "Erika Muster") == "Sehr geehrte Frau Muster"
          and anschr.anrede_zeile(None, "X") == "Sehr geehrte Damen und Herren"
          and anschr.anrede_zeile("herr", "Muster, Max", "en") == "Dear Mr Muster",
          "Anschreiben: Anrede aus Anrede-Code und Nachname (de/en)")
    html_ = anschr.zu_html("## Kopf\nText <b>fett</b>\n\nzweiter {name}")
    pruef("<h3 class='as-h'>Kopf</h3>" in html_ and "&lt;b&gt;" in html_ and html_.count("<p>") == 2,
          "Anschreiben: Absaetze, Zwischenueberschrift, HTML wird escaped")
    alle = " ".join(anschr.VORLAGEN.values()) + " ".join(anschr.PLATZHALTER.values())
    pruef(not re.search(r"Tonne|bins|Abwasser|\d[.,]\d{3}|Prozent|percent",
                        " ".join(anschr.VORLAGEN.values()))
          and "–" not in alle and "—" not in alle,
          "Anschreiben-Vorlagen neutral (keine Orte/Zahlen aus der privaten Fassung, keine Gedankenstriche)")
    con = _w_db(mv)
    nk = con.execute("SELECT id FROM nk_jahr WHERE liegenschaft='Rosenweg 12' AND jahr=2024").fetchone()
    berg = con.execute("SELECT id FROM mieter WHERE name='Thomas Bergmann'").fetchone()
    stein = con.execute("SELECT id, mietende FROM mieter WHERE name='Peter Grabowski'").fetchone()
    con.close()
    if nk and berg and stein:
        nid = nk["id"]
        h = c.get(f"/nk/{nid}", headers=hdr).get_data(as_text=True)
        pruef('id="anschreiben"' in h and 'value="anschreiben_save"' in h and "{anrede}" in h,
              "NK-Abrechnung: Abschnitt Anschreiben mit Standardvorlage und Platzhaltern")
        h = c.get(f"/nk/{nid}/mieter/{berg['id']}/drucken", headers=hdr).get_data(as_text=True)
        pruef('class="anschreiben"' in h and "Sehr geehrter Herr Bergmann" in h
              and "Jahr 2024" in h and "English version" not in h,
              "Mieterbrief: deutsches Anschreiben mit Anrede aus den Stammdaten")
        con = _w_db(mv)
        con.execute("UPDATE mieter SET mietende='2025-06-30' WHERE id=?", (stein["id"],))
        con.commit(); con.close()
        h = c.get(f"/nk/{nid}/mieter/{stein['id']}/drucken", headers=hdr).get_data(as_text=True)
        con = _w_db(mv)
        con.execute("UPDATE mieter SET mietende=? WHERE id=?", (stein["mietende"], stein["id"]))
        con.commit(); con.close()
        pruef("Ende Ihres Mietverhältnisses zum 30.06.2025" in h,
              "Ausgezogener Mieter bekommt die Fassung fuer ehemalige Mieter")
        con = _w_db(mv)
        con.execute("UPDATE mieter SET sprache='de_en' WHERE id=?", (berg["id"],))
        con.commit(); con.close()
        c.post(f"/nk/{nid}", headers=hdr,
               data={"action": "anschreiben_save",
                     "anschreiben_aktuell": "{anrede},\n\nEigener Text <script>x</script> fuer {nachname}.",
                     "anschreiben_ehemalig": anschr.VORLAGEN[("ehemalig", "de")],
                     "anschreiben_aktuell_en": "", "anschreiben_ehemalig_en": ""})
        con = _w_db(mv)
        j = con.execute("SELECT anschreiben_aktuell, anschreiben_ehemalig FROM nk_jahr WHERE id=?",
                        (nid,)).fetchone()
        con.close()
        pruef(j and "Eigener Text" in (j[0] or "") and (j[1] or "") == "",
              "Anschreiben speichern: eigener Text bleibt, unveraenderte Standardvorlage -> leer")
        h = c.get(f"/nk/{nid}/mieter/{berg['id']}/drucken", headers=hdr).get_data(as_text=True)
        pruef("Eigener Text &lt;script&gt;" in h and "fuer Bergmann." in h and "<script>x" not in h
              and "English version" in h and "Dear Mr Bergmann" in h,
              "Mieterbrief: eigener Text ersetzt Platzhalter, escaped, englische Fassung bei de_en")
    else:
        pruef(False, "Seed: NK Rosenweg 2024 mit Bergmann/Steinberg vorhanden")

    alt_dir = mv.DOKUMENTE_DIR
    mv._beleg_archiv_setzen("lokal")
    pruef(mv.DOKUMENTE_DIR == Path(mv.DATA_DIR) / "dokumente" / "lokal",
          "Desktop: Dokumente liegen im Datenordner (dokumente/lokal)")
    mv.DOKUMENTE_DIR = alt_dir


# ─────────────────────────────────────────────────────────────────────────────
# G. seo_check.py mitziehen
# ─────────────────────────────────────────────────────────────────────────────
def stufe_g_seo():
    stufe("G. seo_check.py")
    seo = HIER / "seo_check.py"
    if not seo.exists():
        pruef(False, "seo_check.py vorhanden")
        return
    r = subprocess.run([sys.executable, str(seo)], capture_output=True, text=True, cwd=str(HIER))
    pruef(r.returncode == 0, "seo_check.py laeuft durch",
          (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr) else "")


def stufe_y_abschluss(tmp):
    """Kontoauszug abschliessen: Privates weg (auch bei erneutem Einlesen), Gebrauchtes bleibt, Zurueckholen geht."""
    stufe("Y. Kontoauszug abschliessen")
    stmp = Path(tmp) / "abschluss"
    stmp.mkdir(parents=True, exist_ok=True)
    code = r"""
import os, sys, json, io, re
os.environ['MIETVERWALTUNG_LOCAL_ONLY'] = '1'; os.environ['MIETVERWALTUNG_KEIN_NETZ'] = '1'
os.environ['MIETVERWALTUNG_DB_DATEI'] = TMP + '/meine.db'
sys.path.insert(0, LIVE); os.chdir(LIVE)
import app, db
from pathlib import Path
app.DATA_DIR = Path(TMP); db.DB_PATH = Path(TMP) / 'meine.db'; db.init()
c = app.app.test_client(); r = {}
with db.conn() as k:
    k.execute("INSERT INTO liegenschaft (name) VALUES ('Rosenweg 12')")
    k.execute("INSERT INTO mieter (name, aktiv, typ, mietbeginn, liegenschaft) VALUES ('Anna Becker',1,'wohnung','2024-01-01','Rosenweg 12')")
kopf = 'Auftragskonto;Buchungstag;Valutadatum;Buchungstext;Verwendungszweck;Beguenstigter/Zahlungspflichtiger;Kontonummer/IBAN;BIC (SWIFT-Code);Betrag;Waehrung;Info'
def z(tag, zweck, name, betrag): return f'DE1;{tag};{tag};X;{zweck};{name};DE99;BIC;{betrag};EUR;ok'
csv = '\n'.join([kopf, z('03.11.2026','Miete','Anna Becker','700,00'), z('04.11.2026','Geschenk','Oma Erna','50,00'),
    z('05.11.2026','Einkauf','Supermarkt','-80,00'), z('06.11.2026','Grundsteuer Rosenweg','Stadt Musterstadt','-200,00'),
    z('07.11.2026','Darl.-Leistung 123 Tilgung 10,00','Bank','-300,00'), z('08.11.2026','Reparatur','Firma Kat','-90,00'),
    z('09.11.2026','Sparbuch','Tante Ida','60,00')])
def lies(): return c.post('/upload', data={'csv': (io.BytesIO(csv.encode()), 'k.csv')}, content_type='multipart/form-data', follow_redirects=True).get_data(as_text=True)
def stand():
    with db.conn() as k:
        return sorted([x[0] for x in k.execute('SELECT name FROM zahlung')] + [x[0] for x in k.execute('SELECT name FROM ausgabe')])
lies(); r['alle'] = stand()
with db.conn() as k:
    k.execute("UPDATE ausgabe SET kategorie='erhaltung' WHERE name='Firma Kat'")
U = '/zahlungen/abschliessen?bis=2026-11-08'
h = c.get(U).get_data(as_text=True)
st = re.search(r'name="stand" value="(\w+)"', h).group(1)
halten = re.findall(r'name="behalten" value="(\w+)"[^>]*checked', h)
r['vormerkung'] = len(halten)
r['ohne_ja'] = (c.post('/zahlungen/abschliessen', data={'bis': '2026-11-08', 'stand': st, 'behalten': halten}).status_code, len(stand()))
c.post('/zahlungen/abschliessen', data={'bis': '2026-11-08', 'stand': 'falsch', 'confirm': '1'}); r['alter_stand'] = len(stand())
r['csv_vorher'] = len(list((Path(TMP) / 'uploads').glob('*')))
c.post('/zahlungen/abschliessen', data={'bis': '2026-11-08', 'stand': st, 'behalten': halten, 'confirm': '1', 'dateien': '1'})
r['danach'] = stand(); r['csv_nachher'] = len(list((Path(TMP) / 'uploads').glob('*')))
r['sicherung'] = len(list((Path(TMP) / 'backups').glob('*.db')))
roh = (Path(TMP) / 'meine.db').read_bytes(); r['spuren'] = b'Oma Erna' in roh or b'Supermarkt' in roh
r['meldung'] = 'übersprungen, die du beim Abschließen' in lies(); r['nochmal'] = stand()
c.post('/zahlungen/wieder-zulassen'); lies(); r['zurueck'] = stand()
# aufgeteilte Zahlung kommt beim erneuten Einlesen nicht doppelt
with db.conn() as k: zid = k.execute("SELECT id FROM zahlung WHERE name='Anna Becker'").fetchone()[0]
c.post(f'/zahlung/{zid}/aufteilen', data={'betrag': ['500,00', '200,00'], 'monat': ['2026-11', '2026-11']})
r['geteilt'] = stand().count('Anna Becker'); lies(); r['geteilt2'] = stand().count('Anna Becker')
print('ERG' + json.dumps(r))
""".replace("TMP", repr(str(stmp))).replace("LIVE", repr(str(LIVE)))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    zeile = next((l for l in p.stdout.splitlines() if l.startswith("ERG")), None)
    pruef(zeile is not None, "Abschluss-Pruefung laeuft durch", p.stderr[-400:])
    if not zeile:
        return
    e = json.loads(zeile[3:])
    bleibt = ["Anna Becker", "Bank", "Firma Kat", "Stadt Musterstadt", "Tante Ida"]
    pruef(len(e["alle"]) == 7 and e["danach"] == bleibt and e["vormerkung"] == 1,
          "Abschliessen: Miete, Darlehen, Kategorie, Vorgemerktes und Neueres bleiben, Privates ist weg", str(e))
    pruef(e["ohne_ja"] == [302, 7] and e["alter_stand"] == 7, "Abschliessen: ohne Bestaetigung oder mit alter Liste passiert nichts")
    pruef(e["sicherung"] >= 1 and e["csv_vorher"] == 1 and e["csv_nachher"] == 0 and not e["spuren"],
          "Abschliessen: Sicherung angelegt, abgelegte CSV und Reste in der Datenbankdatei entfernt", str(e))
    pruef(e["nochmal"] == bleibt and e["meldung"], "Erneut einlesen: Geloeschtes bleibt draussen, nichts doppelt", str(e["nochmal"]))
    pruef(e["zurueck"] == e["alle"], "Wieder zulassen: Einlesen holt alles zurueck, nichts doppelt", str(e["zurueck"]))
    pruef(e["geteilt"] == 2 and e["geteilt2"] == 2, "Aufgeteilte Zahlung kommt beim erneuten Einlesen nicht doppelt", str(e))


def stufe_k_anlage_v(tmp):
    """Anlage V wie im Vordruck: umgelegt/nicht umgelegt, Umlagen laufend/Abrechnung, § 82b je Jahr. Summen bleiben gleich."""
    stufe("K. Anlage V nach Vordruck")
    stmp = Path(tmp) / "anlagev"
    stmp.mkdir(parents=True, exist_ok=True)
    code = r"""
import os, sys, json
os.environ['MIETVERWALTUNG_LOCAL_ONLY'] = '1'; os.environ['MIETVERWALTUNG_KEIN_NETZ'] = '1'
os.environ['MIETVERWALTUNG_DB_DATEI'] = TMP + '/meine.db'
sys.path.insert(0, LIVE); os.chdir(LIVE)
import app, db
from pathlib import Path
app.DATA_DIR = Path(TMP); db.DB_PATH = Path(TMP) / 'meine.db'; db.init()
c = app.app.test_client(); r = {}
def aus(j=2025):
    with db.conn() as k:
        a = app._vv_auswertung(k, j)
    return next(o for o in a['objekte'] if o['name'] == 'Haus A')
def b(kat, betrag, datum='2025-05-01', **mehr):
    c.post('/vv/buchungen', data={'kategorie': kat, 'betrag': betrag, 'datum': datum, 'liegenschaft': 'Haus A', **mehr})
with db.conn() as k:
    k.execute("INSERT INTO liegenschaft (name) VALUES ('Haus A')")
    k.execute("INSERT INTO vv_afa (liegenschaft, bezeichnung, anschaffungskosten, gebaeude_anteil, afa_satz, afa_beginn) VALUES ('Haus A','Gebäude',200000,100,2,'2020-01-01')")
b('wk_betriebskosten', '1.900,00'); b('wk_verwaltung', '120,00')
o = aus(); r['beispiel'] = (o['wk_summe'], o['block_summe'])
# Abweichung je Buchung; bei Kategorien ohne Trennung wird sie nicht gespeichert
b('wk_versicherung', '100,00', umlage='nein'); b('wk_verwaltung', '30,00', umlage='ja'); b('wk_zinsen', '50,00', umlage='ja')
o = aus(); r['abweichung'] = (o['wk_summe'], o['block_summe'])
b('wk_erhaltung_verteilt', '6.800,00', '2024-07-19', verteilung_jahre='4'); b('wk_erhaltung_verteilt', '1.000,00', '2025-07-19', verteilung_jahre='2')
o = aus(); r['verteilt'] = [(z['label'][-8:], z['betrag'], z['zeile']) for z in o['zeilen_wk'] if z['key'] == 'wk_erhaltung_verteilt']
r['summe'] = (round(sum(z['betrag'] for z in o['zeilen_wk']), 2), o['wk_summe'])
with db.conn() as k:
    k.execute("INSERT INTO mieter (name, aktiv, typ, mietbeginn, liegenschaft) VALUES ('Anna',1,'wohnung','2024-01-01','Haus A')")
    k.execute("INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung) VALUES (1,'2024-01-01',500,100,0)")
    k.execute("INSERT INTO zahlung (buchungsdatum, betrag, mieter_id, zugeordnet_monat, hash) VALUES ('2025-02-01',600,1,'2025-02','z1')")
    k.execute("INSERT INTO zahlung (buchungsdatum, betrag, mieter_id, ist_nk_abrechnung, hash) VALUES ('2025-06-01',80,1,1,'z2')")
    for i, n in enumerate(('Stadt', 'Stadt', 'Stadt')):
        k.execute("INSERT INTO ausgabe (buchungsdatum, betrag, name, hash) VALUES ('2025-03-0%d',10,?,?)" % (i + 1), (n, 'a%d' % i))
b('e_umlagen_erstattung', '30,00')
o = aus(); r['umlagen'] = ({z['key']: (z['betrag'], z['zeile']) for z in o['zeilen_e']}, o['e_summe'])
# Zuordnen mit Merken, Regel anwenden, Sammelzuordnung
c.post('/vv/ausgaben', data={'action': 'zuordnen', 'id': '1', 'kategorie': 'wk_grundsteuer', 'liegenschaft': 'Haus A', 'umlage': 'nein', 'regel_merken': '1'})
with db.conn() as k: k.execute("UPDATE ausgabe SET name='Anders' WHERE id=3")
c.post('/vv/ausgaben', data={'action': 'regeln_anwenden'})
c.post('/vv/ausgaben', data={'action': 'bulk', 'ids': ['3'], 'bulk_kategorie': 'wk_grundsteuer', 'bulk_liegenschaft': 'Haus A', 'bulk_umlage': 'quatsch'})
with db.conn() as k: r['ausgaben'] = [x[0] for x in k.execute('SELECT umlage FROM ausgabe ORDER BY id')]
h = c.get('/vv?jahr=2025').get_data(as_text=True); r['seite'] = ['Nicht umgelegte Kosten' in h, '>78<' in h, '>75<' in h]
h = c.get('/vv?jahr=2024').get_data(as_text=True); r['ohne_nr'] = 'class="nr"' in h
r['csv'] = [z for z in c.get('/vv/export?jahr=2025').get_data(as_text=True).splitlines() if z.startswith('Haus A;') and 'Grundsteuer' in z]
with db.conn() as k:
    r['konto'] = [app._datev_konten(k)['e_umlagen_nachzahlung']]
    k.execute("INSERT INTO datev_konto (kategorie, konto) VALUES ('e_umlagen','4711')")
    r['konto'].append(app._datev_konten(k)['e_umlagen_nachzahlung'])
# Hausgeld: erst ohne Aufteilung, dann zwei Zeitraeume
def h(ab, u, n, ru, **mehr):
    c.post('/vv/hausgeld', data={'liegenschaft': 'Haus A', 'gueltig_ab': ab, 'umgelegt': u, 'nicht_umgelegt': n, 'ruecklage': ru, **mehr})
def ges():
    with db.conn() as k: a = app._vv_auswertung(k, 2025)
    return a['hausgeld_offen_n'], a['hausgeld_offen_summe']
vor = aus()['wk_summe']
b('wk_hausgeld', '260,00', '2025-02-01'); b('wk_hausgeld', '300,00', '2025-08-01')
r['hg_ohne'] = (ges(), round(aus()['wk_summe'] - vor, 2))
h('2025-01-01', '180,00', '35,00', '45,00'); h('2025-07-01', '200,00', '40,00', '60,00')
h('2025-07-01', '1,00', '1,00', '1,00'); h('2025-09-01', '-5,00', '10,00', '0'); h('2025-09-01', '0', '0', '0')
o = aus(); r['hg'] = (ges(), round(o['wk_summe'] - vor, 2), round(o['umlage']['ja']['wk_hausgeld'], 2), round(o['umlage']['nein']['wk_hausgeld'], 2), round(o['ruecklage'], 2))
r['hg_summe'] = round(sum(z['betrag'] for z in o['zeilen_wk']), 2) == o['wk_summe']
r['hg_seite'] = ['Nicht enthalten: Erhaltungsrücklage' in c.get('/vv?jahr=2025').get_data(as_text=True), c.get('/vv/hausgeld?jahr=2025').get_data(as_text=True).count('name="action" value="delete"'),
                 'Erhaltungsrücklage im Hausgeld (nicht enthalten);105,00' in c.get('/vv/export?jahr=2025').get_data(as_text=True)]
with db.conn() as k: lid = k.execute("SELECT id FROM liegenschaft WHERE name='Haus A'").fetchone()[0]
c.post(f'/liegenschaften/{lid}', data={'action': 'save', 'name': 'Haus B'})
with db.conn() as k: r['hg_name'] = [x[0] for x in k.execute('SELECT DISTINCT liegenschaft FROM vv_hausgeld')]
print('ERG' + json.dumps(r))
""".replace("TMP", repr(str(stmp))).replace("LIVE", repr(str(LIVE)))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    zeile = next((l for l in p.stdout.splitlines() if l.startswith("ERG")), None)
    pruef(zeile is not None, "Anlage-V-Pruefung laeuft durch", p.stderr[-600:])
    if not zeile:
        return
    e = json.loads(zeile[3:])
    U, N = "Umgelegte Kosten", "Nicht umgelegte Kosten"
    pruef(e["beispiel"] == [6020.0, {U: 1900.0, N: 120.0}], "Beispiel der amtlichen Anleitung 2025: 6.020 Euro Werbungskosten", str(e["beispiel"]))
    pruef(e["abweichung"] == [6200.0, {U: 1930.0, N: 220.0}], "Einzelne Buchung weicht von der Vorgabe ab, Summe stimmt", str(e["abweichung"]))
    pruef(e["verteilt"] == [["aus 2024", 1700.0, "72"], ["aus 2025", 500.0, "60"]], "Verteilter Erhaltungsaufwand je Entstehungsjahr", str(e["verteilt"]))
    pruef(e["summe"][0] == e["summe"][1] == 8400.0, "Positionen ergeben die Summe der Werbungskosten", str(e["summe"]))
    pruef(e["umlagen"] == [{"e_miete": [500.0, "15 / 18"], "e_umlagen": [100.0, "20"], "e_umlagen_nachzahlung": [80.0, "21"],
                            "e_umlagen_erstattung": [-30.0, "21"]}, 650.0],
          "Laufende Umlagen getrennt von Nachzahlung und Erstattung", str(e["umlagen"]))
    pruef(e["ausgaben"] == ["nein", "nein", ""], "Zuordnen, Merkregel und Sammelzuordnung uebernehmen die Auswahl, Unsinn nicht", str(e["ausgaben"]))
    pruef(all(e["seite"]) and not e["ohne_nr"], "Zeilennummern nur fuer nachgelesene Jahrgaenge", str((e["seite"], e["ohne_nr"])))
    pruef(len(e["csv"]) == 2 and e["csv"][0].endswith(f"10,00;{U};75") and e["csv"][1].endswith(f"20,00;{N};78"),
          "CSV trennt eine Kategorie in umgelegt und nicht umgelegt", str(e["csv"]))
    pruef(e["hg_ohne"] == [[2, 560.0], 0.0], "Hausgeld ohne Aufteilung zaehlt nicht mit und wird gemeldet", str(e["hg_ohne"]))
    pruef(e["hg"] == [[0, 0.0], 455.0, 380.0, 75.0, 105.0] and e["hg_summe"],
          "Hausgeld je Zeitraum geteilt, Ruecklage nie in den Werbungskosten, Teile ergeben die Abbuchung", str(e["hg"]))
    pruef(e["hg_seite"] == [True, 2, True], "Ruecklage steht als Hinweis auf Seite und im CSV, falsche Eingaben abgelehnt", str(e["hg_seite"]))
    pruef(e["hg_name"] == ["Haus B"], "Hausgeld folgt der umbenannten Liegenschaft", str(e["hg_name"]))
    pruef(e["konto"] == ["8106", "4711"], "DATEV: Nachzahlung nutzt das Umlagenkonto der Kanzlei weiter", str(e["konto"]))


def stufe_r_seitenaufbau(tmp):
    """Alle Listen im Aufbau des Dashboards: Kacheln mit heilen Links, Angaben vollstaendig, Summen richtig."""
    stufe("R. Seitenaufbau")
    stmp = Path(tmp) / "aufbau"
    stmp.mkdir(parents=True, exist_ok=True)
    code = r"""
import os, sys, json, re
os.environ['MIETVERWALTUNG_LOCAL_ONLY'] = '1'; os.environ['MIETVERWALTUNG_KEIN_NETZ'] = '1'
os.environ['MIETVERWALTUNG_DB_DATEI'] = TMP + '/meine.db'
sys.path.insert(0, LIVE); os.chdir(LIVE)
import app, db, demo_seed
from pathlib import Path
app.DATA_DIR = Path(TMP); db.DB_PATH = Path(TMP) / 'meine.db'; demo_seed.seed(db.DB_PATH)
c = app.app.test_client(); r = {'ohne': [], 'links': [], 'iban': [], 'neu': []}
seiten = '/monatsuebersicht /zahlungen /vorgaenge /liegenschaften /wohneinheiten /leerstand /mieter /stellplaetze /zaehler /mandanten /nk /hk /vorauszahlungen /vv /belege /datev /finanzen /statistik /darlehen /mietbericht'.split()
for u in seiten:
    h = c.get(u).get_data(as_text=True)
    if 'class="kpi"' not in h: r['ohne'].append(u)
    for z in re.findall(r'<a href=([^ >]+) class="kpi"', h):
        if not re.match(r'"/[^"]*"$', z) or c.get(z.strip('"').replace('&amp;', '&')).status_code != 200: r['links'].append(u + ' ' + z)
    if ('aria-controls="neu"' in h) != ('id="neu"' in h): r['neu'].append(u)
h = c.get('/mieter').get_data(as_text=True)
with db.conn() as k:
    r['iban'] = [m['iban'] for m in k.execute("SELECT iban FROM mieter WHERE typ='wohnung' AND iban IS NOT NULL") if m['iban'] not in h]
    m = k.execute("SELECT * FROM mieter WHERE aktiv=1 AND typ='wohnung' AND liegenschaft='Rosenweg 12' ORDER BY id LIMIT 1").fetchone()
    vorher = [tuple(re.findall(r'[0-9.]+,[0-9]{2} m²', c.get('/liegenschaften').get_data(as_text=True)))]
    for jahr in (1990, 1991): k.execute("INSERT INTO nk_jahr (jahr, liegenschaft, liegenschaft_id) VALUES (?,?,?)", (jahr, m['liegenschaft'], m['liegenschaft_id']))
r['flaeche'] = vorher + [tuple(re.findall(r'[0-9.]+,[0-9]{2} m²', c.get('/liegenschaften').get_data(as_text=True)))]
print('ERG' + json.dumps(r))
""".replace("TMP", repr(str(stmp))).replace("LIVE", repr(str(LIVE)))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    zeile = next((l for l in p.stdout.splitlines() if l.startswith("ERG")), None)
    pruef(zeile is not None, "Seitenaufbau-Pruefung laeuft durch", p.stderr[-400:])
    if not zeile:
        return
    e = json.loads(zeile[3:])
    css = re.sub(r"/\*.*?\*/", "", (LIVE / "static" / "style.css").read_text(encoding="utf-8"), flags=re.S)
    pruef(not re.search(r"(thead|tbody|tfoot)\s*\{[^}]*display:\s*(table|block)\s*[;}]", css),
          "Tabellen: Kopf, Inhalt und Summe teilen sich die Spalten (Druck, schmale Fenster)")
    pruef(not e["ohne"], "Alle Listenseiten haben Kennzahl-Kacheln", str(e["ohne"]))
    pruef(not e["links"], "Kachel-Links sind heil und fuehren auf eine Seite", str(e["links"][:5]))
    pruef(not e["neu"], "Knopf 'Neu' und Formular gehoeren zusammen", str(e["neu"]))
    pruef(not e["iban"], "Mieterliste zeigt jede IBAN", str(e["iban"][:3]))
    pruef(e["flaeche"][0] and e["flaeche"][0] == e["flaeche"][1],
          "Liegenschaften: Gesamtflaeche haengt nicht an der Zahl der NK-Jahre", str(e["flaeche"]))


def main():
    print("Verify mieterverwaltung.org — Wegwerf-DBs, kein Zugriff auf echte Daten/Server.")
    tmp = tempfile.mkdtemp(prefix="mv-verify-")
    try:
        mv = stufe_a_kompilieren()
        db, _ = frische_umgebung(mv, tmp)
        stufe_b_boot(tmp)
        stufe_c_seed_rechenkern(mv, db, tmp)
        # C hat die Test-DB veraendert -> fuer die Smoke-Tests frisch seeden
        frische_umgebung(mv, tmp)
        stufe_d_smoke(mv)
        stufe_e_sandbox(mv, tmp)
        stufe_h_login_reset(mv, tmp)
        stufe_p_aufraeumen(mv, tmp)
        frische_umgebung(mv, tmp)
        stufe_s_sicherheit(mv, tmp)
        frische_umgebung(mv, tmp)
        stufe_f_texte(mv)
        stufe_o_oeffentlich(mv, tmp)
        stufe_u_update_sicherung(mv, tmp)
        stufe_v_schema_migration(db, tmp)
        stufe_l_desktop(mv, tmp)
        stufe_q_neuigkeiten(mv, tmp)
        stufe_y_abschluss(tmp)
        stufe_k_anlage_v(tmp)
        stufe_r_seitenaufbau(tmp)
        stufe_q_update(mv)
        stufe_n_datenordner(tmp)
        stufe_m_mietbericht(mv, tmp)
        stufe_z_zuordnung(mv, tmp)
        stufe_z_nk_vorschlag(mv, tmp)
        stufe_w_uebernahme(mv, tmp)
        stufe_g_seo()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    if fehler:
        print(f"FEHLGESCHLAGEN — {len(fehler)} Problem(e):")
        for f in fehler:
            print("  - " + f)
        sys.exit(1)
    print("ALLES GRUEN — Deploy kann raus.")
    sys.exit(0)


if __name__ == "__main__":
    main()
