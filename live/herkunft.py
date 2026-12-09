"""Schutz gegen DNS-Rebinding und CSRF (Sicherheitsaudit 2026-10-08).

Im lokalen Modus (LOCAL_ONLY) gibt es keinen Login. Ohne diese Pruefung kann jede
im Browser geoeffnete Webseite
  * per DNS-Rebinding (ihr Name zeigt ploetzlich auf 127.0.0.1) alle Seiten LESEN und
  * per Formular-POST an http://127.0.0.1:<port>/... Daten AENDERN oder LOESCHEN.

Darum:
  1. Host-Header: lokal nur localhost/127.0.0.1/::1. Sonst nur IP-Adressen (Rebinding
     braucht einen Namen), *.ts.net (Tailscale), *.local (Bonjour) und ausdruecklich erlaubte Namen.
  2. Schreibende Anfragen (alles ausser GET/HEAD/OPTIONS): Origin bzw. Referer muss
     denselben Host haben wie die Anfrage. Fehlen beide, ist es kein Browser-Formular
     einer fremden Seite (Browser schicken bei POST immer Origin) und wird zugelassen.

Identische Datei im privaten Tool und im Produkt (Mieterverwaltung_Demo/live).
"""
import ipaddress
import os
from urllib.parse import urlsplit

from flask import abort, request

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
SICHER = {"GET", "HEAD", "OPTIONS"}


def _hostname(host):
    """'Name:Port' / '[::1]:5051' -> 'name' bzw. '::1' (klein, ohne Port)."""
    host = (host or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


def _ist_ip(name):
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def host_erlaubt(host, local_only, extra=()):
    name = _hostname(host)
    if not name:
        return False
    if name in LOOPBACK:
        return True
    if local_only:
        return False
    return _ist_ip(name) or name.endswith((".ts.net", ".local")) or name in extra


def herkunft_ok(methode, host, origin, referer):
    if methode.upper() in SICHER:
        return True
    quelle = origin or referer
    if not quelle:
        return True
    if quelle == "null":
        return False
    teile = urlsplit(quelle)
    return bool(teile.netloc) and teile.netloc.lower() == (host or "").lower()


def einbauen(app, local_only, extra_hosts=()):
    """Als ERSTEN before_request-Handler registrieren (direkt nach app = Flask(...))."""
    extra = {h.strip().lower() for h in extra_hosts if h.strip()}
    extra |= {h.strip().lower() for h in os.environ.get("MIETVERWALTUNG_HOSTS", "").split(",") if h.strip()}

    @app.before_request
    def _herkunft_pruefen():
        if not host_erlaubt(request.host, local_only, extra):
            abort(421)
        if not herkunft_ok(request.method, request.host,
                           request.headers.get("Origin"), request.headers.get("Referer")):
            abort(403)
        return None

    @app.after_request
    def _rahmen_verbieten(resp):
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        return resp
