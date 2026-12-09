"""DATEV-Export — Buchungsstapel (EXTF) und Belegarchiv fuer Unternehmen online.

Zwei Dateien, die zusammengehoeren:

  1. EXTF_Buchungsstapel_*.csv — DATEV-Format, Version 700, Formatkategorie 21
     (Buchungsstapel), Formatversion 13. Zwei Kopfzeilen (Metadaten +
     Spaltenueberschriften), danach je Buchung eine Zeile. Semikolon als
     Trenner, Komma als Dezimalzeichen, Zeichensatz Windows-1252, CRLF.

  2. belege.zip — die Belegbilder plus ein document.xml als Inhaltsverzeichnis
     (Namensraum xml.datev.de/bedi/tps/document/v05.0). Jeder Beleg bekommt
     dort eine GUID; dieselbe GUID steht in der Buchungszeile im Feld
     „Beleglink" als BEDI "<guid>". Darueber haengt DATEV Belegbild und
     Buchung automatisch zusammen. Das ZIP wird unveraendert in den
     DATEV-Belegtransfer gelegt — nicht entpacken.

Die Kontonummern kommen aus der Datenbank (Tabelle datev_konto) und sind
frei einstellbar: welchen Kontenrahmen die Kanzlei benutzt, weiss nur die
Kanzlei. Voreingestellt ist ein SKR-03-Vorschlag.
"""
import hashlib
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime
from io import BytesIO

# Spaltenueberschriften des DATEV-Buchungsstapels, Formatversion 13.
# Reihenfolge und Schreibweise sind vorgegeben — nicht anfassen.
SPALTEN_ZEILE = (
    "Umsatz (ohne Soll/Haben-Kz);Soll/Haben-Kennzeichen;WKZ Umsatz;Kurs;Basisumsatz;"
    "WKZ Basisumsatz;Konto;Gegenkonto (ohne BU-Schlüssel);BU-Schlüssel;Belegdatum;"
    "Belegfeld 1;Belegfeld 2;Skonto;Buchungstext;Postensperre;Diverse Adressnummer;"
    "Geschäftspartnerbank;Sachverhalt;Zinssperre;Beleglink;"
    "Beleginfo – Art 1;Beleginfo – Inhalt 1;Beleginfo – Art 2;Beleginfo – Inhalt 2;"
    "Beleginfo – Art 3;Beleginfo – Inhalt 3;Beleginfo – Art 4;Beleginfo – Inhalt 4;"
    "Beleginfo – Art 5;Beleginfo – Inhalt 5;Beleginfo – Art 6;Beleginfo – Inhalt 6;"
    "Beleginfo – Art 7;Beleginfo – Inhalt 7;Beleginfo – Art 8;Beleginfo – Inhalt 8;"
    "KOST1 – Kostenstelle;KOST2 – Kostenstelle;Kost Menge;EU-Land u. USt-IdNr.;"
    "EU-Steuersatz;Abw. Versteuerungsart;Sachverhalt L+L;Funktionsergänzung L+L;"
    "BU 49 Hauptfunktionstyp;BU 49 Hauptfunktionsnummer;BU 49 Funktionsergänzung;"
    "Zusatzinformation – Art 1;Zusatzinformation – Inhalt 1;"
    "Zusatzinformation – Art 2;Zusatzinformation – Inhalt 2;"
    "Zusatzinformation – Art 3;Zusatzinformation – Inhalt 3;"
    "Zusatzinformation – Art 4;Zusatzinformation – Inhalt 4;"
    "Zusatzinformation – Art 5;Zusatzinformation – Inhalt 5;"
    "Zusatzinformation – Art 6;Zusatzinformation – Inhalt 6;"
    "Zusatzinformation – Art 7;Zusatzinformation – Inhalt 7;"
    "Zusatzinformation – Art 8;Zusatzinformation – Inhalt 8;"
    "Zusatzinformation – Art 9;Zusatzinformation – Inhalt 9;"
    "Zusatzinformation – Art 10;Zusatzinformation – Inhalt 10;"
    "Zusatzinformation – Art 11;Zusatzinformation – Inhalt 11;"
    "Zusatzinformation – Art 12;Zusatzinformation – Inhalt 12;"
    "Zusatzinformation – Art 13;Zusatzinformation – Inhalt 13;"
    "Zusatzinformation – Art 14;Zusatzinformation – Inhalt 14;"
    "Zusatzinformation – Art 15;Zusatzinformation – Inhalt 15;"
    "Zusatzinformation – Art 16;Zusatzinformation – Inhalt 16;"
    "Zusatzinformation – Art 17;Zusatzinformation – Inhalt 17;"
    "Zusatzinformation – Art 18;Zusatzinformation – Inhalt 18;"
    "Zusatzinformation – Art 19;Zusatzinformation – Inhalt 19;"
    "Zusatzinformation – Art 20;Zusatzinformation – Inhalt 20;"
    "Stück;Gewicht;Zahlweise;Forderungsart;Veranlagungsjahr;Zugeordnete Fälligkeit;"
    "Skontotyp;Auftragsnummer;Buchungstyp;USt-Schlüssel (Anzahlungen);"
    "EU-Mitgliedstaat (Anzahlungen);Sachverhalt L+L (Anzahlungen);"
    "EU-Steuersatz (Anzahlungen);Erlöskonto (Anzahlungen);Herkunft-Kz;Leerfeld;"
    "KOST-Datum;SEPA-Mandatsreferenz;Skontosperre;Gesellschaftername;"
    "Beteiligtennummer;Identifikationsnummer;Zeichnernummer;Postensperre bis;"
    "Bezeichnung;Kennzeichen;Festschreibung;Leistungsdatum;Datum Zuord.;Fälligkeit;"
    "Generalumkehr;Steuersatz;Land;Abrechnungsreferent;BVV-Position;"
    "EU-Mitgliedstaat u. UStID (Ursprung);EU-Steuersatz (Ursprung);Abw. Skontokonto"
)
SPALTEN = SPALTEN_ZEILE.split(";")
SPALTEN_INDEX = {name: i for i, name in enumerate(SPALTEN)}

