"""Belegerfassung — Scans einlesen, Text erkennen, revisionssicher ablegen.

Hintergrund GoBD (BMF-Schreiben vom 28.11.2019):
  * Unveraenderbarkeit  — die Originaldatei wird nach dem Einlesen nur noch
    lesend geoeffnet (chmod 0444) und ueber ihren SHA-256-Fingerabdruck
    gesichert. Jede spaetere Aenderung an den Metadaten landet im Journal.
  * Vollstaendigkeit    — fortlaufende Belegnummer je Jahr, keine Luecken.
    Ein Beleg wird nie geloescht, sondern storniert (Nummer bleibt vergeben).
  * Nachvollziehbarkeit — beleg_journal protokolliert Anlage, Aenderung,
    Verknuepfung und Storno mit Zeitstempel und altem/neuem Wert.
  * Zeitgerechte Erfassung — erfasst_am ist der Zeitpunkt des Einlesens.

Texterkennung, in dieser Reihenfolge:
  1. pdftotext (Poppler) — greift, wenn der Scanner ein durchsuchbares PDF
     mit Textebene liefert. Schnell und exakt.
  2. macOS Vision (ueber PyObjC) — echte OCR fuer Bild-Scans und PDFs ohne
     Textebene. Laeuft vollstaendig offline auf dem Mac.
  3. Kein Verfahren verfuegbar (z.B. Linux-Server ohne Poppler) → der Beleg
     wird trotzdem archiviert, die Felder werden von Hand erfasst.

Dieses Modul kennt die Datenbank nicht — es liefert nur Dateien und Text.
Die Verknuepfung mit Buchungen macht app.py.
"""
import hashlib
import re
import shutil
import subprocess
import unicodedata
from datetime import date, datetime
from pathlib import Path

BASIS = Path(__file__).parent
ARCHIV = BASIS / "belege"          # revisionssichere Ablage, je Jahr ein Ordner
THUMBS = ARCHIV / ".vorschau"      # abgeleitete Vorschaubilder (jederzeit neu erzeugbar)

# Was der Scanner liefern darf. Bewusst eng — kein Office, keine Archive.
ERLAUBTE_ENDUNGEN = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic"}

# Wie viele Seiten eines PDF durch die OCR gehen. Rechnungen sind kurz;
# die Deckelung verhindert, dass ein 200-Seiten-Scan die Seite blockiert.
MAX_OCR_SEITEN = 8

# Ab wie vielen Zeichen die Textebene eines PDF als brauchbar gilt.
# Darunter greift die Bild-OCR (typisch: Scan ohne Textebene liefert 0-20
# Zeichen Kopfzeilen-Muell).
MIN_TEXTEBENE = 80


# ---------- Dateien ----------

