import sqlite3
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(__file__).parent / "data" / "demo.db"

# Bei jeder Schema-Aenderung hochzaehlen. init() laeuft nur durch, wenn die
# Datenbank noch auf einem aelteren Stand steht — so kann init() bei jedem
# Request guenstig gegen die jeweilige Nutzer-DB aufgerufen werden.
SCHEMA_VERSION = 22

SCHEMA = """
CREATE TABLE IF NOT EXISTS mieter (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    iban TEXT,
    objekt TEXT,
    liegenschaft TEXT,
    mietbeginn DATE,
    mietende DATE,
    aliasnamen TEXT,
    notiz TEXT,
    aktiv INTEGER DEFAULT 1,
    kaution_soll REAL DEFAULT 0,
    kaution_ist_manuell REAL DEFAULT 0,
    qm REAL DEFAULT 0,
    typ TEXT DEFAULT 'wohnung',
    kuendigungsfrist_monate INTEGER DEFAULT 3,
    nk_pflichtig INTEGER DEFAULT 1,
    extern_adresse TEXT,
    telefon TEXT,
    email TEXT,
    parent_mieter_id INTEGER REFERENCES mieter(id) ON DELETE SET NULL,
    wohneinheit_id INTEGER REFERENCES wohneinheit(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS wohneinheit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    liegenschaft TEXT NOT NULL,
    bezeichnung TEXT NOT NULL,
    qm REAL DEFAULT 0,
    etage TEXT,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_wohneinheit_liegenschaft ON wohneinheit(liegenschaft);

CREATE TABLE IF NOT EXISTS mandant (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    adresse TEXT,
    steuernummer TEXT,
    kontoinhaber TEXT,
    iban TEXT,
    bic TEXT,
    bank TEXT,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS liegenschaft (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    adresse TEXT,
    notiz TEXT,
    erhoehung_prozent REAL DEFAULT 0,
    mandant_id INTEGER REFERENCES mandant(id) ON DELETE SET NULL,
    wert_faktor REAL DEFAULT 0,
    immobilienwert REAL DEFAULT 0,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS kondition (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
    gueltig_ab DATE NOT NULL,
    kaltmiete REAL NOT NULL DEFAULT 0,
    nk_vorauszahlung REAL NOT NULL DEFAULT 0,
    hk_vorauszahlung REAL NOT NULL DEFAULT 0,
    notiz TEXT
);
CREATE INDEX IF NOT EXISTS idx_kondition_mieter ON kondition(mieter_id, gueltig_ab);

CREATE TABLE IF NOT EXISTS nk_jahr (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    jahr INTEGER NOT NULL,
    liegenschaft TEXT NOT NULL DEFAULT '',
    gesamt_qm REAL DEFAULT 0,
    gesamt_kosten REAL DEFAULT 0,
    zeitraum_von DATE,
    zeitraum_bis DATE,
    vz_aufschlag REAL DEFAULT 0,
    faellig_am DATE,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(jahr, liegenschaft)
);

CREATE TABLE IF NOT EXISTS nk_kostenpos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
    bezeichnung TEXT NOT NULL,
    betrag_gesamt REAL DEFAULT 0,
    betrag_56 REAL DEFAULT 0,
    betrag_56a REAL DEFAULT 0,
    sort_order INTEGER DEFAULT 0,
    referenz TEXT,
    lohnanteil REAL DEFAULT 0,
    schluessel TEXT DEFAULT 'qm'
);

-- Verteilerwerte je Mieter und Abrechnung (Personenzahl, eigener Schluessel
-- wie Zaehlerstand oder MEA). Flaeche und Wohneinheit kommen aus dem Mieter.
CREATE TABLE IF NOT EXISTS nk_verteiler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
    mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
    personen REAL,
    wert REAL,
    UNIQUE(nk_jahr_id, mieter_id)
);

CREATE TABLE IF NOT EXISTS nk_abrechnung (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
    mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
    qm REAL DEFAULT 0,
    nk_anteil REAL DEFAULT 0,
    nk_vz REAL DEFAULT 0,
    hk_vz REAL DEFAULT 0,
    techem REAL DEFAULT 0,
    saldo REAL DEFAULT 0,
    bezahlt INTEGER DEFAULT 0,
    bezahlt_am DATE,
    notiz TEXT,
    vz_neu REAL,
    vz_manuell INTEGER DEFAULT 0,
    anteil_detail TEXT,
    UNIQUE(nk_jahr_id, mieter_id)
);

-- Rueckgaengig-Stapel fuer die NK-Abrechnung (letzte Zustaende als JSON-Snapshot)
CREATE TABLE IF NOT EXISTS nk_undo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    snapshot TEXT NOT NULL
);

-- ---------- Heizkostenabrechnung (eigenes Dokument, eigener Zeitraum) ----------
CREATE TABLE IF NOT EXISTS hk_jahr (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bezeichnung TEXT,
    liegenschaft TEXT NOT NULL DEFAULT '',
    liegenschaft_id INTEGER REFERENCES liegenschaft(id),
    zeitraum_von DATE,
    zeitraum_bis DATE,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS hk_posten (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hk_jahr_id INTEGER NOT NULL REFERENCES hk_jahr(id) ON DELETE CASCADE,
    mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
    kosten REAL DEFAULT 0,
    vorauszahlung REAL DEFAULT 0,
    saldo REAL DEFAULT 0,
    bezahlt INTEGER DEFAULT 0,
    bezahlt_am DATE,
    notiz TEXT,
    UNIQUE(hk_jahr_id, mieter_id)
);
CREATE INDEX IF NOT EXISTS idx_hk_posten_jahr ON hk_posten(hk_jahr_id);

CREATE TABLE IF NOT EXISTS zahlung (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buchungsdatum DATE,
    valuta DATE,
    betrag REAL NOT NULL,
    waehrung TEXT,
    name TEXT,
    iban TEXT,
    bic TEXT,
    zweck TEXT,
    konto TEXT,
    hash TEXT UNIQUE,
    mieter_id INTEGER REFERENCES mieter(id) ON DELETE SET NULL,
    zugeordnet_monat TEXT,
    manuell_zugeordnet INTEGER DEFAULT 0,
    ist_kaution INTEGER DEFAULT 0,
    ist_nk_abrechnung INTEGER DEFAULT 0,
    bestaetigt INTEGER DEFAULT 0,
    bestaetigt_am DATETIME,
    importiert_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    import_batch TEXT
);
CREATE INDEX IF NOT EXISTS idx_zahlung_mieter ON zahlung(mieter_id, zugeordnet_monat);
CREATE INDEX IF NOT EXISTS idx_zahlung_iban ON zahlung(iban);

CREATE TABLE IF NOT EXISTS ausgabe (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buchungsdatum DATE,
    betrag REAL NOT NULL,
    waehrung TEXT,
    name TEXT,
    iban TEXT,
    zweck TEXT,
    konto TEXT,
    kundenreferenz TEXT,
    mandatsreferenz TEXT,
    hash TEXT UNIQUE,
    import_batch TEXT,
    kategorie TEXT,
    liegenschaft TEXT,
    verteilung_jahre INTEGER DEFAULT 1,
    vv_notiz TEXT,
    importiert_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_ausgabe_batch ON ausgabe(import_batch);

-- Buchungen, die beim Einlesen uebersprungen werden: nur der Fingerabdruck, keine Inhalte.
-- grund 'privat' = beim Abschliessen geloescht (laesst sich wieder zulassen),
-- 'aufgeteilt' = Original einer aufgeteilten Zahlung (kaeme sonst doppelt zurueck)
CREATE TABLE IF NOT EXISTS import_gesperrt (
    hash TEXT PRIMARY KEY,
    grund TEXT NOT NULL DEFAULT 'privat',
    import_batch TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
-- idx_ausgabe_kategorie wird in init() angelegt, nachdem die Spalte sicher existiert

-- ---------- V+V / Anlage V ----------

-- Abschreibungsobjekte je Liegenschaft (Gebaeude, nachtraegliche Herstellungskosten, ...)
CREATE TABLE IF NOT EXISTS vv_afa (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    liegenschaft TEXT NOT NULL DEFAULT '',
    bezeichnung TEXT NOT NULL,
    anschaffungskosten REAL DEFAULT 0,
    gebaeude_anteil REAL DEFAULT 100,
    afa_satz REAL DEFAULT 2,
    afa_beginn DATE,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_vv_afa_lg ON vv_afa(liegenschaft);

-- Manuelle Positionen, die nicht aus dem Kontoauszug kommen
-- (Barzahlungen, Rechnungen von anderen Konten, Korrekturen)
CREATE TABLE IF NOT EXISTS vv_buchung (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    datum DATE NOT NULL,
    liegenschaft TEXT NOT NULL DEFAULT '',
    kategorie TEXT NOT NULL,
    bezeichnung TEXT,
    betrag REAL NOT NULL DEFAULT 0,
    verteilung_jahre INTEGER DEFAULT 1,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_vv_buchung_datum ON vv_buchung(datum);

-- Hausgeld einer Eigentumswohnung: Monatsbetraege laut Wirtschaftsplan. Abbuchungen der
-- Kategorie wk_hausgeld werden in diesem Verhaeltnis geteilt, die Ruecklage zaehlt nicht.
CREATE TABLE IF NOT EXISTS vv_hausgeld (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    liegenschaft TEXT NOT NULL,
    gueltig_ab DATE NOT NULL,
    umgelegt REAL NOT NULL DEFAULT 0,
    nicht_umgelegt REAL NOT NULL DEFAULT 0,
    ruecklage REAL NOT NULL DEFAULT 0,
    notiz TEXT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(liegenschaft, gueltig_ab)
);

-- Merkregeln: Textmuster aus dem Kontoauszug -> Kategorie/Liegenschaft
CREATE TABLE IF NOT EXISTS vv_regel (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    muster TEXT NOT NULL UNIQUE,
    kategorie TEXT NOT NULL,
    liegenschaft TEXT DEFAULT '',
    treffer INTEGER DEFAULT 0,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- ---------- Darlehen ----------

-- Stammdaten eines Immobiliendarlehens. Die FINANZKENNZAHLEN (Restschuld,
-- Zinssatz, Rate, Tilgung, Zinsen, letzte Zahlung) werden NICHT hier gespeichert,
-- sondern live aus den Darlehens-Abbuchungen (ausgabe) gerechnet — analog zu den
-- Zaehlerstaenden. Gespeichert wird nur, was nicht aus den Buchungen ableitbar
-- ist: Zuordnung zur Liegenschaft, Zinsbindungsende, Ursprungsbetrag, Bank, Notiz.
-- darlehen_nr ist die Nummer aus dem Verwendungszweck (Darl.-Leistung <nr>).
CREATE TABLE IF NOT EXISTS darlehen (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    darlehen_nr TEXT NOT NULL UNIQUE,
    bank TEXT,
    liegenschaft TEXT,
    liegenschaft_id INTEGER REFERENCES liegenschaft(id),
    ursprungsbetrag REAL,
    zinsbindung_bis DATE,
    sollzins REAL,
    rate_soll REAL,
    notiz TEXT,
    aktiv INTEGER DEFAULT 1,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_darlehen_lgid ON darlehen(liegenschaft_id);

-- ---------- Belege / GoBD ----------

-- Ein eingescannter oder hochgeladener Beleg. Die Datei selbst liegt unter
-- belege/<jahr>/, hier stehen nur Fingerabdruck und Metadaten. Belege werden
-- nie geloescht, sondern storniert — die Belegnummer bleibt vergeben, damit
-- die Nummernfolge luecklos bleibt.
CREATE TABLE IF NOT EXISTS beleg (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    beleg_nr TEXT NOT NULL UNIQUE,
    jahr INTEGER NOT NULL,
    datei TEXT NOT NULL,
    dateiname_original TEXT,
    sha256 TEXT NOT NULL UNIQUE,
    groesse INTEGER DEFAULT 0,
    quelle TEXT DEFAULT 'upload',
    status TEXT DEFAULT 'offen',
    belegtyp TEXT DEFAULT '1',
    beleg_datum DATE,
    betrag REAL,
    lieferant TEXT,
    rechnungsnummer TEXT,
    ust_satz REAL,
    iban TEXT,
    kategorie TEXT,
    liegenschaft TEXT DEFAULT '',
    notiz TEXT,
    ocr_text TEXT,
    ocr_verfahren TEXT,
    erfasst_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    storniert_am DATETIME,
    storno_grund TEXT
);
CREATE INDEX IF NOT EXISTS idx_beleg_jahr ON beleg(jahr);
CREATE INDEX IF NOT EXISTS idx_beleg_status ON beleg(status);
CREATE INDEX IF NOT EXISTS idx_beleg_datum ON beleg(beleg_datum);

-- Verknuepfung Beleg <-> Buchung. Bewusst n:m: eine Sammelrechnung kann auf
-- mehrere Abbuchungen passen (Ratenzahlung), und eine Abbuchung kann mehrere
-- Belege haben (Sammellastschrift).
CREATE TABLE IF NOT EXISTS beleg_link (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    beleg_id INTEGER NOT NULL REFERENCES beleg(id) ON DELETE CASCADE,
    ziel_typ TEXT NOT NULL,
    ziel_id INTEGER NOT NULL,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (beleg_id, ziel_typ, ziel_id)
);
CREATE INDEX IF NOT EXISTS idx_beleg_link_ziel ON beleg_link(ziel_typ, ziel_id);

-- Aenderungsprotokoll (GoBD-Nachvollziehbarkeit). Wird nur angehaengt.
CREATE TABLE IF NOT EXISTS beleg_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    beleg_id INTEGER REFERENCES beleg(id) ON DELETE CASCADE,
    zeit DATETIME DEFAULT CURRENT_TIMESTAMP,
    aktion TEXT NOT NULL,
    feld TEXT,
    alt TEXT,
    neu TEXT
);
CREATE INDEX IF NOT EXISTS idx_beleg_journal_beleg ON beleg_journal(beleg_id);

-- ---------- DATEV ----------

-- Kontenzuordnung je V+V-Kategorie. Welcher Kontenrahmen gilt, entscheidet
-- die Kanzlei — deshalb frei einstellbar statt fest verdrahtet.
CREATE TABLE IF NOT EXISTS datev_konto (
    kategorie TEXT PRIMARY KEY,
    konto TEXT,
    notiz TEXT
);

CREATE TABLE IF NOT EXISTS datev_einstellung (
    schluessel TEXT PRIMARY KEY,
    wert TEXT
);

-- Protokoll der erzeugten Exportdateien: wer hat wann welchen Stapel an die
-- Kanzlei gegeben. Wichtig, um Doppelbuchungen auszuschliessen.
CREATE TABLE IF NOT EXISTS datev_export (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    art TEXT NOT NULL,
    jahr INTEGER,
    mandant_id INTEGER REFERENCES mandant(id) ON DELETE SET NULL,
    von DATE,
    bis DATE,
    n_zeilen INTEGER DEFAULT 0,
    dateiname TEXT,
    sha256 TEXT
);

CREATE TABLE IF NOT EXISTS import_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch TEXT UNIQUE NOT NULL,
    dateiname TEXT,
    backup_pfad TEXT,
    n_neu INTEGER DEFAULT 0,
    n_dup INTEGER DEFAULT 0,
    n_match INTEGER DEFAULT 0,
    n_ausgaben INTEGER DEFAULT 0,
    importiert_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Vorgaenge: kleine Aufgaben rund um Objekt, Einheit oder Mieter
-- (Reparatur, Wartung, Mieterwechsel). Bewusst schlank: kein Zuweisen an
-- Personen, keine Unteraufgaben — das ist Verwaltersoftware-Ballast fuer
-- einen privaten Bestand.
CREATE TABLE IF NOT EXISTS vorgang (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titel TEXT NOT NULL,
    beschreibung TEXT,
    status TEXT NOT NULL DEFAULT 'offen',        -- offen | laeuft | erledigt
    kategorie TEXT,                              -- Reparatur, Verwaltung, ...
    dringend INTEGER DEFAULT 0,
    faellig_am DATE,
    erledigt_am DATE,
    liegenschaft_id INTEGER REFERENCES liegenschaft(id) ON DELETE SET NULL,
    wohneinheit_id INTEGER REFERENCES wohneinheit(id) ON DELETE SET NULL,
    mieter_id INTEGER REFERENCES mieter(id) ON DELETE SET NULL,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Dokumentenablage: Mietvertrag, Uebergabeprotokoll, Kuendigung, Police.
-- Getrennt von `beleg`, das ausgabenseitig ist (OCR, DATEV, Journal) und
-- einer Revisionslogik folgt, die hier nur im Weg waere.
CREATE TABLE IF NOT EXISTS dokument (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    titel TEXT NOT NULL,
    datei TEXT NOT NULL,
    dateiname_original TEXT,
    sha256 TEXT,
    groesse INTEGER DEFAULT 0,
    kategorie TEXT,                              -- Mietvertrag, Protokoll, ...
    dokument_datum DATE,
    notiz TEXT,
    liegenschaft_id INTEGER REFERENCES liegenschaft(id) ON DELETE SET NULL,
    wohneinheit_id INTEGER REFERENCES wohneinheit(id) ON DELETE SET NULL,
    mieter_id INTEGER REFERENCES mieter(id) ON DELETE SET NULL,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Zaehler je Einheit oder Objekt. Der Verbrauch ergibt sich aus den Ablesungen,
-- er wird nicht gespeichert — sonst laufen Stand und Verbrauch auseinander,
-- sobald jemand eine Ablesung korrigiert.
CREATE TABLE IF NOT EXISTS zaehler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nummer TEXT NOT NULL,
    typ TEXT NOT NULL DEFAULT 'strom',           -- strom | gas | wasser_kalt | wasser_warm | waerme
    bezeichnung TEXT,
    einheit TEXT DEFAULT 'kWh',                  -- kWh | m³ | MWh
    ist_hauptzaehler INTEGER DEFAULT 0,
    versorger TEXT,
    vertragsnummer TEXT,
    aktiv INTEGER DEFAULT 1,
    notiz TEXT,
    liegenschaft_id INTEGER REFERENCES liegenschaft(id) ON DELETE SET NULL,
    wohneinheit_id INTEGER REFERENCES wohneinheit(id) ON DELETE SET NULL,
    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ablesung (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zaehler_id INTEGER NOT NULL REFERENCES zaehler(id) ON DELETE CASCADE,
    datum DATE NOT NULL,
    stand REAL NOT NULL,
    quelle TEXT DEFAULT 'manuell',               -- manuell | abrechnung | schaetzung
    notiz TEXT,
    erfasst_am DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(zaehler_id, datum)
);
"""

