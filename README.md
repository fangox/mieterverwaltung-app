# Mieterverwaltung

Kostenlose Software für private Vermieterinnen und Vermieter: Mieter und Wohnungen,
Mietzahlungen mit Soll/Ist, Kontoauszug-Import, Nebenkosten- und Heizkostenabrechnung,
Anlage V, Belegarchiv, DATEV-Export und Mieterhöhungsbriefe.

Die App läuft **auf deinem eigenen Rechner**. Deine Daten bleiben bei dir, es gibt kein
Konto, kein Abo und keine Werbung.

**Website und Live-Demo:** [mieterverwaltung.org](https://mieterverwaltung.org)

## Herunterladen

Die fertige Mac-App (signiert und von Apple notarisiert) findest du unter
[Releases](../../releases/latest). DMG öffnen, die App in den Ordner „Programme“ ziehen,
starten. Die Verwaltung öffnet sich im Browser; ein Klick auf das Dock-Symbol bringt sie
jederzeit zurück.

- Aktuell für Macs mit Apple-Chip (M1 und neuer), ab macOS 12.
- Windows und Intel-Macs folgen.
- Beim ersten Start ist alles leer. Zum Ausprobieren kannst du Beispieldaten laden.

## Deine Daten

Alles liegt in `~/Library/Application Support/Mieterverwaltung/`. Zur Datensicherung
kopierst du diesen Ordner (Time Machine reicht). Bei einem Update ersetzt du nur die App,
die Daten bleiben erhalten.

Die App nimmt nur einmal am Tag Kontakt zu GitHub auf, um nach einer neuen Version zu
schauen. Dabei wird nichts von dir übertragen.

## Selbst bauen oder starten

Voraussetzung: Python 3.12.

```bash
# Als lokale Web-App starten (nur auf diesem Rechner erreichbar)
cd live
pip install -r requirements.txt
MIETVERWALTUNG_LOCAL_ONLY=1 python3 -m flask --app app.py run --port 5055
```

```bash
# Mac-App bauen (ohne Apple-Signatur)
cd desktop
./build.sh --unsigniert
```

Tests: `python3 verify.py` (arbeitet nur auf Wegwerf-Datenbanken).

## Aufbau

| Pfad | Inhalt |
|---|---|
| `live/app.py` | Die Anwendung (Flask): Routen, Abrechnungen, Anlage V |
| `live/db.py` | SQLite-Schema und Migrationen |
| `live/belege.py`, `datev.py`, `parser.py` | Belegarchiv mit Texterkennung, DATEV-Export, Kontoauszug-Import |
| `live/templates/`, `live/static/` | Oberfläche |
| `desktop/` | Mac-App: Launcher, Build-Skript, Icon |
| `verify.py` | Testnetz |

Im selben Code steckt auch die Website mit Live-Demo von mieterverwaltung.org. In der
Desktop-App sind diese Teile abgeschaltet.

## Anpassungen gewünscht?

Dir fehlt eine Funktion, oder du möchtest die Mieterverwaltung an deine Abläufe anpassen
lassen? Ich übernehme gern Erweiterungen und Anpassungen.

- **Ralf Fangmeier**, fangox · software & web services
- E-Mail: [info@mieterverwaltung.org](mailto:info@mieterverwaltung.org)
- Telefon: +49 157 5173 7131

## Mitmachen

Fehler und Wünsche gerne als [Issue](../../issues). Pull Requests sind willkommen; bitte
`python3 verify.py` vorher laufen lassen.

## Unterstützen

Die App ist kostenlos. Wenn sie dir Arbeit abnimmt, freue ich mich über eine Unterstützung.
Wie das geht, steht in der App unter „Über die App“ und auf
[mieterverwaltung.org](https://mieterverwaltung.org).

## Lizenz

[GNU Affero General Public License 3.0](LICENSE). Du darfst die Software nutzen, verändern
und weitergeben. Wer eine veränderte Fassung anbietet, auch als Onlinedienst, muss deren
Quellcode unter derselben Lizenz offenlegen.

Die Software wird ohne Gewähr bereitgestellt. Steuerliche Auswertungen wie die Anlage V
sind eine Hilfe und ersetzen keine Steuerberatung.

© Ralf Fangmeier, fangox · software & web services