# Felder, die DATEV als Zahl erwartet — alles andere wird in Anfuehrungszeichen
# geschrieben.
NUMERISCH = {
    "Umsatz (ohne Soll/Haben-Kz)", "Kurs", "Basisumsatz", "Konto",
    "Gegenkonto (ohne BU-Schlüssel)", "Belegdatum", "Skonto", "Postensperre",
    "Zinssperre", "Kost Menge", "EU-Steuersatz", "Festschreibung",
    "Leistungsdatum", "Datum Zuord.", "Fälligkeit", "Steuersatz",
    "Veranlagungsjahr", "Zugeordnete Fälligkeit", "Stück", "Gewicht",
}

ZEICHENSATZ = "cp1252"   # DATEV-Format erwartet ANSI/Windows-1252
NAMENSRAUM = "http://xml.datev.de/bedi/tps/document/v05.0"
XSI = "http://www.w3.org/2001/XMLSchema-instance"

# Fester Namensraum fuer die Beleg-GUIDs. Gleiche Datei unter gleichem Namen
# ergibt immer dieselbe GUID — ein zweiter Export verweist damit auf denselben
# Beleg statt eine Dublette anzulegen.
_GUID_NS = uuid.UUID("6f2b1d94-8a3c-4f57-9e21-0c4d7b8a5e13")


class DatevFehler(Exception):
    """Der Export ist so nicht zulaessig (fehlende Konten, leerer Stapel, ...)."""


# ---------- Buchungsstapel ----------

def _feld(wert, name: str) -> str:
    if wert is None or wert == "":
        return ""
    if name in NUMERISCH:
        return str(wert)
    # Textfelder stehen in Anfuehrungszeichen, innere werden verdoppelt (CSV-Regel).
    # Das ist fuer den Beleglink zwingend: er lautet BEDI "<guid>" und wuerde beim
    # blossen Ersetzen der Anfuehrungszeichen unbrauchbar.
    # Semikolon wird ersetzt, damit auch ein simpel splittender Importer nicht
    # aus dem Tritt kommt.
    text = str(wert).replace(";", ",").replace("\r", " ").replace("\n", " ").strip()
    # Formel-Injection: Buchungstexte/Referenzen stammen aus Bank-CSVs, also von Dritten.
    # Oeffnet jemand die Datei in Excel, liefe "=HYPERLINK(...)" als Formel. Fuehrende
    # Formelzeichen abschneiden ist DATEV-neutral (ein ' stuende sichtbar im Buchungstext).
    text = text.lstrip("=+-@\t ")
    return '"' + text.replace('"', '""') + '"'