def datei_hash(pfad: Path) -> str:
    """SHA-256 der Datei — Dubletten-Erkennung und Unveraenderbarkeitsnachweis."""
    h = hashlib.sha256()
    with open(pfad, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _slug(text: str, maxlen: int = 40) -> str:
    """Dateinamens-tauglicher Rest eines Textes (Umlaute aufgeloest)."""
    text = (text or "").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    text = text.replace("Ä", "Ae").replace("Ö", "Oe").replace("Ü", "Ue").replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return text[:maxlen].strip("-") or "beleg"


def eingang_dateien(ordner: str | None) -> list[Path]:
    """Scans im ueberwachten Eingangsordner, aelteste zuerst.

    Punktdateien und die typischen Teil-Dateien des Scanners (.part/.tmp/
    .download) werden uebersprungen, damit kein halb geschriebener Scan
    eingelesen wird."""
    if not ordner:
        return []
    p = Path(ordner).expanduser()
    if not p.is_dir():
        return []
    treffer = []
    for f in sorted(p.iterdir()):
        if not f.is_file() or f.name.startswith("."):
            continue
        if f.suffix.lower() in {".part", ".tmp", ".download", ".crdownload"}:
            continue
        if f.suffix.lower() not in ERLAUBTE_ENDUNGEN:
            continue
        treffer.append(f)
    return sorted(treffer, key=lambda f: f.stat().st_mtime)


def eingang_status(ordner: str | None) -> dict:
    """Zustand des Eingangsordners in Klartext.

    Rueckgabe: {"dateien": [...], "meldung": str|None, "schwer": bool}
    schwer=True kennzeichnet einen Einrichtungsfehler (Ordner nicht gesetzt,
    nicht vorhanden, keine Rechte). Der gehoert dauerhaft auf die Seite und
    nicht erst als Meldung nach dem Klick — sonst sucht man lange, warum
    'keine neuen Scans' gemeldet wird, obwohl welche da sind."""
    if not (ordner or "").strip():
        return {"dateien": [], "schwer": True,
                "meldung": "Es ist kein Eingangsordner eingestellt — trag ihn unter "
                           "DATEV-Export → Einstellungen ein."}
    p = Path(ordner).expanduser()
    if not p.exists():
        return {"dateien": [], "schwer": True,
                "meldung": f"Der Eingangsordner „{p}“ existiert nicht. Entweder anlegen "
                           f"oder die Einstellung auf den Ordner ändern, in den der "
                           f"Scanner tatsächlich speichert."}
    if not p.is_dir():
        return {"dateien": [], "schwer": True, "meldung": f"„{p}“ ist kein Ordner."}
    try:
        alle = [f for f in p.iterdir() if f.is_file() and not f.name.startswith(".")]
    except PermissionError:
        return {"dateien": [], "schwer": True,
                "meldung": f"Auf „{p}“ darf nicht zugegriffen werden — bitte die "
                           f"Ordnerrechte prüfen."}
    treffer = eingang_dateien(ordner)
    if treffer:
        return {"dateien": treffer, "meldung": None, "schwer": False}
    if not alle:
        return {"dateien": [], "schwer": False,
                "meldung": f"Im Ordner „{p}“ liegen zurzeit keine Scans."}
    endungen = sorted({f.suffix.lower() or "(ohne Endung)" for f in alle})
    return {"dateien": [], "schwer": False,
            "meldung": f"Im Ordner „{p}“ liegen {len(alle)} Datei(en), aber keine in einem "
                       f"zulässigen Format. Vorhanden: {', '.join(endungen[:6])} — "
                       f"zulässig sind {', '.join(sorted(ERLAUBTE_ENDUNGEN))}."}


def archivieren(quelle: Path, beleg_nr: str, jahr: int, bezeichnung: str = "",
                verschieben: bool = False) -> tuple[Path, str, int]:
    """Legt die Datei unter belege/<jahr>/<belegnr>_<name>.<ext> ab.

    Rueckgabe: (Pfad relativ zu ARCHIV, sha256, Groesse in Byte).
    Die Zieldatei wird auf 0444 gesetzt — sie ist danach nur noch lesbar,
    Aenderungen laufen ueber einen neuen Beleg (GoBD-Unveraenderbarkeit).
    """
    ziel_dir = ARCHIV / str(jahr)
    ziel_dir.mkdir(parents=True, exist_ok=True)
    name = f"{beleg_nr}_{_slug(bezeichnung or quelle.stem)}{quelle.suffix.lower()}"
    ziel = ziel_dir / name
    # Nummer ist eindeutig, ein Zusammenstoss waere ein Programmfehler —
    # trotzdem nie eine bestehende Archivdatei ueberschreiben.
    zaehler = 1
    while ziel.exists():
        zaehler += 1
        ziel = ziel_dir / f"{beleg_nr}_{_slug(bezeichnung or quelle.stem)}-{zaehler}{quelle.suffix.lower()}"
    shutil.copy2(quelle, ziel)
    ziel.chmod(0o444)
    if verschieben:
        try:
            quelle.unlink()
        except OSError:
            pass  # Eingangsdatei bleibt liegen — das Archiv steht, das zaehlt
    return ziel.relative_to(ARCHIV), datei_hash(ziel), ziel.stat().st_size


def pruefe_unveraendert(rel_pfad: str, soll_hash: str) -> bool:
    """Vergleicht den gespeicherten Fingerabdruck mit der Datei auf Platte."""
    p = ARCHIV / rel_pfad
    if not p.exists():
        return False
    return datei_hash(p) == soll_hash


# ---------- Texterkennung ----------

def _pdftotext(pfad: Path) -> str:
    """Textebene eines PDF auslesen (Poppler). Leerer String, wenn keine da."""
    if not shutil.which("pdftotext"):
        return ""
    try:
        r = subprocess.run(
            ["pdftotext", "-layout", "-f", "1", "-l", str(MAX_OCR_SEITEN), str(pfad), "-"],
            capture_output=True, timeout=60)
        return r.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


_PDF_TEXT_OPS = re.compile(rb"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>|BT|ET|TJ|Tj|'|\"|Td|TD|T\*")


def _pdf_string(roh: bytes) -> str:
    """Inhalt eines PDF-Stringliterals in Text wandeln."""
    if roh.startswith(b"<"):
        hexziffern = re.sub(rb"[^0-9A-Fa-f]", b"", roh[1:-1])
        if len(hexziffern) % 2:
            hexziffern += b"0"
        roh = bytes.fromhex(hexziffern.decode("ascii"))
    else:
        roh = roh[1:-1]
        ersatz = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b",
                  b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}
        raus, i = bytearray(), 0
        while i < len(roh):
            if roh[i:i + 1] == b"\\" and i + 1 < len(roh):
                folge = roh[i + 1:i + 2]
                if folge in ersatz:
                    raus += ersatz[folge]
                    i += 2
                elif folge.isdigit():
                    oktal = roh[i + 1:i + 4]
                    oktal = oktal[:len(oktal) - len(oktal.lstrip(b"01234567")) or len(oktal)]
                    ziffern = bytes(c for c in oktal if 0x30 <= c <= 0x37)[:3]
                    raus.append(int(ziffern, 8) & 0xFF)
                    i += 1 + len(ziffern)
                else:
                    i += 2
            else:
                raus += roh[i:i + 1]
                i += 1
        roh = bytes(raus)
    return roh.decode("cp1252", "replace")


