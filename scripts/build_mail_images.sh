#!/usr/bin/env bash
# Rebuild only when the email artwork changes. Run from the CRM root with
# the path to integraleacademyofficiel/public/images as the first argument.
# Current artwork comes from 72df6051ba67a2bbd71bfb54ec087141eeb48c7f
# with the training covers pinned by templates/emails/training/layout.html
# (df275ac017f9b3fe594354f5a38e978ca212f0dd, except SSIAP 3).
set -euo pipefail
site=${1:?Path to the website public/images directory required}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
magick static/logo.png -thumbnail 296x296 -strip -colors 256 "PNG8:$tmp/academy.png"
magick "$site/logo.png" -thumbnail 300x90 -strip -colors 256 "$tmp/wordmark.png"
for name in aurelie cassandre; do
    sed -n 's|.*data:image/webp;base64,\([^"]*\)".*|\1|p' "static/images/assistance/$name.svg" |
        base64 --decode | magick webp:- -thumbnail 160x160 -strip "$tmp/$name.png"
done
badge() {
    inkscape "$site/$1.svg" -w "$3" --export-type=png -o - |
        magick png:- -strip -colors 128 "$tmp/$2.png"
}
badge financements/identite-numerique-la-poste identite 400
badge mon-compte-formation cpf 290
# Match the 660x212 frame and keep faces inside the crop in clients without object-fit.
cover() {
    magick "$site/$1.webp" -thumbnail '825x265^' -gravity North \
        -crop "825x265+0+%[fx:round((h-265)*$3/100)]" +repage -strip -quality 83 "$tmp/$2.jpg"
}
cover a3p/manuel/protection a3p 21
cover aps/manuel/equipe aps 22
cover desp/manuel/pilotage desp 35
cover desp/manuel/direction vae 20
cover ssiap-1/manuel/prevention ssiap1 11
cover ssiap-3/chef-service ssiap3 24
cover vtc/manuel/accueil vtc 16
# Store the payloads in the format expected by Brevo. SMTP uses the same bytes.
python - "$tmp" <<'PY'
import base64, json, sys
from pathlib import Path
images = {p.name: base64.b64encode(p.read_bytes()).decode('ascii')
          for p in sorted(Path(sys.argv[1]).iterdir())}
Path("crm_mail_images.json").write_text(json.dumps(images, indent=2) + "\n", encoding="ascii")
PY
