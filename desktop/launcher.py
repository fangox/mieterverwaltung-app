"""Desktop-Launcher fuer die Mieterverwaltung (macOS und Windows).

Startet den lokalen Flask-Server (nur 127.0.0.1) im Hintergrund und oeffnet die
Verwaltung im Standardbrowser. Die App hat ein Dock-Symbol: ein Klick darauf (oder
ein erneuter Doppelklick auf die App) oeffnet die Verwaltung wieder, Beenden ueber
das Dock-Menue oder Cmd+Q. Alles laeuft lokal, keine Anmeldung, keine Werbung.
Windows: Symbol im Infobereich (Oeffnen, Datenordner, Beenden).
Daten: ~/Library/Application Support/Mieterverwaltung/ bzw. %APPDATA%\\Mieterverwaltung\\,
oder ein selbst gewaehlter Datenordner (z. B. iCloud Drive), siehe datenordner.py.
Laeuft (oder startet) die App schon, oeffnet ein zweiter Start nur den Browser
(Sperre laufend.lock, Port in laufend.port).
"""
import os
import sys
import time
import socket
import threading
import webbrowser
from pathlib import Path

# ---- Schreibbarer Datenordner im Benutzerverzeichnis -----------------------
IST_WINDOWS = sys.platform.startswith("win")
# LOKAL gehoert immer diesem Rechner (Protokoll, Startsperre, Sicherungen, Zeiger auf den
# Datenordner). DATA ist der Datenordner mit Datenbank und Belegen, Standard: LOKAL.
if IST_WINDOWS:
    LOKAL = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "Mieterverwaltung"
else:
    LOKAL = Path.home() / "Library" / "Application Support" / "Mieterverwaltung"
LOKAL.mkdir(parents=True, exist_ok=True)

# ---- Startprotokoll: ohne Konsole (Windows-exe, Mac-App) gingen Fehler sonst verloren
PROTOKOLL = LOKAL / "protokoll.txt"
if getattr(sys, "frozen", False) or sys.stdout is None or sys.stderr is None:
    try:
        if PROTOKOLL.exists() and PROTOKOLL.stat().st_size > 1_000_000:
            PROTOKOLL.replace(LOKAL / "protokoll-alt.txt")
        _log = open(PROTOKOLL, "a", encoding="utf-8", buffering=1)
        sys.stdout = _log
        sys.stderr = _log
    except OSError:
        pass
_T0 = time.time()


def schritt(text):
    """Eine Zeile ins Startprotokoll (mit Sekunden seit Start)."""
    try:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} +{time.time() - _T0:5.1f}s {text}", flush=True)
    except Exception:  # noqa: BLE001 (Protokoll darf den Start nie verhindern)
        pass


def _fehler_melden(art, wert, tb):
    import traceback
    schritt("FEHLER:\n" + "".join(traceback.format_exception(art, wert, tb)))
    text = (f"Die Mieterverwaltung konnte nicht starten:\n\n{art.__name__}: {wert}\n\n"
            f"Details stehen in:\n{PROTOKOLL}")
    if IST_WINDOWS:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, "Mieterverwaltung", 0x10)
        except Exception:  # noqa: BLE001
            pass


sys.excepthook = _fehler_melden
threading.excepthook = lambda a: _fehler_melden(a.exc_type, a.exc_value, a.exc_traceback)

# ---- App-Code auffindbar machen (gefroren: _MEIPASS, sonst ../live) --------
if getattr(sys, "frozen", False):
    BASE = Path(sys._MEIPASS)
else:
    BASE = Path(__file__).resolve().parent.parent / "live"
sys.path.insert(0, str(BASE))

import datenordner as dord  # noqa: E402

RECHNER = dord.rechnername()
DATA, _DATA_FEHLT = dord.datenordner(LOKAL)
schritt(f"Start ({sys.platform}, Python {sys.version.split()[0]}, Rechner: {RECHNER}, Daten: {DATA})")

PORT_DATEI = LOKAL / "laufend.port"
BEENDEN_BEKANNT = LOKAL / "beenden_bekannt"   # Windows: einmal ueber das Symbol beendet


def frage(text, nein, ja):
    """Rueckfrage beim Start. True, wenn der Nutzer `ja` waehlt. Ohne Oberflaeche
    (automatischer Starttest) immer False: im Zweifel nichts riskieren."""
    if os.environ.get("MIETVERWALTUNG_KEIN_BROWSER"):
        schritt(f"Rueckfrage ohne Oberflaeche, Antwort nein: {text}")
        return False
    if IST_WINDOWS:
        try:
            import ctypes
            # 4 = Ja/Nein, 0x30 = Warnsymbol; 6 = Ja
            return ctypes.windll.user32.MessageBoxW(
                None, f"{text}\n\nJa = {ja}\nNein = {nein}", "Mieterverwaltung", 0x34) == 6
        except Exception:  # noqa: BLE001
            return False
    import subprocess

    def q(t):
        return '"' + t.replace("\\", "\\\\").replace('"', '\\"') + '"'
    skript = (f"display dialog {q(text)} with title {q('Mieterverwaltung')} with icon caution "
              f"buttons {{{q(nein)}, {q(ja)}}} default button {q(nein)} cancel button {q(nein)}")
    r = subprocess.run(["osascript", "-e", skript], capture_output=True, text=True)
    return f"button returned:{ja}" in r.stdout


