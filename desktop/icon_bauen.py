"""Erzeugt desktop/Mieterverwaltung.icns (Haus auf Stahlblau, Farbe der Website).

Aufruf (im venv mit Pillow):  python icon_bauen.py
Braucht macOS (iconutil). Das Ergebnis wird eingecheckt, der Build nutzt es direkt.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

HIER = Path(__file__).resolve().parent
BLAU = (74, 115, 150, 255)      # #4A7396
HELL = (255, 255, 255, 255)
BERNSTEIN = (232, 163, 61, 255)  # Markierung wie auf der Website


def zeichnen(n: int = 1024) -> Image.Image:
    s = n / 1024
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # macOS-Raster: 824er Flaeche mit Rand, abgerundet
    r = 100 * s
    d.rounded_rectangle([r, r, n - r, n - r], radius=185 * s, fill=BLAU)
    # Dach
    d.polygon([(512 * s, 250 * s), (790 * s, 500 * s), (234 * s, 500 * s)], fill=HELL)
    # Haus
    d.rectangle([300 * s, 480 * s, 724 * s, 770 * s], fill=HELL)
    # Tuer
    d.rounded_rectangle([462 * s, 600 * s, 562 * s, 770 * s], radius=14 * s, fill=BLAU)
    # zwei Fenster
    d.rectangle([345 * s, 540 * s, 425 * s, 615 * s], fill=BLAU)
    d.rectangle([599 * s, 540 * s, 679 * s, 615 * s], fill=BLAU)
    # Bernstein-Akzent: Schornstein
    d.rectangle([650 * s, 300 * s, 705 * s, 420 * s], fill=BERNSTEIN)
    return img


def main():
    basis = zeichnen(1024)
    tmp = Path(tempfile.mkdtemp())
    iconset = tmp / "Mieterverwaltung.iconset"
    iconset.mkdir()
    for groesse in (16, 32, 128, 256, 512):
        basis.resize((groesse, groesse), Image.LANCZOS).save(iconset / f"icon_{groesse}x{groesse}.png")
        basis.resize((groesse * 2, groesse * 2), Image.LANCZOS).save(iconset / f"icon_{groesse}x{groesse}@2x.png")
    ziel = HIER / "Mieterverwaltung.icns"
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(ziel)], check=True)
    basis.resize((256, 256), Image.LANCZOS).save(HIER / "icon-256.png")
    shutil.rmtree(tmp)
    print(f"Fertig: {ziel}")


if __name__ == "__main__":
    main()
