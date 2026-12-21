"""Mietverwaltung — Demo-App (Port 5052).

Demo-Modus: Kein 2FA. Jeder Nutzer bekommt seine eigene SQLite-Datenbank.
Nutzerverwaltung via demo_users.json. Admin-Interface unter /demo/admin.
"""
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template_string,
                   render_template, request, send_from_directory, session,
                   url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import anschreiben as anschr
import belege
import datev
import db
from parser import parse_outbank_csv, parse_outbank_ausgaben_csv, detect_format
import mietbericht
import neuigkeiten
import mieterhoehung_docx as mhdocx

app = Flask(__name__)
# Erster before_request-Handler: Host- und Herkunftspruefung (DNS-Rebinding/CSRF)
import herkunft  # noqa: E402
herkunft.einbauen(app, local_only=os.environ.get("MIETVERWALTUNG_LOCAL_ONLY") == "1",
                  extra_hosts=("mieterverwaltung.org", "www.mieterverwaltung.org"))
# 64 MB — ein mehrseitiger Farbscan sprengt die frueheren 16 MB muehelos.
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
app.permanent_session_lifetime = timedelta(days=90)

TAG_FUER_FOLGEMONAT = 20

# ---------- Demo-Nutzer-Verwaltung ----------

DEMO_USERS_FILE = Path(__file__).parent / "demo_users.json"
LOCAL_ONLY = os.environ.get("MIETVERWALTUNG_LOCAL_ONLY") == "1"
DEMO_ACCOUNT_LIFETIME_DAYS = 7
# Im gehosteten Demo max. so viele Buchungen pro CSV-Import (Missbrauchsschutz).
DEMO_MAX_IMPORT = 10
ALWAYS_PUBLIC_PREFIXES = ("/static/", "/manifest.json", "/apple-touch-icon", "/favicon.ico", "/download/")
DEMO_PUBLIC_PATHS = {"/login", "/logout", "/demo/login", "/demo/logout", "/live", "/hilfe",
                    "/impressum", "/impressum/", "/datenschutz", "/datenschutz/", "/abo-bedingungen", "/abo-bedingungen/",
                    "/anfrage", "/anfrage/", "/download", "/beispiel-kontoauszug.csv", "/cron/reset-demo",
                    "/notion-mieterverwaltung", "/notion-mieterverwaltung/", "/notion-anfrage",
                    "/demo/registrieren", "/demo/registrieren/",
                    "/login/passwort-vergessen", "/login/neues-passwort"}

DATA_DIR = Path(__file__).parent / "data"
BACKUP_KEEP = 30
# Desktop-App (vom Launcher gesetzt, siehe datenordner.py): Standardordner dieses Rechners,
# Rechnername, und ob die App hier gesperrt ist (anderer Rechner hat uebernommen) bzw.
# nach einem Umzug neu gestartet werden muss. Ohne Launcher (Website) bleibt alles None.
DATENORDNER_LOKAL = None
DATENORDNER_RECHNER = None
DATENORDNER_GESPERRT = None
DATENORDNER_NEUSTART = None
# Desktop-App: vom Launcher gesetzt, beendet die App sauber (Sperre frei). None = kein Knopf.
BEENDEN = None


def backup_db(grund: str = "auto"):
    """Legt eine zeitgestempelte Kopie der DB unter data/backups/ ab und
    duennt alte Backups auf die letzten BACKUP_KEEP aus."""
    import shutil
    try:
        src = db.DB_PATH
        if not src or not src.exists():
            return
        bak_dir = src.parent / "backups"
        bak_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = bak_dir / f"{src.stem}-{ts}.db"
        shutil.copy2(src, dest)
        if dest.stat().st_size != src.stat().st_size:
            return
        baks = sorted(bak_dir.glob(f"{src.stem}-*.db"))
        for old in baks[:-BACKUP_KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
        return dest
    except Exception:
        return


# ── Live-Demo-Sandbox: schreibbar, aber pro IP kurz reserviert ───────────────
SANDBOX_TTL = 300           # 5 Min Reservierung pro IP nach der letzten Eingabe
SANDBOX_RESET_HOURS = 4     # kompletter Reset alle 4h (per Cron)


def _client_ip():
    xff = request.headers.get("X-Forwarded-For", "")
    return (xff.split(",")[0].strip() if xff else request.remote_addr) or "?"


# Genau EINE Adresse, ohne Komma/Semikolon/Umbruch (Header-Injection, Mail an Listen)
_EMAIL_RE = re.compile(r"[^@\s,;<>\"']+@[^@\s,;<>\"']+\.[A-Za-z]{2,}")


def _email_ok(email: str) -> bool:
    return bool(email) and len(email) <= 190 and bool(_EMAIL_RE.fullmatch(email))


def _name_ok(name: str) -> bool:
    return bool(name) and len(name) <= 120 and not any(ch in name for ch in "\r\n\t")


def _drossel(art: str, schluessel: str, max_anzahl: int, fenster_s: int) -> bool:
    """True = erlaubt. Zaehler in data/drossel.json (CGI: jede Anfrage ein Prozess).
    Bewusst remote_addr statt X-Forwarded-For: der Header ist frei setzbar."""
    datei = DATA_DIR / "drossel.json"
    jetzt = time.time()
    try:
        daten = json.loads(datei.read_text())
    except Exception:
        daten = {}
    k = f"{art}|{schluessel}"
    liste = [x for x in daten.get(k, []) if jetzt - x < fenster_s]
    erlaubt = len(liste) < max_anzahl
    if erlaubt:
        liste.append(jetzt)
    daten = {kk: [x for x in v if jetzt - x < 86400] for kk, v in daten.items() if kk != k}
    daten[k] = liste
    try:
        DATA_DIR.mkdir(exist_ok=True)
        datei.write_text(json.dumps(daten))
        os.chmod(datei, 0o600)
    except Exception:
        pass
    return erlaubt


# Mindest-Ausfuellzeit und Hoechstalter des Formular-Zeitstempels (Sekunden)
FORMULAR_MIN_S = 5
FORMULAR_MAX_S = 86400


def _bot_verdacht() -> bool:
    """True = Bot. Honeypot gefuellt, Zeitstempel fehlt, zu schnell oder zu alt.
    Ein FEHLENDER Zeitstempel blockiert ebenfalls (Baustein mail-missbrauchsschutz, Regel 1).
    Aufrufer antworten wie bei Erfolg, schicken aber keine Mail."""
    if (request.form.get("website_url") or "").strip():
        return True
    try:
        alter = time.time() - int(request.form.get("ts") or "") / 1000
    except ValueError:
        return True
    return not (FORMULAR_MIN_S <= alter <= FORMULAR_MAX_S)


def _formular_erlaubt(art: str, email: str) -> bool:
    ip = request.remote_addr or "?"
    return _drossel(art + "-ip", ip, 5, 3600) and _drossel(art + "-mail", email.lower(), 2, 86400)


def _sicheres_ziel(ziel, rueckfall: str) -> str:
    """Nur relative Pfade innerhalb der App (kein //host, kein \\host, kein Schema)."""
    ziel = (ziel or "").strip()
    if not ziel.startswith("/") or ziel.startswith("//") or "\\" in ziel or any(ord(c) < 33 for c in ziel):
        return rueckfall
    return ziel


def _sandbox_lock_file():
    return DATA_DIR / "sandbox_lock.json"


def _sandbox_read_lock():
    import json, time
    try:
        d = json.loads(_sandbox_lock_file().read_text())
        return d if (time.time() - float(d.get("ts", 0))) <= SANDBOX_TTL else None
    except Exception:
        return None


def _sandbox_claim(ip):
    """Bei einer Eingabe (POST): reserviert die Sandbox fuer ip, wenn frei,
    abgelaufen oder schon meins. Rueckgabe: (erlaubt, rest_sekunden_der_sperre)."""
    import json, time, os
    cur = _sandbox_read_lock()
    now = time.time()
    if cur is None or cur.get("ip") == ip:
        f = _sandbox_lock_file()
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"ip": ip, "ts": now}))
        os.replace(tmp, f)
        return True, SANDBOX_TTL
    return False, int(SANDBOX_TTL - (now - float(cur["ts"])))


def _sandbox_state(ip):
    """Fuer den Banner (GET): (zustand, rest_sekunden). zustand: frei|meins|fremd."""
    import time
    cur = _sandbox_read_lock()
    if cur is None:
        return "frei", 0
    rest = max(0, int(SANDBOX_TTL - (time.time() - float(cur["ts"]))))
    return ("meins" if cur.get("ip") == ip else "fremd"), rest


def _sandbox_reset_in():
    """Sekunden bis zum naechsten kompletten Reset. Nutzt den vom Cron
    geschriebenen Zeitstempel; faellt sonst auf die 4h-Rasterung zurueck."""
    import time
    now = time.time()
    period = SANDBOX_RESET_HOURS * 3600
    try:
        last = float((DATA_DIR / "last_reset.txt").read_text().strip())
        rest = int(last + period - now)
        if rest > 0:
            return rest
    except Exception:
        pass
    return int(period - (now % period))


def _load_users() -> dict:
    if DEMO_USERS_FILE.exists():
        return json.loads(DEMO_USERS_FILE.read_text())
    # Erststart: Datei mit Admin-Passwort anlegen
    admin_pw = secrets.token_urlsafe(10)
    cfg = {
        "secret_key": secrets.token_urlsafe(48),
        "admin_pw_hash": generate_password_hash(admin_pw),
        "users": {}
    }
    _save_users(cfg)
    print(f"[Demo] Admin-Passwort für /demo/admin: {admin_pw}")
    return cfg


def _save_users(cfg: dict) -> None:
    tmp = DEMO_USERS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    tmp.replace(DEMO_USERS_FILE)


def _account_expires(created_str: str, expires_str: str = None) -> date | None:
    """Gibt das Ablaufdatum zurück. expires_str überschreibt die Standardberechnung."""
    try:
        if expires_str:
            return date.fromisoformat(expires_str)
        return date.fromisoformat(created_str) + timedelta(days=DEMO_ACCOUNT_LIFETIME_DAYS)
    except (ValueError, TypeError):
        return None


# Ordnernamen unter data/belege und data/briefe, die nicht zu einem Demo-Konto
# gehoeren (Live-Sandbox, Desktop-App). Kein Konto darf so heissen, sonst
# teilte es sich die Ordner mit der oeffentlichen Sandbox.
RESERVIERTE_KENNUNGEN = {"preview", "lokal"}
# Unterordner von data/, die je Demo-Konto einen eigenen Ordner haben und beim
# Ablauf/Aufraeumen mitgeloescht werden.
KONTO_ORDNER = ("belege", "briefe", "dokumente")


def _kennung(username: str) -> str:
    return "".join(c for c in (username or "") if c.isalnum() or c in "-_")


def _delete_user_data(uname: str) -> None:
    """Loescht alles, was ein Demo-Konto auf dem Server hinterlaesst:
    eigene DB (samt SQLite-Nebendateien), Belegarchiv, Mieterhoehungsbriefe."""
    import shutil
    safe = _kennung(uname)
    if not safe:
        return
    udb = _user_db_path(uname)
    for p in (udb, udb.with_name(udb.name + "-journal"),
              udb.with_name(udb.name + "-wal"), udb.with_name(udb.name + "-shm")):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
    if safe not in RESERVIERTE_KENNUNGEN:
        for sub in KONTO_ORDNER:
            shutil.rmtree(DATA_DIR / sub / safe, ignore_errors=True)


def _purge_expired_users(cfg: dict) -> list[str]:
    """Entfernt abgelaufene Nutzer aus cfg (in-place) + loescht alle ihre Daten,
    auch bei gesperrten Konten. Gibt Liste geloeschter Nutzernamen zurueck.
    cfg wird NICHT gespeichert."""
    today = date.today()
    deleted = []
    for uname, udata in list(cfg.get("users", {}).items()):
        exp = _account_expires(udata.get("created", ""), udata.get("expires"))
        if exp and today >= exp:
            del cfg["users"][uname]
            _delete_user_data(uname)
            deleted.append(uname)
    return deleted


def _purge_orphans(cfg: dict) -> list[str]:
    """Loescht Demo-DBs und Beleg-/Briefordner, zu denen es kein Konto mehr gibt
    (z. B. Reste frueherer Loeschungen). Gibt die entfernten Pfade (relativ) zurueck."""
    import shutil
    known = {_kennung(u) for u in cfg.get("users", {})}
    removed = []
    for f in DATA_DIR.glob("demo_*.db*"):
        name = f.name[len("demo_"):].split(".db", 1)[0]
        if name not in known:
            f.unlink()
            removed.append(f.name)
    for sub in KONTO_ORDNER:
        base = DATA_DIR / sub
        if not base.is_dir():
            continue
        for d in base.iterdir():
            if d.is_dir() and d.name not in known and d.name not in RESERVIERTE_KENNUNGEN:
                shutil.rmtree(d, ignore_errors=True)
                removed.append(f"{sub}/{d.name}")
    return removed


def _demo_aufraeumen() -> list[str]:
    """Abgelaufene Konten und verwaiste Daten loeschen; fuer Cron und Login."""
    cfg = _load_users()
    deleted = _purge_expired_users(cfg)
    if deleted:
        _save_users(cfg)
    return deleted + _purge_orphans(cfg)


if LOCAL_ONLY:
    app.secret_key = "mietverwaltung-demo-local"
    USERS_CFG = None
else:
    USERS_CFG = _load_users()
    app.secret_key = USERS_CFG["secret_key"]


def _create_user_db(db_path: Path) -> None:
    """Legt eine frische Demo-DB für einen neuen Nutzer an."""
    import importlib.util
    seed_path = Path(__file__).parent / "demo_seed.py"
    spec = importlib.util.spec_from_file_location("demo_seed", seed_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.seed(db_path)


def _beleg_archiv_setzen(kennung: str) -> None:
    """Belegarchiv des jeweiligen Demo-Nutzers aktivieren.

    Liegt bewusst unter data/: dieses Verzeichnis ist in der .htaccess fuer
    den Direktzugriff gesperrt, sonst waeren hochgeladene Rechnungen ueber
    ihre URL abrufbar. Getrennt je Nutzer, damit sich keine zwei Konten
    dieselbe Belegnummer teilen."""
    safe = "".join(ch for ch in (kennung or "demo") if ch.isalnum() or ch in "-_") or "demo"
    belege.ARCHIV = DATA_DIR / "belege" / safe
    belege.THUMBS = belege.ARCHIV / ".vorschau"
    # Mieterhoehungsbriefe gehostet ebenfalls je Nutzer unter data/ (gesperrt);
    # die Desktop-App behaelt ihren bisherigen Ordner live/briefe.
    if not LOCAL_ONLY:
        global BRIEFE_DIR
        BRIEFE_DIR = DATA_DIR / "briefe" / safe
    # Dokumentenablage (Mietvertraege usw.): immer unter data/, je Konto getrennt;
    # in der Desktop-App liegt DATA_DIR im Datenordner des Nutzers.
    global DOKUMENTE_DIR
    DOKUMENTE_DIR = DATA_DIR / "dokumente" / safe


def _user_db_path(username: str) -> Path:
    safe = "".join(c for c in username if c.isalnum() or c in "-_")
    return DATA_DIR / f"demo_{safe}.db"


@app.before_request
def _demo_auth():
    """Setzt DB-Pfad pro Nutzer, prüft Demo-Login und Account-Ablauf."""
    path = request.path or "/"
    # --- Kanonisierung: alles auf https://mieterverwaltung.org (ohne www) ---
    # request.scheme ist auf diesem KAS-Webspace zuverlaessig (kein Proxy-Header),
    # daher loop-sicher: https-non-www loest keine weitere Umleitung aus.
    _host = (request.host or "").split(":")[0]
    if _host not in ("localhost", "127.0.0.1") and (
        _host.startswith("www.") or request.scheme != "https"
    ):
        _target = "https://mieterverwaltung.org" + (path if path != "/" else "/")
        if request.query_string:
            _target += "?" + request.query_string.decode("latin-1")
        return redirect(_target, code=301)
    # Unbekannte URLs sollen einen sauberen 404 liefern statt auf den Demo-Login
    # umzuleiten. Flask matcht die URL VOR den before_request-Handlern, deshalb
    # ist request.url_rule hier bereits None, wenn keine Route passt; mit
    # `return None` faellt der Aufruf durch und Flask wirft selbst den 404.
    # Vorher landete jede tote oder vertippte URL auf /demo/login — der
    # Startseiten-CTA "Ausfuehrliche Erklaerung" zeigte auf so eine URL, und
    # fuer Google sah jede alte URL nach einer Login-Weiterleitung aus.
    if request.url_rule is None:
        return None
    # Desktop-App: Startseite, Demo-Login und Sandbox gibt es dort nicht.
    if LOCAL_ONLY and (path == "/" or path.startswith(("/demo/", "/login", "/live"))):
        return redirect(url_for("dashboard"))
    if any(path.startswith(p) for p in ALWAYS_PUBLIC_PREFIXES):
        return None
    # Homepage + FAQ-Wissensseite sind oeffentlich (indexierbar)
    if path in ("/", "", "/faq", "/faq/", "/homepage.html",
                "/ratgeber-fuer-private-vermieter", "/ratgeber-fuer-private-vermieter/",
                "/mieterverwaltung-vs-excel", "/mieterverwaltung-vs-excel/",
                "/notion-vs-mieterverwaltung", "/notion-vs-mieterverwaltung/",
                "/mietzahlungen-verwalten", "/mietzahlungen-verwalten/",
                "/excel-alternative-fuer-vermieter", "/excel-alternative-fuer-vermieter/",
                "/mieter-zahlt-nicht", "/mieter-zahlt-nicht/",
                "/nebenkostenabrechnung-software", "/nebenkostenabrechnung-software/",
                "/anlage-v-umgelegte-kosten", "/anlage-v-umgelegte-kosten/",
                "/techem-heizkostenabrechnung-einlesen", "/techem-heizkostenabrechnung-einlesen/",
                "/ratgeber", "/ratgeber/",
                "/vermieter-software", "/vermieter-software/",
                "/vermieter-software-kostenlos", "/vermieter-software-kostenlos/",
                "/vermieter-software-mac", "/vermieter-software-mac/"):
        return None
    if path in DEMO_PUBLIC_PATHS or path.startswith("/demo/") or path.startswith("/hilfe"):
        return None

    if LOCAL_ONLY:
        db.DB_PATH = Path(os.environ.get("MIETVERWALTUNG_DB_DATEI") or DATA_DIR / "demo.db")
        _beleg_archiv_setzen("lokal")
        db.init()
        return None

    # Live-Demo-Sandbox: schreibbar, aber pro IP fuer 5 Min reserviert.
    if session.get("readonly_demo"):
        preview_db = DATA_DIR / "preview.db"
        if not preview_db.exists():
            DATA_DIR.mkdir(exist_ok=True)
            _create_user_db(preview_db)
        db.DB_PATH = preview_db
        _beleg_archiv_setzen("preview")
        db.init()
        g.readonly_demo = True
        ip = _client_ip()
        if request.method == "POST":
            ok, rest = _sandbox_claim(ip)
            if not ok:
                flash(f"Gerade testet jemand anderes in der Live-Demo. In etwa "
                      f"{max(1, rest // 60 + 1)} Minute(n) ist sie wieder frei. "
                      f"Ansehen kannst du in der Zwischenzeit alles.", "err")
                return redirect(request.referrer or url_for("dashboard"))
        g.sandbox_zustand, g.sandbox_rest = _sandbox_state(ip)
        g.sandbox_reset_in = _sandbox_reset_in()
        return None

    user = session.get("demo_user")
    if not user:
        # Direktaufruf des Dashboards ohne Session -> in die Live-Sandbox
        if path.rstrip("/") == "/dashboard":
            return redirect(url_for("live_preview"))
        return redirect(url_for("demo_login",
                                next=request.full_path if request.query_string else request.path))

    # Ablauf prüfen
    cfg = _load_users()
    user_data = cfg.get("users", {}).get(user)
    if user_data:
        if user_data.get("locked"):
            session.clear()
            flash("Dein Demo-Konto wurde deaktiviert. Interesse an der Vollversion? info@mieterverwaltung.org", "error")
            return redirect(url_for("demo_login"))
        exp = _account_expires(user_data.get("created", ""), user_data.get("expires"))
        if exp:
            if date.today() >= exp:
                del cfg["users"][user]
                _save_users(cfg)
                _delete_user_data(user)
                session.clear()
                flash("Dein Demo-Konto ist abgelaufen. Interesse an der Vollversion? info@mieterverwaltung.org", "error")
                return redirect(url_for("demo_login"))
            g.demo_expires = exp.strftime("%d.%m.%Y")
            g.demo_days_left = (exp - date.today()).days

    # User-spezifische DB setzen (ggf. neu anlegen)
    udb = _user_db_path(user)
    if not udb.exists():
        DATA_DIR.mkdir(exist_ok=True)
        _create_user_db(udb)
    db.DB_PATH = udb
    _beleg_archiv_setzen(user)
    # Bestandsdatenbanken auf den aktuellen Schemastand bringen (guenstig,
    # weil init() bei passender PRAGMA user_version sofort zurueckkehrt).
    db.init()
    return None


@app.after_request
def _set_robots_header(response):
    # Indexierbar sind Startseite, FAQ und die Landingpages; alle App-Pfade
    # bekommen noindex.
    #
    # WICHTIG: Diese Menge muss deckungsgleich mit sitemap.xml sein. Eine URL in
    # der Sitemap, die hier fehlt, bekommt noindex — die Sitemap meldet sie also
    # zur Indexierung an, der Header verbietet sie. Genau das war bis zum
    # 31.08.2026 bei /notion-mieterverwaltung der Fall, obwohl die Startseite
    # viermal dorthin verlinkt.
    path = request.path.rstrip("/") or "/"
    _indexable = {"/", "/faq", "/ratgeber", "/ratgeber-fuer-private-vermieter",
                  "/mieterverwaltung-vs-excel", "/notion-vs-mieterverwaltung",
                  "/mietzahlungen-verwalten", "/excel-alternative-fuer-vermieter",
                  "/mieter-zahlt-nicht", "/nebenkostenabrechnung-software", "/anlage-v-umgelegte-kosten",
                  "/techem-heizkostenabrechnung-einlesen",
                  "/vermieter-software", "/vermieter-software-kostenlos",
                  "/vermieter-software-mac", "/notion-mieterverwaltung"}
    if path not in _indexable:
        response.headers["X-Robots-Tag"] = "noindex, follow"
    return response


# ---------- Demo Login / Logout ----------

@app.route("/login", methods=["GET", "POST"])
@app.route("/demo/login", methods=["GET", "POST"])
def demo_login():
    if LOCAL_ONLY:
        return redirect(url_for("dashboard"))
    if session.get("demo_user"):
        return redirect(url_for("dashboard"))
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        password = (request.form.get("password") or "").strip()
        cfg = _load_users()
        # Abgelaufene Accounts beim Login bereinigen
        deleted = _purge_expired_users(cfg)
        if deleted:
            _save_users(cfg)
        # Admin meldet sich mit seiner E-Mail an und landet in /demo/admin.
        admin_email = (cfg.get("admin_email") or "").lower()
        if admin_email and username == admin_email:
            if check_password_hash(cfg["admin_pw_hash"], password):
                session.clear()
                session.permanent = True
                session["demo_admin"] = True
                return redirect(url_for("demo_admin"))
            return render_template("demo_login.html", error="Benutzername oder Passwort falsch.",
                                   next_url="")
        # Demo-Nutzer: Benutzername oder hinterlegte E-Mail
        if username not in cfg.get("users", {}):
            username = _user_by_email(cfg, username) or username
        user_data = cfg.get("users", {}).get(username)
        if user_data and check_password_hash(user_data["pw_hash"], password):
            session.clear()
            session.permanent = True
            session["demo_user"] = username
            next_url = _sicheres_ziel(request.form.get("next") or request.args.get("next"), url_for("dashboard"))
            return redirect(next_url)
        if username in deleted:
            error = f"Dein Demo-Konto ist nach {DEMO_ACCOUNT_LIFETIME_DAYS} Tagen abgelaufen. Die App gibt es kostenlos: info@mieterverwaltung.org"
        else:
            error = "Benutzername oder Passwort falsch."
    next_url = request.args.get("next", "")
    return render_template("demo_login.html", error=error, next_url=next_url)


@app.route("/demo/registrieren", methods=["GET", "POST"])
def demo_registrieren():
    if LOCAL_ONLY:
        return redirect(url_for("dashboard"))
    error = None
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip()
        if not _name_ok(name) or not _email_ok(email):
            error = "Bitte Name und gültige E-Mail-Adresse eingeben."
        elif _bot_verdacht():
            return render_template("demo_registrieren.html", done=True, email=email)
        elif not _formular_erlaubt("registrieren", email):
            error = "Zu viele Anmeldungen in kurzer Zeit. Bitte später noch einmal."
        else:
            cfg = _load_users()
            # Benutzername aus Name generieren
            base = re.sub(r'[^a-z0-9]', '', name.lower().replace(" ", "."))[:16] or "demo"
            uname = base
            counter = 2
            while uname in cfg.get("users", {}) or uname in RESERVIERTE_KENNUNGEN:
                uname = f"{base}{counter}"
                counter += 1
            pw = secrets.token_urlsafe(8)
            cfg["users"][uname] = {
                "pw_hash": generate_password_hash(pw),
                "name": name,
                "email": email,
                "created": date.today().isoformat(),
                "note": f"Selbstregistriert – {email}",
            }
            _save_users(cfg)
            DATA_DIR.mkdir(exist_ok=True)
            _create_user_db(_user_db_path(uname))
            try:
                _send_demo_credentials_mail(name, email, uname, pw)
            except Exception:
                _log_anfrage(name, email, "demo-registrierung", f"user={uname}")
            return render_template("demo_registrieren.html", done=True, email=email)
    return render_template("demo_registrieren.html", done=False, error=error)


def _send_demo_credentials_mail(name, email, username, password):
    import subprocess, os, json, tempfile
    expires = (date.today() + timedelta(days=DEMO_ACCOUNT_LIFETIME_DAYS)).strftime("%d.%m.%Y")
    confirm = (
        f"Hallo,\n\n"
        f"dein Demo-Zugang für mieterverwaltung.org ist fertig:\n\n"
        f"  Login:     https://mieterverwaltung.org/demo/login\n"
        f"  Benutzer:  {username}\n"
        f"  Passwort:  {password}\n\n"
        f"Der Zugang ist bis {expires} aktiv.\n\n"
        f"Was du ausprobieren kannst:\n"
        f"- Mieter und Objekte anlegen\n"
        f"- Mietzahlungen tracken (Soll/Ist-Matrix)\n"
        f"- Kontoauszug per CSV importieren\n"
        f"- Betriebskostenabrechnung erstellen\n"
        f"- Mieterhöhung als Word-Dokument generieren\n\n"
        f"Bei Fragen: info@mieterverwaltung.org\n\n"
        f"Viele Grüße\n"
        f"Ralf Fangmeier\n"
        f"fangox – software & web services\n"
        f"https://mieterverwaltung.org\n"
    )
    body_admin = f"Neue Demo-Registrierung\n\nName:   {name}\nE-Mail: {email}\nUser:   {username}\n"
    php = (
        "<?php\n"
        "$d = json_decode(getenv('MV_DATA'), true);\n"
        "$from = \"From: info@mieterverwaltung.org\\r\\nContent-Type: text/plain; charset=UTF-8\";\n"
        "$h1 = $from . \"\\r\\nReply-To: \" . $d['reply'];\n"
        "mail($d['to'], $d['subject'], $d['body'], $h1) or exit(1);\n"
        "$h2 = $from;\n"
        "mail($d['reply'], $d['confirm_subject'], $d['confirm'], $h2);\n"
    )
    env = {**os.environ, "MV_DATA": json.dumps({
        "to":              _anfrage_empfaenger(),
        "subject":         f"Neue Demo-Registrierung: {name}",
        "body":            body_admin,
        "reply":           email,
        "confirm_subject": "Dein Demo-Zugang – mieterverwaltung.org",
        "confirm":         confirm,
    })}
    fd, tmp = tempfile.mkstemp(suffix=".php", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(php)
        result = subprocess.run(["php", tmp], env=env, capture_output=True, timeout=10)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode() or "mail() failed")
    finally:
        os.unlink(tmp)


@app.route("/live")
def live_preview():
    """Live-Demo-Sandbox — kein Login noetig, schreibbar mit IP-Reservierung."""
    session.clear()
    session["readonly_demo"] = True
    session.permanent = True
    return redirect(url_for("dashboard"))


@app.route("/beispiel-kontoauszug.csv")
def beispiel_kontoauszug():
    """Erzeugt einen Beispiel-Kontoauszug (Outbank-CSV) fuer den AKTUELLEN Monat,
    passend zu den aktiven Demo-Mietern. Importiert man ihn, fuellt die
    automatische Zuordnung den offenen laufenden Monat."""
    import sqlite3, csv as _csv, io as _io
    from datetime import date
    t = date.today()
    ym = f"{t.year:04d}-{t.month:02d}"
    dbfile = DATA_DIR / ("preview.db" if session.get("readonly_demo") else "demo.db")
    zeilen = []
    try:
        conn = sqlite3.connect(dbfile)
        conn.row_factory = sqlite3.Row
        for r in conn.execute("""SELECT id, name, iban FROM mieter
                                 WHERE aktiv=1 AND iban IS NOT NULL AND iban!=''
                                 ORDER BY name"""):
            k = conn.execute("""SELECT kaltmiete, nk_vorauszahlung, hk_vorauszahlung FROM kondition
                                WHERE mieter_id=? AND gueltig_ab<=? ORDER BY gueltig_ab DESC LIMIT 1""",
                             (r["id"], ym + "-01")).fetchone()
            if not k:
                continue
            betrag = round((k["kaltmiete"] or 0) + (k["nk_vorauszahlung"] or 0) + (k["hk_vorauszahlung"] or 0), 2)
            if betrag > 0:
                zeilen.append((r["name"], r["iban"], betrag))
        conn.close()
    except Exception:
        pass
    buf = _io.StringIO()
    w = _csv.writer(buf, delimiter=";")
    w.writerow(["Datum", "Valuta", "Betrag", "Währung", "Name", "Nummer", "Bank", "Zweck", "Konto"])
    d = f"{t.day:02d}.{t.month:02d}.{t.year}"
    for name, iban, betrag in zeilen:
        w.writerow([d, d, f"{betrag:.2f}".replace(".", ","), "EUR", name, iban, "",
                    f"Miete {t.month:02d}/{t.year}", "DE00 0000 0000 0000 0000 00"])
    return Response(buf.getvalue().encode("utf-8-sig"), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=beispiel-kontoauszug.csv"})


@app.route("/cron/reset-demo")
def cron_reset_demo():
    """Setzt die Live-Demo-Sandbox (preview.db + demo.db) auf den Anfangszustand
    zurueck und loescht abgelaufene Demo-Konten samt Daten sowie verwaiste
    Reste. Gedacht fuer einen 4-Stunden-URL-Cron. Durch ein Token in
    data/cron_token.txt geschuetzt (data/ ist per .htaccess gesperrt)."""
    import time, shutil
    try:
        token = (DATA_DIR / "cron_token.txt").read_text().strip()
    except Exception:
        token = ""
    if not token or request.args.get("token") != token:
        abort(403)
    import demo_seed as _seed
    _seed.seed(DATA_DIR / "preview.db")
    _seed.seed(DATA_DIR / "demo.db")
    shutil.rmtree(DATA_DIR / "belege" / "preview", ignore_errors=True)
    shutil.rmtree(DATA_DIR / "dokumente" / "preview", ignore_errors=True)
    (DATA_DIR / "last_reset.txt").write_text(str(time.time()))
    try:
        _sandbox_lock_file().unlink()
    except FileNotFoundError:
        pass
    # Abgelaufene Demo-Konten und verwaiste Daten loeschen (Zusage: nach 7 Tagen weg)
    entfernt = _demo_aufraeumen()
    return (f"Demo-Sandbox zurueckgesetzt. Aufgeraeumt: {len(entfernt)}\n", 200,
            {"Content-Type": "text/plain"})


# ---------- Passwort vergessen ----------
# Token nur als SHA-256 in demo_users.json ("resets"), 1 Stunde gueltig,
# einmal verwendbar. Die Antwort ist immer gleich, egal ob die Adresse
# bekannt ist, damit sich keine Konten abfragen lassen.
RESET_TTL = 3600
RESET_MAX_PRO_STUNDE = 3
RESET_MAX_JE_IP = 10          # Reset-Anfragen je IP und Stunde (jede zaehlt, auch unbekannte Adressen)


def _user_by_email(cfg: dict, email: str):
    email = (email or "").strip().lower()
    if not email:
        return None
    for uname, d in cfg.get("users", {}).items():
        if (d.get("email") or "").strip().lower() == email:
            return uname
    return None


def _reset_ziel(cfg: dict, email: str):
    """Liefert "__admin__", einen Benutzernamen oder None."""
    email = (email or "").strip().lower()
    if email and email == (cfg.get("admin_email") or "").lower():
        return "__admin__"
    return _user_by_email(cfg, email)


def _send_mail(to: str, subject: str, body: str) -> None:
    import subprocess, tempfile
    php = (
        "<?php\n"
        "$d = json_decode(getenv('MV_DATA'), true);\n"
        "$h = \"From: info@mieterverwaltung.org\\r\\nContent-Type: text/plain; charset=UTF-8\";\n"
        "mail($d['to'], '=?UTF-8?B?' . base64_encode($d['subject']) . '?=', $d['body'], $h) or exit(1);\n"
    )
    env = {**os.environ, "MV_DATA": json.dumps({"to": to, "subject": subject, "body": body})}
    DATA_DIR.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".php", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(php)
        result = subprocess.run(["php", tmp], env=env, capture_output=True, timeout=10)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode() or "mail() returned false")
    finally:
        os.unlink(tmp)


@app.route("/login/passwort-vergessen", methods=["GET", "POST"])
def passwort_vergessen():
    import hashlib, time
    if LOCAL_ONLY:
        return redirect(url_for("dashboard"))
    gesendet = False
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        cfg = _load_users()
        now = time.time()
        resets = {k: v for k, v in cfg.get("resets", {}).items() if v.get("exp", 0) > now}
        ziel = _reset_ziel(cfg, email)
        juengst = [v for v in resets.values() if v.get("email") == email]
        # IP-Drossel zusaetzlich zur Grenze je Adresse (Baustein mail-missbrauchsschutz, Regel 3).
        # Zaehlt jeden POST, damit auch Durchprobieren fremder Adressen gebremst wird.
        ip_ok = _drossel("passwort-ip", request.remote_addr or "?", RESET_MAX_JE_IP, 3600)
        if ziel and ip_ok and len(juengst) < RESET_MAX_PRO_STUNDE:
            token = secrets.token_urlsafe(32)
            resets[hashlib.sha256(token.encode()).hexdigest()] = {
                "ziel": ziel, "email": email, "exp": now + RESET_TTL}
            cfg["resets"] = resets
            _save_users(cfg)
            link = url_for("passwort_neu", t=token, _external=True, _scheme="https")
            body = (
                "Hallo,\n\n"
                "für dein Konto bei mieterverwaltung.org wurde ein neues Passwort angefordert.\n"
                "Über diesen Link legst du es fest (1 Stunde gültig, einmal verwendbar):\n\n"
                f"{link}\n\n"
                "Hast du das nicht angefordert, kannst du diese Mail einfach ignorieren.\n"
                "Dein bisheriges Passwort bleibt dann unverändert.\n\n"
                "Mieterverwaltung by fangox\nhttps://mieterverwaltung.org\n"
            )
            try:
                _send_mail(email, "Neues Passwort für mieterverwaltung.org", body)
            except Exception as e:
                app.logger.error("Reset-Mail fehlgeschlagen: %s", e)
        elif cfg.get("resets") != resets:
            cfg["resets"] = resets
            _save_users(cfg)
        gesendet = True
    return render_template("passwort_vergessen.html", gesendet=gesendet)


@app.route("/login/neues-passwort", methods=["GET", "POST"])
def passwort_neu():
    import hashlib, time
    if LOCAL_ONLY:
        return redirect(url_for("dashboard"))
    token = request.values.get("t", "")
    key = hashlib.sha256(token.encode()).hexdigest()
    cfg = _load_users()
    eintrag = cfg.get("resets", {}).get(key)
    if not token or not eintrag or eintrag.get("exp", 0) < time.time():
        return render_template("passwort_neu.html", ungueltig=True, token="", error=None)
    error = None
    if request.method == "POST":
        pw1 = request.form.get("pw1", "")
        pw2 = request.form.get("pw2", "")
        if len(pw1) < 10:
            error = "Bitte mindestens 10 Zeichen verwenden."
        elif pw1 != pw2:
            error = "Die beiden Eingaben stimmen nicht überein."
        else:
            ziel = eintrag["ziel"]
            h = generate_password_hash(pw1)
            if ziel == "__admin__":
                cfg["admin_pw_hash"] = h
            elif ziel in cfg.get("users", {}):
                cfg["users"][ziel]["pw_hash"] = h
            # Alle offenen Links dieser Adresse verfallen lassen
            cfg["resets"] = {k: v for k, v in cfg.get("resets", {}).items()
                             if v.get("email") != eintrag.get("email")}
            _save_users(cfg)
            session.clear()
            flash("Dein Passwort ist geändert. Du kannst dich jetzt anmelden.", "ok")
            return redirect(url_for("demo_login"))
    return render_template("passwort_neu.html", ungueltig=False, token=token, error=error)


@app.route("/logout", methods=["GET", "POST"])
@app.route("/demo/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("demo_login"))


# ---------- Demo Admin ----------

@app.route("/demo/admin", methods=["GET", "POST"])
def demo_admin():
    if LOCAL_ONLY:
        return redirect(url_for("dashboard"))
    # Admin-Zugang via separatem Passwort (nicht dasselbe wie Demo-Nutzer)
    if not session.get("demo_admin"):
        if request.method == "POST" and request.form.get("action") == "admin_login":
            pw = request.form.get("admin_pw", "")
            cfg = _load_users()
            if check_password_hash(cfg["admin_pw_hash"], pw):
                session["demo_admin"] = True
            else:
                return render_template("demo_admin.html", admin_ok=False, error="Passwort falsch.")
        else:
            return render_template("demo_admin.html", admin_ok=False, error=None)

    cfg = _load_users()
    msg = None

    if request.method == "POST":
        action = request.form.get("action")
        if action == "add_user":
            uname = (request.form.get("username") or "").strip().lower()
            pw = (request.form.get("password") or "").strip()
            note = (request.form.get("note") or "").strip()
            if uname and pw and re.match(r'^[a-z0-9_-]+$', uname) and uname not in RESERVIERTE_KENNUNGEN:
                cfg["users"][uname] = {
                    "pw_hash": generate_password_hash(pw),
                    "note": note,
                    "created": date.today().isoformat(),
                }
                _save_users(cfg)
                msg = f"Nutzer '{uname}' angelegt."
            else:
                msg = "Ungültiger Benutzername (nur a-z, 0-9, - _; nicht preview/lokal) oder leeres Passwort."
        elif action == "del_user":
            uname = (request.form.get("username") or "").strip().lower()
            if uname in cfg["users"]:
                del cfg["users"][uname]
                _save_users(cfg)
                _delete_user_data(uname)
                msg = f"Nutzer '{uname}' samt Daten gelöscht."
        elif action == "reset_user_db":
            uname = (request.form.get("username") or "").strip().lower()
            if uname in cfg["users"]:
                udb = _user_db_path(uname)
                if udb.exists():
                    udb.unlink()
                _create_user_db(udb)
                msg = f"DB von '{uname}' zurückgesetzt."
        elif action == "set_expires":
            uname = (request.form.get("username") or "").strip().lower()
            new_exp = (request.form.get("new_expires") or "").strip()
            if uname in cfg["users"]:
                try:
                    date.fromisoformat(new_exp)
                    cfg["users"][uname]["expires"] = new_exp
                    _save_users(cfg)
                    msg = f"Ablaufdatum von '{uname}' auf {new_exp} gesetzt."
                except ValueError:
                    msg = "Ungültiges Datum (Format: JJJJ-MM-TT)."
        elif action == "toggle_lock":
            uname = (request.form.get("username") or "").strip().lower()
            if uname in cfg["users"]:
                locked = not cfg["users"][uname].get("locked", False)
                cfg["users"][uname]["locked"] = locked
                _save_users(cfg)
                msg = f"Nutzer '{uname}' {'gesperrt' if locked else 'entsperrt'}."

    # Nutzer-Infos anreichern
    users_info = []
    today = date.today()
    for uname, udata in cfg.get("users", {}).items():
        udb = _user_db_path(uname)
        db_size = f"{udb.stat().st_size / 1024:.0f} KB" if udb.exists() else "—"
        exp = _account_expires(udata.get("created", ""), udata.get("expires"))
        days_left = (exp - today).days if exp else None
        users_info.append({
            "username": uname,
            "name": udata.get("name", ""),
            "email": udata.get("email", ""),
            "note": udata.get("note", ""),
            "created": udata.get("created", ""),
            "expires": exp.strftime("%Y-%m-%d") if exp else "",
            "expires_display": exp.strftime("%d.%m.%Y") if exp else "—",
            "days_left": days_left,
            "db_size": db_size,
            "locked": udata.get("locked", False),
        })

    return render_template("demo_admin.html", admin_ok=True, users=users_info, msg=msg)


def _is_logged_in() -> bool:
    """Kompatibilitäts-Stub — im Demo-Modus immer True wenn demo_user gesetzt."""
    return bool(session.get("demo_user")) or LOCAL_ONLY


@app.after_request
def _no_browser_cache(resp):
    """Verhindert dass Browser geschuetzte Seiten nach dem Logout aus dem Cache zeigt."""
    path = request.path or "/"
    if any(path.startswith(p) for p in ALWAYS_PUBLIC_PREFIXES):
        return resp
    # Homepage und Hilfe dürfen gecached werden
    if path == "/" or path == "" or path.startswith("/hilfe"):
        return resp
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ---------- Liegenschafts-Kontext (aktive Auswahl pro Session) ----------

def _alle_liegenschaften_namen() -> list[str]:
    with db.conn() as c:
        return [r[0] for r in c.execute(
            "SELECT name FROM liegenschaft "
            "UNION "
            "SELECT DISTINCT liegenschaft FROM mieter "
            "WHERE liegenschaft IS NOT NULL AND liegenschaft != '' "
            "ORDER BY name"
        ).fetchall()]


# ---------- Mandanten-Kontext (Eigentuemer) ----------

def _alle_mandanten() -> list:
    with db.conn() as c:
        return c.execute("SELECT * FROM mandant ORDER BY name, id").fetchall()


def _aktiver_mandant_id() -> int | None:
    """ID des aktuell gewaehlten Mandanten oder None (= alle Mandanten)."""
    mid = session.get("aktiver_mandant")
    if not mid:
        return None
    with db.conn() as c:
        if not c.execute("SELECT 1 FROM mandant WHERE id=?", (mid,)).fetchone():
            session.pop("aktiver_mandant", None)
            return None
    return mid


def _aktiver_mandant():
    """Der volle Mandanten-Datensatz (fuer Kopfzeilen) oder None."""
    mid = _aktiver_mandant_id()
    if mid is None:
        return None
    with db.conn() as c:
        return c.execute("SELECT * FROM mandant WHERE id=?", (mid,)).fetchone()


def _mandant_liegenschaften(mid: int) -> list[str]:
    with db.conn() as c:
        return [r[0] for r in c.execute(
            "SELECT name FROM liegenschaft WHERE mandant_id=? ORDER BY name", (mid,)
        ).fetchall()]


def _liegenschaften_im_kontext() -> list[str]:
    """Liegenschaften, die im aktuellen Mandanten-Kontext waehlbar sind
    (fuer den Umschalter). Ohne aktiven Mandanten: alle."""
    mid = _aktiver_mandant_id()
    if mid is not None:
        return _mandant_liegenschaften(mid)
    return _alle_liegenschaften_namen()


def _aktive_liegenschaft() -> str | None:
    """Name der aktuell gewaehlten Liegenschaft oder None, wenn nichts gewaehlt.
    Verwirft die Auswahl, wenn sie nicht (mehr) im aktiven Mandanten-Kontext liegt."""
    name = session.get("aktive_liegenschaft")
    if not name:
        return None
    if name not in _liegenschaften_im_kontext():
        session.pop("aktive_liegenschaft", None)
        return None
    return name


def _sichtbare_liegenschaften() -> list[str] | None:
    """Namen der im aktuellen Kontext sichtbaren Liegenschaften.
    None = keine Einschraenkung (alle Mandanten, keine Liegenschaft gewaehlt)."""
    # Mehrfachauswahl (Dashboard-Filter) hat Vorrang, auf den Kontext beschraenkt.
    mehr = session.get("aktive_liegenschaften")
    if mehr:
        kontext = _liegenschaften_im_kontext()
        sel = [n for n in mehr if n in kontext]
        if sel:
            return sel
    lg = _aktive_liegenschaft()
    if lg:
        return [lg]
    mid = _aktiver_mandant_id()
    if mid is not None:
        return _mandant_liegenschaften(mid)
    return None


def _lg_bedingung(spalte: str = "m.liegenschaft") -> tuple[str, list]:
    """SQL-Fragment (inkl. fuehrendem ' AND ') + Params ueber den NAMEN.
    (Fuer neue/migrierte Abfragen _lg_bedingung_id nutzen.)"""
    namen = _sichtbare_liegenschaften()
    if namen is None:
        return "", []
    if not namen:
        return " AND 1=0", []  # Mandant ohne Liegenschaften → nichts zeigen
    ph = ",".join("?" * len(namen))
    return f" AND {spalte} IN ({ph})", list(namen)


def _sichtbare_liegenschaft_ids() -> list[int] | None:
    """IDs der im aktuellen Kontext sichtbaren Liegenschaften. None = keine
    Einschraenkung. Basis fuer die ID-basierte Kopplung."""
    namen = _sichtbare_liegenschaften()
    if namen is None:
        return None
    if not namen:
        return []
    with db.conn() as c:
        ph = ",".join("?" * len(namen))
        return [r[0] for r in c.execute(
            f"SELECT id FROM liegenschaft WHERE name IN ({ph})", namen).fetchall()]


def _lg_bedingung_id(spalte: str = "m.liegenschaft_id") -> tuple[str, list]:
    """Wie _lg_bedingung, aber ueber liegenschaft_id (rename-sicher)."""
    ids = _sichtbare_liegenschaft_ids()
    if ids is None:
        return "", []
    if not ids:
        return " AND 1=0", []
    ph = ",".join("?" * len(ids))
    return f" AND {spalte} IN ({ph})", list(ids)


@app.context_processor
def _inject_liegenschaft_kontext():
    """Stellt Mandanten- und Liegenschafts-Kontext allen Templates bereit."""
    try:
        namen = _liegenschaften_im_kontext()
    except Exception:
        namen = []
    try:
        mandanten = _alle_mandanten()
        akt_m = _aktiver_mandant()
    except Exception:
        mandanten, akt_m = [], None
    return {
        "aktive_liegenschaft": session.get("aktive_liegenschaft"),
        "aktive_liegenschaften": session.get("aktive_liegenschaften") or [],
        "alle_liegenschaften": namen,
        "alle_mandanten": mandanten,
        "aktiver_mandant": akt_m,
    }


# ---------- Desktop-App: Version, Update-Hinweis, Hintergrunddienste ----------
# Die App ist Open Source (AGPL-3.0) und vollstaendig frei, ohne Lizenz und ohne Werbung.
# Einziger Netzzugriff der Desktop-App: hoechstens einmal am Tag die neueste Version bei
# GitHub abfragen (ohne Nutzerdaten). MIETVERWALTUNG_KEIN_NETZ=1 schaltet das ab (Tests).

GITHUB_REPO = "fangox/mieterverwaltung-app"  # oeffentliches Repo (NICHT fangox/mieterverwaltung = privat)
QUELLCODE_URL = f"https://github.com/{GITHUB_REPO}"
RELEASES_URL = f"{QUELLCODE_URL}/releases/latest"
# Update-Knopf der Desktop-App: Adresse der Website, /download/<ziel> leitet direkt auf die Datei
# des neuesten Releases. So oeffnet sich keine GitHub-Seite, die nach einer Anmeldung aussieht.
WEBSITE_URL = "https://mieterverwaltung.org"
# Freiwillige Unterstuetzung per PayPal ("Projekt unterstuetzen", keine Spende im steuerlichen Sinn).
# Leer = Knopf erscheint nirgends. Nur PayPal-Adressen werden angenommen.
UNTERSTUETZEN_STANDARD = "https://paypal.me/mieterverwaltung"


def _unterstuetzen_url(wert):
    wert = (wert or "").strip()
    return wert if re.match(r"^https://(paypal\.me|www\.paypal\.com|www\.paypal\.me)/[\w./?=&%-]+$", wert) else ""


UNTERSTUETZEN_URL = _unterstuetzen_url(os.environ.get("MIETVERWALTUNG_UNTERSTUETZEN_URL") or UNTERSTUETZEN_STANDARD)


def _app_version():
    try:
        return (Path(__file__).parent / "VERSION.txt").read_text(encoding="utf-8").split("\n", 1)[0].strip()
    except OSError:
        return "unbekannt"


SICHERUNGEN_VOR_UPDATE = 10


def _sicherung_vor_update(data_dir, db_datei, version):
    """Desktop-App: startet eine andere Version als beim letzten Mal, wird die Datenbank
    VOR der Schema-Anpassung (db.init) nach data_dir/sicherungen/ kopiert. So laesst sich
    nach einem Update jederzeit zum alten Stand zurueck. Gibt den Pfad der Sicherung zurueck
    (oder None). Die letzten SICHERUNGEN_VOR_UPDATE Kopien bleiben erhalten."""
    import shutil
    data_dir, db_datei = Path(data_dir), Path(db_datei)
    merker = data_dir / "version_zuletzt.txt"
    try:
        zuletzt = merker.read_text(encoding="utf-8").strip()
    except OSError:
        zuletzt = ""
    ziel = None
    if zuletzt != version and db_datei.exists() and db_datei.stat().st_size > 0:
        ordner = data_dir / "sicherungen"
        ordner.mkdir(parents=True, exist_ok=True)
        stempel = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        ziel = ordner / f"{stempel}_vor-{version}_bisher-{zuletzt or 'unbekannt'}.db"
        shutil.copy2(db_datei, ziel)
        for alt in sorted(ordner.glob("*_vor-*.db"))[:-SICHERUNGEN_VOR_UPDATE]:
            try:
                alt.unlink()
            except OSError:
                pass
    merker.write_text(version + "\n", encoding="utf-8")
    return ziel


def _update_datei():
    return DATA_DIR / "update.json"


def _update_lesen():
    try:
        return json.loads(_update_datei().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _update_schreiben(d):
    try:
        _update_datei().write_text(json.dumps(d), encoding="utf-8")
    except OSError:
        pass


def _neuere_version():
    """Tag der neueren Version bei GitHub, falls es eine gibt, sonst None.
    Tags haben die Form v2026.12.09-01 und lassen sich als Text vergleichen."""
    neu = (_update_lesen().get("neueste") or "").strip()
    alt = _app_version()
    if neu.startswith("v") and alt.startswith("v") and neu > alt:
        return neu
    return None


def _update_pruefen():
    """Neueste Release-Version und ihre Dateien bei GitHub holen und merken.
    Gibt den Tag zurueck, None ohne Antwort (offline oder noch kein Release)."""
    if os.environ.get("MIETVERWALTUNG_KEIN_NETZ") == "1":
        return None
    import urllib.request
    req = urllib.request.Request(
        f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Mieterverwaltung-Desktop"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            antwort = json.loads(r.read().decode("utf-8"))
        tag = (antwort.get("tag_name") or "").strip()
        dateien = [str(a.get("name")) for a in antwort.get("assets") or []]
    except Exception:
        return None
    if not tag:
        return None
    _update_schreiben({**_update_lesen(), "neueste": tag, "dateien": dateien, "geprueft": time.time()})
    return tag


def _rechner_ziel():
    """Schluessel in DOWNLOAD_DATEIEN fuer diesen Rechner und Klartext dazu, sonst (None, None)."""
    global _RECHNER
    if _RECHNER is None:
        _RECHNER = (None, None)
        if sys.platform == "win32":
            _RECHNER = ("windows", "Windows")
        elif sys.platform == "darwin":
            # Nicht platform.machine(): die Intel-Fassung unter Rosetta meldet dort x86_64
            try:
                apple = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True,
                                       text=True, timeout=5).stdout.strip() == "1"
                _RECHNER = ("mac", "Mac mit Apple-Chip") if apple else ("mac-intel", "Mac mit Intel-Prozessor")
            except (OSError, subprocess.SubprocessError):
                pass
    return _RECHNER


_RECHNER = None


def _update_angebot():
    """Neuere Version mit dem passenden Download fuer diesen Rechner, sonst None. Fehlt die Datei im
    Release (der Windows-Build kommt einige Minuten spaeter), fuehrt der Link auf die Release-Seite."""
    version = _neuere_version()
    if not version:
        return None
    ziel, rechner = _rechner_ziel()
    datei = f"Mieterverwaltung-{version}-{DOWNLOAD_DATEIEN[ziel]}" if ziel else None
    if datei and datei in (_update_lesen().get("dateien") or []):
        return {"version": version, "url": f"{WEBSITE_URL}/download/{ziel}",
                "datei": datei, "rechner": rechner, "ziel": ziel}
    return {"version": version, "url": RELEASES_URL, "datei": None, "rechner": rechner, "ziel": ziel}


_DATENORDNER_SEITE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<title>Mieterverwaltung</title><link rel="stylesheet" href="/static/style.css"></head>
<body style="max-width:640px;margin:60px auto;padding:0 20px;font-family:system-ui,sans-serif">
<h2>{{ titel }}</h2><p style="line-height:1.5">{{ text }}</p>
{% if beendbar %}<form method="post" action="/app/beenden"><button type="submit" class="btn">App beenden</button></form>
{% else %}<p class="hint">Beenden: Mac mit Cmd+Q bzw. im Dock-Menü, Windows über das Hausicon unten rechts.</p>{% endif %}
</body></html>"""


@app.before_request
def _datenordner_waechter():
    """Desktop-App: nach einem Umzug des Datenordners oder wenn ein anderer Rechner die
    Daten uebernommen hat, nichts mehr anzeigen oder speichern, nur noch erklaeren."""
    if not LOCAL_ONLY or request.path.startswith("/static/") or request.path == "/app/beenden":
        return
    if DATENORDNER_NEUSTART:
        return render_template_string(
            _DATENORDNER_SEITE, titel="Bitte neu starten", beendbar=BEENDEN is not None,
            text=f"Der Datenordner ist jetzt {DATENORDNER_NEUSTART}. Beende die Mieterverwaltung "
                 "und öffne sie wieder, dann arbeitet sie mit diesem Ordner."), 409
    if DATENORDNER_GESPERRT:
        return render_template_string(
            _DATENORDNER_SEITE, titel="Hier gesperrt", beendbar=BEENDEN is not None,
            text=f"Die Mieterverwaltung wurde inzwischen auf „{DATENORDNER_GESPERRT}“ geöffnet. "
                 "Damit nicht auf zwei Rechnern gleichzeitig gespeichert wird und Änderungen "
                 "verloren gehen, ist sie hier gesperrt. Bitte beende sie auf diesem Rechner."), 423


@app.before_request
def _desktop_hintergrund():
    """Desktop-App: Miet-Report-Waechter starten, hoechstens taeglich nach Updates schauen."""
    if not LOCAL_ONLY or request.path.startswith("/static/") or os.environ.get("MIETVERWALTUNG_KEIN_NETZ") == "1":
        return
    _mietbericht_waechter_starten()
    d = _update_lesen()
    if d.get("aus"):
        return  # vom Nutzer abgeschaltet (Ueber die App)
    if time.time() - float(d.get("geprueft") or 0) > 86400:
        _update_schreiben({**d, "geprueft": time.time()})
        threading.Thread(target=_update_pruefen, daemon=True).start()


# ---------- Miet-Report (mietbericht.py): 2x im Monat per E-Mail ueber das eigene Postfach ----------

_mietbericht_waechter = {"laeuft": False}


def _mietbericht_einst():
    return mietbericht.Einstellungen(DATA_DIR)


def _mietbericht_berechnen(heute=None):
    with db.conn() as c:
        return mietbericht.berechnen(c, heute, kondition_fuer_monat=kondition_fuer_monat,
                                     mieter_aktiv_im_monat=mieter_aktiv_im_monat)


def _mietbericht_waechter_starten():
    """Einmal je Prozess: stuendlich pruefen, ob ein Bericht faellig ist, auch ohne Seitenaufruf."""
    if _mietbericht_waechter["laeuft"] or not LOCAL_ONLY:
        return
    _mietbericht_waechter["laeuft"] = True
    import threading
    import time as _t

    def schleife():
        while True:
            try:
                if DATENORDNER_GESPERRT or DATENORDNER_NEUSTART:
                    return  # Daten gehoeren jetzt einem anderen Rechner bzw. Ordner
                mietbericht.pruefen_und_senden(_mietbericht_einst(), _mietbericht_berechnen)
            except Exception as e:  # Postfach falsch, Netz weg: merken, beim naechsten Mal neu
                try:
                    _mietbericht_einst().aendern(letzter_fehler=f"{datetime.now():%d.%m.%Y %H:%M}: {e}")
                except Exception:
                    pass
            _t.sleep(3600)

    threading.Thread(target=schleife, daemon=True).start()


@app.route("/mietbericht", methods=["GET", "POST"])
def mietbericht_seite():
    einst = _mietbericht_einst()
    if request.method == "POST":
        if not LOCAL_ONLY:
            abort(403)
        f = request.form
        aktion = f.get("aktion")
        if aktion == "speichern":
            try:
                tage = sorted({int(t) for t in (f.get("tag1"), f.get("tag2")) if t and 1 <= int(t) <= 28})
            except ValueError:
                tage = []
            werte = {
                "aktiv": bool(f.get("aktiv")), "tage": tage or [7, 21],
                "nur_bei_offenen": bool(f.get("nur_bei_offenen")),
                "smtp_host": (f.get("smtp_host") or "").strip(),
                "smtp_port": int(f.get("smtp_port") or 587),
                "smtp_sicherheit": "ssl" if f.get("smtp_sicherheit") == "ssl" else "starttls",
                "smtp_benutzer": (f.get("smtp_benutzer") or "").strip(),
                "absender": (f.get("absender") or "").strip(),
                "empfaenger": (f.get("empfaenger") or "").strip(),
                "app_url": url_for("dashboard", _external=True),
            }
            if f.get("smtp_passwort"):  # leer = bisheriges behalten
                werte["smtp_passwort"] = f.get("smtp_passwort")
            einst.aendern(**werte)
            flash("Miet-Report gespeichert.", "ok")
        elif aktion in ("test", "jetzt"):
            try:
                mietbericht.senden(einst.lesen(), _mietbericht_berechnen())
                flash(f"Bericht verschickt an {einst.lesen()['empfaenger']}.", "ok")
            except Exception as e:
                flash(f"Versand ging nicht: {e}", "err")
        return redirect(url_for("mietbericht_seite"))

    e = einst.lesen() if LOCAL_ONLY else dict(mietbericht.STANDARD)
    b = _mietbericht_berechnen()
    return render_template("mietbericht.html", einst=e, bericht=b,
                           vorschau=mietbericht.html(b, e.get("app_url") or url_for("dashboard", _external=True)),
                           betreff=mietbericht.betreff(b))


@app.context_processor
def _inject_app_info():
    return {"local_only": LOCAL_ONLY, "app_beendbar": LOCAL_ONLY and BEENDEN is not None,
            "neuigkeiten_popup": _neuigkeiten_popup, "app_version": _app_version,
            "update": _update_angebot() if LOCAL_ONLY else None,
            "releases_url": RELEASES_URL, "website_url": WEBSITE_URL, "unterstuetzen_url": UNTERSTUETZEN_URL,
            "quellcode_url": QUELLCODE_URL}


DOWNLOAD_DATEIEN = {   # /download/<ziel> -> Datei im neuesten Release
    "mac": "arm64.dmg",
    "mac-intel": "x86_64.dmg",
    "windows": "windows-x64-setup.exe",
    "windows-zip": "windows-x64.zip",
}
_TAG_MUSTER = re.compile(r"^v\d{4}\.\d{2}\.\d{2}-\d+$")


def _neuester_tag():
    """Tag des neuesten Releases ueber die Weiterleitung von .../releases/latest
    (keine API, also kein Ratenlimit). 15 Minuten im Datenordner gemerkt; None bei Fehler."""
    merker = DATA_DIR / "download_tag.json"
    try:
        d = json.loads(merker.read_text(encoding="utf-8"))
        if time.time() - d["zeit"] < 900 and _TAG_MUSTER.match(d["tag"]):
            return d["tag"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    import http.client
    try:
        verb = http.client.HTTPSConnection("github.com", timeout=5)
        verb.request("HEAD", f"/{GITHUB_REPO}/releases/latest", headers={"User-Agent": "mieterverwaltung.org"})
        ort = verb.getresponse().getheader("Location") or ""
        verb.close()
    except (OSError, http.client.HTTPException):
        return None
    tag = ort.rstrip("/").rsplit("/tag/", 1)[-1] if "/tag/" in ort else ""
    if not _TAG_MUSTER.match(tag):
        return None
    try:
        merker.write_text(json.dumps({"tag": tag, "zeit": time.time()}), encoding="utf-8")
    except OSError:
        pass
    return tag


@app.route("/download")
@app.route("/download/<ziel>")
def download(ziel=None):
    """Website-Knoepfe: direkt die passende Datei des neuesten Releases, ohne Ziel
    (oder wenn GitHub nicht antwortet) die Release-Seite mit allen Dateien."""
    if ziel is None:
        return redirect(RELEASES_URL)
    if ziel not in DOWNLOAD_DATEIEN:
        abort(404)
    tag = _neuester_tag()
    if not tag:
        return redirect(RELEASES_URL)
    return redirect(f"{QUELLCODE_URL}/releases/download/{tag}/Mieterverwaltung-{tag}-{DOWNLOAD_DATEIEN[ziel]}")


def _datenbank_leer(c):
    return not any(c.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                   for t in ("liegenschaft", "wohneinheit", "mieter"))


@app.route("/ueber")
def ueber_seite():
    with db.conn() as c:
        leer = _datenbank_leer(c)
    import datenordner as dord
    # Den schon benutzten Ordner nicht noch einmal vorschlagen
    vorschlag = dord.icloud_vorschlag()
    if vorschlag and Path(vorschlag).resolve() == Path(DATA_DIR).resolve():
        vorschlag = None
    in_icloud = "com~apple~CloudDocs" in Path(DATA_DIR).parts
    return render_template("ueber.html", version=_app_version(), datenordner=str(DATA_DIR),
                           quellcode_url=QUELLCODE_URL, leer=leer,
                           update_aus=bool(_update_lesen().get("aus")),
                           ordner_waehlbar=DATENORDNER_LOKAL is not None,
                           ist_standard=(DATENORDNER_LOKAL is not None
                                         and Path(DATA_DIR).resolve() == Path(DATENORDNER_LOKAL).resolve()),
                           standardordner=str(DATENORDNER_LOKAL or ""),
                           icloud_vorschlag=vorschlag, in_icloud=in_icloud,
                           konflikte=dord.konfliktkopien(DATA_DIR) if LOCAL_ONLY else [])


_BEENDET_SEITE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<title>Mieterverwaltung beendet</title><link rel="stylesheet" href="/static/style.css"></head>
<body style="max-width:640px;margin:60px auto;padding:0 20px;font-family:system-ui,sans-serif">
<h2>Mieterverwaltung beendet</h2>
<p style="line-height:1.5">Alles ist gespeichert. Du kannst dieses Browserfenster jetzt schließen.
Die Daten sind wieder frei, auch für deinen anderen Rechner.</p>
</body></html>"""


@app.route("/app/beenden", methods=["POST"])
def app_beenden():
    """Desktop-App: Knopf in der Seitenleiste. Das Schliessen des Browsers beendet die App
    nicht; ohne diesen Knopf blieb die Sperre im Datenordner oft unbemerkt stehen."""
    if not LOCAL_ONLY or BEENDEN is None:
        abort(404)
    ende = BEENDEN

    def _spaeter():
        time.sleep(0.8)   # erst die Abschiedsseite ausliefern
        ende()
    threading.Thread(target=_spaeter, daemon=True).start()
    return render_template_string(_BEENDET_SEITE)


@app.route("/ueber/datenordner", methods=["POST"])
def datenordner_wechseln():
    """Desktop-App: Datenordner umziehen (z. B. nach iCloud Drive) oder auf einen Ordner
    umstellen, in dem schon Daten liegen (zweiter Rechner). Danach Neustart."""
    global DATENORDNER_NEUSTART
    if not LOCAL_ONLY or DATENORDNER_LOKAL is None:
        abort(404)
    import datenordner as dord
    ziel = DATENORDNER_LOKAL if request.form.get("standard") == "1" else request.form.get("ziel")
    if request.form.get("standard") == "1":
        # Zurueck in den Standardordner: der alte Stand von vor dem Umzug kommt aus dem Weg
        # (in die lokalen Sicherungen), dann wird der aktuelle Stand hineinkopiert.
        dord.alten_stand_beiseite(DATENORDNER_LOKAL, Path(DATENORDNER_LOKAL) / "sicherungen")
    try:
        ergebnis = dord.umziehen(DATA_DIR, ziel, DATENORDNER_RECHNER or "?")
    except dord.UmzugFehler as e:
        flash(str(e), "err")
        return redirect(url_for("ueber_seite"))
    except OSError as e:
        flash(f"Der Ordner ließ sich nicht anlegen oder beschreiben: {e}", "err")
        return redirect(url_for("ueber_seite"))
    neu = Path(os.path.expanduser(str(ziel).strip().strip('"')))
    dord.zeiger_schreiben(DATENORDNER_LOKAL, neu)
    DATENORDNER_NEUSTART = (f"{neu} (dort lagen schon Daten, die werden jetzt benutzt; "
                            f"der bisherige Stand bleibt in {DATA_DIR})"
                            if ergebnis == "vorhanden" else str(neu))
    return redirect(url_for("ueber_seite"))


@app.route("/ueber/update-pruefung", methods=["POST"])
def update_pruefung_schalten():
    """Desktop-App: taegliche Nachfrage bei GitHub nach neuen Versionen an- oder abschalten."""
    if not LOCAL_ONLY:
        abort(404)
    aus = request.form.get("aus") == "1"
    d = _update_lesen()
    d["aus"] = aus
    if aus:
        d.pop("neueste", None)
    _update_schreiben(d)
    flash("Die App fragt nicht mehr nach neuen Versionen." if aus
          else "Die App schaut wieder einmal am Tag nach neuen Versionen.", "ok")
    return redirect(url_for("ueber_seite"))


@app.route("/ueber/update-suchen", methods=["POST"])
def update_suchen():
    """Desktop-App: Knopf "Jetzt nach Updates suchen". Geht auch bei abgeschalteter Tagesabfrage."""
    if not LOCAL_ONLY:
        abort(404)
    if not _update_pruefen():
        flash("GitHub hat nicht geantwortet. Prüfe deine Internetverbindung und versuche es später noch einmal.", "err")
    elif _neuere_version():
        flash(f"Es gibt eine neue Version: {_neuere_version()}.", "ok")
    else:
        flash("Du hast die neueste Version.", "ok")
    return redirect(url_for("ueber_seite"))


@app.route("/neuigkeiten")
def neuigkeiten_seite():
    """Desktop-App: Versionshistorie. Wer sie oeffnet, hat die Neuerungen gesehen."""
    if not LOCAL_ONLY:
        abort(404)
    eintraege = neuigkeiten.alle()
    if eintraege:
        neuigkeiten.gesehen(DATA_DIR, eintraege[0]["version"], eintraege)
    return render_template("neuigkeiten.html", eintraege=eintraege)


@app.route("/neuigkeiten/gesehen", methods=["POST"])
def neuigkeiten_gesehen():
    """Knopf "Verstanden" im Popup. Fremde Herkunft weist der Guard in herkunft.py ab."""
    if not LOCAL_ONLY:
        abort(404)
    if not neuigkeiten.gesehen(DATA_DIR, request.form.get("version", "")):
        abort(400)
    return "", 204


def _neuigkeiten_popup():
    """Ungelesene Neuerungen fuers Popup in base.html. Website und Demo: immer leer."""
    if not LOCAL_ONLY:
        return []
    try:
        with db.conn() as c:
            leer = _datenbank_leer(c)
        return neuigkeiten.ungelesen(DATA_DIR, leer)
    except Exception:  # ein Hinweis darf nie eine Seite verhindern
        app.logger.exception("Neuigkeiten")
        return []


@app.route("/beispieldaten", methods=["POST"])
def beispieldaten_laden():
    """Desktop-App: Beispieldaten nur in eine LEERE Datenbank laden, nie ueber echte Daten."""
    if not LOCAL_ONLY:
        abort(404)
    with db.conn() as c:
        leer = _datenbank_leer(c)
    if not leer:
        flash("Beispieldaten gibt es nur für eine leere Mieterverwaltung. Deine Daten bleiben unverändert.", "err")
        return redirect(url_for("dashboard"))
    import demo_seed
    demo_seed.seed(db.DB_PATH)
    flash("Beispieldaten geladen. Zum Ausprobieren gedacht; für den echten Einsatz am besten in einem "
          "neuen Datenordner anfangen.", "ok")
    return redirect(url_for("dashboard"))


@app.route("/liegenschaft/wechseln", methods=["POST"])
def liegenschaft_wechseln():
    name = (request.form.get("name") or "").strip()
    naechste = _sicheres_ziel(request.form.get("next"), url_for("dashboard"))
    # Einzelauswahl und Mehrfachauswahl schliessen sich gegenseitig aus.
    session.pop("aktive_liegenschaften", None)
    if name and name in _liegenschaften_im_kontext():
        session["aktive_liegenschaft"] = name
    else:
        session.pop("aktive_liegenschaft", None)
    return redirect(naechste)


@app.route("/liegenschaften/filter", methods=["POST"])
def liegenschaften_filter():
    """Mehrere Liegenschaften gleichzeitig auswaehlen (Dashboard-Filter).
    Leere oder vollstaendige Auswahl = keine Einschraenkung (alle)."""
    namen = request.form.getlist("lg")
    kontext = _liegenschaften_im_kontext()
    sel = [n for n in namen if n in kontext]
    naechste = _sicheres_ziel(request.form.get("next"), url_for("dashboard"))
    # Einzelauswahl verwerfen, damit sich beide nicht widersprechen.
    session.pop("aktive_liegenschaft", None)
    if sel and len(sel) < len(kontext):
        session["aktive_liegenschaften"] = sel
    else:
        session.pop("aktive_liegenschaften", None)
    return redirect(naechste)


@app.route("/mandant/wechseln", methods=["POST"])
def mandant_wechseln():
    raw = (request.form.get("id") or "").strip()
    naechste = _sicheres_ziel(request.form.get("next"), url_for("dashboard"))
    # Beim Mandantenwechsel die Liegenschaftsauswahl verwerfen.
    session.pop("aktive_liegenschaft", None)
    session.pop("aktive_liegenschaften", None)
    if raw.isdigit() and _mandant_existiert(int(raw)):
        session["aktiver_mandant"] = int(raw)
    else:
        session.pop("aktiver_mandant", None)
    return redirect(naechste)


def _mandant_existiert(mid: int) -> bool:
    with db.conn() as c:
        return c.execute("SELECT 1 FROM mandant WHERE id=?", (mid,)).fetchone() is not None


@app.route("/mandanten", methods=["GET", "POST"])
def mandanten():
    """Eigentuemer/Mandanten verwalten (Name, Adresse, Steuernummer) und
    Liegenschaften zuordnen."""
    if request.method == "POST":
        f = request.form
        action = f.get("action", "save")
        with db.conn() as c:
            if action == "delete":
                mid = int(f["id"])
                c.execute("UPDATE liegenschaft SET mandant_id=NULL WHERE mandant_id=?", (mid,))
                c.execute("DELETE FROM mandant WHERE id=?", (mid,))
                if session.get("aktiver_mandant") == mid:
                    session.pop("aktiver_mandant", None)
                flash("Mandant gelöscht. Seine Liegenschaften sind jetzt ohne Zuordnung.", "ok")
            elif action == "zuordnen":
                lg_id = int(f["liegenschaft_id"])
                m_raw = (f.get("mandant_id") or "").strip()
                mid = int(m_raw) if m_raw.isdigit() else None
                c.execute("UPDATE liegenschaft SET mandant_id=? WHERE id=?", (mid, lg_id))
                flash("Zuordnung gespeichert.", "ok")
            else:
                werte = (
                    (f.get("name") or "").strip() or "Ohne Namen",
                    clean_str(f.get("adresse")),
                    clean_str(f.get("steuernummer")),
                    clean_str(f.get("kontoinhaber")),
                    clean_str(f.get("iban")),
                    clean_str(f.get("bic")),
                    clean_str(f.get("bank")),
                    clean_str(f.get("notiz")),
                )
                if f.get("id"):
                    c.execute(
                        "UPDATE mandant SET name=?, adresse=?, steuernummer=?, kontoinhaber=?, "
                        "iban=?, bic=?, bank=?, notiz=? WHERE id=?",
                        werte + (int(f["id"]),))
                    flash("Mandant gespeichert.", "ok")
                else:
                    c.execute(
                        "INSERT INTO mandant (name, adresse, steuernummer, kontoinhaber, iban, bic, bank, notiz) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        werte)
                    flash("Mandant angelegt.", "ok")
        return redirect(url_for("mandanten"))

    with db.conn() as c:
        mandanten_rows = c.execute("""
            SELECT m.*,
                   (SELECT COUNT(*) FROM liegenschaft l WHERE l.mandant_id = m.id) AS n_lg
            FROM mandant m ORDER BY m.name, m.id
        """).fetchall()
        liegenschaften_rows = c.execute("""
            SELECT l.*, m.name AS mandant_name
            FROM liegenschaft l LEFT JOIN mandant m ON m.id = l.mandant_id
            ORDER BY l.name
        """).fetchall()
    return render_template("mandanten.html",
                           mandanten=mandanten_rows,
                           liegenschaften=liegenschaften_rows)






# ---------- Helpers ----------

def mietmonat_fuer(buchungsdatum: str | None) -> str | None:
    """ISO-Datum (YYYY-MM-DD) → 'YYYY-MM'. Tag >= TAG_FUER_FOLGEMONAT → Folgemonat."""
    if not buchungsdatum:
        return None
    y, m, d = buchungsdatum.split("-")
    y, m, d = int(y), int(m), int(d)
    if d >= TAG_FUER_FOLGEMONAT:
        m += 1
        if m == 13:
            m = 1
            y += 1
    return f"{y:04d}-{m:02d}"


def clean_str(value: str | None) -> str | None:
    """Whitespace trimmen, leere Strings und der String 'None' werden zu NULL."""
    if value is None:
        return None
    s = value.strip()
    if not s or s.lower() == "none":
        return None
    return s


def _zahl_oder_none(value: str | None) -> float | None:
    """Formularzahl (deutsch oder mit Punkt); leer oder unlesbar = None."""
    s = (value or "").strip()
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _zahl_oder_0(value: str | None) -> float:
    return _zahl_oder_none(value) or 0.0


EINHEIT_TYPEN = ("wohnung", "gewerbe", "sonstige")

VERTRAGSARTEN = {
    "unbefristet": "Unbefristet",
    "befristet":   "Befristet (Zeitmietvertrag)",
    "index":       "Indexmiete",
    "staffel":     "Staffelmiete",
}
ANREDEN = {"": "ohne", "frau": "Frau", "herr": "Herr", "familie": "Familie"}
SPRACHEN = {"de": "deutsch", "de_en": "deutsch + englisch"}


def _mieter_stammdaten_speichern(c, mieter_id: int, f) -> None:
    """Vertragsart, Anrede, Briefsprache und Zaehlernummern eines Mieters.
    Eigenes UPDATE, damit die gewachsenen INSERT/UPDATE-Listen nicht wachsen."""
    anrede = (f.get("anrede") or "").strip().lower()
    c.execute("""UPDATE mieter SET vertragsart=?, anrede=?, sprache=?,
                                   stromzaehler_nr=?, wasserzaehler_nr=?
                 WHERE id=?""",
              (f.get("vertragsart") if f.get("vertragsart") in VERTRAGSARTEN else "unbefristet",
               anrede if anrede in ANREDEN and anrede else None,
               f.get("sprache") if f.get("sprache") in SPRACHEN else "de",
               (clean_str(f.get("stromzaehler_nr")) or "")[:40] or None,
               (clean_str(f.get("wasserzaehler_nr")) or "")[:40] or None,
               mieter_id))


def _einheit_typ(value: str | None) -> str:
    v = (value or "").strip()
    return v if v in EINHEIT_TYPEN else "wohnung"


_MIET_PATTERN = re.compile(
    # "miet" als Wortstamm faengt Miete/Mietzahlung/Mietzins etc., aber NICHT
    # "mietsicherheit" (Kaution-Vokabular) — daher negativer Lookahead. So wird
    # eine Misch-Zahlung "Mietzahlung + Kaution" korrekt als Miete erkannt.
    r"\b(miet(?!sicherheit)\w*|\w*miete\w*|nebenkosten|nk-?vor\w*|hk-?vor\w*|hauskosten)\b"
)


def ist_kaution_zahlung(zweck: str | None) -> bool:
    """True, wenn der Verwendungszweck auf eine reine Kautionszahlung hindeutet.

    Wenn neben dem Kaution-Vokabular auch ein Miet-Begriff im selben Zweck
    auftaucht (z.B. „Miete + Kaution 4/26"), ist es vermutlich eine
    Mischzahlung und wird NICHT als reine Kaution gefuehrt — sonst landet
    der komplette Betrag in der Kaution und der Miet-Ist-Wert bleibt leer.
    Der Kaution-Anteil wird in dem Fall ueber `mieter.kaution_ist_manuell`
    oder eine separate Zahlung gepflegt.
    """
    if not zweck:
        return False
    z = zweck.lower()
    if not any(k in z for k in ("kaution", "deposit", "mietsicherheit")):
        return False
    # Mischzahlung mit Mietbegriff → nicht auto-flaggen
    if _MIET_PATTERN.search(z):
        return False
    return True


def month_iter(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield f"{y:04d}-{m:02d}"
        m += 1
        if m == 13:
            m = 1
            y += 1


def parse_month_to_date(ym: str) -> date:
    y, m = ym.split("-")
    return date(int(y), int(m), 1)


def kondition_fuer_monat(konditionen, ym: str):
    """Kondition mit max(gueltig_ab) wo gueltig_ab <= 1. des Monats."""
    monat_anfang = parse_month_to_date(ym).isoformat()
    gueltig = [k for k in konditionen if (k["gueltig_ab"] or "") <= monat_anfang]
    if not gueltig:
        return None
    return max(gueltig, key=lambda k: k["gueltig_ab"])


def mieter_aktiv_im_monat(mieter, ym: str) -> bool:
    monat_anfang = parse_month_to_date(ym)
    y, m = monat_anfang.year, monat_anfang.month
    monat_ende = date(y + (m // 12), (m % 12) + 1, 1) if m < 12 else date(y + 1, 1, 1)
    if mieter["mietbeginn"] and mieter["mietbeginn"] >= monat_ende.isoformat():
        return False
    if mieter["mietende"] and mieter["mietende"] < monat_anfang.isoformat():
        return False
    return True


def miete_unbekannt(mieter, konditionen, ym: str) -> bool:
    """Mieter wohnt schon hier, aber fuer den Monat ist noch keine Miete hinterlegt.
    Zahlungen aus solchen Monaten sind kein Guthaben: sonst verdecken sie spaetere Rueckstaende."""
    return kondition_fuer_monat(konditionen, ym) is None and mieter_aktiv_im_monat(mieter, ym)


def _disambiguate_by_parent(c, treffer: list[int]) -> int | None:
    """Bei mehreren Treffern: wenn die Treffer in einer Eltern-Kind-Beziehung
    stehen (z.B. Wohnung + verknüpfter Stellplatz), den Wurzel-Elternteil
    zurückgeben. Sonst None (= weiterhin mehrdeutig)."""
    if len(treffer) < 2:
        return None
    placeholders = ",".join("?" for _ in treffer)
    rows = c.execute(
        f"SELECT id, parent_mieter_id FROM mieter WHERE id IN ({placeholders})",
        treffer
    ).fetchall()
    parents = {r["id"]: r["parent_mieter_id"] for r in rows}
    # Wurzel suchen: Datensatz dessen parent NICHT in der Treffermenge ist
    wurzeln = [mid for mid, pid in parents.items() if pid not in parents]
    if len(wurzeln) == 1:
        return wurzeln[0]
    return None


def _name_norm(s: str) -> str:
    """Vergleichsform eines Namens: Banken schreiben Umlaute mal als ü, mal als u oder ue
    ("Bernd Muller" fuer "Bernd Müller"). Beide Seiten werden gleich behandelt:
    Akzente weg, ß -> ss, ae/oe/ue -> a/o/u, Leerraum zusammengezogen."""
    import unicodedata
    s = (s or "").lower().replace("ß", "ss")
    s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
    s = s.replace("ae", "a").replace("oe", "o").replace("ue", "u")
    return " ".join(s.split())


def _soll_zum(c, mieter_id: int, datum: str) -> float | None:
    k = c.execute("SELECT kaltmiete, nk_vorauszahlung, hk_vorauszahlung FROM kondition "
                  "WHERE mieter_id=? AND gueltig_ab<=? ORDER BY gueltig_ab DESC LIMIT 1",
                  (mieter_id, datum)).fetchone()
    return round((k[0] or 0) + (k[1] or 0) + (k[2] or 0), 2) if k else None


def _familie_nach_betrag(c, mieter_id, betrag, datum=None):
    """Wohnung + verknuepfte Garagen/Stellplaetze: passt der Betrag genau zur Sollmiete
    genau eines Familienmitglieds, bekommt dieses die Zahlung (z. B. 20 EUR Garage separat
    ueberwiesen). Sonst bleibt der bisherige Treffer."""
    if not mieter_id or betrag is None:
        return mieter_id
    zeile = c.execute("SELECT parent_mieter_id FROM mieter WHERE id=?", (mieter_id,)).fetchone()
    wurzel = (zeile[0] if zeile and zeile[0] else mieter_id)
    familie = [wurzel] + [r[0] for r in c.execute(
        "SELECT id FROM mieter WHERE parent_mieter_id=? AND aktiv=1", (wurzel,))]
    if len(familie) < 2:
        return mieter_id
    # Massgeblich ist der Monat, fuer den die Zahlung zaehlt (ab TAG_FUER_FOLGEMONAT der Folgemonat),
    # geprueft am Monatsende: eine Garage ab dem 02.10. gilt so schon fuer die Oktober-Zahlung vom 29.09.
    d = date.fromisoformat((datum or date.today().isoformat())[:10])
    j, m = d.year, d.month
    if d.day >= TAG_FUER_FOLGEMONAT:
        j, m = (j + 1, 1) if m == 12 else (j, m + 1)
    monatsende = (date(j + 1, 1, 1) if m == 12 else date(j, m + 1, 1)) - timedelta(days=1)
    passend = [mid for mid in familie if _soll_zum(c, mid, monatsende.isoformat()) == round(float(betrag), 2)]
    return passend[0] if len(passend) == 1 else mieter_id


def auto_match_mieter(c, name: str, iban: str, betrag=None, datum=None):
    """Namenssuche wie bisher (umlaut-tolerant), danach Feinwahl in der Familie nach Betrag."""
    return _familie_nach_betrag(c, _auto_match_name(c, name, iban), betrag, datum)


def _auto_match_name(c, name: str, iban: str):
    """Match nur über Name/Alias. Liefert mieter_id NUR bei eindeutigem Treffer
    oder wenn die Mehrfachtreffer alle zur selben Mieter-Familie (Wohnung +
    verknüpfte Stellplätze) gehören — dann gewinnt der Elternteil.
    Reihenfolge: 1) exakter Name, 2) exakter Alias, 3) Substring-Match."""
    if not name:
        return None
    n_lower = _name_norm(name)
    if not n_lower:
        return None

    rows = c.execute("SELECT id, name, aliasnamen FROM mieter WHERE aktiv = 1").fetchall()

    # 1) exakter Name
    treffer = [r["id"] for r in rows if _name_norm(r["name"]) == n_lower]
    if len(treffer) == 1:
        return treffer[0]
    if len(treffer) > 1:
        parent = _disambiguate_by_parent(c, treffer)
        if parent is not None:
            return parent
        return None  # echt mehrdeutig → manuell

    # 2) exakter Alias
    treffer = []
    for r in rows:
        for alias in (r["aliasnamen"] or "").split(","):
            if _name_norm(alias) == n_lower:
                treffer.append(r["id"])
                break
    if len(treffer) == 1:
        return treffer[0]
    if len(treffer) > 1:
        parent = _disambiguate_by_parent(c, treffer)
        if parent is not None:
            return parent
        return None

    # 3) Substring (z.B. "Max Müller" in "Max Müller GmbH") – nur wenn eindeutig oder Eltern-Familie
    treffer = []
    for r in rows:
        matched = False
        if r["name"]:
            mn = _name_norm(r["name"])
            if mn and (mn in n_lower or n_lower in mn):
                treffer.append(r["id"])
                matched = True
        if not matched:
            for alias in (r["aliasnamen"] or "").split(","):
                a = _name_norm(alias)
                if a and (a in n_lower or n_lower in a):
                    treffer.append(r["id"])
                    break
    if len(treffer) == 1:
        return treffer[0]
    if len(treffer) > 1:
        parent = _disambiguate_by_parent(c, treffer)
        if parent is not None:
            return parent
    return None


# ---------- Routes ----------

@app.route("/")
def homepage():
    danke = request.args.get("danke") == "1"
    vorname = request.args.get("name", "").split()[0] if request.args.get("name") else ""
    return render_template("homepage.html", danke=danke, vorname=vorname)


@app.route("/homepage.html")
def homepage_alt():
    # Alte, entfernte statische Root-Homepage -> 301 auf die Startseite
    return redirect(url_for("homepage"), code=301)


@app.route("/faq")
@app.route("/faq/")
def faq():
    return render_template("faq.html")


@app.route("/anfrage", methods=["POST"])
def anfrage():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    einheiten = request.form.get("einheiten", "").strip()
    nachricht = request.form.get("nachricht", "").strip()
    if not _name_ok(name) or not _email_ok(email):
        return redirect(url_for("homepage") + "#kontakt")
    if _bot_verdacht():
        return redirect("/?danke=1#kontakt")
    if not _formular_erlaubt("anfrage", email):
        return redirect(url_for("homepage") + "#kontakt")
    try:
        _send_anfrage_mail(name, email, einheiten, nachricht)
    except Exception:
        _log_anfrage(name, email, einheiten, nachricht)
    from urllib.parse import urlencode
    return redirect("/?" + urlencode({"danke": "1", "name": name}) + "#kontakt")


def _anfrage_empfaenger():
    """Wohin Kontakt- und App-Anfragen der Website gehen: data/anfrage_an.txt (Server,
    nicht im Repo), sonst die oeffentliche Kontaktadresse."""
    try:
        adr = (DATA_DIR / "anfrage_an.txt").read_text(encoding="utf-8").strip()
    except OSError:
        adr = ""
    return adr or "info@mieterverwaltung.org"


def _send_anfrage_mail(name, email, einheiten, nachricht):
    import subprocess, os, json, tempfile
    body = (
        f"Neue Anfrage zu Anpassung/Weiterentwicklung ueber mieterverwaltung.org\n\n"
        f"Name:       {name}\n"
        f"E-Mail:     {email}\n"
        f"Einheiten:  {einheiten or '-'}\n\n"
        f"Nachricht:\n{nachricht or '-'}\n"
    )
    # Daten sicher per JSON-Env uebergeben – kein Shell-Quoting-Problem
    php = (
        "<?php\n"
        "$d = json_decode(getenv('MV_DATA'), true);\n"
        "$from = \"From: info@mieterverwaltung.org\\r\\nContent-Type: text/plain; charset=UTF-8\";\n"
        # Benachrichtigung an uns
        "$h1 = $from . \"\\r\\nReply-To: \" . $d['reply'];\n"
        "mail($d['to'], $d['subject'], $d['body'], $h1) or exit(1);\n"
        # Bestätigung an Kunden
        "$confirm = \"Hallo,\\n\\n\"\n"
        "  . \"danke fuer deine Nachricht, sie ist bei mir angekommen. Ich schaue sie mir an.\\n\\n\"\n"
        "  . \"Die App selbst ist kostenlos und Open Source. Herunterladen kannst du sie hier:\\n\"\n"
        "  . \"  https://mieterverwaltung.org/download\\n\\n\"\n"
        "  . \"Erreichbar bin ich unter info@mieterverwaltung.org oder +49 157 5173 7131.\\n\\n\"\n"
        "  . \"Viele Gruesse\\nRalf Fangmeier\\nfangox - software & web services\\nhttps://mieterverwaltung.org\\n\";\n"
        "$h2 = $from;\n"
        "mail($d['reply'], 'Deine Nachricht an Mieterverwaltung.org', $confirm, $h2);\n"
    )
    env = {**os.environ, "MV_DATA": json.dumps({
        "to":      _anfrage_empfaenger(),
        "subject": f"Anfrage Anpassung: {name}",
        "body":    body,
        "reply":   email,
    })}
    fd, tmp = tempfile.mkstemp(suffix=".php", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(php)
        result = subprocess.run(["php", tmp], env=env, capture_output=True, timeout=10)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode() or "mail() returned false")
    finally:
        os.unlink(tmp)


def _log_anfrage(name, email, einheiten, nachricht):
    from datetime import datetime
    log = DATA_DIR / "anfragen.log"
    DATA_DIR.mkdir(exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat()} | {name} | {email} | {einheiten} | {nachricht[:200]}\n")


@app.route("/notion-mieterverwaltung")
@app.route("/notion-mieterverwaltung/")
def notion_mieterverwaltung():
    danke = request.args.get("danke") == "1"
    vorname = request.args.get("name", "").split()[0] if request.args.get("name") else ""
    return render_template("notion_mieterverwaltung.html", danke=danke, vorname=vorname)


@app.route("/notion-anfrage", methods=["POST"])
def notion_anfrage():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    if not _name_ok(name) or not _email_ok(email):
        return redirect("/notion-mieterverwaltung#template-holen")
    if _bot_verdacht():
        return redirect("/notion-mieterverwaltung?danke=1#template-holen")
    if not _formular_erlaubt("notion", email):
        return redirect("/notion-mieterverwaltung#template-holen")
    try:
        _send_notion_mail(name, email)
    except Exception:
        _log_anfrage(name, email, "notion-template", "")
    from urllib.parse import urlencode
    return redirect("/notion-mieterverwaltung?" + urlencode({"danke": "1", "name": name}) + "#template-holen")


# NOTION_TEMPLATE_URL wird gesetzt sobald der öffentliche Notion-Link verfügbar ist
NOTION_TEMPLATE_URL = "https://rain-silence-9e1.notion.site/Mieterverwaltung-37fc6b4bfab180a78260f8360c970c5d"


def _send_notion_mail(name, email):
    import subprocess, os, json, tempfile
    body_admin = (
        f"Neue Notion-Template-Anfrage\n\n"
        f"Name:   {name}\n"
        f"E-Mail: {email}\n"
    )
    confirm = (
        f"Hallo,\n\n"
        f"hier ist dein Notion-Template zur Mieterverwaltung:\n\n"
        f"{NOTION_TEMPLATE_URL}\n\n"
        f"Klick auf den Link, dann auf \"Duplizieren\" (oben rechts in Notion) –\n"
        f"und das Template landet direkt in deinem Workspace.\n\n"
        f"Im Template enthalten:\n"
        f"- 🏢 Objekte\n"
        f"- 👤 Mieter\n"
        f"- 💶 Mietzahlungen (Soll/Ist)\n"
        f"- 🔧 Aufgaben\n"
        f"- 📄 Dokumente\n"
        f"- 📈 Mieterhöhungen\n"
        f"- 🧾 Betriebskosten\n\n"
        f"Brauchst du mehr als Notion bietet? Unsere Software kann Kontoauszüge\n"
        f"importieren, NK-Abrechnungen erstellen und Mieterhöhungen als Word-Dokument\n"
        f"ausgeben. Bis 3 Einheiten kostenlos, Pro 30 Tage gratis testen: https://mieterverwaltung.org\n\n"
        f"Viele Grüße\n"
        f"Ralf Fangmeier\n"
        f"fangox – software & web services\n"
        f"https://mieterverwaltung.org\n"
    )
    php = (
        "<?php\n"
        "$d = json_decode(getenv('MV_DATA'), true);\n"
        "$from = \"From: info@mieterverwaltung.org\\r\\nContent-Type: text/plain; charset=UTF-8\";\n"
        "$h1 = $from . \"\\r\\nReply-To: \" . $d['reply'];\n"
        "mail($d['to'], $d['subject'], $d['body'], $h1) or exit(1);\n"
        "$h2 = $from;\n"
        "mail($d['reply'], $d['confirm_subject'], $d['confirm'], $h2);\n"
    )
    env = {**os.environ, "MV_DATA": json.dumps({
        "to":              _anfrage_empfaenger(),
        "subject":         f"Notion-Template-Anfrage: {name}",
        "body":            body_admin,
        "reply":           email,
        "confirm_subject": "Dein Notion-Template zur Mieterverwaltung",
        "confirm":         confirm,
    })}
    fd, tmp = tempfile.mkstemp(suffix=".php", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(php)
        result = subprocess.run(["php", tmp], env=env, capture_output=True, timeout=10)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode() or "mail() failed")
    finally:
        os.unlink(tmp)


@app.route("/impressum")
@app.route("/impressum/")
def impressum():
    return render_template("impressum.html")


@app.route("/abo-bedingungen")
@app.route("/abo-bedingungen/")
def abo_bedingungen():
    # Seit 09.12.2026 kein Abo mehr (Open Source): alte Links landen bei "Kostenlos und Open Source".
    return redirect("/#preise", code=301)


@app.route("/datenschutz")
@app.route("/datenschutz/")
def datenschutz():
    return render_template("datenschutz.html")


@app.route("/ratgeber-fuer-private-vermieter")
@app.route("/ratgeber-fuer-private-vermieter/")
def ratgeber_fuer_private_vermieter():
    return render_template("ratgeber_fuer_private_vermieter.html")


@app.route("/mieterverwaltung-vs-excel")
@app.route("/mieterverwaltung-vs-excel/")
def mieterverwaltung_vs_excel():
    return render_template("mieterverwaltung_vs_excel.html")


@app.route("/notion-vs-mieterverwaltung")
@app.route("/notion-vs-mieterverwaltung/")
def notion_vs_mieterverwaltung():
    return render_template("notion_vs_mieterverwaltung.html")


@app.route("/mietzahlungen-verwalten")
@app.route("/mietzahlungen-verwalten/")
def mietzahlungen_verwalten():
    return render_template("mietzahlungen_verwalten.html")


@app.route("/excel-alternative-fuer-vermieter")
@app.route("/excel-alternative-fuer-vermieter/")
def excel_alternative_fuer_vermieter():
    return render_template("excel_alternative_fuer_vermieter.html")


@app.route("/mieter-zahlt-nicht")
@app.route("/mieter-zahlt-nicht/")
def mieter_zahlt_nicht():
    return render_template("mieter_zahlt_nicht.html")


@app.route("/anlage-v-umgelegte-kosten")
@app.route("/anlage-v-umgelegte-kosten/")
def anlage_v_umgelegte_kosten():
    return render_template("anlage_v_umgelegte_kosten.html")


@app.route("/nebenkostenabrechnung-software")
@app.route("/nebenkostenabrechnung-software/")
def nebenkostenabrechnung_software():
    return render_template("nebenkostenabrechnung_software.html")


@app.route("/techem-heizkostenabrechnung-einlesen")
@app.route("/techem-heizkostenabrechnung-einlesen/")
def techem_heizkostenabrechnung_einlesen():
    return render_template("techem_heizkostenabrechnung_einlesen.html")


@app.route("/ratgeber")
@app.route("/ratgeber/")
def ratgeber():
    return render_template("ratgeber.html")


@app.route("/vermieter-software-kostenlos")
@app.route("/vermieter-software-kostenlos/")
def vermieter_software_kostenlos():
    return render_template("vermieter_software_kostenlos.html")


@app.route("/vermieter-software-mac")
@app.route("/vermieter-software-mac/")
def vermieter_software_mac():
    return render_template("vermieter_software_mac.html")


@app.route("/vermieter-software")
@app.route("/vermieter-software/")
def vermieter_software():
    return render_template("vermieter_software.html")


@app.route("/hilfe/")
@app.route("/hilfe")
def hilfe():
    """Hilfe-Dokumentation."""
    return render_template("hilfe.html")


# ---------- Dashboard (Uebersicht) ----------

MONATE_LANG = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
               "September", "Oktober", "November", "Dezember"]
WOCHENTAGE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MIETE_FAELLIG_TAG = 5   # bis dahin gilt die laufende Monatsmiete nicht als Rueckstand (§ 556b: 3. Werktag)


def _offene_nk_posten():
    # Offene NK-Posten (nicht abgehakt), in beide Richtungen — respektiert den
    # Liegenschafts-/Mandanten-Filter. saldo<0 = Mieter schuldet dir (Forderung),
    # saldo>0 = du schuldest dem Mieter (Rueckzahlung/Guthaben).
    lg_sql2, lg_p2 = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        offen_rows = c.execute(f"""
            SELECT a.id AS abr_id, a.saldo, m.name,
                   we.bezeichnung AS wohnung, j.jahr, j.id AS nk_id,
                   j.faellig_am AS faellig
            FROM nk_abrechnung a
            JOIN mieter m ON m.id = a.mieter_id
            JOIN nk_jahr j ON j.id = a.nk_jahr_id
            LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
            WHERE a.bezahlt = 0 AND ABS(a.saldo) > 0.01{lg_sql2}
            ORDER BY j.jahr DESC, nachname(m.name)
        """, lg_p2).fetchall()
    heute_iso = date.today().isoformat()
    forderungen, rueckzahlungen = [], []
    for r in offen_rows:
        item = {"abr_id": r["abr_id"], "name": r["name"], "wohnung": r["wohnung"],
                "jahr": r["jahr"], "nk_id": r["nk_id"], "betrag": round(abs(r["saldo"]), 2),
                "faellig": r["faellig"], "ueberfaellig": bool(r["faellig"] and r["faellig"] < heute_iso)}
        (forderungen if r["saldo"] < 0 else rueckzahlungen).append(item)
    offene = {
        "forderungen": forderungen, "rueckzahlungen": rueckzahlungen,
        "summe_forderungen": round(sum(i["betrag"] for i in forderungen), 2),
        "summe_rueckzahlungen": round(sum(i["betrag"] for i in rueckzahlungen), 2),
    }
    return offene


def _kommende_mieten():
    # Kuenftige Konditionen: Staffelstufen und angekuendigte Erhoehungen, die
    # sonst nirgends sichtbar sind, bis sie greifen.
    heute_iso = date.today().isoformat()
    lg_sql3, lg_p3 = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        kommend_rows = c.execute(f"""
            SELECT k.gueltig_ab, k.kaltmiete, k.nk_vorauszahlung, k.hk_vorauszahlung,
                   m.id AS mid, m.name, m.vertragsart, we.bezeichnung AS wohnung
            FROM kondition k
            JOIN mieter m ON m.id = k.mieter_id
            LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
            WHERE k.gueltig_ab > ? AND m.aktiv = 1{lg_sql3}
            ORDER BY k.gueltig_ab, nachname(m.name)
        """, [heute_iso] + lg_p3).fetchall()
        kommend = []
        for r in kommend_rows:
            jetzt = _aktuelle_kondition(c, r["mid"], heute_iso)
            alt_kalt = (jetzt["kaltmiete"] if jetzt else 0) or 0
            neu_kalt = r["kaltmiete"] or 0
            kommend.append({
                "mid": r["mid"], "name": r["name"], "wohnung": r["wohnung"],
                "ab": r["gueltig_ab"], "vertragsart": r["vertragsart"],
                "alt": round(alt_kalt, 2), "neu": round(neu_kalt, 2),
                "diff": round(neu_kalt - alt_kalt, 2),
                "warm": round(neu_kalt + (r["nk_vorauszahlung"] or 0)
                              + (r["hk_vorauszahlung"] or 0), 2),
            })
    return kommend


def _offen_je_monat(soll: list[float], ist: list[float]) -> list[float]:
    """Was je Monat heute noch fehlt. Zahlt jemand mehr als die Miete, tilgt das zuerst die
    aeltesten Rueckstaende; der Rest gilt als Guthaben fuer spaetere Monate."""
    offen, guthaben = [0.0] * len(soll), 0.0
    for i, (s, z) in enumerate(zip(soll, ist)):
        rest = z - s
        if rest < 0:
            nutzbar = min(guthaben, -rest)
            guthaben -= nutzbar
            offen[i] = -rest - nutzbar
            continue
        for k in range(i):
            tilgung = min(offen[k], rest)
            offen[k] -= tilgung
            rest -= tilgung
        guthaben += rest
    return [round(o, 2) if o > 0.01 else 0.0 for o in offen]


def _achse(hoechstwert: float) -> list[float]:
    """Runde Achsenwerte von 0 bis ueber den Hoechstwert (3 bis 5 Schritte)."""
    if hoechstwert <= 0:
        return [0, 1]
    basis = 10 ** (len(str(int(hoechstwert))) - 1)
    schritt = next(basis * f for f in (0.2, 0.25, 0.5, 1, 2, 2.5) if hoechstwert <= basis * f * 5)
    n = int(-(-hoechstwert // schritt))
    return [schritt * i for i in range(n + 1)]


def _monat_noch_offen(c, heute: date) -> tuple[bool, bool]:
    """(laufender Monat zaehlt noch nicht als Rueckstand, Kontoauszug fehlt).
    Ohne eine einzige Mietzahlung im laufenden Monat fehlt fast immer nur der Kontoauszug:
    dann niemanden als saeumig zeigen, sondern ans Einlesen erinnern."""
    frist = heute.day <= MIETE_FAELLIG_TAG
    auszug_fehlt = not frist and not c.execute(
        "SELECT 1 FROM zahlung WHERE mieter_id IS NOT NULL AND zugeordnet_monat = ? "
        "AND COALESCE(ist_kaution,0) = 0 AND COALESCE(ist_nk_abrechnung,0) = 0 LIMIT 1",
        (f"{heute:%Y-%m}",)).fetchone()
    return frist or auszug_fehlt, auszug_fehlt


def _dashboard_mieten(c, heute: date) -> dict:
    """Mieteingang der letzten 12 Monate: je Monat, je Mieter und je Liegenschaft."""
    y, m = heute.year, heute.month - 11
    if m <= 0:
        y, m = y - 1, m + 12
    monate = list(month_iter(date(y, m, 1), date(heute.year, heute.month, 1)))
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    # Ausgezogene zaehlen im Diagramm mit, solange sie im Zeitraum gewohnt haben
    mieter = c.execute(
        "SELECT m.*, we.bezeichnung AS we_bezeichnung FROM mieter m "
        "LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id "
        f"WHERE (m.aktiv = 1 OR m.mietende >= ?){lg_sql}", [monate[0] + "-01"] + lg_p).fetchall()
    konds: dict[int, list] = {}
    for k in c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"):
        konds.setdefault(k["mieter_id"], []).append(k)
    gezahlt: dict[tuple, float] = {}
    for z in c.execute("SELECT mieter_id, zugeordnet_monat AS ym, SUM(betrag) AS summe FROM zahlung "
                       "WHERE mieter_id IS NOT NULL AND zugeordnet_monat >= ? "
                       "AND COALESCE(ist_kaution,0) = 0 AND COALESCE(ist_nk_abrechnung,0) = 0 "
                       "GROUP BY mieter_id, zugeordnet_monat", (monate[0],)):
        gezahlt[(z["mieter_id"], z["ym"])] = z["summe"] or 0

    # Kaution und Nebenkosten-Nachzahlungen stehen getrennt von der Miete (Monat = Geldeingang)
    kaution_da: dict[int, float] = {}
    extras: dict[tuple, dict] = {}
    for z in c.execute("SELECT mieter_id, betrag, buchungsdatum, ist_kaution FROM zahlung WHERE mieter_id IS NOT NULL "
                       "AND (COALESCE(ist_kaution,0) = 1 OR COALESCE(ist_nk_abrechnung,0) = 1)"):
        art = "Kaution" if z["ist_kaution"] else "NK"
        if z["ist_kaution"]:
            kaution_da[z["mieter_id"]] = kaution_da.get(z["mieter_id"], 0.0) + (z["betrag"] or 0)
        e = extras.setdefault((z["mieter_id"], (z["buchungsdatum"] or "")[:7]), {})
        e[art] = round(e.get(art, 0.0) + (z["betrag"] or 0), 2)
    # Nebenkostenabrechnungen: alle offenen, sonst die letzte erledigte (Saldo < 0 = Nachzahlung)
    abrechnungen: dict[int, list] = {}
    for a in c.execute("SELECT a.mieter_id, a.saldo, a.bezahlt, a.bezahlt_am, j.jahr, j.id AS nk_id FROM nk_abrechnung a "
                       "JOIN nk_jahr j ON j.id = a.nk_jahr_id WHERE ABS(a.saldo) > 0.01 ORDER BY j.jahr DESC, j.id DESC"):
        abrechnungen.setdefault(a["mieter_id"], []).append(dict(a))

    frist_laeuft, auszug_fehlt = _monat_noch_offen(c, heute)
    zeilen = []
    for t in mieter:
        soll = []
        for ym in monate:
            k = kondition_fuer_monat(konds.get(t["id"], []), ym)
            soll.append((k["kaltmiete"] or 0) + (k["nk_vorauszahlung"] or 0) + (k["hk_vorauszahlung"] or 0)
                        if k and mieter_aktiv_im_monat(t, ym) else 0.0)
        offen = _offen_je_monat(soll, [0.0 if miete_unbekannt(t, konds.get(t["id"], []), ym)
                                       else gezahlt.get((t["id"], ym), 0.0) for ym in monate])
        if not any(soll):
            continue
        zellen = []
        for i, ym in enumerate(monate):
            if not soll[i]:
                status = "leer"
            elif not offen[i]:
                status = "ok"
            elif frist_laeuft and i == len(monate) - 1:
                status = "wartet"
            else:
                status = "offen" if offen[i] >= soll[i] - 0.01 else "teil"
            zellen.append({"ym": ym, "soll": soll[i], "offen": offen[i], "status": status,
                           "extras": extras.get((t["id"], ym), {})})
        kond = kondition_fuer_monat(konds.get(t["id"], []), monate[-1]) if soll[-1] else None
        k_da = (t["kaution_ist_manuell"] or 0) + kaution_da.get(t["id"], 0.0)
        abr = abrechnungen.get(t["id"], [])
        laufend = bool(t["aktiv"]) and mieter_aktiv_im_monat(t, monate[-1])
        zeilen.append({
            "id": t["id"], "name": t["name"], "wohnung": t["we_bezeichnung"] or t["objekt"] or "",
            "haus": t["liegenschaft"] or "", "aktiv": bool(t["aktiv"]), "laufend": laufend,
            "miete": soll[-1], "zellen": zellen,
            "netto": (kond["kaltmiete"] or 0) if kond else 0.0, "nk": (kond["nk_vorauszahlung"] or 0) if kond else 0.0,
            "hk": (kond["hk_vorauszahlung"] or 0) if kond else 0.0,
            "kaution_soll": t["kaution_soll"] or 0, "kaution_da": round(k_da, 2),
            "kaution_offen": max(0.0, round((t["kaution_soll"] or 0) - k_da, 2)),
            "abrechnungen": [a for a in abr if not a["bezahlt"]] or abr[:1],
            "rueckstand": round(sum(z["offen"] for z in zellen if z["status"] in ("offen", "teil")), 2),
            "monate_offen": [z["ym"] for z in zellen if z["status"] in ("offen", "teil")]})

    verlauf = []
    for i, ym in enumerate(monate):
        soll = sum(z["zellen"][i]["soll"] for z in zeilen)
        offen = sum(z["zellen"][i]["offen"] for z in zeilen)
        verlauf.append({"ym": ym, "soll": round(soll, 2), "offen": round(offen, 2), "da": round(soll - offen, 2),
                        "wartet": frist_laeuft and i == len(monate) - 1})
    achse = _achse(max(v["soll"] for v in verlauf))
    for v in verlauf:
        v["h_da"], v["h_offen"] = (round(100 * v[k] / achse[-1], 2) for k in ("da", "offen"))

    haeuser: dict[str, dict] = {}
    for z in zeilen:
        if z["laufend"]:
            h = haeuser.setdefault(z["haus"], {"soll": 0.0, "offen": 0.0})
            h["soll"] += z["zellen"][-1]["soll"]
            h["offen"] += z["zellen"][-1]["offen"]
    rueckstaende = sorted((z for z in zeilen if z["aktiv"] and z["rueckstand"]),
                          key=lambda z: -z["rueckstand"])
    # Tabelle: wer Rueckstand hat zuerst, dann nach Nachname
    liste = sorted((z for z in zeilen if z["laufend"]),
                   key=lambda z: (not z["rueckstand"], _mieter_sortkey(z["name"])))
    return {"verlauf": verlauf, "achse": achse, "jetzt": verlauf[-1], "haeuser": haeuser,
            "rueckstaende": rueckstaende, "rueckstand": round(sum(z["rueckstand"] for z in rueckstaende), 2),
            "liste": liste, "frist_laeuft": frist_laeuft, "auszug_fehlt": auszug_fehlt and verlauf[-1]["soll"] > 0}


def _dashboard_vorgaenge(c) -> list:
    """Offene Vorgaenge im Liegenschaftsfilter, dringende und faellige zuerst."""
    sichtbar = _sichtbare_liegenschaft_ids()
    rows = c.execute("""
        SELECT v.id, v.titel, v.dringend, v.faellig_am, v.liegenschaft_id, we.bezeichnung AS wohnung,
               m.name AS mieter_name, we.liegenschaft_id AS we_lg, m.liegenschaft_id AS m_lg,
               COALESCE(l.name, we.liegenschaft, m.liegenschaft) AS haus
        FROM vorgang v LEFT JOIN wohneinheit we ON we.id = v.wohneinheit_id
        LEFT JOIN mieter m ON m.id = v.mieter_id LEFT JOIN liegenschaft l ON l.id = v.liegenschaft_id
        WHERE v.status <> 'erledigt'
        ORDER BY v.dringend DESC, v.faellig_am IS NULL, v.faellig_am, v.id DESC""").fetchall()
    if sichtbar is None:
        return rows
    return [r for r in rows if not ({r["liegenschaft_id"], r["we_lg"], r["m_lg"]} - {None})
            or ({r["liegenschaft_id"], r["we_lg"], r["m_lg"]} & set(sichtbar))]


def _dashboard_termine(c, heute: date, kommend: list) -> list[dict]:
    """Was in den naechsten vier Monaten ansteht: Mietaenderungen, Ein- und Auszuege, NK-Frist."""
    von, bis = heute.isoformat(), (heute + timedelta(days=120)).isoformat()
    termine = []
    for k in kommend:
        if k["ab"] <= bis and abs(k["diff"]) > 0.01:
            termine.append({"datum": k["ab"], "titel": f"Miete {'steigt' if k['diff'] > 0 else 'sinkt'}: {nnvn(k['name'])}",
                            "text": f"Kaltmiete von {eur(k['alt'])} € auf {eur(k['neu'])} €",
                            "url": url_for("mieter_edit", mieter_id=k["mid"])})
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    for spalte, wort in (("mietbeginn", "Einzug"), ("mietende", "Auszug")):
        for r in c.execute(f"""SELECT m.id, m.name, m.{spalte} AS datum, m.liegenschaft, we.bezeichnung AS wohnung
                               FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
                               WHERE m.aktiv = 1 AND m.{spalte} >= ? AND m.{spalte} <= ?{lg_sql}""", [von, bis] + lg_p):
            termine.append({"datum": r["datum"], "titel": f"{wort}: {nnvn(r['name'])}",
                            "text": r["wohnung"] or r["liegenschaft"] or "",
                            "url": url_for("mieter_edit", mieter_id=r["id"])})
    # § 556 Abs. 3 BGB: Abrechnung binnen zwoelf Monaten nach Ende des Zeitraums (hier: Kalenderjahr)
    if heute.month >= 9:
        jahr = heute.year - 1
        lg_sql, lg_p = _lg_bedingung_id("l.id")
        fehlt = [r["name"] for r in c.execute(f"""
            SELECT l.name FROM liegenschaft l WHERE EXISTS (
                SELECT 1 FROM mieter m WHERE m.liegenschaft_id = l.id AND COALESCE(m.nk_pflichtig,1) = 1
                  AND COALESCE(m.typ,'wohnung') = 'wohnung' AND m.mietbeginn <= ? AND (m.mietende IS NULL OR m.mietende >= ?))
              AND NOT EXISTS (SELECT 1 FROM nk_jahr j JOIN nk_abrechnung a ON a.nk_jahr_id = j.id
                              WHERE j.jahr = ? AND j.liegenschaft = l.name){lg_sql}
            ORDER BY l.name""", [f"{jahr}-12-31", f"{jahr}-01-01", jahr] + lg_p)]
        if fehlt:
            termine.append({"datum": f"{heute.year}-12-31", "titel": f"Frist: Nebenkosten {jahr}",
                            "text": "Noch keine Abrechnung für " + (fehlt[0] if len(fehlt) == 1 else f"{len(fehlt)} Liegenschaften"),
                            "url": url_for("nk_liste")})
    for t in termine:
        t["tag"], t["monat"] = t["datum"][8:10], MONATE_LANG[int(t["datum"][5:7]) - 1][:3]
    return sorted(termine, key=lambda t: t["datum"])


@app.route("/dashboard/")
@app.route("/dashboard")
def dashboard():
    """Uebersicht: Kennzahlen, Mieteingang, Aufgaben und Termine. Die Monatsmatrix liegt auf /monatsuebersicht."""
    heute = date.today()
    offene, kommend = _offene_nk_posten(), _kommende_mieten()
    we_sql, we_p = _lg_bedingung_id("liegenschaft_id")
    lg_sql, lg_p = _lg_bedingung_id("id")
    with db.conn() as c:
        leer = not c.execute("SELECT 1 FROM mieter LIMIT 1").fetchone()
        mieten = _dashboard_mieten(c, heute)
        einheiten = _einheiten_mit_belegung(c, we_sql, we_p)
        vorgaenge = _dashboard_vorgaenge(c)
        termine = _dashboard_termine(c, heute, kommend)
        n_unzugeordnet = c.execute("SELECT COUNT(*) FROM zahlung WHERE mieter_id IS NULL").fetchone()[0]
        n_nk_vorschlag = len(_nk_vorschlaege(c))
        haeuser = []
        for l in c.execute(f"SELECT id, name FROM liegenschaft WHERE 1=1{lg_sql} ORDER BY name", lg_p):
            we = [e for e in einheiten if e["liegenschaft_id"] == l["id"]]
            h = mieten["haeuser"].get(l["name"], {"soll": 0.0, "offen": 0.0})
            haeuser.append({"id": l["id"], "name": l["name"], "einheiten": len(we),
                            "vermietet": sum(not e["leer"] for e in we), **h})
    return render_template(
        "dashboard.html", leer=leer, mieten=mieten, offene=offene, termine=termine[:6], vorgaenge=vorgaenge,
        haeuser=haeuser, n_einheiten=len(einheiten), n_leer=sum(e["leer"] for e in einheiten),
        n_unzugeordnet=n_unzugeordnet, n_nk_vorschlag=n_nk_vorschlag, heute=heute.isoformat(),
        datum=f"{WOCHENTAGE[heute.weekday()]}, {heute.day}. {MONATE_LANG[heute.month - 1]} {heute.year}",
        monat=MONATE_LANG[heute.month - 1])


@app.route("/monatsuebersicht")
def monatsuebersicht():
    """Monatsmatrix: Mieter × Monate, mit Status & Saldo."""
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        mieter_all = c.execute(
            "SELECT m.*, we.bezeichnung AS we_bezeichnung, we.qm AS we_qm, we.etage AS we_etage "
            "FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id "
            f"WHERE m.aktiv = 1{lg_sql} ORDER BY m.name",
            lg_p
        ).fetchall()
        konditionen = c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab").fetchall()
        zahlungen = c.execute("SELECT * FROM zahlung WHERE mieter_id IS NOT NULL").fetchall()

    # Filter: nur Mieter mit aktuell laufendem Mietverhaeltnis
    # (mietbeginn <= heute <= mietende). Default an.
    # Auswahl in Session merken → bleibt über Seitenwechsel erhalten.
    if request.args.get("status") is not None:
        session["dash_status"] = request.args.get("status")
    status_filter = session.get("dash_status", "laufend")
    if status_filter == "laufend":
        today_iso = date.today().strftime("%Y-%m-%d")
        mieter = [m for m in mieter_all
                  if (m["mietbeginn"] or "") <= today_iso
                  and (not m["mietende"] or m["mietende"] >= today_iso)]
    else:
        mieter = mieter_all
    n_versteckt = len(mieter_all) - len(mieter)

    # Sortierung nach Wohneinheit: Erdgeschoss → 1. → 2. → 3. → 4. Etage,
    # innerhalb der Etage nach qm, dann Mietbeginn, dann Name.
    def _we_sortkey(m):
        et = (m["we_etage"] if "we_etage" in m.keys() else None)
        if et is None:
            etage_rank = 999
        elif str(et).upper() == "EG":
            etage_rank = 0
        else:
            try:
                etage_rank = int(et)
            except (ValueError, TypeError):
                etage_rank = 998
        qm = (m["we_qm"] if "we_qm" in m.keys() else None) or 0
        return (etage_rank, qm, m["mietbeginn"] or "", (m["name"] or "").lower())
    # Wahl Etage/Nachname in der Session merken, wie der Status-Filter.
    if request.args.get("sort") in ("etage", "name"):
        session["dash_sort"] = request.args["sort"]
    sortierung = session.get("dash_sort", "name")
    mieter = _nach_nachname(mieter) if sortierung == "name" else sorted(mieter, key=_we_sortkey)
    kond_by_mieter: dict[int, list] = {}
    for k in konditionen:
        kond_by_mieter.setdefault(k["mieter_id"], []).append(dict(k))

    today = date.today()
    today_ym = today.strftime("%Y-%m")
    if request.args.get("range") is not None:
        session["dash_range"] = request.args.get("range")
    range_param = session.get("dash_range", "18")
    try:
        anzahl = max(1, min(60, int(range_param)))
    except ValueError:
        anzahl = 12

    end = date(today.year, today.month, 1)
    start_y = end.year
    start_m = end.month - (anzahl - 1)
    while start_m <= 0:
        start_m += 12
        start_y -= 1
    monate = list(month_iter(date(start_y, start_m, 1), end))

    # Anzeige-Nummerierung: kommt ein Name mehrfach vor (Mieter hatte nacheinander
    # mehrere Wohnungen), bekommt jeder Datensatz "(1)/(2)…" nach Mietbeginn.
    # Nur Anzeige — das Namensfeld selbst bleibt unveraendert (wichtig fuer Auto-Match).
    from collections import defaultdict
    _by_name: dict[str, list] = defaultdict(list)
    for m in mieter:
        _by_name[(m["name"] or "").strip()].append(m)
    seq_by_id: dict[int, int] = {}
    for name, gruppe in _by_name.items():
        if len(gruppe) > 1:
            for i, mm in enumerate(sorted(gruppe, key=lambda x: (x["mietbeginn"] or "")), start=1):
                seq_by_id[mm["id"]] = i

    matrix = []
    for m in mieter:
        konds = kond_by_mieter.get(m["id"], [])
        zahl_m_alle = [z for z in zahlungen if z["mieter_id"] == m["id"]]
        zahl_m_miete = [z for z in zahl_m_alle
                        if not (z["ist_kaution"] if "ist_kaution" in z.keys() else 0)
                        and not (z["ist_nk_abrechnung"] if "ist_nk_abrechnung" in z.keys() else 0)]
        kaution = (m["kaution_soll"] if "kaution_soll" in m.keys() else 0) or 0
        kaution_ist_manuell = (m["kaution_ist_manuell"] if "kaution_ist_manuell" in m.keys() else 0) or 0
        kaution_explizit = sum(z["betrag"] for z in zahl_m_alle
                                if (z["ist_kaution"] if "ist_kaution" in z.keys() else 0))
        zeile = {"mieter": dict(m), "zellen": [], "saldo": 0.0,
                 "summe_soll": 0.0, "summe_ist": 0.0,
                 "kaution_soll": kaution, "kaution_status": "n/a",
                 "kaution_explizit": kaution_explizit,
                 "seq": seq_by_id.get(m["id"])}

        kum_soll = 0.0  # kumuliertes Soll seit erstem aktiven Monat
        kum_ist = 0.0   # kumuliertes Ist seit erstem aktiven Monat

        for ym in monate:
            soll = 0.0
            kond = kondition_fuer_monat(konds, ym)
            if kond and mieter_aktiv_im_monat(m, ym):
                soll = (kond["kaltmiete"] or 0) + (kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)
            ist_zahlungen = [z for z in zahl_m_miete if z["zugeordnet_monat"] == ym]
            ist = sum(z["betrag"] for z in ist_zahlungen)

            kum_soll += soll
            if not miete_unbekannt(m, konds, ym):
                kum_ist += ist

            # Status basiert auf kumulativem Saldo: Unterzahlung in Monat A + Ausgleich
            # in Monat B → Monat B wird grün, sobald der kumulative Rückstand aufgeholt ist.
            if soll == 0 and ist == 0:
                status = "n/a"
            elif soll == 0 and ist > 0:
                status = "extra"
            elif ist > soll + 0.01:
                # Monatliche Überzahlung (z.B. Nachzahlung aus Vormonat mit überwiesen)
                status = "ueber"
            elif kum_ist >= kum_soll - 0.01:
                status = "ok"
            elif ist == 0:
                status = "offen"
            else:
                status = "teil"

            letztes_datum = max((z["buchungsdatum"] for z in ist_zahlungen if z["buchungsdatum"]), default=None)
            zeile["zellen"].append({
                "ym": ym, "soll": soll, "ist": ist, "status": status,
                "datum": letztes_datum, "anzahl": len(ist_zahlungen),
                "ist_aktuell": ym == today_ym,
            })
            zeile["summe_soll"] += soll
            zeile["summe_ist"] += ist

        # Kaution: manuell erfasst + explizit markierte Zahlungen — unabhängig vom Mietsaldo
        kaution_ist = kaution_ist_manuell + kaution_explizit
        if kaution > 0:
            zeile["kaution_bezahlt"] = min(kaution_ist, kaution)
            zeile["kaution_offen"] = max(0.0, kaution - kaution_ist)
            if kaution_ist >= kaution - 0.01:
                zeile["kaution_status"] = "ok"
            elif kaution_ist > 0:
                zeile["kaution_status"] = "teil"
            else:
                zeile["kaution_status"] = "offen"
        else:
            zeile["kaution_bezahlt"] = kaution_explizit
            zeile["kaution_offen"] = 0
        # Saldo = reiner Mietsaldo, Kaution bleibt außen vor
        zeile["saldo"] = kum_ist - kum_soll
        matrix.append(zeile)

    with db.conn() as c:
        n_unzugeordnet = c.execute("SELECT COUNT(*) AS n FROM zahlung WHERE mieter_id IS NULL").fetchone()["n"]
        mieten = _dashboard_mieten(c, date.today())   # dieselben Zahlen wie auf dem Dashboard

    return render_template("monatsuebersicht.html", mieten=mieten, monat=MONATE_LANG[date.today().month - 1], monate=monate, matrix=matrix,
                           anzahl=anzahl, n_unzugeordnet=n_unzugeordnet,
                           status_filter=status_filter, sortierung=sortierung, n_versteckt=n_versteckt,
                           kommend=_kommende_mieten(), vertragsarten=VERTRAGSARTEN)


@app.route("/nk/abrechnung/<int:abr_id>/erledigt", methods=["POST"])
def nk_abrechnung_erledigt(abr_id):
    """Hakt eine NK-Position (Nachzahlung erhalten / Guthaben ausgezahlt) ab."""
    with db.conn() as c:
        c.execute("UPDATE nk_abrechnung SET bezahlt=1, bezahlt_am=? WHERE id=?",
                  (date.today().isoformat(), abr_id))
    flash("Als erledigt markiert.", "ok")
    return redirect(request.referrer or url_for("dashboard"))


# ---------- Statistik ----------

@app.route("/statistik")
def statistik():
    """Mieteinnahmen-Prognose: Jahresmatrix nach Liegenschaft.
    Spalten = 12 Monate, Werte = Kaltmiete + NK-Vorauszahlung der aktiven Mieter.
    Zukuenftige Monate werden als Prognose mit hellem Font dargestellt."""
    try:
        jahr = int(request.args.get("jahr", date.today().year))
    except (TypeError, ValueError):
        jahr = date.today().year

    today_ym = date.today().strftime("%Y-%m")
    monate = [f"{jahr}-{mm:02d}" for mm in range(1, 13)]

    # Nur Mieter zeigen, deren Mietverhaeltnis das angezeigte Jahr beruehrt
    # (ausgezogene / noch nicht eingezogene fuer dieses Jahr ausblenden).
    jahr_start, jahr_ende = f"{jahr}-01-01", f"{jahr}-12-31"
    zeitraum = ("AND (m.mietbeginn IS NULL OR m.mietbeginn <= ?) "
                "AND (m.mietende IS NULL OR m.mietende >= ?)")
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        mieter_rows = c.execute(
            "SELECT m.*, we.bezeichnung AS we_bezeichnung, we.qm AS we_qm, we.etage AS we_etage "
            "FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id "
            f"WHERE m.aktiv = 1{lg_sql} {zeitraum} ORDER BY m.liegenschaft, nachname(m.name)",
            lg_p + [jahr_ende, jahr_start]
        ).fetchall()
        konditionen = c.execute(
            "SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"
        ).fetchall()

    kond_by_mieter: dict[int, list] = {}
    for k in konditionen:
        kond_by_mieter.setdefault(k["mieter_id"], []).append(dict(k))

    gruppen: dict[str, dict] = {}
    for m in mieter_rows:
        lname = (m["liegenschaft"] or "(ohne Liegenschaft)").strip() or "(ohne Liegenschaft)"
        if lname not in gruppen:
            gruppen[lname] = {
                "name": lname,
                "mieter": [],
                "summen": {ym: {"kalt": 0.0, "nk": 0.0} for ym in monate},
                "jahres_kalt": 0.0,
                "jahres_nk": 0.0,
            }
        konds = kond_by_mieter.get(m["id"], [])
        if m["we_bezeichnung"]:
            we_label = m["we_bezeichnung"]
            if m["we_qm"]:
                we_label += f" · {m['we_qm']:.0f} qm"
        else:
            we_label = m["objekt"] or ""
        zeile = {
            "name": m["name"],
            "objekt": we_label,
            "monate": {},
            "summe_kalt": 0.0,
            "summe_nk": 0.0,
        }
        for ym in monate:
            kalt = 0.0
            nk = 0.0
            if mieter_aktiv_im_monat(m, ym):
                kond = kondition_fuer_monat(konds, ym)
                if kond:
                    kalt = kond["kaltmiete"] or 0
                    nk = (kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)
            zeile["monate"][ym] = {"kalt": kalt, "nk": nk}
            zeile["summe_kalt"] += kalt
            zeile["summe_nk"] += nk
            gruppen[lname]["summen"][ym]["kalt"] += kalt
            gruppen[lname]["summen"][ym]["nk"] += nk
            gruppen[lname]["jahres_kalt"] += kalt
            gruppen[lname]["jahres_nk"] += nk
        gruppen[lname]["mieter"].append(zeile)

    gruppen_sorted = sorted(gruppen.values(), key=lambda g: g["name"])
    jahre_range = list(range(date.today().year - 2, date.today().year + 3))

    return render_template(
        "statistik.html",
        jahr=jahr,
        monate=monate,
        today_ym=today_ym,
        gruppen=gruppen_sorted,
        jahre_range=jahre_range,
    )


@app.route("/statistik/export")
def statistik_export():
    """CSV-Export der Mieteinnahmen-Matrix (Semikolon, DE-Format, UTF-8 BOM)."""
    import csv as _csv
    try:
        jahr = int(request.args.get("jahr", date.today().year))
    except (TypeError, ValueError):
        jahr = date.today().year
    monate = [f"{jahr}-{mm:02d}" for mm in range(1, 13)]
    jahr_start, jahr_ende = f"{jahr}-01-01", f"{jahr}-12-31"
    zeitraum = ("AND (m.mietbeginn IS NULL OR m.mietbeginn <= ?) "
                "AND (m.mietende IS NULL OR m.mietende >= ?)")
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        mieter_rows = c.execute(
            "SELECT m.*, we.bezeichnung AS we_bezeichnung, we.qm AS we_qm "
            "FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id "
            f"WHERE m.aktiv = 1{lg_sql} {zeitraum} ORDER BY m.liegenschaft, nachname(m.name)",
            lg_p + [jahr_ende, jahr_start]
        ).fetchall()
        konditionen = c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab").fetchall()
    kond_by_mieter: dict[int, list] = {}
    for k in konditionen:
        kond_by_mieter.setdefault(k["mieter_id"], []).append(dict(k))

    def de(n):
        return f"{n:.2f}".replace(".", ",")

    buf = io.StringIO()
    w = _csv.writer(buf, delimiter=";")
    kopf = ["Liegenschaft", "Mieter", "Wohneinheit"]
    for ym in monate:
        kopf += [f"{ym[5:7]}/{ym[2:4]} Kalt", f"{ym[5:7]}/{ym[2:4]} NK"]
    kopf += ["Summe Kalt", "Summe NK"]
    w.writerow(kopf)

    for m in mieter_rows:
        we = m["we_bezeichnung"] or (m["objekt"] or "")
        if m["we_bezeichnung"] and m["we_qm"]:
            we += f" ({m['we_qm']:.0f} qm)"
        konds = kond_by_mieter.get(m["id"], [])
        zeile = [m["liegenschaft"] or "", m["name"], we]
        s_kalt = s_nk = 0.0
        for ym in monate:
            kalt = nk = 0.0
            if mieter_aktiv_im_monat(m, ym):
                kond = kondition_fuer_monat(konds, ym)
                if kond:
                    kalt = kond["kaltmiete"] or 0
                    nk = (kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)
            zeile += [de(kalt), de(nk)]
            s_kalt += kalt
            s_nk += nk
        zeile += [de(s_kalt), de(s_nk)]
        w.writerow(zeile)

    daten = "﻿" + buf.getvalue()  # BOM für Excel
    return Response(
        daten, mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="mieteinnahmen_{jahr}.csv"'},
    )


# ---------- Wohneinheiten ----------

@app.route("/wohneinheiten", methods=["GET", "POST"])
def wohneinheiten():
    with db.conn() as c:
        if request.method == "POST":
            action = request.form.get("action", "")
            if action == "neu":
                c.execute("""
                    INSERT INTO wohneinheit (liegenschaft, bezeichnung, etage, qm, notiz,
                                             zimmer, einheit_typ, ausstattung)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    request.form.get("liegenschaft", "").strip(),
                    request.form.get("bezeichnung", "").strip(),
                    clean_str(request.form.get("etage")),
                    _zahl_oder_0(request.form.get("qm")),
                    clean_str(request.form.get("notiz")),
                    _zahl_oder_none(request.form.get("zimmer")),
                    _einheit_typ(request.form.get("einheit_typ")),
                    clean_str(request.form.get("ausstattung")),
                ))
                flash("Wohneinheit angelegt.", "ok")
            elif action == "save":
                we_id = int(request.form["we_id"])
                c.execute("""
                    UPDATE wohneinheit SET bezeichnung=?, etage=?, qm=?, notiz=?,
                                           zimmer=?, einheit_typ=?
                    WHERE id=?
                """, (
                    request.form.get("bezeichnung", "").strip(),
                    clean_str(request.form.get("etage")),
                    _zahl_oder_0(request.form.get("qm")),
                    clean_str(request.form.get("notiz")),
                    _zahl_oder_none(request.form.get("zimmer")),
                    _einheit_typ(request.form.get("einheit_typ")),
                    we_id,
                ))
                flash("Wohneinheit gespeichert.", "ok")
            elif action == "loeschen":
                we_id = int(request.form["we_id"])
                n = c.execute("SELECT COUNT(*) AS n FROM mieter WHERE wohneinheit_id=?", (we_id,)).fetchone()["n"]
                if n:
                    flash(f"Wohneinheit hat noch {n} verknüpfte(n) Mieter — erst dort die Zuordnung entfernen.", "err")
                else:
                    c.execute("DELETE FROM wohneinheit WHERE id=?", (we_id,))
                    flash("Wohneinheit gelöscht.", "ok")
            return redirect(url_for("wohneinheiten"))

        liegenschaften_namen = _liegenschaften_im_kontext()
        we_sql, we_p = _lg_bedingung_id("liegenschaft_id")
        einheiten = c.execute(
            f"SELECT * FROM wohneinheit WHERE 1=1{we_sql} ORDER BY liegenschaft, "
            "CASE etage WHEN 'EG' THEN 0 ELSE CAST(etage AS INTEGER) END, qm",
            we_p
        ).fetchall()
        mieter_je_einheit: dict[int, list] = {}
        for m in c.execute("""
            SELECT id, name, mietbeginn, mietende, aktiv, wohneinheit_id
            FROM mieter WHERE wohneinheit_id IS NOT NULL
            ORDER BY mietbeginn IS NULL, mietbeginn DESC
        """).fetchall():
            mieter_je_einheit.setdefault(m["wohneinheit_id"], []).append(dict(m))

        gruppen: dict[str, list] = {}
        today_iso = date.today().isoformat()
        for we in einheiten:
            we_d = dict(we)
            historie = mieter_je_einheit.get(we["id"], [])
            we_d["aktueller_mieter"] = next(
                (h for h in historie
                 if (not h["mietende"] or h["mietende"] >= today_iso)
                 and (h["mietbeginn"] or "") <= today_iso), None
            )
            we_d["historie"] = historie
            gruppen.setdefault(we["liegenschaft"], []).append(we_d)

    return render_template("wohneinheiten.html", gruppen=gruppen,
                           liegenschaften=liegenschaften_namen,
                           einheit_typen=EINHEIT_TYPEN)


# ---------- Leerstand ----------

@app.route("/leerstand")
def leerstand():
    """Wohneinheiten mit/ohne laufendes Mietverhaeltnis, gruppiert nach Liegenschaft.

    Leerstand = keine Mieterzeile, deren Zeitraum heute einschliesst. Bei einer
    leeren Einheit interessiert zusaetzlich, seit wann sie leer steht (juengstes
    mietende) und was sie zuletzt gebracht hat."""
    heute = date.today().isoformat()
    we_sql, we_p = _lg_bedingung_id("liegenschaft_id")
    with db.conn() as c:
        gruppen: dict[str, list] = {}
        n_leer = n_gesamt = 0
        qm_leer = miete_entgangen = 0.0
        for d in _einheiten_mit_belegung(c, we_sql, we_p):
            historie = d["historie"]
            aktuell = d["aktueller_mieter"]
            n_gesamt += 1
            if aktuell is None:
                n_leer += 1
                qm_leer += d.get("qm") or 0
                # Vormieter = zuletzt ausgezogen; dessen letzte Kondition zeigt,
                # was die Einheit zuletzt eingebracht hat.
                vor = max((h for h in historie if h["mietende"]),
                          key=lambda h: h["mietende"], default=None)
                d["vormieter"] = vor
                d["leer_seit"] = vor["mietende"] if vor else None
                if vor:
                    k = _aktuelle_kondition(c, vor["id"], vor["mietende"])
                    letzte = (k["kaltmiete"] or 0) if k else 0
                    d["letzte_kaltmiete"] = letzte
                    miete_entgangen += letzte
            else:
                k = _aktuelle_kondition(c, aktuell["id"], heute)
                d["kaltmiete"] = (k["kaltmiete"] or 0) if k else 0
            gruppen.setdefault(d["liegenschaft"], []).append(d)

    summe = {
        "n_leer": n_leer, "n_gesamt": n_gesamt,
        "n_vermietet": n_gesamt - n_leer,
        "qm_leer": round(qm_leer, 2),
        "entgangen": round(miete_entgangen, 2),
        "quote": round(100.0 * (n_gesamt - n_leer) / n_gesamt, 1) if n_gesamt else 0.0,
    }
    return render_template("leerstand.html", gruppen=gruppen, summe=summe, heute=heute)


# ---------- Vorgaenge ----------
#
# Vorgaenge halten fest, was an einem Objekt ansteht (Reparatur, Wartung,
# Mieterwechsel). Bezug: Liegenschaft, Wohneinheit und/oder Mieter.

VORGANG_KATEGORIEN = ["Reparatur", "Wartung", "Verwaltung", "Mieterwechsel",
                      "Versicherung", "Sonstiges"]
VORGANG_STATUS = {"offen": "offen", "laeuft": "in Arbeit", "erledigt": "erledigt"}
_DATUM_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _datum_oder_none(value: str | None) -> str | None:
    """ISO-Datum aus einem Formularfeld, sonst None (kein Freitext in Datumsspalten)."""
    v = (value or "").strip()
    if not _DATUM_RE.fullmatch(v):
        return None
    try:
        date.fromisoformat(v)
    except ValueError:
        return None
    return v


def _ziel_felder(c, form) -> dict:
    """Liest die drei moeglichen Bezugspunkte (Liegenschaft/Einheit/Mieter).
    Nicht existierende IDs werden verworfen (sonst Fremdschluesselfehler)."""
    out = {}
    for feld, tab in (("liegenschaft_id", "liegenschaft"), ("wohneinheit_id", "wohneinheit"),
                      ("mieter_id", "mieter")):
        v = (form.get(feld) or "").strip()
        ok = v.isdigit() and c.execute(f"SELECT 1 FROM {tab} WHERE id=?", (int(v),)).fetchone()
        out[feld] = int(v) if ok else None
    return out


def _zurueck(rueckfall: str) -> str:
    """Ruecksprung auf die aufrufende Seite, aber nur innerhalb der App."""
    ref = request.referrer or ""
    if ref.startswith(request.host_url):
        ref = "/" + ref[len(request.host_url):]
    return _sicheres_ziel(ref, rueckfall)


def _vorgaenge_fuer(c, we_id=None, lg_id=None, mieter_id=None, nur_offen=True):
    """Vorgaenge zu einem Bezugspunkt. Ein Vorgang an der Einheit gehoert auch
    zur Liegenschaft, darum zieht die Liegenschaftssicht ihre Einheiten mit."""
    bed, par = [], []
    if we_id:
        bed.append("v.wohneinheit_id = ?"); par.append(we_id)
    if lg_id:
        bed.append("(v.liegenschaft_id = ? OR v.wohneinheit_id IN "
                   "(SELECT id FROM wohneinheit WHERE liegenschaft_id = ?))")
        par += [lg_id, lg_id]
    if mieter_id:
        bed.append("v.mieter_id = ?"); par.append(mieter_id)
    if not bed:
        return []
    wo = " AND (" + " OR ".join(bed) + ")"
    if nur_offen:
        wo += " AND v.status <> 'erledigt'"
    return c.execute(f"""
        SELECT v.*, we.bezeichnung AS we_bezeichnung, m.name AS mieter_name
        FROM vorgang v
        LEFT JOIN wohneinheit we ON we.id = v.wohneinheit_id
        LEFT JOIN mieter m ON m.id = v.mieter_id
        WHERE 1=1{wo}
        ORDER BY v.status <> 'erledigt' DESC, v.faellig_am IS NULL, v.faellig_am, v.id DESC
    """, par).fetchall()


@app.route("/vorgaenge")
def vorgang_liste():
    zeige = request.args.get("status", "offen")   # offen | alle | erledigt
    if zeige not in ("offen", "alle", "erledigt"):
        zeige = "offen"
    with db.conn() as c:
        rows = c.execute("""
            SELECT v.*, we.bezeichnung AS we_bezeichnung, m.name AS mieter_name,
                   COALESCE(l.name, l2.name, l3.name) AS lg_name,
                   we.liegenschaft_id AS we_lg_id, m.liegenschaft_id AS m_lg_id
            FROM vorgang v
            LEFT JOIN wohneinheit we ON we.id = v.wohneinheit_id
            LEFT JOIN mieter m ON m.id = v.mieter_id
            LEFT JOIN liegenschaft l ON l.id = v.liegenschaft_id
            LEFT JOIN liegenschaft l2 ON l2.id = we.liegenschaft_id
            LEFT JOIN liegenschaft l3 ON l3.id = m.liegenschaft_id
            ORDER BY v.status <> 'erledigt' DESC,
                     v.dringend DESC, v.faellig_am IS NULL, v.faellig_am, v.id DESC
        """).fetchall()
        # Liegenschaftsfilter: ein Vorgang zaehlt zu jeder Liegenschaft, die ueber
        # seinen Bezug erreichbar ist (direkt, ueber die Einheit oder den Mieter).
        # Vorgaenge ganz ohne Bezug bleiben immer sichtbar, sonst waeren sie bei
        # eingestellter Liegenschaft unauffindbar.
        sichtbar = _sichtbare_liegenschaft_ids()
        if sichtbar is not None:
            def _passt(r):
                ids = {r["liegenschaft_id"], r["we_lg_id"], r["m_lg_id"]} - {None}
                return not ids or bool(ids & set(sichtbar))
            rows = [r for r in rows if _passt(r)]

        # Kennzahlen aus derselben (gefilterten) Menge, sonst widersprechen sich
        # Zaehler und Liste, sobald eine Liegenschaft eingestellt ist.
        heute_iso = date.today().isoformat()
        offene = [r for r in rows if r["status"] != "erledigt"]
        n_offen = len(offene)
        n_faellig = len([r for r in offene
                         if r["faellig_am"] and r["faellig_am"] < heute_iso])
        if zeige == "offen":
            rows = offene
        elif zeige == "erledigt":
            rows = [r for r in rows if r["status"] == "erledigt"]
        liegenschaften = c.execute("SELECT id, name FROM liegenschaft ORDER BY name").fetchall()
        einheiten = c.execute(
            "SELECT id, bezeichnung, liegenschaft FROM wohneinheit ORDER BY liegenschaft, bezeichnung"
        ).fetchall()
        mieter = c.execute(
            "SELECT id, name, typ FROM mieter WHERE aktiv=1").fetchall()
        mieter = _nach_nachname(mieter)
    return render_template("vorgaenge.html", vorgaenge=rows, zeige=zeige,
                           liegenschaften=liegenschaften, einheiten=einheiten,
                           mieter=mieter, n_offen=n_offen, n_faellig=n_faellig,
                           kategorien=VORGANG_KATEGORIEN, status_labels=VORGANG_STATUS,
                           heute=heute_iso)


def _vorgang_oder_404(c, v_id: int):
    v = c.execute("SELECT * FROM vorgang WHERE id=?", (v_id,)).fetchone()
    if not v:
        abort(404)
    return v


@app.route("/vorgang/neu", methods=["POST"])
def vorgang_neu():
    f = request.form
    titel = (f.get("titel") or "").strip()[:200]
    if not titel:
        flash("Ein Vorgang braucht einen Titel.", "err")
        return redirect(_zurueck(url_for("vorgang_liste")))
    with db.conn() as c:
        ziel = _ziel_felder(c, f)
        c.execute("""
            INSERT INTO vorgang (titel, beschreibung, kategorie, dringend, faellig_am,
                                 liegenschaft_id, wohneinheit_id, mieter_id)
            VALUES (?,?,?,?,?,?,?,?)
        """, (titel, clean_str(f.get("beschreibung")), clean_str(f.get("kategorie")),
              1 if f.get("dringend") else 0, _datum_oder_none(f.get("faellig_am")),
              ziel["liegenschaft_id"], ziel["wohneinheit_id"], ziel["mieter_id"]))
    flash("Vorgang angelegt.", "ok")
    return redirect(_zurueck(url_for("vorgang_liste")))


@app.route("/vorgang/<int:v_id>/status", methods=["POST"])
def vorgang_status(v_id):
    neu = (request.form.get("status") or "offen").strip()
    if neu not in VORGANG_STATUS:
        abort(400)
    with db.conn() as c:
        _vorgang_oder_404(c, v_id)
        c.execute("UPDATE vorgang SET status=?, erledigt_am=? WHERE id=?",
                  (neu, date.today().isoformat() if neu == "erledigt" else None, v_id))
    return redirect(_zurueck(url_for("vorgang_liste")))


@app.route("/vorgang/<int:v_id>/bearbeiten", methods=["POST"])
def vorgang_bearbeiten(v_id):
    f = request.form
    with db.conn() as c:
        v = _vorgang_oder_404(c, v_id)
        c.execute("""
            UPDATE vorgang SET titel=?, beschreibung=?, kategorie=?, dringend=?, faellig_am=?
            WHERE id=?
        """, ((f.get("titel") or "").strip()[:200] or v["titel"], clean_str(f.get("beschreibung")),
              clean_str(f.get("kategorie")), 1 if f.get("dringend") else 0,
              _datum_oder_none(f.get("faellig_am")), v_id))
    flash("Vorgang gespeichert.", "ok")
    return redirect(_zurueck(url_for("vorgang_liste")))


@app.route("/vorgang/<int:v_id>/loeschen", methods=["POST"])
def vorgang_loeschen(v_id):
    with db.conn() as c:
        _vorgang_oder_404(c, v_id)
        c.execute("DELETE FROM vorgang WHERE id=?", (v_id,))
    flash("Vorgang gelöscht.", "ok")
    return redirect(_zurueck(url_for("vorgang_liste")))


# ---------- Dokumente ----------
#
# Ablage fuer Mietvertrag, Uebergabeprotokoll, Kuendigung, Policen. Laeuft auch
# in der oeffentlichen Demo, darum enger als privat: wenige Endungen mit
# Inhaltspruefung, 10 MB je Datei, Deckel je Demo-Konto, Dateiname auf dem
# Server immer selbst vergeben (Original nur in der DB), Auslieferung nur als
# Download. Die Ablage liegt unter data/ (per .htaccess gesperrt).

DOKUMENTE_DIR = DATA_DIR / "dokumente" / "lokal"   # je Anfrage in _beleg_archiv_setzen
DOK_MAX_BYTES = 10 * 1024 * 1024
DEMO_DOK_MAX_ANZAHL = 25                   # je Demo-Konto (nicht Desktop)
DEMO_DOK_MAX_SUMME = 60 * 1024 * 1024
DOK_TYPEN = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".heic": "image/heic",
    ".txt": "text/plain; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
DOK_KATEGORIEN = ["Mietvertrag", "Übergabeprotokoll", "Kündigung", "Versicherung",
                  "Korrespondenz", "Rechnung", "Sonstiges"]


def _dok_inhalt_passt(endung: str, kopf: bytes) -> bool:
    """Grobe Inhaltspruefung: Dateianfang muss zur Endung passen."""
    if endung == ".pdf":
        return kopf.startswith(b"%PDF-")
    if endung in (".jpg", ".jpeg"):
        return kopf.startswith(b"\xff\xd8\xff")
    if endung == ".png":
        return kopf.startswith(b"\x89PNG\r\n\x1a\n")
    if endung == ".heic":
        return kopf[4:8] == b"ftyp"
    if endung in (".docx", ".xlsx"):
        return kopf.startswith(b"PK\x03\x04")
    if endung == ".txt":
        return b"\x00" not in kopf
    return False


def _dok_slug(text: str) -> str:
    """Dateinamen-tauglicher Name: Umlaute weg, nur Wort-Zeichen und Bindestrich."""
    t = (text or "dokument").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return (t or "dokument")[:60]


def _dokumente_fuer(c, we_id=None, lg_id=None, mieter_id=None):
    bed, par = [], []
    if we_id:
        bed.append("d.wohneinheit_id = ?"); par.append(we_id)
    if lg_id:
        bed.append("d.liegenschaft_id = ?"); par.append(lg_id)
    if mieter_id:
        bed.append("d.mieter_id = ?"); par.append(mieter_id)
    if not bed:
        return []
    return c.execute(f"""
        SELECT d.* FROM dokument d WHERE {" OR ".join(bed)}
        ORDER BY d.dokument_datum IS NULL, d.dokument_datum DESC, d.id DESC
    """, par).fetchall()


@app.route("/dokumente")
def dokument_liste():
    with db.conn() as c:
        rows = c.execute("""
            SELECT d.*, we.bezeichnung AS we_bezeichnung, m.name AS mieter_name,
                   l.name AS lg_name
            FROM dokument d
            LEFT JOIN wohneinheit we ON we.id = d.wohneinheit_id
            LEFT JOIN mieter m ON m.id = d.mieter_id
            LEFT JOIN liegenschaft l ON l.id = d.liegenschaft_id
            ORDER BY d.dokument_datum IS NULL, d.dokument_datum DESC, d.id DESC
        """).fetchall()
        liegenschaften = c.execute("SELECT id, name FROM liegenschaft ORDER BY name").fetchall()
        einheiten = c.execute(
            "SELECT id, bezeichnung, liegenschaft FROM wohneinheit ORDER BY liegenschaft, bezeichnung"
        ).fetchall()
        mieter = c.execute("SELECT id, name, typ FROM mieter WHERE aktiv=1").fetchall()
        mieter = _nach_nachname(mieter)
    return render_template("dokumente.html", dokumente=rows, kategorien=DOK_KATEGORIEN,
                           liegenschaften=liegenschaften, einheiten=einheiten, mieter=mieter,
                           endungen=sorted(DOK_TYPEN), max_mb=DOK_MAX_BYTES // (1024 * 1024))


@app.route("/dokument/neu", methods=["POST"])
def dokument_neu():
    zurueck = _zurueck(url_for("dokument_liste"))
    datei = request.files.get("datei")
    if not datei or not datei.filename:
        flash("Keine Datei ausgewählt.", "err")
        return redirect(zurueck)
    endung = Path(datei.filename).suffix.lower()
    if endung not in DOK_TYPEN:
        flash(f"Dateityp {endung or '?'} ist nicht zugelassen "
              f"(erlaubt: {', '.join(sorted(DOK_TYPEN))}).", "err")
        return redirect(zurueck)

    # Groesse pruefen, bevor etwas auf der Platte landet.
    inhalt = datei.stream.read(DOK_MAX_BYTES + 1)
    if len(inhalt) > DOK_MAX_BYTES:
        flash(f"Datei ist größer als {DOK_MAX_BYTES // (1024 * 1024)} MB.", "err")
        return redirect(zurueck)
    if not inhalt or not _dok_inhalt_passt(endung, inhalt[:16]):
        flash(f"Der Inhalt passt nicht zur Endung {endung}.", "err")
        return redirect(zurueck)

    f = request.form
    with db.conn() as c:
        ziel = _ziel_felder(c, f)
        if not any(ziel.values()):
            flash("Ein Dokument braucht einen Bezug (Liegenschaft, Einheit oder Mieter).", "err")
            return redirect(zurueck)
        if not LOCAL_ONLY:
            n, summe = c.execute("SELECT COUNT(*), COALESCE(SUM(groesse),0) FROM dokument").fetchone()
            if n >= DEMO_DOK_MAX_ANZAHL or summe + len(inhalt) > DEMO_DOK_MAX_SUMME:
                flash("In der Demo ist die Dokumentenablage begrenzt "
                      f"({DEMO_DOK_MAX_ANZAHL} Dateien, {DEMO_DOK_MAX_SUMME // (1024 * 1024)} MB). "
                      "Lösch ein altes Dokument, um ein neues hochzuladen.", "err")
                return redirect(zurueck)

        original = Path(datei.filename).name[:200]
        titel = (f.get("titel") or "").strip()[:200] or Path(original).stem[:200] or "Dokument"
        dok_datum = _datum_oder_none(f.get("dokument_datum"))
        DOKUMENTE_DIR.mkdir(parents=True, exist_ok=True)
        # Eigener, nicht ratbarer Name; der Originalname steht nur in der DB.
        name = f"{date.today().strftime('%Y%m%d')}_{secrets.token_hex(8)}{endung}"
        pfad = DOKUMENTE_DIR / name
        pfad.write_bytes(inhalt)
        try:
            os.chmod(pfad, 0o600)
        except OSError:
            pass
        c.execute("""
            INSERT INTO dokument (titel, datei, dateiname_original, sha256, groesse,
                                  kategorie, dokument_datum, notiz,
                                  liegenschaft_id, wohneinheit_id, mieter_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (titel, name, original, hashlib.sha256(inhalt).hexdigest(), len(inhalt),
              clean_str(f.get("kategorie")), dok_datum, clean_str(f.get("notiz")),
              ziel["liegenschaft_id"], ziel["wohneinheit_id"], ziel["mieter_id"]))
    flash(f"„{titel}“ abgelegt.", "ok")
    return redirect(zurueck)


@app.route("/dokument/<int:d_id>/datei")
def dokument_datei(d_id):
    with db.conn() as c:
        d = c.execute("SELECT * FROM dokument WHERE id=?", (d_id,)).fetchone()
    if not d:
        abort(404)
    endung = Path(d["datei"]).suffix.lower()
    pfad = DOKUMENTE_DIR / Path(d["datei"]).name
    if endung not in DOK_TYPEN or not pfad.is_file():
        abort(404)
    download = f"{_dok_slug(d['titel'])}{endung}"
    resp = send_from_directory(DOKUMENTE_DIR, pfad.name, as_attachment=True,
                               download_name=download, mimetype=DOK_TYPEN[endung])
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/dokument/<int:d_id>/loeschen", methods=["POST"])
def dokument_loeschen(d_id):
    with db.conn() as c:
        d = c.execute("SELECT * FROM dokument WHERE id=?", (d_id,)).fetchone()
        if not d:
            abort(404)
        # Datei zuerst wegraeumen; scheitert das, bleibt der Datensatz stehen,
        # damit keine Karteileiche ohne Datei entsteht.
        (DOKUMENTE_DIR / Path(d["datei"]).name).unlink(missing_ok=True)
        c.execute("DELETE FROM dokument WHERE id=?", (d_id,))
    flash("Dokument gelöscht.", "ok")
    return redirect(_zurueck(url_for("dokument_liste")))


# ---------- Zaehler und Ablesungen ----------
#
# Der Verbrauch wird nie gespeichert, sondern immer aus den Ablesungen gerechnet.
# Fuer einen Zeitraum wird zwischen den umliegenden Ablesungen linear interpoliert,
# aber bewusst NICHT ueber die erste/letzte Ablesung hinaus extrapoliert: lieber
# kein Wert als ein erfundener, der spaeter in einer Abrechnung landet.

ZAEHLER_TYPEN = {
    "strom": ("Strom", "kWh"),
    "gas": ("Gas", "m³"),
    "wasser_kalt": ("Wasser kalt", "m³"),
    "wasser_warm": ("Wasser warm", "m³"),
    "waerme": ("Wärme", "kWh"),
    "sonstige": ("Sonstige", ""),
}
ABLESUNG_QUELLEN = ("manuell", "abrechnung", "schaetzung")


def _zaehler_stand_am(ablesungen: list, tag_iso: str):
    """Zaehlerstand an einem Tag, linear interpoliert. None ausserhalb der Reihe.

    `ablesungen` ist nach Datum aufsteigend sortiert und enthaelt dicts mit
    'datum' und 'stand'."""
    if not ablesungen or not tag_iso:
        return None
    if tag_iso <= ablesungen[0]["datum"]:
        return ablesungen[0]["stand"] if tag_iso == ablesungen[0]["datum"] else None
    if tag_iso >= ablesungen[-1]["datum"]:
        return ablesungen[-1]["stand"] if tag_iso == ablesungen[-1]["datum"] else None
    vor = max((a for a in ablesungen if a["datum"] <= tag_iso), key=lambda a: a["datum"])
    nach = min((a for a in ablesungen if a["datum"] >= tag_iso), key=lambda a: a["datum"])
    if vor["datum"] == nach["datum"]:
        return vor["stand"]
    d0 = date.fromisoformat(vor["datum"])
    d1 = date.fromisoformat(nach["datum"])
    dz = date.fromisoformat(tag_iso)
    spanne = (d1 - d0).days
    if spanne <= 0:
        return vor["stand"]
    anteil = (dz - d0).days / spanne
    return vor["stand"] + (nach["stand"] - vor["stand"]) * anteil


def _zaehler_verbrauch(ablesungen: list, von_iso: str, bis_iso: str):
    """Verbrauch zwischen zwei Tagen, oder None wenn nicht belegbar."""
    a = _zaehler_stand_am(ablesungen, von_iso)
    b = _zaehler_stand_am(ablesungen, bis_iso)
    if a is None or b is None:
        return None
    return round(b - a, 3)


def _ablesungen(c, zaehler_id: int) -> list:
    return [dict(r) for r in c.execute(
        "SELECT * FROM ablesung WHERE zaehler_id=? ORDER BY datum", (zaehler_id,))]


def _zaehler_mit_stand(c, where: str = "", params=()) -> list:
    """Zaehler samt letztem Stand und letztem Verbrauch (zwischen den beiden
    juengsten Ablesungen)."""
    rows = c.execute(f"""
        SELECT z.*, we.bezeichnung AS we_bezeichnung,
               COALESCE(l.name, l2.name) AS lg_name
        FROM zaehler z
        LEFT JOIN wohneinheit we ON we.id = z.wohneinheit_id
        LEFT JOIN liegenschaft l ON l.id = z.liegenschaft_id
        LEFT JOIN liegenschaft l2 ON l2.id = we.liegenschaft_id
        WHERE 1=1{where}
        ORDER BY z.aktiv DESC, z.typ, z.nummer
    """, params).fetchall()
    out = []
    for z in rows:
        d = dict(z)
        abl = _ablesungen(c, z["id"])
        d["n_ablesungen"] = len(abl)
        d["letzter_stand"] = abl[-1]["stand"] if abl else None
        d["letztes_datum"] = abl[-1]["datum"] if abl else None
        if len(abl) >= 2:
            d["letzter_verbrauch"] = round(abl[-1]["stand"] - abl[-2]["stand"], 3)
            d["verbrauch_von"] = abl[-2]["datum"]
            d["verbrauch_bis"] = abl[-1]["datum"]
        else:
            d["letzter_verbrauch"] = None
        out.append(d)
    return out


def _zaehler_oder_404(c, z_id: int):
    z = c.execute("SELECT * FROM zaehler WHERE id=?", (z_id,)).fetchone()
    if not z:
        abort(404)
    return z


@app.route("/zaehler")
def zaehler_liste():
    with db.conn() as c:
        # Zaehler haengen entweder am Objekt oder an einer Einheit — der
        # Liegenschaftsfilter muss beide Wege kennen.
        alle = _zaehler_mit_stand(c)
        sichtbar = _sichtbare_liegenschaft_ids()
        if sichtbar is not None:
            we_lg = {r["id"]: r["liegenschaft_id"] for r in
                     c.execute("SELECT id, liegenschaft_id FROM wohneinheit")}
            alle = [z for z in alle
                    if (z["liegenschaft_id"] in sichtbar)
                    or (we_lg.get(z["wohneinheit_id"]) in sichtbar)]
        liegenschaften = c.execute("SELECT id, name FROM liegenschaft ORDER BY name").fetchall()
        einheiten = c.execute(
            "SELECT id, bezeichnung, liegenschaft FROM wohneinheit ORDER BY liegenschaft, bezeichnung"
        ).fetchall()
    return render_template("zaehler.html", zaehler=alle, typen=ZAEHLER_TYPEN,
                           liegenschaften=liegenschaften, einheiten=einheiten)


@app.route("/zaehler/neu", methods=["POST"])
def zaehler_neu():
    f = request.form
    nummer = (f.get("nummer") or "").strip()[:60]
    if not nummer:
        flash("Ein Zähler braucht eine Nummer.", "err")
        return redirect(_zurueck(url_for("zaehler_liste")))
    typ = f.get("typ") if f.get("typ") in ZAEHLER_TYPEN else "strom"
    einheit = (f.get("einheit") or "").strip()[:12] or ZAEHLER_TYPEN[typ][1]
    with db.conn() as c:
        ziel = _ziel_felder(c, f)
        cur = c.execute("""
            INSERT INTO zaehler (nummer, typ, bezeichnung, einheit, ist_hauptzaehler,
                                 versorger, vertragsnummer, notiz,
                                 liegenschaft_id, wohneinheit_id)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (nummer, typ, clean_str(f.get("bezeichnung")), einheit,
              1 if f.get("ist_hauptzaehler") else 0, clean_str(f.get("versorger")),
              clean_str(f.get("vertragsnummer")), clean_str(f.get("notiz")),
              ziel["liegenschaft_id"], ziel["wohneinheit_id"]))
        z_id = cur.lastrowid
        # Ein Anfangsstand darf gleich mit — sonst liefert der Zaehler erst nach
        # der zweiten Ablesung einen Verbrauch.
        stand = _zahl_oder_none(f.get("stand"))
        datum = _datum_oder_none(f.get("datum"))
        if stand is not None and datum:
            c.execute("INSERT INTO ablesung (zaehler_id, datum, stand) VALUES (?,?,?)",
                      (z_id, datum, stand))
    flash(f"Zähler {nummer} angelegt.", "ok")
    return redirect(_zurueck(url_for("zaehler_liste")))


@app.route("/zaehler/<int:z_id>", methods=["GET", "POST"])
def zaehler_detail(z_id):
    with db.conn() as c:
        alt = _zaehler_oder_404(c, z_id)
        if request.method == "POST":
            f = request.form
            typ = f.get("typ") if f.get("typ") in ZAEHLER_TYPEN else "strom"
            c.execute("""
                UPDATE zaehler SET nummer=?, typ=?, bezeichnung=?, einheit=?,
                       ist_hauptzaehler=?, versorger=?, vertragsnummer=?, notiz=?, aktiv=?
                WHERE id=?
            """, ((f.get("nummer") or "").strip()[:60] or alt["nummer"], typ,
                  clean_str(f.get("bezeichnung")),
                  (f.get("einheit") or "").strip()[:12] or ZAEHLER_TYPEN[typ][1],
                  1 if f.get("ist_hauptzaehler") else 0, clean_str(f.get("versorger")),
                  clean_str(f.get("vertragsnummer")), clean_str(f.get("notiz")),
                  1 if f.get("aktiv") else 0, z_id))
            flash("Zähler gespeichert.", "ok")
            return redirect(url_for("zaehler_detail", z_id=z_id))

        z = c.execute("""
            SELECT z.*, we.bezeichnung AS we_bezeichnung,
                   COALESCE(l.name, l2.name) AS lg_name
            FROM zaehler z
            LEFT JOIN wohneinheit we ON we.id = z.wohneinheit_id
            LEFT JOIN liegenschaft l ON l.id = z.liegenschaft_id
            LEFT JOIN liegenschaft l2 ON l2.id = we.liegenschaft_id
            WHERE z.id=?
        """, (z_id,)).fetchone()
        abl = _ablesungen(c, z_id)

    # Verbrauch je Abschnitt, jeweils gegen die vorige Ablesung.
    zeilen = []
    for i, a in enumerate(abl):
        d = dict(a)
        if i:
            vor = abl[i - 1]
            d["verbrauch"] = round(a["stand"] - vor["stand"], 3)
            d["tage"] = (date.fromisoformat(a["datum"]) - date.fromisoformat(vor["datum"])).days
            d["vortag"] = vor["datum"]
            # Rueckwaerts laufender Zaehler heisst Zaehlertausch oder Tippfehler —
            # anzeigen statt stillschweigend negativ weiterrechnen.
            d["ruecklauf"] = d["verbrauch"] < 0
        zeilen.append(d)
    zeilen.reverse()
    return render_template("zaehler_detail.html", z=z, zeilen=zeilen,
                           typen=ZAEHLER_TYPEN, n=len(abl),
                           heute=date.today().isoformat())


@app.route("/zaehler/<int:z_id>/ablesung", methods=["POST"])
def ablesung_neu(z_id):
    f = request.form
    datum = _datum_oder_none(f.get("datum"))
    stand = _zahl_oder_none(f.get("stand"))
    with db.conn() as c:
        _zaehler_oder_404(c, z_id)
        if not datum or stand is None:
            flash("Ablesung braucht ein Datum und einen Zählerstand als Zahl.", "err")
            return redirect(_zurueck(url_for("zaehler_detail", z_id=z_id)))
        c.execute("""INSERT INTO ablesung (zaehler_id, datum, stand, quelle, notiz)
                     VALUES (?,?,?,?,?)
                     ON CONFLICT(zaehler_id, datum)
                     DO UPDATE SET stand=excluded.stand, quelle=excluded.quelle,
                                   notiz=excluded.notiz""",
                  (z_id, datum, stand,
                   f.get("quelle") if f.get("quelle") in ABLESUNG_QUELLEN else "manuell",
                   clean_str(f.get("notiz"))))
    flash("Ablesung erfasst.", "ok")
    return redirect(_zurueck(url_for("zaehler_detail", z_id=z_id)))


@app.route("/ablesung/<int:a_id>/loeschen", methods=["POST"])
def ablesung_loeschen(a_id):
    with db.conn() as c:
        row = c.execute("SELECT zaehler_id FROM ablesung WHERE id=?", (a_id,)).fetchone()
        if not row:
            abort(404)
        c.execute("DELETE FROM ablesung WHERE id=?", (a_id,))
    flash("Ablesung gelöscht.", "ok")
    return redirect(_zurueck(url_for("zaehler_detail", z_id=row["zaehler_id"])))


@app.route("/zaehler/<int:z_id>/loeschen", methods=["POST"])
def zaehler_loeschen(z_id):
    with db.conn() as c:
        _zaehler_oder_404(c, z_id)
        # Ablesungen ausdruecklich mit loeschen (nicht auf PRAGMA foreign_keys verlassen).
        c.execute("DELETE FROM ablesung WHERE zaehler_id=?", (z_id,))
        c.execute("DELETE FROM zaehler WHERE id=?", (z_id,))
    flash("Zähler samt Ablesungen gelöscht.", "ok")
    return redirect(url_for("zaehler_liste"))


# ---------- Globale Suche ----------

SUCHE_LIMIT = 25


@app.route("/suche")
def suche():
    """Sucht ueber Mieter, Liegenschaften, Wohneinheiten, Vorgaenge, Dokumente,
    Zaehler, Belege und Zahlungen.

    Bewusst ohne Liegenschafts-/Mandantenfilter: eine Suche soll finden, was da
    ist, auch wenn gerade eine einzelne Liegenschaft eingestellt ist."""
    q = (request.args.get("q") or "").strip()[:100]
    if len(q) < 2:
        return render_template("suche.html", q=q, gruppen=[], n_gesamt=0, zu_kurz=bool(q),
                               limit=SUCHE_LIMIT)

    # % und _ sind in LIKE Platzhalter; der Nutzer meint sie woertlich.
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    L = SUCHE_LIMIT
    E = " ESCAPE '\\'"
    gruppen = []

    def _eur(x):
        return f"{x:.2f} €".replace(".", ",")

    with db.conn() as c:
        rows = c.execute(f"""
            SELECT m.*, we.bezeichnung AS we_bezeichnung
            FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
            WHERE m.name LIKE ?{E} OR IFNULL(m.aliasnamen,'') LIKE ?{E}
               OR IFNULL(m.email,'') LIKE ?{E} OR IFNULL(m.telefon,'') LIKE ?{E}
               OR IFNULL(m.objekt,'') LIKE ?{E} OR IFNULL(m.iban,'') LIKE ?{E}
            ORDER BY m.aktiv DESC, nachname(m.name) LIMIT ?
        """, (like,) * 6 + (L,)).fetchall()
        if rows:
            gruppen.append({"key": "mieter", "titel": "Mieter", "icon": "mieter", "treffer": [
                {"titel": nnvn(r["name"]),
                 "sub": " · ".join(x for x in [r["we_bezeichnung"] or r["objekt"], r["liegenschaft"],
                                               None if r["aktiv"] else "inaktiv"] if x),
                 "url": url_for("mieter_edit", mieter_id=r["id"])}
                for r in rows]})

        rows = c.execute(f"""
            SELECT * FROM liegenschaft
            WHERE name LIKE ?{E} OR IFNULL(adresse,'') LIKE ?{E} OR IFNULL(notiz,'') LIKE ?{E}
            ORDER BY name LIMIT ?
        """, (like, like, like, L)).fetchall()
        if rows:
            gruppen.append({"key": "liegenschaft", "titel": "Liegenschaften", "icon": "haus", "treffer": [
                {"titel": r["name"], "sub": r["adresse"] or "",
                 "url": url_for("liegenschaft_edit", lg_id=r["id"])}
                for r in rows]})

        rows = c.execute(f"""
            SELECT we.* FROM wohneinheit we
            WHERE we.bezeichnung LIKE ?{E} OR IFNULL(we.liegenschaft,'') LIKE ?{E}
               OR IFNULL(we.etage,'') LIKE ?{E} OR IFNULL(we.notiz,'') LIKE ?{E}
               OR IFNULL(we.ausstattung,'') LIKE ?{E}
            ORDER BY we.liegenschaft, we.bezeichnung LIMIT ?
        """, (like,) * 5 + (L,)).fetchall()
        if rows:
            gruppen.append({"key": "wohneinheit", "titel": "Wohneinheiten", "icon": "einheiten", "treffer": [
                {"titel": r["bezeichnung"],
                 "sub": " · ".join(x for x in [r["liegenschaft"],
                                               f"{r['qm']:.0f} qm" if r["qm"] else None,
                                               f"Etage {r['etage']}" if r["etage"] else None] if x),
                 "url": url_for("wohneinheit_akte", we_id=r["id"])}
                for r in rows]})

        rows = c.execute(f"""
            SELECT v.*, we.bezeichnung AS we_bezeichnung FROM vorgang v
            LEFT JOIN wohneinheit we ON we.id = v.wohneinheit_id
            WHERE v.titel LIKE ?{E} OR IFNULL(v.beschreibung,'') LIKE ?{E}
               OR IFNULL(v.kategorie,'') LIKE ?{E}
            ORDER BY v.status = 'erledigt', v.id DESC LIMIT ?
        """, (like, like, like, L)).fetchall()
        if rows:
            gruppen.append({"key": "vorgang", "titel": "Vorgänge", "icon": "vorgang", "treffer": [
                {"titel": r["titel"],
                 "sub": " · ".join(x for x in [VORGANG_STATUS.get(r["status"], r["status"]),
                                               r["we_bezeichnung"], r["kategorie"]] if x),
                 "url": (url_for("wohneinheit_akte", we_id=r["wohneinheit_id"])
                         if r["wohneinheit_id"] else
                         url_for("vorgang_liste", status="alle"))}
                for r in rows]})

        rows = c.execute(f"""
            SELECT * FROM dokument
            WHERE titel LIKE ?{E} OR IFNULL(dateiname_original,'') LIKE ?{E}
               OR IFNULL(kategorie,'') LIKE ?{E} OR IFNULL(notiz,'') LIKE ?{E}
            ORDER BY dokument_datum DESC, id DESC LIMIT ?
        """, (like,) * 4 + (L,)).fetchall()
        if rows:
            gruppen.append({"key": "dokument", "titel": "Dokumente", "icon": "dokument", "treffer": [
                {"titel": r["titel"],
                 "sub": " · ".join(x for x in [r["kategorie"],
                                               dedeu(r["dokument_datum"]) if r["dokument_datum"] else None]
                                   if x),
                 "url": url_for("dokument_datei", d_id=r["id"])}
                for r in rows]})

        rows = c.execute(f"""
            SELECT z.*, we.bezeichnung AS we_bezeichnung FROM zaehler z
            LEFT JOIN wohneinheit we ON we.id = z.wohneinheit_id
            WHERE z.nummer LIKE ?{E} OR IFNULL(z.bezeichnung,'') LIKE ?{E}
               OR IFNULL(z.versorger,'') LIKE ?{E} OR IFNULL(z.vertragsnummer,'') LIKE ?{E}
            ORDER BY z.aktiv DESC, z.nummer LIMIT ?
        """, (like,) * 4 + (L,)).fetchall()
        if rows:
            gruppen.append({"key": "zaehler", "titel": "Zähler", "icon": "zaehler", "treffer": [
                {"titel": r["nummer"],
                 "sub": " · ".join(x for x in [ZAEHLER_TYPEN.get(r["typ"], (r["typ"], ""))[0],
                                               r["bezeichnung"], r["we_bezeichnung"]] if x),
                 "url": url_for("zaehler_detail", z_id=r["id"])}
                for r in rows]})

        rows = c.execute(f"""
            SELECT * FROM beleg
            WHERE beleg_nr LIKE ?{E} OR IFNULL(lieferant,'') LIKE ?{E}
               OR IFNULL(rechnungsnummer,'') LIKE ?{E} OR IFNULL(notiz,'') LIKE ?{E}
               OR IFNULL(dateiname_original,'') LIKE ?{E}
            ORDER BY jahr DESC, beleg_nr DESC LIMIT ?
        """, (like,) * 5 + (L,)).fetchall()
        if rows:
            gruppen.append({"key": "beleg", "titel": "Belege", "icon": "belege", "treffer": [
                {"titel": f"{r['beleg_nr']} · {r['lieferant'] or r['dateiname_original'] or ''}".strip(" ·"),
                 "sub": " · ".join(x for x in [dedeu(r["beleg_datum"]) if r["beleg_datum"] else None,
                                               _eur(r["betrag"]) if r["betrag"] else None,
                                               r["kategorie"]] if x),
                 "url": url_for("beleg_detail", beleg_id=r["id"])}
                for r in rows]})

        rows = c.execute(f"""
            SELECT z.*, m.name AS mieter_name FROM zahlung z
            LEFT JOIN mieter m ON m.id = z.mieter_id
            WHERE IFNULL(z.name,'') LIKE ?{E} OR IFNULL(z.zweck,'') LIKE ?{E}
               OR IFNULL(z.iban,'') LIKE ?{E}
            ORDER BY z.buchungsdatum DESC LIMIT ?
        """, (like, like, like, L)).fetchall()
        if rows:
            gruppen.append({"key": "zahlung", "titel": "Zahlungen", "icon": "zahlungen", "treffer": [
                {"titel": f"{r['name'] or '(ohne Absender)'} · {_eur(r['betrag'] or 0)}",
                 "sub": " · ".join(x for x in [dedeu(r["buchungsdatum"]) if r["buchungsdatum"] else None,
                                               (r["zweck"] or "")[:90],
                                               r["mieter_name"]] if x),
                 "url": (url_for("zahlungsverlauf", mieter_id=r["mieter_id"])
                         if r["mieter_id"] else url_for("zahlungen"))}
                for r in rows]})

    n_gesamt = sum(len(g["treffer"]) for g in gruppen)
    return render_template("suche.html", q=q, gruppen=gruppen, n_gesamt=n_gesamt, zu_kurz=False,
                           limit=SUCHE_LIMIT)


# ---------- Einheiten-Akte ----------
#
# Die Akte je Wohneinheit buendelt Stammdaten, Mietverhaeltnis-Historie und
# Zahlungslage an einem Ort, statt ueber Mieterformular und Listen verteilt.

@app.route("/wohneinheit/<int:we_id>", methods=["GET", "POST"])
def wohneinheit_akte(we_id):
    """Akte einer Wohneinheit: Stammdaten, Belegung, Zahlungen, Vorgaenge."""
    with db.conn() as c:
        we = c.execute("SELECT * FROM wohneinheit WHERE id=?", (we_id,)).fetchone()
        if not we:
            abort(404)
        if request.method == "POST":
            f = request.form
            c.execute("""
                UPDATE wohneinheit SET bezeichnung=?, etage=?, qm=?, zimmer=?,
                                       einheit_typ=?, ausstattung=?, notiz=?
                WHERE id=?
            """, (
                (f.get("bezeichnung") or "").strip() or we["bezeichnung"],
                clean_str(f.get("etage")),
                _zahl_oder_0(f.get("qm")),
                _zahl_oder_none(f.get("zimmer")),
                _einheit_typ(f.get("einheit_typ")),
                clean_str(f.get("ausstattung")),
                clean_str(f.get("notiz")),
                we_id,
            ))
            flash("Einheit gespeichert.", "ok")
            return redirect(url_for("wohneinheit_akte", we_id=we_id))

        lg = c.execute("SELECT * FROM liegenschaft WHERE id=? OR name=?",
                       (we["liegenschaft_id"], we["liegenschaft"])).fetchone()

        heute = date.today().isoformat()
        historie = c.execute("""
            SELECT m.*, k.kaltmiete, k.nk_vorauszahlung, k.hk_vorauszahlung, k.gueltig_ab
            FROM mieter m
            LEFT JOIN kondition k ON k.id = (
                SELECT id FROM kondition WHERE mieter_id = m.id
                ORDER BY gueltig_ab DESC LIMIT 1)
            WHERE m.wohneinheit_id = ? AND COALESCE(m.typ,'wohnung') = 'wohnung'
            ORDER BY m.mietbeginn IS NULL, m.mietbeginn DESC
        """, (we_id,)).fetchall()
        aktuell = next((m for m in historie
                        if (not m["mietende"] or m["mietende"] >= heute)
                        and (m["mietbeginn"] or "") <= heute), None)

        # Stellplaetze/Garagen, die an derselben Einheit haengen: gehoeren in die
        # Akte, zaehlen aber nicht als Belegung (siehe _einheiten_mit_belegung).
        nebenmieter = c.execute("""
            SELECT id, name, typ, mietbeginn, mietende FROM mieter
            WHERE wohneinheit_id = ? AND COALESCE(typ,'wohnung') <> 'wohnung'
            ORDER BY mietbeginn DESC
        """, (we_id,)).fetchall()

        # Zahlungslage des aktuellen Mieters: Soll/Ist der letzten 12 Monate.
        zahl, saldo, soll_summe, ist_summe, kond_akt = [], 0.0, 0.0, 0.0, None
        if aktuell:
            kond_akt = _aktuelle_kondition(c, aktuell["id"], heute)
            konds = [dict(k) for k in c.execute(
                "SELECT * FROM kondition WHERE mieter_id=? ORDER BY gueltig_ab", (aktuell["id"],))]
            zahlungen = c.execute(
                "SELECT * FROM zahlung WHERE mieter_id=? ORDER BY buchungsdatum DESC",
                (aktuell["id"],)).fetchall()
            zahl = zahlungen[:8]
            heute_d = date.today()
            start = date(heute_d.year, heute_d.month, 1)
            for _ in range(11):
                start = (start - timedelta(days=1)).replace(day=1)
            for ym in month_iter(start, date(heute_d.year, heute_d.month, 1)):
                k = kondition_fuer_monat(konds, ym)
                if k and mieter_aktiv_im_monat(aktuell, ym):
                    soll_summe += (k["kaltmiete"] or 0) + (k["nk_vorauszahlung"] or 0) \
                                  + (k["hk_vorauszahlung"] or 0)
                ist_summe += sum(
                    z["betrag"] for z in zahlungen
                    if z["zugeordnet_monat"] == ym
                    and not (z["ist_kaution"] if "ist_kaution" in z.keys() else 0)
                    and not (z["ist_nk_abrechnung"] if "ist_nk_abrechnung" in z.keys() else 0))
            saldo = round(ist_summe - soll_summe, 2)

        vorgaenge = _vorgaenge_fuer(c, we_id=we_id, nur_offen=False)
        zaehler = _zaehler_mit_stand(c, " AND z.wohneinheit_id = ?", (we_id,))
        dokumente = _dokumente_fuer(c, we_id=we_id,
                                    mieter_id=aktuell["id"] if aktuell else None)
        geschwister = _einheiten_mit_belegung(
            c, " AND liegenschaft_id = ?", (we["liegenschaft_id"],)) \
            if we["liegenschaft_id"] else _einheiten_mit_belegung(
                c, " AND liegenschaft = ?", (we["liegenschaft"],))

    return render_template("wohneinheit_akte.html", we=we, lg=lg, historie=historie,
                           aktuell=aktuell, kond=kond_akt, nebenmieter=nebenmieter,
                           zahlungen=zahl, saldo=saldo, soll_summe=round(soll_summe, 2),
                           ist_summe=round(ist_summe, 2), geschwister=geschwister,
                           vorgaenge=vorgaenge, vorgang_kategorien=VORGANG_KATEGORIEN,
                           vorgang_status=VORGANG_STATUS,
                           dokumente=dokumente, dok_kategorien=DOK_KATEGORIEN,
                           zaehler=zaehler, zaehler_typen=ZAEHLER_TYPEN,
                           einheit_typen=EINHEIT_TYPEN, vertragsarten=VERTRAGSARTEN,
                           heute_iso=date.today().isoformat())


# ---------- Heizkostenabrechnung (eigenes Dokument, eigener Zeitraum) ----------
# Ergebnisse der externen Techem-Abrechnung werden je Mieter erfasst
# (Kosten + Vorauszahlung -> Saldo). Getrennt von der NK-Abrechnung.

def _hk_zeitraum(hk) -> tuple[str, str]:
    """(von, bis) einer HK-Abrechnung; leere Felder werden ignoriert."""
    return (hk["zeitraum_von"] or "", hk["zeitraum_bis"] or "")


@app.route("/hk")
def hk_liste():
    lg_sql, lg_p = _lg_bedingung_id("h.liegenschaft_id")
    with db.conn() as c:
        rows = c.execute(f"""
            SELECT h.*,
                   COUNT(p.id) AS n_mieter,
                   SUM(CASE WHEN p.saldo < -0.01 AND p.bezahlt=0 THEN 1 ELSE 0 END) AS n_offen,
                   SUM(CASE WHEN p.saldo > 0.01 THEN 1 ELSE 0 END) AS n_guthaben
            FROM hk_jahr h LEFT JOIN hk_posten p ON p.hk_jahr_id = h.id
            WHERE 1=1{lg_sql}
            GROUP BY h.id ORDER BY h.zeitraum_bis DESC, h.id DESC
        """, lg_p).fetchall()
        liegenschaften = _liegenschaften_im_kontext()
    return render_template("hk_liste.html", zeilen=rows, today=date.today(),
                           liegenschaften=liegenschaften)


@app.route("/hk/neu", methods=["POST"])
def hk_neu():
    f = request.form
    liegenschaft = (f.get("liegenschaft") or "").strip()
    jahr = date.today().year - 1
    von = (f.get("zeitraum_von") or f"{jahr}-01-01").strip()
    bis = (f.get("zeitraum_bis") or f"{jahr}-12-31").strip()
    bez = clean_str(f.get("bezeichnung")) or f"Heizkosten {von[:4]}"
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO hk_jahr (bezeichnung, liegenschaft, zeitraum_von, zeitraum_bis) VALUES (?,?,?,?)",
            (bez, liegenschaft, von, bis))
    return redirect(url_for("hk_edit", hk_id=cur.lastrowid))


@app.route("/hk/<int:hk_id>", methods=["GET", "POST"])
def hk_edit(hk_id):
    with db.conn() as c:
        hk = c.execute("SELECT * FROM hk_jahr WHERE id=?", (hk_id,)).fetchone()
        if not hk:
            abort(404)
        if request.method == "POST":
            action = request.form.get("action", "")
            if action == "kopf_save":
                c.execute("""UPDATE hk_jahr SET bezeichnung=?, zeitraum_von=?, zeitraum_bis=?, notiz=?
                             WHERE id=?""",
                          (clean_str(request.form.get("bezeichnung")),
                           (request.form.get("zeitraum_von") or "").strip() or None,
                           (request.form.get("zeitraum_bis") or "").strip() or None,
                           clean_str(request.form.get("notiz")), hk_id))
                flash("Gespeichert.", "ok")
            elif action == "delete":
                c.execute("DELETE FROM hk_jahr WHERE id=?", (hk_id,))
                flash("Heizkostenabrechnung gelöscht.", "ok")
                return redirect(url_for("hk_liste"))
            elif action == "posten_save":
                # Alle Mieterzeilen aus dem Formular upserten
                for key in request.form:
                    if not key.startswith("kosten_"):
                        continue
                    mid = int(key[len("kosten_"):])
                    kosten = parse_de_number(request.form.get(f"kosten_{mid}"))
                    vz = parse_de_number(request.form.get(f"vz_{mid}"))
                    saldo = round(vz - kosten, 2)
                    if kosten == 0 and vz == 0:
                        c.execute("DELETE FROM hk_posten WHERE hk_jahr_id=? AND mieter_id=?", (hk_id, mid))
                        continue
                    ex = c.execute("SELECT id FROM hk_posten WHERE hk_jahr_id=? AND mieter_id=?",
                                   (hk_id, mid)).fetchone()
                    if ex:
                        c.execute("UPDATE hk_posten SET kosten=?, vorauszahlung=?, saldo=? WHERE id=?",
                                  (kosten, vz, saldo, ex["id"]))
                    else:
                        c.execute("""INSERT INTO hk_posten (hk_jahr_id, mieter_id, kosten, vorauszahlung, saldo)
                                     VALUES (?,?,?,?,?)""", (hk_id, mid, kosten, vz, saldo))
                flash("Heizkosten gespeichert.", "ok")
            return redirect(url_for("hk_edit", hk_id=hk_id))

        von, bis = _hk_zeitraum(hk)
        # Mieter der Liegenschaft, deren Mietzeit den Zeitraum beruehrt
        mieter = c.execute("""
            SELECT * FROM mieter
            WHERE liegenschaft = ?
              AND (mietbeginn IS NULL OR mietbeginn <= ?)
              AND (mietende IS NULL OR mietende >= ?)
            ORDER BY aktiv DESC, nachname(name)
        """, (hk["liegenschaft"], bis or "9999-12-31", von or "0000-01-01")).fetchall()
        posten = {p["mieter_id"]: p for p in
                  c.execute("SELECT * FROM hk_posten WHERE hk_jahr_id=?", (hk_id,)).fetchall()}
        # Vorschlagswert fuer die Vorauszahlung: die laut Mietvertrag
        # (Kondition) im Zeitraum vereinbarte HK-Vorauszahlung. Wird nur
        # angezeigt, solange fuer den Mieter noch nichts erfasst wurde.
        konds_by_mieter: dict[int, list] = {}
        for k in c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"):
            konds_by_mieter.setdefault(k["mieter_id"], []).append(dict(k))
        zeilen = []
        for m in mieter:
            p = posten.get(m["id"])
            _, hk_soll = _vz_fuer_zeitraum(m, von or "0000-01-01", bis or "9999-12-31",
                                           konds_by_mieter.get(m["id"], []))
            zeilen.append({"mieter": m,
                           "kosten": p["kosten"] if p else 0,
                           "vorauszahlung": p["vorauszahlung"] if p else 0,
                           "vz_vorschlag": hk_soll,
                           "erfasst": bool(p),
                           "saldo": p["saldo"] if p else 0,
                           "bezahlt": p["bezahlt"] if p else 0})
        # Aktive zuerst, innerhalb alphabetisch nach Anzeige (Nachname, Vorname)
        zeilen.sort(key=lambda z: (0 if z["mieter"]["aktiv"] else 1,
                                   nnvn(z["mieter"]["name"]).casefold()))
        summe_kosten = round(sum(z["kosten"] for z in zeilen), 2)
        summe_vz = round(sum(z["vorauszahlung"] for z in zeilen), 2)
    return render_template("hk_edit.html", hk=hk, zeilen=zeilen,
                           summe_kosten=summe_kosten, summe_vz=summe_vz)


@app.route("/hk/<int:hk_id>/mieter/<int:mid>/drucken")
def hk_drucken(hk_id, mid):
    with db.conn() as c:
        hk = c.execute("SELECT * FROM hk_jahr WHERE id=?", (hk_id,)).fetchone()
        mieter = c.execute("SELECT * FROM mieter WHERE id=?", (mid,)).fetchone()
        p = c.execute("SELECT * FROM hk_posten WHERE hk_jahr_id=? AND mieter_id=?",
                      (hk_id, mid)).fetchone()
        mandant = None
        if hk and hk["liegenschaft_id"]:
            mandant = c.execute("""SELECT m.* FROM mandant m JOIN liegenschaft l ON l.mandant_id=m.id
                                   WHERE l.id=?""", (hk["liegenschaft_id"],)).fetchone()
    if not all([hk, mieter, p]):
        abort(404)
    differenz = round(p["vorauszahlung"] - p["kosten"], 2)
    return render_template("hk_drucken.html", hk=hk, mieter=mieter, posten=p,
                           mandant=mandant, differenz=differenz,
                           heute=date.today().isoformat())




# ---------- Vorauszahlungen (Kalt / NK / Heizung aufgeschlüsselt) ----------

def _vz_aufstellung(jahr: int) -> list[dict]:
    """Je Mieter im Jahr: Kaltmiete/NK/Heizung — monatlich (letzter aktiver
    Monat) und Jahressumme. Hilfe fuer die Techem-Vorauszahlungen."""
    monate = [f"{jahr}-{mm:02d}" for mm in range(1, 13)]
    jahr_start, jahr_ende = f"{jahr}-01-01", f"{jahr}-12-31"
    zeitraum = ("AND (m.mietbeginn IS NULL OR m.mietbeginn <= ?) "
                "AND (m.mietende IS NULL OR m.mietende >= ?)")
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        mieter_rows = c.execute(
            "SELECT m.*, we.bezeichnung AS we_bezeichnung "
            "FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id "
            f"WHERE m.aktiv = 1{lg_sql} {zeitraum} ORDER BY m.liegenschaft, nachname(m.name)",
            lg_p + [jahr_ende, jahr_start]).fetchall()
        konditionen = c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab").fetchall()
    kond_by_mieter: dict[int, list] = {}
    for k in konditionen:
        kond_by_mieter.setdefault(k["mieter_id"], []).append(dict(k))

    gruppen: dict[str, dict] = {}
    for m in mieter_rows:
        lname = (m["liegenschaft"] or "(ohne Liegenschaft)").strip() or "(ohne Liegenschaft)"
        g = gruppen.setdefault(lname, {
            "name": lname, "mieter": [],
            "s_kalt": 0.0, "s_nk": 0.0, "s_hk": 0.0,
            "m_kalt": 0.0, "m_nk": 0.0, "m_hk": 0.0})
        konds = kond_by_mieter.get(m["id"], [])
        j_kalt = j_nk = j_hk = 0.0
        mon_kalt = mon_nk = mon_hk = 0.0  # monatlich, letzter aktiver Monat gewinnt
        n_monate = 0
        for ym in monate:
            if mieter_aktiv_im_monat(m, ym):
                kond = kondition_fuer_monat(konds, ym)
                if kond:
                    kalt = kond["kaltmiete"] or 0
                    nk = kond["nk_vorauszahlung"] or 0
                    hk = kond["hk_vorauszahlung"] or 0
                    j_kalt += kalt; j_nk += nk; j_hk += hk
                    mon_kalt, mon_nk, mon_hk = kalt, nk, hk
                    n_monate += 1
        zeit_von = max(jahr_start, m["mietbeginn"] or jahr_start)
        zeit_bis = min(jahr_ende, m["mietende"] or jahr_ende)
        zeile = {
            "id": m["id"],
            "name": m["name"], "objekt": (m["we_bezeichnung"] or m["objekt"] or ""),
            "n_monate": n_monate, "zeit_von": zeit_von, "zeit_bis": zeit_bis,
            "mon_kalt": mon_kalt, "mon_nk": mon_nk, "mon_hk": mon_hk,
            "mon_ges": round(mon_kalt + mon_nk + mon_hk, 2),
            "j_kalt": round(j_kalt, 2), "j_nk": round(j_nk, 2), "j_hk": round(j_hk, 2),
            "j_ges": round(j_kalt + j_nk + j_hk, 2),
        }
        g["mieter"].append(zeile)
        g["s_kalt"] += j_kalt; g["s_nk"] += j_nk; g["s_hk"] += j_hk
        g["m_kalt"] += mon_kalt; g["m_nk"] += mon_nk; g["m_hk"] += mon_hk
    for g in gruppen.values():
        for key in ("s_kalt", "s_nk", "s_hk", "m_kalt", "m_nk", "m_hk"):
            g[key] = round(g[key], 2)
        # Alphabetisch nach Anzeige-Schreibweise (Nachname, Vorname)
        g["mieter"] = sorted(g["mieter"], key=lambda z: nnvn(z["name"]).casefold())
    return sorted(gruppen.values(), key=lambda x: x["name"])


@app.route("/vorauszahlungen")
def vorauszahlungen():
    if request.args.get("jahr") is not None:
        session["vz_jahr"] = request.args.get("jahr")
    try:
        jahr = int(request.args.get("jahr") or session.get("vz_jahr") or date.today().year)
    except (TypeError, ValueError):
        jahr = date.today().year
    gruppen = _vz_aufstellung(jahr)
    jahre_range = list(range(date.today().year - 2, date.today().year + 3))
    return render_template("vorauszahlungen.html", jahr=jahr, gruppen=gruppen,
                           jahre_range=jahre_range)


@app.route("/vorauszahlungen/export")
def vorauszahlungen_export():
    import csv as _csv
    try:
        jahr = int(request.args.get("jahr", date.today().year))
    except (TypeError, ValueError):
        jahr = date.today().year
    gruppen = _vz_aufstellung(jahr)

    def de(n):
        return f"{n:.2f}".replace(".", ",")

    buf = io.StringIO()
    w = _csv.writer(buf, delimiter=";")
    w.writerow([f"Vorauszahlungen {jahr} — Aufschlüsselung Kaltmiete / Betriebskosten / Heizung"])
    w.writerow(["Liegenschaft", "Mieter", "Objekt", "Zeitraum von", "Zeitraum bis", "Monate",
                "Kalt/Mon", "NK/Mon", "Heizung/Mon", "Gesamt/Mon",
                "Kalt/Jahr", "NK/Jahr", "Heizung/Jahr", "Gesamt/Jahr"])
    for g in gruppen:
        for z in g["mieter"]:
            w.writerow([g["name"], z["name"], z["objekt"],
                        dedeu(z["zeit_von"]), dedeu(z["zeit_bis"]), z["n_monate"],
                        de(z["mon_kalt"]), de(z["mon_nk"]), de(z["mon_hk"]), de(z["mon_ges"]),
                        de(z["j_kalt"]), de(z["j_nk"]), de(z["j_hk"]), de(z["j_ges"])])
    daten = "﻿" + buf.getvalue()
    return Response(daten, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="vorauszahlungen_{jahr}.csv"'})




# ---------- Mieter ----------

def _mieter_sortkey(name) -> str:
    """Sortierschluessel 'Nachname, Vorname' (casefold). Entfernt NUR fuers
    Sortieren angehaengte Zusaetze, die sonst faelschlich als Nachname gelten:
    ein Klammer-Suffix wie '(allincl.)' und eine angehaengte Lauf-Nummer
    ('Marco Rossi 2'). Der angezeigte Name bleibt unveraendert."""
    n = re.sub(r"\s*\([^)]*\)\s*$", "", str(name or "")).strip()
    n = re.sub(r"\s+\d+$", "", n).strip()
    return nnvn(n).casefold()


db.nachname_schluessel = _mieter_sortkey


def _nach_nachname(rows):
    """Mieterzeilen nach Nachname, dann Vorname (Auswahllisten)."""
    return sorted(rows, key=lambda m: (_mieter_sortkey(m["name"]), str(m["name"] or "").casefold()))


def _mit_miete(rows) -> list[dict]:
    """Mieterzeilen um die heute gueltige Gesamtmiete (`miete`) und Flaeche ergaenzen."""
    ym = date.today().strftime("%Y-%m")
    konds: dict[int, list] = {}
    with db.conn() as c:
        for k in c.execute("SELECT * FROM kondition"):
            konds.setdefault(k["mieter_id"], []).append(k)
    out = []
    for m in map(dict, rows):
        k = kondition_fuer_monat(konds.get(m["id"], []), ym) if m["aktiv"] else None
        m["miete"] = sum(k[f] or 0 for f in ("kaltmiete", "nk_vorauszahlung", "hk_vorauszahlung")) if k else 0
        m["flaeche"] = m.get("we_qm") or m.get("qm") or 0
        out.append(m)
    return out


@app.route("/mieter")
def mieter_list():
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        rows = c.execute(f"""
            SELECT m.*, (SELECT COUNT(*) FROM kondition k WHERE k.mieter_id = m.id) AS n_kond,
                       (SELECT COUNT(*) FROM zahlung z WHERE z.mieter_id = m.id) AS n_zahl,
                       we.bezeichnung AS we_bezeichnung, we.qm AS we_qm
            FROM mieter m LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
            WHERE COALESCE(m.typ,'wohnung') = 'wohnung'{lg_sql}
            ORDER BY m.aktiv DESC
        """, lg_p).fetchall()
    # Nach Nachname, dann Vorname sortieren (name ist "Vorname Nachname").
    rows = sorted(_mit_miete(rows), key=lambda m: (0 if m["aktiv"] else 1, _mieter_sortkey(m["name"])))
    return render_template("mieter_list.html", mieter=rows,
                           kind="wohnung",
                           titel="Mieter",
                           neu_label="+ Neuer Mieter",
                           neu_url=url_for("mieter_neu"))


@app.route("/mieter/drucken")
def mieter_drucken():
    """Druckfreundliche Mieterliste (aktuelle Kondition je Mieter), ohne Sidebar."""
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    heute = date.today().isoformat()
    with db.conn() as c:
        rows = c.execute(f"""
            SELECT m.* FROM mieter m
            WHERE COALESCE(m.typ,'wohnung') = 'wohnung'{lg_sql}
        """, lg_p).fetchall()
        zeilen = []
        for m in rows:
            k = _aktuelle_kondition(c, m["id"], heute)
            kalt = (k["kaltmiete"] if k else 0) or 0
            nk = (k["nk_vorauszahlung"] if k else 0) or 0
            hk = (k["hk_vorauszahlung"] if k else 0) or 0
            zeilen.append({
                "name": m["name"], "objekt": m["objekt"], "liegenschaft": m["liegenschaft"],
                "qm": m["qm"] or 0, "mietbeginn": m["mietbeginn"], "mietende": m["mietende"],
                "aktiv": m["aktiv"], "telefon": m["telefon"], "email": m["email"],
                "kalt": kalt, "nk": nk, "hk": hk, "summe": kalt + nk + hk,
            })
    zeilen.sort(key=lambda z: (0 if z["aktiv"] else 1,
                               (z["liegenschaft"] or "").casefold(),
                               (z["objekt"] or "").casefold(),
                               nnvn(z["name"]).casefold()))
    aktive = [z for z in zeilen if z["aktiv"]]
    summe = {
        "kalt": round(sum(z["kalt"] for z in aktive), 2),
        "nk": round(sum(z["nk"] for z in aktive), 2),
        "hk": round(sum(z["hk"] for z in aktive), 2),
        "summe": round(sum(z["summe"] for z in aktive), 2),
        "qm": round(sum(z["qm"] for z in aktive), 2),
        "n": len(aktive),
    }
    return render_template("mieter_drucken.html", zeilen=zeilen, summe=summe,
                           heute=heute, liegenschaft=session.get("aktive_liegenschaft"))


@app.route("/stellplaetze")
def stellplatz_list():
    """Liste der Stellplatz- und Garagen-Mieter (typ='garage' oder 'stellplatz')."""
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        rows = c.execute(f"""
            SELECT m.*,
                   (SELECT COUNT(*) FROM kondition k WHERE k.mieter_id = m.id) AS n_kond,
                   (SELECT COUNT(*) FROM zahlung z WHERE z.mieter_id = m.id) AS n_zahl,
                   p.name AS parent_name
            FROM mieter m
            LEFT JOIN mieter p ON p.id = m.parent_mieter_id
            WHERE COALESCE(m.typ,'wohnung') IN ('garage','stellplatz'){lg_sql}
            ORDER BY m.aktiv DESC
        """, lg_p).fetchall()
    rows = sorted(_mit_miete(rows), key=lambda m: (0 if m["aktiv"] else 1, _mieter_sortkey(m["name"])))
    return render_template("mieter_list.html", mieter=rows,
                           kind="stellplatz",
                           titel="Stellplätze & Garagen",
                           neu_label="+ Neuer Stellplatz",
                           neu_url=url_for("stellplatz_neu"))


@app.route("/stellplaetze/neu")
def stellplatz_neu():
    """Redirect zum Mieter-Neu-Formular mit Default typ=stellplatz."""
    return redirect(url_for("mieter_neu", typ="stellplatz"))


@app.route("/mieter/neu", methods=["GET", "POST"])
def mieter_neu():
    lg_aktiv = _aktive_liegenschaft()
    if request.method == "POST":
        f = request.form
        with db.conn() as c:
            iban_raw = clean_str(f.get("iban"))
            typ = (clean_str(f.get("typ")) or "wohnung").lower()
            if typ not in ("wohnung", "garage", "stellplatz"):
                typ = "wohnung"
            # Default je Typ: Wohnung = 3 Mon. + NK-pflichtig, Stellplatz/Garage = 1 Mon. + nicht NK-pflichtig
            kuendigung_default = 3 if typ == "wohnung" else 1
            nk_default = 1 if typ == "wohnung" else 0
            # Wenn das Formular die NK-Pflicht-Checkbox gerendert hat, gilt deren Zustand; sonst Default
            nk_pflichtig = (1 if f.get("nk_pflichtig") else 0) if "nk_pflichtig_form" in f else nk_default
            parent_raw = f.get("parent_mieter_id", "").strip()
            parent_id = int(parent_raw) if parent_raw and parent_raw.isdigit() else None
            # Verknüpfung nur für Stellplatz/Garage zulassen
            if typ == "wohnung":
                parent_id = None
            # Aktive Liegenschaft ist verbindlich: Formular-Feld wird ignoriert,
            # wenn ein Arbeitskontext gesetzt ist.
            liegenschaft_neu_mieter = lg_aktiv or clean_str(f.get("liegenschaft"))
            we_raw = f.get("wohneinheit_id", "").strip()
            wohneinheit_id = int(we_raw) if we_raw and we_raw.isdigit() and typ == "wohnung" else None
            cur = c.execute("""
                INSERT INTO mieter (name, iban, objekt, liegenschaft, mietbeginn, mietende, aliasnamen, notiz, aktiv,
                                    kaution_soll, kaution_ist_manuell, qm,
                                    typ, kuendigungsfrist_monate, nk_pflichtig,
                                    extern_adresse, telefon, email, parent_mieter_id, wohneinheit_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                f["name"].strip(),
                iban_raw.replace(" ", "") if iban_raw else None,
                clean_str(f.get("objekt")),
                liegenschaft_neu_mieter,
                clean_str(f.get("mietbeginn")), clean_str(f.get("mietende")),
                clean_str(f.get("aliasnamen")), clean_str(f.get("notiz")),
                float(f.get("kaution_soll") or 0),
                float(f.get("kaution_ist_manuell") or 0),
                float(f.get("qm") or 0),
                typ,
                int(f.get("kuendigungsfrist_monate") or kuendigung_default),
                nk_pflichtig,
                clean_str(f.get("extern_adresse")),
                clean_str(f.get("telefon")),
                clean_str(f.get("email")),
                parent_id,
                wohneinheit_id,
            ))
            mieter_id = cur.lastrowid
            kalt = float(f.get("kaltmiete") or 0)
            nk = float(f.get("nk_vorauszahlung") or 0)
            hk = float(f.get("hk_vorauszahlung") or 0)
            if kalt or nk or hk:
                c.execute("""
                    INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung)
                    VALUES (?, ?, ?, ?, ?)
                """, (mieter_id, f.get("mietbeginn") or date.today().isoformat(), kalt, nk, hk))
            _mieter_stammdaten_speichern(c, mieter_id, f)
            # alle bisher unzugeordneten Zahlungen mit passendem Namen direkt zuordnen
            n_zugeordnet = 0
            offene = c.execute("""
                SELECT id, name, iban, betrag, buchungsdatum FROM zahlung
                WHERE mieter_id IS NULL AND manuell_zugeordnet = 0
            """).fetchall()
            for z in offene:
                if auto_match_mieter(c, z["name"], z["iban"], z["betrag"], z["buchungsdatum"]) == mieter_id:
                    c.execute("UPDATE zahlung SET mieter_id=? WHERE id=?", (mieter_id, z["id"]))
                    n_zugeordnet += 1
        msg = f"Mieter '{f['name'].strip()}' angelegt."
        if n_zugeordnet:
            msg += f" {n_zugeordnet} bestehende Zahlung(en) automatisch zugeordnet."
        flash(msg, "ok")
        if (f.get("from") or "").strip() == "absender":
            return redirect(url_for("absender"))
        return redirect(url_for("mieter_edit", mieter_id=mieter_id))
    # GET: optional vorausfüllen aus Query-Parametern (Absender-Übersicht oder Stellplatz-Neu)
    typ_default = (request.args.get("typ") or "wohnung").lower()
    if typ_default not in ("wohnung", "garage", "stellplatz"):
        typ_default = "wohnung"
    prefill = {
        "name": request.args.get("name", "").strip(),
        "iban": request.args.get("iban", "").strip(),
        "typ": typ_default,
    }
    with db.conn() as c:
        liegenschaften = [r[0] for r in c.execute(
            "SELECT name FROM liegenschaft "
            "UNION "
            "SELECT DISTINCT liegenschaft FROM mieter WHERE liegenschaft IS NOT NULL AND liegenschaft != '' "
            "ORDER BY name"
        ).fetchall()]
        # Mögliche Eltern für Stellplatz/Garage: aktive Wohnungs-Mieter
        eltern_kandidaten = c.execute(
            "SELECT id, name, objekt FROM mieter WHERE COALESCE(typ,'wohnung')='wohnung' AND aktiv=1"
        ).fetchall()
        eltern_kandidaten = _nach_nachname(eltern_kandidaten)
        we_order = "CASE etage WHEN 'EG' THEN 0 ELSE CAST(etage AS INTEGER) END, qm"
        if lg_aktiv:
            wohneinheiten = c.execute(
                f"SELECT * FROM wohneinheit WHERE liegenschaft=? ORDER BY {we_order}", (lg_aktiv,)
            ).fetchall()
        else:
            wohneinheiten = c.execute(
                f"SELECT * FROM wohneinheit ORDER BY liegenschaft, {we_order}").fetchall()
    return render_template("mieter_edit.html", m=None, konditionen=[],
                           heute=date.today().isoformat(),
                           vorschlag_naechster_monat=date.today().isoformat(),
                           prefill=prefill, liegenschaften=liegenschaften,
                           eltern_kandidaten=eltern_kandidaten, kinder=[],
                           wohneinheiten=wohneinheiten, vertragsarten=VERTRAGSARTEN,
                           anreden=ANREDEN, sprachen=SPRACHEN)


def _jahr_plausibel(iso) -> bool:
    """True, wenn iso ein Datum mit Jahr 2000..2100 ist (faengt Tippfehler wie 0025 ab)."""
    try:
        return 2000 <= date.fromisoformat((iso or "").strip()).year <= 2100
    except Exception:
        return False


def _gueltig_ab_belegt(c, mieter_id, gueltig_ab, ausser_id=None) -> bool:
    """True, wenn der Mieter schon eine Kondition mit diesem gueltig_ab hat
    (optional die Zeile ausser_id ausgenommen). Verhindert doppelte Startdaten."""
    if ausser_id is None:
        row = c.execute("SELECT 1 FROM kondition WHERE mieter_id=? AND gueltig_ab=? LIMIT 1",
                        (mieter_id, gueltig_ab)).fetchone()
    else:
        row = c.execute("SELECT 1 FROM kondition WHERE mieter_id=? AND gueltig_ab=? AND id<>? LIMIT 1",
                        (mieter_id, gueltig_ab, ausser_id)).fetchone()
    return row is not None


@app.route("/mieter/<int:mieter_id>", methods=["GET", "POST"])
def mieter_edit(mieter_id):
    back = request.args.get("back") or request.form.get("back") or ""
    with db.conn() as c:
        if request.method == "POST":
            f = request.form
            action = f.get("action", "save")
            if action == "save":
                iban_raw = clean_str(f.get("iban"))
                typ = (clean_str(f.get("typ")) or "wohnung").lower()
                if typ not in ("wohnung", "garage", "stellplatz"):
                    typ = "wohnung"
                kuendigung_default = 3 if typ == "wohnung" else 1
                nk_default = 1 if typ == "wohnung" else 0
                nk_pflichtig = (1 if f.get("nk_pflichtig") else 0) if "nk_pflichtig_form" in f else nk_default
                parent_raw = f.get("parent_mieter_id", "").strip()
                parent_id = int(parent_raw) if parent_raw and parent_raw.isdigit() else None
                # Verknüpfung nur für Stellplatz/Garage zulassen + Selbstreferenz verhindern
                if typ == "wohnung" or parent_id == mieter_id:
                    parent_id = None
                we_raw = f.get("wohneinheit_id", "").strip()
                wohneinheit_id = int(we_raw) if we_raw and we_raw.isdigit() and typ == "wohnung" else None
                c.execute("""
                    UPDATE mieter SET name=?, iban=?, objekt=?, liegenschaft=?, mietbeginn=?, mietende=?,
                                      aliasnamen=?, notiz=?, aktiv=?, kaution_soll=?,
                                      kaution_ist_manuell=?, qm=?,
                                      typ=?, kuendigungsfrist_monate=?, nk_pflichtig=?,
                                      extern_adresse=?, telefon=?, email=?, parent_mieter_id=?, wohneinheit_id=?
                    WHERE id=?
                """, (
                    f["name"].strip(),
                    iban_raw.replace(" ", "") if iban_raw else None,
                    clean_str(f.get("objekt")),
                    clean_str(f.get("liegenschaft")),
                    clean_str(f.get("mietbeginn")), clean_str(f.get("mietende")),
                    clean_str(f.get("aliasnamen")), clean_str(f.get("notiz")),
                    1 if f.get("aktiv") else 0,
                    float(f.get("kaution_soll") or 0),
                    float(f.get("kaution_ist_manuell") or 0),
                    float(f.get("qm") or 0),
                    typ,
                    int(f.get("kuendigungsfrist_monate") or kuendigung_default),
                    nk_pflichtig,
                    clean_str(f.get("extern_adresse")),
                    clean_str(f.get("telefon")),
                    clean_str(f.get("email")),
                    parent_id,
                    wohneinheit_id,
                    mieter_id,
                ))
                _mieter_stammdaten_speichern(c, mieter_id, f)
                flash("Gespeichert.", "ok")
                if back:
                    return redirect(url_for("liegenschaft_edit", lg_id=back))
            elif action == "kondition_add":
                ga = (f.get("gueltig_ab") or "").strip()
                if not _jahr_plausibel(ga):
                    flash("„gültig ab“ hat ein unplausibles Jahr (erlaubt 2000–2100). "
                          "Tippfehler? Erwartet z. B. 01.06.2025, nicht 01.06.0025.", "err")
                    return redirect(url_for("mieter_edit", mieter_id=mieter_id, _anchor="konditionen"))
                if _gueltig_ab_belegt(c, mieter_id, ga):
                    flash("Es gibt bereits eine Kondition ab diesem Datum. "
                          "Ändere stattdessen die bestehende Zeile.", "err")
                    return redirect(url_for("mieter_edit", mieter_id=mieter_id, _anchor="konditionen"))
                c.execute("""
                    INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung, notiz)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (mieter_id, ga, float(f.get("kaltmiete") or 0),
                      float(f.get("nk_vorauszahlung") or 0),
                      float(f.get("hk_vorauszahlung") or 0), f.get("notiz", "").strip()))
                flash("Kondition hinzugefügt.", "ok")
            elif action == "kondition_save":
                ga = (f.get("gueltig_ab") or "").strip()
                if not _jahr_plausibel(ga):
                    flash("„gültig ab“ hat ein unplausibles Jahr (erlaubt 2000–2100). "
                          "Tippfehler? Erwartet z. B. 01.06.2025, nicht 01.06.0025.", "err")
                    return redirect(url_for("mieter_edit", mieter_id=mieter_id, _anchor="konditionen"))
                if _gueltig_ab_belegt(c, mieter_id, ga, int(f["kondition_id"])):
                    flash("Es gibt bereits eine andere Kondition ab diesem Datum. "
                          "Zwei Konditionen können nicht am selben Tag beginnen.", "err")
                    return redirect(url_for("mieter_edit", mieter_id=mieter_id, _anchor="konditionen"))
                c.execute("""
                    UPDATE kondition SET gueltig_ab=?, kaltmiete=?, nk_vorauszahlung=?, hk_vorauszahlung=?, notiz=?
                    WHERE id=? AND mieter_id=?
                """, (ga, float(f.get("kaltmiete") or 0),
                      float(f.get("nk_vorauszahlung") or 0),
                      float(f.get("hk_vorauszahlung") or 0), f.get("notiz", "").strip(),
                      int(f["kondition_id"]), mieter_id))
                flash("Kondition aktualisiert.", "ok")
            elif action == "kondition_del":
                c.execute("DELETE FROM kondition WHERE id=? AND mieter_id=?",
                          (int(f["kondition_id"]), mieter_id))
                flash("Kondition gelöscht.", "ok")
            elif action == "delete_mieter":
                c.execute("DELETE FROM mieter WHERE id=?", (mieter_id,))
                flash("Mieter gelöscht.", "ok")
                return redirect(url_for("mieter_list"))
            # Nach Aenderungen an den Konditionen zurueck zum Abschnitt, nicht an den Seitenanfang
            return redirect(url_for("mieter_edit", mieter_id=mieter_id,
                                    _anchor="konditionen" if action.startswith("kondition_") else None))

        m = c.execute("SELECT * FROM mieter WHERE id=?", (mieter_id,)).fetchone()
        if not m:
            abort(404)
        konditionen = c.execute(
            "SELECT * FROM kondition WHERE mieter_id=? ORDER BY gueltig_ab ASC",
            (mieter_id,)).fetchall()
        liegenschaften = [r[0] for r in c.execute(
            "SELECT name FROM liegenschaft "
            "UNION "
            "SELECT DISTINCT liegenschaft FROM mieter WHERE liegenschaft IS NOT NULL AND liegenschaft != '' "
            "ORDER BY name"
        ).fetchall()]
        # Mögliche Eltern für diesen Stellplatz/diese Garage (alle aktiven Wohnungen, sich selbst ausgeschlossen)
        eltern_kandidaten = c.execute(
            "SELECT id, name, objekt FROM mieter WHERE COALESCE(typ,'wohnung')='wohnung' AND aktiv=1 AND id != ?",
            (mieter_id,)
        ).fetchall()
        eltern_kandidaten = _nach_nachname(eltern_kandidaten)
        # Verknüpfte Kinder (nur sinnvoll bei Wohnungen)
        kinder = c.execute("""
            SELECT id, name, typ, objekt, aktiv
            FROM mieter WHERE parent_mieter_id = ?
            ORDER BY aktiv DESC, nachname(name)
        """, (mieter_id,)).fetchall()
        # Geplante Mieterhöhung der zugeordneten Liegenschaft (fürs Anzeigefeld)
        erhoehung_prozent = 0.0
        if m["liegenschaft"]:
            row_lg = c.execute(
                "SELECT erhoehung_prozent FROM liegenschaft WHERE name = ?",
                (m["liegenschaft"],)
            ).fetchone()
            if row_lg and row_lg["erhoehung_prozent"]:
                erhoehung_prozent = float(row_lg["erhoehung_prozent"])
        we_order = "CASE etage WHEN 'EG' THEN 0 ELSE CAST(etage AS INTEGER) END, qm"
        if m["liegenschaft"]:
            wohneinheiten = c.execute(
                f"SELECT * FROM wohneinheit WHERE liegenschaft=? ORDER BY {we_order}", (m["liegenschaft"],)
            ).fetchall()
        else:
            wohneinheiten = c.execute(
                f"SELECT * FROM wohneinheit ORDER BY liegenschaft, {we_order}").fetchall()
    aktuelle_kalt = float(konditionen[-1]["kaltmiete"] or 0) if konditionen else 0.0
    today = date.today()
    naechster_y, naechster_m = today.year, today.month + 1
    if naechster_m == 13:
        naechster_m = 1
        naechster_y += 1
    vorschlag_naechster_monat = date(naechster_y, naechster_m, 1).isoformat()
    return render_template("mieter_edit.html", m=m, konditionen=konditionen,
                           heute=today.isoformat(),
                           vorschlag_naechster_monat=vorschlag_naechster_monat,
                           liegenschaften=liegenschaften, back=back,
                           eltern_kandidaten=eltern_kandidaten, kinder=kinder,
                           wohneinheiten=wohneinheiten,
                           erhoehung_prozent=erhoehung_prozent,
                           aktuelle_kalt=aktuelle_kalt, vertragsarten=VERTRAGSARTEN,
                           anreden=ANREDEN, sprachen=SPRACHEN)


# ---------- CSV-Upload ----------

@app.route("/upload", methods=["GET", "POST"])
def upload():
    if request.method == "POST":
        f = request.files.get("csv")
        if not f or not f.filename:
            flash("Keine Datei gewählt.", "err")
            return redirect(url_for("upload"))
        content = f.read()
        # Backup ablegen (mit Mikrosekunden: zwei Importe in derselben Sekunde duerfen nicht kollidieren)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        # Desktop-App: in den Datenordner (das App-Paket ist schreibgeschuetzt)
        _upl = DATA_DIR / "uploads" if LOCAL_ONLY else Path(__file__).parent / "uploads"
        backup = _upl / f"{ts}_{Path(f.filename).name}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(content)

        # Demo-Schutz: im gehosteten Demo (kein LOCAL_ONLY) werden pro Import
        # hoechstens DEMO_MAX_IMPORT Buchungen uebernommen, damit niemand seine
        # komplette Jahresbuchhaltung kostenlos ueber die Demo abwickelt.
        # On-Premise / lokal (LOCAL_ONLY=1) gilt keine Grenze.
        rest = DEMO_MAX_IMPORT if not LOCAL_ONLY else None
        gekappt = False

        n_neu = n_dup = n_match = n_privat = 0
        with db.conn() as c:
            privat, aufgeteilt = ({z["hash"] for z in c.execute(
                "SELECT hash FROM import_gesperrt WHERE grund = ?", (g_,))} for g_ in ("privat", "aufgeteilt"))
            for row in parse_outbank_csv(content):
                if rest is not None and rest <= 0:
                    gekappt = True
                    break
                exists = c.execute("SELECT id FROM zahlung WHERE hash = ?", (row["hash"],)).fetchone()
                if exists:
                    n_dup += 1
                    continue
                if row["hash"] in aufgeteilt:
                    n_dup += 1
                    continue
                mieter_id = auto_match_mieter(c, row["name"], row["iban"], row.get("betrag"),
                                              row.get("buchungsdatum"))
                # beim Abschliessen geloescht: bleibt draussen, ausser es passt inzwischen ein Mieter
                if row["hash"] in privat and not mieter_id:
                    n_privat += 1
                    continue
                if mieter_id:
                    n_match += 1
                # Default: Buchungsmonat = Mietmonat (außer Tag >= TAG_FUER_FOLGEMONAT → Folgemonat)
                # Wenn "Kaution" im Zweck → kein Mietmonat, nur Kaution-Topf
                kaution_flag = 1 if ist_kaution_zahlung(row["zweck"]) else 0
                ym = None if kaution_flag else mietmonat_fuer(row["buchungsdatum"])
                c.execute("""
                    INSERT INTO zahlung (buchungsdatum, valuta, betrag, waehrung, name, iban, bic,
                                         zweck, konto, hash, mieter_id, zugeordnet_monat, ist_kaution, import_batch)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (row["buchungsdatum"], row["valuta"], row["betrag"], row["waehrung"],
                      row["name"], row["iban"], row["bic"], row["zweck"], row["konto"],
                      row["hash"], mieter_id, ym, kaution_flag, ts))
                n_neu += 1
                if rest is not None:
                    rest -= 1

            n_ausgaben = 0
            for row in parse_outbank_ausgaben_csv(content):
                if rest is not None and rest <= 0:
                    gekappt = True
                    break
                exists = c.execute("SELECT id FROM ausgabe WHERE hash = ?", (row["hash"],)).fetchone()
                if exists:
                    continue
                if row["hash"] in privat:
                    n_privat += 1
                    continue
                c.execute("""
                    INSERT INTO ausgabe (buchungsdatum, betrag, waehrung, name, iban, zweck,
                                         konto, kundenreferenz, mandatsreferenz, hash, import_batch)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (row["buchungsdatum"], row["betrag"], row["waehrung"], row["name"],
                      row["iban"], row["zweck"], row["konto"], row["kundenreferenz"],
                      row["mandatsreferenz"], row["hash"], ts))
                n_ausgaben += 1
                if rest is not None:
                    rest -= 1

            c.execute("""
                INSERT INTO import_log (batch, dateiname, backup_pfad, n_neu, n_dup, n_match, n_ausgaben)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (ts, Path(f.filename).name, str(backup), n_neu, n_dup, n_match, n_ausgaben))
        fmt = detect_format(content)
        msg = (f"Import ({fmt}): " if fmt and fmt != "unbekannt" else "Import: ")
        if fmt == "unbekannt":
            msg = ("Format nicht erkannt — es wurde nichts importiert. Unterstützt werden "
                   "u. a. Sparkasse (CAMT-CSV), Volksbank/VR und Outbank. ")
        msg += (f"{n_neu} neu, {n_dup} Duplikate übersprungen, {n_match} automatisch zugeordnet, "
                f"{n_ausgaben} Ausgaben erfasst.")
        if n_privat:
            msg += f" {n_privat} Buchungen übersprungen, die du beim Abschließen gelöscht hattest."
        if gekappt:
            msg += (f" · Demo-Limit erreicht: Es werden pro Import höchstens "
                    f"{DEMO_MAX_IMPORT} Buchungen übernommen. In der Vollversion gibt es keine Grenze.")
        flash(msg, "ok" if fmt != "unbekannt" else "err")
        # Wenn unzugeordnete Absender da sind → direkt zur Absender-Übersicht
        with db.conn() as c:
            n_offen = c.execute("SELECT COUNT(*) AS n FROM zahlung WHERE mieter_id IS NULL").fetchone()["n"]
            n_nk = len(_nk_vorschlaege(c))
        if n_nk:
            flash(f"{n_nk} mögliche NK-Nachzahlung(en) erkannt. Bitte unter „Zahlungen“ bestätigen.", "ok")
        if n_offen:
            return redirect(url_for("absender"))
        return redirect(url_for("zahlungen"))
    with db.conn() as c:
        letzter_import = c.execute(
            "SELECT * FROM import_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return render_template("upload.html", letzter_import=letzter_import)


@app.route("/upload/letzten-loeschen", methods=["POST"])
def upload_letzten_loeschen():
    """Macht den zuletzt durchgeführten CSV-Import rückgängig: löscht alle daraus
    entstandenen Zahlungen, den Log-Eintrag und die Backup-Datei."""
    with db.conn() as c:
        letzter = c.execute("SELECT * FROM import_log ORDER BY id DESC LIMIT 1").fetchone()
        if not letzter:
            flash("Kein Import vorhanden.", "err")
            return redirect(url_for("upload"))
        n = c.execute("DELETE FROM zahlung WHERE import_batch = ?", (letzter["batch"],)).rowcount
        n_a = c.execute("DELETE FROM ausgabe WHERE import_batch = ?", (letzter["batch"],)).rowcount
        c.execute("DELETE FROM import_log WHERE id = ?", (letzter["id"],))
        c.execute("DELETE FROM import_gesperrt WHERE grund = 'aufgeteilt' AND import_batch = ?", (letzter["batch"],))
        if letzter["backup_pfad"]:
            backup_path = Path(letzter["backup_pfad"])
            if backup_path.exists():
                backup_path.unlink()
    flash(f"Import „{letzter['dateiname']}“ rückgängig gemacht: {n} Zahlungen und "
          f"{n_a} Ausgaben gelöscht.", "ok")
    return redirect(url_for("upload"))


# ---------- Zahlungen aufraeumen (alte Import-Daten) ----------

def _aufraeum_where(vor_jahr, nur_unzugeordnet, kaution_behalten=True):
    """Baut die WHERE-Bedingung fuer den Cleanup. `primary` sagt, ob mindestens ein
    echter Filter (Jahr/unzugeordnet) gesetzt ist — ohne den wird bewusst NICHTS
    geloescht. `kaution_behalten` ist ein Modifikator, kein eigener Filter."""
    where, params = [], []
    if vor_jahr:
        where.append("COALESCE(substr(zugeordnet_monat,1,4), strftime('%Y', buchungsdatum)) < ?")
        params.append(f"{int(vor_jahr):04d}")
    if nur_unzugeordnet:
        where.append("mieter_id IS NULL")
    primary = bool(where)
    if kaution_behalten:
        where.append("ist_kaution = 0")
    return (" AND ".join(where), params, primary)


@app.route("/zahlungen/aufraeumen", methods=["GET", "POST"])
def zahlungen_aufraeumen():
    vor_jahr = request.values.get("vor_jahr", type=int)
    nur_unzugeordnet = request.values.get("nur_unzugeordnet") in ("1", "on", "true")
    # Standard: Kaution behalten (nur wenn ausdruecklich abgewaehlt -> mitloeschen)
    kaution_behalten = request.values.get("kaution_mit") not in ("1", "on", "true")
    where, params, primary = _aufraeum_where(vor_jahr, nur_unzugeordnet, kaution_behalten)
    with db.conn() as c:
        vorschau = None
        if primary:
            r = c.execute(
                f"SELECT COUNT(*) AS n, COALESCE(SUM(betrag), 0) AS summe FROM zahlung WHERE {where}",
                params,
            ).fetchone()
            vorschau = {"n": r["n"], "summe": r["summe"]}
        if request.method == "POST":
            if not primary:
                flash("Bitte mindestens einen Filter wählen (Jahr oder unzugeordnet) — "
                      "sonst würde alles gelöscht.", "err")
                return redirect(url_for("zahlungen_aufraeumen"))
            if request.form.get("confirm") not in ("1", "on", "true"):
                flash("Zum endgültigen Löschen bitte die Sicherheitsabfrage bestätigen.", "err")
                return redirect(url_for("zahlungen_aufraeumen",
                                        vor_jahr=vor_jahr or "",
                                        nur_unzugeordnet=1 if nur_unzugeordnet else "",
                                        kaution_mit=1 if not kaution_behalten else ""))
            backup_db("cleanup-zahlungen")
            n = c.execute(f"DELETE FROM zahlung WHERE {where}", params).rowcount
            flash(f"{n} Zahlung(en) gelöscht. Vorher wurde ein DB-Backup angelegt "
                  "(data/backups/).", "ok")
            return redirect(url_for("zahlungen"))
    return render_template("zahlungen_aufraeumen.html",
                           vor_jahr=vor_jahr, nur_unzugeordnet=nur_unzugeordnet,
                           kaution_behalten=kaution_behalten,
                           vorschau=vorschau, aktuelles_jahr=date.today().year)


# ---------- Kontoauszug abschliessen (private Buchungen entfernen) ----------

# Nur Hinweise: was danach klingt, ist in der Vorschau zum Behalten vorgemerkt.
_HAUS_WORTE = re.compile(
    r"grundsteuer|grundbesitz|stadtwerke|stadtkasse|abfall|müll|schornstein|kaminkehr|gebäude|geb\.?vers|hausgeld|"
    r"haus ?(?:und|&|\+) ?grund|haus-?verwalt|heizung|heizkosten|heizöl|fernwärme|abwasser|wasserwerk|entwässerung|"
    r"niederschlag|techem|\bista\b|brunata|rauchmelder|sanitär|dachdecker|handwerk|elektro(?:technik|installation)|"
    r"malerbetrieb|hausmeister|gebäudereinigung|winterdienst|immobilie|notar|grundbuch|steuerberat|darlehen|kredit|"
    r"baufinanz|bauspar|mieter|miete|wohnung|nebenkosten|betriebskosten|kaution", re.I)


def _abschluss_gruppen(c, bis: str) -> tuple[list[dict], dict]:
    """(Gruppen nicht gebrauchter Buchungen bis `bis`, Anzahl behaltener Buchungen je Grund).
    Behalten wird immer, woran irgendetwas in der App haengt: im Zweifel bleibt eine Buchung."""
    belege_an = {(l["ziel_typ"], l["ziel_id"]) for l in c.execute("SELECT ziel_typ, ziel_id FROM beleg_link")}
    refs = [r["referenz"].strip().lower() for r in c.execute(
        "SELECT referenz FROM nk_kostenpos WHERE LENGTH(TRIM(COALESCE(referenz,''))) >= 4")]
    mieter = c.execute("SELECT name, iban FROM mieter").fetchall()
    ibans = {re.sub(r"\s", "", m["iban"]).upper(): m["name"] for m in mieter if m["iban"]}
    namen = []
    for m in mieter:
        worte = [w for w in re.findall(r"[\w'-]+", re.sub(r"\([^)]*\)|\d+", " ", m["name"] or "").lower()) if len(w) > 2]
        if len(worte) >= 2:
            namen.append((set(worte[:2]), m["name"]))
    strassen = set()
    for l in c.execute("SELECT name, adresse FROM liegenschaft"):
        for text in (l["name"], (l["adresse"] or "").split(",")[0]):
            wort = re.split(r"\s*\d|\s+-", (text or "").strip().lower())[0].strip()
            wort = re.sub(r"(stra(?:ß|ss)e|str\.?)$", "", wort).strip()
            if len(wort) >= 5:
                strassen.add(wort)

    behalten: dict[str, int] = {}
    gruppen: dict[str, dict] = {}

    def pruefe(z, art, grund):
        if grund:
            behalten[grund] = behalten.get(grund, 0) + 1
            return
        name = (z["name"] or "").strip()
        key = hashlib.sha256(f"{art}|{name.casefold()}".encode()).hexdigest()[:12]
        g_ = gruppen.setdefault(key, {"key": key, "art": art, "name": name or "(ohne Namen)", "n": 0, "summe": 0.0,
                                      "letzte": "", "zweck": "", "hinweis": "", "ids": [], "hashes": []})
        g_["n"] += 1
        g_["summe"] += z["betrag"] or 0
        g_["ids"].append(z["id"])
        if z["hash"]:
            g_["hashes"].append(z["hash"])
        if (z["buchungsdatum"] or "") >= g_["letzte"]:
            g_["letzte"], g_["zweck"] = z["buchungsdatum"] or "", (z["zweck"] or "")[:90]
        if not g_["hinweis"]:
            text = f"{name} {z['zweck'] or ''}".lower()
            worte = set(re.findall(r"[\w'-]+", text))
            treffer = ibans.get(re.sub(r"\s", "", z["iban"] or "").upper()) or next(
                (n for w, n in namen if w <= worte), None)
            if treffer:
                g_["hinweis"] = f"Mieter {nnvn(treffer)}"
            elif any(s_ in text for s_ in strassen):
                g_["hinweis"] = "nennt eine deiner Liegenschaften"
            elif (wort := _HAUS_WORTE.search(text)):
                g_["hinweis"] = f"klingt nach Haus („{wort.group(0)}“)"

    for z in c.execute("SELECT * FROM zahlung WHERE COALESCE(buchungsdatum,'') <= ?", (bis,)):
        pruefe(z, "ein", "Einem Mieter zugeordnet" if z["mieter_id"] else
               "Kaution oder Nebenkosten-Nachzahlung" if z["ist_kaution"] or z["ist_nk_abrechnung"] else
               "Von Hand erfasst" if (z["hash"] or "").startswith("manuell-") else
               "Teil einer aufgeteilten Zahlung" if re.search(r"\(Teil \d+/\d+\)$", z["zweck"] or "") else
               "Mit Beleg verknüpft" if ("zahlung", z["id"]) in belege_an else
               "Von dir zum Behalten markiert" if z["behalten"] else "")
    for z in c.execute("SELECT * FROM ausgabe WHERE COALESCE(buchungsdatum,'') <= ?", (bis,)):
        suchtext = " ".join(str(z[k] or "") for k in
                            ("zweck", "name", "iban", "konto", "kundenreferenz", "mandatsreferenz")).lower()
        pruefe(z, "aus", "Mit Kategorie oder Liegenschaft (Anlage V)" if z["kategorie"] or z["liegenschaft"] or z["vv_notiz"] else
               "Mit Beleg verknüpft" if ("ausgabe", z["id"]) in belege_an else
               "Darlehensrate" if "Darl.-Leistung" in (z["zweck"] or "") else
               "Passt zu einer Nebenkosten-Position" if any(r_ in suchtext for r_ in refs) else
               "Von dir zum Behalten markiert" if z["behalten"] else "")
    liste = sorted(gruppen.values(), key=lambda g_: (not g_["hinweis"], -g_["n"], g_["name"].casefold()))
    return liste, behalten


def _auszug_dateien(c) -> list[Path]:
    """Abgelegte Kontoauszuege (nur Dateien im eigenen uploads-Ordner)."""
    ordner = ((DATA_DIR if LOCAL_ONLY else Path(__file__).parent) / "uploads").resolve()
    pfade = {Path(r["backup_pfad"]) for r in c.execute(
        "SELECT backup_pfad FROM import_log WHERE COALESCE(backup_pfad,'') <> ''")}
    return sorted(p for p in pfade if p.is_file() and p.resolve().parent == ordner)


@app.route("/zahlungen/abschliessen", methods=["GET", "POST"])
def kontoauszug_abschliessen():
    """Loescht alle Buchungen, an denen nichts haengt (meist private), und merkt sich nur ihren
    Fingerabdruck, damit sie beim naechsten Einlesen nicht zurueckkommen."""
    bis = (request.values.get("bis") or "")[:10]
    try:
        date.fromisoformat(bis)
    except ValueError:
        bis = date.today().isoformat()
    with db.conn() as c:
        gruppen, behalten = _abschluss_gruppen(c, bis)
        dateien = _auszug_dateien(c)
        n_gesperrt = c.execute("SELECT COUNT(*) FROM import_gesperrt WHERE grund = 'privat'").fetchone()[0]
        stand = hashlib.sha256("|".join(f"{g_['key']}:{g_['n']}" for g_ in gruppen).encode()).hexdigest()[:16]
        if request.method == "POST":
            zurueck = redirect(url_for("kontoauszug_abschliessen", bis=bis))
            if request.form.get("confirm") != "1":
                flash("Bitte zuerst die Sicherheitsabfrage bestätigen.", "err")
                return zurueck
            if request.form.get("stand") != stand:
                flash("Inzwischen haben sich die Buchungen geändert. Bitte sieh dir die Liste noch einmal an.", "err")
                return zurueck
            if not backup_db("auszug-abschliessen"):
                flash("Die Sicherung vor dem Löschen hat nicht geklappt. Es wurde nichts gelöscht.", "err")
                return zurueck
            halten = set(request.form.getlist("behalten"))
            c.execute("PRAGMA secure_delete = ON")
            n_weg = n_bleibt = 0
            for g_ in gruppen:
                tab = "zahlung" if g_["art"] == "ein" else "ausgabe"
                ids = [(i,) for i in g_["ids"]]
                if g_["key"] in halten:
                    c.executemany(f"UPDATE {tab} SET behalten = 1 WHERE id = ?", ids)
                    n_bleibt += g_["n"]
                    continue
                c.executemany("INSERT OR IGNORE INTO import_gesperrt (hash) VALUES (?)", [(h,) for h in g_["hashes"]])
                c.executemany(f"DELETE FROM {tab} WHERE id = ?", ids)
                n_weg += g_["n"]
            c.commit()
            n_dat = 0
            if request.form.get("dateien") == "1":
                for p in dateien:
                    try:
                        p.unlink()
                        n_dat += 1
                    except OSError:
                        flash(f"Der abgelegte Kontoauszug {p.name} ließ sich nicht löschen.", "err")
            flash(f"Abgeschlossen: {n_weg} Buchungen gelöscht, {n_bleibt} zusätzlich behalten"
                  + (f", {n_dat} abgelegte Kontoauszüge entfernt" if n_dat else "")
                  + ". Vorher wurde eine Sicherung angelegt.", "ok")
            return redirect(url_for("zahlungen"))
    return render_template("kontoauszug_abschliessen.html", gruppen=gruppen, behalten=behalten, bis=bis,
                           n_dateien=len(dateien), n_gesperrt=n_gesperrt, stand=stand,
                           n_gesamt=sum(g_["n"] for g_ in gruppen), heute=date.today().isoformat())


@app.route("/zahlungen/wieder-zulassen", methods=["POST"])
def import_wieder_zulassen():
    """Geloeschte Buchungen duerfen beim naechsten Einlesen wieder herein."""
    with db.conn() as c:
        n = c.execute("DELETE FROM import_gesperrt WHERE grund = 'privat'").rowcount
    flash(f"{n} gelöschte Buchungen sind wieder zugelassen. Lies jetzt den Kontoauszug noch einmal ein.", "ok")
    return redirect(url_for("upload"))


# ---------- Absender (Mieter aus CSV anlegen) ----------

@app.route("/absender")
def absender():
    """Eindeutige Auftraggeber aus den importierten Zahlungen, nach „unzugeordnet" gefiltert."""
    nur_offen = request.args.get("filter", "offen") == "offen"

    # Outbank exportiert alle Konten in eine Datei — Filter auf ein eigenes Konto,
    # Auswahl in der Session merken (bleibt zwischen Besuchen erhalten).
    if "konto" in request.args:
        wahl = request.args.get("konto", "")
        if wahl:
            session["import_konto"] = wahl
        else:
            session.pop("import_konto", None)
    konto_wahl = session.get("import_konto", "")

    with db.conn() as c:
        konten = [dict(r) for r in c.execute("""
            SELECT COALESCE(konto, '') AS konto, COUNT(*) AS n, MAX(buchungsdatum) AS letzte
            FROM zahlung
            GROUP BY COALESCE(konto, '')
            ORDER BY n DESC
        """).fetchall()]
        for k in konten:
            k["kurz"] = ("…" + k["konto"][-4:]) if k["konto"] else "(ohne Konto)"
        if konto_wahl and konto_wahl not in {k["konto"] for k in konten}:
            konto_wahl = ""
            session.pop("import_konto", None)

        params = []
        where = ""
        if konto_wahl:
            where = " WHERE COALESCE(z.konto, '') = ? "
            params.append(konto_wahl)

        sql = f"""
            SELECT
                COALESCE(z.name, '') AS name,
                COALESCE(z.iban, '') AS iban,
                COUNT(*) AS n_buchungen,
                SUM(z.betrag) AS summe,
                MIN(z.buchungsdatum) AS erste,
                MAX(z.buchungsdatum) AS letzte,
                SUM(CASE WHEN z.mieter_id IS NULL THEN 1 ELSE 0 END) AS n_offen,
                MAX(z.mieter_id) AS bsp_mieter_id
            FROM zahlung z
            {where}
            GROUP BY COALESCE(z.name, ''), COALESCE(z.iban, '')
        """
        if nur_offen:
            sql += " HAVING n_offen > 0"
        sql += " ORDER BY letzte DESC, n_buchungen DESC, name"
        rows = [dict(r) for r in c.execute(sql, params).fetchall()]

        mieter_ids = {r["bsp_mieter_id"] for r in rows if r["bsp_mieter_id"]}
        mname = {}
        if mieter_ids:
            placeholders = ",".join("?" * len(mieter_ids))
            for r in c.execute(
                f"SELECT id, name FROM mieter WHERE id IN ({placeholders})",
                tuple(mieter_ids)
            ):
                mname[r["id"]] = r["name"]
        for r in rows:
            r["bsp_mieter_name"] = mname.get(r["bsp_mieter_id"])
    return render_template("absender.html", absender=rows, nur_offen=nur_offen,
                           konten=konten, konto_wahl=konto_wahl)


# ---------- Zahlungen ----------

@app.route("/zahlungen")
def zahlungen():
    mieter_filter = request.args.get("mieter_id", "", type=str).strip()
    # Standard: Arbeitsliste = offene (unbestaetigte) Buchungen. Bei Mieter-Filter
    # dagegen die volle Historie dieses Mieters.
    filter_param = request.args.get("filter", "alle" if mieter_filter else "offen")
    # Zeitraum: standardmaessig nur die letzten 3 Monate; "alle" zeigt alles.
    zeitraum = request.args.get("zeitraum", "3m")
    if mieter_filter:
        zeitraum = "alle"

    # Konto-Filter (Outbank exportiert alle Konten in eine Datei) — Auswahl in der
    # Session merken, geteilt mit der Absender-Seite.
    if "konto" in request.args:
        wahl = request.args.get("konto", "")
        if wahl:
            session["import_konto"] = wahl
        else:
            session.pop("import_konto", None)
    konto_wahl = session.get("import_konto", "")

    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    with db.conn() as c:
        konten = [dict(r) for r in c.execute("""
            SELECT COALESCE(konto, '') AS konto, COUNT(*) AS n
            FROM zahlung GROUP BY COALESCE(konto, '') ORDER BY n DESC
        """).fetchall()]
        for k in konten:
            k["kurz"] = ("…" + k["konto"][-4:]) if k["konto"] else "(ohne Konto)"
        if konto_wahl and konto_wahl not in {k["konto"] for k in konten}:
            konto_wahl = ""
            session.pop("import_konto", None)

        params = []
        where = []
        if filter_param == "offen":
            where.append("z.bestaetigt = 0")
        if mieter_filter:
            where.append("z.mieter_id = ?")
            params.append(int(mieter_filter))
        if konto_wahl:
            where.append("COALESCE(z.konto, '') = ?")
            params.append(konto_wahl)
        if zeitraum != "alle":
            heute = date.today()
            mm, yy = heute.month - 2, heute.year   # aktueller + 2 vorige = 3 Monate
            while mm <= 0:
                mm += 12
                yy -= 1
            where.append("z.buchungsdatum >= ?")
            params.append(f"{yy:04d}-{mm:02d}-01")
        if lg_sql and filter_param != "offen":
            # Nur Zahlungen von Mietern der sichtbaren Liegenschaften (offene
            # bleiben sichtbar, wenn filter=offen — sonst gibt es /absender).
            where.append(lg_sql[len(" AND "):])
            params += lg_p
        sql = """
            SELECT z.*, m.name AS mieter_name
            FROM zahlung z LEFT JOIN mieter m ON z.mieter_id = m.id
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY z.buchungsdatum DESC, z.id DESC LIMIT 500"
        zs = c.execute(sql, params).fetchall()

        # Zahl der offenen (unbestaetigten) Buchungen fuer den Badge am Filter —
        # im aktuellen Zeitraum und Konto, damit der Badge zur sichtbaren Liste passt.
        offen_sql = "SELECT COUNT(*) AS n FROM zahlung z WHERE z.bestaetigt = 0"
        offen_p = []
        if konto_wahl:
            offen_sql += " AND COALESCE(z.konto, '') = ?"
            offen_p.append(konto_wahl)
        if zeitraum != "alle":
            offen_sql += " AND z.buchungsdatum >= ?"
            offen_p.append(f"{yy:04d}-{mm:02d}-01")
        offen_n = c.execute(offen_sql, offen_p).fetchone()["n"]

        m_sql, m_p = _lg_bedingung_id("liegenschaft_id")
        mieter = c.execute(
            f"SELECT id, name FROM mieter WHERE 1=1{m_sql}", m_p
        ).fetchall()
        mieter = _nach_nachname(mieter)
        nk_vorschlaege = _nk_vorschlaege(c)
    return render_template("zahlungen.html", zahlungen=zs, mieter=mieter,
                           filter=filter_param, mieter_filter=mieter_filter,
                           zeitraum=zeitraum, konten=konten, konto_wahl=konto_wahl,
                           offen_n=offen_n, nk_vorschlaege=nk_vorschlaege,
                           today=date.today().isoformat())


def monat_norm(wert):
    """Monatsangabe aus Formularen auf JJJJ-MM bringen. Browser ohne Monatsfeld (aeltere
    Safari) liefern Freitext: "06-2026", "6/2026", "06.2026" wurden frueher ungeprueft
    gespeichert, die Zahlung zaehlte dann in keinem Monat. Leer -> None, unlesbar -> ValueError."""
    s = (wert or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})", s) or None
    if m:
        j, mo = int(m[1]), int(m[2])
    else:
        m = re.fullmatch(r"(\d{1,2})[-/.](\d{4})", s)
        if not m:
            raise ValueError(s)
        mo, j = int(m[1]), int(m[2])
    if not (1 <= mo <= 12 and 1990 <= j <= 2100):
        raise ValueError(s)
    return f"{j:04d}-{mo:02d}"


@app.route("/zahlung/manuell", methods=["POST"])
def zahlung_manuell():
    f = request.form
    buchungsdatum = f.get("buchungsdatum") or None
    betrag = f.get("betrag", "").replace(",", ".").strip()
    mieter_id = f.get("mieter_id") or None
    try:
        monat = monat_norm(f.get("monat"))
    except ValueError:
        flash("Monat bitte als JJJJ-MM angeben, zum Beispiel 2026-06.", "err")
        return redirect(url_for("zahlungen"))
    zweck = clean_str(f.get("zweck"))
    ist_kaution = 1 if f.get("ist_kaution") else 0
    ist_nk = 1 if f.get("ist_nk_abrechnung") else 0
    try:
        betrag = float(betrag)
    except ValueError:
        flash("Ungültiger Betrag.", "err")
        return redirect(url_for("zahlungen"))
    import hashlib, json
    raw = json.dumps([buchungsdatum, betrag, mieter_id, monat, zweck], ensure_ascii=False)
    h = "manuell-" + hashlib.md5(raw.encode()).hexdigest()
    with db.conn() as c:
        try:
            c.execute("""
                INSERT INTO zahlung (buchungsdatum, betrag, zweck, mieter_id, zugeordnet_monat,
                                     manuell_zugeordnet, ist_kaution, ist_nk_abrechnung, hash,
                                     bestaetigt, bestaetigt_am)
                VALUES (?,?,?,?,?,1,?,?,?,1,CURRENT_TIMESTAMP)
            """, (buchungsdatum, betrag, zweck,
                  int(mieter_id) if mieter_id else None,
                  monat, ist_kaution, ist_nk, h))
            flash(f"Zahlung über {betrag:.2f} € manuell erfasst.", "ok")
        except Exception:
            flash("Zahlung konnte nicht gespeichert werden (Duplikat?).", "err")
    return redirect(url_for("zahlungen"))


def _nk_vorschlaege(c):
    """Zahlungen, die auf den Cent einer Nachzahlung aus der NK-Abrechnung desselben Mieters
    entsprechen, aber noch als Miete zaehlen. Nur Vorschlaege, der Nutzer bestaetigt.
    Je Abrechnung hoechstens eine Zahlung, aus den 24 Monaten nach Ende des Zeitraums;
    Betraege in Hoehe der Monatsmiete bleiben aussen vor (nicht zu unterscheiden)."""
    lg_sql, lg_p = _lg_bedingung_id("m.liegenschaft_id")
    posten = c.execute(
        "SELECT a.id, a.mieter_id, a.saldo, j.jahr, j.zeitraum_bis, m.name AS mieter_name "
        "FROM nk_abrechnung a JOIN nk_jahr j ON j.id=a.nk_jahr_id JOIN mieter m ON m.id=a.mieter_id "
        f"WHERE a.saldo < -0.01{lg_sql} ORDER BY j.jahr DESC, nachname(m.name)", lg_p).fetchall()
    treffer, vergeben = [], set()
    for a in posten:
        ende = str(a["zeitraum_bis"] or f"{a['jahr']}-12-31")[:10]
        bis = f"{int(ende[:4]) + 2}{ende[4:]}"
        zs = c.execute(
            "SELECT id, buchungsdatum, betrag, zweck, zugeordnet_monat, ist_nk_abrechnung FROM zahlung "
            "WHERE mieter_id=? AND COALESCE(ist_kaution,0)=0 AND ABS(betrag + ?) < 0.005 "
            "AND buchungsdatum > ? AND buchungsdatum <= ? ORDER BY buchungsdatum, id",
            (a["mieter_id"], a["saldo"], ende, bis)).fetchall()
        if any(z["ist_nk_abrechnung"] and z["id"] not in vergeben for z in zs):
            vergeben.add(next(z["id"] for z in zs if z["ist_nk_abrechnung"] and z["id"] not in vergeben))
            continue   # Nachzahlung ist schon markiert eingegangen
        konds = c.execute("SELECT * FROM kondition WHERE mieter_id=?", (a["mieter_id"],)).fetchall()

        def _wie_miete(z):
            k = kondition_fuer_monat(konds, z["zugeordnet_monat"] or str(z["buchungsdatum"])[:7])
            return bool(k) and abs(sum(k[f] or 0 for f in ("kaltmiete", "nk_vorauszahlung", "hk_vorauszahlung"))
                                   - z["betrag"]) < 0.005
        frei = [z for z in zs if z["id"] not in vergeben and not _wie_miete(z)]
        if not frei:
            continue
        # Bei mehreren gleichen Betraegen gewinnt ein passender Verwendungszweck, sonst die frueheste.
        z = min(frei, key=lambda x: not re.search(r"nebenk|abrechn|nachzahl", x["zweck"] or "", re.I))
        vergeben.add(z["id"])
        treffer.append({"zid": z["id"], "abrechnung_id": a["id"], "jahr": a["jahr"],
                        "mieter_id": a["mieter_id"], "mieter_name": a["mieter_name"],
                        "buchungsdatum": z["buchungsdatum"], "betrag": z["betrag"],
                        "zweck": z["zweck"], "monat": z["zugeordnet_monat"]})
    return treffer


@app.route("/zahlungen/nk-vorschlaege", methods=["POST"])
def nk_vorschlaege_uebernehmen():
    """Markiert die angehakten Vorschlaege als NK-Zahlung und hakt genau die passende Abrechnung ab."""
    gewaehlt = set(request.form.getlist("zid"))
    with db.conn() as c:
        passend = [v for v in _nk_vorschlaege(c) if str(v["zid"]) in gewaehlt]
        for v in passend:
            c.execute("UPDATE zahlung SET ist_nk_abrechnung=1, bestaetigt=1, "
                      "bestaetigt_am=COALESCE(bestaetigt_am, CURRENT_TIMESTAMP) WHERE id=?", (v["zid"],))
            c.execute("UPDATE nk_abrechnung SET bezahlt=1, bezahlt_am=? WHERE id=? AND COALESCE(bezahlt,0)=0",
                      (v["buchungsdatum"], v["abrechnung_id"]))
    if passend:
        flash(f"{len(passend)} Zahlung(en) als NK-Nachzahlung markiert. Sie zählen nicht mehr als Miete.", "ok")
    else:
        flash("Nichts ausgewählt.", "err")
    return redirect(url_for("zahlungen"))


def _nk_auto_abhaken(c, mieter_id):
    """Hakt offene NK-Nachzahlungen eines Mieters automatisch ab, sobald die ihm
    zugeordneten, als NK markierten Zahlungen den offenen Betrag decken. Nur
    Nachzahlungen (saldo<0); Guthaben-Auszahlungen bleiben manuell. Gibt die
    Jahre der abgehakten Posten zurueck (fuer eine Meldung)."""
    if not mieter_id:
        return []
    row = c.execute("SELECT COALESCE(SUM(betrag),0) AS s FROM zahlung "
                    "WHERE mieter_id=? AND ist_nk_abrechnung=1", (mieter_id,)).fetchone()
    verfuegbar = round(row["s"] or 0, 2)
    offen = c.execute(
        "SELECT a.id, a.saldo, j.jahr FROM nk_abrechnung a JOIN nk_jahr j ON j.id=a.nk_jahr_id "
        "WHERE a.mieter_id=? AND a.bezahlt=0 AND a.saldo < -0.01 ORDER BY j.jahr",
        (mieter_id,)).fetchall()
    abgehakt = []
    for o in offen:
        faellig = round(-o["saldo"], 2)
        if verfuegbar + 0.01 >= faellig:
            c.execute("UPDATE nk_abrechnung SET bezahlt=1, bezahlt_am=? WHERE id=?",
                      (date.today().isoformat(), o["id"]))
            verfuegbar = round(verfuegbar - faellig, 2)
            abgehakt.append(o["jahr"])
    return abgehakt


@app.route("/zahlung/<int:zid>/zuordnen", methods=["POST"])
def zahlung_zuordnen(zid):
    f = request.form
    mieter_id = f.get("mieter_id") or None
    try:
        monat = monat_norm(f.get("monat"))
    except ValueError:
        flash("Monat bitte als JJJJ-MM angeben, zum Beispiel 2026-06.", "err")
        return redirect(request.referrer or url_for("zahlungen"))
    with db.conn() as c:
        if mieter_id:
            # Mieter gewaehlt -> zugeordnet UND bestaetigt (ein Schritt).
            c.execute("""
                UPDATE zahlung SET mieter_id=?, zugeordnet_monat=?, manuell_zugeordnet=1,
                       bestaetigt=1, bestaetigt_am=CURRENT_TIMESTAMP WHERE id=?
            """, (int(mieter_id), monat, zid))
        else:
            # "— nicht zugeordnet —" -> Zuordnung weg, Bestaetigung weg (zurueck in die Liste).
            c.execute("""
                UPDATE zahlung SET mieter_id=NULL, zugeordnet_monat=?, manuell_zugeordnet=1,
                       bestaetigt=0, bestaetigt_am=NULL WHERE id=?
            """, (monat, zid))
        z = c.execute("SELECT mieter_id, ist_nk_abrechnung FROM zahlung WHERE id=?", (zid,)).fetchone()
        if z and z["mieter_id"] and z["ist_nk_abrechnung"]:
            jahre = _nk_auto_abhaken(c, z["mieter_id"])
            if jahre:
                flash("NK-Nachzahlung " + ", ".join(str(j) for j in jahre)
                      + " automatisch als erhalten markiert.", "ok")
    return redirect(request.referrer or url_for("zahlungen"))


@app.route("/zahlung/<int:zid>/bestaetigen", methods=["POST"])
def zahlung_bestaetigen(zid):
    """Buchung ohne Aenderung als geprueft bestaetigen (Auto-Treffer oder Buchung
    ohne Mieter, z. B. Rueckzahlung/Gebuehr). Verschwindet aus der Arbeitsliste."""
    with db.conn() as c:
        c.execute("UPDATE zahlung SET bestaetigt=1, bestaetigt_am=CURRENT_TIMESTAMP WHERE id=?", (zid,))
        z = c.execute("SELECT mieter_id, ist_nk_abrechnung FROM zahlung WHERE id=?", (zid,)).fetchone()
        if z and z["mieter_id"] and z["ist_nk_abrechnung"]:
            _nk_auto_abhaken(c, z["mieter_id"])
    return redirect(request.referrer or url_for("zahlungen"))


@app.route("/zahlung/<int:zid>/reaktivieren", methods=["POST"])
def zahlung_reaktivieren(zid):
    """Bestaetigung aufheben — Buchung kommt zurueck in die Arbeitsliste, z. B.
    nach einer versehentlich falschen Zuordnung."""
    with db.conn() as c:
        c.execute("UPDATE zahlung SET bestaetigt=0, bestaetigt_am=NULL WHERE id=?", (zid,))
    flash("Buchung reaktiviert — steht wieder zur Zuordnung in der Arbeitsliste.", "ok")
    return redirect(request.referrer or url_for("zahlungen"))


@app.route("/zahlung/<int:zid>/nk_toggle", methods=["POST"])
def zahlung_nk_toggle(zid):
    """Markiert/entmarkiert eine Zahlung als NK-Abrechnung (fließt nicht in Mietzahlungen)."""
    with db.conn() as c:
        aktuell = c.execute("SELECT ist_nk_abrechnung, mieter_id FROM zahlung WHERE id=?", (zid,)).fetchone()
        if aktuell:
            neu = 0 if aktuell["ist_nk_abrechnung"] else 1
            c.execute("UPDATE zahlung SET ist_nk_abrechnung=? WHERE id=?", (neu, zid))
            flash("Als NK-Abrechnung markiert." if neu else "NK-Markierung entfernt.", "ok")
            if neu and aktuell["mieter_id"]:
                jahre = _nk_auto_abhaken(c, aktuell["mieter_id"])
                if jahre:
                    flash("NK-Nachzahlung " + ", ".join(str(j) for j in jahre)
                          + " automatisch als erhalten markiert.", "ok")
    return redirect(request.referrer or url_for("zahlungen"))


@app.route("/zahlung/<int:zid>/kaution_toggle", methods=["POST"])
def zahlung_kaution_toggle(zid):
    """Markiert/entmarkiert eine Zahlung als Kaution (zaehlt dann nicht als Miete)."""
    with db.conn() as c:
        aktuell = c.execute("SELECT ist_kaution FROM zahlung WHERE id=?", (zid,)).fetchone()
        if aktuell:
            neu = 0 if aktuell["ist_kaution"] else 1
            c.execute("UPDATE zahlung SET ist_kaution=? WHERE id=?", (neu, zid))
            flash("Als Kaution markiert." if neu else "Kaution-Markierung entfernt.", "ok")
    return redirect(request.referrer or url_for("zahlungen"))


@app.route("/zahlung/<int:zid>/loeschen", methods=["POST"])
def zahlung_loeschen(zid):
    with db.conn() as c:
        c.execute("DELETE FROM zahlung WHERE id=?", (zid,))
    flash("Zahlung gelöscht.", "ok")
    return redirect(request.referrer or url_for("zahlungen"))


@app.route("/zahlung/<int:zid>/aufteilen", methods=["GET", "POST"])
def zahlung_aufteilen(zid):
    """Zerlegt eine (kombinierte) Zahlung in mehrere Teile, z.B. Miete + Kaution.
    Die Teile muessen in der Summe dem Originalbetrag entsprechen. Original wird
    ersetzt; Mieter-Zuordnung und Buchungsdaten werden auf die Teile uebernommen."""
    import hashlib
    with db.conn() as c:
        z = c.execute("SELECT * FROM zahlung WHERE id=?", (zid,)).fetchone()
        if not z:
            abort(404)
        if request.method == "POST":
            betraege = request.form.getlist("betrag")
            monate = request.form.getlist("monat")
            kautionen = request.form.getlist("kaution")  # Werte = Zeilenindex
            kaution_set = set(kautionen)
            teile = []
            for i, b in enumerate(betraege):
                b = (b or "").strip().replace(",", ".")
                if not b:
                    continue
                try:
                    betrag = round(float(b), 2)
                except ValueError:
                    flash("Ungültiger Betrag in einer Teil-Zeile.", "err")
                    return redirect(url_for("zahlung_aufteilen", zid=zid))
                if betrag <= 0:
                    continue
                teile.append({
                    "betrag": betrag,
                    "monat": (monate[i].strip() if i < len(monate) and monate[i].strip() else None),
                    "kaution": 1 if str(i) in kaution_set else 0,
                })
            if len(teile) < 2:
                flash("Bitte mindestens zwei Teile mit Betrag angeben.", "err")
                return redirect(url_for("zahlung_aufteilen", zid=zid))
            summe = round(sum(t["betrag"] for t in teile), 2)
            if abs(summe - (z["betrag"] or 0)) > 0.01:
                flash(f"Die Summe der Teile ({summe:.2f} €) muss dem Originalbetrag "
                      f"({(z['betrag'] or 0):.2f} €) entsprechen.", "err")
                return redirect(url_for("zahlung_aufteilen", zid=zid))
            for i, t in enumerate(teile):
                h = hashlib.md5(
                    f"split-{zid}-{i}-{t['betrag']}-{t['monat']}-{t['kaution']}".encode()
                ).hexdigest()
                c.execute("""
                    INSERT INTO zahlung
                        (buchungsdatum, valuta, betrag, waehrung, name, iban, bic, zweck,
                         konto, hash, mieter_id, zugeordnet_monat, manuell_zugeordnet,
                         ist_kaution, ist_nk_abrechnung, import_batch)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,0,?)
                """, (z["buchungsdatum"], z["valuta"], t["betrag"], z["waehrung"],
                      z["name"], z["iban"], z["bic"],
                      f"{(z['zweck'] or '').strip()} (Teil {i + 1}/{len(teile)})",
                      z["konto"], h, z["mieter_id"], t["monat"], t["kaution"],
                      z["import_batch"]))
            c.execute("DELETE FROM zahlung WHERE id=?", (zid,))
            # sonst kaeme das Original beim naechsten Einlesen zusaetzlich zu den Teilen zurueck
            if z["hash"]:
                c.execute("INSERT OR REPLACE INTO import_gesperrt (hash, grund, import_batch) VALUES (?, 'aufgeteilt', ?)",
                          (z["hash"], z["import_batch"]))
            flash(f"Zahlung in {len(teile)} Teile aufgeteilt.", "ok")
            return redirect(url_for("zahlungen"))
        # Felder in einfache Werte lesen, solange die Verbindung offen ist
        zdict = {"id": z["id"], "betrag": z["betrag"] or 0, "name": z["name"],
                 "zweck": z["zweck"], "buchungsdatum": z["buchungsdatum"]}
    return render_template("zahlung_aufteilen.html", zahlung=zdict)


@app.route("/rematch", methods=["POST"])
def rematch():
    """Versucht für alle nicht-manuell zugeordneten Zahlungen erneut Auto-Match."""
    n = 0
    with db.conn() as c:
        rows = c.execute("""
            SELECT id, name, iban, betrag, buchungsdatum FROM zahlung
            WHERE mieter_id IS NULL AND manuell_zugeordnet = 0
        """).fetchall()
        for r in rows:
            mid = auto_match_mieter(c, r["name"], r["iban"], r["betrag"], r["buchungsdatum"])
            if mid:
                c.execute("UPDATE zahlung SET mieter_id=? WHERE id=?", (mid, r["id"]))
                n += 1
    flash(f"{n} Zahlungen automatisch zugeordnet.", "ok")
    return redirect(url_for("zahlungen"))


# ---------- Nachzahlung verteilen ----------

def _defizit_monate(c, mieter_id: int) -> list[dict]:
    """Gibt alle Monate zurück in denen soll > ist (chronologisch, bis heute)."""
    m = c.execute("SELECT * FROM mieter WHERE id=?", (mieter_id,)).fetchone()
    if not m or not m["mietbeginn"]:
        return []
    konds = [dict(k) for k in c.execute(
        "SELECT * FROM kondition WHERE mieter_id=? ORDER BY gueltig_ab", (mieter_id,)
    ).fetchall()]
    zahlungen = c.execute(
        "SELECT zugeordnet_monat, SUM(betrag) AS ist FROM zahlung "
        "WHERE mieter_id=? AND ist_kaution=0 AND ist_nk_abrechnung=0 AND zugeordnet_monat IS NOT NULL "
        "GROUP BY zugeordnet_monat", (mieter_id,)
    ).fetchall()
    ist_by_monat = {z["zugeordnet_monat"]: z["ist"] for z in zahlungen}

    start = parse_month_to_date(m["mietbeginn"][:7])
    heute = date.today()
    ende = date(heute.year, heute.month, 1)

    result = []
    for ym in month_iter(start, ende):
        if not mieter_aktiv_im_monat(m, ym):
            continue
        kond = kondition_fuer_monat(konds, ym)
        if not kond:
            continue
        soll = (kond["kaltmiete"] or 0) + (kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)
        ist = ist_by_monat.get(ym, 0.0)
        if ist < soll - 0.01:
            result.append({"monat": ym, "soll": soll, "ist": ist, "defizit": round(soll - ist, 2)})
    return result


@app.route("/mieter/<int:mieter_id>/nachzahlung", methods=["POST"])
def nachzahlung_verteilen(mieter_id):
    f = request.form
    betrag = round(float(f.get("betrag") or 0), 2)
    buchungsdatum = f.get("buchungsdatum") or date.today().isoformat()
    zweck = f.get("zweck") or "Nachzahlung"
    back = f.get("back") or ""

    if betrag <= 0:
        flash("Betrag muss größer als 0 sein.", "err")
        return redirect(url_for("mieter_edit", mieter_id=mieter_id) + (f"?back={back}" if back else ""))

    with db.conn() as c:
        m = c.execute("SELECT * FROM mieter WHERE id=?", (mieter_id,)).fetchone()
        defizite = _defizit_monate(c, mieter_id)

        rest = betrag
        splits = []
        for d in defizite:
            if rest <= 0.01:
                break
            teilbetrag = round(min(rest, d["defizit"]), 2)
            splits.append((d["monat"], teilbetrag))
            rest = round(rest - teilbetrag, 2)

        # Restbetrag (falls mehr als alle Defizite) → aktuellen Monat
        if rest > 0.01:
            ym_heute = date.today().strftime("%Y-%m")
            splits.append((ym_heute, rest))

        import hashlib
        for monat, teil in splits:
            h = hashlib.md5(f"nz-{mieter_id}-{monat}-{buchungsdatum}-{teil}".encode()).hexdigest()
            c.execute("""
                INSERT OR IGNORE INTO zahlung
                    (buchungsdatum, betrag, name, zweck, mieter_id, zugeordnet_monat, manuell_zugeordnet, hash)
                VALUES (?,?,?,?,?,?,1,?)
            """, (buchungsdatum, teil, m["name"], f"{zweck} ({monat})", mieter_id, monat, h))

    n = len(splits)
    flash(f"Nachzahlung {betrag:.2f} € auf {n} Monat(e) verteilt.", "ok")
    if back:
        return redirect(url_for("liegenschaft_edit", lg_id=back))
    return redirect(url_for("mieter_edit", mieter_id=mieter_id))


# ---------- Vorauszahlungs-/Zahlungsverlauf pro Mieter & Jahr ----------

def _zahlungsverlauf(c, mieter_id: int, jahr: int) -> dict:
    """Monatliche Soll/Ist-Uebersicht fuer einen Mieter in einem Jahr.
    Soll = Kaltmiete + NK-Vorauszahlung + HK-Vorauszahlung aus der im Monat
    gueltigen Kondition; Ist = Summe der zugeordneten Zahlungen (ohne Kaution
    und ohne NK-Abrechnungs-Ausgleich)."""
    m = c.execute("SELECT * FROM mieter WHERE id=?", (mieter_id,)).fetchone()
    konds = c.execute(
        "SELECT * FROM kondition WHERE mieter_id=? ORDER BY gueltig_ab", (mieter_id,)
    ).fetchall()
    zrows = c.execute(
        "SELECT zugeordnet_monat, SUM(betrag) AS ist FROM zahlung "
        "WHERE mieter_id=? AND ist_kaution=0 AND ist_nk_abrechnung=0 "
        "AND zugeordnet_monat LIKE ? GROUP BY zugeordnet_monat",
        (mieter_id, f"{jahr:04d}-%"),
    ).fetchall()
    ist_by_monat = {z["zugeordnet_monat"]: (z["ist"] or 0.0) for z in zrows}

    zeilen = []
    s = {"kalt": 0.0, "nk": 0.0, "hk": 0.0, "soll": 0.0, "ist": 0.0}
    for mo in range(1, 13):
        ym = f"{jahr:04d}-{mo:02d}"
        kond = kondition_fuer_monat(konds, ym) if (m and mieter_aktiv_im_monat(m, ym)) else None
        kalt = (kond["kaltmiete"] or 0) if kond else 0
        nk = (kond["nk_vorauszahlung"] or 0) if kond else 0
        hk = (kond["hk_vorauszahlung"] or 0) if kond else 0
        soll = kalt + nk + hk
        ist = ist_by_monat.get(ym, 0.0)
        zeilen.append({
            "ym": ym, "monat": mo, "aktiv": kond is not None,
            "kalt": kalt, "nk": nk, "hk": hk, "soll": soll,
            "ist": ist, "diff": round(ist - soll, 2),
        })
        if kond:
            s["kalt"] += kalt; s["nk"] += nk; s["hk"] += hk; s["soll"] += soll
        s["ist"] += ist
    s = {k: round(v, 2) for k, v in s.items()}
    s["diff"] = round(s["ist"] - s["soll"], 2)
    return {"mieter": m, "jahr": jahr, "zeilen": zeilen, "summe": s}


@app.route("/mieter/<int:mieter_id>/zahlungsverlauf")
def zahlungsverlauf(mieter_id):
    jahr = request.args.get("jahr", type=int) or date.today().year
    with db.conn() as c:
        m = c.execute("SELECT * FROM mieter WHERE id=?", (mieter_id,)).fetchone()
        if not m:
            abort(404)
        daten = _zahlungsverlauf(c, mieter_id, jahr)
    jahre_range = list(range(date.today().year - 4, date.today().year + 2))
    if jahr not in jahre_range:
        jahre_range = sorted(set(jahre_range + [jahr]))
    return render_template("zahlungsverlauf.html", jahre_range=jahre_range, **daten)


# ---------- NK-Abrechnung ----------

def _nk_vz_fuer_jahr(mieter, jahr: int, konds: list) -> tuple[float, float]:
    """Berechnet NK- und HK-Vorauszahlung für ein Jahr aus den Konditionen."""
    nk_vz = hk_vz = 0.0
    for month in range(1, 13):
        ym = f"{jahr:04d}-{month:02d}"
        if mieter_aktiv_im_monat(mieter, ym):
            k = kondition_fuer_monat(konds, ym)
            if k:
                nk_vz += k["nk_vorauszahlung"] or 0
                hk_vz += k["hk_vorauszahlung"] or 0
    return round(nk_vz, 2), round(hk_vz, 2)


def _vz_fuer_zeitraum(mieter, von_iso: str, bis_iso: str, konds: list) -> tuple[float, float]:
    """NK- und HK-Vorauszahlung laut Konditionen (Mietvertrag) fuer einen
    beliebigen Zeitraum — Summe ueber alle Monate, in denen das Mietverhaeltnis
    aktiv war. Dient als Vorschlagswert, nicht als feste Vorgabe."""
    try:
        s = date.fromisoformat(von_iso)
        e = date.fromisoformat(bis_iso)
    except (TypeError, ValueError):
        return 0.0, 0.0
    nk_vz = hk_vz = 0.0
    y, mth = s.year, s.month
    while (y, mth) <= (e.year, e.month):
        ym = f"{y:04d}-{mth:02d}"
        if mieter_aktiv_im_monat(mieter, ym):
            k = kondition_fuer_monat(konds, ym)
            if k:
                nk_vz += k["nk_vorauszahlung"] or 0
                hk_vz += k["hk_vorauszahlung"] or 0
        mth += 1
        if mth > 12:
            y, mth = y + 1, 1
    return round(nk_vz, 2), round(hk_vz, 2)


def _tage_im_zeitraum(mietbeginn, mietende, start_iso: str, ende_iso: str) -> int:
    """Anzahl Tage (inkl. Randtage), die ein Mietverhaeltnis den
    Abrechnungszeitraum [start, ende] beruehrt. Leeres Beginn/Ende = offen."""
    try:
        s = date.fromisoformat(start_iso)
        e = date.fromisoformat(ende_iso)
    except (TypeError, ValueError):
        return 0
    mb = date.fromisoformat(mietbeginn) if mietbeginn else s
    me = date.fromisoformat(mietende) if mietende else e
    von = max(s, mb)
    bis = min(e, me)
    return max(0, (bis - von).days + 1)


# Umlageschluessel je Kostenposition. Alle zeitbezogenen Schluessel werden mit
# den Miettagen im Abrechnungszeitraum gewichtet; "wert" ist ein absoluter
# Anteil (Zaehlerstand, Verbrauch, MEA) und wird nicht mit der Zeit gewichtet.
NK_SCHLUESSEL = {
    "qm":       {"label": "Wohnfläche",      "kurz": "m²"},
    "personen": {"label": "Personenzahl",    "kurz": "Pers."},
    "einheit":  {"label": "je Wohneinheit",  "kurz": "Einheit"},
    "wert":     {"label": "Eigener Wert (Zähler, Verbrauch, MEA)", "kurz": "Wert"},
}


def _zahl_kurz(x) -> str:
    """2.0 -> '2', 2.5 -> '2,5', None -> ''. Fuer Personen und Verteilerwerte."""
    if x is None:
        return ""
    x = float(x)
    return str(int(x)) if x.is_integer() else f"{x:.2f}".rstrip("0").replace(".", ",")


def _nk_schluessel(k) -> str:
    s = (k["schluessel"] if "schluessel" in k.keys() else None) or "qm"
    return s if s in NK_SCHLUESSEL else "qm"


def _nk_basis(c, nk_id: int, jahr: int):
    """Verteilungsbasis einer NK-Abrechnung: alle Mieter mit Flaeche, die im
    Abrechnungszeitraum belegt waren, plus Zeitraum (start_iso, ende_iso).

    WICHTIG: Die Basis (Nenner) umfasst ALLE Einheiten mit Flaeche, die im
    Zeitraum belegt waren — auch Mieter mit Inklusivmiete (nk_pflichtig=0).
    Abgerechnet werden aber nur die NK-pflichtigen. Der auf Inklusivmieter
    entfallende Anteil wird NICHT auf die uebrigen Mieter umgelegt, sondern
    bleibt beim Vermieter (rechtlich zwingend bei Brutto-/Inklusivmiete)."""
    jahr_row = c.execute(
        "SELECT liegenschaft, zeitraum_von, zeitraum_bis FROM nk_jahr WHERE id=?", (nk_id,)
    ).fetchone()
    # Freier Abrechnungszeitraum (Default Kalenderjahr, wenn nicht gesetzt)
    jahr_start = (jahr_row["zeitraum_von"] if jahr_row and jahr_row["zeitraum_von"] else f"{jahr}-01-01")
    jahr_ende = (jahr_row["zeitraum_bis"] if jahr_row and jahr_row["zeitraum_bis"] else f"{jahr}-12-31")
    liegenschaft = (jahr_row["liegenschaft"] or "") if jahr_row else ""
    sql = """SELECT * FROM mieter
             WHERE qm > 0{lg}
               AND (mietbeginn IS NULL OR mietbeginn <= ?)
               AND (mietende IS NULL OR mietende >= ?)"""
    if liegenschaft:
        basis_list = c.execute(sql.format(lg=" AND liegenschaft = ?"),
                               (liegenschaft, jahr_ende, jahr_start)).fetchall()
    else:
        basis_list = c.execute(sql.format(lg=""), (jahr_ende, jahr_start)).fetchall()
    return basis_list, jahr_start, jahr_ende


def _nk_vorjahr_personen(c, nk_id: int) -> dict:
    """Personenzahl je Mieter aus der juengsten frueheren Abrechnung derselben
    Liegenschaft (Vorschlag fuer die neue Abrechnung)."""
    j = c.execute("SELECT jahr, liegenschaft FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
    if not j:
        return {}
    rows = c.execute("""
        SELECT v.mieter_id, v.personen FROM nk_verteiler v
        JOIN nk_jahr nj ON nj.id = v.nk_jahr_id
        WHERE nj.liegenschaft = ? AND nj.jahr < ? AND v.personen IS NOT NULL
        ORDER BY nj.jahr ASC""", (j["liegenschaft"], j["jahr"])).fetchall()
    # aufsteigend sortiert -> der juengste Wert gewinnt
    return {r["mieter_id"]: r["personen"] for r in rows}


def _nk_berechnen(c, nk_id: int, jahr: int):
    """Berechnet NK-Anteile für alle Mieter und schreibt in nk_abrechnung.

    Jede Kostenposition wird nach ihrem eigenen Umlageschluessel verteilt
    (NK_SCHLUESSEL). Standard ist Flaeche×Zeit: Gewicht = qm × Tage der Mietzeit
    im Abrechnungszeitraum (BGH-konform bei unterjaehrigem Ein-/Auszug).
    Personen und Wohneinheit werden genauso mit den Tagen gewichtet."""
    kostenpos = c.execute(
        "SELECT * FROM nk_kostenpos WHERE nk_jahr_id=? ORDER BY sort_order, id", (nk_id,)
    ).fetchall()
    gesamt_kosten = sum(k["betrag_gesamt"] for k in kostenpos)
    basis_list, jahr_start, jahr_ende = _nk_basis(c, nk_id, jahr)

    # Gewichte je Schluessel und Mieter. Nenner = Summe ueber ALLE belegten
    # Einheiten (s. _nk_basis), damit der Inklusivmieter-Anteil beim Vermieter bleibt.
    tage = {m["id"]: _tage_im_zeitraum(m["mietbeginn"], m["mietende"], jahr_start, jahr_ende)
            for m in basis_list}
    verteiler = {r["mieter_id"]: r for r in c.execute(
        "SELECT mieter_id, personen, wert FROM nk_verteiler WHERE nk_jahr_id=?", (nk_id,))}

    def _vt(mid, feld):
        r = verteiler.get(mid)
        return (r[feld] or 0) if r else 0

    gewichte = {
        "qm":       {m["id"]: (m["qm"] or 0) * tage[m["id"]] for m in basis_list},
        "personen": {m["id"]: _vt(m["id"], "personen") * tage[m["id"]] for m in basis_list},
        "einheit":  {m["id"]: tage[m["id"]] for m in basis_list},
        "wert":     {m["id"]: _vt(m["id"], "wert") for m in basis_list},
    }
    summen = {s: sum(g.values()) for s, g in gewichte.items()}

    # Nur NK-pflichtige Mieter bekommen eine Abrechnung
    mieter_list = [m for m in basis_list if (m["nk_pflichtig"] if m["nk_pflichtig"] is not None else 1)]
    gesamt_qm = sum(m["qm"] for m in basis_list)
    c.execute("UPDATE nk_jahr SET gesamt_qm=?, gesamt_kosten=? WHERE id=?",
              (gesamt_qm, gesamt_kosten, nk_id))

    # Verwaiste Abrechnungszeilen entfernen (Mieter nicht mehr NK-pflichtig,
    # ausgezogen oder Zeitraum geaendert) — sonst bleiben veraltete Betraege stehen.
    behalten = [m["id"] for m in mieter_list]
    if behalten:
        ph = ",".join("?" * len(behalten))
        c.execute(f"DELETE FROM nk_abrechnung WHERE nk_jahr_id=? AND mieter_id NOT IN ({ph})",
                  [nk_id] + behalten)
    else:
        c.execute("DELETE FROM nk_abrechnung WHERE nk_jahr_id=?", (nk_id,))

    alle_konds = c.execute(
        "SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"
    ).fetchall()
    kond_by_mieter: dict[int, list] = {}
    for k in alle_konds:
        kond_by_mieter.setdefault(k["mieter_id"], []).append(dict(k))

    for m in mieter_list:
        detail = []
        roh_summe = 0.0
        for k in kostenpos:
            if not k["betrag_gesamt"]:
                continue
            s = _nk_schluessel(k)
            quote = (gewichte[s][m["id"]] / summen[s]) if summen[s] > 0 else 0
            roh = quote * k["betrag_gesamt"]
            roh_summe += roh
            detail.append({"kp_id": k["id"], "bezeichnung": k["bezeichnung"],
                           "schluessel": s, "quote": quote,
                           "betrag_gesamt": k["betrag_gesamt"],
                           "mieter_anteil": round(roh, 2),
                           "lohnanteil": (k["lohnanteil"] or 0),
                           "mieter_lohn": round(quote * (k["lohnanteil"] or 0), 2)})
        nk_anteil = round(roh_summe, 2)
        detail_json = json.dumps(detail)
        nk_vz, hk_vz = _nk_vz_fuer_jahr(m, jahr, kond_by_mieter.get(m["id"], []))
        # saldo: positiv = Guthaben (Mieter bekommt), negativ = Nachzahlung (Mieter zahlt)
        # techem wird bei Berechnung noch nicht berücksichtigt (0 als Default)
        existing = c.execute(
            "SELECT id, techem, bezahlt, bezahlt_am, notiz, nk_vz, hk_vz, vz_manuell "
            "FROM nk_abrechnung WHERE nk_jahr_id=? AND mieter_id=?",
            (nk_id, m["id"])
        ).fetchone()
        techem = existing["techem"] if existing else 0.0
        if existing and existing["vz_manuell"]:
            nk_vz, hk_vz = existing["nk_vz"] or 0.0, existing["hk_vz"] or 0.0
        saldo = round((nk_vz - nk_anteil) + techem, 2)
        if existing:
            c.execute("""
                UPDATE nk_abrechnung SET qm=?, nk_anteil=?, nk_vz=?, hk_vz=?, saldo=?, anteil_detail=?
                WHERE id=?
            """, (m["qm"], nk_anteil, nk_vz, hk_vz, saldo, detail_json, existing["id"]))
        else:
            c.execute("""
                INSERT INTO nk_abrechnung (nk_jahr_id, mieter_id, qm, nk_anteil, nk_vz, hk_vz, saldo, anteil_detail)
                VALUES (?,?,?,?,?,?,?,?)
            """, (nk_id, m["id"], m["qm"], nk_anteil, nk_vz, hk_vz, saldo, detail_json))


@app.route("/nk")
def nk_liste():
    lg_sql, lg_p = _lg_bedingung_id("j.liegenschaft_id")
    with db.conn() as c:
        jahre = c.execute(f"""
            SELECT j.*,
                   COUNT(a.id) AS n_mieter,
                   SUM(CASE WHEN a.saldo < -0.01 AND a.bezahlt=0 THEN 1 ELSE 0 END) AS n_offen,
                   SUM(CASE WHEN a.saldo > 0.01 THEN 1 ELSE 0 END) AS n_guthaben
            FROM nk_jahr j
            LEFT JOIN nk_abrechnung a ON a.nk_jahr_id = j.id
            WHERE 1=1{lg_sql}
            GROUP BY j.id ORDER BY j.jahr DESC, j.liegenschaft
        """, lg_p).fetchall()
        liegenschaften = _liegenschaften_im_kontext()
    return render_template("nk_liste.html", jahre=jahre, today=date.today(),
                           liegenschaften=liegenschaften)


@app.route("/nk/neu", methods=["POST"])
def nk_neu():
    jahr = int(request.form.get("jahr", date.today().year - 1))
    liegenschaft = request.form.get("liegenschaft", "").strip()
    with db.conn() as c:
        if c.execute("SELECT id FROM nk_jahr WHERE jahr=? AND liegenschaft=?",
                     (jahr, liegenschaft)).fetchone():
            flash(f"NK-Abrechnung {jahr} / '{liegenschaft}' existiert bereits.", "err")
            return redirect(url_for("nk_liste"))
        row = c.execute("INSERT INTO nk_jahr (jahr, liegenschaft) VALUES (?,?)",
                        (jahr, liegenschaft))
        jid = row.lastrowid
        for i, bez in enumerate(db.NK_STANDARD_POSITIONEN):
            c.execute(
                "INSERT INTO nk_kostenpos (nk_jahr_id, bezeichnung, sort_order) VALUES (?,?,?)",
                (jid, bez, i)
            )
    return redirect(url_for("nk_edit", nk_id=jid))


# ── Rueckgaengig-Stapel fuer die NK-Abrechnung ──────────────────────────────
NK_UNDO_MAX = 5


def _nk_snapshot(c, nk_id):
    """Serialisiert den aktuellen Zustand einer NK-Abrechnung als JSON."""
    import json
    j = c.execute("SELECT zeitraum_von, zeitraum_bis, vz_aufschlag, notiz, gesamt_qm, gesamt_kosten "
                  "FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
    kp = [dict(r) for r in c.execute(
        "SELECT bezeichnung, betrag_gesamt, betrag_56, betrag_56a, sort_order, referenz, lohnanteil, "
        "schluessel FROM nk_kostenpos WHERE nk_jahr_id=? ORDER BY sort_order, id", (nk_id,))]
    ab = [dict(r) for r in c.execute(
        "SELECT mieter_id, qm, nk_anteil, nk_vz, hk_vz, techem, saldo, bezahlt, bezahlt_am, "
        "notiz, vz_neu, vz_manuell, anteil_detail FROM nk_abrechnung WHERE nk_jahr_id=?", (nk_id,))]
    vt = [dict(r) for r in c.execute(
        "SELECT mieter_id, personen, wert FROM nk_verteiler WHERE nk_jahr_id=?", (nk_id,))]
    return json.dumps({"jahr": dict(j) if j else {}, "kostenpos": kp, "abrechnung": ab,
                       "verteiler": vt})


def _nk_undo_push(c, nk_id):
    """Vor jeder Aenderung: aktuellen Zustand sichern, nur die letzten N behalten."""
    c.execute("INSERT INTO nk_undo (nk_jahr_id, snapshot) VALUES (?,?)",
              (nk_id, _nk_snapshot(c, nk_id)))
    c.execute("DELETE FROM nk_undo WHERE nk_jahr_id=? AND id NOT IN "
              "(SELECT id FROM nk_undo WHERE nk_jahr_id=? ORDER BY id DESC LIMIT ?)",
              (nk_id, nk_id, NK_UNDO_MAX))


def _nk_undo_pop(c, nk_id):
    """Letzten gesicherten Zustand wiederherstellen. True, wenn etwas da war."""
    import json
    row = c.execute("SELECT id, snapshot FROM nk_undo WHERE nk_jahr_id=? ORDER BY id DESC LIMIT 1",
                    (nk_id,)).fetchone()
    if not row:
        return False
    d = json.loads(row["snapshot"])
    j = d.get("jahr") or {}
    if j:
        c.execute("UPDATE nk_jahr SET zeitraum_von=?, zeitraum_bis=?, vz_aufschlag=?, notiz=?, "
                  "gesamt_qm=?, gesamt_kosten=? WHERE id=?",
                  (j.get("zeitraum_von"), j.get("zeitraum_bis"), j.get("vz_aufschlag"),
                   j.get("notiz"), j.get("gesamt_qm"), j.get("gesamt_kosten"), nk_id))
    c.execute("DELETE FROM nk_kostenpos WHERE nk_jahr_id=?", (nk_id,))
    for k in d.get("kostenpos", []):
        c.execute("INSERT INTO nk_kostenpos (nk_jahr_id, bezeichnung, betrag_gesamt, betrag_56, "
                  "betrag_56a, sort_order, referenz, lohnanteil, schluessel) VALUES (?,?,?,?,?,?,?,?,?)",
                  (nk_id, k.get("bezeichnung"), k.get("betrag_gesamt"), k.get("betrag_56"),
                   k.get("betrag_56a"), k.get("sort_order"), k.get("referenz"), k.get("lohnanteil"),
                   k.get("schluessel") or "qm"))
    c.execute("DELETE FROM nk_abrechnung WHERE nk_jahr_id=?", (nk_id,))
    for a in d.get("abrechnung", []):
        c.execute("INSERT INTO nk_abrechnung (nk_jahr_id, mieter_id, qm, nk_anteil, nk_vz, hk_vz, "
                  "techem, saldo, bezahlt, bezahlt_am, notiz, vz_neu, vz_manuell, anteil_detail) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (nk_id, a.get("mieter_id"), a.get("qm"), a.get("nk_anteil"), a.get("nk_vz"),
                   a.get("hk_vz"), a.get("techem"), a.get("saldo"), a.get("bezahlt"),
                   a.get("bezahlt_am"), a.get("notiz"), a.get("vz_neu"), a.get("vz_manuell"),
                   a.get("anteil_detail")))
    # Aeltere Snapshots kennen keine Verteilerwerte: dann die aktuellen stehen lassen
    if "verteiler" in d:
        c.execute("DELETE FROM nk_verteiler WHERE nk_jahr_id=?", (nk_id,))
        for v in d["verteiler"]:
            c.execute("INSERT INTO nk_verteiler (nk_jahr_id, mieter_id, personen, wert) VALUES (?,?,?,?)",
                      (nk_id, v.get("mieter_id"), v.get("personen"), v.get("wert")))
    c.execute("DELETE FROM nk_undo WHERE id=?", (row["id"],))
    return True


def _nk_undo_count(c, nk_id):
    return c.execute("SELECT COUNT(*) FROM nk_undo WHERE nk_jahr_id=?", (nk_id,)).fetchone()[0]


@app.route("/nk/<int:nk_id>", methods=["GET", "POST"])
def nk_edit(nk_id):
    with db.conn() as c:
        jahr_row = c.execute("SELECT * FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
        if not jahr_row:
            abort(404)

        if request.method == "POST":
            action = request.form.get("action", "")

            # Vor jeder aendernden Aktion den aktuellen Zustand fuer "Rueckgaengig" sichern
            if action in ("jahr_save", "kp_save", "kp_add", "kp_del", "berechnen", "abr_save",
                          "vert_save", "vert_vorjahr"):
                _nk_undo_push(c, nk_id)

            if action == "jahr_save":
                c.execute("UPDATE nk_jahr SET zeitraum_von=?, zeitraum_bis=?, vz_aufschlag=?, faellig_am=? WHERE id=?",
                          ((request.form.get("zeitraum_von") or "").strip() or None,
                           (request.form.get("zeitraum_bis") or "").strip() or None,
                           parse_de_number(request.form.get("vz_aufschlag")),
                           (request.form.get("faellig_am") or "").strip() or None,
                           nk_id))
                c.execute("UPDATE nk_jahr SET notiz=? WHERE id=?",
                          (clean_str(request.form.get("notiz")), nk_id))
                flash("Notiz gespeichert.", "ok")

            elif action == "kp_save":
                kp_id = int(request.form["kp_id"])
                c.execute("""
                    UPDATE nk_kostenpos
                    SET bezeichnung=?, betrag_gesamt=?, betrag_56=?, betrag_56a=?, referenz=?, lohnanteil=?,
                        schluessel=?
                    WHERE id=? AND nk_jahr_id=?
                """, (
                    request.form.get("bezeichnung", "").strip(),
                    parse_de_number(request.form.get("betrag_gesamt")),
                    parse_de_number(request.form.get("betrag_56")),
                    parse_de_number(request.form.get("betrag_56a")),
                    clean_str(request.form.get("referenz")),
                    parse_de_number(request.form.get("lohnanteil")),
                    request.form.get("schluessel") if request.form.get("schluessel") in NK_SCHLUESSEL else "qm",
                    kp_id, nk_id
                ))

            elif action == "vert_save":
                # Verteilerwerte eines Mieters (Personen, eigener Wert). Leer = kein Wert.
                mid = int(request.form["mieter_id"])
                def _zahl(feld):
                    roh = (request.form.get(feld) or "").strip()
                    return parse_de_number(roh) if roh else None
                c.execute("""INSERT INTO nk_verteiler (nk_jahr_id, mieter_id, personen, wert)
                             VALUES (?,?,?,?)
                             ON CONFLICT(nk_jahr_id, mieter_id)
                             DO UPDATE SET personen=excluded.personen, wert=excluded.wert""",
                          (nk_id, mid, _zahl("personen"), _zahl("wert")))
                if request.headers.get("X-Feldspeicher") == "1":
                    return jsonify(ok=True)

            elif action == "anschreiben_save":
                # Leer = Standardvorlage. Unveraendert uebernommene Standardtexte
                # werden wieder leer gespeichert, damit spaetere Verbesserungen
                # der Vorlage auch in diesem Jahr ankommen. Text bleibt Text:
                # zu_html escaped beim Druck.
                def _anschr_wert(feld, art, spr):
                    t = (request.form.get(feld) or "").replace("\r\n", "\n")[:20000]
                    return "" if t.strip() == anschr.VORLAGEN[(art, spr)].strip() else t
                c.execute("""UPDATE nk_jahr
                             SET anschreiben_aktuell=?, anschreiben_ehemalig=?,
                                 anschreiben_aktuell_en=?, anschreiben_ehemalig_en=?
                             WHERE id=?""",
                          (_anschr_wert("anschreiben_aktuell", "aktuell", "de"),
                           _anschr_wert("anschreiben_ehemalig", "ehemalig", "de"),
                           _anschr_wert("anschreiben_aktuell_en", "aktuell", "en"),
                           _anschr_wert("anschreiben_ehemalig_en", "ehemalig", "en"),
                           nk_id))
                flash("Anschreiben gespeichert.", "ok")
                return redirect(url_for("nk_edit", nk_id=nk_id) + "#anschreiben")

            elif action == "vert_zaehler":
                # Eigenen Wert je Mieter aus den Zaehlern seiner Wohneinheit fuellen.
                # Der Zeitraum wird auf die Mietzeit zugeschnitten, damit ein
                # unterjaehriger Wechsel nicht den Verbrauch des Vormieters erbt.
                typ = request.form.get("zaehler_typ")
                if typ not in ZAEHLER_TYPEN:
                    flash("Unbekannte Zählerart.", "err")
                    return redirect(url_for("nk_edit", nk_id=nk_id) + "#verteiler")
                jr = c.execute("SELECT jahr FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
                basis, z_von, z_bis = _nk_basis(c, nk_id, jr["jahr"])
                gesetzt, ohne, ohne_einheit, teilweise = 0, [], [], []
                for m in basis:
                    if not m["wohneinheit_id"]:
                        # Ohne Einheit gibt es keinen Zaehlerbezug — anderer
                        # Grund als fehlende Ablesungen, also getrennt melden.
                        ohne_einheit.append(nnvn(m["name"]))
                        continue
                    von_m = max(z_von, m["mietbeginn"]) if m["mietbeginn"] else z_von
                    bis_m = min(z_bis, m["mietende"]) if m["mietende"] else z_bis
                    zs = c.execute(
                        "SELECT id FROM zaehler WHERE wohneinheit_id=? AND typ=? AND aktiv=1",
                        (m["wohneinheit_id"], typ)).fetchall()
                    werte = [_zaehler_verbrauch(_ablesungen(c, z["id"]), von_m, bis_m) for z in zs]
                    belegt = [v for v in werte if v is not None]
                    if not belegt:
                        ohne.append(nnvn(m["name"]))
                        continue
                    if len(belegt) < len(werte):
                        # Zwei Zaehler an einer Einheit, nur einer abgelesen:
                        # die Summe waere stillschweigend zu niedrig.
                        teilweise.append(f"{nnvn(m['name'])} "
                                         f"({len(belegt)} von {len(werte)} Zählern)")
                    c.execute("""INSERT INTO nk_verteiler (nk_jahr_id, mieter_id, wert)
                                 VALUES (?,?,?)
                                 ON CONFLICT(nk_jahr_id, mieter_id)
                                 DO UPDATE SET wert=excluded.wert""",
                              (nk_id, m["id"], round(sum(belegt), 3)))
                    gesetzt += 1
                label = ZAEHLER_TYPEN[typ][0]

                def _liste(namen):
                    # Trenner bewusst nicht Komma: die Namen enthalten selbst eines.
                    return " · ".join(namen[:6]) + (" …" if len(namen) > 6 else "")
                uebersprungen = []
                if ohne_einheit:
                    uebersprungen.append(f"ohne zugeordnete Wohneinheit: {_liste(ohne_einheit)}")
                if ohne:
                    uebersprungen.append(f"ohne Ablesungen über den ganzen Zeitraum: {_liste(ohne)}")
                if gesetzt:
                    msg = f"Verbrauch ({label}) für {gesetzt} Mieter übernommen."
                    if uebersprungen:
                        msg += " Übersprungen: " + "; ".join(uebersprungen) + "."
                    if teilweise:
                        msg += (" Achtung, dort ist nicht jeder Zähler abgelesen, der Wert "
                                "ist daher zu niedrig: " + _liste(teilweise) + ".")
                    flash(msg, "ok" if not (uebersprungen or teilweise) else "err")
                elif uebersprungen:
                    flash(f"Kein Wert übernommen ({label}): " + "; ".join(uebersprungen) + ".", "err")
                else:
                    flash("Kein Mieter in der Basis dieser Abrechnung.", "err")
                return redirect(url_for("nk_edit", nk_id=nk_id) + "#verteiler")

            elif action == "vert_vorjahr":
                # Personenzahl aus der juengsten frueheren Abrechnung uebernehmen,
                # nur wo in dieser Abrechnung noch nichts eingetragen ist.
                n = 0
                for mid, pers in _nk_vorjahr_personen(c, nk_id).items():
                    cur = c.execute("SELECT personen FROM nk_verteiler WHERE nk_jahr_id=? AND mieter_id=?",
                                    (nk_id, mid)).fetchone()
                    if cur and cur["personen"] is not None:
                        continue
                    c.execute("""INSERT INTO nk_verteiler (nk_jahr_id, mieter_id, personen)
                                 VALUES (?,?,?)
                                 ON CONFLICT(nk_jahr_id, mieter_id) DO UPDATE SET personen=excluded.personen""",
                              (nk_id, mid, pers))
                    n += 1
                flash(f"Personenzahl für {n} Mieter aus der Vorabrechnung übernommen.", "ok")
                return redirect(url_for("nk_edit", nk_id=nk_id) + "#verteiler")

            elif action == "kp_add":
                c.execute(
                    "INSERT INTO nk_kostenpos (nk_jahr_id, bezeichnung, sort_order) VALUES (?,?,?)",
                    (nk_id, request.form.get("bezeichnung", "Neue Position").strip(),
                     999)
                )

            elif action == "kp_del":
                c.execute("DELETE FROM nk_kostenpos WHERE id=? AND nk_jahr_id=?",
                          (int(request.form["kp_id"]), nk_id))

            elif action == "berechnen":
                _nk_berechnen(c, nk_id, jahr_row["jahr"])
                flash("NK-Anteile neu berechnet.", "ok")

            elif action == "abr_save":
                a_id = int(request.form["a_id"])
                nk_vz = float(request.form.get("nk_vz") or 0)
                hk_vz = float(request.form.get("hk_vz") or 0)
                techem = float(request.form.get("techem") or 0)
                bezahlt = 1 if request.form.get("bezahlt") else 0
                bezahlt_am = clean_str(request.form.get("bezahlt_am"))
                notiz = clean_str(request.form.get("notiz"))
                # Leeres Feld = keine Freigabe -> auf dem Mieterbrief erscheint
                # kein VZ-Anpassungstext.
                _vzn = (request.form.get("vz_neu") or "").strip()
                vz_neu = parse_de_number(_vzn) if _vzn else None
                abr = c.execute("SELECT nk_anteil FROM nk_abrechnung WHERE id=?",
                                (a_id,)).fetchone()
                nk_anteil = abr["nk_anteil"] if abr else 0
                saldo = round((nk_vz - nk_anteil) + techem, 2)
                c.execute("""
                    UPDATE nk_abrechnung
                    SET nk_vz=?, hk_vz=?, techem=?, saldo=?, bezahlt=?, bezahlt_am=?,
                        notiz=?, vz_neu=?, vz_manuell=1
                    WHERE id=? AND nk_jahr_id=?
                """, (nk_vz, hk_vz, techem, saldo, bezahlt, bezahlt_am, notiz,
                      vz_neu, a_id, nk_id))

            elif action == "undo":
                if _nk_undo_pop(c, nk_id):
                    flash("Letzte Änderung rückgängig gemacht.", "ok")
                else:
                    flash("Nichts mehr zum Rückgängigmachen.", "err")

            elif action == "jahr_del":
                c.execute("DELETE FROM nk_jahr WHERE id=?", (nk_id,))
                flash("Abrechnung gelöscht.", "ok")
                return redirect(url_for("nk_liste"))

            return redirect(url_for("nk_edit", nk_id=nk_id))

        # GET
        kostenpos = c.execute(
            "SELECT * FROM nk_kostenpos WHERE nk_jahr_id=? ORDER BY sort_order, id",
            (nk_id,)
        ).fetchall()
        # Objektbezeichnung: gepflegte Wohneinheit hat Vorrang vor dem alten
        # Freitextfeld mieter.objekt (das sonst veraltete Bezeichnungen zeigt).
        abrechnungen = c.execute("""
            SELECT a.*, m.name,
                   COALESCE(NULLIF(we.bezeichnung,''), m.objekt) AS objekt,
                   m.mietbeginn, m.mietende
            FROM nk_abrechnung a
            JOIN mieter m ON m.id = a.mieter_id
            LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
            WHERE a.nk_jahr_id=?
        """, (nk_id,)).fetchall()
        # Alphabetisch nach der Anzeige-Schreibweise (Nachname, Vorname)
        abrechnungen = sorted(abrechnungen, key=lambda a: nnvn(a["name"]).casefold())
        # reload updated jahr_row
        jahr_row = c.execute("SELECT * FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
        undo_count = _nk_undo_count(c, nk_id)
        # Verteilerwerte je Mieter (Personen, eigener Wert) fuer alle Mieter der Basis
        _basis, _vs, _ve = _nk_basis(c, nk_id, jahr_row["jahr"])
        _vt = {r["mieter_id"]: r for r in c.execute(
            "SELECT mieter_id, personen, wert FROM nk_verteiler WHERE nk_jahr_id=?", (nk_id,))}
        _vorjahr = _nk_vorjahr_personen(c, nk_id)
        # Welche Zaehlerarten haengen an den Einheiten dieser Mieter? Nur die
        # anbieten — Arten, die es hier gar nicht gibt, fuehren zu leeren Uebernahmen.
        _we_ids = [m["wohneinheit_id"] for m in _basis if m["wohneinheit_id"]]
        zaehler_arten = []
        if _we_ids:
            _ph = ",".join("?" * len(_we_ids))
            zaehler_arten = [(r["typ"], ZAEHLER_TYPEN.get(r["typ"], (r["typ"], ""))[0], r["n"])
                             for r in c.execute(
                                 f"""SELECT z.typ, COUNT(*) AS n FROM zaehler z
                                     WHERE z.aktiv = 1 AND z.wohneinheit_id IN ({_ph})
                                     GROUP BY z.typ ORDER BY z.typ""", _we_ids)]

    schluessel_genutzt = {_nk_schluessel(k) for k in kostenpos}
    verteiler = sorted([
        {"mieter_id": m["id"], "name": m["name"], "objekt": m["objekt"], "qm": m["qm"],
         "nk_pflichtig": (m["nk_pflichtig"] if m["nk_pflichtig"] is not None else 1),
         "tage": _tage_im_zeitraum(m["mietbeginn"], m["mietende"], _vs, _ve),
         "personen": _vt[m["id"]]["personen"] if m["id"] in _vt else None,
         "wert": _vt[m["id"]]["wert"] if m["id"] in _vt else None,
         "vorjahr": _vorjahr.get(m["id"]),
         "personen_txt": _zahl_kurz(_vt[m["id"]]["personen"] if m["id"] in _vt else None),
         "wert_txt": _zahl_kurz(_vt[m["id"]]["wert"] if m["id"] in _vt else None),
         "vorjahr_txt": _zahl_kurz(_vorjahr.get(m["id"]))}
        for m in _basis], key=lambda v: nnvn(v["name"]).casefold())
    verteiler_warnung = []
    if "personen" in schluessel_genutzt:
        ohne = [v for v in verteiler if not v["personen"]]
        if ohne:
            verteiler_warnung.append(f"{len(ohne)} Mieter ohne Personenzahl: Sie tragen bei "
                                     "Positionen nach Personen nichts.")
    if "wert" in schluessel_genutzt and not any(v["wert"] for v in verteiler):
        verteiler_warnung.append("Es ist noch kein eigener Wert eingetragen: Positionen nach "
                                 "„Eigener Wert“ werden an niemanden verteilt.")
    vorjahr_uebernehmbar = sum(1 for v in verteiler if v["personen"] is None and v["vorjahr"] is not None)

    gesamt_kosten = sum(k["betrag_gesamt"] for k in kostenpos)

    # Anschreiben-Vorlagen: gespeicherter Text, sonst die Standardvorlage.
    def _vorl(spalte, art, spr):
        wert = jahr_row[spalte] if spalte in jahr_row.keys() else None
        return wert if (wert or "").strip() else anschr.VORLAGEN[(art, spr)]
    anschreiben_texte = {
        "aktuell":     _vorl("anschreiben_aktuell", "aktuell", "de"),
        "ehemalig":    _vorl("anschreiben_ehemalig", "ehemalig", "de"),
        "aktuell_en":  _vorl("anschreiben_aktuell_en", "aktuell", "en"),
        "ehemalig_en": _vorl("anschreiben_ehemalig_en", "ehemalig", "en"),
    }
    # Rechnerischer VZ-Vorschlag je Mieter — nur zur Ansicht. Er landet erst
    # dann auf dem Mieterbrief, wenn er in der Spalte "VZ neu" freigegeben
    # (uebernommen oder korrigiert) wurde.
    _j = jahr_row["jahr"]
    _aufschlag = (jahr_row["vz_aufschlag"] if "vz_aufschlag" in jahr_row.keys() else 0) or 0
    vz_vorschlag = {}
    vz_erhoehung = {}
    for a in abrechnungen:
        _t = _tage_im_zeitraum(a["mietbeginn"], a["mietende"],
                               f"{_j}-01-01", f"{_j}-12-31")
        if not _t:
            vz_vorschlag[a["id"]] = 0
            vz_erhoehung[a["id"]] = 0
            continue
        # NK und HK bilden eine Einheit: Zielwert der NK-VZ ist der Betrag, der
        # den GESAMT-Saldo ausgleicht, also NK-Anteil abzueglich Techem-Ergebnis
        # (Guthaben senkt, Nachzahlung erhoeht den Bedarf). Danach monatlich
        # hochgerechnet und um den Aufschlag ergaenzt. Monate = Tage * 12 / 365
        # (365/12 Tage je Monat, sonst wird ein Ganzjahresmieter ueberschaetzt).
        _monate = _t * 12 / 365
        _bedarf = (a["nk_anteil"] or 0) - (a["techem"] or 0)
        _neu = max(0.0, round(_bedarf / _monate * (1 + _aufschlag / 100), 2))
        _aktuell_mtl = (a["nk_vz"] or 0) / _monate
        vz_vorschlag[a["id"]] = _neu
        vz_erhoehung[a["id"]] = round(_neu - _aktuell_mtl, 2)
    return render_template("nk_edit.html",
                           jahr=jahr_row, kostenpos=kostenpos,
                           abrechnungen=abrechnungen,
                           vz_vorschlag=vz_vorschlag,
                           vz_erhoehung=vz_erhoehung,
                           vz_aufschlag=_aufschlag,
                           undo_count=undo_count,
                           nk_schluessel=NK_SCHLUESSEL,
                           schluessel_genutzt=schluessel_genutzt,
                           verteiler=verteiler,
                           verteiler_warnung=verteiler_warnung,
                           vorjahr_uebernehmbar=vorjahr_uebernehmbar,
                           zaehler_arten=zaehler_arten,
                           anschreiben_texte=anschreiben_texte,
                           platzhalter=anschr.PLATZHALTER,
                           gesamt_kosten=gesamt_kosten)


@app.route("/nk/<int:nk_id>/kostenpos/<int:kp_id>/treffer")
def nk_kostenpos_treffer(nk_id, kp_id):
    """Sucht Ausgaben (Abbuchungen) anhand eines Kassenzeichens/Referenz-Textes
    fuer die Zuordnung zu einer NK-Kostenposition. Sucht als Substring in
    Zweck, Name, IBAN, Konto und den Referenzfeldern. Standardmaessig auf das
    Abrechnungsjahr der NK-Abrechnung gefiltert (?alle=1 zeigt alle Jahre)."""
    ref = (request.args.get("ref") or "").strip()
    if not ref:
        return jsonify([])
    alle_jahre = request.args.get("alle") == "1"
    like = f"%{ref}%"
    params = [like, like, like, like, like, like]
    jahr_filter = ""
    if not alle_jahre:
        with db.conn() as c:
            jahr_row = c.execute("SELECT jahr FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
        if jahr_row:
            jahr_filter = " AND buchungsdatum BETWEEN ? AND ?"
            params += [f"{jahr_row['jahr']}-01-01", f"{jahr_row['jahr']}-12-31"]
    with db.conn() as c:
        rows = c.execute(f"""
            SELECT id, buchungsdatum, betrag, name, zweck, kundenreferenz, mandatsreferenz
            FROM ausgabe
            WHERE (zweck LIKE ? OR name LIKE ? OR iban LIKE ? OR konto LIKE ?
               OR kundenreferenz LIKE ? OR mandatsreferenz LIKE ?){jahr_filter}
            ORDER BY buchungsdatum DESC
        """, params).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/nk/<int:nk_id>/mieter/<int:mid>/drucken")
def nk_drucken(nk_id, mid):
    with db.conn() as c:
        jahr_row = c.execute("SELECT * FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
        mieter_row = c.execute("""
            SELECT m.*, COALESCE(NULLIF(we.bezeichnung,''), m.objekt) AS objekt
            FROM mieter m
            LEFT JOIN wohneinheit we ON we.id = m.wohneinheit_id
            WHERE m.id=?""", (mid,)).fetchone()
        abr = c.execute(
            "SELECT * FROM nk_abrechnung WHERE nk_jahr_id=? AND mieter_id=?",
            (nk_id, mid)
        ).fetchone()
        kostenpos = c.execute(
            "SELECT * FROM nk_kostenpos WHERE nk_jahr_id=? AND betrag_gesamt > 0 ORDER BY sort_order, id",
            (nk_id,)
        ).fetchall()
        mandant = c.execute("""SELECT m.* FROM mandant m JOIN liegenschaft l ON l.mandant_id=m.id
                               WHERE l.name=?""", (jahr_row["liegenschaft"],)).fetchone() if jahr_row else None
        vt_row = c.execute("SELECT personen FROM nk_verteiler WHERE nk_jahr_id=? AND mieter_id=?",
                           (nk_id, mid)).fetchone()
    if not all([jahr_row, mieter_row, abr]):
        abort(404)
    gesamt_kosten = sum(k["betrag_gesamt"] for k in kostenpos) or 0
    anteil_faktor = (abr["nk_anteil"] / gesamt_kosten) if gesamt_kosten else 0
    anteil_pct = anteil_faktor * 100
    # Seit den Umlageschluesseln speichert die Berechnung den Anteil je Position.
    # Aeltere Abrechnungen ohne dieses Detail laufen weiter ueber den Faktor.
    gespeichert = None
    try:
        gespeichert = json.loads(abr["anteil_detail"]) if abr["anteil_detail"] else None
    except (ValueError, TypeError):
        gespeichert = None
    _j = jahr_row["jahr"]
    tage = _tage_im_zeitraum(mieter_row["mietbeginn"], mieter_row["mietende"],
                             f"{_j}-01-01", f"{_j}-12-31")
    tage_gesamt = (date(_j, 12, 31) - date(_j, 1, 1)).days + 1
    detail = [
        {"bezeichnung": k["bezeichnung"],
         "betrag_gesamt": k["betrag_gesamt"],
         "mieter_anteil": round(anteil_faktor * k["betrag_gesamt"], 2),
         "lohnanteil": (k["lohnanteil"] if "lohnanteil" in k.keys() else 0) or 0,
         "mieter_lohn": round(anteil_faktor * ((k["lohnanteil"] if "lohnanteil" in k.keys() else 0) or 0), 2)}
        for k in kostenpos
    ]
    if gespeichert is not None:
        detail = gespeichert
    for d in detail:
        s = d.get("schluessel") or "qm"
        d["schluessel_label"] = NK_SCHLUESSEL.get(s, NK_SCHLUESSEL["qm"])["label"]
        d["quote_pct"] = (d["quote"] if "quote" in d else anteil_faktor) * 100
    mit_schluessel = any((d.get("schluessel") or "qm") != "qm" for d in detail)
    personen = _zahl_kurz(vt_row["personen"]) if vt_row and vt_row["personen"] else ""
    lohn_mieter = round(sum(d["mieter_lohn"] for d in detail), 2)
    nk_differenz = round(abr["nk_vz"] - abr["nk_anteil"], 2)
    aufschlag = (jahr_row["vz_aufschlag"] if "vz_aufschlag" in jahr_row.keys() else 0) or 0
    vz_neu = (abr["vz_neu"] if "vz_neu" in abr.keys() else None) or 0
    with db.conn() as c2:
        kond = c2.execute(
            "SELECT nk_vorauszahlung FROM kondition WHERE mieter_id=? ORDER BY gueltig_ab DESC LIMIT 1",
            (mid,)).fetchone()
    vz_alt = round((kond["nk_vorauszahlung"] or 0), 2) if kond else 0

    # ── Anschreiben ───────────────────────────────────────────────────
    # Variante: wer zum Zeitpunkt des Schreibens ausgezogen ist, bekommt den
    # Text fuer ehemalige Mieter.
    _heute = date.today()
    _ende = mieter_row["mietende"]
    variante = "ehemalig" if (_ende and _ende <= _heute.isoformat()) else "aktuell"
    # Abgerechneter Zeitraum dieses Mieters (Schnittmenge Jahr x Mietzeit)
    _von, _bis = f"{_j}-01-01", f"{_j}-12-31"
    if mieter_row["mietbeginn"] and mieter_row["mietbeginn"] > _von:
        _von = mieter_row["mietbeginn"]
    if _ende and _ende < _bis:
        _bis = _ende
    saldo = abr["saldo"] or 0
    ausgeglichen = abs(saldo) < 0.01
    ctx = {
        "anrede":       anschr.anrede_zeile(mieter_row["anrede"], mieter_row["name"], "de"),
        "name":         mieter_row["name"] or "",
        "nachname":     anschr.nachname(mieter_row["name"]),
        "objekt":       mieter_row["objekt"] or "",
        "jahr":         _j,
        "zeitraum":     f"{dedeu(_von)} bis {dedeu(_bis)}",
        "betrag":       f"{eur(abs(saldo))} €",
        "ergebnis":     "ausgeglichen" if ausgeglichen else ("Guthaben" if saldo > 0 else "Nachzahlung"),
        "frist":        dedeu((_heute + timedelta(days=30)).isoformat()),
        "kontoinhaber": (mandant["kontoinhaber"] or mandant["name"]) if mandant else "",
        "iban":         (mandant["iban"] or "") if mandant else "",
        "vz_neu":       f"{eur(vz_neu)} €" if vz_neu else "",
        "vz_alt":       f"{eur(vz_alt)} €" if vz_alt else "",
        "mietende":     dedeu(_ende) if _ende else "",
        "heute":        dedeu(_heute.isoformat()),
    }
    ctx_en = dict(ctx)
    ctx_en["anrede"] = anschr.anrede_zeile(mieter_row["anrede"], mieter_row["name"], "en")
    ctx_en["ergebnis"] = ("balanced" if ausgeglichen else
                          ("credit" if saldo > 0 else "additional payment"))
    ctx_en["zeitraum"] = f"{dedeu(_von)} to {dedeu(_bis)}"

    def _text(spalte, spr):
        gespeichert = jahr_row[spalte] if spalte in jahr_row.keys() else None
        vorlage = gespeichert if (gespeichert or "").strip() else anschr.VORLAGEN[(variante, spr)]
        return anschr.fuellen(vorlage, ctx if spr == "de" else ctx_en)

    anschreiben_html = anschr.zu_html(_text(f"anschreiben_{variante}", "de"))
    mit_en = (mieter_row["sprache"] or "de") == "de_en"
    anschreiben_en_html = anschr.zu_html(_text(f"anschreiben_{variante}_en", "en")) if mit_en else ""

    return render_template("nk_drucken.html", mandant=mandant,
                           anschreiben_html=anschreiben_html,
                           anschreiben_en_html=anschreiben_en_html,
                           tage=tage, tage_gesamt=tage_gesamt, lohn_mieter=lohn_mieter,
                           jahr=jahr_row, mieter=mieter_row, abr=abr,
                           detail=detail,
                           anteil_pct=anteil_pct,
                           mit_schluessel=mit_schluessel, personen=personen,
                           nk_differenz=nk_differenz,
                           vz_neu=vz_neu, vz_alt=vz_alt, vz_aufschlag=aufschlag,
                           heute=date.today().isoformat())


def _nk_rueckzahlungen(c, nk_id):
    """Guthaben-Faelle (saldo>0) einer NK-Abrechnung als Rueckzahlungs-Liste.
    IBAN aus dem Mieter-Stammsatz, sonst aus der juengsten Zahlung abgeleitet
    (= Konto, von dem der Mieter ueberweist). Wird als Vorschlag geliefert und
    muss vor dem Ausfuehren geprueft werden (z.B. wenn ein Dritter gezahlt hat)."""
    jahr_row = c.execute("SELECT jahr, liegenschaft FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
    if not jahr_row:
        return None, []
    rows = c.execute("""SELECT a.saldo, a.mieter_id, m.name, m.objekt, m.iban AS m_iban
                        FROM nk_abrechnung a JOIN mieter m ON m.id=a.mieter_id
                        WHERE a.nk_jahr_id=? AND a.saldo > 0.01
                        ORDER BY nachname(m.name)""", (nk_id,)).fetchall()
    out = []
    for r in rows:
        iban = (r["m_iban"] or "").strip()
        bic = ""
        quelle = "Stammsatz"
        if not iban:
            z = c.execute("""SELECT iban, bic FROM zahlung
                             WHERE mieter_id=? AND TRIM(COALESCE(iban,''))<>''
                             ORDER BY buchungsdatum DESC LIMIT 1""", (r["mieter_id"],)).fetchone()
            if z:
                iban = (z["iban"] or "").strip()
                bic = (z["bic"] or "").strip()
                quelle = "aus Zahlung"
            else:
                quelle = "fehlt"
        out.append({
            "empfaenger": r["name"], "iban": iban, "bic": bic, "quelle": quelle,
            "betrag": round(r["saldo"], 2),
            "zweck": f"Betriebskostenabrechnung {jahr_row['jahr']} Guthaben"
                     + (f" · {r['objekt']}" if r["objekt"] else ""),
        })
    return jahr_row, out


@app.route("/nk/<int:nk_id>/rueckzahlungen.csv")
def nk_rueckzahlungen_csv(nk_id):
    import csv
    with db.conn() as c:
        jahr_row, out = _nk_rueckzahlungen(c, nk_id)
    if jahr_row is None:
        abort(404)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Empfänger", "IBAN", "BIC", "Betrag", "Verwendungszweck"])
    for o in out:
        w.writerow([o["empfaenger"], o["iban"], o["bic"],
                    f"{o['betrag']:.2f}".replace(".", ","), o["zweck"]])
    data = "﻿" + buf.getvalue()  # BOM: Excel/Outbank erkennen UTF-8
    return Response(data, mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="Rueckzahlungen_NK_{jahr_row["jahr"]}.csv"'})


@app.route("/nk/<int:nk_id>/mieterausdruck")
def nk_mieterausdruck(nk_id):
    """Druckbare Übersicht je Objekt: Kaltmiete/NK/Heizung-Soll (aus Konditionen)
    vs. tatsächlich gezahlt (Ist) für das Abrechnungsjahr — zur schnellen
    Kontrolle vor der Betriebskostenabrechnung."""
    with db.conn() as c:
        jahr_row = c.execute("SELECT * FROM nk_jahr WHERE id=?", (nk_id,)).fetchone()
        if not jahr_row:
            abort(404)
        jahr = jahr_row["jahr"]
        liegenschaft = jahr_row["liegenschaft"] or ""
        params = [f"{jahr}-12-31", f"{jahr}-01-01"]
        where_lg = ""
        if liegenschaft:
            where_lg = "liegenschaft = ? AND"
            params = [liegenschaft] + params
        mieter_list = c.execute(f"""
            SELECT * FROM mieter
            WHERE {where_lg} (mietbeginn IS NULL OR mietbeginn <= ?)
              AND (mietende IS NULL OR mietende >= ?)
            ORDER BY COALESCE(objekt, ''), nachname(name)
        """, params).fetchall()

        zeilen = []
        for m in mieter_list:
            konds = [dict(k) for k in c.execute(
                "SELECT * FROM kondition WHERE mieter_id=? ORDER BY gueltig_ab", (m["id"],)
            ).fetchall()]
            kalt_soll = nk_soll = hk_soll = 0.0
            for month in range(1, 13):
                ym = f"{jahr:04d}-{month:02d}"
                if mieter_aktiv_im_monat(m, ym):
                    k = kondition_fuer_monat(konds, ym)
                    if k:
                        kalt_soll += k["kaltmiete"] or 0
                        nk_soll += k["nk_vorauszahlung"] or 0
                        hk_soll += k["hk_vorauszahlung"] or 0
            ist = c.execute("""
                SELECT COALESCE(SUM(betrag), 0) AS s FROM zahlung
                WHERE mieter_id=? AND ist_kaution=0 AND ist_nk_abrechnung=0
                  AND zugeordnet_monat LIKE ?
            """, (m["id"], f"{jahr}-%")).fetchone()["s"]
            summe_soll = kalt_soll + nk_soll + hk_soll
            zeilen.append({
                "mieter": m,
                "kaltmiete_soll": round(kalt_soll, 2),
                "nk_soll": round(nk_soll, 2),
                "hk_soll": round(hk_soll, 2),
                "summe_soll": round(summe_soll, 2),
                "ist": round(ist, 2),
                "differenz": round(ist - summe_soll, 2),
            })

    summen = {
        "kaltmiete_soll": round(sum(z["kaltmiete_soll"] for z in zeilen), 2),
        "nk_soll": round(sum(z["nk_soll"] for z in zeilen), 2),
        "hk_soll": round(sum(z["hk_soll"] for z in zeilen), 2),
        "summe_soll": round(sum(z["summe_soll"] for z in zeilen), 2),
        "ist": round(sum(z["ist"] for z in zeilen), 2),
        "differenz": round(sum(z["differenz"] for z in zeilen), 2),
    }
    return render_template("nk_mieterausdruck.html",
                           jahr=jahr_row, zeilen=zeilen, summen=summen,
                           heute=date.today().isoformat())


# ---------- Liegenschaften ----------

@app.route("/liegenschaften")
def liegenschaften():
    lg_sql, lg_p = _lg_bedingung_id("l.id")
    with db.conn() as c:
        rows = c.execute(f"""
            SELECT l.*, mand.name AS mandant_name,
                   (SELECT COUNT(*) FROM mieter m WHERE m.liegenschaft = l.name AND m.aktiv = 1) AS n_mieter,
                   (SELECT SUM(m.qm) FROM mieter m WHERE m.liegenschaft = l.name AND m.aktiv = 1) AS gesamt_qm,
                   (SELECT COUNT(*) FROM nk_jahr nj WHERE nj.liegenschaft = l.name) AS n_nk_jahre,
                   (SELECT COUNT(*) FROM wohneinheit we WHERE we.liegenschaft_id = l.id) AS n_we
            FROM liegenschaft l
            LEFT JOIN mandant mand ON mand.id = l.mandant_id
            WHERE 1=1{lg_sql}
            ORDER BY l.name
        """, lg_p).fetchall()
    return render_template("liegenschaften.html", liegenschaften=rows)


@app.route("/liegenschaften/neu", methods=["POST"])
def liegenschaft_neu():
    f = request.form
    name = f.get("name", "").strip()
    if not name:
        flash("Name darf nicht leer sein.", "err")
        return redirect(url_for("liegenschaften"))
    with db.conn() as c:
        if c.execute("SELECT id FROM liegenschaft WHERE name=?", (name,)).fetchone():
            flash(f"Liegenschaft '{name}' existiert bereits.", "err")
            return redirect(url_for("liegenschaften"))
        try:
            erh = float((f.get("erhoehung_prozent") or "0").replace(",", "."))
        except ValueError:
            erh = 0.0
        cur = c.execute(
            "INSERT INTO liegenschaft (name, adresse, notiz, erhoehung_prozent) VALUES (?,?,?,?)",
            (name, clean_str(f.get("adresse")), clean_str(f.get("notiz")), erh)
        )
    return redirect(url_for("liegenschaft_edit", lg_id=cur.lastrowid))


@app.route("/liegenschaften/<int:lg_id>", methods=["GET", "POST"])
def liegenschaft_edit(lg_id):
    with db.conn() as c:
        if request.method == "POST":
            action = request.form.get("action", "save")
            if action == "save":
                try:
                    erh = float((request.form.get("erhoehung_prozent") or "0").replace(",", "."))
                except ValueError:
                    erh = 0.0
                neuer_name = request.form["name"].strip()
                alt = c.execute("SELECT name FROM liegenschaft WHERE id=?", (lg_id,)).fetchone()
                alter_name = alt["name"] if alt else None
                # Immobilienwert = Jahresnettomiete (aktuelle Kaltmieten x 12) x Faktor
                try:
                    faktor = float((request.form.get("wert_faktor") or "0").replace(",", "."))
                except ValueError:
                    faktor = 0.0
                _lgname = alter_name or neuer_name
                _jn = (c.execute(
                    "SELECT COALESCE(SUM(k.kaltmiete),0) s FROM mieter m "
                    "LEFT JOIN kondition k ON k.id=(SELECT id FROM kondition "
                    "WHERE mieter_id=m.id ORDER BY gueltig_ab DESC LIMIT 1) "
                    "WHERE m.liegenschaft=? AND m.aktiv=1", (_lgname,)).fetchone()["s"] or 0) * 12
                if faktor > 0:
                    immobilienwert = round(_jn * faktor, 2)
                else:
                    # Direkteingabe (z. B. Privatimmobilie ohne Miete): deutsch/englisch tolerant
                    _rw = (request.form.get("immobilienwert") or "0").strip().replace("€", "").replace(" ", "")
                    if "," in _rw:
                        _rw = _rw.replace(".", "").replace(",", ".")
                    else:
                        _teile = _rw.split(".")
                        if len(_teile) >= 2 and all(len(t) == 3 for t in _teile[1:]):
                            _rw = _rw.replace(".", "")
                    try:
                        immobilienwert = round(float(_rw or "0"), 2)
                    except ValueError:
                        immobilienwert = 0.0
                c.execute(
                    "UPDATE liegenschaft SET name=?, adresse=?, notiz=?, erhoehung_prozent=?, "
                    "wert_faktor=?, immobilienwert=? WHERE id=?",
                    (neuer_name,
                     clean_str(request.form.get("adresse")),
                     clean_str(request.form.get("notiz")),
                     erh, faktor, immobilienwert,
                     lg_id)
                )
                # Rename-Kaskade: Namen in allen verweisenden Tabellen mitziehen,
                # damit auch namensbasierte Abfragen (NK-/V+V-Kerne) konsistent
                # bleiben. liegenschaft_id bleibt unveraendert (gleiche id).
                if alter_name and alter_name != neuer_name:
                    for tab in ("mieter", "wohneinheit", "nk_jahr", "ausgabe", "vv_afa",
                                "vv_buchung", "beleg", "vv_hausgeld"):
                        c.execute(f"UPDATE {tab} SET liegenschaft=? WHERE liegenschaft=?",
                                  (neuer_name, alter_name))
                    if session.get("aktive_liegenschaft") == alter_name:
                        session["aktive_liegenschaft"] = neuer_name
                    flash(f"Umbenannt in „{neuer_name}“ — alle Verknüpfungen wurden mitgezogen.", "ok")
                else:
                    flash("Gespeichert.", "ok")
            elif action == "delete":
                c.execute("DELETE FROM vv_hausgeld WHERE liegenschaft=(SELECT name FROM liegenschaft WHERE id=?)", (lg_id,))
                c.execute("DELETE FROM liegenschaft WHERE id=?", (lg_id,))
                flash("Liegenschaft gelöscht.", "ok")
                return redirect(url_for("liegenschaften"))
            return redirect(url_for("liegenschaft_edit", lg_id=lg_id))

        lg = c.execute("SELECT * FROM liegenschaft WHERE id=?", (lg_id,)).fetchone()
        if not lg:
            abort(404)
        mieter = c.execute("""
            SELECT m.*, k.kaltmiete, k.nk_vorauszahlung, k.hk_vorauszahlung
            FROM mieter m
            LEFT JOIN kondition k ON k.id = (
                SELECT id FROM kondition WHERE mieter_id = m.id
                ORDER BY gueltig_ab DESC LIMIT 1
            )
            WHERE m.liegenschaft = ?
            ORDER BY m.aktiv DESC, nachname(m.name)
        """, (lg["name"],)).fetchall()
        nk_jahre = c.execute(
            "SELECT * FROM nk_jahr WHERE liegenschaft=? ORDER BY jahr DESC",
            (lg["name"],)
        ).fetchall()
        gesamt_qm = sum(m["qm"] or 0 for m in mieter if m["aktiv"])
        jahres_nettomiete = sum((m["kaltmiete"] or 0) for m in mieter if m["aktiv"]) * 12
        # Fuer die Kontextspalte links: die Einheiten dieser Liegenschaft mit Belegung.
        einheiten = _einheiten_mit_belegung(c, " AND liegenschaft = ?", (lg["name"],))
    return render_template("liegenschaft_edit.html", lg=lg, mieter=mieter,
                           nk_jahre=nk_jahre, gesamt_qm=gesamt_qm,
                           jahres_nettomiete=jahres_nettomiete, einheiten=einheiten)


# ---------- V+V / Anlage V ----------
#
# Vermietung und Verpachtung wird als Ueberschussrechnung ermittelt
# (Einnahmen ./. Werbungskosten, § 21 EStG). Massgeblich ist das
# Zufluss-/Abflussprinzip nach § 11 EStG: es zaehlt das Buchungsdatum,
# nicht der Zeitraum, fuer den gezahlt wurde. Ausnahme: die AfA, die
# aus den Anschaffungskosten rechnerisch je Jahr verteilt wird.
#
# Kein Ersatz fuer den Steuerberater — die Aufstellung ist eine
# Vorarbeit fuer die Anlage V.

OHNE_LG = "(ohne Zuordnung)"
OHNE_MANDANT = "(ohne Mandant)"

VV_KATEGORIEN = [
    # Einnahmen
    {"key": "e_miete", "label": "Mieteinnahmen (ohne Umlagen)", "gruppe": "einnahme",
     "hinweis": "Kaltmiete. Wird aus den Zahlungseingängen automatisch ermittelt."},
    {"key": "e_umlagen", "label": "Umlagen / Betriebskosten (vereinnahmt)", "gruppe": "einnahme",
     "hinweis": "Laufende NK- und Heizkostenvorauszahlungen der Mieter."},
    {"key": "e_umlagen_nachzahlung", "label": "NK-Nachzahlung von Mietern", "gruppe": "einnahme",
     "hinweis": "Nachzahlung aus der NK-Abrechnung. Zahlungseingänge, die als NK-Abrechnung markiert sind, zählen automatisch hierher."},
    {"key": "e_umlagen_erstattung", "label": "NK-Guthaben an Mieter erstattet", "gruppe": "einnahme",
     "negativ": True,
     "hinweis": "Auszahlung an den Mieter — mindert die vereinnahmten Umlagen im Jahr der Zahlung."},
    {"key": "e_sonstige", "label": "Sonstige Einnahmen", "gruppe": "einnahme",
     "hinweis": "z. B. Ablösen, Vergütungen, Einnahmen aus Werbeflächen."},
    # Werbungskosten
    {"key": "wk_afa", "label": "Abschreibung (AfA)", "gruppe": "wk", "auto": True,
     "hinweis": "Wird aus den AfA-Objekten berechnet, nicht aus Kontobewegungen."},
    {"key": "wk_zinsen", "label": "Schuldzinsen", "gruppe": "wk",
     "hinweis": "Nur der Zinsanteil der Darlehensrate — die Tilgung ist nicht abziehbar."},
    {"key": "wk_geldbeschaffung", "label": "Geldbeschaffungskosten / Damnum", "gruppe": "wk",
     "hinweis": "Bereitstellungszinsen, Damnum, Notar-/Grundbuchkosten der Finanzierung."},
    {"key": "wk_erhaltung", "label": "Erhaltungsaufwendungen (sofort abziehbar)", "gruppe": "wk",
     "hinweis": "Reparaturen und Instandhaltung im Jahr der Zahlung voll abziehbar."},
    {"key": "wk_erhaltung_verteilt", "label": "Erhaltungsaufwand, verteilt (§ 82b EStDV)", "gruppe": "wk",
     "verteilbar": True,
     "hinweis": "Größere Erhaltungsaufwendungen können gleichmäßig auf 2 bis 5 Jahre verteilt werden."},
    {"key": "wk_grundsteuer", "label": "Grundsteuer / öffentliche Abgaben", "gruppe": "wk", "umlage": "ja",
     "hinweis": "Grundsteuer, Straßenreinigung, sonstige Abgaben der Gemeinde."},
    {"key": "wk_betriebskosten", "label": "Laufende Betriebskosten", "gruppe": "wk", "umlage": "ja",
     "hinweis": "Wasser, Abwasser, Müll, Heizung, Hausstrom, Schornsteinfeger, Aufzug."},
    {"key": "wk_versicherung", "label": "Versicherungen", "gruppe": "wk", "umlage": "ja",
     "hinweis": "Wohngebäude-, Haus- und Grundbesitzerhaftpflichtversicherung."},
    {"key": "wk_verwaltung", "label": "Verwaltungskosten", "gruppe": "wk", "umlage": "nein",
     "hinweis": "Hausverwaltung, Software, Kontoführung, Porto, Telefon."},
    {"key": "wk_hausmeister", "label": "Hausmeister, Reinigung, Gartenpflege", "gruppe": "wk", "umlage": "ja",
     "hinweis": "Hauswart, Treppenhausreinigung, Winterdienst, Gartenpflege."},
    {"key": "wk_hausgeld", "label": "Hausgeld (Eigentumswohnung)", "gruppe": "wk", "hausgeld": True,
     "hinweis": "Laufendes Hausgeld an die Hausverwaltung. Wird nach deiner Aufteilung getrennt, die Erhaltungsrücklage zählt nicht mit."},
    {"key": "wk_sonstige", "label": "Sonstige Werbungskosten", "gruppe": "wk",
     "hinweis": "Steuer- und Rechtsberatung, Fahrtkosten, Mitgliedsbeiträge, Inserate."},
    # Neutral — bewusst nicht in der Anlage V
    {"key": "n_tilgung", "label": "Darlehenstilgung (nicht abziehbar)", "gruppe": "neutral",
     "hinweis": "Tilgung ist keine Werbungskostenausgabe, nur der Zinsanteil zählt."},
    {"key": "n_kaution", "label": "Kaution (durchlaufender Posten)", "gruppe": "neutral",
     "hinweis": "Kautionen sind weder Einnahme noch Werbungskosten."},
    {"key": "n_privat", "label": "Privat / nicht V+V", "gruppe": "neutral",
     "hinweis": "Bewegung gehört nicht zur Vermietung — bleibt außen vor."},
]

VV_KAT_BY_KEY = {k["key"]: k for k in VV_KATEGORIEN}
VV_EINNAHME_KEYS = [k["key"] for k in VV_KATEGORIEN if k["gruppe"] == "einnahme"]
VV_WK_KEYS = [k["key"] for k in VV_KATEGORIEN if k["gruppe"] == "wk"]
# Kategorien, die man einer Kontobewegung zuweisen kann (AfA ist gerechnet)
VV_WAEHLBAR = [k for k in VV_KATEGORIEN if not k.get("auto")]

# Aufbau der Anlage V: Betriebskosten stehen dort getrennt danach, ob sie auf die
# Mieter umgelegt wurden. Die Kategorie gibt die Vorgabe ("umlage"), jede Buchung
# kann davon abweichen (Spalte umlage: '' = Vorgabe, 'ja', 'nein').
VV_UMLAGE_BLOCK = {"ja": "Umgelegte Kosten", "nein": "Nicht umgelegte Kosten"}

# Zeilennummern des Vordrucks aendern sich von Jahr zu Jahr. Hier steht nur, was am
# Vordruck des Jahres nachgelesen wurde; fuer andere Jahre zeigt die App keine Nummern.
VV_ZEILEN = {
    2025: {
        "e_miete": "15 / 18", "e_umlagen": "20", "e_umlagen_nachzahlung": "21",
        "e_umlagen_erstattung": "21",
        "wk_afa": "35", "wk_zinsen": "48", "wk_geldbeschaffung": "51", "wk_erhaltung": "55",
        "verteilt_2025": "60", "verteilt_2024": "72", "verteilt_2023": "69",
        "verteilt_2022": "66", "verteilt_2021": "63",
        "ja": "75", "nein": "78", "wk_sonstige": "82",
    },
}


def _vv_umlage_arg(f, feld: str, kategorie: str) -> str:
    """Abweichung aus dem Formular; nur gespeichert, wenn die Kategorie sie kennt."""
    wert = (f.get(feld) or "").strip()
    return wert if wert in VV_UMLAGE_BLOCK and "umlage" in VV_KAT_BY_KEY.get(kategorie, {}) else ""


def _vv_formularzeilen(o: dict, jahr: int) -> None:
    """Ergaenzt o um die Positionen in der Reihenfolge des Vordrucks.

    o["zeilen_e"] und o["zeilen_wk"]: Listen aus {key, label, hinweis, betrag, zeile, block}.
    Die Summen je Kategorie (o["einnahmen"], o["wk"]) bleiben davon unberuehrt."""
    nr = VV_ZEILEN.get(jahr, {})

    def zeile(key, betrag, block="", schluessel=None, zusatz=""):
        kat = VV_KAT_BY_KEY[key]
        return {"key": key, "label": kat["label"] + zusatz, "hinweis": kat.get("hinweis"),
                "betrag": betrag, "block": block, "zeile": nr.get(schluessel or key, "")}

    o["zeilen_e"] = [zeile(k, o["einnahmen"][k]) for k in VV_EINNAHME_KEYS if o["einnahmen"][k]]
    wk = []
    for k in VV_WK_KEYS:
        if k in ("wk_sonstige", "wk_hausgeld") or "umlage" in VV_KAT_BY_KEY[k]:
            continue
        if k == "wk_erhaltung_verteilt":
            wk += [zeile(k, b, schluessel=f"verteilt_{j}", zusatz=f", aus {j}")
                   for j, b in sorted(o["verteilt"].items()) if b]
        elif o["wk"][k]:
            wk.append(zeile(k, o["wk"][k]))
    o["block_summe"] = {}
    for u, titel in VV_UMLAGE_BLOCK.items():
        posten = [zeile(k, o["umlage"][u][k], titel, u) for k in VV_WK_KEYS if o["umlage"][u].get(k)]
        if posten:
            o["block_summe"][titel] = round(sum(z["betrag"] for z in posten), 2)
            wk += posten
    if o["wk"]["wk_sonstige"]:
        wk.append(zeile("wk_sonstige", o["wk"]["wk_sonstige"]))
    o["zeilen_wk"] = wk


def _vv_jahre_range() -> list[int]:
    heute = date.today().year
    return list(range(heute - 5, heute + 1))


def _vv_jahr_arg() -> int:
    """Jahr aus der Query, Default: Vorjahr (dafür wird die Steuererklärung gemacht)."""
    try:
        return int(request.args.get("jahr") or (date.today().year - 1))
    except (TypeError, ValueError):
        return date.today().year - 1


def _afa_jahresbetrag(afa, jahr: int) -> float:
    """AfA-Betrag eines Objekts fuer ein Kalenderjahr.

    Bemessungsgrundlage = Anschaffungskosten x Gebaeudeanteil. Im Jahr der
    Anschaffung/Fertigstellung zeitanteilig ab dem Anschaffungsmonat
    (§ 7 Abs. 1 Satz 4 EStG). Am Ende der Nutzungsdauer wird auf den
    Restbuchwert gedeckelt, danach 0."""
    bemessung = (afa["anschaffungskosten"] or 0) * (afa["gebaeude_anteil"] or 0) / 100
    satz = (afa["afa_satz"] or 0) / 100
    if bemessung <= 0 or satz <= 0 or not afa["afa_beginn"]:
        return 0.0
    try:
        beginn = date.fromisoformat(afa["afa_beginn"])
    except (TypeError, ValueError):
        return 0.0
    if jahr < beginn.year:
        return 0.0
    voll = bemessung * satz
    kumuliert = 0.0
    for y in range(beginn.year, jahr + 1):
        betrag = voll * ((13 - beginn.month) / 12) if y == beginn.year else voll
        betrag = min(betrag, max(bemessung - kumuliert, 0.0))
        kumuliert += betrag
        if y == jahr:
            return round(betrag, 2)
    return 0.0


def _vv_lg_name(wert: str | None) -> str:
    return (wert or "").strip() or OHNE_LG


def _vv_auswertung(c, jahr: int) -> dict:
    """Ueberschussrechnung je Liegenschaft fuer ein Kalenderjahr."""
    jahr_von, jahr_bis = f"{jahr}-01-01", f"{jahr}-12-31"
    objekte: dict[str, dict] = {}

    # Liegenschaft -> Mandant (Eigentuemer) fuer die Gruppierung
    lg_mandant: dict[str, dict] = {}
    for r in c.execute("""
        SELECT l.name, m.id AS mid, m.name AS mname, m.adresse, m.steuernummer
        FROM liegenschaft l LEFT JOIN mandant m ON m.id = l.mandant_id
    """):
        lg_mandant[r["name"]] = {
            "id": r["mid"], "name": r["mname"],
            "adresse": r["adresse"], "steuernummer": r["steuernummer"],
        }

    def obj(name: str) -> dict:
        name = _vv_lg_name(name)
        if name not in objekte:
            objekte[name] = {
                "name": name,
                "mandant": lg_mandant.get(name),
                "einnahmen": {k: 0.0 for k in VV_EINNAHME_KEYS},
                "wk": {k: 0.0 for k in VV_WK_KEYS},
                "umlage": {"ja": {}, "nein": {}},   # Kategorie -> Betrag
                "verteilt": {},                     # Entstehungsjahr -> Anteil
                "ruecklage": 0.0,                   # im Hausgeld enthalten, nicht abziehbar
                "afa_zeilen": [],
            }
        return objekte[name]

    # Alle bekannten Liegenschaften anlegen, damit auch leere Objekte auftauchen
    for name in c.execute("SELECT name FROM liegenschaft ORDER BY name"):
        obj(name[0])

    # --- Einnahmen aus den Zahlungseingaengen (Zuflussprinzip) ---
    konds: dict[int, list] = {}
    for k in c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"):
        konds.setdefault(k["mieter_id"], []).append(dict(k))

    zahlungen = c.execute("""
        SELECT z.betrag, z.buchungsdatum, z.zugeordnet_monat, z.ist_nk_abrechnung,
               m.id AS mid, m.liegenschaft AS lg
        FROM zahlung z JOIN mieter m ON m.id = z.mieter_id
        WHERE z.ist_kaution = 0 AND z.buchungsdatum BETWEEN ? AND ?
    """, (jahr_von, jahr_bis)).fetchall()

    ohne_kondition_n = 0
    ohne_kondition_summe = 0.0
    for z in zahlungen:
        o = obj(z["lg"])
        betrag = z["betrag"] or 0
        if z["ist_nk_abrechnung"]:
            # Nachzahlung aus der NK-Abrechnung → in voller Hoehe Umlagen, im
            # Vordruck getrennt von den laufenden Vorauszahlungen
            o["einnahmen"]["e_umlagen_nachzahlung"] += betrag
            continue
        # Aufteilung Kalt/Umlagen nach dem Soll-Verhaeltnis des Mietmonats
        ym = z["zugeordnet_monat"] or (z["buchungsdatum"] or "")[:7]
        kond = kondition_fuer_monat(konds.get(z["mid"], []), ym) if ym else None
        soll_kalt = (kond["kaltmiete"] or 0) if kond else 0
        soll_nk = ((kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)) if kond else 0
        soll = soll_kalt + soll_nk
        if soll > 0:
            o["einnahmen"]["e_miete"] += betrag * soll_kalt / soll
            o["einnahmen"]["e_umlagen"] += betrag * soll_nk / soll
        else:
            # Keine Kondition fuer den Monat hinterlegt → keine Aufteilung moeglich,
            # der volle Betrag zaehlt als Kaltmiete. Wird unten als Hinweis gemeldet.
            o["einnahmen"]["e_miete"] += betrag
            ohne_kondition_n += 1
            ohne_kondition_summe += betrag

    # --- Kontobewegungen (Ausgaben) + manuelle Buchungen ---
    hausgeld: dict[str, list] = {}   # Liegenschaft -> Aufteilungen, neueste zuerst
    for h in c.execute("SELECT * FROM vv_hausgeld ORDER BY gueltig_ab DESC"):
        hausgeld.setdefault(h["liegenschaft"], []).append(h)
    hausgeld_offen = [0, 0.0]        # ohne Aufteilung: Anzahl, Summe

    def hausgeld_verbuchen(lg, betrag, datum):
        h = next((x for x in hausgeld.get((lg or "").strip(), []) if x["gueltig_ab"] <= datum), None)
        summe = (h["umgelegt"] + h["nicht_umgelegt"] + h["ruecklage"]) if h else 0
        if summe <= 0:
            hausgeld_offen[0] += 1
            hausgeld_offen[1] += betrag
            return
        o = obj(lg)
        for u, teil in (("ja", h["umgelegt"]), ("nein", h["nicht_umgelegt"])):
            anteil = betrag * teil / summe
            o["umlage"][u]["wk_hausgeld"] = o["umlage"][u].get("wk_hausgeld", 0.0) + anteil
            o["wk"]["wk_hausgeld"] += anteil
        o["ruecklage"] += betrag * h["ruecklage"] / summe

    def verbuchen(kategorie, lg, betrag, datum, verteilung, umlage):
        kat = VV_KAT_BY_KEY.get(kategorie or "")
        if not kat or kat["gruppe"] == "neutral":
            return
        try:
            buchungsjahr = int((datum or "")[:4])
        except ValueError:
            return
        n = verteilung or 1
        if kat.get("verteilbar") and n > 1:
            if not (buchungsjahr <= jahr <= buchungsjahr + n - 1):
                return
            betrag = betrag / n
        elif buchungsjahr != jahr:
            return
        if kat.get("hausgeld"):
            hausgeld_verbuchen(lg, betrag, datum)
            return
        if kat.get("negativ"):
            betrag = -betrag
        o = obj(lg)
        ziel = "einnahmen" if kat["gruppe"] == "einnahme" else "wk"
        o[ziel][kategorie] += betrag
        if "umlage" in kat:
            topf = o["umlage"][umlage if umlage in VV_UMLAGE_BLOCK else kat["umlage"]]
            topf[kategorie] = topf.get(kategorie, 0.0) + betrag
        elif kat.get("verteilbar"):
            o["verteilt"][buchungsjahr] = o["verteilt"].get(buchungsjahr, 0.0) + betrag

    for a in c.execute("""
        SELECT kategorie, liegenschaft, betrag, buchungsdatum, verteilung_jahre, umlage
        FROM ausgabe WHERE kategorie IS NOT NULL AND kategorie != ''
    """):
        verbuchen(a["kategorie"], a["liegenschaft"], a["betrag"] or 0,
                  a["buchungsdatum"], a["verteilung_jahre"], a["umlage"])

    for b in c.execute("""
        SELECT kategorie, liegenschaft, betrag, datum, verteilung_jahre, umlage FROM vv_buchung
    """):
        verbuchen(b["kategorie"], b["liegenschaft"], b["betrag"] or 0,
                  b["datum"], b["verteilung_jahre"], b["umlage"])

    # --- AfA ---
    for afa in c.execute("SELECT * FROM vv_afa ORDER BY liegenschaft, bezeichnung"):
        betrag = _afa_jahresbetrag(afa, jahr)
        if betrag <= 0:
            continue
        o = obj(afa["liegenschaft"])
        o["wk"]["wk_afa"] += betrag
        o["afa_zeilen"].append({"bezeichnung": afa["bezeichnung"], "betrag": betrag})

    # --- Summen ---
    for o in objekte.values():
        o["e_summe"] = round(sum(o["einnahmen"].values()), 2)
        o["wk_summe"] = round(sum(o["wk"].values()), 2)
        o["ergebnis"] = round(o["e_summe"] - o["wk_summe"], 2)
        _vv_formularzeilen(o, jahr)

    liste = sorted(objekte.values(), key=lambda o: (o["name"] == OHNE_LG, o["name"]))
    gesamt = {
        "einnahmen": {k: round(sum(o["einnahmen"][k] for o in liste), 2) for k in VV_EINNAHME_KEYS},
        "wk": {k: round(sum(o["wk"][k] for o in liste), 2) for k in VV_WK_KEYS},
    }
    gesamt["e_summe"] = round(sum(gesamt["einnahmen"].values()), 2)
    gesamt["wk_summe"] = round(sum(gesamt["wk"].values()), 2)
    gesamt["ergebnis"] = round(gesamt["e_summe"] - gesamt["wk_summe"], 2)

    # --- Gruppierung nach Mandant (Eigentuemer) ---
    # Jeder Mandant ist steuerlich eigenstaendig → eigene Zwischensumme, die
    # als Grundlage der jeweiligen Anlage V dient. Es gibt bewusst KEINE
    # mandantenuebergreifende Gesamtsumme im steuerlichen Sinn.
    gruppen_m: dict = {}
    for o in liste:
        md = o.get("mandant")
        key = md["id"] if md and md.get("id") is not None else None
        if key not in gruppen_m:
            gruppen_m[key] = {
                "id": key,
                "name": (md["name"] if md and md.get("name") else OHNE_MANDANT),
                "adresse": md.get("adresse") if md else None,
                "steuernummer": md.get("steuernummer") if md else None,
                "objekte": [],
                "einnahmen": {k: 0.0 for k in VV_EINNAHME_KEYS},
                "wk": {k: 0.0 for k in VV_WK_KEYS},
            }
        g = gruppen_m[key]
        g["objekte"].append(o)
        for k in VV_EINNAHME_KEYS:
            g["einnahmen"][k] += o["einnahmen"][k]
        for k in VV_WK_KEYS:
            g["wk"][k] += o["wk"][k]
    for g in gruppen_m.values():
        g["e_summe"] = round(sum(g["einnahmen"].values()), 2)
        g["wk_summe"] = round(sum(g["wk"].values()), 2)
        g["ergebnis"] = round(g["e_summe"] - g["wk_summe"], 2)
    mandanten = sorted(gruppen_m.values(), key=lambda g: (g["id"] is None, g["name"] or ""))

    # --- Hinweise auf unvollstaendige Daten ---
    offen = c.execute("""
        SELECT COUNT(*) AS n, COALESCE(SUM(betrag), 0) AS s FROM ausgabe
        WHERE (kategorie IS NULL OR kategorie = '') AND buchungsdatum BETWEEN ? AND ?
    """, (jahr_von, jahr_bis)).fetchone()
    unzugeordnet = c.execute("""
        SELECT COUNT(*) AS n, COALESCE(SUM(betrag), 0) AS s FROM zahlung
        WHERE mieter_id IS NULL AND ist_kaution = 0 AND buchungsdatum BETWEEN ? AND ?
    """, (jahr_von, jahr_bis)).fetchone()
    # Nur relevante Kategorien zaehlen — "privat"/"Tilgung"/"Kaution" brauchen keine Liegenschaft
    neutral = [k["key"] for k in VV_KATEGORIEN if k["gruppe"] == "neutral"]
    ohne_lg = c.execute(f"""
        SELECT COUNT(*) AS n FROM ausgabe
        WHERE kategorie IS NOT NULL AND kategorie != ''
          AND kategorie NOT IN ({','.join('?' * len(neutral))})
          AND (liegenschaft IS NULL OR liegenschaft = '')
          AND buchungsdatum BETWEEN ? AND ?
    """, neutral + [jahr_von, jahr_bis]).fetchone()
    # Werbungskosten ohne Beleg — Grundsatz „keine Buchung ohne Beleg".
    ohne_beleg = c.execute("""
        SELECT COUNT(*) AS n, COALESCE(SUM(betrag), 0) AS s FROM ausgabe a
        WHERE a.kategorie LIKE 'wk_%' AND a.buchungsdatum BETWEEN ? AND ?
          AND NOT EXISTS (
            SELECT 1 FROM beleg_link bl JOIN beleg b ON b.id = bl.beleg_id
            WHERE bl.ziel_typ = 'ausgabe' AND bl.ziel_id = a.id AND b.status != 'storniert')
    """, (jahr_von, jahr_bis)).fetchone()

    return {
        "jahr": jahr,
        "objekte": liste,
        "mandanten": mandanten,
        "gesamt": gesamt,
        "offen_n": offen["n"], "offen_summe": offen["s"],
        "unzugeordnet_n": unzugeordnet["n"], "unzugeordnet_summe": unzugeordnet["s"],
        "ohne_lg_n": ohne_lg["n"],
        "hausgeld_offen_n": hausgeld_offen[0], "hausgeld_offen_summe": round(hausgeld_offen[1], 2),
        "ohne_kondition_n": ohne_kondition_n,
        "ohne_kondition_summe": round(ohne_kondition_summe, 2),
        "ohne_beleg_n": ohne_beleg["n"], "ohne_beleg_summe": ohne_beleg["s"],
    }


def _vv_gruppe_summieren(g: dict) -> dict:
    """(Neu-)Berechnet die Zwischensummen einer Mandanten-Gruppe aus ihren
    (ggf. gefilterten) Objekten."""
    g = dict(g)
    g["einnahmen"] = {k: round(sum(o["einnahmen"][k] for o in g["objekte"]), 2) for k in VV_EINNAHME_KEYS}
    g["wk"] = {k: round(sum(o["wk"][k] for o in g["objekte"]), 2) for k in VV_WK_KEYS}
    g["e_summe"] = round(sum(g["einnahmen"].values()), 2)
    g["wk_summe"] = round(sum(g["wk"].values()), 2)
    g["ergebnis"] = round(g["e_summe"] - g["wk_summe"], 2)
    return g


def _vv_sichtbare_mandanten(aus: dict, mid: int | None, lg: str | None) -> list:
    """Mandanten-Gruppen aus der Auswertung, gefiltert auf aktiven Mandanten
    und/oder aktive Liegenschaft; Zwischensummen ggf. neu berechnet."""
    gruppen = aus["mandanten"]
    if mid is not None:
        gruppen = [g for g in gruppen if g["id"] == mid]
    if lg:
        gefiltert = []
        for g in gruppen:
            objs = [o for o in g["objekte"] if o["name"] == lg]
            if objs:
                gg = dict(g)
                gg["objekte"] = objs
                gefiltert.append(_vv_gruppe_summieren(gg))
        gruppen = gefiltert
    return gruppen


@app.route("/vv")
def vv_uebersicht():
    jahr = _vv_jahr_arg()
    lg = _aktive_liegenschaft()
    mid = _aktiver_mandant_id()
    with db.conn() as c:
        aus = _vv_auswertung(c, jahr)
        n_afa = c.execute("SELECT COUNT(*) AS n FROM vv_afa").fetchone()["n"]
    mandanten = _vv_sichtbare_mandanten(aus, mid, lg)
    return render_template(
        "vv.html", aus=aus, mandanten=mandanten, jahr=jahr,
        jahre_range=_vv_jahre_range(),
        mit_zeilen=jahr in VV_ZEILEN, zeilen_jahre=sorted(VV_ZEILEN), gefiltert=bool(lg), n_afa=n_afa,
    )


@app.route("/vv/export")
def vv_export():
    """CSV-Export der Anlage-V-Aufstellung (Semikolon, DE-Format, UTF-8 BOM)."""
    import csv as _csv
    jahr = _vv_jahr_arg()
    lg = _aktive_liegenschaft()
    mid = _aktiver_mandant_id()
    with db.conn() as c:
        aus = _vv_auswertung(c, jahr)
    mandanten = _vv_sichtbare_mandanten(aus, mid, lg)

    def de(n):
        return f"{n:.2f}".replace(".", ",")

    buf = io.StringIO()
    w = _csv.writer(buf, delimiter=";")
    w.writerow([f"Vermietung und Verpachtung {jahr} — Überschussrechnung (§ 21 EStG)"])
    w.writerow(["Erstellt am", date.today().strftime("%d.%m.%Y"),
                "Hinweis", "Vorarbeit für die Anlage V, keine Steuerberatung"])
    w.writerow([])
    # Je Mandant (Eigentuemer) eine eigenstaendige Anlage-V-Aufstellung.
    for g in mandanten:
        w.writerow([])
        w.writerow([f"=== Anlage V: {g['name']} ==="])
        if g.get("adresse"):
            w.writerow(["Anschrift", g["adresse"]])
        if g.get("steuernummer"):
            w.writerow(["Steuernummer", g["steuernummer"]])
        w.writerow(["Liegenschaft", "Bereich", "Position", "Betrag EUR",
                    "Block im Vordruck", f"Zeile Anlage V {jahr}"])
        for o in g["objekte"]:
            for z in o["zeilen_e"]:
                w.writerow([o["name"], "Einnahmen", z["label"], de(z["betrag"]), "", z["zeile"]])
            w.writerow([o["name"], "Einnahmen", "Summe der Einnahmen", de(o["e_summe"])])
            for z in o["zeilen_wk"]:
                w.writerow([o["name"], "Werbungskosten", z["label"], de(z["betrag"]),
                            z["block"], z["zeile"]])
            w.writerow([o["name"], "Werbungskosten", "Summe der Werbungskosten", de(o["wk_summe"])])
            if round(o["ruecklage"], 2):
                w.writerow([o["name"], "Hinweis", "Erhaltungsrücklage im Hausgeld (nicht enthalten)", de(o["ruecklage"])])
            w.writerow([o["name"], "Ergebnis", "Überschuss / Verlust", de(o["ergebnis"])])
            w.writerow([])
        w.writerow([g["name"], "Einnahmen gesamt", "Summe der Einnahmen", de(g["e_summe"])])
        w.writerow([g["name"], "Werbungskosten gesamt", "Summe der Werbungskosten", de(g["wk_summe"])])
        w.writerow([g["name"], "Ergebnis Anlage V", "Überschuss / Verlust", de(g["ergebnis"])])

    daten = "﻿" + buf.getvalue()
    return Response(daten, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="anlage_v_{jahr}.csv"'})


def _vv_regel_anwenden(c, ausgabe_row) -> bool:
    """Wendet die erste passende Merkregel auf eine Kontobewegung an."""
    text = " ".join(filter(None, [
        ausgabe_row["name"], ausgabe_row["zweck"], ausgabe_row["kundenreferenz"],
        ausgabe_row["mandatsreferenz"], ausgabe_row["iban"],
    ])).lower()
    for regel in c.execute("SELECT * FROM vv_regel ORDER BY LENGTH(muster) DESC"):
        muster = (regel["muster"] or "").strip().lower()
        if muster and muster in text:
            c.execute(
                "UPDATE ausgabe SET kategorie=?, liegenschaft=?, umlage=? WHERE id=?",
                (regel["kategorie"], regel["liegenschaft"] or "", regel["umlage"] or "",
                 ausgabe_row["id"]),
            )
            c.execute("UPDATE vv_regel SET treffer = treffer + 1 WHERE id=?", (regel["id"],))
            return True
    return False


@app.route("/vv/ausgaben", methods=["GET", "POST"])
def vv_ausgaben():
    """Kontobewegungen (Abbuchungen) einer Werbungskosten-Kategorie zuordnen."""
    if request.method == "POST":
        f = request.form
        action = f.get("action", "zuordnen")
        ziel = url_for("vv_ausgaben", jahr=f.get("jahr") or "", filter=f.get("filter") or "",
                       q=f.get("q") or "")
        with db.conn() as c:
            if action == "zuordnen":
                aid = int(f["id"])
                kategorie = (f.get("kategorie") or "").strip()
                lg = (f.get("liegenschaft") or "").strip()
                try:
                    vj = max(1, min(5, int(f.get("verteilung_jahre") or 1)))
                except ValueError:
                    vj = 1
                umlage = _vv_umlage_arg(f, "umlage", kategorie)
                if kategorie and kategorie not in VV_KAT_BY_KEY:
                    flash("Unbekannte Kategorie.", "err")
                    return redirect(ziel)
                c.execute(
                    "UPDATE ausgabe SET kategorie=?, liegenschaft=?, verteilung_jahre=?, umlage=? WHERE id=?",
                    (kategorie or None, lg, vj, umlage, aid))
                if f.get("regel_merken") and kategorie:
                    row = c.execute("SELECT name FROM ausgabe WHERE id=?", (aid,)).fetchone()
                    muster = (f.get("muster") or (row["name"] if row else "") or "").strip()
                    if muster:
                        c.execute("""
                            INSERT INTO vv_regel (muster, kategorie, liegenschaft, umlage) VALUES (?,?,?,?)
                            ON CONFLICT(muster) DO UPDATE SET kategorie=excluded.kategorie,
                                                              liegenschaft=excluded.liegenschaft,
                                                              umlage=excluded.umlage
                        """, (muster, kategorie, lg, umlage))
                        flash(f"Zugeordnet. Regel „{muster}“ gemerkt.", "ok")
                        return redirect(ziel)
                flash("Zugeordnet.", "ok")
            elif action == "bulk":
                ids = [int(i) for i in f.getlist("ids") if i.isdigit()]
                kategorie = (f.get("bulk_kategorie") or "").strip()
                lg = (f.get("bulk_liegenschaft") or "").strip()
                if not ids or kategorie not in VV_KAT_BY_KEY:
                    flash("Keine Buchungen ausgewählt oder Kategorie fehlt.", "err")
                    return redirect(ziel)
                c.executemany(
                    "UPDATE ausgabe SET kategorie=?, liegenschaft=?, umlage=? WHERE id=?",
                    [(kategorie, lg, _vv_umlage_arg(f, "bulk_umlage", kategorie), i) for i in ids])
                flash(f"{len(ids)} Buchungen zugeordnet.", "ok")
            elif action == "regeln_anwenden":
                offene = c.execute("""
                    SELECT * FROM ausgabe WHERE kategorie IS NULL OR kategorie = ''
                """).fetchall()
                n = sum(1 for row in offene if _vv_regel_anwenden(c, row))
                flash(f"{n} von {len(offene)} offenen Buchungen automatisch zugeordnet."
                      if n else "Keine Regel hat gepasst.", "ok" if n else "err")
            elif action == "regel_loeschen":
                c.execute("DELETE FROM vv_regel WHERE id=?", (int(f["regel_id"]),))
                flash("Regel gelöscht.", "ok")
        return redirect(ziel)

    jahr = _vv_jahr_arg()
    modus = request.args.get("filter") or "offen"
    q = (request.args.get("q") or "").strip()
    where = ["buchungsdatum BETWEEN ? AND ?"]
    params: list = [f"{jahr}-01-01", f"{jahr}-12-31"]
    if modus == "offen":
        where.append("(kategorie IS NULL OR kategorie = '')")
    elif modus == "zugeordnet":
        where.append("kategorie IS NOT NULL AND kategorie != ''")
    # Mandanten-/Liegenschaftsfilter: zugeordnete Buchungen nur bei passender
    # Liegenschaft; noch offene Abbuchungen gehoeren keinem Eigentuemer und
    # bleiben als Arbeitsvorrat sichtbar.
    sichtbar_ids = _sichtbare_liegenschaft_ids()
    if sichtbar_ids is not None:
        ph = ",".join("?" * len(sichtbar_ids)) if sichtbar_ids else "NULL"
        where.append(f"(kategorie IS NULL OR kategorie = '' OR liegenschaft_id IN ({ph}))")
        params += list(sichtbar_ids)
    if q:
        where.append("(name LIKE ? OR zweck LIKE ? OR kundenreferenz LIKE ?)")
        params += [f"%{q}%"] * 3
    with db.conn() as c:
        rows = c.execute(
            f"SELECT * FROM ausgabe WHERE {' AND '.join(where)} "
            "ORDER BY buchungsdatum DESC, id DESC LIMIT 500", params).fetchall()
        n_offen = c.execute("""
            SELECT COUNT(*) AS n FROM ausgabe
            WHERE (kategorie IS NULL OR kategorie = '') AND buchungsdatum BETWEEN ? AND ?
        """, (f"{jahr}-01-01", f"{jahr}-12-31")).fetchone()["n"]
        regeln = c.execute("SELECT * FROM vv_regel ORDER BY muster").fetchall()
        belege_je_ausgabe = _beleg_zahl_je_ausgabe(c, [r["id"] for r in rows])
    return render_template(
        "vv_ausgaben.html", rows=rows, jahr=jahr, jahre_range=_vv_jahre_range(),
        modus=modus, q=q, n_offen=n_offen, regeln=regeln,
        belege_je_ausgabe=belege_je_ausgabe,
        kategorien=VV_WAEHLBAR, kat_by_key=VV_KAT_BY_KEY,
        liegenschaften=_liegenschaften_im_kontext(),
        default_lg=_aktive_liegenschaft() or "",
    )


@app.route("/vv/afa", methods=["GET", "POST"])
def vv_afa():
    """AfA-Objekte je Liegenschaft (Gebaeude, nachtraegliche Herstellungskosten)."""
    if request.method == "POST":
        f = request.form
        with db.conn() as c:
            if f.get("action") == "delete":
                c.execute("DELETE FROM vv_afa WHERE id=?", (int(f["id"]),))
                flash("AfA-Objekt gelöscht.", "ok")
            else:
                werte = (
                    (f.get("liegenschaft") or "").strip(),
                    (f.get("bezeichnung") or "").strip() or "Gebäude",
                    parse_de_number(f.get("anschaffungskosten")),
                    parse_de_number(f.get("gebaeude_anteil")) or 100,
                    parse_de_number(f.get("afa_satz")) or 2,
                    (f.get("afa_beginn") or "").strip() or None,
                    clean_str(f.get("notiz")),
                )
                if f.get("id"):
                    c.execute("""
                        UPDATE vv_afa SET liegenschaft=?, bezeichnung=?, anschaffungskosten=?,
                               gebaeude_anteil=?, afa_satz=?, afa_beginn=?, notiz=? WHERE id=?
                    """, werte + (int(f["id"]),))
                    flash("AfA-Objekt gespeichert.", "ok")
                else:
                    c.execute("""
                        INSERT INTO vv_afa (liegenschaft, bezeichnung, anschaffungskosten,
                                            gebaeude_anteil, afa_satz, afa_beginn, notiz)
                        VALUES (?,?,?,?,?,?,?)
                    """, werte)
                    flash("AfA-Objekt angelegt.", "ok")
        return redirect(url_for("vv_afa", jahr=f.get("jahr") or ""))

    jahr = _vv_jahr_arg()
    lg_sql, lg_p = _lg_bedingung_id("liegenschaft_id")
    with db.conn() as c:
        rows = c.execute(
            f"SELECT * FROM vv_afa WHERE 1=1{lg_sql} ORDER BY liegenschaft, bezeichnung", lg_p
        ).fetchall()
    objekte = []
    for r in rows:
        bemessung = (r["anschaffungskosten"] or 0) * (r["gebaeude_anteil"] or 0) / 100
        objekte.append({
            "row": r, "bemessung": bemessung,
            "jahresbetrag": _afa_jahresbetrag(r, jahr),
            "verlauf": [(j, _afa_jahresbetrag(r, j)) for j in _vv_jahre_range()],
        })
    return render_template("vv_afa.html", objekte=objekte, jahr=jahr,
                           jahre_range=_vv_jahre_range(),
                           liegenschaften=_liegenschaften_im_kontext(),
                           default_lg=_aktive_liegenschaft() or "")


@app.route("/vv/hausgeld", methods=["GET", "POST"])
def vv_hausgeld():
    """Hausgeld von Eigentumswohnungen: Aufteilung umgelegt / nicht umgelegt / Erhaltungsruecklage."""
    if request.method == "POST":
        f = request.form
        ziel = redirect(url_for("vv_hausgeld", jahr=f.get("jahr") or ""))
        hid = int(f["id"]) if (f.get("id") or "").isdigit() else None
        with db.conn() as c:
            if f.get("action") == "delete":
                c.execute("DELETE FROM vv_hausgeld WHERE id=?", (hid,))
                flash("Aufteilung gelöscht.", "ok")
                return ziel
            lg = (f.get("liegenschaft") or "").strip()
            betraege = [round(parse_de_number(f.get(k)), 2) for k in ("umgelegt", "nicht_umgelegt", "ruecklage")]
            try:
                ab = date.fromisoformat((f.get("gueltig_ab") or "").strip()).isoformat()
            except ValueError:
                ab = None
            if lg not in _alle_liegenschaften_namen() or not ab:
                flash("Bitte Liegenschaft und Datum angeben.", "err")
                return ziel
            if min(betraege) < 0 or not 0 < sum(betraege) < 1e9:
                flash("Bitte mindestens einen Betrag angeben, keine Minusbeträge.", "err")
                return ziel
            doppelt = c.execute("SELECT id FROM vv_hausgeld WHERE liegenschaft=? AND gueltig_ab=?", (lg, ab)).fetchone()
            if doppelt and doppelt["id"] != hid:
                flash("Für dieses Datum gibt es schon eine Aufteilung. Bitte ändere die vorhandene.", "err")
                return ziel
            werte = (lg, ab, *betraege, clean_str(f.get("notiz")))
            if hid:
                c.execute("""UPDATE vv_hausgeld SET liegenschaft=?, gueltig_ab=?, umgelegt=?,
                             nicht_umgelegt=?, ruecklage=?, notiz=? WHERE id=?""", werte + (hid,))
            else:
                c.execute("""INSERT INTO vv_hausgeld (liegenschaft, gueltig_ab, umgelegt,
                             nicht_umgelegt, ruecklage, notiz) VALUES (?,?,?,?,?,?)""", werte)
            flash("Aufteilung gespeichert.", "ok")
        return ziel

    namen = _liegenschaften_im_kontext()
    aktiv = _aktive_liegenschaft()
    with db.conn() as c:
        rows = [r for r in c.execute("SELECT * FROM vv_hausgeld ORDER BY liegenschaft, gueltig_ab DESC")
                if r["liegenschaft"] in ([aktiv] if aktiv else namen)]
    return render_template("vv_hausgeld.html", rows=rows, jahr=_vv_jahr_arg(),
                           liegenschaften=namen, default_lg=aktiv or "")


@app.route("/vv/buchungen", methods=["GET", "POST"])
def vv_buchungen():
    """Manuelle V+V-Positionen (Barzahlungen, Rechnungen von anderen Konten)."""
    if request.method == "POST":
        f = request.form
        with db.conn() as c:
            if f.get("action") == "delete":
                c.execute("DELETE FROM vv_buchung WHERE id=?", (int(f["id"]),))
                flash("Buchung gelöscht.", "ok")
            else:
                kategorie = (f.get("kategorie") or "").strip()
                if kategorie not in VV_KAT_BY_KEY:
                    flash("Bitte eine Kategorie wählen.", "err")
                    return redirect(url_for("vv_buchungen", jahr=f.get("jahr") or ""))
                try:
                    vj = max(1, min(5, int(f.get("verteilung_jahre") or 1)))
                except ValueError:
                    vj = 1
                c.execute("""
                    INSERT INTO vv_buchung (datum, liegenschaft, kategorie, bezeichnung,
                                            betrag, verteilung_jahre, umlage, notiz)
                    VALUES (?,?,?,?,?,?,?,?)
                """, ((f.get("datum") or "").strip() or date.today().isoformat(),
                      (f.get("liegenschaft") or "").strip(),
                      kategorie,
                      clean_str(f.get("bezeichnung")),
                      parse_de_number(f.get("betrag")),
                      vj, _vv_umlage_arg(f, "umlage", kategorie),
                      clean_str(f.get("notiz"))))
                flash("Buchung erfasst.", "ok")
        return redirect(url_for("vv_buchungen", jahr=f.get("jahr") or ""))

    jahr = _vv_jahr_arg()
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM vv_buchung WHERE datum BETWEEN ? AND ? ORDER BY datum DESC, id DESC",
            (f"{jahr}-01-01", f"{jahr}-12-31")).fetchall()
    return render_template("vv_buchungen.html", rows=rows, jahr=jahr,
                           jahre_range=_vv_jahre_range(), kategorien=VV_WAEHLBAR,
                           kat_by_key=VV_KAT_BY_KEY,
                           liegenschaften=_liegenschaften_im_kontext(),
                           default_lg=_aktive_liegenschaft() or "")


# ---------- Belege / GoBD ----------
#
# Ablauf: Der Scanner legt PDFs in den Eingangsordner. Beim Oeffnen von
# /belege/eingang liest die App sie ein, erkennt den Text (Textebene oder
# OCR), archiviert die Datei unveraenderbar unter belege/<jahr>/ und schlaegt
# passende Abbuchungen aus dem Kontoauszug vor. Bestaetigt wird per Klick.
#
# Was die GoBD verlangt und wo es hier steckt:
#   Unveraenderbarkeit  -> Datei 0444 + SHA-256 in beleg.sha256, Pruefung
#                          unter /belege (Spalte „unveraendert")
#   Vollstaendigkeit    -> fortlaufende beleg_nr je Jahr, Storno statt Loeschen
#   Nachvollziehbarkeit -> beleg_journal, sichtbar in der Belegakte
#   Verfahrensdoku      -> /belege/verfahrensdokumentation (druckbar)

# Kontenvorschlag auf Basis SKR 03. Welche Konten die Kanzlei tatsaechlich
# fuehrt, weiss nur die Kanzlei — jede Zeile ist unter /datev aenderbar, und
# fuer Vermietung gibt es eigene Kontenrahmen. Leere Eintraege sind bewusst
# leer: lieber nachfragen als eine falsche Nummer buchen.
DATEV_KONTEN_SKR03 = {
    "e_miete": "8105",
    "e_umlagen": "8106",
    "e_umlagen_nachzahlung": "8106",
    "e_umlagen_erstattung": "8106",
    "e_sonstige": "",
    "wk_afa": "4831",
    "wk_zinsen": "2100",
    "wk_geldbeschaffung": "",
    "wk_erhaltung": "4260",
    "wk_erhaltung_verteilt": "4260",
    "wk_grundsteuer": "2375",
    "wk_betriebskosten": "4240",
    "wk_versicherung": "4366",
    "wk_verwaltung": "4900",
    "wk_hausmeister": "",
    "wk_hausgeld": "",
    "wk_sonstige": "4900",
}

DATEV_STANDARD = {
    "scan_ordner": "",
    "scan_verschieben": "1",
    # Belegjahr, das greift, wenn auf einem Scan kein Datum erkannt wird.
    # Leer = laufendes Jahr. Beim Nachscannen alter Jahrgaenge hier das
    # betreffende Jahr einstellen.
    "scan_jahr": "",
    "konto_bank": "1200",
    "konto_gebaeude": "0090",
    "sachkontenlaenge": "4",
    "festschreibung": "0",
    "kostenstellen": "0",
    "einnahmen_einzeln": "1",
    "neutrale_exportieren": "0",
    "diktatkuerzel": "",
}

BELEG_ZIELE = {"ausgabe": "Kontobewegung", "vv_buchung": "Manuelle Buchung"}


def _datev_cfg(c) -> dict:
    cfg = dict(DATEV_STANDARD)
    for r in c.execute("SELECT schluessel, wert FROM datev_einstellung"):
        if r["wert"] is not None:
            cfg[r["schluessel"]] = r["wert"]
    return cfg


def _datev_cfg_setzen(c, daten: dict) -> None:
    for k, v in daten.items():
        c.execute("""
            INSERT INTO datev_einstellung (schluessel, wert) VALUES (?, ?)
            ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert
        """, (k, "" if v is None else str(v)))


def _datev_konten(c) -> dict:
    """Kategorie -> Kontonummer. Fehlt ein Eintrag, greift der SKR-03-Vorschlag."""
    konten, eigene = dict(DATEV_KONTEN_SKR03), {}
    for r in c.execute("SELECT kategorie, konto FROM datev_konto"):
        eigene[r["kategorie"]] = (r["konto"] or "").strip()
    # Die Nachzahlung lief bis v2026.12.21-01 unter "Umlagen": eigenes Konto der Kanzlei weiter nutzen
    if "e_umlagen" in eigene:
        eigene.setdefault("e_umlagen_nachzahlung", eigene["e_umlagen"])
    return {**konten, **eigene}


def _journal(c, beleg_id: int, aktion: str, feld=None, alt=None, neu=None) -> None:
    c.execute("""
        INSERT INTO beleg_journal (beleg_id, aktion, feld, alt, neu) VALUES (?,?,?,?,?)
    """, (beleg_id, aktion, feld,
          None if alt is None else str(alt), None if neu is None else str(neu)))


def _bekannte_lieferanten(c) -> list[str]:
    return [r[0] for r in c.execute(
        "SELECT DISTINCT name FROM ausgabe WHERE name IS NOT NULL AND name != ''")]


def _beleg_erfassen(c, quelle: Path, herkunft: str, original: str | None = None,
                    verschieben: bool = False) -> dict:
    """Eine Datei einlesen, erkennen, archivieren und als Beleg anlegen.

    Rueckgabe: {"status": "neu"|"dublette"|"fehler", "beleg_nr": ..., "id": ...}
    Dubletten werden am SHA-256 erkannt — derselbe Scan zweimal eingelegt
    erzeugt keinen zweiten Beleg."""
    try:
        pruef_hash = belege.datei_hash(quelle)
    except OSError as e:
        return {"status": "fehler", "meldung": f"{quelle.name}: {e}"}

    vorhanden = c.execute("SELECT id, beleg_nr FROM beleg WHERE sha256=?",
                          (pruef_hash,)).fetchone()
    if vorhanden:
        return {"status": "dublette", "id": vorhanden["id"],
                "beleg_nr": vorhanden["beleg_nr"], "meldung": quelle.name}

    text, verfahren = belege.text_erkennen(quelle)
    felder = belege.analysiere(text, _bekannte_lieferanten(c))
    jahr = int((felder["beleg_datum"] or date.today().isoformat())[:4])
    nr = belege.naechste_belegnummer(
        [r[0] for r in c.execute("SELECT beleg_nr FROM beleg WHERE jahr=?", (jahr,))], jahr)
    rel, sha, groesse = belege.archivieren(
        quelle, nr, jahr, felder["lieferant"], verschieben=verschieben)

    beleg_id = c.execute("""
        INSERT INTO beleg (beleg_nr, jahr, datei, dateiname_original, sha256, groesse,
                           quelle, status, beleg_datum, betrag, lieferant,
                           rechnungsnummer, ust_satz, iban, ocr_text, ocr_verfahren)
        VALUES (?,?,?,?,?,?,?,'offen',?,?,?,?,?,?,?,?)
    """, (nr, jahr, str(rel), original or quelle.name, sha, groesse, herkunft,
          felder["beleg_datum"], felder["betrag"], felder["lieferant"],
          felder["rechnungsnummer"], felder["ust_satz"], felder["iban"],
          text, verfahren)).lastrowid
    _journal(c, beleg_id, "erfasst", "datei", None,
             f"{original or quelle.name} ({verfahren}, {groesse} Byte)")
    return {"status": "neu", "id": beleg_id, "beleg_nr": nr}


def _beleg_vorschlaege(c, beleg, limit: int = 8) -> list[dict]:
    """Kontobewegungen, die betragsgleich sind, nach Passgenauigkeit sortiert."""
    if not beleg["betrag"]:
        return []
    kandidaten = c.execute("""
        SELECT * FROM ausgabe
        WHERE ABS(betrag - ?) <= 0.011
        ORDER BY buchungsdatum DESC LIMIT 300
    """, (abs(beleg["betrag"]),)).fetchall()
    schon_verknuepft = {r[0] for r in c.execute(
        "SELECT ziel_id FROM beleg_link WHERE ziel_typ='ausgabe'")}
    b = dict(beleg)
    bewertet = []
    for k in kandidaten:
        punkte = belege.treffer_bewerten(b, k)
        if punkte <= 0:
            continue
        if k["id"] in schon_verknuepft:
            punkte -= 25   # schon belegt — nur noch Notnagel
        bewertet.append({"punkte": punkte, "a": k})
    bewertet.sort(key=lambda x: x["punkte"], reverse=True)
    return bewertet[:limit]


def _beleg_links(c, beleg_id: int) -> list[dict]:
    """Verknuepfte Buchungen eines Belegs, angereichert um die Buchungsdaten."""
    raus = []
    for l in c.execute("SELECT * FROM beleg_link WHERE beleg_id=? ORDER BY id", (beleg_id,)):
        if l["ziel_typ"] == "ausgabe":
            z = c.execute("SELECT * FROM ausgabe WHERE id=?", (l["ziel_id"],)).fetchone()
        elif l["ziel_typ"] == "vv_buchung":
            z = c.execute("SELECT * FROM vv_buchung WHERE id=?", (l["ziel_id"],)).fetchone()
        else:
            z = None
        raus.append({"link": l, "ziel": z, "typ_label": BELEG_ZIELE.get(l["ziel_typ"], l["ziel_typ"])})
    return raus


def _beleg_zahl_je_ausgabe(c, ausgabe_ids: list[int]) -> dict:
    """{ausgabe_id: Anzahl Belege} fuer die Belegspalte in der Ausgabenliste."""
    if not ausgabe_ids:
        return {}
    ph = ",".join("?" * len(ausgabe_ids))
    return {r["ziel_id"]: r["n"] for r in c.execute(f"""
        SELECT bl.ziel_id, COUNT(*) AS n FROM beleg_link bl
        JOIN beleg b ON b.id = bl.beleg_id AND b.status != 'storniert'
        WHERE bl.ziel_typ='ausgabe' AND bl.ziel_id IN ({ph})
        GROUP BY bl.ziel_id
    """, ausgabe_ids)}


def _beleg_pruefhinweise(c, beleg) -> list[dict]:
    """Hinweise auf ein zerrissenes oder unvollstaendiges Dokument.

    Zwei Quellen: die Textanalyse (Seitenangaben, fehlender Betrag/Datum) und
    ein Abgleich mit den uebrigen Belegen ueber die Rechnungsnummer. Wird bei
    jedem Aufruf frisch berechnet — es gibt bewusst keine gespeicherte
    Bewertung, die veralten koennte."""
    hinweise = belege.pruefhinweise(
        beleg["ocr_text"], beleg["betrag"], beleg["beleg_datum"])

    # Gleiche Rechnungsnummer bei einem anderen Beleg → gehoert vermutlich zusammen
    rn = (beleg["rechnungsnummer"] or "").strip()
    if len(rn) >= 4:
        andere = c.execute("""
            SELECT beleg_nr FROM beleg
            WHERE id != ? AND rechnungsnummer = ? AND status != 'storniert'
            ORDER BY beleg_nr LIMIT 4
        """, (beleg["id"], rn)).fetchall()
        if andere:
            nummern = ", ".join(a["beleg_nr"] for a in andere)
            hinweise.append({
                "stufe": "hoch",
                "text": f"Rechnungsnummer {rn} kommt auch bei {nummern} vor — "
                        f"gehören die Belege zusammen?",
            })
    return hinweise



@app.route("/belege/eingang", methods=["GET", "POST"])
def beleg_eingang():
    """Scan-Eingang: neue Dateien einlesen und den Buchungen zuordnen."""
    if request.method == "POST":
        f = request.form
        action = f.get("action", "")
        with db.conn() as c:
            cfg = _datev_cfg(c)
            # Belegjahr fuer Scans ohne erkennbares Datum. Wird gemerkt, damit
            # es beim Nachscannen eines ganzen Jahrgangs nicht bei jedem Stapel
            # neu eingestellt werden muss.
            if action in ("ordner_einlesen", "upload"):
                gewaehlt = (f.get("scan_jahr") or "").strip()
                if gewaehlt.isdigit():
                    _datev_cfg_setzen(c, {"scan_jahr": gewaehlt})
                    cfg["scan_jahr"] = gewaehlt
            jahr_fallback = cfg.get("scan_jahr") or None

            if action == "ordner_einlesen":
                status = belege.eingang_status(cfg.get("scan_ordner"))
                dateien = status["dateien"]
                if not dateien:
                    flash(status["meldung"] or "Keine neuen Scans gefunden.", "err")
                else:
                    neu = dubl = fehler = 0
                    for d in dateien:
                        r = _beleg_erfassen(c, d, "scan",
                                            verschieben=cfg.get("scan_verschieben") == "1",
                                            jahr_fallback=jahr_fallback)
                        neu += r["status"] == "neu"
                        dubl += r["status"] == "dublette"
                        fehler += r["status"] == "fehler"
                    teile = [f"{neu} neu eingelesen"]
                    if dubl:
                        teile.append(f"{dubl} bereits vorhanden (übersprungen)")
                    if fehler:
                        teile.append(f"{fehler} fehlerhaft")
                    flash(", ".join(teile) + ".", "ok" if neu else "err")

            elif action == "upload":
                dateien = [d for d in request.files.getlist("dateien") if d and d.filename]
                if not dateien:
                    flash("Keine Datei ausgewählt.", "err")
                neu = dubl = 0
                for up in dateien:
                    endung = Path(up.filename).suffix.lower()
                    if endung not in belege.ERLAUBTE_ENDUNGEN:
                        flash(f"{up.filename}: Dateityp {endung or '?'} nicht zulässig.", "err")
                        continue
                    with tempfile.NamedTemporaryFile(suffix=endung, delete=False) as tmp:
                        up.save(tmp.name)
                        tmp_pfad = Path(tmp.name)
                    try:
                        r = _beleg_erfassen(c, tmp_pfad, "upload", original=up.filename,
                                            jahr_fallback=jahr_fallback)
                        neu += r["status"] == "neu"
                        dubl += r["status"] == "dublette"
                    finally:
                        tmp_pfad.unlink(missing_ok=True)
                if neu or dubl:
                    flash(f"{neu} Beleg(e) erfasst"
                          + (f", {dubl} bereits vorhanden" if dubl else "") + ".",
                          "ok" if neu else "err")

            elif action == "zuordnen":
                bid = int(f["beleg_id"])
                alt = c.execute("SELECT * FROM beleg WHERE id=?", (bid,)).fetchone()
                if not alt:
                    abort(404)
                _beleg_felder_speichern(c, alt, f)
                for aid in f.getlist("ausgabe_id"):
                    if aid.isdigit():
                        c.execute("""
                            INSERT OR IGNORE INTO beleg_link (beleg_id, ziel_typ, ziel_id)
                            VALUES (?, 'ausgabe', ?)
                        """, (bid, int(aid)))
                        _journal(c, bid, "verknüpft", "ausgabe", None, aid)
                        # Kategorie und Liegenschaft des Belegs auf die Buchung
                        # uebertragen, wenn dort noch nichts steht — das erspart
                        # das doppelte Zuordnen in /vv/ausgaben.
                        kat = (f.get("kategorie") or "").strip()
                        lg = (f.get("liegenschaft") or "").strip()
                        if kat:
                            c.execute("""
                                UPDATE ausgabe SET kategorie = COALESCE(NULLIF(kategorie,''), ?),
                                                   liegenschaft = CASE WHEN liegenschaft IS NULL
                                                        OR liegenschaft='' THEN ? ELSE liegenschaft END
                                WHERE id = ?
                            """, (kat, lg, int(aid)))
                c.execute("UPDATE beleg SET status='erledigt' WHERE id=? AND status='offen'", (bid,))
                flash("Beleg zugeordnet.", "ok")

            elif action == "spaeter":
                bid = int(f["beleg_id"])
                _beleg_felder_speichern(c, c.execute(
                    "SELECT * FROM beleg WHERE id=?", (bid,)).fetchone(), f)
                flash("Gespeichert — der Beleg bleibt offen.", "ok")
        return redirect(url_for("beleg_eingang"))

    with db.conn() as c:
        # Umschalter fuer das Belegjahr (greift nur bei Scans ohne erkanntes Datum)
        if "scan_jahr_setzen" in request.args:
            wahl = (request.args.get("scan_jahr_setzen") or "").strip()
            _datev_cfg_setzen(c, {"scan_jahr": wahl if wahl.isdigit() else ""})
            return redirect(url_for("beleg_eingang"))
        cfg = _datev_cfg(c)
        offene = c.execute("""
            SELECT * FROM beleg WHERE status='offen' ORDER BY erfasst_am, id
        """).fetchall()
        arbeit = []
        for b in offene[:25]:   # mehr passt nicht sinnvoll auf eine Seite
            arbeit.append({
                "b": b,
                "vorschlaege": _beleg_vorschlaege(c, b),
                "vorschau": bool(belege.vorschau_erzeugen(b["datei"])),
                "pruefhinweise": _beleg_pruefhinweise(c, b),
            })
        eingang = belege.eingang_status(cfg.get("scan_ordner"))
        wartend = len(eingang["dateien"])
    return render_template(
        "beleg_eingang.html", arbeit=arbeit, n_offen=len(offene), wartend=wartend,
        eingang=eingang,
        cfg=cfg, kategorien=VV_WAEHLBAR, liegenschaften=_liegenschaften_im_kontext(),
        default_lg=_aktive_liegenschaft() or "", ocr=belege.ocr_verfuegbar(),
        jahre_range=_vv_jahre_range())


def _beleg_felder_speichern(c, alt, f) -> None:
    """Belegfelder aus dem Formular uebernehmen und jede Aenderung protokollieren."""
    neu = {
        "beleg_datum": (f.get("beleg_datum") or "").strip() or None,
        "betrag": _float_oder_none(f.get("betrag")),
        "lieferant": (f.get("lieferant") or "").strip(),
        "rechnungsnummer": (f.get("rechnungsnummer") or "").strip(),
        "kategorie": (f.get("kategorie") or "").strip() or None,
        "liegenschaft": (f.get("liegenschaft") or "").strip(),
        "notiz": (f.get("notiz") or "").strip(),
        "belegtyp": (f.get("belegtyp") or "1").strip(),
    }
    if neu["kategorie"] and neu["kategorie"] not in VV_KAT_BY_KEY:
        neu["kategorie"] = None
    for feld, wert in neu.items():
        if (alt[feld] or "") != (wert or ""):
            _journal(c, alt["id"], "geändert", feld, alt[feld], wert)
    jahr = int((neu["beleg_datum"] or alt["beleg_datum"] or date.today().isoformat())[:4])
    c.execute("""
        UPDATE beleg SET beleg_datum=?, betrag=?, lieferant=?, rechnungsnummer=?,
                         kategorie=?, liegenschaft=?, notiz=?, belegtyp=?, jahr=?
        WHERE id=?
    """, (neu["beleg_datum"], neu["betrag"], neu["lieferant"], neu["rechnungsnummer"],
          neu["kategorie"], neu["liegenschaft"], neu["notiz"], neu["belegtyp"],
          jahr, alt["id"]))


def _float_oder_none(wert):
    try:
        return round(float((wert or "").replace(".", "").replace(",", ".")), 2)
    except (AttributeError, ValueError):
        return None


@app.route("/belege")
def beleg_liste():
    """Belegarchiv — alles, was erfasst wurde, mit Unveraendert-Pruefung."""
    jahr = _vv_jahr_arg()
    q = (request.args.get("q") or "").strip()
    status = request.args.get("status") or "alle"
    where, params = ["jahr = ?"], [jahr]
    if status in ("offen", "erledigt", "storniert"):
        where.append("status = ?")
        params.append(status)
    if q:
        where.append("(lieferant LIKE ? OR rechnungsnummer LIKE ? OR beleg_nr LIKE ? "
                     "OR notiz LIKE ? OR ocr_text LIKE ?)")
        params += [f"%{q}%"] * 5
    with db.conn() as c:
        rows = c.execute(
            f"SELECT * FROM beleg WHERE {' AND '.join(where)} "
            "ORDER BY beleg_nr DESC LIMIT 500", params).fetchall()
        links = {r["beleg_id"]: r["n"] for r in c.execute(
            "SELECT beleg_id, COUNT(*) AS n FROM beleg_link GROUP BY beleg_id")}
        summe = sum(r["betrag"] or 0 for r in rows if r["status"] != "storniert")
    liste = [{"b": b, "n_links": links.get(b["id"], 0),
              "unveraendert": belege.pruefe_unveraendert(b["datei"], b["sha256"])}
             for b in rows]
    return render_template("belege.html", liste=liste, jahr=jahr,
                           jahre_range=_vv_jahre_range(), q=q, status=status,
                           summe=summe, kat_by_key=VV_KAT_BY_KEY)


@app.route("/belege/<int:beleg_id>", methods=["GET", "POST"])
def beleg_detail(beleg_id):
    """Belegakte: Felder, Verknüpfungen, Journal, Storno."""
    with db.conn() as c:
        b = c.execute("SELECT * FROM beleg WHERE id=?", (beleg_id,)).fetchone()
        if not b:
            abort(404)
        if request.method == "POST":
            f = request.form
            action = f.get("action", "speichern")
            if action == "speichern":
                _beleg_felder_speichern(c, b, f)
                flash("Gespeichert.", "ok")
            elif action == "verknuepfen":
                typ = f.get("ziel_typ") or "ausgabe"
                zid = f.get("ziel_id") or ""
                if typ in BELEG_ZIELE and zid.isdigit():
                    c.execute("""
                        INSERT OR IGNORE INTO beleg_link (beleg_id, ziel_typ, ziel_id)
                        VALUES (?,?,?)
                    """, (beleg_id, typ, int(zid)))
                    _journal(c, beleg_id, "verknüpft", typ, None, zid)
                    c.execute("UPDATE beleg SET status='erledigt' WHERE id=? AND status='offen'",
                              (beleg_id,))
                    flash("Verknüpft.", "ok")
                else:
                    flash("Ungültige Verknüpfung.", "err")
            elif action == "loesen":
                lid = int(f["link_id"])
                l = c.execute("SELECT * FROM beleg_link WHERE id=? AND beleg_id=?",
                              (lid, beleg_id)).fetchone()
                if l:
                    c.execute("DELETE FROM beleg_link WHERE id=?", (lid,))
                    _journal(c, beleg_id, "gelöst", l["ziel_typ"], l["ziel_id"], None)
                    flash("Verknüpfung entfernt.", "ok")
            elif action == "storno":
                grund = (f.get("storno_grund") or "").strip()
                if not grund:
                    flash("Für den Storno brauche ich einen Grund — das verlangt die "
                          "Nachvollziehbarkeit.", "err")
                else:
                    c.execute("""
                        UPDATE beleg SET status='storniert', storniert_am=?, storno_grund=?
                        WHERE id=?
                    """, (belege.jetzt(), grund, beleg_id))
                    _journal(c, beleg_id, "storniert", "status", b["status"], grund)
                    flash("Beleg storniert. Die Belegnummer bleibt vergeben, die Datei "
                          "bleibt im Archiv.", "ok")
            return redirect(url_for("beleg_detail", beleg_id=beleg_id))

        journal = c.execute(
            "SELECT * FROM beleg_journal WHERE beleg_id=? ORDER BY id DESC", (beleg_id,)).fetchall()
        links = _beleg_links(c, beleg_id)
        vorschlaege = _beleg_vorschlaege(c, b) if not links else []
        unveraendert = belege.pruefe_unveraendert(b["datei"], b["sha256"])
        pruefhinweise = _beleg_pruefhinweise(c, b)
        # Manuelle Buchungen zum Verknuepfen — betragsgleiche zuerst, damit die
        # passende oben steht (Zahlungen von einem nicht eingelesenen Konto,
        # Barzahlungen). Ohne diese Liste liesse sich ein solcher Beleg gar
        # nicht mit seiner Buchung verbinden.
        m_buchungen = c.execute("""
            SELECT *, CASE WHEN ABS(betrag - ?) <= 0.011 THEN 0 ELSE 1 END AS unpassend
            FROM vv_buchung ORDER BY unpassend, datum DESC, id DESC LIMIT 60
        """, (abs(b["betrag"] or 0),)).fetchall()
    return render_template("beleg_detail.html", b=b, journal=journal, links=links,
                           vorschlaege=vorschlaege, unveraendert=unveraendert,
                           pruefhinweise=pruefhinweise, m_buchungen=m_buchungen,
                           kategorien=VV_WAEHLBAR, kat_by_key=VV_KAT_BY_KEY,
                           liegenschaften=_liegenschaften_im_kontext())


@app.route("/belege/<int:beleg_id>/datei")
def beleg_datei(beleg_id):
    with db.conn() as c:
        b = c.execute("SELECT datei FROM beleg WHERE id=?", (beleg_id,)).fetchone()
    if not b:
        abort(404)
    return send_from_directory(belege.ARCHIV, b["datei"])


@app.route("/belege/<int:beleg_id>/vorschau")
def beleg_vorschau(beleg_id):
    with db.conn() as c:
        b = c.execute("SELECT datei FROM beleg WHERE id=?", (beleg_id,)).fetchone()
    if not b:
        abort(404)
    png = belege.vorschau_erzeugen(b["datei"])
    if not png:
        abort(404)
    return send_from_directory(png.parent, png.name)


# ---------- DATEV-Export ----------

def _datev_mandant(c, mandant_id):
    if not mandant_id:
        return None
    return c.execute("SELECT * FROM mandant WHERE id=?", (mandant_id,)).fetchone()


def _datev_buchungen(c, jahr: int, mandant_id: int | None, cfg: dict,
                     konten: dict) -> dict:
    """Buchungszeilen fuer ein Jahr erzeugen.

    Grundsatz ist wie in der V+V-Auswertung das Zufluss-/Abflussprinzip:
    gebucht wird mit dem Datum der Kontobewegung, in voller Hoehe. Die
    Verteilung nach § 82b EStDV ist eine Frage der Steuererklaerung, nicht
    der Buchfuehrung — der Stapel enthaelt deshalb den vollen Zahlbetrag im
    Zahlungsjahr, und die V+V-Aufstellung zeigt weiterhin die Verteilung."""
    von, bis = f"{jahr}-01-01", f"{jahr}-12-31"
    bank = konten.get("_bank") or cfg.get("konto_bank") or ""
    kost_an = cfg.get("kostenstellen") == "1"
    fest = 1 if cfg.get("festschreibung") == "1" else 0

    # Liegenschaften des Mandanten (Namen, weil die Buchungstabellen den Namen fuehren)
    if mandant_id:
        lg_namen = {r[0] for r in c.execute(
            "SELECT name FROM liegenschaft WHERE mandant_id=?", (mandant_id,))}
    else:
        lg_namen = None

    def gehoert_dazu(lg) -> bool:
        return lg_namen is None or (lg or "") in lg_namen

    zeilen, verwendete_belege, probleme = [], {}, []

    def beleg_fuer(typ: str, ziel_id: int):
        """Beleglink + Inhalt fuer „Belegfeld 1" (erster nicht stornierter Beleg).

        In Belegfeld 1 gehoert die Rechnungsnummer; fehlt sie, nehmen wir unsere
        eigene Belegnummer — dann findet die Kanzlei den Beleg trotzdem sofort."""
        r = c.execute("""
            SELECT b.* FROM beleg_link bl JOIN beleg b ON b.id = bl.beleg_id
            WHERE bl.ziel_typ=? AND bl.ziel_id=? AND b.status != 'storniert'
            ORDER BY bl.id LIMIT 1
        """, (typ, ziel_id)).fetchone()
        if not r:
            return "", ""
        belegfeld = (r["rechnungsnummer"] or "").strip() or r["beleg_nr"]
        pfad = belege.ARCHIV / r["datei"]
        if not pfad.exists():
            probleme.append(f"Beleg {r['beleg_nr']}: Datei fehlt im Archiv.")
            return "", belegfeld
        dateiname = f"{r['beleg_nr']}{pfad.suffix.lower()}"
        inhalt = pfad.read_bytes()
        guid = datev.beleg_guid(dateiname, inhalt)
        verwendete_belege[guid] = {
            "dateiname": dateiname, "inhalt": inhalt, "guid": guid,
            "typ": r["belegtyp"] or "1",
        }
        return datev.beleglink(guid), belegfeld

    def konto_fuer(kategorie: str) -> str | None:
        k = (konten.get(kategorie) or "").strip()
        if not k:
            label = VV_KAT_BY_KEY.get(kategorie, {}).get("label", kategorie)
            fehlend = f"Kein Konto hinterlegt für „{label}“."
            if fehlend not in probleme:
                probleme.append(fehlend)
            return None
        return k

    # --- Werbungskosten und sonstige Ausgaben aus dem Kontoauszug ---
    for a in c.execute("""
        SELECT * FROM ausgabe
        WHERE kategorie IS NOT NULL AND kategorie != ''
          AND buchungsdatum BETWEEN ? AND ?
        ORDER BY buchungsdatum, id
    """, (von, bis)):
        kat = VV_KAT_BY_KEY.get(a["kategorie"])
        if not kat or not gehoert_dazu(a["liegenschaft"]):
            continue
        if kat["gruppe"] == "neutral" and cfg.get("neutrale_exportieren") != "1":
            continue
        konto = konto_fuer(a["kategorie"])
        if not konto or not bank:
            continue
        link, belegfeld = beleg_fuer("ausgabe", a["id"])
        text = (a["name"] or a["zweck"] or kat["label"])
        zeilen.append(datev.buchung_zeile(
            umsatz=a["betrag"] or 0,
            soll_haben="S" if kat["gruppe"] != "einnahme" else "H",
            konto=konto, gegenkonto=bank,
            belegdatum=a["buchungsdatum"],
            belegfeld1=(belegfeld or a["kundenreferenz"] or "")[:36],
            buchungstext=text, beleglink=link,
            kostenstelle=(a["liegenschaft"] or "") if kost_an else "",
            festschreibung=fest))

    # --- Manuelle Buchungen (Bar, andere Konten) ---
    for m in c.execute("SELECT * FROM vv_buchung WHERE datum BETWEEN ? AND ? ORDER BY datum, id",
                       (von, bis)):
        kat = VV_KAT_BY_KEY.get(m["kategorie"])
        if not kat or not gehoert_dazu(m["liegenschaft"]):
            continue
        if kat["gruppe"] == "neutral" and cfg.get("neutrale_exportieren") != "1":
            continue
        konto = konto_fuer(m["kategorie"])
        if not konto or not bank:
            continue
        link, belegfeld = beleg_fuer("vv_buchung", m["id"])
        zeilen.append(datev.buchung_zeile(
            umsatz=m["betrag"] or 0,
            soll_haben="H" if kat["gruppe"] == "einnahme" else "S",
            konto=konto, gegenkonto=bank,
            belegdatum=m["datum"], belegfeld1=belegfeld[:36],
            buchungstext=(m["bezeichnung"] or kat["label"]),
            beleglink=link,
            kostenstelle=(m["liegenschaft"] or "") if kost_an else "",
            festschreibung=fest))

    # --- Mieteinnahmen: je Zahlung in Kaltmiete und Umlagen aufgeteilt ---
    # Dieselbe Aufteilung wie in der V+V-Aufstellung (Soll-Verhaeltnis der
    # Kondition des Mietmonats), damit Stapel und Anlage V zusammenpassen.
    konds: dict[int, list] = {}
    for k in c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"):
        konds.setdefault(k["mieter_id"], []).append(dict(k))
    konto_kalt = konto_fuer("e_miete")
    konto_umlage = konto_fuer("e_umlagen")
    verdichtung: dict[tuple, float] = {}
    for z in c.execute("""
        SELECT z.id, z.betrag, z.buchungsdatum, z.zugeordnet_monat, z.ist_nk_abrechnung,
               m.id AS mid, m.name AS mname, m.liegenschaft AS lg
        FROM zahlung z JOIN mieter m ON m.id = z.mieter_id
        WHERE z.ist_kaution = 0 AND z.buchungsdatum BETWEEN ? AND ?
        ORDER BY z.buchungsdatum, z.id
    """, (von, bis)):
        if not gehoert_dazu(z["lg"]) or not bank:
            continue
        betrag = z["betrag"] or 0
        if z["ist_nk_abrechnung"]:
            anteile = [("e_umlagen", betrag)]
        else:
            ym = z["zugeordnet_monat"] or (z["buchungsdatum"] or "")[:7]
            kond = kondition_fuer_monat(konds.get(z["mid"], []), ym) if ym else None
            soll_kalt = (kond["kaltmiete"] or 0) if kond else 0
            soll_nk = ((kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)) if kond else 0
            soll = soll_kalt + soll_nk
            if soll > 0:
                anteile = [("e_miete", betrag * soll_kalt / soll),
                           ("e_umlagen", betrag * soll_nk / soll)]
            else:
                anteile = [("e_miete", betrag)]
        for schluessel, teil in anteile:
            if round(teil, 2) == 0:
                continue
            konto = konto_kalt if schluessel == "e_miete" else konto_umlage
            if not konto:
                continue
            if cfg.get("einnahmen_einzeln") == "1":
                zeilen.append(datev.buchung_zeile(
                    umsatz=teil, soll_haben="H", konto=konto, gegenkonto=bank,
                    belegdatum=z["buchungsdatum"],
                    buchungstext=f"{z['mname']} {schluessel == 'e_miete' and 'Miete' or 'Umlagen'}",
                    kostenstelle=(z["lg"] or "") if kost_an else "",
                    festschreibung=fest))
            else:
                monat = (z["buchungsdatum"] or "")[:7]
                key = (monat, schluessel, z["lg"] or "")
                verdichtung[key] = verdichtung.get(key, 0) + teil

    for (monat, schluessel, lg), betrag in sorted(verdichtung.items()):
        if round(betrag, 2) == 0:
            continue
        konto = konto_kalt if schluessel == "e_miete" else konto_umlage
        if not konto:
            continue
        letzter = _monatsende(monat)
        zeilen.append(datev.buchung_zeile(
            umsatz=betrag, soll_haben="H", konto=konto, gegenkonto=bank,
            belegdatum=letzter,
            buchungstext=("Mieteinnahmen " if schluessel == "e_miete" else "Umlagen ") + monat,
            kostenstelle=lg if kost_an else "", festschreibung=fest))

    # --- AfA: eine Jahresbuchung je Objekt, gegen das Gebaeudekonto ---
    konto_afa = konto_fuer("wk_afa")
    konto_gebaeude = (cfg.get("konto_gebaeude") or "").strip()
    for afa in c.execute("SELECT * FROM vv_afa ORDER BY liegenschaft, bezeichnung"):
        if not gehoert_dazu(afa["liegenschaft"]):
            continue
        betrag = _afa_jahresbetrag(afa, jahr)
        if betrag <= 0 or not konto_afa:
            continue
        if not konto_gebaeude:
            hinweis = "Kein Gebäudekonto hinterlegt — AfA-Buchungen fehlen im Stapel."
            if hinweis not in probleme:
                probleme.append(hinweis)
            continue
        zeilen.append(datev.buchung_zeile(
            umsatz=betrag, soll_haben="S", konto=konto_afa, gegenkonto=konto_gebaeude,
            belegdatum=f"{jahr}-12-31", buchungstext=f"AfA {afa['bezeichnung']}"[:60],
            kostenstelle=(afa["liegenschaft"] or "") if kost_an else "",
            festschreibung=fest))

    return {"zeilen": zeilen, "belege": list(verwendete_belege.values()),
            "probleme": probleme}


def _monatsende(ym: str) -> str:
    jahr, monat = int(ym[:4]), int(ym[5:7])
    if monat == 12:
        return f"{jahr}-12-31"
    return (date(jahr, monat + 1, 1) - timedelta(days=1)).isoformat()


def _datev_dateiname(art: str, jahr: int, mandant) -> str:
    kuerzel = belege._slug(mandant["name"] if mandant else "Gesamt", 20)
    stempel = datetime.now().strftime("%Y%m%d-%H%M")
    if art == "belege":
        return f"belege_{kuerzel}_{jahr}_{stempel}.zip"
    return f"EXTF_Buchungsstapel_{kuerzel}_{jahr}_{stempel}.csv"


@app.route("/datev", methods=["GET", "POST"])
def datev_seite():
    """DATEV-Einstellungen, Kontenzuordnung und Export."""
    if request.method == "POST":
        f = request.form
        with db.conn() as c:
            if f.get("action") == "konten":
                for k in VV_KATEGORIEN:
                    wert = (f.get(f"konto_{k['key']}") or "").strip()
                    c.execute("""
                        INSERT INTO datev_konto (kategorie, konto) VALUES (?,?)
                        ON CONFLICT(kategorie) DO UPDATE SET konto = excluded.konto
                    """, (k["key"], wert))
                flash("Kontenzuordnung gespeichert.", "ok")
            elif f.get("action") == "konten_skr03":
                for key, konto in DATEV_KONTEN_SKR03.items():
                    c.execute("""
                        INSERT INTO datev_konto (kategorie, konto) VALUES (?,?)
                        ON CONFLICT(kategorie) DO UPDATE SET konto = excluded.konto
                    """, (key, konto))
                flash("SKR-03-Vorschlag eingesetzt — bitte mit der Kanzlei abgleichen.", "ok")
            elif f.get("action") == "mandant":
                c.execute("""
                    UPDATE mandant SET datev_beraternr=?, datev_mandantennr=? WHERE id=?
                """, ((f.get("datev_beraternr") or "").strip(),
                      (f.get("datev_mandantennr") or "").strip(),
                      int(f["mandant_id"])))
                flash("DATEV-Nummern gespeichert.", "ok")
            else:
                _datev_cfg_setzen(c, {
                    k: f.get(k, "0" if k in ("scan_verschieben", "festschreibung",
                                             "kostenstellen", "einnahmen_einzeln",
                                             "neutrale_exportieren") else "")
                    for k in DATEV_STANDARD})
                flash("Einstellungen gespeichert.", "ok")
        return redirect(url_for("datev_seite", jahr=request.args.get("jahr") or ""))

    jahr = _vv_jahr_arg()
    mid = _aktiver_mandant_id()
    with db.conn() as c:
        cfg = _datev_cfg(c)
        konten = _datev_konten(c)
        mandant = _datev_mandant(c, mid)
        vorschau = _datev_buchungen(c, jahr, mid, cfg, konten)
        exporte = c.execute(
            "SELECT * FROM datev_export ORDER BY id DESC LIMIT 15").fetchall()
        ohne_beleg = c.execute("""
            SELECT COUNT(*) AS n FROM ausgabe a
            WHERE a.kategorie IS NOT NULL AND a.kategorie != ''
              AND a.kategorie LIKE 'wk_%'
              AND a.buchungsdatum BETWEEN ? AND ?
              AND NOT EXISTS (SELECT 1 FROM beleg_link bl JOIN beleg b ON b.id = bl.beleg_id
                              WHERE bl.ziel_typ='ausgabe' AND bl.ziel_id = a.id
                                AND b.status != 'storniert')
        """, (f"{jahr}-01-01", f"{jahr}-12-31")).fetchone()["n"]
    return render_template(
        "datev.html", cfg=cfg, konten=konten, kategorien=VV_KATEGORIEN, jahr=jahr,
        jahre_range=_vv_jahre_range(), mandant=mandant, vorschau=vorschau,
        exporte=exporte, ohne_beleg=ohne_beleg, standard=DATEV_KONTEN_SKR03)


@app.route("/datev/export/<art>")
def datev_export(art):
    """Buchungsstapel (EXTF-CSV) oder Belegarchiv (ZIP) erzeugen."""
    if art not in ("buchungen", "belege"):
        abort(404)
    jahr = _vv_jahr_arg()
    mid = _aktiver_mandant_id()
    with db.conn() as c:
        cfg = _datev_cfg(c)
        konten = _datev_konten(c)
        mandant = _datev_mandant(c, mid)
        ergebnis = _datev_buchungen(c, jahr, mid, cfg, konten)
        von, bis = f"{jahr}-01-01", f"{jahr}-12-31"
        name = _datev_dateiname(art, jahr, mandant)
        try:
            if art == "buchungen":
                kopf_cfg = dict(cfg)
                if mandant:
                    kopf_cfg["beraternummer"] = mandant["datev_beraternr"] or ""
                    kopf_cfg["mandantennummer"] = mandant["datev_mandantennr"] or ""
                    kopf_cfg["exportiert_von"] = mandant["name"]
                daten = datev.buchungsstapel(
                    ergebnis["zeilen"], kopf_cfg, von, bis,
                    f"V+V {jahr}"[:30])
                mimetype = "text/csv"
                n = len(ergebnis["zeilen"])
            else:
                daten = datev.belegarchiv(
                    ergebnis["belege"],
                    f"Belege {mandant['name'] if mandant else 'alle Mandanten'} {jahr}")
                mimetype = "application/zip"
                n = len(ergebnis["belege"])
        except datev.DatevFehler as e:
            flash(str(e), "err")
            return redirect(url_for("datev_seite", jahr=jahr))
        c.execute("""
            INSERT INTO datev_export (art, jahr, mandant_id, von, bis, n_zeilen,
                                      dateiname, sha256)
            VALUES (?,?,?,?,?,?,?,?)
        """, (art, jahr, mid, von, bis, n, name,
              hashlib.sha256(daten).hexdigest()))
    return Response(daten, mimetype=mimetype, headers={
        "Content-Disposition": f'attachment; filename="{name}"'})


@app.route("/datev/verfahrensdokumentation")
def datev_verfahrensdoku():
    """Druckbare Verfahrensdokumentation — die GoBD verlangen sie fuer die
    ersetzende Aufbewahrung gescannter Belege."""
    with db.conn() as c:
        cfg = _datev_cfg(c)
        mandanten = c.execute("SELECT * FROM mandant ORDER BY name").fetchall()
        stand = c.execute("""
            SELECT COUNT(*) AS n, MIN(erfasst_am) AS seit FROM beleg
        """).fetchone()
    return render_template("verfahrensdoku.html", cfg=cfg, mandanten=mandanten,
                           stand=stand, ocr=belege.ocr_verfuegbar(),
                           heute=date.today())


# ---------- Einheiten mit Belegung (Grundlage fuer Leerstand/Finanzen) ----------

def _einheiten_mit_belegung(c, where: str = "", params=()) -> list[dict]:
    """Wohneinheiten inkl. Belegung: aktueller Mieter, Historie, leer-Flag.

    Eine Einheit gilt als belegt, wenn ein Wohnungs-Mietverhaeltnis existiert,
    dessen Zeitraum heute einschliesst. Stellplatz- und Garagenmieter bleiben
    aussen vor, auch wenn sie an derselben Einheit haengen — sonst sieht eine
    leere Wohnung mit vermieteter Garage voll aus."""
    heute = date.today().isoformat()
    einheiten = c.execute(
        f"SELECT * FROM wohneinheit WHERE 1=1{where} "
        "ORDER BY liegenschaft, CASE etage WHEN 'EG' THEN 0 ELSE CAST(etage AS INTEGER) END, qm",
        params
    ).fetchall()
    historie: dict[int, list] = {}
    for m in c.execute("""
        SELECT id, name, mietbeginn, mietende, aktiv, wohneinheit_id
        FROM mieter WHERE wohneinheit_id IS NOT NULL
          AND COALESCE(typ,'wohnung') = 'wohnung'
        ORDER BY mietbeginn IS NULL, mietbeginn DESC
    """).fetchall():
        historie.setdefault(m["wohneinheit_id"], []).append(dict(m))

    out = []
    for we in einheiten:
        d = dict(we)
        h = historie.get(we["id"], [])
        d["historie"] = h
        d["aktueller_mieter"] = next(
            (x for x in h
             if (not x["mietende"] or x["mietende"] >= heute)
             and (x["mietbeginn"] or "") <= heute), None)
        d["leer"] = d["aktueller_mieter"] is None
        out.append(d)
    return out


# ---------- Darlehen & Finanzuebersicht ----------

# Darlehens-Abbuchungen aus Outbank haben einen sehr regelmaessigen Zweck:
# "Rechnung Darl.-Leistung 6220082863 Fuer 01.06.2026 - 30.06.2026
#  Saldo: 130.194,72- Zinssatz 2,290% Tilgung 632,34 Zinsen 249,66 ..."
# Daraus holen wir Restschuld/Zins/Tilgung/Zinsen - ohne sie je zu speichern.
_DARL_NR     = re.compile(r"Darl\.-Leistung\s+(\d+)")
_DARL_SALDO  = re.compile(r"Saldo:\s*([\d.]+,\d+)")
_DARL_ZINS   = re.compile(r"Zinssatz\s*([\d,]+)\s*%")
_DARL_TILG   = re.compile(r"Tilgung\s*([\d.]*\d+,\d+)")
_DARL_ZINSEN = re.compile(r"Zinsen\s*([\d.]*\d+,\d+)")


def _darl_num(s):
    if not s:
        return None
    try:
        return float(s.replace(".", "").replace(",", "."))
    except ValueError:
        return None


def _darlehen_kennzahlen(c) -> dict:
    """Live-Finanzkennzahlen je Darlehensnummer aus den importierten Abbuchungen.
    Nichts davon wird gespeichert (wie beim Zaehlerverbrauch): die juengste Rate
    liefert Restschuld/Zins/Rate, die letzten 365 Tage die Jahres-Tilgung/-Zinsen."""
    heute = date.today()
    rows = c.execute(
        "SELECT buchungsdatum, betrag, zweck, name, konto FROM ausgabe "
        "WHERE zweck LIKE '%Darl.-Leistung%' ORDER BY buchungsdatum DESC, id DESC"
    ).fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        z = r["zweck"] or ""
        m = _DARL_NR.search(z)
        if not m:
            continue
        nr = m.group(1)
        try:
            tage = (heute - datetime.fromisoformat(r["buchungsdatum"]).date()).days
        except Exception:
            tage = 99999
        d = out.get(nr)
        if d is None:
            saldo = _DARL_SALDO.search(z)
            zins = _DARL_ZINS.search(z)
            d = {
                # name aus der Buchung = Darlehensnehmer, bei Alt-Darlehen
                # gelegentlich die Bank. Wichtig fuer die steuerliche Zuordnung.
                "nr": nr, "nehmer": r["name"],
                "konto": r["konto"],
                "konto_kurz": ("…" + (r["konto"] or "")[-4:]) if r["konto"] else None,
                "restschuld": _darl_num(saldo.group(1)) if saldo else None,
                "zins": _darl_num(zins.group(1)) if zins else None,
                "rate": abs(r["betrag"] or 0),
                "letzte_zahlung": r["buchungsdatum"],
                "aktiv_auto": tage < 120,
                "tilgung_jahr": 0.0, "zinsen_jahr": 0.0, "n_raten": 0,
            }
            out[nr] = d
        d["n_raten"] += 1
        if tage < 365:
            t = _DARL_TILG.search(z)
            zn = _DARL_ZINSEN.search(z)
            d["tilgung_jahr"] += (_darl_num(t.group(1)) or 0) if t else 0
            d["zinsen_jahr"] += (_darl_num(zn.group(1)) or 0) if zn else 0
    return out


def _darlehen_sync(c) -> int:
    """Legt fuer jede in den Abbuchungen gefundene, noch unbekannte Darlehensnummer
    einen Stammdatensatz an (aktiv-Vorschlag aus dem letzten Zahlungsdatum).
    Finanzwerte werden NICHT gespeichert. Gibt die Zahl der neu angelegten zurueck."""
    kz = _darlehen_kennzahlen(c)
    vorhanden = {r["darlehen_nr"] for r in c.execute("SELECT darlehen_nr FROM darlehen")}
    neu = 0
    for nr, d in kz.items():
        if nr in vorhanden:
            continue
        c.execute("INSERT INTO darlehen (darlehen_nr, aktiv) VALUES (?,?)",
                  (nr, 1 if d["aktiv_auto"] else 0))
        neu += 1
    return neu


def _darlehen_liste(c, nur_sichtbare: bool = True) -> list[dict]:
    """Stammdaten + Live-Kennzahlen je Darlehen, nach sichtbaren Liegenschaften
    gefiltert. Bei aktivem Mandanten-/Liegenschaftsfilter bleiben noch nicht
    zugeordnete Darlehen aussen vor (sie gehoeren keiner Liegenschaft)."""
    kz = _darlehen_kennzahlen(c)
    rows = c.execute(
        "SELECT * FROM darlehen "
        "ORDER BY aktiv DESC, zinsbindung_bis IS NULL, zinsbindung_bis, darlehen_nr"
    ).fetchall()
    heute = date.today()
    out = []
    for r in rows:
        d = dict(r)
        k = kz.get(r["darlehen_nr"], {})
        d["nehmer"] = k.get("nehmer")
        d["konto_kurz"] = k.get("konto_kurz")
        d["restschuld"] = k.get("restschuld")
        d["zins_ist"] = k.get("zins")
        d["rate_ist"] = k.get("rate")
        d["tilgung_jahr"] = k.get("tilgung_jahr", 0.0)
        d["zinsen_jahr"] = k.get("zinsen_jahr", 0.0)
        d["letzte_zahlung"] = k.get("letzte_zahlung")
        d["in_daten"] = r["darlehen_nr"] in kz
        d["ablauf_tage"] = None
        if r["zinsbindung_bis"]:
            try:
                d["ablauf_tage"] = (datetime.fromisoformat(r["zinsbindung_bis"]).date() - heute).days
            except Exception:
                pass
        out.append(d)
    if nur_sichtbare:
        ids = _sichtbare_liegenschaft_ids()
        if ids is not None:
            out = [d for d in out if d["liegenschaft_id"] in ids]
    return out


def _offene_posten(c) -> dict:
    """Mietrueckstaende laufender Wohnungs-Mieter ueber die GESAMTE Mietzeit:
    alle zugeordneten Mietzahlungen (ohne Kaution/NK-Abrechnung) minus Soll
    aller aktiven Monate. Nur echte Rueckstaende (Saldo < 0) zaehlen.
    Der laufende Monat zaehlt erst mit, wenn er faellig und eingelesen ist (wie im Dashboard)."""
    ids = _sichtbare_liegenschaft_ids()
    lg_sql, lg_p = "", []
    if ids is not None:
        if not ids:
            return {"summe": 0.0, "anzahl": 0, "details": []}
        ph = ",".join("?" * len(ids))
        lg_sql = f" AND m.liegenschaft_id IN ({ph})"
        lg_p = list(ids)
    heute = date.today()
    heute_iso = heute.isoformat()
    mieter = c.execute(
        f"SELECT * FROM mieter m WHERE aktiv=1 AND COALESCE(typ,'wohnung')='wohnung'{lg_sql} "
        "AND COALESCE(mietbeginn,'') <= ? "
        "AND (mietende IS NULL OR mietende >= ?)",
        lg_p + [heute_iso, heute_iso]
    ).fetchall()
    konds: dict[int, list] = {}
    for k in c.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"):
        konds.setdefault(k["mieter_id"], []).append(dict(k))
    ende = date(heute.year, heute.month, 1)
    if _monat_noch_offen(c, heute)[0]:
        ende = (ende - timedelta(days=1)).replace(day=1)
    zahl: dict[int, dict[str, float]] = {}
    for z in c.execute(
        "SELECT mieter_id, zugeordnet_monat AS ym, SUM(betrag) s FROM zahlung "
        "WHERE mieter_id IS NOT NULL AND zugeordnet_monat <= ? "
        "AND COALESCE(ist_kaution,0)=0 AND COALESCE(ist_nk_abrechnung,0)=0 "
        "GROUP BY mieter_id, zugeordnet_monat", (f"{ende:%Y-%m}",)
    ):
        zahl.setdefault(z["mieter_id"], {})[z["ym"]] = z["s"] or 0.0
    summe = 0.0
    details = []
    for m in mieter:
        mk = konds.get(m["id"], [])
        try:
            # ohne Mietbeginn: ab der ersten Zahlung, sonst ab der ersten hinterlegten Miete
            ab = m["mietbeginn"] or min(zahl.get(m["id"]) or [k["gueltig_ab"] for k in mk if k["gueltig_ab"] > "1990"])
            start = date(int(ab[:4]), int(ab[5:7]), 1)
        except Exception:
            continue
        kum_soll = 0.0
        for ym in month_iter(start, ende):
            if mieter_aktiv_im_monat(m, ym):
                kd = kondition_fuer_monat(mk, ym)
                if kd:
                    kum_soll += (kd["kaltmiete"] or 0) + (kd["nk_vorauszahlung"] or 0) + (kd["hk_vorauszahlung"] or 0)
        kum_ist = sum(b for ym, b in zahl.get(m["id"], {}).items() if not miete_unbekannt(m, mk, ym))
        saldo = round(kum_ist - kum_soll, 2)
        if saldo < -0.5:
            summe += -saldo
            details.append({"name": m["name"], "saldo": saldo,
                            "we": (m["wohneinheit_id"])})
    details.sort(key=lambda d: d["saldo"])
    return {"summe": round(summe, 2), "anzahl": len(details), "details": details[:8]}


@app.route("/finanzen")
def finanzen():
    """Grafisches Finanz-Dashboard: Hauswert vs. Darlehen, Beleihung, Mieten,
    Leerstand. Respektiert den Mandanten-/Liegenschaftsfilter."""
    with db.conn() as c:
        _darlehen_sync(c)
        lg_sql, lg_p = _lg_bedingung_id("id")
        lgs = c.execute(
            f"SELECT * FROM liegenschaft WHERE 1=1{lg_sql} ORDER BY name", lg_p
        ).fetchall()
        darlehen = _darlehen_liste(c)

        rest_je_lg: dict[int, float] = {}
        rest_unzugeordnet = 0.0
        for d in darlehen:
            if not d["aktiv"] or not d["restschuld"]:
                continue
            if d["liegenschaft_id"]:
                rest_je_lg[d["liegenschaft_id"]] = rest_je_lg.get(d["liegenschaft_id"], 0.0) + d["restschuld"]
            else:
                rest_unzugeordnet += d["restschuld"]

        objekte = []
        wert_sum = rest_zug_sum = 0.0
        for lg in lgs:
            wert = lg["immobilienwert"] or 0
            rest = rest_je_lg.get(lg["id"], 0.0)
            wert_sum += wert
            rest_zug_sum += rest
            objekte.append({
                "name": lg["name"], "wert": wert, "restschuld": rest,
                "eigenkapital": wert - rest,
                "beleihung": round(100.0 * rest / wert, 1) if wert else 0.0,
            })
        rest_sum = rest_zug_sum + rest_unzugeordnet

        # Darlehens-Jahreswerte (nur aktive)
        zins_jahr = sum(d["zinsen_jahr"] for d in darlehen if d["aktiv"])
        tilg_jahr = sum(d["tilgung_jahr"] for d in darlehen if d["aktiv"])
        rate_monat = sum(d["rate_ist"] or 0 for d in darlehen if d["aktiv"])
        n_aktiv = sum(1 for d in darlehen if d["aktiv"] and d["in_daten"])
        # bald auslaufende Zinsbindung (<= 18 Monate)
        ablauf_bald = [d for d in darlehen if d["aktiv"] and d["ablauf_tage"] is not None and d["ablauf_tage"] <= 548]
        ablauf_bald.sort(key=lambda d: d["ablauf_tage"])

        # Mieteinnahmen: Monatssoll laufender Wohnungs-Mieter
        we_sql, we_p = _lg_bedingung_id("m.liegenschaft_id")
        heute_iso = date.today().isoformat()
        laufende = c.execute(
            f"SELECT * FROM mieter m WHERE aktiv=1{we_sql} "
            "AND (mietbeginn IS NULL OR mietbeginn <= ?) "
            "AND (mietende IS NULL OR mietende >= ?)",
            we_p + [heute_iso, heute_iso]
        ).fetchall()
        monat_kalt = monat_nk = 0.0
        for m in laufende:
            k = _aktuelle_kondition(c, m["id"], heute_iso)
            if k:
                monat_kalt += (k["kaltmiete"] or 0)
                monat_nk += (k["nk_vorauszahlung"] or 0) + (k["hk_vorauszahlung"] or 0)

        posten = _offene_posten(c)

        # Leerstand
        le_sql, le_p = _lg_bedingung_id("liegenschaft_id")
        einh = _einheiten_mit_belegung(c, le_sql, le_p)
        n_ges = len(einh)
        n_leer = sum(1 for e in einh if e["leer"])
        leer = {
            "gesamt": n_ges, "leer": n_leer, "vermietet": n_ges - n_leer,
            "quote_leer": round(100.0 * n_leer / n_ges, 1) if n_ges else 0.0,
        }

    kennzahlen = {
        "wert": wert_sum, "restschuld": rest_sum,
        "eigenkapital": wert_sum - rest_sum,
        "beleihung": round(100.0 * rest_sum / wert_sum, 1) if wert_sum else 0.0,
        "rest_unzugeordnet": rest_unzugeordnet,
        "zins_jahr": zins_jahr, "tilg_jahr": tilg_jahr,
        "rate_monat": rate_monat, "n_darlehen": n_aktiv,
        "monat_kalt": monat_kalt, "monat_nk": monat_nk,
        "monat_warm": monat_kalt + monat_nk,
        "jahr_kalt": monat_kalt * 12,
    }
    return render_template("finanzen.html", k=kennzahlen, objekte=objekte,
                           darlehen=darlehen, ablauf_bald=ablauf_bald,
                           posten=posten, leer=leer)


@app.route("/darlehen")
def darlehen_liste():
    """Stammdaten aller Darlehen (neu erkannte werden automatisch angelegt)."""
    with db.conn() as c:
        neu = _darlehen_sync(c)
        darlehen = _darlehen_liste(c)
        lgs = c.execute("SELECT id, name FROM liegenschaft ORDER BY name").fetchall()
    if neu:
        flash(f"{neu} neue(s) Darlehen aus den Abbuchungen erkannt.", "ok")
    return render_template("darlehen.html", darlehen=darlehen, liegenschaften=lgs)


@app.route("/darlehen/<int:did>", methods=["POST"])
def darlehen_speichern(did):
    """Stammdaten eines Darlehens aktualisieren (Zuordnung, Zinsbindung, Bank …)."""
    f = request.form
    lg_raw = (f.get("liegenschaft_id") or "").strip()
    with db.conn() as c:
        lg_name = None
        lg_id = None
        if lg_raw.isdigit():
            row = c.execute("SELECT id, name FROM liegenschaft WHERE id=?", (int(lg_raw),)).fetchone()
            if row:
                lg_id, lg_name = row["id"], row["name"]
        c.execute(
            "UPDATE darlehen SET bank=?, liegenschaft=?, liegenschaft_id=?, "
            "ursprungsbetrag=?, zinsbindung_bis=?, sollzins=?, rate_soll=?, "
            "notiz=?, aktiv=? WHERE id=?",
            (clean_str(f.get("bank")), lg_name, lg_id,
             _float_oder_none(f.get("ursprungsbetrag")),
             clean_str(f.get("zinsbindung_bis")),
             _float_oder_none(f.get("sollzins")),
             _float_oder_none(f.get("rate_soll")),
             clean_str(f.get("notiz")),
             1 if f.get("aktiv") else 0, did)
        )
    flash("Darlehen gespeichert.", "ok")
    return redirect(request.referrer or url_for("darlehen_liste"))


# ---------- Jinja-Filter ----------

@app.template_filter("euro0")
def euro0(value):
    """Ganze Euro fuer Kennzahlen und Diagramme: 9.290"""
    return f"{round(value or 0):,}".replace(",", ".")


@app.template_filter("eur")
def eur(value):
    if value is None:
        return ""
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def parse_de_number(s: str) -> float:
    """Parst deutsch formatierte Zahlen ("1.097,89") und normale Floats.
    Enthaelt das Komma → Punkte sind Tausendertrennzeichen, Komma = Dezimal."""
    s = (s or "").strip()
    if not s:
        return 0.0
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


@app.template_filter("ymlabel")
def ymlabel(ym: str):
    monate = ["", "Jan", "Feb", "Mär", "Apr", "Mai", "Jun",
              "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]
    try:
        y, m = monat_norm(ym).split("-")
        return f"{monate[int(m)]} {y[2:]}"
    except (ValueError, AttributeError):
        return ym or ""  # kaputter Altwert: anzeigen statt die ganze Seite abstuerzen lassen


@app.template_filter("nnvn")
def nnvn(name):
    """Fuer Abrechnungen: 'Nachname, Vorname'. Laesst zusammengesetzte Namen
    bewusst unveraendert — Namen mit Komma (Paare / schon Nachname-zuerst),
    Sammelbezeichnungen (Familie, Eheleute, Erbengemeinschaft) und Firmen."""
    if not name:
        return name or ""
    n = str(name).strip()
    if "," in n:
        return n
    low = n.lower()
    praefixe = ("familie ", "fam. ", "fam ", "eheleute ", "erbengemeinschaft",
                "herr ", "frau ", "wg ", "wohngemeinschaft ")
    firmen = ("gmbh", "gbr", " ug", "e.k", "e.v", " ag", " kg", " ohg", " co",
              "mbh", "gesellschaft", "verwaltung", "immobilien", "stiftung", "verein")
    if low.startswith(praefixe) or any(f in low for f in firmen):
        return n
    # Angehaengte Zusaetze wie "(Garage)" oder eine Laufnummer ("Marco Rossi 2") sind kein Nachname
    m = re.match(r"^(.*?)((?:\s+(?:\([^)]*\)|\d+))*)$", n)
    kern, zusatz = m.group(1), m.group(2)
    teile = kern.split()
    # "Garage – Birkenstr. 7a" oder "SP 1 – 7 Birkenstr." sind Objekte, keine Personen
    if len(teile) < 2 or re.search(r"\d|\s[–-]\s", kern):
        return n
    return f"{teile[-1]}, {' '.join(teile[:-1])}{zusatz}"


@app.template_filter("dedeu")
def dedeu(iso: str | None):
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y")
    except Exception:
        return iso


@app.template_filter("tagvorher")
def tagvorher(iso: str | None):
    """Vortag eines ISO-Datums (fuer 'gueltig bis' = Folgekondition-Start - 1 Tag)."""
    if not iso:
        return ""
    try:
        return (date.fromisoformat(iso) - timedelta(days=1)).isoformat()
    except Exception:
        return iso


# ---------- Mieterhöhungs-Anschreiben ----------

BRIEFE_DIR = Path(__file__).parent / "briefe"


def _aktuelle_kondition(c, mieter_id: int, datum_iso: str):
    """Juengste Kondition mit gueltig_ab <= datum_iso. None, wenn keine."""
    row = c.execute(
        "SELECT * FROM kondition WHERE mieter_id=? AND gueltig_ab <= ? "
        "ORDER BY gueltig_ab DESC LIMIT 1",
        (mieter_id, datum_iso),
    ).fetchone()
    return row


def _default_anrede(name: str) -> str:
    """Heuristik: Paar wenn Komma/'und' im Namen, sonst 'Frau' als Platzhalter
    (der Anwender korrigiert)."""
    if "," in name or " und " in name.lower():
        return "Eheleute_HundF"
    return "Frau"


def _laufende_mieter_einer_liegenschaft(c, liegenschaft: str, datum_iso: str):
    """Aktive Mieter dieser Liegenschaft, deren Mietverhaeltnis am Datum laeuft."""
    rows = c.execute(
        "SELECT * FROM mieter "
        "WHERE aktiv = 1 AND liegenschaft = ? "
        "  AND (mietbeginn IS NULL OR mietbeginn <= ?) "
        "  AND (mietende   IS NULL OR mietende   >= ?) "
        "ORDER BY nachname(name)",
        (liegenschaft, datum_iso, datum_iso),
    ).fetchall()
    return rows


def _mh_form_defaults(today: date) -> dict:
    from datetime import timedelta
    wirksam = date(today.year + (today.month + 3) // 12,
                   ((today.month + 3 - 1) % 12) + 1, 1)
    zust = date(wirksam.year, wirksam.month, 1) - timedelta(days=1)
    return {
        "absender_1":     "",
        "absender_2":     "",
        "absender_3":     "",
        "unterschrift":   "",
        "empf_strasse":   "",
        "empf_plz_ort":   "",
        "briefdatum":     today.isoformat(),
        "wirksam_ab":     wirksam.isoformat(),
        "zustimmung_bis": zust.isoformat(),
        "stadt":          "",
        "mietspiegel_neu": str(today.year),
        "mietspiegel_alt": str(today.year - 2),
        "prozent":        "5",
        "text_intro":       mhdocx.DEFAULT_INTRO,
        "text_begruendung": mhdocx.DEFAULT_BEGRUENDUNG,
        "text_bitte":       mhdocx.DEFAULT_BITTE,
        "text_nk":          mhdocx.DEFAULT_NK,
        "text_schluss":     mhdocx.DEFAULT_SCHLUSS,
    }


def _mh_vorbelegung_aus_liegenschaft(form: dict, lg_rows, liegenschaft: str):
    lg = next((l for l in lg_rows if l["name"] == liegenschaft), None)
    if lg and lg["adresse"]:
        teile = [t.strip() for t in lg["adresse"].split(",")]
        if len(teile) >= 2:
            if re.match(r"\d{5}", teile[0]):
                form["empf_plz_ort"] = teile[0]
                form["empf_strasse"] = ", ".join(teile[1:]).strip()
            else:
                form["empf_strasse"] = teile[0]
                form["empf_plz_ort"] = ", ".join(teile[1:]).strip()
        else:
            form["empf_strasse"] = lg["adresse"]
    m = re.search(r"\d{5}\s+(.+)", form["empf_plz_ort"])
    if m:
        form["stadt"] = m.group(1).strip()


def _mh_form_from_request(defaults: dict) -> dict:
    """Form-Dict aus request.form aufbauen — leere Felder fallen auf Default zurueck."""
    out = dict(defaults)
    for k in defaults.keys():
        v = request.form.get(k)
        if v is not None:
            out[k] = v
    return out


def _mh_build_mieter_zeilen(c, liegenschaft: str, datum_iso: str, vom_request: bool):
    """Liste der Mieter-Eingabezeilen. Wenn vom_request, werden checked/erh/anrede
    aus request.form uebernommen, sonst aus Defaults (checked = alles mit Kondition)."""
    zeilen = []
    for m in _laufende_mieter_einer_liegenschaft(c, liegenschaft, datum_iso):
        kond = _aktuelle_kondition(c, m["id"], datum_iso)
        kalt = float(kond["kaltmiete"]) if kond and kond["kaltmiete"] else None
        if vom_request:
            checked     = request.form.get(f"mieter_{m['id']}") == "1"
            erh         = request.form.get(f"mieter_{m['id']}_erh") or ""
            anrede_code = request.form.get(f"mieter_{m['id']}_anrede") or _default_anrede(m["name"])
        else:
            checked     = kalt is not None
            erh         = ""
            anrede_code = _default_anrede(m["name"])
        zeilen.append({
            "id": m["id"], "name": m["name"], "kalt": kalt,
            "erh": erh, "checked": checked, "anrede_code": anrede_code,
        })
    return zeilen


def _mh_render_form(today, lg_rows, form, liegenschaft, mieter_zeilen):
    return render_template(
        "mieterhoehung.html",
        liegenschaften=lg_rows, liegenschaft=liegenschaft,
        mieter_zeilen=mieter_zeilen, form=form,
        anrede_options=mhdocx.ANREDE_OPTIONS,
        zuletzt_erzeugt=None,
    )


def _mh_build_ctx_briefe(form: dict, liegenschaft: str):
    """Aus Form-Werten ctx + briefe + skipped + wirksam_ab(date) bauen.
    Wirft ValueError bei ungueltigem Datum."""
    briefdatum     = date.fromisoformat(form["briefdatum"])
    wirksam_ab     = date.fromisoformat(form["wirksam_ab"])
    zustimmung_bis = date.fromisoformat(form["zustimmung_bis"])

    ctx = {
        "absender":          [z for z in (form["absender_1"], form["absender_2"], form["absender_3"]) if z.strip()],
        "unterschrift":      form["unterschrift"].strip(),
        "empf_strasse":      form["empf_strasse"].strip(),
        "empf_plz_ort":      form["empf_plz_ort"].strip(),
        "stadt":             form["stadt"].strip(),
        "mietspiegel_neu":   form["mietspiegel_neu"].strip(),
        "mietspiegel_alt":   form["mietspiegel_alt"].strip(),
        "prozent_txt":       form["prozent"].strip().replace(".", ","),
        "briefdatum_txt":    mhdocx.datum_lang(briefdatum),
        "wirksam_ab_txt":    mhdocx.datum_lang(wirksam_ab),
        "wirksam_ab_kurz":   mhdocx.datum_kurz(wirksam_ab),
        "zustimmung_bis_txt": mhdocx.datum_lang(zustimmung_bis),
        "text_intro":        form["text_intro"]       or mhdocx.DEFAULT_INTRO,
        "text_begruendung":  form["text_begruendung"] or mhdocx.DEFAULT_BEGRUENDUNG,
        "text_bitte":        form["text_bitte"]       or mhdocx.DEFAULT_BITTE,
        "text_nk":           form["text_nk"]          or mhdocx.DEFAULT_NK,
        "text_schluss":      form["text_schluss"]     or mhdocx.DEFAULT_SCHLUSS,
    }

    briefe, skipped = [], []
    with db.conn() as c:
        for m in _laufende_mieter_einer_liegenschaft(c, liegenschaft, wirksam_ab.isoformat()):
            if request.form.get(f"mieter_{m['id']}") != "1":
                continue
            erh_raw = (request.form.get(f"mieter_{m['id']}_erh") or "").strip().replace(",", ".")
            try:
                erh = float(erh_raw)
            except ValueError:
                erh = 0.0
            if erh <= 0:
                skipped.append(f"{m['name']} (keine Erhöhung eingetragen)")
                continue
            kond = _aktuelle_kondition(c, m["id"], wirksam_ab.isoformat())
            if not kond or not kond["kaltmiete"]:
                skipped.append(f"{m['name']} (keine Kondition zum {wirksam_ab})")
                continue
            briefe.append({
                "name_db":        m["name"],
                "anrede_code":    (request.form.get(f"mieter_{m['id']}_anrede") or "Frau").strip(),
                "kaltmiete_alt":  float(kond["kaltmiete"]),
                "erhoehung":      erh,
            })
    return ctx, briefe, skipped, wirksam_ab


@app.route("/mieterhoehung", methods=["GET", "POST"])
def mieterhoehung():
    """Eigener Reiter: Anschreiben fuer Mieterhoehung erzeugen.

    POST mit aktion=vorschau (Default-Button im Form): Vorschau-Seite.
    POST mit aktion=generieren (von Vorschau): docx schreiben + Download.
    POST mit aktion=editieren (Zurueck-Button von Vorschau): Form mit Werten.
    """
    today = date.today()
    BRIEFE_DIR.mkdir(parents=True, exist_ok=True)
    with db.conn() as c:
        _mh_lgsql, _mh_lgp = _lg_bedingung_id("id")
        lg_rows = c.execute(
            f"SELECT name, adresse FROM liegenschaft WHERE 1=1{_mh_lgsql} ORDER BY name", _mh_lgp
        ).fetchall()

    defaults = _mh_form_defaults(today)
    wirksam_default_iso = defaults["wirksam_ab"]
    aktion = request.form.get("aktion", "").strip() if request.method == "POST" else ""

    # ----- GET (frisch) -----
    if request.method == "GET":
        liegenschaft = (request.args.get("liegenschaft") or "").strip()
        form = dict(defaults)
        mieter_zeilen = []
        if liegenschaft:
            _mh_vorbelegung_aus_liegenschaft(form, lg_rows, liegenschaft)
            with db.conn() as c:
                mieter_zeilen = _mh_build_mieter_zeilen(c, liegenschaft, wirksam_default_iso, vom_request=False)
        return _mh_render_form(today, lg_rows, form, liegenschaft, mieter_zeilen)

    # ----- POST: gemeinsame Vor-Verarbeitung -----
    liegenschaft = (request.form.get("liegenschaft") or "").strip()
    form = _mh_form_from_request(defaults)

    # ----- aktion = editieren: Form mit eingegebenen Werten wieder anzeigen -----
    if aktion == "editieren":
        try:
            wirksam_iso = date.fromisoformat(form["wirksam_ab"]).isoformat()
        except ValueError:
            wirksam_iso = wirksam_default_iso
        with db.conn() as c:
            mieter_zeilen = _mh_build_mieter_zeilen(c, liegenschaft, wirksam_iso, vom_request=True)
        return _mh_render_form(today, lg_rows, form, liegenschaft, mieter_zeilen)

    # ----- aktion = vorschau ODER generieren: ctx + briefe bauen -----
    try:
        ctx, briefe, skipped, wirksam_ab = _mh_build_ctx_briefe(form, liegenschaft)
    except (TypeError, ValueError):
        flash("Bitte gültige Datumsangaben eintragen.", "err")
        with db.conn() as c:
            mieter_zeilen = _mh_build_mieter_zeilen(c, liegenschaft, wirksam_default_iso, vom_request=True)
        return _mh_render_form(today, lg_rows, form, liegenschaft, mieter_zeilen)

    if not briefe:
        flash("Es wurden keine Briefe erzeugt — bitte mindestens einen Mieter "
              "mit Erhöhung anwählen.", "err")
        with db.conn() as c:
            mieter_zeilen = _mh_build_mieter_zeilen(c, liegenschaft, wirksam_ab.isoformat(), vom_request=True)
        return _mh_render_form(today, lg_rows, form, liegenschaft, mieter_zeilen)

    # ----- aktion = generieren: docx schreiben -----
    if aktion == "generieren":
        liegen_slug = re.sub(r"[^A-Za-z0-9]+", "_", liegenschaft).strip("_").lower()
        fname = f"{wirksam_ab.strftime('%Y-%m')}_mieterhoehung_{liegen_slug}.docx"
        out_path = BRIEFE_DIR / fname
        n = mhdocx.build_docx(ctx, briefe, str(out_path))
        msg = f"{n} Brief(e) erzeugt: {fname}"
        if skipped:
            msg += " — übersprungen: " + ", ".join(skipped)
        flash(msg, "ok")
        return redirect(url_for("mieterhoehung_download", filename=fname))

    # ----- aktion = vorschau (Default) -----
    # Beispielbrief: erster Brief in der Liste, mit gerenderten Bausteinen
    beispiel = briefe[0]
    beispiel_adress, beispiel_anrede = mhdocx.build_adresse_und_anrede(
        beispiel["name_db"], beispiel["anrede_code"]
    )
    text_rendered = {
        "intro":       mhdocx.render_text(ctx["text_intro"],       ctx),
        "begruendung": mhdocx.render_text(ctx["text_begruendung"], ctx),
        "bitte":       mhdocx.render_text(ctx["text_bitte"],       ctx),
        "nk":          mhdocx.render_text(ctx["text_nk"],          ctx),
        "schluss":     mhdocx.render_text(ctx["text_schluss"],     ctx),
    }
    # Zusatzinfo pro Empfänger fuer Übersichts-Tabelle
    empfaenger = []
    for b in briefe:
        ad, an = mhdocx.build_adresse_und_anrede(b["name_db"], b["anrede_code"])
        empfaenger.append({
            "adress_zeile1": ad[0] if ad else b["name_db"],
            "adress_zeile2": ad[1] if len(ad) > 1 else "",
            "anrede": an,
            "alt": b["kaltmiete_alt"],
            "erh": b["erhoehung"],
            "neu": b["kaltmiete_alt"] + b["erhoehung"],
        })
    return render_template(
        "mieterhoehung_vorschau.html",
        ctx=ctx, briefe=briefe, skipped=skipped, empfaenger=empfaenger,
        form=form, liegenschaft=liegenschaft,
        beispiel_adress=beispiel_adress, beispiel_anrede=beispiel_anrede,
        beispiel_alt=beispiel["kaltmiete_alt"], beispiel_erh=beispiel["erhoehung"],
        beispiel_neu=beispiel["kaltmiete_alt"] + beispiel["erhoehung"],
        text_rendered=text_rendered,
    )


@app.route("/mieterhoehung/download/<path:filename>")
def mieterhoehung_download(filename: str):
    """Liefert eine erzeugte .docx-Datei zum Download.
    Beschraenkt auf Dateien im `briefe/`-Ordner mit `.docx`-Endung."""
    if not filename.endswith(".docx"):
        abort(404)
    BRIEFE_DIR.mkdir(parents=True, exist_ok=True)
    return send_from_directory(BRIEFE_DIR, filename, as_attachment=True)


# ---------- Demo-Reset ----------

@app.route("/demo/reset", methods=["POST"])
def demo_reset():
    """Setzt die Demo-Datenbank des aktuellen Nutzers zurück."""
    if LOCAL_ONLY:
        abort(404)
    else:
        user = session.get("demo_user")
        if not user:
            return redirect(url_for("demo_login"))
        target = _user_db_path(user)
    if target.exists():
        target.unlink()
    # Hochgeladene Dokumente gehoeren zur alten DB; ohne sie waeren es Waisen.
    import shutil
    if _kennung(user) and _kennung(user) not in RESERVIERTE_KENNUNGEN:
        shutil.rmtree(DATA_DIR / "dokumente" / _kennung(user), ignore_errors=True)
    _create_user_db(target)
    db.DB_PATH = target
    flash("Demo-Daten wurden zurückgesetzt.", "ok")
    return redirect(url_for("dashboard"))


# ---------- App-Start ----------


if __name__ == "__main__":
    db.init()
    # Standard: alle Interfaces (LAN/Tailscale erreichbar). LOCAL_ONLY=1 → nur 127.0.0.1.
    host = "127.0.0.1" if LOCAL_ONLY else "0.0.0.0"
    # debug=False, weil die App im LAN erreichbar ist (kein Debugger ueber Netz).
    app.run(host="127.0.0.1", port=5052, debug=False)
