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
    dash = (LIVE / "templates" / "dashboard.html").read_text()
    pruef("def nk_abrechnung_erledigt" in appsrc and "offene=offene" in appsrc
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
r['update'] = 'v2999.01.01-01' in h and 'releases/latest' in h
(Path(TMP) / 'update.json').write_text(json.dumps({'neueste': 'v2000.01.01-01', 'geprueft': 9e12}))
r['kein_update'] = 'Neue Version' not in c.get('/dashboard').get_data(as_text=True)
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
    pruef(erg.get("update") is True and erg.get("kein_update") is True,
          "Update-Hinweis nur bei neuerer Version")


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
               "/nebenkostenabrechnung-software", "/vermieter-software", "/notion-mieterverwaltung",
               "/ratgeber", "/techem-heizkostenabrechnung-einlesen"]
APP_SEITEN = ["/dashboard", "/mieter", "/mieter/drucken", "/zahlungen", "/zahlungen/aufraeumen",
              "/vorauszahlungen?jahr=2025", "/nk", "/hk",
              "/vv?jahr=2025", "/liegenschaften", "/mandanten", "/upload", "/absender", "/statistik"]


def stufe_d_smoke(mv):
    stufe("D. Route-Smoke")
    c = mv.app.test_client()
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
        for sub in ("belege", "briefe"):
            (data / sub / u).mkdir(parents=True, exist_ok=True)
            (data / sub / u / "datei.pdf").write_text("x")
    (data / "demo_alt.db-journal").write_text("x")
    for sub in ("belege", "briefe"):
        (data / sub / "preview").mkdir(parents=True, exist_ok=True)
    (data / "demo.db").write_text("x")
    try:
        entfernt = mv._demo_aufraeumen()
        rest = _json.loads(mv.DEMO_USERS_FILE.read_text())["users"]
        pruef(set(rest) == {"frisch", "verl"}, "Abgelaufene Konten (auch gesperrte) entfernt",
              str(sorted(rest)))
        for u in ("alt", "gesperrt", "waise"):
            weg = not (data / f"demo_{u}.db").exists() and not any(
                (data / sub / u).exists() for sub in ("belege", "briefe"))
            pruef(weg, f"Daten von '{u}' komplett geloescht (DB, Belege, Briefe)")
        pruef(not (data / "demo_alt.db-journal").exists(), "SQLite-Nebendateien mitgeloescht")
        for u in ("frisch", "verl"):
            da = (data / f"demo_{u}.db").exists() and (data / "belege" / u / "datei.pdf").exists()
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


def stufe_o_oeffentlich(mv, tmp):
    stufe("O. Oeffentliches Repo")
    code = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in list(LIVE.glob("*.py")) + [LIVE / "requirements.txt"])
    # zusammengesetzt, damit die Begriffe selbst nicht im (oeffentlichen) Code stehen
    verboten = ["1@" + "fangox.com", "kas" + "server", "w021" + "a093", "mv_" + "deploy"]
    treffer = [w for w in verboten if w in code]
    pruef(not treffer, "Kein privates Postfach / Server-Detail im Code", str(treffer))
    app_tpl = [p for p in (LIVE / "templates").glob("*.html")
               if p.name in ("mieterhoehung.html", "base.html", "ueber.html", "dashboard.html")]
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

    # --- Einheitliches Design (seit 28.09.2026 im praxtakt-Stil): alle oeffentlichen
    #     Seiten laden basis.css, die Unterseiten zusaetzlich seite.css ---
    oeffentlich = ["faq", "impressum", "datenschutz", "hilfe", "notion_mieterverwaltung",
                   "ratgeber", "ratgeber_fuer_private_vermieter", "mieterverwaltung_vs_excel",
                   "notion_vs_mieterverwaltung", "mietzahlungen_verwalten", "excel_alternative_fuer_vermieter",
                   "mieter_zahlt_nicht", "nebenkostenabrechnung_software",
                   "techem_heizkostenabrechnung_einlesen", "vermieter_software",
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
    pruef("Techem" in tech and "Nutzer-Nummer" in tech and "Marke der Techem GmbH" in tech,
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
                  "GoBD-konform", "revisionssicher", "24 Stunden", "Werktag", "WISO", "Lexware"):
            if x in txt:
                reste.append(f"{n}: {x}")
        if "konto.mieterverwaltung" in txt:
            reste.append(f"{n}: konto.mieterverwaltung")
    pruef(not reste, "Website: keine Abo-Preise, keine alten Knoepfe, keine Zusagen", "; ".join(reste))
    llms = (LIVE / "llms.txt").read_text(encoding="utf-8")
    pruef("AGPL" in llms and "54 EUR" not in llms and "konto.mieterverwaltung" not in llms,
          "llms.txt beschreibt Open Source statt Abo")
    ds = c.get("/datenschutz", base_url="https://mieterverwaltung.org").get_data(as_text=True)
    if "Vorlage:" in ds:  # oeffentliches Repo: neutrale Vorlage statt der Erklaerung der Website
        pruef(("Föhren" + "kamp") not in ds, "Datenschutz-Vorlage ohne Anschrift des Entwicklers")
    else:
        pruef(all(x in ds for x in ("api.github.com", "Download über GitHub", "7 Tagen", "Matomo"))
              and not any(x in ds for x in ("Lizenzabgleich", "Partnerhinweis", "konto.mieterverwaltung", "PayPal")),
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
        stufe_l_desktop(mv, tmp)
        stufe_m_mietbericht(mv, tmp)
        stufe_z_zuordnung(mv, tmp)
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
