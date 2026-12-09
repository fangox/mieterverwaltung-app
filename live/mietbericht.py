"""Miet-Report: zweimal im Monat eine E-Mail „Deine Mieten im Oktober 2026“.

Der Bericht entsteht in der App auf dem Rechner des Vermieters und geht über SEIN eigenes
Postfach (SMTP) an ihn selbst. Mieterdaten laufen nie über unseren Server.

Rechenregeln wie im Dashboard (app.dashboard): Soll = Kaltmiete + NK- + HK-Vorauszahlung aus der
gueltigen Kondition, Ist = Zahlungen mit zugeordnet_monat ohne Kaution und NK-Abrechnung, Status
ueber den kumulierten Saldo (ein spaeter ausgeglichener Rueckstand zaehlt als bezahlt). Faellig
ist die Miete am 3. Werktag (§ 556b BGB), gezaehlt Mo bis Fr ohne bundesweite Feiertage.

Einstellungen je Installation in DATA_DIR/mietbericht.json (Modus 600, enthaelt das
SMTP-Passwort). Versand nur in der Desktop-App, solange sie laeuft; ein verpasster Termin
wird beim naechsten Start im selben Monat nachgeholt, aber nie doppelt.
"""
from __future__ import annotations

import json
import os
import smtplib
import ssl
import threading
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape
from pathlib import Path

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]
KURZ = ["Jan.", "Feb.", "März", "Apr.", "Mai", "Juni", "Juli", "Aug.", "Sept.", "Okt.", "Nov.", "Dez."]
WOCHENTAGE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
STANDARD = {
    "aktiv": False, "tage": [7, 21], "nur_bei_offenen": False,
    "smtp_host": "", "smtp_port": 587, "smtp_sicherheit": "starttls",
    "smtp_benutzer": "", "smtp_passwort": "", "absender": "", "empfaenger": "",
    "app_url": "", "gesendet": {},  # app_url = volle Adresse der Mietuebersicht
}
FENSTER_MONATE = 12  # wie weit der kumulierte Saldo zurueckreicht


# ── Faelligkeit ────────────────────────────────────────────────────────────────

def _ostersonntag(j: int) -> date:
    a, b, c = j % 19, j // 100, j % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    monat = (h + l - 7 * m + 114) // 31
    tag = ((h + l - 7 * m + 114) % 31) + 1
    return date(j, monat, tag)


def feiertage(j: int) -> set[date]:
    """Bundesweite gesetzliche Feiertage."""
    o = _ostersonntag(j)
    return {date(j, 1, 1), date(j, 5, 1), date(j, 10, 3), date(j, 12, 25), date(j, 12, 26),
            o - timedelta(days=2), o + timedelta(days=1), o + timedelta(days=39), o + timedelta(days=50)}


def dritter_werktag(j: int, m: int) -> date:
    ft = feiertage(j)
    d, n = date(j, m, 1), 0
    while True:
        if d.weekday() < 5 and d not in ft:
            n += 1
            if n == 3:
                return d
        d += timedelta(days=1)


# ── Bericht berechnen ──────────────────────────────────────────────────────────

def _ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _monate_bis(ende: date, anzahl: int) -> list[str]:
    j, m = ende.year, ende.month
    out = []
    for _ in range(anzahl):
        out.append(f"{j:04d}-{m:02d}")
        m -= 1
        if m == 0:
            j, m = j - 1, 12
    return list(reversed(out))


