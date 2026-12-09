#!/bin/bash
# Doppelklick-Wrapper fuer das Testnetz. Laeuft alle Pruefungen und haelt das
# Fenster offen. Vor jedem Deploy ausfuehren.
cd "$(dirname "$0")"
python3 verify.py
code=$?
echo ""
if [ $code -eq 0 ]; then
  echo "✅ Alles gruen — Deploy kann raus."
else
  echo "❌ Fehlgeschlagen — NICHT deployen, erst oben die Punkte fixen."
fi
echo ""
# Nur im interaktiven Terminal auf eine Taste warten; sonst (CI/verify-auto)
# wuerde der read-Fehlschlag faelschlich zum Exit-Code 1 des ganzen Skripts.
[ -t 0 ] && read -n 1 -s -r -p "Taste zum Schließen…"
exit $code