def _pdftext_pur(pfad: Path) -> str:
    """Textebene eines PDF ohne externe Programme auslesen.

    Reine Notloesung fuer Systeme ohne Poppler und ohne Vision (z.B. den
    Webserver): dekomprimiert die Inhalts-Streams und sammelt die Zeichen
    aus den Textoperatoren ein. Zeichenkodierungen ausserhalb von WinAnsi
    (eingebettete Schriften mit eigener Kodierung) kommen dabei als Unsinn
    heraus — deshalb steht dieses Verfahren an letzter Stelle und sein
    Ergebnis wird nur genommen, wenn es plausibel aussieht."""
    import zlib

    try:
        roh = pfad.read_bytes()
    except OSError:
        return ""
    teile = []
    for treffer in re.finditer(rb"stream\r?\n(.*?)endstream", roh, re.DOTALL):
        block = treffer.group(1)
        try:
            block = zlib.decompress(block)
        except zlib.error:
            continue          # unkomprimiert oder anderer Filter — ueberspringen
        if b"BT" not in block:
            continue
        zeile = []
        for op in _PDF_TEXT_OPS.finditer(block):
            zeichen = op.group(0)
            if zeichen[:1] in (b"(", b"<"):
                zeile.append(_pdf_string(zeichen))
            elif zeichen in (b"Td", b"TD", b"T*", b"ET"):
                if zeile:
                    teile.append("".join(zeile))
                    zeile = []
        if zeile:
            teile.append("".join(zeile))
    text = "\n".join(teile)
    # Plausibilitaetspruefung. PDFs mit eingebetteten Teilschriften bilden ihre
    # Glyphen auf eigene Codes ab — dann kommt hier zwar „Text" heraus, aber
    # nur Buchstabensalat ohne echte Woerter. Lieber nichts liefern als
    # Unsinn, der als Betrag oder Datum vorgeschlagen wird.
    if not text.strip():
        return ""
    druckbar = sum(1 for z in text if z.isprintable() or z in "\n\t")
    woerter = re.findall(r"[A-Za-zÄÖÜäöüß]{4,}", text)
    if druckbar / len(text) < 0.85 or not re.search(r"\d", text) or len(woerter) < 5:
        return ""
    return text