def berechnen(conn, heute: date | None = None, kondition_fuer_monat=None, mieter_aktiv_im_monat=None) -> dict:
    """Stand der Mieten im laufenden Monat. Die beiden Hilfsfunktionen kommen aus app.py,
    damit Bericht und Dashboard garantiert dieselben Regeln nutzen."""
    heute = heute or date.today()
    ym = _ym(heute)
    monate = _monate_bis(heute, FENSTER_MONATE + 1)
    faellig = dritter_werktag(heute.year, heute.month)
    heute_iso = heute.isoformat()

    mieter = [dict(r) for r in conn.execute("SELECT * FROM mieter WHERE aktiv = 1 ORDER BY liegenschaft, name")]
    konds: dict[int, list] = {}
    for k in conn.execute("SELECT * FROM kondition ORDER BY mieter_id, gueltig_ab"):
        konds.setdefault(k["mieter_id"], []).append(dict(k))
    zahl: dict[int, list] = {}
    for z in conn.execute("SELECT * FROM zahlung WHERE mieter_id IS NOT NULL"):
        z = dict(z)
        if z.get("ist_kaution") or z.get("ist_nk_abrechnung"):
            continue
        zahl.setdefault(z["mieter_id"], []).append(z)

    zeilen = []
    for m in mieter:
        if (m.get("mietbeginn") or "") > heute_iso or (m.get("mietende") and m["mietende"] < heute_iso):
            continue
        kum_soll = kum_ist = 0.0
        soll = ist = 0.0
        for mon in monate:
            kond = kondition_fuer_monat(konds.get(m["id"], []), mon)
            s = 0.0
            if kond and mieter_aktiv_im_monat(m, mon):
                s = (kond["kaltmiete"] or 0) + (kond["nk_vorauszahlung"] or 0) + (kond["hk_vorauszahlung"] or 0)
            i = sum(z["betrag"] for z in zahl.get(m["id"], []) if z["zugeordnet_monat"] == mon)
            kum_soll += s
            kum_ist += i
            if mon == ym:
                soll, ist = s, i
        if soll <= 0:
            continue  # keine Miete in diesem Monat (z. B. mietfrei, Pacht jaehrlich)
        offen_gesamt = round(kum_soll - kum_ist, 2)
        if offen_gesamt <= 0.01:
            status = "bezahlt"
        elif ist <= 0.01:
            status = "offen"
        else:
            status = "teilweise"
        zeilen.append({
            "liegenschaft": m.get("liegenschaft") or "Ohne Liegenschaft",
            "name": m["name"], "soll": round(soll, 2), "ist": round(ist, 2), "status": status,
            "offen_monat": round(max(0.0, soll - ist), 2),
            "rueckstand_vorher": round(max(0.0, offen_gesamt - max(0.0, soll - ist)), 2),
        })

    offene = [z for z in zeilen if z["status"] != "bezahlt"]
    return {
        "monat": f"{MONATE[heute.month - 1]} {heute.year}", "ym": ym,
        "stand": f"{WOCHENTAGE[heute.weekday()]}, {heute.day}. {KURZ[heute.month - 1]} {heute.year}",
        "faellig": faellig, "ueberfaellig": heute > faellig,
        "gesamt": len(zeilen), "bezahlt": len(zeilen) - len(offene), "offene": offene,
        "summe_offen": round(sum(z["offen_monat"] + z["rueckstand_vorher"] for z in offene), 2),
    }


# ── Darstellung ────────────────────────────────────────────────────────────────

def eur(x: float) -> str:
    return f"{x:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def betreff(b: dict) -> str:
    if not b["offene"]:
        return f"Alle Mieten im {b['monat']} sind bezahlt"
    return f"Deine Mieten im {b['monat']}: {b['bezahlt']} von {b['gesamt']} bezahlt"


def _zeile_text(z: dict, b: dict) -> str:
    t = f"{z['liegenschaft']} ({z['name']}), "
    if z["offen_monat"] <= 0.01:  # dieser Monat bezahlt, aber Rueckstand von frueher
        return t + f"{b['monat'].split()[0]} bezahlt, aber {eur(z['rueckstand_vorher'])} aus Vormonaten offen"
    if z["status"] == "teilweise":
        t += f"noch {eur(z['offen_monat'])} von {eur(z['soll'])}"
    else:
        t += eur(z["soll"])
    t += f" (fällig: {b['faellig'].strftime('%d.%m.%Y')})"
    if z["rueckstand_vorher"] > 0.01:
        t += f", dazu {eur(z['rueckstand_vorher'])} aus Vormonaten"
    return t


