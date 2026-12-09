"""Desktop-Launcher fuer die Mieterverwaltung (macOS).

Startet den lokalen Flask-Server (nur 127.0.0.1) im Hintergrund und oeffnet die
Verwaltung im Standardbrowser. Die App hat ein Dock-Symbol: ein Klick darauf (oder
ein erneuter Doppelklick auf die App) oeffnet die Verwaltung wieder, Beenden ueber
das Dock-Menue oder Cmd+Q. Alles laeuft lokal, keine Anmeldung, keine Werbung.
Daten: ~/Library/Application Support/Mieterverwaltung/
"""
import os
import sys
import time
import socket
import threading
import webbrowser
from pathlib import Path

# ---- Schreibbarer Datenordner im Benutzerverzeichnis -----------------------
DATA = Path.home() / "Library" / "Application Support" / "Mieterverwaltung"
DATA.mkdir(parents=True, exist_ok=True)

os.environ["MIETVERWALTUNG_LOCAL_ONLY"] = "1"
os.environ["MIETVERWALTUNG_DB_DATEI"] = str(DATA / "mietverwaltung.db")

# ---- App-Code auffindbar machen (gefroren: _MEIPASS, sonst ../live) --------
if getattr(sys, "frozen", False):
    BASE = Path(sys._MEIPASS)
else:
    BASE = Path(__file__).resolve().parent.parent / "live"
sys.path.insert(0, str(BASE))

import db  # noqa: E402
import app as appmod  # noqa: E402
import jinja2  # noqa: E402

# ---- Pfade auf schreibbaren Ordner + gebundelte Templates umbiegen ---------
db.DB_PATH = Path(os.environ["MIETVERWALTUNG_DB_DATEI"])
appmod.DATA_DIR = DATA
appmod.app.template_folder = str(BASE / "templates")
appmod.app.jinja_loader = jinja2.FileSystemLoader(str(BASE / "templates"))
appmod.app.static_folder = str(BASE / "static")
# Belege landen per _beleg_archiv_setzen("lokal") unter DATA/belege/lokal,
# Mieterhoehungsbriefe hier (das App-Paket selbst ist schreibgeschuetzt).
appmod.BRIEFE_DIR = DATA / "briefe"

# Neue Version? Erst die Datenbank sichern, dann das Schema anpassen.
appmod._sicherung_vor_update(DATA, db.DB_PATH, appmod._app_version())

# Leerer Start: nur das Schema anlegen bzw. auf den aktuellen Stand bringen.
# Beispieldaten laedt der Nutzer bei Bedarf selbst (Knopf auf dem Dashboard).
db.init()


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
    webbrowser.open(URL)


def main():
    threading.Thread(target=_serve, daemon=True).start()
    _warten_bis_bereit()
    try:
        from AppKit import NSApplication, NSApp, NSObject, NSMenu, NSMenuItem
        from PyObjCTools import AppHelper
    except ImportError:
        # Ohne PyObjC (z. B. Entwicklung): Browser oeffnen und laufen lassen.
        oeffnen()
        print(f"Mieterverwaltung laeuft auf {URL} (Strg+C beendet)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return

    class Delegate(NSObject):
        def applicationDidFinishLaunching_(self, _note):
            oeffnen()

        def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _sichtbar):
            oeffnen()  # Klick aufs Dock-Symbol oder erneuter Doppelklick
            return False

        def applicationDockMenu_(self, _app):
            menu = NSMenu.alloc().init()
            menu.addItemWithTitle_action_keyEquivalent_("Mieterverwaltung öffnen", "oeffnen:", "")
            menu.addItemWithTitle_action_keyEquivalent_("Datenordner zeigen", "datenordner:", "")
            return menu

        def oeffnen_(self, _sender):
            oeffnen()

        def datenordner_(self, _sender):
            import subprocess
            subprocess.run(["open", str(DATA)], check=False)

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

    AppHelper.runEventLoop()


if __name__ == "__main__":
    main()