def _betrag(wert: float) -> str:
    return f"{abs(round(wert, 2)):.2f}".replace(".", ",")


def _ddmm(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d.day:02d}{d.month:02d}"


def leere_zeile() -> list:
    return [""] * len(SPALTEN)


def setze(zeile: list, name: str, wert) -> None:
    zeile[SPALTEN_INDEX[name]] = wert


def buchung_zeile(*, umsatz: float, soll_haben: str, konto: str, gegenkonto: str,
                  belegdatum: str, belegfeld1: str = "", buchungstext: str = "",
                  beleglink: str = "", kostenstelle: str = "",
                  bu_schluessel: str = "", waehrung: str = "EUR",
                  festschreibung: int = 0) -> list:
    """Eine Buchungszeile im DATEV-Format.

    umsatz ist immer positiv; die Richtung steckt im Soll/Haben-Kennzeichen,
    das sich auf das Feld „Konto" bezieht. Werbungskosten also
    Konto=Aufwandskonto / Gegenkonto=Bank / „S", Einnahmen
    Konto=Erloeskonto / Gegenkonto=Bank / „H"."""
    z = leere_zeile()
    setze(z, "Umsatz (ohne Soll/Haben-Kz)", _betrag(umsatz))
    setze(z, "Soll/Haben-Kennzeichen", soll_haben)
    setze(z, "WKZ Umsatz", waehrung)
    setze(z, "Konto", konto)
    setze(z, "Gegenkonto (ohne BU-Schlüssel)", gegenkonto)
    if bu_schluessel:
        setze(z, "BU-Schlüssel", bu_schluessel)
    setze(z, "Belegdatum", _ddmm(belegdatum))
    setze(z, "Belegfeld 1", belegfeld1[:36])
    setze(z, "Buchungstext", (buchungstext or "")[:60])
    if beleglink:
        setze(z, "Beleglink", beleglink)
    if kostenstelle:
        setze(z, "KOST1 – Kostenstelle", kostenstelle[:36])
    setze(z, "Festschreibung", 1 if festschreibung else 0)
    return z


def kopfzeile(cfg: dict, von: str, bis: str, bezeichnung: str) -> str:
    """Metadaten-Zeile (31 Felder) des DATEV-Formats."""
    erzeugt = datetime.now().strftime("%Y%m%d%H%M%S") + "000"
    wj_beginn = f"{date.fromisoformat(von).year}0101"
    felder = [
        '"EXTF"',                                   # 1 Kennzeichen
        "700",                                      # 2 Versionsnummer
        "21",                                       # 3 Formatkategorie Buchungsstapel
        '"Buchungsstapel"',                         # 4 Formatname
        "13",                                       # 5 Formatversion
        erzeugt,                                    # 6 erzeugt am
        "",                                         # 7 importiert (leer lassen)
        '"MV"',                                     # 8 Herkunft (2 Zeichen)
        f'"{(cfg.get("exportiert_von") or "Mietverwaltung")[:25]}"',   # 9 exportiert von
        "",                                         # 10 importiert von
        cfg.get("beraternummer") or "",             # 11 Beraternummer
        cfg.get("mandantennummer") or "",           # 12 Mandantennummer
        wj_beginn,                                  # 13 WJ-Beginn
        cfg.get("sachkontenlaenge") or "4",         # 14 Sachkontenlaenge
        von.replace("-", ""),                       # 15 Datum von
        bis.replace("-", ""),                       # 16 Datum bis
        f'"{bezeichnung[:30]}"',                    # 17 Bezeichnung des Stapels
        f'"{(cfg.get("diktatkuerzel") or "")[:2]}"',  # 18 Diktatkuerzel
        "1",                                        # 19 Buchungstyp 1 = Finanzbuchfuehrung
        "",                                         # 20 Rechnungslegungszweck
        "1" if cfg.get("festschreibung") else "0",  # 21 Festschreibung
        '"EUR"',                                    # 22 Waehrungskennzeichen
    ] + [""] * 9                                    # 23-31 reserviert
    return ";".join(felder)


