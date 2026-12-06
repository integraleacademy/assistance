"""Inspect published CRM message models. Never read recipients or sent messages."""
import html
import re
from collections import Counter

_MARKUP = re.compile(r"<!--.*?-->|<(?:style|script)\b[^>]*>.*?</(?:style|script)>|<[^>]+>", re.I | re.S)
_MONEY = re.compile(r"(?<![\d.,])\b(\d{1,3}(?:[. \xa0\u202f]\d{3})+|\d+)(?:[,.]00)?\s*(?:€|euros?\b|EUR\b)", re.I)
_KEYWORDS = re.compile(r"\b(?:A3P|APR|APS|DESP|VAE|VTC|SSIAP\s*[123]?|SST|BTS|hébergement|dortoir|caution|pack|acompte|solde|CPF|tarif|prix|coût|formation|économie|2026|2027)\b", re.I)


def price_inventory(data):
    """Report only counts, public prices and course/fee categories for the release check."""
    counts = {}
    groups = Counter()
    for channel in ("email", "sms"):
        models = data.get(f"crm_{channel}_templates", [])
        counts[channel] = len(models)
        for model in models:
            title = " ".join(str(model.get(k) or "") for k in ("formation", "nom", "sujet"))
            courses = ",".join(sorted(set(_KEYWORDS.findall(title.casefold()))))
            visible = html.unescape(_MARKUP.sub(" ", title + "\n" + str(model.get("contenu") or "")))
            for match in _MONEY.finditer(visible):
                amount = int(re.sub(r"\D", "", match[1]))
                nearby = _KEYWORDS.findall(visible[max(0, match.start() - 115):match.start()].casefold())[-4:]
                groups[(channel, courses, ",".join(nearby), amount)] += 1
    return counts, sorted((*key, occurrences) for key, occurrences in groups.items())
