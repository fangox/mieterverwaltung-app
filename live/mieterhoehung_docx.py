"""Generiert ein Word-Dokument (.docx) mit Mieterhoehungs-Anschreiben.

Pro Mieter ein Brief auf eigener Seite (DIN-A4). Aufbau gemaess DIN 5008:
Absender klein oben, Empfaengeradressfeld, Datum rechts, Betreff fett,
Anrede, Brieftext, Tabelle alt/+/neu, NK-Hinweis, Zustimmungsfrist,
Grussformel + Unterschrift.

Aufruf: build_docx(context, briefe, output_path).

Brieftext-Bausteine sind als DEFAULT_*-Strings am Modulanfang exportiert
und werden ueber ctx['text_*'] eingesteuert. Platzhalter in geschweiften
Klammern werden vor dem Schreiben ersetzt:
  {stadt} {mietspiegel_neu} {mietspiegel_alt} {prozent_txt}
  {wirksam_ab_txt} {wirksam_ab_kurz} {zustimmung_bis_txt}
"""
from datetime import date

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.shared import Cm, Pt


# ---------- Anrede-Logik ----------

ANREDE_OPTIONS = [
    ("Frau",              "Frau"),
    ("Herrn",             "Herrn"),
    ("Eheleute_FundH",    "Eheleute / Paar (Frau + Herrn)"),
    ("Eheleute_HundF",    "Eheleute / Paar (Herrn + Frau)"),
]


# ---------- Brieftext-Bausteine (Defaults, mit Platzhaltern) ----------

DEFAULT_INTRO = (
    "vor einigen Monaten ist der neue Mietspiegel der Stadt {stadt} "
    "{mietspiegel_neu} erschienen. Er löst den bislang gültigen Mietspiegel "
    "aus dem Jahr {mietspiegel_alt} ab."
)
DEFAULT_BEGRUENDUNG = (
    "Gegenüber dem Vorgängermietspiegel weist er eine durchschnittliche "
    "Kostensteigerung von rund {prozent_txt} % aus. Die tatsächlichen "
    "Kostensteigerungen — insbesondere bei Instandhaltung, Energie und "
    "kommunalen Abgaben — lagen in diesem Zeitraum deutlich darüber. Der "
    "vom Mietspiegel eröffnete Anpassungsrahmen wäre damit ebenfalls "
    "deutlich höher. Ich habe mich dennoch bewusst entschieden, mich nur "
    "moderat im mittleren Bereich des zulässigen Spielraums zu bewegen."
)
DEFAULT_BITTE = (
    "Ich bitte Sie hiermit gemäß § 558 BGB um Ihre Zustimmung zu folgender "
    "Mietanpassung mit Wirkung zum {wirksam_ab_txt}:"
)
DEFAULT_NK = "Die Betriebskostenvorauszahlung bleibt unverändert."
DEFAULT_SCHLUSS = (
    "Bitte teilen Sie mir Ihre Zustimmung bis zum {zustimmung_bis_txt} "
    "schriftlich mit. Für Rückfragen stehe ich Ihnen jederzeit gerne zur "
    "Verfügung."
)

PLATZHALTER = (
    "stadt", "mietspiegel_neu", "mietspiegel_alt", "prozent_txt",
    "wirksam_ab_txt", "wirksam_ab_kurz", "zustimmung_bis_txt",
)


def render_text(template: str, ctx: dict) -> str:
    """Ersetzt {platzhalter} sicher (kein format-Crash bei stray '{')."""
    out = template
    for k in PLATZHALTER:
        out = out.replace("{" + k + "}", str(ctx.get(k, "")))
    return out


def _split_personen(name_db: str) -> list[str]:
    """Trennt zwei Personen, falls 'Vorname Nachname, Vorname Nachname'
    oder mit ' und ' im Feld stehen."""
    if "," in name_db:
        return [p.strip() for p in name_db.split(",") if p.strip()]
    if " und " in name_db:
        return [p.strip() for p in name_db.split(" und ") if p.strip()]
    return [name_db.strip()]


def _nachname(person: str) -> str:
    """Letztes Wort des Personennamens = Nachname."""
    teile = person.strip().split()
    return teile[-1] if teile else person


def build_adresse_und_anrede(name_db: str, anrede_code: str) -> tuple[list[str], str]:
    """Erzeugt Empfaengerzeilen (Anrede + Name) und Brief-Anrede aus
    Stammdaten + gewaehltem Anrede-Code.

    Returns: (adresszeilen, brief_anrede)
    """
    personen = _split_personen(name_db)

    if anrede_code == "Frau":
        adress = [f"Frau {personen[0]}"]
        anrede = f"Sehr geehrte Frau {_nachname(personen[0])},"
    elif anrede_code == "Herrn":
        adress = [f"Herrn {personen[0]}"]
        anrede = f"Sehr geehrter Herr {_nachname(personen[0])},"
    elif anrede_code in ("Eheleute_FundH", "Eheleute_HundF") and len(personen) >= 2:
        if anrede_code == "Eheleute_FundH":
            frau, herr = personen[0], personen[1]
        else:
            herr, frau = personen[0], personen[1]
        adress = [f"Frau {frau}", f"Herrn {herr}"]
        anrede = (f"Sehr geehrte Frau {_nachname(frau)}, "
                  f"sehr geehrter Herr {_nachname(herr)},")
    elif anrede_code in ("Eheleute_FundH", "Eheleute_HundF"):
        # Nur eine Person angegeben, aber "Eheleute" gewaehlt → fallback
        adress = [personen[0]]
        anrede = "Sehr geehrte Damen und Herren,"
    else:
        # Unbekannt → neutral
        adress = personen
        anrede = "Sehr geehrte Damen und Herren,"
    return adress, anrede