def text(b: dict, app_url: str = "") -> str:
    zeilen = [f"Deine Mieten im {b['monat']}", f"Stand: {b['stand']}", "",
              f"{b['bezahlt']} von {b['gesamt']} Mieten wurden bereits bezahlt.", ""]
    if b["offene"]:
        zeilen.append("Folgende Mieten sind für diesen Monat " + ("überfällig:" if b["ueberfaellig"] else "noch offen:"))
        zeilen += [f"- {_zeile_text(z, b)}" for z in b["offene"]]
        zeilen += ["", f"Offen insgesamt: {eur(b['summe_offen'])}"]
    else:
        zeilen.append("Alles bezahlt, es ist nichts offen.")
    if app_url:
        zeilen += ["", f"Zur Mietübersicht (öffnet die App, wenn sie läuft): {app_url}"]
    zeilen += ["", "Diesen Bericht verschickt deine Mieterverwaltung von deinem Rechner aus, über dein eigenes Postfach.",
               "Abschalten kannst du ihn in der App unter „Miet-Report“."]
    return "\n".join(zeilen)


def html(b: dict, app_url: str = "") -> str:
    blau, tinte, grau = "#2C5373", "#14202D", "#66758A"
    if b["offene"]:
        kopf = "Folgende Mieten sind für diesen Monat " + ("überfällig:" if b["ueberfaellig"] else "noch offen:")
        liste = "".join(f'<li style="margin:0 0 6px">{escape(_zeile_text(z, b))}</li>' for z in b["offene"])
        offen = (f'<p style="margin:0 0 18px;color:{tinte}">{escape(kopf)}</p>'
                 f'<ul style="margin:0 0 18px;padding-left:22px;color:{tinte}">{liste}</ul>'
                 f'<p style="margin:0 0 24px;color:{tinte}"><strong>Offen insgesamt: {escape(eur(b["summe_offen"]))}</strong></p>')
    else:
        offen = f'<p style="margin:0 0 24px;color:{tinte}">Alles bezahlt, es ist nichts offen. 👍</p>'
    knopf = ""
    if app_url:
        link = escape(app_url, quote=True)
        knopf = (f'<p style="margin:0 0 10px"><a href="{link}" style="display:inline-block;background:{blau};color:#fff;'
                 f'text-decoration:none;font-weight:700;padding:14px 26px;border-radius:8px">Zur Mietübersicht</a></p>'
                 f'<p style="margin:0 0 24px;color:{grau};font-size:13px">Der Knopf öffnet die App auf deinem Rechner, wenn sie läuft.</p>')
    return f"""<!DOCTYPE html><html lang="de"><body style="margin:0;background:#F2F5F8;font-family:-apple-system,'Segoe UI',Helvetica,Arial,sans-serif;font-size:15px;line-height:1.55">
<div style="max-width:620px;margin:0 auto;background:#fff;padding:28px 32px">
<p style="margin:0 0 18px;font-weight:800;font-size:18px;color:{tinte}">Mieterverwaltung<span style="color:#4A7396">.org</span></p>
<hr style="border:0;border-top:1px solid #DCE3EA;margin:0 0 22px">
<h1 style="margin:0 0 4px;font-size:22px;color:{tinte}">Deine Mieten im {escape(b['monat'])}</h1>
<p style="margin:0 0 20px;color:{grau};font-size:13px">Stand: {escape(b['stand'])}</p>
<p style="margin:0 0 18px;color:{tinte}"><strong>{b['bezahlt']} von {b['gesamt']}</strong> Mieten wurden bereits bezahlt.</p>
{offen}{knopf}
<hr style="border:0;border-top:1px solid #DCE3EA;margin:8px 0 16px">
<p style="margin:0;color:{grau};font-size:12.5px">Diesen Bericht verschickt deine Mieterverwaltung von deinem Rechner aus, über dein eigenes Postfach. Mieterdaten gehen dabei nicht über fremde Server. Abschalten kannst du ihn in der App unter „Miet-Report“.</p>
</div></body></html>"""


