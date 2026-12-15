"""Datenordner der Desktop-App: waehlbar (z. B. iCloud Drive), Sperre gegen gleichzeitige
Nutzung auf zwei Rechnern, taegliche Sicherung und Umzug.

Aufteilung:
- LOKAL (~/Library/Application Support/Mieterverwaltung bzw. %APPDATA%) gehoert immer dem
  einzelnen Rechner: Zeiger-Datei, Startprotokoll, Startsperre, Sicherungen.
- Der DATENORDNER (Standard: LOKAL, sonst laut Zeiger) haelt die Datenbank, Belege, Briefe,
  Dokumente und Einstellungen. Liegt er in iCloud/Dropbox/OneDrive, teilen sich mehrere
  Rechner die Daten. Das geht nur nacheinander: Cloud-Dienste kopieren die ganze
  Datenbankdatei, bei gleichzeitigem Speichern gewinnt eine Seite und die andere geht verloren.
  Darum die Sperrdatei in_benutzung.json im Datenordner.
"""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

DB_NAME = "mietverwaltung.db"
ZEIGER_NAME = "datenordner.txt"
SPERRE_NAME = "in_benutzung.json"
UMZUG_NAME = "umgezogen.json"
MITZIEHEN_ORDNER = ("belege", "briefe", "dokumente", "uploads")
MITZIEHEN_DATEIEN = ("mietbericht.json", "neuigkeiten.json")
TAGESSICHERUNGEN = 14
HERZSCHLAG_SEK = 300


# ---------------------------------------------------------------- Rechner ----
def rechnername():
    """Lesbarer Name dieses Rechners (Mac: Computername aus den Systemeinstellungen)."""
    if sys.platform == "darwin":
        try:
            name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True,
                                  text=True, timeout=3).stdout.strip()
            if name:
                return name
        except (OSError, subprocess.SubprocessError):
            pass
    name = socket.gethostname() or "unbekannt"
    return name[:-6] if name.endswith(".local") else name


# ----------------------------------------------------------------- Zeiger ----
def zeiger_lesen(lokal):
    """Gewaehlter Datenordner oder None (= Standardordner LOKAL)."""
    try:
        text = (Path(lokal) / ZEIGER_NAME).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(text) if text else None


def zeiger_schreiben(lokal, ziel):
    """Datenordner festlegen; ziel None oder == lokal stellt auf den Standardordner zurueck."""
    datei = Path(lokal) / ZEIGER_NAME
    if ziel is None or Path(ziel).resolve() == Path(lokal).resolve():
        try:
            datei.unlink()
        except FileNotFoundError:
            pass
        return
    _atomar_schreiben(datei, str(Path(ziel)) + "\n")


def datenordner(lokal):
    """(Ordner, fehlt) - fehlt ist True, wenn der gewaehlte Ordner gerade nicht da ist
    (Cloud-Laufwerk nicht verbunden, Ordner geloescht). Dann NICHT auf LOKAL ausweichen:
    dort laege ein alter oder leerer Stand, und der Nutzer saehe scheinbar verlorene Daten."""
    ziel = zeiger_lesen(lokal)
    if ziel is None:
        return Path(lokal), False
    return ziel, not ziel.is_dir()


