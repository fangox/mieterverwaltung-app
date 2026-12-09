# Mieterverwaltung als Mac-App

Verpackt den Produkt-Code aus `../live` per PyInstaller zu `Mieterverwaltung.app` und
einer DMG. Die App startet einen Server nur auf `127.0.0.1`, öffnet die Verwaltung im
Standardbrowser und hat ein Dock-Symbol (Klick öffnet die Verwaltung erneut, Beenden
über Dock-Menü oder ⌘Q). Keine Anmeldung, keine Lizenz, keine Werbung (Open Source,
AGPL-3.0, Entscheidung 2026-12-09).

- **Daten:** `~/Library/Application Support/Mieterverwaltung/` (`mietverwaltung.db`,
  `belege/lokal/`, `briefe/`, `uploads/`, `update.json`). Das App-Paket wird nie beschrieben,
  Updates ersetzen nur die App.
- **Leerer Start:** Beim ersten Start nur das Schema. Beispieldaten per Knopf auf dem
  Dashboard bzw. unter „Über die App“, nur solange die Datenbank leer ist.
- **Netz:** Einziger Zugriff ist einmal täglich `api.github.com/repos/<GITHUB_REPO>/releases/latest`
  für den Update-Hinweis (`GITHUB_REPO` in `live/app.py`). Ohne Nutzerdaten.
- **Unterstützen-Link:** `UNTERSTUETZEN_URL` in `live/app.py` (leer = Knopf ausgeblendet).

## Bauen

```bash
./build.sh --unsigniert   # zum Testen, ohne Apple-Signatur
./build.sh                # Release: signiert, notarisiert, DMG gestapelt (nur aus committetem Stand)
```

Ergebnis: `dist/Mieterverwaltung-<version>-<arch>.dmg` plus `.sha256`. Gebaut wird für die
Architektur des Macs (MacBook Air → `arm64`, iMac → `x86_64`). Voraussetzung `python3.12`
(Homebrew); das venv legt `build.sh` selbst an. Icon: `icon_bauen.py` → `Mieterverwaltung.icns`.

## Einmalig für Release-Builds

1. **Zertifikat „Developer ID Application“** anlegen (nur der Account-Inhaber kann das):
   Xcode › Einstellungen › Accounts › Team › „Manage Certificates…“ › „+“ ›
   „Developer ID Application“. Danach zeigt
   `security find-identity -v -p codesigning` einen Eintrag „Developer ID Application: …“.
2. **Notarisierungs-Profil** im Schlüsselbund speichern (App-spezifisches Passwort von
   appleid.apple.com, Team-ID aus developer.apple.com › Membership):
   ```bash
   xcrun notarytool store-credentials mieterverwaltung --apple-id <apple-id> --team-id <TEAMID>
   ```
   Das Passwort fragt das Tool selbst ab, es landet nur im Schlüsselbund.

   **Besser für regelmäßige Releases: API-Schlüssel.** In App Store Connect › Benutzer und
   Zugriff › Integrationen › App Store Connect API einen Teamschlüssel mit Rolle „Developer“
   anlegen, `AuthKey_<KEY-ID>.p8` herunterladen (nur einmal möglich) und zusammen mit einer
   `notary.env` in den Secrets-Ordner legen (Standard: `iCloud Drive/Claude/secrets/mieterverwaltung/`,
   sonst `MV_NOTARY_SECRETS`):
   ```
   NOTARY_KEY_ID=<KEY-ID>
   NOTARY_ISSUER=<Issuer-ID>
   ```
   Liegt `notary.env` dort, nimmt `build.sh` den Schlüssel statt des Schlüsselbund-Profils.
   Läuft in jeder Shell und auf beiden Macs, verfällt nicht mit dem Apple-ID-Passwort.

**Stand 2026-12-09:** Zertifikat „Developer ID Application: Ralf Fangmeier (RAN7Z8CFEH)“ samt
Apple-Zwischenzertifikat G2 liegt im Schlüsselbund „Anmeldung“ des **MacBook Air** (gültig bis
08.01.2028), Notarisierungs-Profil `mieterverwaltung` ebenfalls nur dort. Für Builds auf dem iMac
die Identität aus der Schlüsselbundverwaltung als .p12 exportieren und dort importieren.
Erster notarisierter Build: v2026.12.09-02 (arm64).

## Testen

`verify.py` Stufe L prüft den Desktop-Modus (ohne Lizenz, keine Grenzen, leerer Start,
Beispieldaten nur bei leerer DB, Demo-Reset gesperrt, Update-Hinweis). Die gebaute App
lässt sich mit einem Wegwerf-Home starten, ohne echte Daten zu berühren:

```bash
HOME=/tmp/mvtest BROWSER=/usr/bin/true dist/Mieterverwaltung.app/Contents/MacOS/Mieterverwaltung
```

## Offen

- Windows-Signatur über die SignPath Foundation (kostenlos für Open Source), Antrag steht aus.
  Windows baut `build_windows.sh` (PyInstaller + Inno Setup `installer.iss`) in GitHub Actions.