def hinweis_und_ende(text):
    schritt(f"Abbruch: {text}")
    if not os.environ.get("MIETVERWALTUNG_KEIN_BROWSER"):
        if IST_WINDOWS:
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, text, "Mieterverwaltung", 0x30)
            except Exception:  # noqa: BLE001
                pass
        else:
            import subprocess
            subprocess.run(["osascript", "-e", "display alert " + '"Mieterverwaltung" message "'
                            + text.replace('"', "'") + '"'], capture_output=True)
    sys.exit(1)


def datenordner_klaeren():
    """Datenordner erreichbar, aktuell und frei? Sonst nachfragen oder beenden.
    Laeuft erst, wenn dieser Rechner die Startsperre hat."""
    global DATA, _DATA_FEHLT
    if _DATA_FEHLT:
        if frage(f"Der Datenordner ist nicht erreichbar:\n{DATA}\n\nIst das Cloud-Laufwerk verbunden? "
                 "Beende die App, prüfe den Ordner und starte sie dann neu.\n\n"
                 "Nur wenn du sicher bist: zurück zum Standardordner auf diesem Rechner "
                 "(dort liegt ein älterer oder leerer Stand).",
                 "Beenden", "Standardordner nehmen"):
            dord.zeiger_schreiben(LOKAL, None)
            DATA, _DATA_FEHLT = LOKAL, False
        else:
            sys.exit(1)
    dord.icloud_laden(DATA)
    umzug = dord.umzug_lesen(DATA)
    if umzug and umzug.get("nach"):
        if frage(f"Die Daten in diesem Ordner sind veraltet. Sie wurden am "
                 f"{dord.zeit_lesbar(umzug.get('am'))} umgezogen nach:\n{umzug['nach']}\n\n"
                 "Datenordner jetzt dorthin umstellen?", "Beenden", "Umstellen"):
            dord.zeiger_schreiben(LOKAL, umzug["nach"])
            DATA, _DATA_FEHLT = dord.datenordner(LOKAL)
            if _DATA_FEHLT:
                hinweis_und_ende(f"Der Ordner {DATA} ist nicht erreichbar.")
            dord.icloud_laden(DATA)
        else:
            sys.exit(1)
    fremd = dord.sperre_fremd(DATA, RECHNER)
    if fremd:
        if not frage(f"Die Mieterverwaltung ist auf „{fremd.get('rechner')}“ geöffnet "
                     f"(seit {dord.zeit_lesbar(fremd.get('seit'))}, zuletzt aktiv "
                     f"{dord.zeit_lesbar(fremd.get('zuletzt'))}).\n\n"
                     "Beende sie dort und warte ein, zwei Minuten, bis der Abgleich durch ist. "
                     "Wird auf beiden Rechnern gleichzeitig gespeichert, gehen Änderungen verloren.\n\n"
                     "Nur öffnen, wenn sie dort sicher nicht mehr läuft (z. B. nach einem Absturz).",
                     "Abbrechen", "Trotzdem öffnen"):
            sys.exit(1)
        schritt(f"Sperre von {fremd.get('rechner')} uebernommen")
    dord.sperre_setzen(DATA, RECHNER)


def sperre_freigeben():
    try:
        dord.sperre_freigeben(DATA, RECHNER)
        schritt("Sperre freigegeben")
    except Exception:  # noqa: BLE001
        pass


def _laeuft_schon():
    """Port einer schon laufenden Instanz, sonst None."""
    try:
        port = int(PORT_DATEI.read_text().strip())
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return port
    except (OSError, ValueError):
        return None


