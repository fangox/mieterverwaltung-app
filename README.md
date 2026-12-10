# Mieterverwaltung

Kostenlose Software für private Vermieterinnen und Vermieter: Mieter und Wohnungen,
Mietzahlungen mit Soll/Ist, Kontoauszug-Import, Nebenkosten- und Heizkostenabrechnung,
Anlage V, Belegarchiv, DATEV-Export und Mieterhöhungsbriefe.

Die App läuft **auf deinem eigenen Rechner**. Deine Daten bleiben bei dir, es gibt kein
Konto, kein Abo und keine Werbung.

**Website und Live-Demo:** [mieterverwaltung.org](https://mieterverwaltung.org)

## Herunterladen

Alle Versionen findest du unter [Releases](../../releases/latest).

**Mac** (signiert und von Apple notarisiert, ab macOS 12): `…-arm64.dmg` für Macs mit
Apple-Chip (M1 und neuer), `…-x86_64.dmg` für Intel-Macs. DMG öffnen, die App in den Ordner
„Programme“ ziehen, starten. Die Verwaltung öffnet sich im Browser; ein Klick auf das
Dock-Symbol bringt sie jederzeit zurück.

**Windows** (Vorschau, 64 Bit): `…-windows-x64-setup.exe` herunterladen und starten. Der
Installer braucht keine Administratorrechte, legt einen Startmenü-Eintrag an und startet die
App am Ende. Ohne Installation geht es mit `…-windows-x64.zip`: erst „Alle extrahieren“, dann
`Mieterverwaltung.exe` im entpackten Ordner starten (nicht direkt aus der ZIP heraus). Auf
Windows-Rechnern mit ARM-Prozessor läuft die App über die x64-Emulation; der erste Start
dauert dort bis zu einer Minute. Die Verwaltung öffnet sich im Browser,
das Symbol im Infobereich der Taskleiste öffnet sie wieder oder beendet sie. Die
Windows-Version ist noch nicht signiert, darum warnt Windows zweimal:

1. Edge beim Download („wird häufig nicht heruntergeladen“): `edge://downloads` öffnen, beim
   Eintrag „Beibehalten“ wählen, im Warnfenster den Pfeil am Knopf „Löschen“ aufklappen und
   „Trotzdem beibehalten“ wählen. Nicht „Diese App als sicher melden“, das ist nur ein
   Meldeformular an Microsoft.
2. Beim Start („Der Computer wurde durch Windows geschützt“): „Weitere Informationen“ →
   „Trotzdem ausführen“.

Die App läuft weiter, wenn du das Browserfenster schließt. Wieder öffnen oder beenden über das
Hausicon im Infobereich unten rechts (eventuell hinter dem Pfeil ^), Rechtsklick.

Beim ersten Start ist alles leer. Zum Ausprobieren kannst du Beispieldaten laden.

## Deine Daten

Alles liegt auf dem Mac in `~/Library/Application Support/Mieterverwaltung/`, unter
Windows in `%APPDATA%\Mieterverwaltung\`. Zur Datensicherung kopierst du diesen Ordner
(auf dem Mac reicht Time Machine). Bei einem Update ersetzt du nur die App, die Daten
bleiben erhalten; vor dem ersten Start einer neuen Version sichert die App die Datenbank
zusätzlich im Unterordner `sicherungen/`.

Die App nimmt von sich aus nur einmal am Tag Kontakt zu GitHub auf, um nach einer neuen
Version zu schauen. Dabei wird nichts aus deiner Verwaltung übertragen. Abschalten kannst du
das unter „Über die App“ › „Nicht mehr nach Updates fragen“ (siehe [Datenschutz](#datenschutz)).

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

Die Windows-Version baut GitHub Actions (`.github/workflows/windows.yml`, Skript
`desktop/build_windows.sh`) bei jedem Release. Der Lauf installiert sie still, startet sie zur Probe, deinstalliert sie
wieder und prüft, dass die Daten dabei erhalten bleiben. Der Installer entsteht mit Inno Setup
(`desktop/installer.iss`).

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

Die App ist kostenlos. Wenn sie dir Arbeit abnimmt, freue ich mich über eine freiwillige
Unterstützung per [PayPal](https://paypal.me/mieterverwaltung), mit einem Betrag deiner Wahl.
Eine Spendenquittung gibt es dafür nicht.

## Code signing policy

- **Mac:** Die DMGs sind mit einem Developer-ID-Zertifikat des Entwicklers signiert und von
  Apple notarisiert.
- **Windows:** Die Signatur über die [SignPath Foundation](https://signpath.org) (kostenlos
  für Open-Source-Projekte) ist beantragt. Bis zur Freigabe sind die Windows-Dateien
  unsigniert; die SHA-256-Prüfsumme liegt jedem Release bei.
- **Was signiert wird:** ausschließlich Dateien, die GitHub Actions in diesem Repository
  aus dem veröffentlichten Quellcode baut (`.github/workflows/windows.yml`). Lokal gebaute
  Dateien werden nicht signiert. Jede Signatur wird einzeln von Hand freigegeben.
- **Team und Rollen:** Autor, Reviewer und Freigabe:
  [@fangox](https://github.com/fangox) (Inhaber des Repositorys). Beiträge von außen
  werden vor dem Zusammenführen geprüft. Für GitHub und SignPath ist die
  Zwei-Faktor-Anmeldung eingeschaltet.

## Datenschutz

Die App speichert alle Daten nur auf deinem Rechner und hat weder Konto noch Cloud noch
Nutzungsstatistik. Sie überträgt keine Informationen an andere Systeme im Netz, außer:

- **Update-Abfrage:** höchstens einmal am Tag eine Anfrage an `api.github.com` nach der
  neuesten Version. Inhalt: keiner aus deiner Verwaltung; GitHub sieht wie bei jedem Abruf
  deine IP-Adresse ([Datenschutzerklärung von GitHub](https://docs.github.com/de/site-policy/privacy-policies/github-general-privacy-statement)).
  Abschaltbar unter „Über die App“.
- **Miet-Report:** nur wenn du ihn einrichtest, über dein eigenes E-Mail-Postfach an die
  Adressen, die du einträgst.
- **Links**, die du selbst anklickst (Download, Quellcode, PayPal), öffnen sich in deinem
  Browser.

Der Windows-Installer zeigt diesen Hinweis vor der Installation. Ausführlich:
[mieterverwaltung.org/datenschutz](https://mieterverwaltung.org/datenschutz).

## Lizenz

[GNU Affero General Public License 3.0](LICENSE). Du darfst die Software nutzen, verändern
und weitergeben. Wer eine veränderte Fassung anbietet, auch als Onlinedienst, muss deren
Quellcode unter derselben Lizenz offenlegen.

Die Software wird ohne Gewähr bereitgestellt. Steuerliche Auswertungen wie die Anlage V
sind eine Hilfe und ersetzen keine Steuerberatung.

© Ralf Fangmeier, fangox · software & web services
