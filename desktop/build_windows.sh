#!/bin/bash
# Baut die Mieterverwaltung fuer Windows (x64) als ZIP mit Mieterverwaltung.exe.
#
#   desktop/build_windows.sh
#
# Laeuft in GitHub Actions auf windows-latest (Shell: Git Bash), siehe
# .github/workflows/windows.yml im oeffentlichen Repo. Braucht Python 3.12 im PATH.
# Unsigniert: Windows SmartScreen warnt beim ersten Start ("Weitere Informationen"
# -> "Trotzdem ausfuehren"), bis die Signatur ueber die SignPath Foundation steht.
#
# Ergebnis: desktop/dist/Mieterverwaltung-<VERSION>-windows-x64-setup.exe (Installer,
# Inno Setup, installer.iss) und ...-windows-x64.zip (ohne Installation), je mit .sha256.
set -euo pipefail
cd "$(dirname "$0")"

PY="${PY:-python}"
SRC="../live"
NAME="Mieterverwaltung"
VERSION=$(head -1 "$SRC/VERSION.txt" | tr -d '[:space:]')
ZIPNAME="${NAME}-${VERSION}-windows-x64.zip"

echo "== $NAME $VERSION (Windows x64) =="

echo "== App-Code aus $SRC holen (nur in Git erfasste Dateien) =="
rm -rf build dist appsrc
mkdir appsrc
git -C "$SRC" ls-files -z -- '*.py' VERSION.txt CHANGELOG.json templates static \
    | (cd "$SRC" && xargs -0 tar -cf -) | tar -xf - -C appsrc
rm -rf appsrc/static/video
printf '%s\n' "$VERSION" > appsrc/VERSION.txt
[ -d ../oeffentlich/overlay/live ] && cp -R ../oeffentlich/overlay/live/. appsrc/
cp icon-256.png appsrc/icon.png   # Symbol im Infobereich

echo "== Abhaengigkeiten =="
"$PY" -m pip install -q --upgrade pip
"$PY" -m pip install -q flask==3.1.3 python-docx==1.2.0 lxml pyinstaller pillow pystray
"$PY" -c "from PIL import Image; Image.open('icon-256.png').save('$NAME.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"

echo "== Versionsangaben fuer die exe (Produktname/Version, Pflicht fuer SignPath) =="
NUMVERSION=$(echo "$VERSION" | sed -E 's/^v//; s/-/./' | awk -F. '{printf "%d.%d.%d.%d", $1, $2, $3, $4}')
NUMTUPEL=$(echo "$NUMVERSION" | tr '.' ',')
cat > version_info.txt <<VINFO
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($NUMTUPEL), prodvers=($NUMTUPEL), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040704b0', [
      StringStruct('CompanyName', 'Mieterverwaltung (Open Source)'),
      StringStruct('FileDescription', 'Mieterverwaltung'),
      StringStruct('FileVersion', '$VERSION'),
      StringStruct('InternalName', '$NAME'),
      StringStruct('LegalCopyright', 'AGPL-3.0, https://github.com/fangox/mieterverwaltung-app'),
      StringStruct('OriginalFilename', '$NAME.exe'),
      StringStruct('ProductName', 'Mieterverwaltung'),
      StringStruct('ProductVersion', '$VERSION')])]),
    VarFileInfo([VarStruct('Translation', [0x0407, 1200])])
  ]
)
VINFO

echo "== PyInstaller =="
HIDDEN=()
for f in appsrc/*.py; do HIDDEN+=(--hidden-import "$(basename "$f" .py)"); done
"$PY" -m PyInstaller --noconfirm --clean --windowed --name "$NAME" \
  --icon "$NAME.ico" \
  --version-file version_info.txt \
  --paths appsrc \
  --add-data "appsrc/templates;templates" \
  --add-data "appsrc/static;static" \
  --add-data "appsrc/VERSION.txt;." \
  --add-data "appsrc/CHANGELOG.json;." \
  --add-data "appsrc/icon.png;." \
  "${HIDDEN[@]}" \
  --hidden-import pystray._win32 \
  --collect-all docx \
  launcher.py

APPDIR="dist/$NAME"
[ -f "$APPDIR/$NAME.exe" ] || { echo "Abbruch: $APPDIR/$NAME.exe fehlt." >&2; exit 1; }

echo "== Datenschutz-Sperre: keine Daten im Paket =="
DATEN=$(find "$APPDIR" \( -iname '*.db' -o -iname '*.sqlite*' -o -iname '*.db-journal' \
        -o -name 'demo_users.json' -o -name 'lizenz.json' -o -name 'mietbericht.json' \
        -o -name 'update.json' -o -name 'anfrage_an.txt' -o -name '*.certSigningRequest' \
        -o -name '*.p12' -o -name '*.p8' -o -name '*.key' -o -name '.env' \) -print)
DATEN+=$(find "$APPDIR/_internal" -maxdepth 1 -type d \
        \( -name data -o -name uploads -o -name briefe -o -name belege -o -name dokumente -o -name 'vt[0-9]*' \) -print 2>/dev/null || true)
if [ -n "$DATEN" ]; then
    echo "$DATEN"
    echo "Abbruch: Daten- oder Schluesseldateien im Paket (siehe oben)." >&2
    exit 1
fi

echo "== ZIP =="
(cd dist && powershell -NoProfile -Command \
    "Compress-Archive -Path '$NAME' -DestinationPath '$ZIPNAME' -Force")
(cd dist && sha256sum "$ZIPNAME" > "$ZIPNAME.sha256")

echo "== Installer (Inno Setup) =="
ISCC="${ISCC:-}"
for k in "$ISCC" "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" "/c/Program Files/Inno Setup 6/ISCC.exe"; do
    [ -n "$k" ] && [ -f "$k" ] && { ISCC="$k"; break; }
done
[ -f "$ISCC" ] || { echo "Abbruch: Inno Setup (ISCC.exe) nicht gefunden." >&2; exit 1; }
# v2026.12.09-19 -> 2026.12.9.19 (Windows-Dateiversion, nur Zahlen)
"$ISCC" //Q "//DAppVersion=$VERSION" "//DNumVersion=$NUMVERSION" installer.iss
SETUP="${NAME}-${VERSION}-windows-x64-setup.exe"
[ -f "dist/$SETUP" ] || { echo "Abbruch: dist/$SETUP fehlt." >&2; exit 1; }
(cd dist && sha256sum "$SETUP" > "$SETUP.sha256")
echo "Fertig: desktop/dist/$SETUP und desktop/dist/$ZIPNAME"