def _sperre_holen():
    """Startsperre fuer die ganze Laufzeit. False, wenn schon eine Instanz laeuft oder startet.

    Die Port-Datei allein reicht nicht: unter Windows auf ARM (x64-Emulation) dauert der
    erste Start lange, ein zweiter Doppelklick in der Zeit startete sonst eine zweite Instanz.
    """
    global _SPERRE
    _SPERRE = open(LOKAL / "laufend.lock", "a+")
    try:
        if IST_WINDOWS:
            import msvcrt
            _SPERRE.seek(0)
            msvcrt.locking(_SPERRE.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(_SPERRE.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    if not _sperre_holen():
        # Zweiter Start: auf die erste Instanz warten, dann nur den Browser zeigen.
        schritt("laeuft schon, warte auf die erste Instanz")
        _ende = time.time() + 180
        _vorhanden = _laeuft_schon()
        while not _vorhanden and time.time() < _ende:
            time.sleep(0.5)
            _vorhanden = _laeuft_schon()
        if _vorhanden and not os.environ.get("MIETVERWALTUNG_KEIN_BROWSER"):
            webbrowser.open(f"http://127.0.0.1:{_vorhanden}/dashboard")
        sys.exit(0)

if __name__ == "__main__":
    datenordner_klaeren()
    import atexit
    atexit.register(sperre_freigeben)

os.environ["MIETVERWALTUNG_LOCAL_ONLY"] = "1"
os.environ["MIETVERWALTUNG_DB_DATEI"] = str(DATA / dord.DB_NAME)

schritt("lade Programm")
import db  # noqa: E402
import app as appmod  # noqa: E402
import jinja2  # noqa: E402

# ---- Pfade auf schreibbaren Ordner + gebundelte Templates umbiegen ---------
db.DB_PATH = Path(os.environ["MIETVERWALTUNG_DB_DATEI"])
appmod.DATA_DIR = DATA
appmod.DATENORDNER_LOKAL = LOKAL
appmod.DATENORDNER_RECHNER = RECHNER
appmod.app.template_folder = str(BASE / "templates")
appmod.app.jinja_loader = jinja2.FileSystemLoader(str(BASE / "templates"))
appmod.app.static_folder = str(BASE / "static")
# Belege landen per _beleg_archiv_setzen("lokal") unter DATA/belege/lokal,
# Mieterhoehungsbriefe hier (das App-Paket selbst ist schreibgeschuetzt).
appmod.BRIEFE_DIR = DATA / "briefe"

# Sicherungen immer lokal: einmal am Tag, und bei neuer Version vor der Schema-Anpassung.
try:
    dord.tagessicherung(db.DB_PATH, LOKAL / "sicherungen" / "taeglich")
except Exception as e:  # noqa: BLE001 (Sicherung darf den Start nicht verhindern)
    schritt(f"Tagessicherung fehlgeschlagen: {e}")
appmod._sicherung_vor_update(LOKAL, db.DB_PATH, appmod._app_version())

# Leerer Start: nur das Schema anlegen bzw. auf den aktuellen Stand bringen.
# Beispieldaten laedt der Nutzer bei Bedarf selbst (Knopf auf dem Dashboard).
db.init()
schritt("Datenbank bereit")


def _free_port(preferred=5099):
    for port in (preferred, 0):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return s.getsockname()[1]
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("Kein freier Port")


PORT = _free_port()
URL = f"http://127.0.0.1:{PORT}/dashboard"


def _serve():
    appmod.app.run(host="127.0.0.1", port=PORT, debug=False, use_reloader=False, threaded=True)


def _warten_bis_bereit(timeout=10.0):
    ende = time.time() + timeout
    while time.time() < ende:
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def oeffnen():
    if os.environ.get("MIETVERWALTUNG_KEIN_BROWSER"):  # automatischer Starttest
        return
    ok = webbrowser.open(URL)
    schritt(f"Browser geoeffnet: {ok}")


def datenordner_zeigen():
    if IST_WINDOWS:
        os.startfile(str(DATA))  # noqa: S606 (nur Windows)
    else:
        import subprocess
        subprocess.run(["open", str(DATA)], check=False)


def _windows_infobereich():
    """Symbol im Infobereich der Taskleiste; blockiert bis 'Beenden'."""
    import pystray
    from PIL import Image
    bild_pfad = BASE / "icon.png"
    bild = Image.open(bild_pfad) if bild_pfad.exists() else Image.new("RGB", (64, 64), (74, 115, 150))
    menue = pystray.Menu(
        pystray.MenuItem("Mieterverwaltung öffnen", lambda: oeffnen(), default=True),
        pystray.MenuItem("Datenordner zeigen", lambda: datenordner_zeigen()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Beenden", lambda icon: _beenden(icon)),
    )

    def _beenden(icon):
        # Wer einmal ueber das Symbol beendet hat, kennt es: kein Start-Hinweis mehr.
        try:
            BEENDEN_BEKANNT.write_text("1")
        except OSError:
            pass
        icon.stop()

    def _bereit(icon):
        icon.visible = True
        if BEENDEN_BEKANNT.exists():
            return
        try:
            time.sleep(1)
            icon.notify("Die Mieterverwaltung läuft weiter, auch wenn du den Browser schließt. "
                        "Wieder öffnen oder beenden: Hausicon unten rechts (ggf. hinter dem Pfeil ^), "
                        "Rechtsklick.", "Mieterverwaltung läuft im Infobereich")
            schritt("Start-Hinweis gezeigt")
        except Exception as e:  # noqa: BLE001 (Hinweis ist Komfort, kein Startgrund)
            schritt(f"Start-Hinweis nicht moeglich: {e}")

    schritt("Symbol im Infobereich")
    symbol = pystray.Icon("Mieterverwaltung", bild, "Mieterverwaltung", menue)
    appmod.BEENDEN = lambda: (schritt("Beenden ueber die App"), _beenden(symbol))
    symbol.run(setup=_bereit)
    schritt("beendet")


def _herzschlag():
    """Sperre im Datenordner frisch halten und merken, wenn ein anderer Rechner sie
    uebernommen hat: dann sperrt die App sich hier (siehe app._datenordner_waechter)."""
    n = 0
    while True:
        time.sleep(60)
        n += 1
        try:
            if not dord.herzschlag(DATA, RECHNER, schreiben=(n * 60) % dord.HERZSCHLAG_SEK == 0):
                fremd = dord.sperre_lesen(DATA) or {}
                appmod.DATENORDNER_GESPERRT = fremd.get("rechner") or "einem anderen Rechner"
                schritt(f"Sperre von {appmod.DATENORDNER_GESPERRT} uebernommen, App hier gesperrt")
                return
        except Exception as e:  # noqa: BLE001
            schritt(f"Herzschlag: {e}")


def main():
    threading.Thread(target=_herzschlag, daemon=True).start()
    threading.Thread(target=_serve, daemon=True).start()
    bereit = _warten_bis_bereit(60.0)
    schritt(f"Server {'bereit' if bereit else 'NICHT bereit'} auf {URL}")
    PORT_DATEI.write_text(str(PORT))
    try:
        _main_oberflaeche()
    finally:
        try:
            if PORT_DATEI.read_text().strip() == str(PORT):
                PORT_DATEI.unlink()
        except OSError:
            pass
        sperre_freigeben()


def _main_oberflaeche():
    if IST_WINDOWS and not os.environ.get("MIETVERWALTUNG_OHNE_INFOBEREICH"):
        oeffnen()
        _windows_infobereich()
        return
    try:
        from AppKit import NSApplication, NSApp, NSObject, NSMenu, NSMenuItem
        from PyObjCTools import AppHelper
    except ImportError:
        # Ohne PyObjC (z. B. Entwicklung): Browser oeffnen und laufen lassen.
        ende = threading.Event()
        appmod.BEENDEN = ende.set
        oeffnen()
        print(f"Mieterverwaltung laeuft auf {URL} (Strg+C beendet)")
        try:
            while not ende.wait(1):
                pass
            schritt("Beenden ueber die App")
        except KeyboardInterrupt:
            return
        return

    class Delegate(NSObject):
        def applicationDidFinishLaunching_(self, _note):
            oeffnen()

        def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _sichtbar):
            oeffnen()  # Klick aufs Dock-Symbol oder erneuter Doppelklick
            return False

        def applicationWillTerminate_(self, _note):
            sperre_freigeben()  # Cmd+Q beendet per exit(), atexit laeuft dann nicht sicher

        def applicationDockMenu_(self, _app):
            menu = NSMenu.alloc().init()
            menu.addItemWithTitle_action_keyEquivalent_("Mieterverwaltung öffnen", "oeffnen:", "")
            menu.addItemWithTitle_action_keyEquivalent_("Datenordner zeigen", "datenordner:", "")
            return menu

        def oeffnen_(self, _sender):
            oeffnen()

        def datenordner_(self, _sender):
            datenordner_zeigen()

    nsapp = NSApplication.sharedApplication()
    delegate = Delegate.alloc().init()
    nsapp.setDelegate_(delegate)

    # Hauptmenue mit Oeffnen und Beenden (Cmd+Q)
    hauptmenue = NSMenu.alloc().init()
    app_eintrag = NSMenuItem.alloc().init()
    hauptmenue.addItem_(app_eintrag)
    app_menue = NSMenu.alloc().init()
    app_menue.addItemWithTitle_action_keyEquivalent_("Mieterverwaltung öffnen", "oeffnen:", "o")
    app_menue.addItemWithTitle_action_keyEquivalent_("Datenordner zeigen", "datenordner:", "")
    app_menue.addItem_(NSMenuItem.separatorItem())
    app_menue.addItemWithTitle_action_keyEquivalent_("Mieterverwaltung beenden", "terminate:", "q")
    app_eintrag.setSubmenu_(app_menue)
    nsapp.setMainMenu_(hauptmenue)

    def _mac_beenden():
        schritt("Beenden ueber die App")
        AppHelper.callAfter(nsapp.terminate_, None)
    appmod.BEENDEN = _mac_beenden

    AppHelper.runEventLoop()


if __name__ == "__main__":
    main()
