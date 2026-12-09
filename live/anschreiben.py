"""Mieteranschreiben zur Betriebskostenabrechnung.

Haelt die Standard-Vorlagen (deutsch/englisch, aktuelle vs. ausgezogene Mieter),
ersetzt die Platzhalter und wandelt den Text in Absatz-HTML fuer den Brief.
Die Standardtexte sind bewusst neutral (keine Zahlen, keine Ortsbezuege): sie
sollen fuer jedes Haus passen und werden je Abrechnungsjahr angepasst.

Die Vorlagen sind bewusst Text und keine Templates: sie werden je Abrechnungsjahr
in `nk_jahr` gespeichert und dort vom Eigentuemer frei bearbeitet. Ersetzt wird
nur mit str.replace, damit ein Tippfehler in einer Klammer keine Exception wirft.
"""
from __future__ import annotations
import html
import re

# ── Platzhalter, die in den Vorlagen ersetzt werden ────────────────────
# (Schluessel -> Erklaerung fuer die Legende in der Oberflaeche)
PLATZHALTER = {
    "anrede":        "Sehr geehrte Frau Muster / Dear Ms Muster",
    "name":          "Name des Mieters",
    "nachname":      "nur der Nachname",
    "objekt":        "Wohnung / Wohneinheit",
    "jahr":          "Abrechnungsjahr",
    "zeitraum":      "Abrechnungszeitraum (bei Auszug bis Mietende)",
    "betrag":        "Ergebnis der Abrechnung, z. B. 1.234,56 €",
    "ergebnis":      "Nachzahlung / Guthaben",
    "frist":         "Zahlungsziel (30 Tage)",
    "kontoinhaber":  "Kontoinhaber aus den Mandantendaten",
    "iban":          "IBAN aus den Mandantendaten",
    "vz_neu":        "neue monatliche Vorauszahlung",
    "vz_alt":        "bisherige monatliche Vorauszahlung",
    "mietende":      "Ende des Mietverhaeltnisses",
    "heute":         "heutiges Datum",
}

VORLAGE_AKTUELL_DE = """{anrede},

anbei erhalten Sie die Abrechnung der Betriebskosten für das Jahr {jahr} für {objekt}.

Abgerechnet werden ausschließlich die im Mietvertrag vereinbarten Betriebskosten für den Zeitraum {zeitraum}. Die folgende Aufstellung zeigt die Kosten des Hauses, den jeweiligen Umlageschlüssel und Ihren Anteil daran.

Aus der Abrechnung ergibt sich für Sie: {ergebnis} {betrag}.

Für Rückfragen stehe ich Ihnen gern zur Verfügung."""

VORLAGE_EHEMALIG_DE = """{anrede},

auch nach dem Ende Ihres Mietverhältnisses zum {mietende} stand die Abrechnung der Betriebskosten für das Jahr {jahr} noch aus. Sie erhalten sie hiermit.

Abgerechnet ist ausschließlich der Zeitraum {zeitraum}, also bis zum Ende Ihres Mietverhältnisses. Die verbrauchsunabhängigen Positionen sind taggenau auf diesen Zeitraum umgelegt.

Aus der Abrechnung ergibt sich für Sie: {ergebnis} {betrag}.

Die Einzelheiten entnehmen Sie bitte der folgenden Aufstellung. Für Rückfragen stehe ich Ihnen gern zur Verfügung."""

VORLAGE_AKTUELL_EN = """{anrede},

please find enclosed the service charge statement for the year {jahr} for {objekt}.

The statement covers only the operating costs agreed in your tenancy agreement for the period {zeitraum}. The table below shows the costs for the building, the allocation key for each item and your share.

The result of the statement for you: {ergebnis} of {betrag}.

Please do not hesitate to contact me if you have any questions."""

VORLAGE_EHEMALIG_EN = """{anrede},

even though your tenancy ended on {mietende}, the service charge statement for the year {jahr} was still outstanding. Please find it enclosed.

The statement covers only the period {zeitraum}, that is up to the end of your tenancy. Items not based on consumption have been apportioned to that period on a daily basis.

The result of the statement for you: {ergebnis} of {betrag}.

The details can be found in the table below. Please do not hesitate to contact me if you have any questions."""

VORLAGEN = {
    ("aktuell", "de"):   VORLAGE_AKTUELL_DE,
    ("ehemalig", "de"):  VORLAGE_EHEMALIG_DE,
    ("aktuell", "en"):   VORLAGE_AKTUELL_EN,
    ("ehemalig", "en"):  VORLAGE_EHEMALIG_EN,
}


def nachname(name: str | None) -> str:
    """Nachname fuer die Anrede. Laesst Sammelbezeichnungen und Firmen ganz."""
    if not name:
        return ""
    n = str(name).strip()
    if "," in n:
        return n.split(",")[0].strip()
    teile = n.split()
    return teile[-1] if len(teile) >= 2 else n


def anrede_zeile(anrede: str | None, name: str | None, sprache: str = "de") -> str:
    nn = nachname(name)
    a = (anrede or "").strip().lower()
    if sprache == "en":
        if a == "frau":
            return f"Dear Ms {nn}"
        if a == "herr":
            return f"Dear Mr {nn}"
        if a == "familie":
            return f"Dear Mr and Mrs {nn}"
        return "Dear Sir or Madam"
    if a == "frau":
        return f"Sehr geehrte Frau {nn}"
    if a == "herr":
        return f"Sehr geehrter Herr {nn}"
    if a == "familie":
        return f"Sehr geehrte Familie {nn}"
    return "Sehr geehrte Damen und Herren"


def fuellen(vorlage: str | None, ctx: dict) -> str:
    """Ersetzt {platzhalter} durch die Werte aus ctx. Unbekannte Platzhalter
    bleiben unveraendert stehen und fallen so beim Korrekturlesen auf."""
    text = vorlage or ""
    for k, v in ctx.items():
        text = text.replace("{" + k + "}", "" if v is None else str(v))
    return text


def zu_html(text: str | None) -> str:
    """Absatz-HTML aus Klartext. Leerzeile trennt Absaetze, eine Zeile mit
    '## ' wird zur Zwischenueberschrift. Der Text wird escaped, es landet
    also kein HTML aus dem Eingabefeld im Brief."""
    if not text:
        return ""
    teile = re.split(r"\n\s*\n", text.strip())
    out = []
    for t in teile:
        t = t.strip()
        if not t:
            continue
        if t.startswith("## "):
            kopf, _, rest = t.partition("\n")
            out.append(f"<h3 class='as-h'>{html.escape(kopf[3:].strip())}</h3>")
            if rest.strip():
                out.append(f"<p>{html.escape(rest.strip()).replace(chr(10), '<br>')}</p>")
        else:
            out.append(f"<p>{html.escape(t).replace(chr(10), '<br>')}</p>")
    return "\n".join(out)