def _cg_images(pfad: Path):
    """Seiten der Datei als CGImage — PDF wird mit 144 dpi gerendert."""
    import Quartz
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(str(pfad))
    if pfad.suffix.lower() == ".pdf":
        doc = Quartz.CGPDFDocumentCreateWithURL(url)
        if doc is None:
            return
        seiten = min(Quartz.CGPDFDocumentGetNumberOfPages(doc), MAX_OCR_SEITEN)
        for nr in range(1, seiten + 1):
            bild = _pdf_seite_bild(doc, nr)
            if bild is not None:
                yield bild
        return
    src = Quartz.CGImageSourceCreateWithURL(url, None)
    if src is None:
        return
    bild = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if bild is not None:
        yield bild


def _pdf_seite_bild(doc, nr: int, skalierung: float = 2.0):
    """Eine PDF-Seite in ein Bitmap rendern (weisser Hintergrund)."""
    import Quartz

    seite = Quartz.CGPDFDocumentGetPage(doc, nr)
    if seite is None:
        return None
    box = Quartz.CGPDFPageGetBoxRect(seite, Quartz.kCGPDFMediaBox)
    breite = int(box.size.width * skalierung)
    hoehe = int(box.size.height * skalierung)
    if breite <= 0 or hoehe <= 0 or breite * hoehe > 40_000_000:
        return None
    farbraum = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(
        None, breite, hoehe, 8, 0, farbraum, Quartz.kCGImageAlphaNoneSkipLast)
    if ctx is None:
        return None
    Quartz.CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 1.0)
    Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, breite, hoehe))
    Quartz.CGContextScaleCTM(ctx, skalierung, skalierung)
    Quartz.CGContextTranslateCTM(ctx, -box.origin.x, -box.origin.y)
    Quartz.CGContextDrawPDFPage(ctx, seite)
    return Quartz.CGBitmapContextCreateImage(ctx)


def _vision_ocr(pfad: Path) -> str:
    """Texterkennung ueber das macOS-Vision-Framework (offline, ohne Cloud)."""
    try:
        import Vision
    except ImportError:
        return ""
    teile = []
    try:
        for bild in _cg_images(pfad):
            handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(bild, None)
            req = Vision.VNRecognizeTextRequest.alloc().init()
            # 0 = accurate (langsamer, aber bei Rechnungen deutlich zuverlaessiger)
            req.setRecognitionLevel_(0)
            req.setRecognitionLanguages_(["de-DE", "en-US"])
            req.setUsesLanguageCorrection_(True)
            ok, _ = handler.performRequests_error_([req], None)
            if not ok:
                continue
            for obs in (req.results() or []):
                kandidaten = obs.topCandidates_(1)
                if kandidaten:
                    teile.append(kandidaten[0].string())
            teile.append("")  # Seitenumbruch
    except Exception:
        return "\n".join(teile)  # was bis hierher erkannt wurde, ist brauchbar
    return "\n".join(teile)


def ocr_verfuegbar() -> dict:
    """Welche Erkennungsverfahren laufen auf diesem Rechner?"""
    try:
        import Vision  # noqa: F401
        vision = True
    except ImportError:
        vision = False
    return {"pdftotext": bool(shutil.which("pdftotext")), "vision": vision,
            "pdf_pur": True}


