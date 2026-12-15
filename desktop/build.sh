#!/bin/bash
# Baut die Mieterverwaltung als Mac-App und verpackt sie als DMG.
#
#   ./build.sh              bauen, signieren, notarisieren, DMG  (Release)
#   ./build.sh --unsigniert nur bauen + DMG, ohne Apple-Signatur (zum Testen)
#   ./build.sh --nur-signieren PFAD/Mieterverwaltung.app
#                           fertig gebaute App (z. B. Intel-Build vom iMac) pruefen,
#                           signieren, als DMG verpacken und notarisieren
#   ./build.sh --nur-notarisieren dist/Mieterverwaltung-….dmg
#                           signierten DMG nur noch notarisieren und stapeln
#                           (wenn das Notarisieren beim Build gescheitert ist)
#   MV_OHNE_NOTAR=1 ./build.sh [--nur-signieren …]
#                           signieren und DMG bauen, Notarisieren spaeter per
#                           --nur-notarisieren (z. B. im Terminal.app, falls das
#                           notarytool-Profil in dieser Shell nicht lesbar ist)
#
# Voraussetzungen:
#   - python3.12 (Homebrew). PyInstaller laeuft damit stabil, mit 3.14 nicht.
#   - Fuer Release: Zertifikat "Developer ID Application" im Schluesselbund und ein
#     notarytool-Profil (einmalig, siehe README.md). Name per Umgebung:
#       MV_SIGN_ID   (Default: erstes "Developer ID Application"-Zertifikat)
#       MV_NOTARY    (Default: mieterverwaltung)
#
# Gebaut wird fuer die Architektur dieses Macs (Apple Silicon oder Intel).
set -euo pipefail
cd "$(dirname "$0")"

UNSIGNIERT=false
[ "${1:-}" = "--unsigniert" ] && UNSIGNIERT=true
FERTIG=""
if [ "${1:-}" = "--nur-signieren" ]; then
    FERTIG="${2:?Pfad zur fertigen .app fehlt}"
    [ -d "$FERTIG/Contents/MacOS" ] || { echo "Abbruch: $FERTIG ist keine App." >&2; exit 1; }
fi

