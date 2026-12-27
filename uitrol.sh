#!/bin/bash
# Zet de nieuwste versie van GitHub live, en zet de vorige terug als de nieuwe niet start.
# Draai dit op de machine met de container:
#   ./uitrol.sh          nieuwste versie live zetten, ook na een wijziging in .env
#   ./uitrol.sh terug    terug naar de versie van voor de laatste uitrol
# .env en data/ blijven ongemoeid. De oude versie draait door tot de nieuwe gebouwd is.
set -uo pipefail

SERVICE=wattwijs
NU_IMAGE=wattwijs-nu:latest          # wat er draaide toen deze uitrol begon
VORIGE_IMAGE=wattwijs-vorige:latest  # van voor de laatste geslaagde uitrol, voor 'terug'
WACHT=${WACHT:-90}  # seconden waarin de app moet starten

# Zonder tijdstempels in de image geeft bouwen zonder wijzigingen steeds hetzelfde image-ID.
export BUILDX_NO_DEFAULT_ATTESTATIONS=1

meld() { printf '%s\n' "$*"; }
stop() { meld "MISLUKT: $*"; exit 1; }

# Vraagt de app in de container zelf, dus poort en BASIC_AUTH maken niet uit.
gezond() {
  docker compose exec -T "$SERVICE" python -c \
    "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=5)" >/dev/null 2>&1
}

wacht_op_app() {
  local einde=$((SECONDS + WACHT))
  while ((SECONDS < einde)); do
    gezond && sleep 3 && gezond && return 0
    sleep 2
  done
  return 1
}

# Alleen ter informatie: een apparaat dat uit staat is geen reden om terug te draaien.
toon_bronnen() {
  docker compose exec -T "$SERVICE" python - <<'PY' 2>/dev/null || meld "Bronnen: niet op te vragen (staat BASIC_AUTH_USER aan?)"
import json, time, urllib.request

for _ in range(10):
    with urllib.request.urlopen("http://127.0.0.1:8000/api/live", timeout=5) as r:
        live = json.load(r)
    bronnen = {k: s for k, s in live["sources"].items() if s["configured"]}
    if all(s["online"] for s in bronnen.values()):
        break
    time.sleep(3)
for naam, s in bronnen.items():
    print(f"  {naam}: {'ok' if s['online'] else 'nog geen gegevens'}{' - ' + str(s['error']) if s['error'] else ''}")
PY
}

# bewaar <container>: geeft de image van de draaiende container een naam, zodat hij niet verdwijnt.
bewaar() {
  docker tag "$(docker inspect -f '{{.Image}}' "$1")" "$NU_IMAGE" 2>/dev/null && return 0
  # Wie los heeft gebouwd zonder wijzigingen, heeft dezelfde inhoud onder een nieuw ID. Het oude ID bestaat
  # dan niet meer. Vergelijk daarom de inhoud, via een tijdelijke container die niet start.
  local proef nu nieuw
  proef=$(docker create "$image") || return 1
  nu=$(docker inspect -f '{{.ImageManifestDescriptor.digest}}' "$1" 2>/dev/null)
  nieuw=$(docker inspect -f '{{.ImageManifestDescriptor.digest}}' "$proef" 2>/dev/null)
  docker rm -v "$proef" >/dev/null
  [ -n "$nu" ] && [ "$nu" = "$nieuw" ] && docker tag "$image" "$NU_IMAGE"
}

# zet_terug <commit> <image>: code en image terug, zonder opnieuw te bouwen.
zet_terug() {
  git reset -q --keep "$1" || return 1
  docker tag "$2" "$image" && docker compose up -d --no-build && wacht_op_app
}

main() {
  cd "$(dirname "$0")" || exit 1
  exec 9<"$PWD" && flock -n 9 || stop "er loopt al een uitrol."
  [ "$(git branch --show-current)" = main ] || stop "deze map staat niet op main."
  [ -z "$(git status --porcelain --untracked-files=no)" ] || stop "er zijn hier bestanden gewijzigd. Kijk met: git status"

  local merk oud nieuw draait
  merk=$(git rev-parse --git-path uitrol-vorige)
  image=$(docker compose config --images "$SERVICE") && [ -n "$image" ] || stop "docker compose geeft geen image."
  oud=$(git rev-parse HEAD)

  if [ "${1:-}" = terug ]; then
    [ -s "$merk" ] || stop "er is geen vorige versie bewaard."
    zet_terug "$(cat "$merk")" "$VORIGE_IMAGE" || stop "de vorige versie start niet. Kijk met: docker compose logs --tail 50"
    rm -f "$merk"
    meld "TERUGGEZET: $(git log -1 --format='%h %s')"
    return
  fi
  [ -z "${1:-}" ] || stop "onbekende opdracht '$1'. Gebruik: ./uitrol.sh of ./uitrol.sh terug"

  git fetch -q origin main || stop "GitHub is niet bereikbaar. Er is niets veranderd."
  nieuw=$(git rev-parse FETCH_HEAD)
  draait=$(docker compose ps -q "$SERVICE")
  if [ -n "$draait" ]; then
    bewaar "$draait" || stop "de draaiende versie is niet te bewaren. Er is niets veranderd."
  fi

  git merge -q --ff-only "$nieuw" || stop "deze map loopt niet gelijk met GitHub. Er is niets veranderd."
  git --no-pager log --format='  %h %s' "$oud..$nieuw"
  meld "Bouwen..."
  if ! docker compose build --quiet; then
    git reset -q --keep "$oud"
    stop "het bouwen lukte niet. De oude versie draait gewoon door."
  fi

  if docker compose up -d && wacht_op_app; then
    # Kijk naar de container, niet naar git: na een losse 'git pull' draait de nieuwe code nog niet.
    if [ "$(docker compose ps -q "$SERVICE")" = "$draait" ]; then
      meld "NIETS NIEUWS: de app was al bij ($(git log -1 --format='%h %s'))."
    else
      [ -z "$draait" ] || { docker tag "$NU_IMAGE" "$VORIGE_IMAGE" && printf '%s\n' "$oud" >"$merk"; }
      meld "GELUKT: $(git log -1 --format='%h %s')"
    fi
    toon_bronnen
    return
  fi

  docker compose logs --tail 40
  [ -n "$draait" ] || stop "de app start niet, en er is geen vorige versie."
  zet_terug "$oud" "$NU_IMAGE" || stop "de nieuwe versie start niet en de oude ook niet. Kijk met: docker compose logs"
  stop "de nieuwe versie start niet. De oude versie draait weer."
}

# Alles staat in main, zodat bash het script al helemaal gelezen heeft als git het bijwerkt.
main "$@"; exit