def buchungsstapel(zeilen: list[list], cfg: dict, von: str, bis: str,
                   bezeichnung: str) -> bytes:
    """Fertige EXTF-Datei als Bytes (Windows-1252, CRLF)."""
    if not zeilen:
        raise DatevFehler("Keine Buchungen im gewählten Zeitraum — nichts zu exportieren.")
    teile = [kopfzeile(cfg, von, bis, bezeichnung), SPALTEN_ZEILE]
    for z in zeilen:
        teile.append(";".join(_feld(w, SPALTEN[i]) for i, w in enumerate(z)))
    text = "\r\n".join(teile) + "\r\n"
    return text.encode(ZEICHENSATZ, "replace")


# ---------- Belegarchiv (DATEV Unternehmen online) ----------

def beleg_guid(dateiname: str, inhalt: bytes) -> str:
    """Aus Dateiname und Inhalt abgeleitete UUID (Version 8, RFC 9562).

    Deterministisch: derselbe Beleg bekommt bei jedem Export dieselbe GUID.
    Damit bleibt der Beleglink stabil, auch wenn ein Stapel neu erzeugt wird."""
    h = hashlib.sha256()
    h.update(_GUID_NS.bytes)
    h.update(dateiname.encode("utf-8"))
    h.update(b"\0")
    h.update(inhalt)
    b = bytearray(h.digest()[:16])
    b[6] = (b[6] & 0x0F) | 0x80   # Version 8
    b[8] = (b[8] & 0x3F) | 0x80   # Variante RFC 4122
    return str(uuid.UUID(bytes=bytes(b)))


def beleglink(guid: str) -> str:
    """Inhalt des CSV-Feldes „Beleglink"."""
    return f'BEDI "{guid}"'


def belegarchiv(belege: list[dict], beschreibung: str = "") -> bytes:
    """ZIP mit document.xml und den Belegdateien.

    belege: [{"dateiname": str, "inhalt": bytes, "guid": str, "typ": "1"|"2"|None}]
    typ 1 = Rechnungseingang, 2 = Rechnungsausgang."""
    if not belege:
        raise DatevFehler("Keine Belege im gewählten Zeitraum — das Archiv wäre leer.")
    ET.register_namespace("", NAMENSRAUM)
    ET.register_namespace("xsi", XSI)
    archiv = ET.Element(ET.QName(NAMENSRAUM, "archive"), attrib={
        ET.QName(XSI, "schemaLocation"): f"{NAMENSRAUM} document_v050.xsd",
        "version": "5.0",
        "generatingSystem": "Mietverwaltung",
    })
    kopf = ET.SubElement(archiv, ET.QName(NAMENSRAUM, "header"))
    ET.SubElement(kopf, ET.QName(NAMENSRAUM, "date")).text = \
        datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    ET.SubElement(kopf, ET.QName(NAMENSRAUM, "description")).text = beschreibung
    inhalt_el = ET.SubElement(archiv, ET.QName(NAMENSRAUM, "content"))
    for b in belege:
        attrs = {"processID": "1", "guid": b["guid"]}
        if b.get("typ"):
            attrs["type"] = b["typ"]
        dok = ET.SubElement(inhalt_el, ET.QName(NAMENSRAUM, "document"), attrib=attrs)
        ET.SubElement(dok, ET.QName(NAMENSRAUM, "extension"), attrib={
            ET.QName(XSI, "type"): "File",
            "name": b["dateiname"],
        })
    ET.indent(archiv, space=" ")
    manifest = ET.tostring(archiv, encoding="UTF-8", xml_declaration=True)

    puffer = BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("document.xml", manifest)
        for b in belege:
            zf.writestr(b["dateiname"], b["inhalt"])
    return puffer.getvalue()