NOTARY="${MV_NOTARY:-mieterverwaltung}"
# Bevorzugt: App-Store-Connect-API-Schluessel aus dem Secrets-Ordner (iCloud, beide Macs).
#   notary.env mit  NOTARY_KEY_ID=...  und  NOTARY_ISSUER=...
#   daneben AuthKey_<KEY_ID>.p8 (Rolle "Developer"). Nie ins Repo.
# Fehlt das, gilt wie bisher das notarytool-Profil im Schluesselbund.
NOTARY_SECRETS="${MV_NOTARY_SECRETS:-$HOME/Library/Mobile Documents/com~apple~CloudDocs/Claude/secrets/mieterverwaltung}"
NOTARY_ARGS=(--keychain-profile "$NOTARY")
NOTARY_QUELLE="Schluesselbund-Profil '$NOTARY'"
if [ -f "$NOTARY_SECRETS/notary.env" ]; then
    NOTARY_KEY_ID=$(sed -n 's/^NOTARY_KEY_ID=//p' "$NOTARY_SECRETS/notary.env" | tr -d '"[:space:]')
    NOTARY_ISSUER=$(sed -n 's/^NOTARY_ISSUER=//p' "$NOTARY_SECRETS/notary.env" | tr -d '"[:space:]')
    NOTARY_P8="$NOTARY_SECRETS/AuthKey_${NOTARY_KEY_ID}.p8"
    [ -n "$NOTARY_KEY_ID" ] && [ -n "$NOTARY_ISSUER" ] && [ -f "$NOTARY_P8" ] \
        || { echo "Abbruch: notary.env unvollstaendig oder $NOTARY_P8 fehlt." >&2; exit 1; }
    NOTARY_ARGS=(--key "$NOTARY_P8" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER")
    NOTARY_QUELLE="API-Schluessel $NOTARY_KEY_ID"
fi
notary_pruefen() {
    xcrun notarytool history "${NOTARY_ARGS[@]}" >/dev/null 2>&1 && { echo "== Notarisieren ueber $NOTARY_QUELLE =="; return 0; }
    echo "Abbruch: Notarisieren ueber $NOTARY_QUELLE nicht moeglich (ungueltig oder nicht lesbar)." >&2
    echo "Abbruch: notarytool-Profil '$NOTARY' fehlt im Schluesselbund oder ist ungueltig." >&2
    echo "  Einmalig im Terminal: xcrun notarytool store-credentials $NOTARY --apple-id <apple-id> --team-id <TEAMID>" >&2
    exit 1
}
notarisieren() {
    echo "== Notarisieren (dauert einige Minuten) =="
    local aus
    aus=$(xcrun notarytool submit "$1" "${NOTARY_ARGS[@]}" --wait 2>&1) || true
    printf '%s\n' "$aus"
    # nicht per "| grep -q": das schliesst die Pipe frueh, pipefail meldet dann Fehler trotz Accepted
    [[ "$aus" == *"status: Accepted"* ]] \
        || { echo "Abbruch: Apple hat $1 nicht angenommen (Log: xcrun notarytool log <id> mit $NOTARY_QUELLE)." >&2; exit 1; }
    xcrun stapler staple "$1"
    spctl --assess --type open --context context:primary-signature --verbose "$1"
}
if [ "${1:-}" = "--nur-notarisieren" ]; then
    DMG="${2:?Pfad zum DMG fehlt}"
    codesign --verify "$DMG" || { echo "Abbruch: $DMG ist nicht signiert." >&2; exit 1; }
    notary_pruefen
    notarisieren "$DMG"
    (cd "$(dirname "$DMG")" && shasum -a 256 "$(basename "$DMG")") | tee "$DMG.sha256"   # ohne Ordner, sonst scheitert shasum -c beim Nutzer
    exit 0
fi
# Profil vor dem langen Build pruefen, nicht erst am Ende
OHNE_NOTAR="${MV_OHNE_NOTAR:-}"
$UNSIGNIERT || [ -n "$OHNE_NOTAR" ] || notary_pruefen

PYVER="${PYVER:-python3.12}"
SRC="../live"
NAME="Mieterverwaltung"
VERSION=$(head -1 "$SRC/VERSION.txt" | tr -d '[:space:]')
ARCH=$(uname -m)
[ -n "$FERTIG" ] && ARCH=$(lipo -archs "$FERTIG/Contents/MacOS/Mieterverwaltung" | tr ' ' '-')
DMG="dist/${NAME}-${VERSION}-${ARCH}.dmg"

# Release nur aus committetem Stand, damit die Version zum Code passt
if ! $UNSIGNIERT && [ -n "$(git status --porcelain -- "$SRC" .)" ]; then
    git status --short -- "$SRC" .
    echo "Abbruch: uncommittete Aenderungen in live/ oder desktop/. Erst committen." >&2
    exit 1
fi

echo "== $NAME $VERSION ($ARCH) =="

if [ -z "$FERTIG" ]; then

echo "== App-Code aus $SRC holen =="
rm -rf build dist appsrc
mkdir appsrc
# NUR in Git erfasste Dateien (Module, Templates, Static, Version). Nie Laufzeitdaten:
# data/, uploads/, briefe/, vt*/ oder sonst herumliegende Dateien kommen so nicht mit.
git -C "$SRC" ls-files -z -- '*.py' VERSION.txt CHANGELOG.json templates static \
    | (cd "$SRC" && xargs -0 tar -cf -) | tar -xf - -C appsrc
rm -rf appsrc/static/video   # Erklaervideo gehoert zur Website, nicht in die App
# Oeffentlich nur die aktuelle Versionszeile, nicht das interne Aenderungsprotokoll
printf '%s\n' "$VERSION" > appsrc/VERSION.txt
# Im Entwicklungs-Repo: Impressum/Datenschutz als neutrale Vorlagen (wie im oeffentlichen Repo)
[ -d ../oeffentlich/overlay/live ] && cp -R ../oeffentlich/overlay/live/. appsrc/

echo "== venv + Abhaengigkeiten =="
[ -d venv ] || "$PYVER" -m venv venv
./venv/bin/pip -q install --upgrade pip
./venv/bin/pip -q install flask==3.1.3 python-docx==1.2.0 lxml pyinstaller pillow \
    pyobjc-framework-Cocoa pyobjc-framework-Quartz pyobjc-framework-Vision

[ -f "$NAME.icns" ] || ./venv/bin/python icon_bauen.py

echo "== PyInstaller =="
HIDDEN=()
for f in appsrc/*.py; do HIDDEN+=(--hidden-import "$(basename "$f" .py)"); done
./venv/bin/pyinstaller --noconfirm --clean --windowed --name "$NAME" \
  --icon "$NAME.icns" \
  --osx-bundle-identifier com.fangox.mieterverwaltung \
  --paths appsrc \
  --add-data "appsrc/templates:templates" \
  --add-data "appsrc/static:static" \
  --add-data "appsrc/VERSION.txt:." \
  --add-data "appsrc/CHANGELOG.json:." \
  "${HIDDEN[@]}" \
  --collect-all docx \
  launcher.py

APP="dist/$NAME.app"
PLIST="$APP/Contents/Info.plist"
plist_setzen() {  # Schluessel setzen oder anlegen
    /usr/libexec/PlistBuddy -c "Set :$1 $2" "$PLIST" 2>/dev/null \
        || /usr/libexec/PlistBuddy -c "Add :$1 string $2" "$PLIST"
}
plist_setzen CFBundleShortVersionString "${VERSION#v}"
plist_setzen CFBundleVersion "${VERSION#v}"
/usr/libexec/PlistBuddy -c "Add :NSHumanReadableCopyright string 'GNU AGPL 3.0 · mieterverwaltung.org'" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 12.0" "$PLIST" 2>/dev/null || true
else
    # Fertige App: muss zur Version dieses Stands passen
    APP="$FERTIG"
    APPVER=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$APP/Contents/Info.plist")
    [ "$APPVER" = "${VERSION#v}" ] || { echo "Abbruch: App ist $APPVER, Stand ist ${VERSION#v}." >&2; exit 1; }
    mkdir -p dist
fi

echo "== Datenschutz-Sperre: keine Daten im App-Paket =="
DATEN=$(find "$APP" \( -iname '*.db' -o -iname '*.sqlite*' -o -iname '*.db-journal' \
        -o -name 'demo_users.json' -o -name 'lizenz.json' -o -name 'mietbericht.json' \
        -o -name 'update.json' -o -name 'anfrage_an.txt' -o -name '*.certSigningRequest' \
        -o -name '*.p12' -o -name '*.key' -o -name '.env' \) -print)
DATEN+=$(find "$APP/Contents/Resources" "$APP/Contents/Frameworks" -maxdepth 1 -type d \
        \( -name data -o -name uploads -o -name briefe -o -name belege -o -name 'vt[0-9]*' \) -print 2>/dev/null)
if [ -n "$DATEN" ]; then
    echo "$DATEN"
    echo "Abbruch: Daten- oder Schluesseldateien im App-Paket (siehe oben)." >&2
    exit 1
fi
echo "  keine Datenbanken, Nutzerdaten oder Schluessel im Paket"

# Gegenprobe gegen die privaten Echtdaten (nur im Entwicklungs-Repo vorhanden)
if [ -f ../oeffentlich/gegenprobe.py ]; then
    echo "== Gegenprobe: keine privaten Echtdaten im App-Paket =="
    python3 -I ../oeffentlich/gegenprobe.py --pflicht "$APP" || { echo "Abbruch: Gegenprobe." >&2; exit 1; }
fi

if ! $UNSIGNIERT; then
    SIGN_ID="${MV_SIGN_ID:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application[^"]*\)".*/\1/p' | head -1)}"
    [ -n "$SIGN_ID" ] || { echo "Abbruch: kein 'Developer ID Application'-Zertifikat gefunden (README.md)." >&2; exit 1; }
    echo "== Signieren: $SIGN_ID =="
    codesign --force --deep --options runtime --timestamp \
        --entitlements entitlements.plist --sign "$SIGN_ID" "$APP"
    codesign --verify --deep --strict --verbose=2 "$APP"
fi

echo "== DMG =="
STAGE=$(mktemp -d)
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Programme"
# hdiutil bleibt selten ohne Fehler haengen (15.12.2026): hoechstens 5 Minuten, dann neuer Versuch
DMG_OK=false
for VERSUCH in 1 2 3; do
    if perl -e 'alarm shift; exec @ARGV or die' 300 \
        hdiutil create -quiet -volname "$NAME" -srcfolder "$STAGE" -ov -format UDZO "$DMG"; then DMG_OK=true; break; fi
    echo "DMG-Versuch $VERSUCH gescheitert" >&2
    rm -f "$DMG"
done
$DMG_OK || { echo "Abbruch: DMG liess sich nicht erstellen." >&2; exit 1; }
rm -rf "$STAGE"

if ! $UNSIGNIERT; then
    codesign --force --timestamp --sign "$SIGN_ID" "$DMG"
    if [ -n "$OHNE_NOTAR" ]; then
        echo "== Notarisieren uebersprungen (MV_OHNE_NOTAR). Danach: ./build.sh --nur-notarisieren $DMG =="
    else
        notarisieren "$DMG"
    fi
fi

(cd "$(dirname "$DMG")" && shasum -a 256 "$(basename "$DMG")") | tee "$DMG.sha256"   # ohne Ordner, sonst scheitert shasum -c beim Nutzer
echo ""
echo "Fertig: desktop/$DMG"