def text_erkennen(pfad: Path) -> tuple[str, str]:
    """Text der Datei ermitteln. Rueckgabe: (text, verfahren).

    Reihenfolge: Textebene per Poppler, ersatzweise die eingebaute
    PDF-Auswertung, zuletzt die Bild-OCR. 'keins' heisst: von Hand erfassen."""
    text, verfahren = "", "keins"
    if pfad.suffix.lower() == ".pdf":
        text = _pdftotext(pfad)
        if len(text.strip()) >= MIN_TEXTEBENE:
            return text, "textebene"
        if not text.strip():
            text = _pdftext_pur(pfad)
            if len(text.strip()) >= MIN_TEXTEBENE:
                return text, "textebene (eingebaut)"
        verfahren = "textebene"
    ocr = _vision_ocr(pfad)
    if ocr.strip():
        if text.strip():
            return text + "\n" + ocr, "textebene+vision"
        return ocr, "vision"
    return text, verfahren if text.strip() else "keins"


def vorschau_erzeugen(rel_pfad: str) -> Path | None:
    """PNG-Vorschau der ersten Seite fuer die Eingangsliste. None, wenn das
    auf diesem System nicht geht (dann zeigt die Oberflaeche ein Symbol)."""
    quelle = ARCHIV / rel_pfad
    if not quelle.exists():
        return None
    ziel = THUMBS / (re.sub(r"[/\\]", "_", rel_pfad) + ".png")
    if ziel.exists() and ziel.stat().st_mtime >= quelle.stat().st_mtime:
        return ziel
    try:
        import Quartz
        from CoreFoundation import CFURLCreateWithFileSystemPath, kCFURLPOSIXPathStyle

        bild = next(_cg_images(quelle), None)
        if bild is None:
            return None
        THUMBS.mkdir(parents=True, exist_ok=True)
        url = CFURLCreateWithFileSystemPath(None, str(ziel), kCFURLPOSIXPathStyle, False)
        dest = Quartz.CGImageDestinationCreateWithURL(url, "public.png", 1, None)
        if dest is None:
            return None
        Quartz.CGImageDestinationAddImage(dest, bild, None)
        if not Quartz.CGImageDestinationFinalize(dest):
            return None
        return ziel
    except Exception:
        return None


# ---------- Inhalte aus dem Text ziehen ----------

_BETRAG_RE = re.compile(r"(?<![\d,.])(\d{1,3}(?:[.\s]\d{3})*|\d+)[,](\d{2})(?![\d])")
_DATUM_RE = re.compile(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2,4})\b")
_IBAN_RE = re.compile(r"\b([A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{2,4}){2,8})\b")
_RENR_RE = re.compile(
    r"(?:rechnung(?:s)?[\-\s]?(?:nr|nummer)|beleg[\-\s]?nr|invoice[\-\s]?(?:no|number)|"
    r"rg[\-\s]?nr)\.?\s*[:.]?\s*([A-Za-z0-9][A-Za-z0-9\-/_.]{2,29})",
    re.IGNORECASE)

# Reihenfolge = Priorisierung: „Zu zahlen" schlaegt „Summe" schlaegt Groesstbetrag.
_BETRAG_SIGNALE = [
    r"zu\s*zahlen(?:er\s*betrag)?", r"zahlbetrag", r"endbetrag", r"gesamtbetrag",
    r"rechnungsbetrag", r"gesamtsumme", r"bruttobetrag", r"gesamt\s*brutto",
    r"summe\s*brutto", r"total", r"gesamt", r"summe",
]
_DATUM_SIGNALE = [r"rechnungsdatum", r"belegdatum", r"lieferdatum", r"datum", r"vom"]


def _zahl(treffer) -> float:
    ganz = treffer.group(1).replace(".", "").replace(" ", "")
    return float(f"{ganz}.{treffer.group(2)}")


