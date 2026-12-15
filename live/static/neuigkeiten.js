/* Popup „Neu in …“ ohne Framework. Kein innerHTML (Texte sind reiner Text), kein <style> (läuft unter strenger CSP).
   zeigeNeuigkeiten({ app: 'Meine App', eintraege: [{version, titel, text}], seite: '/neuigkeiten',
                      gesehen: version => fetch('/api/neuigkeiten/gesehen', {...}) })
   `oeffnen` (optional) = Funktion statt Seitenwechsel, `links` = Abstand von links, damit die Seitenleiste frei bleibt.
   `eintraege` = nur die ungelesenen mit popup: true, neueste zuerst. Leere Liste: es passiert nichts. */
function zeigeNeuigkeiten({ app, eintraege, seite, gesehen, oeffnen, links = 20, farbe = '#0071E3' }) {
    if (!eintraege || !eintraege.length || document.getElementById('neuigkeiten-popup')) return;
    const el = (tag, css, text) => {
        const e = document.createElement(tag);
        e.style.cssText = css;
        if (text) e.textContent = text;
        return e;
    };
    // Handy: oben, damit es auch bei überbreiten Seiten sichtbar ist
    const platz = window.matchMedia('(max-width: 640px)').matches ? 'left:16px;top:16px;' : 'left:' + links + 'px;bottom:20px;';
    const box = el('section', 'position:fixed;' + platz + 'z-index:9000;box-sizing:border-box;width:min(360px,calc(100vw - 32px));'
        + 'max-height:calc(100vh - 40px);overflow-y:auto;background:#fff;color:#1d1d1f;border:1px solid #d2d2d7;border-radius:16px;'
        + 'box-shadow:0 12px 40px rgba(0,0,0,.22);padding:16px 18px;font-size:14px;line-height:1.45');
    box.id = 'neuigkeiten-popup';
    box.className = 'no-print';
    box.setAttribute('aria-label', 'Was ist neu');
    box.append(el('div', 'font-size:12px;font-weight:600;margin-bottom:8px;color:' + farbe, 'Neu in ' + app));
    const einer = eintraege.length === 1;
    eintraege.slice(0, 3).forEach(e => {
        box.append(el('div', 'font-size:15px;font-weight:600;margin-bottom:6px', e.titel));
        if (einer) box.append(el('div', 'color:#6e6e73', e.text));
    });
    if (eintraege.length > 3) box.append(el('div', 'color:#6e6e73', 'und ' + (eintraege.length - 3) + ' weitere'));
    const zeile = el('div', 'display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:12px');
    const link = el('a', 'color:' + farbe, einer ? 'Alle Änderungen' : 'Was ist neu?');
    link.href = seite;
    if (oeffnen) link.addEventListener('click', ev => { ev.preventDefault(); box.remove(); oeffnen(); });
    const knopf = el('button', 'border:0;border-radius:980px;padding:7px 16px;color:#fff;font:inherit;font-weight:600;cursor:pointer;background:' + farbe, 'Verstanden');
    knopf.type = 'button';
    knopf.addEventListener('click', () => {
        box.remove();
        Promise.resolve(gesehen(eintraege[0].version)).catch(() => {}); // scheitert es, kommt der Hinweis beim nächsten Laden wieder
    });
    zeile.append(link, knopf);
    box.append(zeile);
    document.body.append(box);
}