# ---------- Formatting helpers ----------

def eur(v: float) -> str:
    return f"{v:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def _add_lines(doc, lines, size=11, bold=False, align=None, space_after=0):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(space_after)
    if align is not None:
        p.alignment = align
    for i, line in enumerate(lines):
        run = p.add_run(line)
        run.font.size = Pt(size)
        run.font.name = "Calibri"
        run.bold = bold
        if i < len(lines) - 1:
            run.add_break()
    return p


def _brief(doc, ctx: dict, brief: dict, page_break_before: bool):
    """Schreibt einen einzelnen Brief in das Dokument."""
    if page_break_before:
        doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # Absender klein oben
    _add_lines(doc, ctx["absender"], size=9, space_after=18)

    # Adressblock Empfaenger
    adress, brief_anrede = build_adresse_und_anrede(brief["name_db"], brief["anrede_code"])
    empf_lines = adress + [ctx["empf_strasse"], ctx["empf_plz_ort"]]
    _add_lines(doc, empf_lines, size=11, space_after=24)

    # Datum (rechts)
    _add_lines(doc, [f"{ctx['stadt']}, {ctx['briefdatum_txt']}"],
               size=11, align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=18)

    # Betreff fett
    _add_lines(doc, [f"Mieterhöhung zum {ctx['wirksam_ab_txt']}"],
               size=11, bold=True, space_after=18)

    # Anrede
    _add_lines(doc, [brief_anrede], size=11, space_after=12)

    # Brieftext (Bausteine aus ctx, mit Platzhalter-Ersatz)
    intro       = render_text(ctx.get("text_intro",       DEFAULT_INTRO),       ctx)
    begruendung = render_text(ctx.get("text_begruendung", DEFAULT_BEGRUENDUNG), ctx)
    bitte       = render_text(ctx.get("text_bitte",       DEFAULT_BITTE),       ctx)
    _add_lines(doc, [intro],       size=11, space_after=12)
    _add_lines(doc, [begruendung], size=11, space_after=12)
    _add_lines(doc, [bitte],       size=11, space_after=12)

    # Tabelle alt / + / neu
    alt = brief["kaltmiete_alt"]
    erh = brief["erhoehung"]
    neu = alt + erh
    tbl = doc.add_table(rows=3, cols=2)
    tbl.autofit = False
    rows = [
        ("Bisherige Nettokaltmiete",                                  eur(alt),         False),
        ("Erhöhung",                                                  f"+ {eur(erh)}",  False),
        (f"Neue Nettokaltmiete ab {ctx['wirksam_ab_kurz']}",          eur(neu),         True),
    ]
    for r_idx, (label, value, bold) in enumerate(rows):
        c0 = tbl.cell(r_idx, 0); c0.width = Cm(10)
        c1 = tbl.cell(r_idx, 1); c1.width = Cm(4)
        p0 = c0.paragraphs[0]; r0 = p0.add_run(label)
        r0.font.size = Pt(11); r0.font.name = "Calibri"; r0.bold = bold
        p1 = c1.paragraphs[0]; p1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        r1 = p1.add_run(value); r1.font.size = Pt(11); r1.font.name = "Calibri"; r1.bold = bold

    doc.add_paragraph().paragraph_format.space_after = Pt(0)

    nk_text = render_text(ctx.get("text_nk", DEFAULT_NK), ctx)
    _add_lines(doc, [nk_text], size=11, space_after=12)
    schluss = render_text(ctx.get("text_schluss", DEFAULT_SCHLUSS), ctx)
    _add_lines(doc, [schluss], size=11, space_after=24)

    _add_lines(doc, ["Mit freundlichen Grüßen"], size=11, space_after=48)
    _add_lines(doc, [ctx["unterschrift"]], size=11, space_after=0)


# ---------- Public API ----------

def build_docx(ctx: dict, briefe: list[dict], output_path: str) -> int:
    """Erzeugt das Word-Dokument. Returns: Anzahl Briefe."""
    doc = Document()
    for sect in doc.sections:
        sect.top_margin    = Cm(2.5)
        sect.bottom_margin = Cm(2.0)
        sect.left_margin   = Cm(2.5)
        sect.right_margin  = Cm(2.0)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)
    for i, b in enumerate(briefe):
        _brief(doc, ctx, b, page_break_before=(i > 0))
    doc.save(output_path)
    return len(briefe)


# ---------- Datumshilfen fuer Defaults ----------

_MONATE_DE = [
    "", "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]

def datum_lang(d: date | str) -> str:
    """ISO-Datum → '19. Mai 2026'."""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{d.day}. {_MONATE_DE[d.month]} {d.year}"


def datum_kurz(d: date | str) -> str:
    """ISO-Datum → '19.05.2026'."""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return d.strftime("%d.%m.%Y")