def _betrag_aus_text(text: str) -> tuple[float | None, str]:
    """Rechnungsbetrag schaetzen. Rueckgabe: (Betrag, Fundstelle als Beleg).

    Drei Stufen, weil Rechnungen sehr unterschiedlich aussehen:
      1. Signalwort und Betrag in derselben Zeile — der Normalfall bei
         pdftotext -layout und bei sauber gesetzten PDFs.
      2. Spaltenblock: die Bild-OCR liefert bei Tabellen erst alle
         Beschriftungen und danach alle Betraege. Dann gehoert der k-te
         Betrag zur k-ten Beschriftung.
      3. Groesster Betrag im Dokument — der Bruttoendbetrag ist fast
         immer der hoechste Wert auf einer Rechnung.
    """
    zeilen = [z for z in text.splitlines() if z.strip()]
    hat_betrag = [bool(_BETRAG_RE.search(z)) for z in zeilen]

    # Stufe 1 — Signalwort und Betrag in einer Zeile
    for signal in _BETRAG_SIGNALE:
        muster = re.compile(signal, re.IGNORECASE)
        for i, zeile in enumerate(zeilen):
            if muster.search(zeile) and hat_betrag[i]:
                treffer = list(_BETRAG_RE.finditer(zeile))
                return round(max(_zahl(t) for t in treffer), 2), zeile.strip()[:120]

    # Stufe 2 — Beschriftungsblock, danach Betragsblock
    for signal in _BETRAG_SIGNALE:
        muster = re.compile(signal, re.IGNORECASE)
        for i, zeile in enumerate(zeilen):
            if not muster.search(zeile) or hat_betrag[i]:
                continue
            start = i
            while start > 0 and not hat_betrag[start - 1]:
                start -= 1
            ende = i
            while ende + 1 < len(zeilen) and not hat_betrag[ende + 1]:
                ende += 1
            werte = []
            j = ende + 1
            while j < len(zeilen) and hat_betrag[j]:
                werte.append(zeilen[j])
                j += 1
            k = i - start
            if k < len(werte):
                treffer = list(_BETRAG_RE.finditer(werte[k]))
                return (round(max(_zahl(t) for t in treffer), 2),
                        f"{zeile.strip()[:60]} → {werte[k].strip()[:60]}")

    # Stufe 3 — groesster Betrag
    alle = [_zahl(t) for t in _BETRAG_RE.finditer(text)]
    if alle:
        return round(max(alle), 2), "größter Betrag im Dokument"
    return None, ""


def _datum_aus_text(text: str) -> str | None:
    """Belegdatum als ISO-String. Zukunft und ferne Vergangenheit fliegen raus."""
    def normieren(t) -> str | None:
        tag, monat, jahr = int(t.group(1)), int(t.group(2)), int(t.group(3))
        if jahr < 100:
            jahr += 2000
        try:
            d = date(jahr, monat, tag)
        except ValueError:
            return None
        if not (date.today().year - 12 <= d.year <= date.today().year + 1):
            return None
        if d > date.today():
            return None
        return d.isoformat()

    zeilen = text.splitlines()
    for signal in _DATUM_SIGNALE:
        muster = re.compile(signal, re.IGNORECASE)
        for i, zeile in enumerate(zeilen):
            if not muster.search(zeile):
                continue
            for kandidat in (zeile, zeilen[i + 1] if i + 1 < len(zeilen) else ""):
                for t in _DATUM_RE.finditer(kandidat):
                    iso = normieren(t)
                    if iso:
                        return iso
    for t in _DATUM_RE.finditer(text):
        iso = normieren(t)
        if iso:
            return iso
    return None


