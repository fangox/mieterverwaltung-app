"""CSV-Parser für Bank-Kontoauszüge.

Erkennt das Format automatisch anhand der Spaltenüberschriften (Aliase), statt
auf eine einzige Bank festgelegt zu sein. Damit funktionieren u. a.:

  * Outbank-Export (Datum;Betrag;Name;Nummer;Bank;Zweck;Konto)
  * Sparkasse CAMT-CSV (Buchungstag;Betrag;Beguenstigter/Zahlungspflichtiger;
    Kontonummer/IBAN;Verwendungszweck;Auftragskonto;…)
  * Volksbank/VR-CSV (Buchungstag;Name Zahlungsbeteiligter;
    IBAN Zahlungsbeteiligter;Verwendungszweck;Betrag;… ggf. Soll/Haben-Spalte)

Neue Formate lassen sich meist durch Ergänzen der Alias-Listen abdecken, ohne
die Logik anzufassen.
"""
import csv
import hashlib
import io
import re
from datetime import datetime
from typing import Iterator


def _parse_date(s: str) -> str | None:
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%d.%m.%y", "%d.%m.%Y", "%Y-%m-%d", "%d.%m.%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(s: str) -> float | None:
    s = (s or "").strip().replace(" ", "").replace(" ", "")
    if not s:
        return None
    # Vorzeichen / Klammern (1.234,56-) und Waehrungssymbole entfernen
    neg = s.startswith("-") or s.endswith("-") or (s.startswith("(") and s.endswith(")"))
    s = s.replace("€", "").replace("EUR", "").strip("()+-")
    # DE-Format: 1.234,56 → 1234.56 · EN-Format: 1,234.56 → 1234.56 · "880" → 880.0
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):        # Komma ist Dezimaltrenner (DE)
            s = s.replace(".", "").replace(",", ".")
        else:                                   # Punkt ist Dezimaltrenner (EN)
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        val = float(s)
    except ValueError:
        return None
    return -val if neg else val


def _norm(h: str) -> str:
    """Header-Name auf Kleinbuchstaben ohne Sonderzeichen normalisieren."""
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


# Kanonisches Feld -> moegliche (normalisierte) Spaltenueberschriften, in Vorrang.
_ALIASES = {
    "datum":  ["buchungstag", "buchungsdatum", "datum", "belegdatum", "wertstellungsdatum"],
    "valuta": ["valutadatum", "valuta", "wertstellung", "wertstellungstag"],
    "betrag": ["betrag", "umsatz", "betrageur", "betraineur", "umsatzeur", "saldo"],
    "shkennzeichen": ["sollhabenkennzeichen", "shkennzeichen", "sollhaben", "sh", "debitcredit", "kennzeichen"],
    "waehrung": ["waehrung", "währung", "waehrungeur", "currency"],
    "name": ["name", "beguenstigterzahlungspflichtiger", "beguenstigter", "namezahlungsbeteiligter",
             "empfaengerauftraggeber", "auftraggeberempfaenger", "empfaenger", "auftraggeber",
             "zahlungsbeteiligter", "namezahlungspflichtiger"],
    "iban": ["iban", "kontonummeriban", "ibanzahlungsbeteiligter", "kontonummer", "nummer",
             "ibanauftraggeberempfaenger", "kontonummerempfaenger"],
    "bic": ["bic", "bicswiftcode", "swift", "bank", "biczahlungsbeteiligter"],
    "zweck": ["verwendungszweck", "zweck", "verwendungszwecke", "vwz"],
    "buchungstext": ["buchungstext", "umsatzart", "vorgang", "transaktionsart"],
    "konto": ["auftragskonto", "konto", "bezeichnungauftragskonto", "eigeneskonto", "kontobezeichnung"],
    "kundenreferenz": ["kundenreferenz", "kundenreferenzendtoendref", "endtoendreferenz", "endtoend"],
    "mandatsreferenz": ["mandatsreferenz", "mandatsref"],
}


def _sniff_delimiter(first_line: str) -> str:
    cand = {d: first_line.count(d) for d in (";", "\t", ",")}
    best = max(cand, key=cand.get)
    return best if cand[best] > 0 else ";"


def _build_colmap(fieldnames: list) -> dict:
    """Ordnet jedem kanonischen Feld die tatsaechliche Spaltenueberschrift zu."""
    norm_to_real = {}
    for fn in fieldnames or []:
        norm_to_real.setdefault(_norm(fn), fn)
    colmap = {}
    for canon, aliases in _ALIASES.items():
        for a in aliases:
            if a in norm_to_real:
                colmap[canon] = norm_to_real[a]
                break
    return colmap


