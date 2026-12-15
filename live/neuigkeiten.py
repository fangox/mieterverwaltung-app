"""Versionshistorie "Was ist neu" der Desktop-App.

Quelle ist CHANGELOG.json neben dieser Datei (neueste zuerst). Welche Version der Anwender schon
gesehen hat, steht in neuigkeiten.json im Datenordner: Die Desktop-App hat nur einen Anwender.
Fehlende oder kaputte Dateien legen die App nie lahm, dann gibt es nur keinen Hinweis."""
import json
import os
import re
from pathlib import Path

DATEI = Path(__file__).parent / "CHANGELOG.json"
STAND_NAME = "neuigkeiten.json"
_VERSION = re.compile(r"v\d{4}\.\d{2}\.\d{2}-\d{2}")


def alle(datei=None):
    """Alle gueltigen Eintraege, neueste zuerst, mit "datum" als TT.MM.JJJJ."""
    try:
        roh = json.loads(Path(datei or DATEI).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    liste = []
    for e in roh if isinstance(roh, list) else []:
        if not isinstance(e, dict) or not _VERSION.fullmatch(str(e.get("version", ""))):
            continue
        v = e["version"]
        liste.append({"version": v, "titel": str(e.get("titel", "")), "text": str(e.get("text", "")),
                      "popup": e.get("popup") is True, "datum": f"{v[9:11]}.{v[6:8]}.{v[1:5]}"})
    return sorted(liste, key=lambda e: e["version"], reverse=True)


def stand_lesen(data_dir):
    """Zuletzt gesehene Version oder None (noch nie etwas bestaetigt)."""
    try:
        v = json.loads((Path(data_dir) / STAND_NAME).read_text(encoding="utf-8")).get("gesehen")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) and _VERSION.fullmatch(v) else None


def gesehen(data_dir, version, eintraege=None):
    """Version als gesehen merken. Nur bekannte Versionen, nie zurueck. False = unbekannt."""
    if version not in [e["version"] for e in (alle() if eintraege is None else eintraege)]:
        return False
    if version > (stand_lesen(data_dir) or ""):
        ziel = Path(data_dir) / STAND_NAME
        tmp = ziel.with_name(STAND_NAME + ".neu")
        try:
            tmp.write_text(json.dumps({"gesehen": version}), encoding="utf-8")
            os.replace(tmp, ziel)
        except OSError:
            pass  # nicht beschreibbar: der Hinweis kommt beim naechsten Mal wieder
    return True


def ungelesen(data_dir, frisch, eintraege=None):
    """Eintraege fuers Popup. frisch = noch keine Daten angelegt: Wer neu anfaengt, braucht keine
    Liste vergangener Aenderungen, darum gilt der aktuelle Stand dann als gesehen."""
    eintraege = alle() if eintraege is None else eintraege
    stand = stand_lesen(data_dir)
    if stand is None and frisch and eintraege:
        gesehen(data_dir, eintraege[0]["version"], eintraege)
        return []
    return [e for e in eintraege if e["popup"] and e["version"] > (stand or "")]