def _lieferant_aus_text(text: str, bekannte: list[str] | None = None) -> str:
    """Absender bestimmen. Bekannte Namen aus den Kontobewegungen haben Vorrang —
    das trifft besser als jede Heuristik auf dem Briefkopf."""
    klein = text.lower()
    if bekannte:
        treffer = [n for n in bekannte if n and len(n) >= 4 and n.lower() in klein]
        if treffer:
            return max(treffer, key=len)
    for zeile in text.splitlines():
        z = zeile.strip()
        if len(z) < 3 or len(z) > 60:
            continue
        if re.fullmatch(r"[\d\s.,:/€%-]+", z):
            continue
        if re.search(r"rechnung|invoice|seite\s*\d|datum|kunden", z, re.IGNORECASE):
            continue
        return z
    return ""


def _iban_gueltig(iban: str) -> bool:
    """Pruefsumme nach ISO 13616 (Modulo 97). Faengt vor allem die von der
    OCR am Zeilenende abgeschnittenen Bruchstuecke ab."""
    iban = iban.replace(" ", "").upper()
    if not (15 <= len(iban) <= 34) or not iban[:2].isalpha() or not iban[2:4].isdigit():
        return False
    umgestellt = iban[4:] + iban[:4]
    ziffern = "".join(str(ord(z) - 55) if z.isalpha() else z for z in umgestellt)
    if not ziffern.isdigit():
        return False
    return int(ziffern) % 97 == 1


def _iban_aus_text(text: str) -> str:
    for t in _IBAN_RE.finditer(text):
        kandidat = t.group(1).replace(" ", "")
        if _iban_gueltig(kandidat):
            return kandidat
    return ""


def analysiere(text: str, bekannte_lieferanten: list[str] | None = None) -> dict:
    """Aus dem erkannten Text die Belegfelder schaetzen.

    Alles hier ist ein VORSCHLAG — die Werte landen in einem Formular, das
    der Anwender bestaetigt. Nichts wird ungeprueft gebucht."""
    betrag, fundstelle = _betrag_aus_text(text)
    renr = _RENR_RE.search(text)
    ust = re.search(r"(19|7)\s*%", text)
    return {
        "betrag": betrag,
        "betrag_fundstelle": fundstelle,
        "beleg_datum": _datum_aus_text(text),
        "lieferant": _lieferant_aus_text(text, bekannte_lieferanten),
        "rechnungsnummer": (renr.group(1).strip(" .:-") if renr else ""),
        "iban": _iban_aus_text(text),
        "ust_satz": (float(ust.group(1)) if ust else None),
    }


# "Seite 2 von 3", "Blatt 2/3", "Page 2 of 3"
_SEITEN_RE = re.compile(
    r"(?:seite|blatt|page)\s*(\d{1,3})\s*(?:von|of|/)\s*(\d{1,3})", re.IGNORECASE)


def seitenangaben(text: str) -> list[tuple[int, int]]:
    """Alle Seitenangaben im Belegtext als (Seite, Gesamtseiten)."""
    treffer = []
    for m in _SEITEN_RE.finditer(text or ""):
        seite, gesamt = int(m.group(1)), int(m.group(2))
        if 1 <= seite <= gesamt <= 200:
            treffer.append((seite, gesamt))
    return treffer