# --------------------------------------------------------------- iCloud ----
def icloud_laden(ordner, warten=60.0):
    """macOS legt bei "Mac-Speicher optimieren" statt der Datei nur einen Platzhalter
    .<name>.icloud ab. Dann die Datenbank anfordern und warten, bis sie da ist."""
    ordner = Path(ordner)
    platzhalter = ordner / f".{DB_NAME}.icloud"
    if sys.platform != "darwin" or not platzhalter.exists():
        return True
    try:
        subprocess.run(["brctl", "download", str(ordner)], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    ende = time.time() + warten
    while time.time() < ende:
        if (ordner / DB_NAME).exists() and not platzhalter.exists():
            return True
        time.sleep(0.5)
    return (ordner / DB_NAME).exists()


def konfliktkopien(ordner):
    """Von Cloud-Diensten angelegte Doppel der Datenbank ("mietverwaltung 2.db",
    "mietverwaltung (Konflikt…).db"): Zeichen, dass zwei Rechner gleichzeitig gespeichert haben."""
    stamm = Path(DB_NAME).stem
    return sorted(p.name for p in Path(ordner).glob(f"{stamm}*.db")
                  if p.name != DB_NAME)


# ----------------------------------------------------------------- Sperre ----
def sperre_lesen(data):
    try:
        return json.loads((Path(data) / SPERRE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sperre_fremd(data, rechner):
    """Sperre eines ANDEREN Rechners oder None. Eine alte Sperre dieses Rechners stammt von
    einem Absturz (doppelte Starts auf demselben Rechner faengt laufend.lock ab)."""
    s = sperre_lesen(data)
    if s and s.get("rechner") and s.get("rechner") != rechner:
        return s
    return None


def sperre_setzen(data, rechner):
    jetzt = datetime.now().isoformat(timespec="seconds")
    _atomar_schreiben(Path(data) / SPERRE_NAME, json.dumps(
        {"rechner": rechner, "pid": os.getpid(), "seit": jetzt, "zuletzt": jetzt}, ensure_ascii=False))


def herzschlag(data, rechner, schreiben=True):
    """False, wenn inzwischen ein anderer Rechner die Sperre uebernommen hat."""
    s = sperre_lesen(data)
    if s and s.get("rechner") and s.get("rechner") != rechner:
        return False
    if schreiben:
        if s:
            s["zuletzt"] = datetime.now().isoformat(timespec="seconds")
            _atomar_schreiben(Path(data) / SPERRE_NAME, json.dumps(s, ensure_ascii=False))
        else:
            sperre_setzen(data, rechner)
    return True


def sperre_freigeben(data, rechner):
    s = sperre_lesen(data)
    if s and s.get("rechner") == rechner:
        try:
            (Path(data) / SPERRE_NAME).unlink()
        except OSError:
            pass


def zeit_lesbar(iso):
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        return "unbekannt"


# ------------------------------------------------------------- Sicherung ----
def sqlite_kopie(quelle, ziel):
    """Konsistente Kopie einer SQLite-Datenbank (Backup-API statt Dateikopie)."""
    ziel = Path(ziel)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    tmp = ziel.with_name(ziel.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    src = sqlite3.connect(f"file:{Path(quelle)}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.replace(tmp, ziel)


def tagessicherung(db_datei, ordner, behalten=TAGESSICHERUNGEN, heute=None):
    """Hoechstens eine Sicherung pro Tag nach ordner/, die letzten `behalten` bleiben.
    Liegt immer lokal: ein Fehler im Cloud-Abgleich trifft so nie auch die Sicherungen."""
    db_datei, ordner = Path(db_datei), Path(ordner)
    if not db_datei.exists() or db_datei.stat().st_size == 0:
        return None
    tag = (heute or date.today()).isoformat()
    ziel = ordner / f"{tag}_{DB_NAME}"
    if ziel.exists():
        return None
    sqlite_kopie(db_datei, ziel)
    for alt in sorted(ordner.glob(f"*_{DB_NAME}"))[:-behalten]:
        try:
            alt.unlink()
        except OSError:
            pass
    return ziel


# ------------------------------------------------------------------ Umzug ----
class UmzugFehler(ValueError):
    pass


def ziel_pruefen(aktuell, ziel):
    """Normalisierter Zielordner oder UmzugFehler mit verstaendlicher Meldung."""
    roh = (str(ziel) if ziel is not None else "").strip().strip('"')
    if not roh:
        raise UmzugFehler("Bitte einen Ordner angeben.")
    z = Path(os.path.expanduser(roh))
    if not z.is_absolute():
        raise UmzugFehler("Bitte den vollständigen Pfad angeben, zum Beispiel /Users/name/… oder C:\\…")
    a = Path(aktuell).resolve()
    zr = z.resolve()
    if zr == a:
        raise UmzugFehler("Das ist schon der aktuelle Datenordner.")
    if a in zr.parents:
        raise UmzugFehler("Der neue Ordner darf nicht im aktuellen Datenordner liegen.")
    if zr in a.parents:
        raise UmzugFehler("Der neue Ordner darf den aktuellen Datenordner nicht enthalten.")
    if (zr / UMZUG_NAME).exists() and (zr / DB_NAME).exists():
        u = umzug_lesen(zr) or {}
        raise UmzugFehler(f"In diesem Ordner liegt ein veralteter Stand (am {zeit_lesbar(u.get('am'))} "
                          f"umgezogen nach {u.get('nach', '?')}).")
    return z


def umziehen(aktuell, ziel, rechner="?"):
    """Daten nach ziel bringen. Rueckgabe "vorhanden" (dort liegen schon Daten, z. B. vom
    anderen Rechner: nur umstellen, nichts kopieren) oder "kopiert". Der alte Ordner bleibt
    unangetastet bis auf eine Notiz umgezogen.json, damit ihn niemand mehr fuer aktuell haelt."""
    aktuell = Path(aktuell)
    z = ziel_pruefen(aktuell, ziel)
    z.mkdir(parents=True, exist_ok=True)
    if (z / DB_NAME).exists() or (z / f".{DB_NAME}.icloud").exists():
        return "vorhanden"
    if (aktuell / DB_NAME).exists():
        sqlite_kopie(aktuell / DB_NAME, z / DB_NAME)
    for name in MITZIEHEN_ORDNER:
        if (aktuell / name).is_dir():
            shutil.copytree(aktuell / name, z / name, dirs_exist_ok=True)
    for name in MITZIEHEN_DATEIEN:
        if (aktuell / name).is_file():
            shutil.copy2(aktuell / name, z / name)
    try:
        (z / UMZUG_NAME).unlink()
    except FileNotFoundError:
        pass
    _atomar_schreiben(aktuell / UMZUG_NAME, json.dumps(
        {"nach": str(z), "am": datetime.now().isoformat(timespec="seconds"), "rechner": rechner},
        ensure_ascii=False))
    return "kopiert"


def alten_stand_beiseite(ordner, sicherungen):
    """Liegt in `ordner` ein veralteter Stand (Notiz umgezogen.json), die Datenbank nach
    `sicherungen` verschieben und die Notiz entfernen. Belege usw. bleiben, sie werden beim
    Umzug nur ergaenzt. Rueckgabe: Pfad der verschobenen Datenbank oder None."""
    ordner = Path(ordner)
    if not (ordner / UMZUG_NAME).exists():
        return None
    ziel = None
    if (ordner / DB_NAME).exists():
        Path(sicherungen).mkdir(parents=True, exist_ok=True)
        ziel = Path(sicherungen) / f"{datetime.now():%Y%m%d-%H%M%S}_veraltet_{DB_NAME}"
        shutil.move(str(ordner / DB_NAME), ziel)
    (ordner / UMZUG_NAME).unlink()
    return ziel


def umzug_lesen(ordner):
    try:
        return json.loads((Path(ordner) / UMZUG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ Hilfe ----
def _atomar_schreiben(datei, text):
    datei = Path(datei)
    datei.parent.mkdir(parents=True, exist_ok=True)
    tmp = datei.with_name(f".{datei.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, datei)


def icloud_vorschlag():
    """Vorschlag fuer den Datenordner in iCloud Drive (nur Mac, nur wenn iCloud Drive an ist)."""
    if sys.platform != "darwin":
        return None
    basis = Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    return str(basis / "Mieterverwaltung") if basis.is_dir() else None
