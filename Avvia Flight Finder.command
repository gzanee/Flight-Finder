#!/bin/bash
# Doppio clic dal Finder: avvia il portale e lo apre nel browser.
# Chiudi questa finestra del Terminale (o premi Ctrl+C) per fermarlo.

cd "$(dirname "$(readlink -f "$0" 2>/dev/null || echo "$0")")" || exit 1

PORT="${PORT:-$(grep -E '^PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2)}"
PORT="${PORT:-5001}"
URL="http://localhost:${PORT}/"

# Già in esecuzione? Apri solo il browser.
if curl -fs "${URL}api/health" >/dev/null 2>&1; then
  echo "Il portale è già attivo su ${URL}"
  open "$URL"
  exit 0
fi

# Primo avvio: crea l'ambiente e installa le dipendenze.
if [ ! -x .venv/bin/python ]; then
  echo "Preparo l'ambiente Python (solo la prima volta)..."
  python3 -m venv .venv || { echo "python3 non trovato"; read -r; exit 1; }
  .venv/bin/pip install -q -r requirements.txt || { echo "Installazione fallita"; read -r; exit 1; }
fi

# Design system Contrail (pacchetto privato su GitHub Packages): il token
# arriva dal login della GitHub CLI solo per questo comando, mai in un file.
# Si installa al primo avvio e ogni volta che la versione in node_modules non
# è quella fissata in package-lock.json (per esempio dopo un git pull).
contrail_version() {
  .venv/bin/python - "$1" <<'PY' 2>/dev/null
import json, sys
data = json.load(open(sys.argv[1]))
print(data["packages"]["node_modules/@contrail/web"]["version"] if "packages" in data else data["version"])
PY
}
WANTED="$(contrail_version package-lock.json)"
INSTALLED="$(contrail_version node_modules/@contrail/web/package.json)"
if [ ! -f node_modules/@contrail/web/dist/contrail.css ] || [ -z "$WANTED" ] || [ "$INSTALLED" != "$WANTED" ]; then
  if [ -n "$INSTALLED" ]; then
    echo "Aggiorno il design system Contrail da ${INSTALLED} a ${WANTED:-quella del package-lock}..."
  else
    echo "Installo il design system Contrail ${WANTED}..."
  fi
  command -v npm >/dev/null || { echo "npm non trovato: installa Node.js"; read -r; exit 1; }
  TOKEN="$(gh auth token 2>/dev/null)" || { echo "Accedi prima con: gh auth login"; read -r; exit 1; }
  NODE_AUTH_TOKEN="$TOKEN" npm ci --no-audit --no-fund || { echo "Installazione di Contrail fallita"; read -r; exit 1; }
  INSTALLED="$(contrail_version node_modules/@contrail/web/package.json)"
  [ -n "$WANTED" ] && [ "$INSTALLED" = "$WANTED" ] || { echo "Contrail installato (${INSTALLED:-nessuno}) diverso da package-lock.json (${WANTED:-illeggibile})"; read -r; exit 1; }
fi

# Apri il browser appena il server risponde.
(
  for _ in $(seq 1 60); do
    if curl -fs "${URL}api/health" >/dev/null 2>&1; then open "$URL"; exit 0; fi
    sleep 0.5
  done
) &

echo "Avvio Flight Finder su ${URL} — chiudi questa finestra per fermarlo."
PORT="$PORT" exec .venv/bin/python app.py