def pruefhinweise(text: str, betrag, beleg_datum) -> list[dict]:
    """Auffaelligkeiten, die auf ein zerrissenes Dokument hindeuten.

    Wichtig fuer die Treffsicherheit: Ein KORREKT gescanntes mehrseitiges PDF
    enthaelt ebenfalls "Seite 2 von 3" im Text — es enthaelt aber ALLE
    Seitenangaben von 1 bis n. Gemeckert wird deshalb nur, wenn die Seitenfolge
    unvollstaendig ist oder nicht bei 1 beginnt.

    Rueckgabe: Liste aus {"stufe": "hoch"|"hinweis", "text": ...}.
    Es wird nichts automatisch zusammengefuehrt — das entscheidet der Anwender.
    """
    hinweise: list[dict] = []
    seiten = seitenangaben(text)
    if seiten:
        gesamt = max(g for _, g in seiten)
        vorhanden = {s for s, _ in seiten}
        if gesamt > 1:
            if 1 not in vorhanden:
                hinweise.append({
                    "stufe": "hoch",
                    "text": f"Der Belegtext beginnt bei Seite {min(vorhanden)} von {gesamt} — "
                            f"die erste Seite fehlt. Vermutlich wurde ein mehrseitiges "
                            f"Dokument in einzelne Dateien zerlegt.",
                })
            elif len(vorhanden) < gesamt:
                fehlend = sorted(set(range(1, gesamt + 1)) - vorhanden)
                liste = ", ".join(str(f) for f in fehlend)
                hinweise.append({
                    "stufe": "hoch",
                    "text": f"Laut Belegtext hat das Dokument {gesamt} Seiten, erfasst ist "
                            f"aber nur Seite {', '.join(str(s) for s in sorted(vorhanden))}. "
                            f"Es fehlt Seite {liste}.",
                })
    # Weiche Signale nur, wenn es gar keine Seitenangabe gibt
    elif betrag and not beleg_datum:
        hinweise.append({
            "stufe": "hinweis",
            "text": "Betrag erkannt, aber kein Belegdatum — das ist typisch für eine "
                    "Folgeseite. Bitte prüfen, ob der Betrag wirklich der Rechnungsbetrag "
                    "ist und nicht eine einzelne Position.",
        })
    elif beleg_datum and not betrag:
        hinweise.append({
            "stufe": "hinweis",
            "text": "Belegdatum erkannt, aber kein Betrag — das ist typisch für die erste "
                    "Seite eines mehrteiligen Dokuments.",
        })
    return hinweise


def treffer_bewerten(beleg: dict, buchung, tage_fenster: int = 60) -> float:
    """Wie gut passt eine Kontobewegung zu einem Beleg? 0 = gar nicht.

    Betrag ist das harte Kriterium (Cent-genau, 1 Cent Toleranz fuer
    Rundungen). Datum und Name feilen die Reihenfolge nach: bezahlt wird
    nach dem Rechnungsdatum, deshalb ist das Fenster nach hinten offen und
    nach vorn nur ein paar Tage (Lastschrift kann vordatiert sein)."""
    if not beleg.get("betrag"):
        return 0.0
    diff = abs(abs(buchung["betrag"] or 0) - float(beleg["betrag"]))
    if diff > 0.01:
        return 0.0
    punkte = 60.0
    if beleg.get("beleg_datum") and buchung["buchungsdatum"]:
        try:
            tage = (date.fromisoformat(buchung["buchungsdatum"][:10])
                    - date.fromisoformat(beleg["beleg_datum"])).days
        except ValueError:
            tage = None
        if tage is not None:
            if -5 <= tage <= tage_fenster:
                punkte += 25 * (1 - min(max(tage, 0), tage_fenster) / tage_fenster)
            else:
                punkte -= 20
    name = (buchung["name"] or "").lower()
    lieferant = (beleg.get("lieferant") or "").lower()
    if name and lieferant:
        wort = next((w for w in re.split(r"\W+", lieferant) if len(w) >= 4), "")
        if wort and wort in name:
            punkte += 15
    if beleg.get("rechnungsnummer"):
        rn = beleg["rechnungsnummer"].lower()
        haystack = f"{buchung['zweck'] or ''} {buchung['kundenreferenz'] or ''}".lower()
        if len(rn) >= 4 and rn in haystack:
            punkte += 30
    return round(punkte, 1)


def naechste_belegnummer(vorhandene: list[str], jahr: int) -> str:
    """Fortlaufende Nummer im Format JJJJ-NNNNN, luecklos je Jahr."""
    praefix = f"{jahr}-"
    nummern = [int(n[len(praefix):]) for n in vorhandene
               if n and n.startswith(praefix) and n[len(praefix):].isdigit()]
    return f"{praefix}{(max(nummern) + 1) if nummern else 1:05d}"


def jetzt() -> str:
    return datetime.now().isoformat(timespec="seconds")