NK_STANDARD_POSITIONEN = [
    "Abwasser",
    "MEG Gelbe Tonne",
    "RWW Wasser",
    "MEG Müllkosten",
    "Wohngebäudeversich.",
    "Gebäude Haftpflicht Versich.",
    "Wartungskosten für Rauchmelder",
    "Flurreinigung",
    "Flurlicht",
    "Grundsteuer",
    "Heizung allg.",
]


def nachname_schluessel(name):
    return str(name or "").casefold()


@contextmanager
def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    # fuer "ORDER BY nachname(name)"; den Schluessel setzt app.py
    c.create_function("nachname", 1, nachname_schluessel)
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init(force: bool = False):
    """Legt fehlende Tabellen an und migriert bestehende Datenbanken.
    Idempotent; ueberspringt die Arbeit, wenn die DB schon aktuell ist."""
    with conn() as c:
        if not force and c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
            return
        c.executescript(SCHEMA)
        # Migrationen für bestehende DBs
        m_cols = {row["name"] for row in c.execute("PRAGMA table_info(mieter)")}
        if "kaution_soll" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN kaution_soll REAL DEFAULT 0")
        if "kaution_ist_manuell" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN kaution_ist_manuell REAL DEFAULT 0")
        if "qm" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN qm REAL DEFAULT 0")
        # Migration v2026.05.15: Stellplätze / Garagen unterscheiden
        if "typ" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN typ TEXT DEFAULT 'wohnung'")
            c.execute("UPDATE mieter SET typ='wohnung' WHERE typ IS NULL OR typ=''")
        if "kuendigungsfrist_monate" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN kuendigungsfrist_monate INTEGER DEFAULT 3")
        if "nk_pflichtig" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN nk_pflichtig INTEGER DEFAULT 1")
        if "extern_adresse" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN extern_adresse TEXT")
        if "telefon" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN telefon TEXT")
        if "email" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN email TEXT")
        if "parent_mieter_id" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN parent_mieter_id INTEGER REFERENCES mieter(id) ON DELETE SET NULL")
        if "wohneinheit_id" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN wohneinheit_id INTEGER REFERENCES wohneinheit(id) ON DELETE SET NULL")
        # Index erst nach evtl. ALTER TABLE anlegen (für Bestand UND Frischinstall)
        c.execute("CREATE INDEX IF NOT EXISTS idx_mieter_parent ON mieter(parent_mieter_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_mieter_wohneinheit ON mieter(wohneinheit_id)")
        k_cols = {row["name"] for row in c.execute("PRAGMA table_info(kondition)")}
        if "hk_vorauszahlung" not in k_cols:
            c.execute("ALTER TABLE kondition ADD COLUMN hk_vorauszahlung REAL NOT NULL DEFAULT 0")
            c.execute("""
                UPDATE kondition
                SET hk_vorauszahlung = ROUND(nk_vorauszahlung / 2, 2),
                    nk_vorauszahlung = nk_vorauszahlung - ROUND(nk_vorauszahlung / 2, 2)
            """)
        z_cols = {row["name"] for row in c.execute("PRAGMA table_info(zahlung)")}
        if "ist_kaution" not in z_cols:
            c.execute("ALTER TABLE zahlung ADD COLUMN ist_kaution INTEGER DEFAULT 0")
        if "ist_nk_abrechnung" not in z_cols:
            c.execute("ALTER TABLE zahlung ADD COLUMN ist_nk_abrechnung INTEGER DEFAULT 0")
        if "import_batch" not in z_cols:
            c.execute("ALTER TABLE zahlung ADD COLUMN import_batch TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS idx_zahlung_batch ON zahlung(import_batch)")
        if "bestaetigt" not in z_cols:
            c.execute("ALTER TABLE zahlung ADD COLUMN bestaetigt INTEGER DEFAULT 0")
            c.execute("ALTER TABLE zahlung ADD COLUMN bestaetigt_am DATETIME")
            # Bestandsdaten: bereits zugeordnete Zahlungen gelten als erledigt, damit
            # die neue Arbeitsliste nicht mit der kompletten Historie startet.
            c.execute("UPDATE zahlung SET bestaetigt=1, bestaetigt_am=CURRENT_TIMESTAMP "
                      "WHERE mieter_id IS NOT NULL")
            c.execute("CREATE INDEX IF NOT EXISTS idx_zahlung_bestaetigt ON zahlung(bestaetigt)")
        if "liegenschaft" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN liegenschaft TEXT")
        lg_cols = {row["name"] for row in c.execute("PRAGMA table_info(liegenschaft)")}
        if "erhoehung_prozent" not in lg_cols:
            c.execute("ALTER TABLE liegenschaft ADD COLUMN erhoehung_prozent REAL DEFAULT 0")
        if "wert_faktor" not in lg_cols:
            c.execute("ALTER TABLE liegenschaft ADD COLUMN wert_faktor REAL DEFAULT 0")
        if "immobilienwert" not in lg_cols:
            c.execute("ALTER TABLE liegenschaft ADD COLUMN immobilienwert REAL DEFAULT 0")
        # Liegenschaft-Tabelle: bestehende Werte aus mieter übernehmen
        existing_lg = {r[0] for r in c.execute("SELECT name FROM liegenschaft")}
        for row in c.execute("SELECT DISTINCT liegenschaft FROM mieter WHERE liegenschaft IS NOT NULL AND liegenschaft != ''"):
            if row[0] not in existing_lg:
                c.execute("INSERT INTO liegenschaft (name) VALUES (?)", (row[0],))
        nkj_cols = {row["name"] for row in c.execute("PRAGMA table_info(nk_jahr)")}
        if "liegenschaft" not in nkj_cols:
            # UNIQUE(jahr) → UNIQUE(jahr, liegenschaft): Tabelle neu anlegen ohne RENAME
            # (RENAME würde FK-Referenzen in Kindtabellen auf den alten Namen umschreiben)
            c.execute("PRAGMA foreign_keys = OFF")
            rows = c.execute("SELECT id, jahr, gesamt_qm, gesamt_kosten, notiz, erstellt_am FROM nk_jahr").fetchall()
            c.executescript("""
                DROP TABLE IF EXISTS nk_abrechnung;
                DROP TABLE IF EXISTS nk_kostenpos;
                DROP TABLE IF EXISTS nk_jahr;
                CREATE TABLE nk_jahr (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    jahr INTEGER NOT NULL,
                    liegenschaft TEXT NOT NULL DEFAULT '',
                    gesamt_qm REAL DEFAULT 0,
                    gesamt_kosten REAL DEFAULT 0,
                    notiz TEXT,
                    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(jahr, liegenschaft)
                );
                CREATE TABLE nk_kostenpos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
                    bezeichnung TEXT NOT NULL,
                    betrag_gesamt REAL DEFAULT 0,
                    betrag_56 REAL DEFAULT 0,
                    betrag_56a REAL DEFAULT 0,
                    sort_order INTEGER DEFAULT 0
                );
                CREATE TABLE nk_abrechnung (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
                    mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
                    qm REAL DEFAULT 0,
                    nk_anteil REAL DEFAULT 0,
                    nk_vz REAL DEFAULT 0,
                    hk_vz REAL DEFAULT 0,
                    techem REAL DEFAULT 0,
                    saldo REAL DEFAULT 0,
                    bezahlt INTEGER DEFAULT 0,
                    bezahlt_am DATE,
                    notiz TEXT,
                    UNIQUE(nk_jahr_id, mieter_id)
                );
            """)
            for row in rows:
                c.execute("INSERT INTO nk_jahr (id, jahr, liegenschaft, gesamt_qm, gesamt_kosten, notiz, erstellt_am) VALUES (?,?,'',?,?,?,?)", row)
            c.execute("PRAGMA foreign_keys = ON")
        # NK-Abrechnung: alte Schema-Version erkennen und ggf. neu anlegen
        nka_cols = {row["name"] for row in c.execute("PRAGMA table_info(nk_abrechnung)")}
        if "jahresabrechnung_id" in nka_cols or "nk_jahr_id" not in nka_cols:
            # Alte Tabellen entfernen (Daten waren Testdaten, kein Produktivstand)
            c.executescript("""
                DROP TABLE IF EXISTS nk_abrechnung;
                DROP TABLE IF EXISTS nk_kostenart;
                DROP TABLE IF EXISTS nk_jahresabrechnung;
                CREATE TABLE IF NOT EXISTS nk_jahr (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    jahr INTEGER NOT NULL UNIQUE,
                    gesamt_qm REAL DEFAULT 0,
                    gesamt_kosten REAL DEFAULT 0,
                    notiz TEXT,
                    erstellt_am DATETIME DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS nk_kostenpos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
                    bezeichnung TEXT NOT NULL,
                    betrag_gesamt REAL DEFAULT 0,
                    betrag_56 REAL DEFAULT 0,
                    betrag_56a REAL DEFAULT 0,
                    sort_order INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS nk_abrechnung (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
                    mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
                    qm REAL DEFAULT 0,
                    nk_anteil REAL DEFAULT 0,
                    nk_vz REAL DEFAULT 0,
                    hk_vz REAL DEFAULT 0,
                    techem REAL DEFAULT 0,
                    saldo REAL DEFAULT 0,
                    bezahlt INTEGER DEFAULT 0,
                    bezahlt_am DATE,
                    notiz TEXT,
                    UNIQUE(nk_jahr_id, mieter_id)
                );
            """)
        # Referenz-Check erst hier, nachdem evtl. Rebuild-Migrationen oben
        # nk_kostenpos schon neu angelegt haben.
        kp_cols = {row["name"] for row in c.execute("PRAGMA table_info(nk_kostenpos)")}
        if "referenz" not in kp_cols:
            c.execute("ALTER TABLE nk_kostenpos ADD COLUMN referenz TEXT")
        if "lohnanteil" not in kp_cols:
            c.execute("ALTER TABLE nk_kostenpos ADD COLUMN lohnanteil REAL DEFAULT 0")
        # v15: Umlageschluessel je Position (qm | personen | einheit | wert)
        if "schluessel" not in kp_cols:
            c.execute("ALTER TABLE nk_kostenpos ADD COLUMN schluessel TEXT DEFAULT 'qm'")
        c.execute("""CREATE TABLE IF NOT EXISTS nk_verteiler (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nk_jahr_id INTEGER NOT NULL REFERENCES nk_jahr(id) ON DELETE CASCADE,
            mieter_id INTEGER NOT NULL REFERENCES mieter(id) ON DELETE CASCADE,
            personen REAL,
            wert REAL,
            UNIQUE(nk_jahr_id, mieter_id))""")
        # Migration v2026.07.24: freier Abrechnungszeitraum fuer NK
        njc = {row["name"] for row in c.execute("PRAGMA table_info(nk_jahr)")}
        if "zeitraum_von" not in njc:
            c.execute("ALTER TABLE nk_jahr ADD COLUMN zeitraum_von DATE")
        if "zeitraum_bis" not in njc:
            c.execute("ALTER TABLE nk_jahr ADD COLUMN zeitraum_bis DATE")
        if "vz_aufschlag" not in njc:
            c.execute("ALTER TABLE nk_jahr ADD COLUMN vz_aufschlag REAL DEFAULT 0")
        if "faellig_am" not in njc:
            # Zahlungsziel der Abrechnung (Nachzahlung faellig / Guthaben auszuzahlen)
            c.execute("ALTER TABLE nk_jahr ADD COLUMN faellig_am DATE")
        # Migration v2026.07.24: Bankverbindung am Mandanten
        mac = {row["name"] for row in c.execute("PRAGMA table_info(mandant)")}
        # Migration v2026.07.24: DATEV-Nummern je Mandant. Jeder Eigentuemer ist
        # steuerlich eigenstaendig und hat in der Kanzlei eine eigene
        # Mandantennummer — deshalb am Mandanten, nicht global.
        for sp in ("kontoinhaber", "iban", "bic", "bank",
                   "datev_beraternr", "datev_mandantennr"):
            if sp not in mac:
                c.execute(f"ALTER TABLE mandant ADD COLUMN {sp} TEXT")
        il_cols = {row["name"] for row in c.execute("PRAGMA table_info(import_log)")}
        if "n_ausgaben" not in il_cols:
            c.execute("ALTER TABLE import_log ADD COLUMN n_ausgaben INTEGER DEFAULT 0")
        # Migration v2026.07.23: V+V / Anlage V
        a_cols = {row["name"] for row in c.execute("PRAGMA table_info(ausgabe)")}
        if "kategorie" not in a_cols:
            c.execute("ALTER TABLE ausgabe ADD COLUMN kategorie TEXT")
        if "liegenschaft" not in a_cols:
            c.execute("ALTER TABLE ausgabe ADD COLUMN liegenschaft TEXT")
        if "verteilung_jahre" not in a_cols:
            c.execute("ALTER TABLE ausgabe ADD COLUMN verteilung_jahre INTEGER DEFAULT 1")
        if "vv_notiz" not in a_cols:
            c.execute("ALTER TABLE ausgabe ADD COLUMN vv_notiz TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ausgabe_kategorie ON ausgabe(kategorie, buchungsdatum)")
        # Migration v2026.07.23: Mandanten (Eigentuemer je Liegenschaft)
        lg_cols2 = {row["name"] for row in c.execute("PRAGMA table_info(liegenschaft)")}
        if "mandant_id" not in lg_cols2:
            c.execute("ALTER TABLE liegenschaft ADD COLUMN mandant_id INTEGER REFERENCES mandant(id) ON DELETE SET NULL")
        n_ohne = c.execute(
            "SELECT COUNT(*) FROM liegenschaft WHERE mandant_id IS NULL"
        ).fetchone()[0]
        if n_ohne:
            std = c.execute("SELECT id FROM mandant ORDER BY id LIMIT 1").fetchone()
            if std:
                std_id = std[0]
            else:
                std_id = c.execute(
                    "INSERT INTO mandant (name, notiz) VALUES (?, ?)",
                    ("Eigentümer 1", "Automatisch angelegt – bitte Name, Adresse und Steuernummer ergänzen.")
                ).lastrowid
            c.execute("UPDATE liegenschaft SET mandant_id=? WHERE mandant_id IS NULL", (std_id,))
        # Migration v2026.07.23 (Expand-Phase): Liegenschaft ueber ID statt Textname.
        for tab in ("mieter", "wohneinheit", "nk_jahr", "ausgabe", "vv_afa", "vv_buchung",
                    "hk_jahr", "beleg", "darlehen"):
            cols = {row["name"] for row in c.execute(f"PRAGMA table_info({tab})")}
            if "liegenschaft" not in cols:
                continue
            if "liegenschaft_id" not in cols:
                c.execute(f"ALTER TABLE {tab} ADD COLUMN liegenschaft_id INTEGER REFERENCES liegenschaft(id)")
            c.execute(f"""
                UPDATE {tab} SET liegenschaft_id = (
                    SELECT l.id FROM liegenschaft l WHERE l.name = {tab}.liegenschaft
                )
                WHERE liegenschaft_id IS NULL
                  AND liegenschaft IS NOT NULL AND liegenschaft != ''
            """)
            c.execute(f"CREATE INDEX IF NOT EXISTS idx_{tab}_lgid ON {tab}(liegenschaft_id)")
            # Trigger halten liegenschaft_id automatisch synchron zum Namen (alle
            # Schreibpfade). recursive_triggers ist per Default aus.
            c.execute(f"""
                CREATE TRIGGER IF NOT EXISTS trg_{tab}_lgid_ins
                AFTER INSERT ON {tab}
                WHEN NEW.liegenschaft IS NOT NULL AND NEW.liegenschaft != ''
                BEGIN
                    UPDATE {tab} SET liegenschaft_id =
                        (SELECT id FROM liegenschaft WHERE name = NEW.liegenschaft)
                    WHERE id = NEW.id;
                END
            """)
            c.execute(f"""
                CREATE TRIGGER IF NOT EXISTS trg_{tab}_lgid_upd
                AFTER UPDATE OF liegenschaft ON {tab}
                BEGIN
                    UPDATE {tab} SET liegenschaft_id =
                        (SELECT id FROM liegenschaft WHERE name = NEW.liegenschaft)
                    WHERE id = NEW.id;
                END
            """)
        # v10: VZ-Anpassungsvorschlag muss freigegeben werden (NULL = kein
        # Text auf dem Mieterbrief); vz_manuell schuetzt von Hand gesetzte
        # Vorauszahlungen vor dem Ueberschreiben beim Neuberechnen.
        nac = {row["name"] for row in c.execute("PRAGMA table_info(nk_abrechnung)")}
        if "vz_neu" not in nac:
            c.execute("ALTER TABLE nk_abrechnung ADD COLUMN vz_neu REAL")
        if "vz_manuell" not in nac:
            c.execute("ALTER TABLE nk_abrechnung ADD COLUMN vz_manuell INTEGER DEFAULT 0")
        # v15: Anteil je Kostenposition samt Schluessel (JSON, fuer den Mieterbrief)
        if "anteil_detail" not in nac:
            c.execute("ALTER TABLE nk_abrechnung ADD COLUMN anteil_detail TEXT")
        # v18 (aus der privaten Fassung): Zaehlernummern am Mieter, Mieteranschreiben,
        # Techem, Sprache/Anrede, Einheiten-Akte, Vorgaenge, Dokumente, Zaehler, Vertragsart
        m_cols = {row["name"] for row in c.execute("PRAGMA table_info(mieter)")}
        if "stromzaehler_nr" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN stromzaehler_nr TEXT")
        if "wasserzaehler_nr" not in m_cols:
            c.execute("ALTER TABLE mieter ADD COLUMN wasserzaehler_nr TEXT")
        njc = {row["name"] for row in c.execute("PRAGMA table_info(nk_jahr)")}
        nac = {row["name"] for row in c.execute("PRAGMA table_info(nk_abrechnung)")}
        for sp in ("anschreiben_aktuell", "anschreiben_ehemalig",
                   "anschreiben_aktuell_en", "anschreiben_ehemalig_en"):
            if sp not in njc:
                c.execute(f"ALTER TABLE nk_jahr ADD COLUMN {sp} TEXT")
        # Wohin die fertigen Mieterbriefe geschrieben werden. Leer = Standard
        # briefe/NK-<jahr>/ im Projektordner.
        if "briefe_ordner" not in njc:
            c.execute("ALTER TABLE nk_jahr ADD COLUMN briefe_ordner TEXT")
        # Techem-Nachweis je Mieter: Dateinamen unter briefe/techem/<nk_id>/,
        # mehrere durch Zeilenumbruch getrennt.
        if "techem_bild" not in nac:
            c.execute("ALTER TABLE nk_abrechnung ADD COLUMN techem_bild TEXT")
        # Sprache des Mieters: 'de' oder 'de_en' (englische Fassung anhaengen)
        m_cols2 = {row["name"] for row in c.execute("PRAGMA table_info(mieter)")}
        if "sprache" not in m_cols2:
            c.execute("ALTER TABLE mieter ADD COLUMN sprache TEXT DEFAULT 'de'")
        # Anrede fuer die Briefanrede: 'frau', 'herr', 'familie' oder leer
        if "anrede" not in m_cols2:
            c.execute("ALTER TABLE mieter ADD COLUMN anrede TEXT")
        # Techem-Nutzernummer (z.B. "0010/0-03") fuer die Zuordnung beim Import
        # der Gesamtabrechnung. Noetig, wo der Techem-Nutzer nicht der Mieter ist
        # (all-inclusive-Wohnungen laufen auf den Eigentuemer) oder zwei Mieter
        # denselben Namen tragen. Bewusst NICHT ueber `aliasnamen` geloest: das
        # Feld steuert die Zuordnung der Kontoauszuege.
        if "techem_nutzer" not in m_cols2:
            c.execute("ALTER TABLE mieter ADD COLUMN techem_nutzer TEXT")

        # Migration v2026.09.20: Einheiten-Akte, Vorgaenge, Dokumente
        # wohneinheit bekommt die Stammdaten, die eine Akte tragen koennen.
        we_cols = {row["name"] for row in c.execute("PRAGMA table_info(wohneinheit)")}
        if "zimmer" not in we_cols:
            c.execute("ALTER TABLE wohneinheit ADD COLUMN zimmer REAL")
        if "einheit_typ" not in we_cols:
            c.execute("ALTER TABLE wohneinheit ADD COLUMN einheit_typ TEXT DEFAULT 'wohnung'")
            c.execute("UPDATE wohneinheit SET einheit_typ='wohnung' "
                      "WHERE einheit_typ IS NULL OR einheit_typ=''")
        if "ausstattung" not in we_cols:
            c.execute("ALTER TABLE wohneinheit ADD COLUMN ausstattung TEXT")

        c.execute("CREATE INDEX IF NOT EXISTS idx_vorgang_status ON vorgang(status, faellig_am)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_vorgang_we ON vorgang(wohneinheit_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_vorgang_lg ON vorgang(liegenschaft_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_vorgang_mieter ON vorgang(mieter_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_dokument_we ON dokument(wohneinheit_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_dokument_lg ON dokument(liegenschaft_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_dokument_mieter ON dokument(mieter_id)")

        # Migration v2026.09.20-03: Zaehler und Ablesungen
        c.execute("CREATE INDEX IF NOT EXISTS idx_zaehler_we ON zaehler(wohneinheit_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_zaehler_lg ON zaehler(liegenschaft_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ablesung_zaehler ON ablesung(zaehler_id, datum)")

        # Migration v2026.09.20-04: Vertragsart des Mietverhaeltnisses
        m_cols3 = {row["name"] for row in c.execute("PRAGMA table_info(mieter)")}
        if "vertragsart" not in m_cols3:
            c.execute("ALTER TABLE mieter ADD COLUMN vertragsart TEXT DEFAULT 'unbefristet'")
            # Ein gesetztes Mietende heisst in aller Regel Befristung — aber nur
            # dort, wo es in der Zukunft liegt. Bereits ausgezogene Mieter bleiben
            # unbefristet, sonst waere die Historie im Nachhinein umgedeutet.
            c.execute("UPDATE mieter SET vertragsart = 'befristet' "
                      "WHERE mietende IS NOT NULL AND mietende <> '' AND mietende >= date('now')")
        # Migration v2026.12.13-02: Monatsangaben wie "06-2026" (Freitext aus Browsern ohne
        # Monatsfeld) auf JJJJ-MM bringen. Sonst zaehlt die Zahlung in keinem Monat.
        import re as _re
        for (alt,) in c.execute("SELECT DISTINCT zugeordnet_monat FROM zahlung WHERE zugeordnet_monat "
                                "IS NOT NULL AND zugeordnet_monat NOT GLOB '[12][0-9][0-9][0-9]-[01][0-9]'").fetchall():
            m = _re.fullmatch(r"\s*(\d{1,2})[-/.](\d{4})\s*", alt or "") or None
            j = mo = None
            if m:
                mo, j = int(m[1]), int(m[2])
            else:
                m = _re.fullmatch(r"\s*(\d{4})[-/.](\d{1,2})\s*", alt or "")
                if m:
                    j, mo = int(m[1]), int(m[2])
            if j and mo and 1 <= mo <= 12:
                c.execute("UPDATE zahlung SET zugeordnet_monat=? WHERE zugeordnet_monat=?",
                          (f"{j:04d}-{mo:02d}", alt))
        # v20: Kontoauszug abschliessen, einzelne Buchungen dauerhaft behalten
        for tab in ("zahlung", "ausgabe"):
            if "behalten" not in {r["name"] for r in c.execute(f"PRAGMA table_info({tab})")}:
                c.execute(f"ALTER TABLE {tab} ADD COLUMN behalten INTEGER DEFAULT 0")
        # v21: Anlage V, umgelegt/nicht umgelegt je Buchung ('' = Vorgabe der Kategorie, 'ja', 'nein')
        for tab in ("ausgabe", "vv_buchung", "vv_regel"):
            if "umlage" not in {r["name"] for r in c.execute(f"PRAGMA table_info({tab})")}:
                c.execute(f"ALTER TABLE {tab} ADD COLUMN umlage TEXT DEFAULT ''")
        c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


if __name__ == "__main__":
    init()
    print(f"DB initialisiert: {DB_PATH}")
