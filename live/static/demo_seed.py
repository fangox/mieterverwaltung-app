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
        c.execute("""
            INSERT OR IGNORE INTO zahlung
            (buchungsdatum, betrag, name, zweck, mieter_id, zugeordnet_monat,
             manuell_zugeordnet, ist_kaution, ist_nk_abrechnung, hash)
            VALUES (?,?,?,?,?,?,1,?,?,?)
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

    # ── Zahlungen ────────────────────────────────────────────────────────────

    # Thomas Bergmann — pünktlich, NK-Nachzahlung 2024 bezahlt
    mid = mieter_ids["Thomas Bergmann"]
    zahlung(mid, "2021-02-26", 1200, "Kaution Bergmann", None, ist_kaution=1)
    for ym in monate("2021-03", "2026-04"):
        s = soll_fuer("Thomas Bergmann", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-27", s, f"Miete {m}/{y} Bergmann", ym)
    zahlung(mid, "2025-04-10", 778.76, "NK-Nachzahlung 2024 Bergmann", None, ist_nk=1)

    # Sandra Hoffmann — Jan 2026 Teilzahlung, Feb Nachzahlung
    mid = mieter_ids["Sandra Hoffmann"]
    zahlung(mid, "2022-06-27", 900, "Kaution Hoffmann", None, ist_kaution=1)
    for ym in monate("2022-07", "2025-12"):
        s = soll_fuer("Sandra Hoffmann", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-28", s, f"Miete {m}/{y} Hoffmann", ym)
    zahlung(mid, "2026-01-28", 500, "Miete Hoffmann Januar", "2026-01")
    s_jan = soll_fuer("Sandra Hoffmann", "2026-01")
    s_feb = soll_fuer("Sandra Hoffmann", "2026-02")
    zahlung(mid, "2026-02-03", s_jan - 500, "Nachzahlung Januar Hoffmann", "2026-01")
    zahlung(mid, "2026-02-28", s_feb, "Miete 02/2026 Hoffmann", "2026-02")
    for ym in monate("2026-03", "2026-04"):
        s = soll_fuer("Sandra Hoffmann", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-28", s, f"Miete {m}/{y} Hoffmann", ym)

    # Familie Yilmaz — kaution manuell, NK-Nachzahlung 2024 bezahlt
    mid = mieter_ids["Familie Yilmaz"]
    for ym in monate("2019-01", "2026-04"):
        s = soll_fuer("Familie Yilmaz", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-02", s, f"Miete {m}/{y} Yilmaz", ym)
    zahlung(mid, "2025-04-15", 791.17, "NK-Nachzahlung 2024 Yilmaz", None, ist_nk=1)

    # Peter Grabowski — März 2025 offen, April Doppelzahlung
    mid = mieter_ids["Peter Grabowski"]
    zahlung(mid, "2023-09-27", 900, "Kaution Grabowski", None, ist_kaution=1)
    for ym in monate("2023-10", "2025-02"):
        s = soll_fuer("Peter Grabowski", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-03", s, f"Miete {m}/{y} Grabowski", ym)
    s_maerz = soll_fuer("Peter Grabowski", "2025-03")
    s_april = soll_fuer("Peter Grabowski", "2025-04")
    zahlung(mid, "2025-04-02", s_maerz, "Nachzahlung März Grabowski", "2025-03")
    zahlung(mid, "2025-04-02", s_april, "Miete 04/2025 Grabowski", "2025-04")
    for ym in monate("2025-05", "2026-04"):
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
    for ym in monate("2021-06", "2026-04"):
        s = soll_fuer("Klaus Wendt", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-27", s, f"Miete {m}/{y} Wendt", ym)

    # Ingrid Paulsen — kaution nur halbe, regelmäßig
    mid = mieter_ids["Ingrid Paulsen"]
    zahlung(mid, "2022-01-28", 450, "Kaution Paulsen (1. Rate)", None, ist_kaution=1)
    for ym in monate("2022-02", "2026-04"):
        s = soll_fuer("Ingrid Paulsen", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-01", s, f"Miete {m}/{y} Paulsen", ym)

    # Markus Dreher — neu, pünktlich
    mid = mieter_ids["Markus Dreher"]
    zahlung(mid, "2024-03-28", 900, "Kaution Dreher", None, ist_kaution=1)
    for ym in monate("2024-04", "2026-04"):
        s = soll_fuer("Markus Dreher", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-02", s, f"Miete {m}/{y} Dreher", ym)

    # Julia Krause — kaution bezahlt, pünktlich
    mid = mieter_ids["Julia Krause"]
    zahlung(mid, "2022-12-29", 900, "Kaution Krause", None, ist_kaution=1)
    for ym in monate("2023-01", "2026-04"):
        s = soll_fuer("Julia Krause", ym)
        y, m = ym[:4], ym[5:]
        zahlung(mid, f"{y}-{m}-28", s, f"Miete {m}/{y} Krause", ym)

    # Unzugeordnete Zahlungen
    c.execute("""INSERT OR IGNORE INTO zahlung (buchungsdatum, betrag, name, zweck, hash)
                 VALUES ('2026-05-02', 835.00, 'H. Becker', 'Miete Mai', 'unzug-001')""")
    c.execute("""INSERT OR IGNORE INTO zahlung (buchungsdatum, betrag, name, zweck, hash)
                 VALUES ('2026-05-03', 200.00, 'Unbekannt', 'Überweisung', 'unzug-002')""")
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
             manuell_zugeordnet, ist_kaution, ist_nk_abrechnung, hash)
            VALUES (?,?,?,?,?,?,1,0,0,?)
        """, (datum, betrag, sp_name, zweck, mid, monat, h))

    # SP 1 – Rosenweg 12 (Bergmann): regelmäßig
    for ym in monate("2021-03", "2026-04"):
        y, m = ym[:4], ym[5:]
        sp_zahlung("SP 1 – Rosenweg 12", f"{y}-{m}-27", 35.0, f"Stellplatz {m}/{y} Bergmann", ym)

    # SP 2 – Rosenweg 12 (Hoffmann): regelmäßig
    for ym in monate("2022-07", "2026-04"):
        y, m = ym[:4], ym[5:]
        sp_zahlung("SP 2 – Rosenweg 12", f"{y}-{m}-28", 35.0, f"Stellplatz {m}/{y} Hoffmann", ym)

    # Garage – Rosenweg 12 (Yilmaz): regelmäßig
    for ym in monate("2019-01", "2026-04"):
        y, m = ym[:4], ym[5:]
        sp_zahlung("Garage – Rosenweg 12", f"{y}-{m}-02", 65.0, f"Garage {m}/{y} Yilmaz", ym)

    # Werner Schulz: regelmäßig, Feb 2026 offen (kein Eingang)
    for ym in monate("2024-06", "2026-01"):
        y, m = ym[:4], ym[5:]
        sp_zahlung("Werner Schulz", f"{y}-{m}-05", 35.0, f"Stellplatz {m}/{y} Schulz", ym)
    for ym in monate("2026-03", "2026-04"):
        y, m = ym[:4], ym[5:]
        sp_zahlung("Werner Schulz", f"{y}-{m}-05", 35.0, f"Stellplatz {m}/{y} Schulz", ym)

    # SP 1 – Birkenstr. 7 (Wendt): regelmäßig
    for ym in monate("2021-06", "2026-04"):
        y, m = ym[:4], ym[5:]
        sp_zahlung("SP 1 – Birkenstr. 7", f"{y}-{m}-27", 40.0, f"Stellplatz {m}/{y} Wendt", ym)

    # Garage – Birkenstr. 7a (Dreher): regelmäßig
    for ym in monate("2024-04", "2026-04"):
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
