"""
Demo-Seed für Mieterverwaltung.
Legt eine frische demo.db mit realistischen Fantasiedaten an.

Als Modul: from demo_seed import seed; seed(Path("data/myuser.db"))
Standalone: python3 demo_seed.py
"""
import sqlite3
import hashlib
from pathlib import Path


def seed(target_path: Path) -> None:
    """Erstellt eine neue Seed-DB am angegebenen Pfad."""
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if target_path.exists():
        target_path.unlink()

    import db as _db
    old_path = _db.DB_PATH
    _db.DB_PATH = target_path
    try:
        _db.init()
    finally:
        _db.DB_PATH = old_path

    def conn():
        c = sqlite3.connect(target_path)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        return c

    c = conn()

    # ── Liegenschaften ───────────────────────────────────────────────────────
    c.execute("INSERT INTO liegenschaft (name, adresse, notiz) VALUES (?,?,?)",
              ("Rosenweg 12", "Rosenweg 12, 45678 Musterstadt",
               "Baujahr 1972, Vollsanierung 2018, 6 Wohneinheiten"))
    c.execute("INSERT INTO liegenschaft (name, adresse, notiz) VALUES (?,?,?)",
              ("Birkenstr. 7 / 7a", "Birkenstraße 7 und 7a, 45678 Musterstadt",
               "Doppelhaus, je 3 Wohneinheiten"))
    c.commit()

    # ── Mieter ───────────────────────────────────────────────────────────────
    mieter_data = [
        # name, iban, objekt, liegenschaft, mietbeginn, mietende, aktiv, kaution_soll, kaution_ist_manuell, qm, aliasnamen
        ("Thomas Bergmann",    "DE12500105170648489890", "Rosenweg 12, EG links",   "Rosenweg 12",       "2021-03-01", None,         1, 1200, 0,    78.5, "T. Bergmann"),
        ("Sandra Hoffmann",    "DE75512108001245126199", "Rosenweg 12, EG rechts",  "Rosenweg 12",       "2022-07-01", None,         1,  900, 0,    62.0, "S. Hoffmann"),
        ("Familie Yilmaz",     "DE87200400600018352450", "Rosenweg 12, OG links",   "Rosenweg 12",       "2019-01-01", None,         1, 1500, 1500, 91.0, "Yilmaz"),
        ("Peter Grabowski",    "DE27200400600034567800", "Rosenweg 12, OG rechts",  "Rosenweg 12",       "2023-10-01", None,         1,  900, 0,    58.5, "P. Grabowski, Grabowski Peter"),
        ("Maria Steinberg",    "DE52500105176154119714", "Rosenweg 12, DG",         "Rosenweg 12",       "2020-05-01", "2025-11-30", 0,  600, 600,  44.0, "M. Steinberg"),
        ("Klaus Wendt",        "DE91100000000123456789", "Birkenstr. 7, EG",        "Birkenstr. 7 / 7a", "2021-06-01", None,         1, 1200, 1200, 82.0, "K. Wendt, Wendt"),
        ("Ingrid Paulsen",     "DE36200400600050201020", "Birkenstr. 7, OG",        "Birkenstr. 7 / 7a", "2022-02-01", None,         1,  900, 0,    67.5, "I. Paulsen, Paulsen"),
        ("Markus Dreher",      "DE21700519950012345678", "Birkenstr. 7a, EG",       "Birkenstr. 7 / 7a", "2024-04-01", None,         1,  900, 0,    55.0, "M. Dreher"),
        ("Julia Krause",       "DE02200400600023456789", "Birkenstr. 7a, OG",       "Birkenstr. 7 / 7a", "2023-01-01", None,         1,  900, 0,    61.0, "J. Krause, Krause Julia"),
    ]

    mieter_ids = {}
    for row in mieter_data:
        name, iban, objekt, lg, beginn, ende, aktiv, k_soll, k_man, qm, alias = row
        cur = c.execute("""
            INSERT INTO mieter (name, iban, objekt, liegenschaft, mietbeginn, mietende,
                                aktiv, kaution_soll, kaution_ist_manuell, qm, aliasnamen)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (name, iban, objekt, lg, beginn, ende, aktiv, k_soll, k_man, qm, alias))
        mieter_ids[name] = cur.lastrowid
    c.commit()

    # ── Konditionen ──────────────────────────────────────────────────────────
    konditionen = [
        ("Thomas Bergmann",  "2021-03-01", 820, 120, 110),
        ("Thomas Bergmann",  "2024-01-01", 870, 130, 110),
        ("Sandra Hoffmann",  "2022-07-01", 610, 100,  95),
        ("Sandra Hoffmann",  "2025-01-01", 640, 100,  95),
        ("Familie Yilmaz",   "2019-01-01", 950, 150, 130),
        ("Familie Yilmaz",   "2023-07-01",1020, 160, 130),
        ("Peter Grabowski",  "2023-10-01", 590,  90,  85),
        ("Maria Steinberg",  "2020-05-01", 430,  70,  65),
        ("Klaus Wendt",      "2021-06-01", 720, 110, 100),
        ("Klaus Wendt",      "2024-06-01", 760, 120, 100),
        ("Ingrid Paulsen",   "2022-02-01", 640, 100,  90),
        ("Markus Dreher",    "2024-04-01", 570,  90,  80),
        ("Julia Krause",     "2023-01-01", 600,  95,  85),
        ("Julia Krause",     "2025-07-01", 630,  95,  85),
    ]

    for name, ab, kalt, nk, hk in konditionen:
        c.execute("""
            INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung)
            VALUES (?,?,?,?,?)
        """, (mieter_ids[name], ab, kalt, nk, hk))
    c.commit()

    def soll_fuer(name, ym):
        konds = c.execute(
            "SELECT kaltmiete, nk_vorauszahlung, hk_vorauszahlung FROM kondition "
            "WHERE mieter_id=? AND gueltig_ab <= ? ORDER BY gueltig_ab DESC LIMIT 1",
            (mieter_ids[name], ym + "-01")
        ).fetchone()
        if not konds:
            return 0
        return konds[0] + konds[1] + konds[2]

    def zahlung(mid, datum, betrag, zweck, monat, ist_kaution=0, ist_nk=0):
        h = hashlib.md5(f"{datum}{betrag}{zweck}{mid}".encode()).hexdigest()
        mieter_name = c.execute("SELECT name FROM mieter WHERE id=?", (mid,)).fetchone()[0]
        # Geseedete (zugeordnete) Zahlungen gelten als bestaetigt — die Arbeitsliste
        # startet leer und fuellt sich erst beim Import des Beispiel-Kontoauszugs.
        c.execute("""
            INSERT OR IGNORE INTO zahlung
            (buchungsdatum, betrag, name, zweck, mieter_id, zugeordnet_monat,
             manuell_zugeordnet, ist_kaution, ist_nk_abrechnung, hash,
             bestaetigt, bestaetigt_am)
            VALUES (?,?,?,?,?,?,1,?,?,?,1,CURRENT_TIMESTAMP)
        """, (datum, betrag, mieter_name, zweck, mid, monat, ist_kaution, ist_nk, h))

    def monate(start_ym, end_ym):
        y, m = int(start_ym[:4]), int(start_ym[5:])
        ey, em = int(end_ym[:4]), int(end_ym[5:])
        result = []
        while (y, m) <= (ey, em):
            result.append(f"{y:04d}-{m:02d}")
            m += 1
            if m == 13:
                m, y = 1, y + 1
        return result

    # Datumsrelativ: bis zum letzten VOLLEN Monat ist alles bezahlt; der
    # aktuelle Monat bleibt offen und wird beim Import des Beispiel-Kontoauszugs
    # gefuellt. So sieht die Demo immer aktuell aus statt mit wachsendem Loch.
    from datetime import date as _date
    _t = _date.today()
    def _shift_ym(y, m, d):
        i = y * 12 + (m - 1) + d
        return i // 12, i % 12 + 1
    _ey, _em = _shift_ym(_t.year, _t.month, -1)
    ENDE = f"{_ey:04d}-{_em:02d}"
    _vy, _vm = _shift_ym(_t.year, _t.month, -2)
    VORMONAT = f"{_vy:04d}-{_vm:02d}"
    AKT = f"{_t.year:04d}-{_t.month:02d}"

    # ── Zahlungen ────────────────────────────────────────────────────────────

    # Thomas Bergmann — pünktlich, NK-Nachzahlung 2024 bezahlt
    mid = mieter_ids["Thomas Bergmann"]
    zahlung(mid, "2021-02-26", 1200, "Kaution Bergmann", None, ist_kaution=1)
    for ym in monate("2021-03", ENDE):
        s = soll_fuer("Thomas Bergmann", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-27", s, f"Miete {m}/{y} Bergmann", ym)
    zahlung(mid, "2025-04-10", 778.76, "NK-Nachzahlung 2024 Bergmann", None, ist_nk=1)

    # Sandra Hoffmann — pünktlich
    mid = mieter_ids["Sandra Hoffmann"]
    zahlung(mid, "2022-06-27", 900, "Kaution Hoffmann", None, ist_kaution=1)
    for ym in monate("2022-07", ENDE):
        s = soll_fuer("Sandra Hoffmann", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-28", s, f"Miete {m}/{y} Hoffmann", ym)

    # Familie Yilmaz — kaution manuell, NK-Nachzahlung 2024 bezahlt
    mid = mieter_ids["Familie Yilmaz"]
    for ym in monate("2019-01", ENDE):
        s = soll_fuer("Familie Yilmaz", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-02", s, f"Miete {m}/{y} Yilmaz", ym)
    zahlung(mid, "2025-04-15", 791.17, "NK-Nachzahlung 2024 Yilmaz", None, ist_nk=1)

    # Peter Grabowski — schuldet den letzten Monat (offener Rückstand als Beispiel)
    mid = mieter_ids["Peter Grabowski"]
    zahlung(mid, "2023-09-27", 900, "Kaution Grabowski", None, ist_kaution=1)
    for ym in monate("2023-10", VORMONAT):
        s = soll_fuer("Peter Grabowski", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-03", s, f"Miete {m}/{y} Grabowski", ym)

    # Maria Steinberg — ausgezogen Nov 2025, kaution manuell
    mid = mieter_ids["Maria Steinberg"]
    for ym in monate("2020-05", "2025-11"):
        s = soll_fuer("Maria Steinberg", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-01", s, f"Miete {m}/{y} Steinberg", ym)

    # Klaus Wendt — kaution manuell, pünktlich
    mid = mieter_ids["Klaus Wendt"]
    for ym in monate("2021-06", ENDE):
        s = soll_fuer("Klaus Wendt", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-27", s, f"Miete {m}/{y} Wendt", ym)

    # Ingrid Paulsen — kaution nur halbe, regelmäßig
    mid = mieter_ids["Ingrid Paulsen"]
    zahlung(mid, "2022-01-28", 450, "Kaution Paulsen (1. Rate)", None, ist_kaution=1)
    for ym in monate("2022-02", ENDE):
        s = soll_fuer("Ingrid Paulsen", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-01", s, f"Miete {m}/{y} Paulsen", ym)

    # Markus Dreher — neu, pünktlich
    mid = mieter_ids["Markus Dreher"]
    zahlung(mid, "2024-03-28", 900, "Kaution Dreher", None, ist_kaution=1)
    for ym in monate("2024-04", ENDE):
        s = soll_fuer("Markus Dreher", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-02", s, f"Miete {m}/{y} Dreher", ym)

    # Julia Krause — kaution bezahlt, pünktlich
    mid = mieter_ids["Julia Krause"]
    zahlung(mid, "2022-12-29", 900, "Kaution Krause", None, ist_kaution=1)
    for ym in monate("2023-01", ENDE):
        s = soll_fuer("Julia Krause", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-28", s, f"Miete {m}/{y} Krause", ym)

    # Unzugeordnete Zahlungen
    c.execute("INSERT OR IGNORE INTO zahlung (buchungsdatum, betrag, name, zweck, hash) VALUES (?,?,?,?,?)",
              (AKT + "-02", 835.00, "H. Becker", "Miete", "unzug-001"))
    c.execute("INSERT OR IGNORE INTO zahlung (buchungsdatum, betrag, name, zweck, hash) VALUES (?,?,?,?,?)",
              (AKT + "-03", 200.00, "Unbekannt", "Überweisung", "unzug-002"))
    c.commit()

    # ── Stellplätze & Garagen ────────────────────────────────────────────────
    # (name, iban, objekt, liegenschaft, mietbeginn, typ, parent_name_or_none, kaltmiete)
    sp_data = [
        ("SP 1 – Rosenweg 12",    None,                       "Stellplatz 1", "Rosenweg 12",        "2021-03-01", "stellplatz", "Thomas Bergmann",  35.0),
        ("SP 2 – Rosenweg 12",    None,                       "Stellplatz 2", "Rosenweg 12",        "2022-07-01", "stellplatz", "Sandra Hoffmann",   35.0),
        ("Garage – Rosenweg 12",  None,                       "Garage 1",     "Rosenweg 12",        "2019-01-01", "garage",     "Familie Yilmaz",    65.0),
        ("Werner Schulz",         "DE89370400440532013000",   "Stellplatz 3", "Rosenweg 12",        "2024-06-01", "stellplatz", None,                 35.0),
        ("SP 1 – Birkenstr. 7",   None,                       "Stellplatz 1", "Birkenstr. 7 / 7a", "2021-06-01", "stellplatz", "Klaus Wendt",        40.0),
        ("Garage – Birkenstr. 7a",None,                       "Garage 1",     "Birkenstr. 7 / 7a", "2024-04-01", "garage",     "Markus Dreher",      65.0),
    ]

    sp_ids = {}
    for sp_name, iban, objekt, lg, beginn, typ, parent_name, kalt in sp_data:
        parent_id = mieter_ids.get(parent_name) if parent_name else None
        cur = c.execute("""
            INSERT INTO mieter (name, iban, objekt, liegenschaft, mietbeginn, aktiv,
                                kaution_soll, kaution_ist_manuell, qm, aliasnamen,
                                typ, kuendigungsfrist_monate, nk_pflichtig, parent_mieter_id)
            VALUES (?,?,?,?,?,1, 0,0,0,'', ?,1,0,?)
        """, (sp_name, iban, objekt, lg, beginn, typ, parent_id))
        sp_ids[sp_name] = cur.lastrowid
        c.execute("""
            INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung)
            VALUES (?,?,?,0,0)
        """, (cur.lastrowid, beginn, kalt))
    c.commit()

    def sp_zahlung(sp_name, datum, betrag, zweck, monat):
        mid = sp_ids[sp_name]
        h = hashlib.md5(f"sp{datum}{betrag}{zweck}{mid}".encode()).hexdigest()
        c.execute("""
            INSERT OR IGNORE INTO zahlung
            (buchungsdatum, betrag, name, zweck, mieter_id, zugeordnet_monat,
             manuell_zugeordnet, ist_kaution, ist_nk_abrechnung, hash,
             bestaetigt, bestaetigt_am)
            VALUES (?,?,?,?,?,?,1,0,0,?,1,CURRENT_TIMESTAMP)
        """, (datum, betrag, sp_name, zweck, mid, monat, h))

    # SP 1 – Rosenweg 12 (Bergmann): regelmäßig
    for ym in monate("2021-03", ENDE):
        y, m = ym[:4], ym[5:]
        sp_zahlung("SP 1 – Rosenweg 12", f"{y}-{m}-27", 35.0, f"Stellplatz {m}/{y} Bergmann", ym)

    # SP 2 – Rosenweg 12 (Hoffmann): regelmäßig
    for ym in monate("2022-07", ENDE):
        y, m = ym[:4], ym[5:]
        sp_zahlung("SP 2 – Rosenweg 12", f"{y}-{m}-28", 35.0, f"Stellplatz {m}/{y} Hoffmann", ym)

    # Garage – Rosenweg 12 (Yilmaz): regelmäßig
    for ym in monate("2019-01", ENDE):
        y, m = ym[:4], ym[5:]
        sp_zahlung("Garage – Rosenweg 12", f"{y}-{m}-02", 65.0, f"Garage {m}/{y} Yilmaz", ym)

    # Werner Schulz: regelmäßig
    for ym in monate("2024-06", ENDE):
        y, m = ym[:4], ym[5:]
        sp_zahlung("Werner Schulz", f"{y}-{m}-05", 35.0, f"Stellplatz {m}/{y} Schulz", ym)

    # SP 1 – Birkenstr. 7 (Wendt): regelmäßig
    for ym in monate("2021-06", ENDE):
        y, m = ym[:4], ym[5:]
        sp_zahlung("SP 1 – Birkenstr. 7", f"{y}-{m}-27", 40.0, f"Stellplatz {m}/{y} Wendt", ym)

    # Garage – Birkenstr. 7a (Dreher): regelmäßig
    for ym in monate("2024-04", ENDE):
        y, m = ym[:4], ym[5:]
        sp_zahlung("Garage – Birkenstr. 7a", f"{y}-{m}-02", 65.0, f"Garage {m}/{y} Dreher", ym)

    c.commit()

    # ── NK-Abrechnung Rosenweg 2024 ──────────────────────────────────────────
    cur = c.execute("""
        INSERT INTO nk_jahr (jahr, liegenschaft, gesamt_kosten, notiz)
        VALUES (2024, 'Rosenweg 12', 8640.00, 'Abrechnung 2024, alle Positionen final')
    """)
    nk_id = cur.lastrowid

    positionen = [
        ("Abwasser",                        1240.00, 1240.00, 0),
        ("RWW Wasser",                       980.00,  980.00, 0),
        ("MEG Müllkosten",                   760.00,  760.00, 0),
        ("MEG Gelbe Tonne",                  180.00,  180.00, 0),
        ("Wohngebäudeversich.",             1420.00, 1420.00, 0),
        ("Gebäude Haftpflicht Versich.",     380.00,  380.00, 0),
        ("Wartungskosten für Rauchmelder",   210.00,  210.00, 0),
        ("Flurreinigung",                    840.00,  840.00, 0),
        ("Flurlicht",                        190.00,  190.00, 0),
        ("Grundsteuer",                     1440.00, 1440.00, 0),
        ("Heizung allg.",                   1000.00, 1000.00, 0),
    ]
    for i, (bez, ges, b56, b56a) in enumerate(positionen):
        c.execute("""INSERT INTO nk_kostenpos (nk_jahr_id, bezeichnung, betrag_gesamt, betrag_56, betrag_56a, sort_order)
                     VALUES (?,?,?,?,?,?)""", (nk_id, bez, ges, b56, b56a, i))

    # Bergmann 78.5 + Hoffmann 62.0 + Yilmaz 91.0 + Grabowski 58.5 = 290.0
    gesamt_qm = 290.0
    c.execute("UPDATE nk_jahr SET gesamt_qm=? WHERE id=?", (gesamt_qm, nk_id))

    # saldo: negativ = Nachzahlung (Mieter zahlt), positiv = Guthaben (Mieter bekommt)
    # Bergmann + Yilmaz haben Nachzahlung bezahlt; Hoffmann + Grabowski offen
    nk_mieter = [
        ("Thomas Bergmann",  78.5, 1, "2025-04-10"),   # bezahlt
        ("Sandra Hoffmann",  62.0, 0, None),            # offen
        ("Familie Yilmaz",   91.0, 1, "2025-04-15"),   # bezahlt
        ("Peter Grabowski",  58.5, 0, None),            # offen
    ]
    for name, qm, bezahlt, bezahlt_am in nk_mieter:
        mid = mieter_ids[name]
        anteil = round(qm / gesamt_qm * 8640.0, 2)
        kond = c.execute(
            "SELECT nk_vorauszahlung FROM kondition WHERE mieter_id=? AND gueltig_ab<='2024-12-01' "
            "ORDER BY gueltig_ab DESC LIMIT 1", (mid,)
        ).fetchone()
        nk_vz = round((kond[0] if kond else 100) * 12, 2)
        saldo = round(nk_vz - anteil, 2)
        c.execute("""
            INSERT INTO nk_abrechnung (nk_jahr_id, mieter_id, qm, nk_anteil, nk_vz, hk_vz, techem, saldo, bezahlt, bezahlt_am)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (nk_id, mid, qm, anteil, nk_vz, 0, 0, saldo, bezahlt, bezahlt_am))

    # § 35a EStG: Lohnanteil bei arbeitsintensiven Positionen (Beispieldaten)
    for bez, lohn in [("Flurreinigung", 720.0), ("Wartungskosten für Rauchmelder", 150.0)]:
        c.execute("UPDATE nk_kostenpos SET lohnanteil=? WHERE nk_jahr_id=? AND bezeichnung=?",
                  (lohn, nk_id, bez))
    # Aufschlag fuer die empfohlene neue Vorauszahlung
    c.execute("UPDATE nk_jahr SET vz_aufschlag=5 WHERE id=?", (nk_id,))

    # ── Mandanten (Eigentümer) — zeigt Mandanten-Trennung + getrennte Anlage V ──
    m1 = c.execute("""INSERT INTO mandant (name, adresse, steuernummer, kontoinhaber, iban, bic, bank)
                      VALUES (?,?,?,?,?,?,?)""",
                   ("Thomas Vermieter", "Lindenweg 3, 45478 Musterstadt", "13/815/08154",
                    "Thomas Vermieter", "DE21 3702 0500 0009 4211 00", "MUSTDEFFXXX", "Musterbank")).lastrowid
    m2 = c.execute("""INSERT INTO mandant (name, adresse, steuernummer, kontoinhaber, iban, bic, bank)
                      VALUES (?,?,?,?,?,?,?)""",
                   ("Maria Bauer", "Am Hang 12, 45479 Musterstadt", "13/816/09155",
                    "Maria Bauer", "DE33 3705 0198 0000 1234 56", "COLSDE33XXX", "Sparkasse Muster")).lastrowid
    c.execute("UPDATE liegenschaft SET mandant_id=? WHERE name='Birkenstr. 7 / 7a'", (m1,))
    c.execute("UPDATE liegenschaft SET mandant_id=? WHERE name='Rosenweg 12'", (m2,))

    # ── AfA-Objekte (für V+V / Anlage V) ────────────────────────────────────
    c.execute("""INSERT INTO vv_afa (liegenschaft, bezeichnung, anschaffungskosten, gebaeude_anteil, afa_satz, afa_beginn)
                 VALUES ('Birkenstr. 7 / 7a', 'Gebäude', 285000, 80, 2, '2015-06-01')""")
    c.execute("""INSERT INTO vv_afa (liegenschaft, bezeichnung, anschaffungskosten, gebaeude_anteil, afa_satz, afa_beginn)
                 VALUES ('Rosenweg 12', 'Gebäude', 320000, 82, 2, '2012-03-01')""")

    # ── Heizkostenabrechnung Rosenweg 2024 (eigenes Dokument) ───────────────
    hk = c.execute("""INSERT INTO hk_jahr (bezeichnung, liegenschaft, zeitraum_von, zeitraum_bis, notiz)
                      VALUES ('Heizkosten 2024', 'Rosenweg 12', '2024-01-01', '2024-12-31',
                              'Ergebnis lt. Techem-Abrechnung')""").lastrowid
    for name, kosten, vz in [("Thomas Bergmann", 880.0, 960.0), ("Sandra Hoffmann", 690.0, 600.0),
                             ("Familie Yilmaz", 1020.0, 960.0), ("Peter Grabowski", 640.0, 720.0)]:
        mid = mieter_ids.get(name)
        if mid:
            c.execute("""INSERT INTO hk_posten (hk_jahr_id, mieter_id, kosten, vorauszahlung, saldo)
                         VALUES (?,?,?,?,?)""", (hk, mid, kosten, vz, round(vz - kosten, 2)))

    # ── Verpachteter Acker (eigene Liegenschaft + Pächter) ───────────────────
    # Zeigt "Vermietung UND Verpachtung": eigener Anlage-V-Block, Pacht als
    # Einnahme, Grundsteuer als Werbungskosten, keine AfA (Grund und Boden).
    c.execute("INSERT INTO liegenschaft (name, adresse, notiz) VALUES (?,?,?)",
              ("Acker Feldweg (Verpachtung)",
               "Gemarkung Musterstadt, Flur 3, Flurstück 47",
               "2,4 ha Ackerland, verpachtet an Agrarbetrieb"))
    cur = c.execute("""
        INSERT INTO mieter (name, iban, objekt, liegenschaft, mietbeginn, aktiv,
                            kaution_soll, kaution_ist_manuell, qm, aliasnamen,
                            typ, kuendigungsfrist_monate, nk_pflichtig)
        VALUES (?,?,?,?,?,1, 0,0,0,'', 'wohnung',12,0)
    """, ("Agrarbetrieb Brandt GbR", "DE68210500001234567890",
          "Ackerfläche 2,4 ha", "Acker Feldweg (Verpachtung)", "2020-01-01"))
    paechter_id = cur.lastrowid
    mieter_ids["Agrarbetrieb Brandt GbR"] = paechter_id
    # Pacht 100 €/Monat (≈ 1.200 €/Jahr für 2,4 ha) — als Kaltmiete modelliert
    c.execute("""INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung)
                 VALUES (?, '2020-01-01', 100, 0, 0)""", (paechter_id,))
    for ym in monate("2020-01", ENDE):
        y, m = ym[:4], ym[5:]
        zahlung(paechter_id, f"{y}-{m}-15", 100.0, f"Pacht {m}/{y} Acker Feldweg", ym)
    c.commit()

    # ── Ausgaben aus einem Kontoauszug (für V+V / Anlage V 2024) ─────────────
    # Die meisten sind schon einer Liegenschaft + Kategorie zugeordnet; einige
    # bleiben BEWUSST offen, damit man die (Auto-)Zuordnung im Demo erlebt.
    def ausgabe(datum, betrag, name, zweck, kategorie=None, lg=None, verteilung=1, batch="demo-2024", umlage=""):
        h = hashlib.md5(f"aus{datum}{betrag}{zweck}{name}".encode()).hexdigest()
        c.execute("""
            INSERT OR IGNORE INTO ausgabe
              (buchungsdatum, betrag, waehrung, name, zweck, kategorie, liegenschaft,
               verteilung_jahre, umlage, import_batch, hash)
            VALUES (?,?, 'EUR', ?,?,?,?,?,?,?,?)
        """, (datum, betrag, name, zweck, kategorie, lg, verteilung, umlage, batch, h))

    R = "Rosenweg 12"; B = "Birkenstr. 7 / 7a"; A = "Acker Feldweg (Verpachtung)"
    ausgaben_2024 = [
        # datum, betrag, name, zweck, kategorie, liegenschaft, verteilung
        ("2024-02-15",  360.00, "Stadtkasse Musterstadt", "Grundsteuer Q1 Rosenweg 12",       "wk_grundsteuer",  R, 1),
        ("2024-05-15",  360.00, "Stadtkasse Musterstadt", "Grundsteuer Q2 Rosenweg 12",       "wk_grundsteuer",  R, 1),
        ("2024-08-15",  360.00, "Stadtkasse Musterstadt", "Grundsteuer Q3 Rosenweg 12",       "wk_grundsteuer",  R, 1),
        ("2024-11-15",  360.00, "Stadtkasse Musterstadt", "Grundsteuer Q4 Rosenweg 12",       "wk_grundsteuer",  R, 1),
        ("2024-01-10", 1420.00, "Allianz Versicherung",   "Wohngebäudeversicherung 2024",     "wk_versicherung", R, 1),
        ("2024-03-22",  980.00, "RWW Rheinisch-Westf.",   "Wasser/Abwasser Rosenweg 12",      "wk_betriebskosten", R, 1),
        ("2024-06-30",  840.00, "Hausmeister Service Kux","Treppenhausreinigung Rosenweg",    "wk_hausmeister",  R, 1),
        ("2024-09-05", 2380.00, "Dachdecker Menzel GmbH", "Dachreparatur Rosenweg 12",        "wk_erhaltung",    R, 1),
        ("2024-04-18",  620.00, "Elektro Sander",         "Reparatur Klingelanlage",          "wk_erhaltung",    R, 1),
        ("2024-01-05",  185.00, "Musterverwaltung Software","Verwaltungssoftware Jahreslizenz","wk_verwaltung",  R, 1),

        ("2024-02-15",  310.00, "Stadtkasse Musterstadt", "Grundsteuer H1 Birkenstr.",        "wk_grundsteuer",  B, 1),
        ("2024-08-15",  310.00, "Stadtkasse Musterstadt", "Grundsteuer H2 Birkenstr.",        "wk_grundsteuer",  B, 1),
        ("2024-01-12", 1180.00, "Allianz Versicherung",   "Wohngebäudeversicherung Birkenstr","wk_versicherung", B, 1),
        ("2024-04-02",  760.00, "Stadtwerke Musterstadt", "Wasser/Abwasser Birkenstr.",       "wk_betriebskosten", B, 1),
        ("2024-07-19", 6800.00, "Fenster Wagner GmbH",    "Fenstererneuerung Birkenstr. 7a",  "wk_erhaltung_verteilt", B, 4),
        ("2024-10-08",  540.00, "Garten Lorenz",          "Gartenpflege / Winterdienst",      "wk_hausmeister",  B, 1),
        ("2024-03-31", 3120.00, "Kreissparkasse Muster",  "Darlehenszinsen Birkenstr. 2024",  "wk_zinsen",       B, 1),

        ("2024-02-15",   96.00, "Stadtkasse Musterstadt", "Grundsteuer A Acker Feldweg",      "wk_grundsteuer",  A, 1),
        ("2024-05-20",  140.00, "Lohnunternehmen Feld",   "Feldrandpflege Acker",             "wk_sonstige",     A, 1),

        # BEWUSST offen (kategorie/liegenschaft = None) → Demo der Zuordnung
        ("2024-06-11",  290.00, "Schornsteinfeger Bruns", "Kehrgebühr 2024",                  None, None, 1),
        ("2024-09-27",  145.00, "Steuerberater Klein",    "Beratung Anlage V",                None, None, 1),
        ("2024-11-03",   78.50, "Amazon Business",        "Rauchmelder Ersatz",               None, None, 1),
    ]
    for row in ausgaben_2024:
        ausgabe(*row)
    # Vorjahr: dafuer oeffnet sich die Anlage V. Eine Buchung weicht von der Vorgabe ab.
    _vj = _t.year - 1
    if _vj != 2024:
        for tag, betrag, name, zweck, kat, lg, uml in (
            ("02-15", 1440.00, "Stadtkasse Musterstadt", "Grundsteuer Rosenweg 12", "wk_grundsteuer", R, ""),
            ("01-10", 1465.00, "Allianz Versicherung", "Wohngebäudeversicherung Rosenweg", "wk_versicherung", R, ""),
            ("01-10", 212.00, "Allianz Versicherung", "Vermieter-Rechtsschutz Rosenweg", "wk_versicherung", R, "nein"),
            ("03-22", 1010.00, "RWW Rheinisch-Westf.", "Wasser/Abwasser Rosenweg 12", "wk_betriebskosten", R, ""),
            ("06-30", 860.00, "Hausmeister Service Kux", "Treppenhausreinigung Rosenweg", "wk_hausmeister", R, ""),
            ("01-05", 185.00, "Musterverwaltung Software", "Verwaltungssoftware Jahreslizenz", "wk_verwaltung", R, ""),
            ("02-15", 620.00, "Stadtkasse Musterstadt", "Grundsteuer Birkenstr.", "wk_grundsteuer", B, ""),
            ("01-12", 1205.00, "Allianz Versicherung", "Wohngebäudeversicherung Birkenstr", "wk_versicherung", B, ""),
            ("04-02", 790.00, "Stadtwerke Musterstadt", "Wasser/Abwasser Birkenstr.", "wk_betriebskosten", B, ""),
            ("12-31", 96.00, "Kreissparkasse Muster", "Kontoführung Mietkonto", "wk_verwaltung", B, ""),
        ):
            ausgabe(f"{_vj}-{tag}", betrag, name, zweck, kat, lg, 1, "demo-vorjahr", uml)
    c.commit()

    # ── Darlehen (fiktiv) ────────────────────────────────────────────────────
    # Immobilienwerte, damit der Hauswert↔Darlehen-Abgleich etwas zu zeigen hat.
    for lg_name, wert in (("Rosenweg 12", 480000.0), ("Birkenstr. 7 / 7a", 365000.0)):
        c.execute("UPDATE liegenschaft SET immobilienwert=? WHERE name=?", (wert, lg_name))

    def _de(n):  # 1234.5 -> "1.234,50" (Outbank-Format im Verwendungszweck)
        return f"{n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    def darlehen_abbuchung(datum, betrag, name, zweck, konto):
        h = hashlib.md5(f"darl{datum}{betrag}{zweck}{konto}".encode()).hexdigest()
        c.execute("""
            INSERT OR IGNORE INTO ausgabe
              (buchungsdatum, betrag, waehrung, name, zweck, konto, kategorie,
               import_batch, hash)
            VALUES (?,?, 'EUR', ?,?,?, 'n_tilgung', 'demo-darlehen', ?)
        """, (datum, betrag, name, zweck, konto, h))

    # (Nummer, Nehmer, Konto, Liegenschaft, Rest heute, Zins%, Tilgung/Mt, Zinsen/Mt)
    darlehen_demo = [
        ("5008817340", "Max Mustermann", "DE12500105170000008812", "Rosenweg 12",
         128450.00, "2,150", 560.00, 230.14),
        ("6102229948", "Max Mustermann Erika Mustermann", "DE44500105170000010077",
         "Birkenstr. 7 / 7a", 96200.00, "1,890", 480.00, 151.52),
    ]
    _ty, _tm = _t.year, _t.month
    for nr, nehmer, konto, lg_name, rest_heute, zins_str, tilg, zins_eur in darlehen_demo:
        rate = round(tilg + zins_eur, 2)
        # 12 Monatsraten rueckwaerts ab dem letzten vollen Monat; der juengste
        # Saldo = aktuelle Restschuld (die App liest die juengste Rate).
        for i in range(12):
            my, mm = _shift_ym(_ty, _tm, -1 - i)
            saldo = rest_heute + i * tilg
            zweck = (f"Rechnung Darl.-Leistung {nr} Für 01.{mm:02d}.{my} - 30.{mm:02d}.{my} "
                     f"Saldo: {_de(saldo)}- Zinssatz {zins_str}% "
                     f"Tilgung {_de(tilg)} Zinsen {_de(zins_eur)}")
            darlehen_abbuchung(f"{my:04d}-{mm:02d}-28", rate, nehmer, zweck, konto)

        # Die Rate selbst zaehlt nicht in der Anlage V, nur ihr Zinsanteil
        jahre = [_shift_ym(_ty, _tm, -1 - i)[0] for i in range(12)]
        for j in sorted(set(jahre)):
            c.execute("""
                INSERT INTO vv_buchung (datum, liegenschaft, kategorie, bezeichnung, betrag, notiz)
                VALUES (?,?,'wk_zinsen',?,?,'Zinsanteil der Raten')
            """, (f"{j}-12-31" if j < _ty else f"{_ey:04d}-{_em:02d}-28", lg_name, f"Darlehenszinsen {nr}", round(jahre.count(j) * zins_eur, 2)))

    # Stammdaten vorab: einem Objekt zugeordnet + Zinsbindung, damit das
    # Dashboard fertig aussieht. Rosenweg laeuft bald aus (Warnung), Birkenstr.
    # noch lange. liegenschaft_id setzt der Trigger aus dem Namen.
    def _lg_id(name):
        r = c.execute("SELECT id FROM liegenschaft WHERE name=?", (name,)).fetchone()
        return r["id"] if r else None

    from datetime import timedelta as _td
    _bald = (_t + _td(days=300)).replace(day=1)   # ~10 Monate → Warnung (<18 Mt.)
    _spaet = (_t + _td(days=1900)).replace(day=1)  # ~5 Jahre → noch lange
    for nr, lg_name, bank, bind in (
        ("5008817340", "Rosenweg 12", "Kreissparkasse Muster", _bald.isoformat()),
        ("6102229948", "Birkenstr. 7 / 7a", "Volksbank Muster", _spaet.isoformat()),
    ):
        c.execute("""
            INSERT OR IGNORE INTO darlehen
              (darlehen_nr, bank, liegenschaft, liegenschaft_id, zinsbindung_bis, aktiv)
            VALUES (?,?,?,?,?,1)
        """, (nr, bank, lg_name, _lg_id(lg_name), bind))
    c.commit()

    # ── Merkregeln: Textmuster → Kategorie (+ ggf. Liegenschaft) ─────────────
    # Machen die Auto-Zuordnung beim nächsten Import sichtbar.
    regeln = [
        ("Grundsteuer",   "wk_grundsteuer",   ""),
        ("Allianz",       "wk_versicherung",  ""),
        ("RWW",           "wk_betriebskosten", R),
        ("Stadtwerke",    "wk_betriebskosten", B),
        ("Hausmeister",   "wk_hausmeister",   R),
        ("Kreissparkasse","wk_zinsen",        B),
        ("Schornsteinfeger","wk_betriebskosten", ""),
    ]
    for muster, kat, lg in regeln:
        c.execute("INSERT OR IGNORE INTO vv_regel (muster, kategorie, liegenschaft) VALUES (?,?,?)",
                  (muster, kat, lg))

    # ── Wohneinheiten (Einheiten-Akte, Leerstand) ────────────────────────────
    # Bezeichnung = bisheriges Objektfeld, damit Listen und Ausdrucke gleich
    # aussehen. Das DG im Rosenweg steht seit dem Auszug leer (Leerstand-Demo).
    einheiten = [
        # bezeichnung, liegenschaft, etage, qm, zimmer, ausstattung, mieter
        ("Rosenweg 12, EG links",  "Rosenweg 12", "EG", 78.5, 3,   "Terrasse, Kellerraum", "Thomas Bergmann"),
        ("Rosenweg 12, EG rechts", "Rosenweg 12", "EG", 62.0, 2,   "Kellerraum", "Sandra Hoffmann"),
        ("Rosenweg 12, OG links",  "Rosenweg 12", "1",  91.0, 4,   "Balkon, Einbauküche", "Familie Yilmaz"),
        ("Rosenweg 12, OG rechts", "Rosenweg 12", "1",  58.5, 2,   "Balkon", "Peter Grabowski"),
        ("Rosenweg 12, DG",        "Rosenweg 12", "2",  44.0, 1.5, "Dachschräge", "Maria Steinberg"),
        ("Birkenstr. 7, EG",       "Birkenstr. 7 / 7a", "EG", 82.0, 3, "Gartenanteil", "Klaus Wendt"),
        ("Birkenstr. 7, OG",       "Birkenstr. 7 / 7a", "1",  67.5, 3, "Balkon", "Ingrid Paulsen"),
        ("Birkenstr. 7a, EG",      "Birkenstr. 7 / 7a", "EG", 55.0, 2, "Gartenanteil", "Markus Dreher"),
        ("Birkenstr. 7a, OG",      "Birkenstr. 7 / 7a", "1",  61.0, 2.5, "Balkon", "Julia Krause"),
    ]
    we_ids = {}
    for bez, lg, etage, qm, zimmer, ausst, mname in einheiten:
        we_id = c.execute("""
            INSERT INTO wohneinheit (liegenschaft, bezeichnung, etage, qm, zimmer,
                                     einheit_typ, ausstattung)
            VALUES (?,?,?,?,?,'wohnung',?)
        """, (lg, bez, etage, qm, zimmer, ausst)).lastrowid
        we_ids[bez] = we_id
        if mname in mieter_ids:
            c.execute("UPDATE mieter SET wohneinheit_id=? WHERE id=?", (we_id, mieter_ids[mname]))
    c.commit()

    # ── Vorgaenge (fiktiv, Fristen relativ zu heute) ─────────────────────────
    from datetime import date as _date, timedelta as _tdv
    _h = _date.today()
    def _tag(n):
        return (_h + _tdv(days=n)).isoformat()
    _lg_r = c.execute("SELECT id FROM liegenschaft WHERE name='Rosenweg 12'").fetchone()["id"]
    _lg_b = c.execute("SELECT id FROM liegenschaft WHERE name='Birkenstr. 7 / 7a'").fetchone()["id"]
    for titel, beschr, kat, dringend, faellig, status, lg_id, we_bez, mname in (
        ("Nachmieter für das DG suchen", "Anzeige schalten, Besichtigungen vereinbaren.",
         "Mieterwechsel", 1, _tag(14), "laeuft", None, "Rosenweg 12, DG", None),
        ("Gastherme warten lassen", "Jährliche Wartung, Termin mit der Mieterin abstimmen.",
         "Wartung", 0, _tag(30), "offen", None, "Rosenweg 12, OG links", "Familie Yilmaz"),
        ("Rauchmelder prüfen", "Sichtprüfung in allen Wohnungen.",
         "Wartung", 0, _tag(-5), "offen", _lg_b, None, None),
        ("Tropfender Wasserhahn Küche", None, "Reparatur", 0, None, "offen",
         None, "Birkenstr. 7a, OG", "Julia Krause"),
        ("Dachrinne reinigen", "Erledigt durch Hausmeisterdienst.", "Wartung", 0, _tag(-40),
         "erledigt", _lg_r, None, None),
    ):
        c.execute("""
            INSERT INTO vorgang (titel, beschreibung, kategorie, dringend, faellig_am, status,
                                 erledigt_am, liegenschaft_id, wohneinheit_id, mieter_id)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (titel, beschr, kat, dringend, faellig, status,
              _tag(-38) if status == "erledigt" else None, lg_id,
              we_ids.get(we_bez), mieter_ids.get(mname)))
    c.commit()

    # ── Zaehler mit Ablesungen (fiktive Nummern) ─────────────────────────────
    # Jahresablesung zum 31.12. ab 2023, damit auch die NK-Abrechnung 2024
    # den Verbrauch aus den Zaehlern uebernehmen kann ("Eigener Wert").
    _vj = _h.year - 1
    for nummer, typ, einheit, bez, we_bez, lg_id, haupt, start, je_jahr in (
        ("1ESY0000004711", "strom", "kWh", "Stromzähler Wohnung", "Rosenweg 12, EG links", None, 0, 15890.0, 2360.0),
        ("WZ-000815", "wasser_kalt", "m³", "Kaltwasser Bad", "Rosenweg 12, EG links", None, 0, 272.9, 39.5),
        ("WZ-000816", "wasser_kalt", "m³", "Kaltwasser Bad", "Rosenweg 12, OG links", None, 0, 429.5, 71.5),
        ("WZ-000817", "wasser_kalt", "m³", "Kaltwasser Bad", "Rosenweg 12, EG rechts", None, 0, 188.0, 31.2),
        ("GZ-4471100", "gas", "m³", "Gas Heizzentrale", None, _lg_r, 1, 70260.0, 6225.0),
    ):
        z_id = c.execute("""
            INSERT INTO zaehler (nummer, typ, bezeichnung, einheit, ist_hauptzaehler,
                                 versorger, liegenschaft_id, wohneinheit_id)
            VALUES (?,?,?,?,?,?,?,?)
        """, (nummer, typ, bez, einheit, haupt, "Stadtwerke Musterstadt", lg_id,
              we_ids.get(we_bez))).lastrowid
        for i, jahr in enumerate(range(2023, _vj + 1)):
            # leichte Schwankung je Jahr, damit die Verbraeuche nicht identisch sind
            stand = round(start + sum(je_jahr * (1 + 0.04 * ((k % 3) - 1)) for k in range(i)), 1)
            c.execute("INSERT INTO ablesung (zaehler_id, datum, stand, quelle) VALUES (?,?,?,?)",
                      (z_id, f"{jahr}-12-31", stand, "manuell"))
    c.commit()

    # ── Mieter-Stammdaten: Vertragsart, Anrede, Zaehlernummer ────────────────
    for mname, art, anrede, strom in (
        ("Thomas Bergmann", "unbefristet", "herr", "1ESY0000004711"),
        ("Sandra Hoffmann", "unbefristet", "frau", None),
        ("Familie Yilmaz", "unbefristet", "familie", None),
        ("Julia Krause", "staffel", "frau", None),
        ("Markus Dreher", "index", "herr", None),
    ):
        c.execute("UPDATE mieter SET vertragsart=?, anrede=?, stromzaehler_nr=? WHERE id=?",
                  (art, anrede, strom, mieter_ids[mname]))
    # Naechste Staffelstufe von Julia Krause: in gut drei Monaten (Dashboard
    # "Kommende Mietaenderungen").
    _m = _h.month + 3
    _stufe = _date(_h.year + (_m - 1) // 12, (_m - 1) % 12 + 1, 1).isoformat()
    c.execute("""INSERT INTO kondition (mieter_id, gueltig_ab, kaltmiete, nk_vorauszahlung, hk_vorauszahlung)
                 VALUES (?,?,?,?,?)""", (mieter_ids["Julia Krause"], _stufe, 660, 95, 85))
    c.commit()

    # ── Import-Beleg (damit die Upload-Seite den letzten Import zeigt) ───────
    n_aus = c.execute("SELECT COUNT(*) FROM ausgabe WHERE import_batch='demo-2024'").fetchone()[0]
    c.execute("""INSERT INTO import_log (batch, dateiname, backup_pfad, n_neu, n_dup, n_match, n_ausgaben)
                 VALUES ('demo-2024', 'Kontoauszug_2024.csv', '', 0, 0, 0, ?)""", (n_aus,))

    c.commit()
    c.close()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
    else:
        target = Path(__file__).parent / "data" / "demo.db"
    seed(target)
    print(f"Demo-DB fertig: {target}")
    print("Starten mit: python3 app.py")