# ── Einstellungen und Versand ──────────────────────────────────────────────────

class Einstellungen:
    def __init__(self, ordner: Path):
        self.pfad = Path(ordner) / "mietbericht.json"
        self._sperre = threading.Lock()

    def lesen(self) -> dict:
        try:
            d = json.loads(self.pfad.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return {**STANDARD, **d}

    def schreiben(self, d: dict) -> None:
        with self._sperre:
            self.pfad.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.pfad.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            os.chmod(tmp, 0o600)  # enthaelt das SMTP-Passwort
            tmp.replace(self.pfad)

    def aendern(self, **werte) -> dict:
        d = self.lesen()
        d.update(werte)
        self.schreiben(d)
        return d


def faelliger_termin(e: dict, heute: date) -> str | None:
    """Der juengste Berichtstag im laufenden Monat, der erreicht und noch nicht verschickt ist.
    Verpasste fruehere Termine werden uebersprungen, wenn schon ein spaeterer erreicht ist."""
    if not e.get("aktiv"):
        return None
    tage = sorted({int(t) for t in e.get("tage") or [] if 1 <= int(t) <= 28})
    erreicht = [t for t in tage if t <= heute.day]
    if not erreicht:
        return None
    schluessel = f"{_ym(heute)}-{erreicht[-1]:02d}"
    return None if schluessel in (e.get("gesendet") or {}) else schluessel


def senden(e: dict, b: dict) -> None:
    """Verschickt den Bericht ueber das Postfach des Vermieters. Wirft bei Fehlern."""
    if not (e.get("smtp_host") and e.get("absender") and e.get("empfaenger")):
        raise ValueError("Postfach ist nicht vollständig eingerichtet")
    msg = EmailMessage()
    msg["Subject"] = betreff(b)
    msg["From"] = formataddr(("Mieterverwaltung", e["absender"]))
    msg["To"] = e["empfaenger"]
    msg["Message-ID"] = make_msgid(domain=e["absender"].split("@")[-1] or None)
    msg.set_content(text(b, e.get("app_url", "")))
    msg.add_alternative(html(b, e.get("app_url", "")), subtype="html")
    port = int(e.get("smtp_port") or 587)
    kontext = ssl.create_default_context()
    if e.get("smtp_sicherheit") == "ssl":
        server = smtplib.SMTP_SSL(e["smtp_host"], port, context=kontext, timeout=20)
    else:
        server = smtplib.SMTP(e["smtp_host"], port, timeout=20)
        server.starttls(context=kontext)
    with server:
        if e.get("smtp_benutzer"):
            server.login(e["smtp_benutzer"], e.get("smtp_passwort", ""))
        server.send_message(msg)


def pruefen_und_senden(einst: Einstellungen, bericht_fn, heute: date | None = None, sende_fn=senden) -> str | None:
    """Fuer den Hintergrund: verschickt hoechstens einen faelligen Bericht. Rueckgabe: Termin oder None."""
    heute = heute or date.today()
    e = einst.lesen()
    termin = faelliger_termin(e, heute)
    if not termin:
        return None
    b = bericht_fn(heute)
    gesendet = dict(e.get("gesendet") or {})
    if e.get("nur_bei_offenen") and not b["offene"]:
        gesendet[termin] = "übersprungen, alles bezahlt"
    else:
        sende_fn(e, b)
        gesendet[termin] = datetime.now().isoformat(timespec="seconds")
    # nur die letzten 24 Eintraege behalten
    einst.aendern(gesendet=dict(sorted(gesendet.items())[-24:]), letzter_fehler="")
    return termin