def detect_format(content: bytes) -> str:
    """Liefert einen sprechenden Format-Namen fuer die Rueckmeldung."""
    try:
        text = content.decode("utf-8-sig", errors="replace")
    except Exception:
        return "unbekannt"
    head = text.splitlines()[0] if text.splitlines() else ""
    n = _norm(head)
    if "beguenstigterzahlungspflichtiger" in n or "kontonummeriban" in n:
        return "Sparkasse (CAMT-CSV)"
    if "namezahlungsbeteiligter" in n or "ibanzahlungsbeteiligter" in n:
        return "Volksbank/VR-CSV"
    if "nummer" in n and "bank" in n and "zweck" in n:
        return "Outbank"
    colmap = _build_colmap(head.split(_sniff_delimiter(head)))
    if "datum" in colmap and "betrag" in colmap:
        return "Bank-CSV (generisch)"
    return "unbekannt"


def _iter_bank_rows(content: bytes) -> Iterator[dict]:
    """Kernparser: liefert je Buchung ein kanonisches Dict mit VORZEICHEN-
    behaftetem Betrag (Eingang > 0, Ausgang < 0). Format wird automatisch
    erkannt; unbekannte/leere Spalten bleiben leer."""
    text = content.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    if not lines:
        return
    delim = _sniff_delimiter(lines[0])
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    colmap = _build_colmap(reader.fieldnames or [])
    if "betrag" not in colmap or "datum" not in colmap:
        return  # kein erkennbarer Kontoauszug

    def g(raw, canon):
        col = colmap.get(canon)
        return (raw.get(col) or "").strip() if col else ""

    for raw in reader:
        betrag = _parse_amount(g(raw, "betrag"))
        if betrag is None:
            continue
        # Soll/Haben-Kennzeichen (VR/MT940): 'S'/'Soll'/'D' → Abbuchung
        sh = g(raw, "shkennzeichen").upper()
        if sh:
            if sh.startswith("S") or sh.startswith("D"):
                betrag = -abs(betrag)
            elif sh.startswith("H") or sh.startswith("C"):
                betrag = abs(betrag)
        zweck = g(raw, "zweck")
        if not zweck:  # manche Formate haben nur Buchungstext
            zweck = g(raw, "buchungstext")
        yield {
            "buchungsdatum": _parse_date(g(raw, "datum")),
            "valuta": _parse_date(g(raw, "valuta")),
            "betrag": betrag,
            "waehrung": (g(raw, "waehrung") or "EUR"),
            "name": g(raw, "name"),
            "iban": g(raw, "iban").replace(" ", ""),
            "bic": g(raw, "bic"),
            "zweck": zweck,
            "konto": g(raw, "konto"),
            "kundenreferenz": g(raw, "kundenreferenz"),
            "mandatsreferenz": g(raw, "mandatsreferenz"),
        }


def _row_hash(row: dict) -> str:
    """Stabile ID je Buchung — verhindert Duplikate beim Re-Import."""
    key = "|".join([
        row.get("buchungsdatum") or "",
        f"{row.get('betrag', 0):.2f}",
        row.get("iban") or "",
        row.get("name") or "",
        (row.get("zweck") or "")[:80],
        row.get("konto") or "",
    ])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _ausgabe_hash(row: dict) -> str:
    key = "|".join([
        row.get("buchungsdatum") or "",
        f"{row.get('betrag', 0):.2f}",
        row.get("iban") or "",
        row.get("name") or "",
        (row.get("zweck") or "")[:80],
        row.get("konto") or "",
    ])
    return hashlib.sha256(("ausgabe|" + key).encode("utf-8")).hexdigest()[:32]


def parse_outbank_csv(content: bytes) -> Iterator[dict]:
    """Eingänge (Betrag > 0) aus einem Kontoauszug — Format egal.
    (Name aus historischen Gruenden; parst jetzt jedes erkannte Format.)"""
    for row in _iter_bank_rows(content):
        if row["betrag"] is None or row["betrag"] <= 0:
            continue
        r = dict(row)
        r["betrag"] = row["betrag"]
        r["hash"] = _row_hash(r)
        yield r


def parse_outbank_ausgaben_csv(content: bytes) -> Iterator[dict]:
    """Ausgänge (Betrag < 0, als positiver Betrag) aus einem Kontoauszug —
    Format egal."""
    for row in _iter_bank_rows(content):
        if row["betrag"] is None or row["betrag"] >= 0:
            continue
        r = dict(row)
        r["betrag"] = abs(row["betrag"])
        r["hash"] = _ausgabe_hash(r)
        yield r
