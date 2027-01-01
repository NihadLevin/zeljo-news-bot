"""
One-off: fill objavljeno_dnevnik.json with today's Željo articles that were posted
before the log existed. Uses the links in vijesti_vidjene.json seen since midnight,
opens each one and applies the same rules as the news bot. Posts nothing to Discord.
"""

import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html import unescape
from zoneinfo import ZoneInfo

spec = importlib.util.spec_from_file_location("bot", "zeljo-news-bot.py")
bot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bot)

ponoc = datetime.now(ZoneInfo("Europe/Sarajevo")).replace(
    hour=0, minute=0, second=0, microsecond=0).timestamp()

# domain -> (portal name, rule) from the bot's own source list
izvori = {}
for i in bot.IZVORI:
    url = next(i[k] for k in ("rss", "stranica", "sajt", "pretraga") if k in i)
    dom = bot.domain(url)
    izvori.setdefault(dom, (i["naziv"], i.get("sve", False), i.get("strogo", False)))


def izvor_za(link: str):
    dom = bot.domain(link)
    for d, v in izvori.items():
        if dom == d or dom.endswith("." + d) or d.endswith("." + dom):
            return v
    return None


seen = json.load(open(bot.SEEN_FILE, encoding="utf-8"))
linkovi = [(k, t) for k, t in seen.items() if t >= ponoc and k.startswith("http")]
print(f"Linkova viđenih danas: {len(linkovi)}")


def provjeri(par):
    link, t = par
    izvor = izvor_za(link)
    if not izvor:
        return None
    naziv, sve, strogo = izvor
    try:
        html = bot.get_html(link)
    except Exception:
        return None
    naslov = None
    for pattern in bot.TITLE_PATTERNS:
        m = pattern.search(html)
        if m and m.group(1).strip():
            naslov = unescape(m.group(1)).strip()
            break
    if not naslov:
        return None
    # samo članci objavljeni danas (stranice kategorija nude i starije članke,
    # koje bot vidi, ali ne objavljuje); bez datuma = preskoči
    objavljen = None
    for pattern in bot.DATUM:
        m = pattern.search(html)
        if m and (ts := bot.parse_date(m.group(1))):
            objavljen = ts
            break
    if objavljen and objavljen < ponoc:
        return None
    tekst = bot.article_text(html)
    zaglavlje = f"{naslov} {link}"
    if sve:
        ok = True
    elif strogo:
        ok = bot.matches_strict(zaglavlje + " " + tekst)
    else:
        ok = bot.matches(zaglavlje) or bot.mentions(tekst) >= bot.TEKST_MIN_SPOMINJANJA
    if not ok:
        return None
    if not objavljen and not (sve or (bot.matches_strict if strogo else bot.matches)(zaglavlje)):
        return None  # bez datuma: samo ako se Željo spominje u naslovu/linku
    return {"naslov": naslov, "link": link, "portal": naziv, "vrijeme": t,
            "uvod": " ".join(tekst.split())[:400], "popunjeno": True,
            "bez_datuma": not objavljen}


with ThreadPoolExecutor(max_workers=16) as pool:
    nadjeni = [r for r in pool.map(provjeri, linkovi) if r]

try:
    dnevnik = json.load(open(bot.DNEVNIK_FILE, encoding="utf-8"))
except (FileNotFoundError, json.JSONDecodeError):
    dnevnik = []
dnevnik = [d for d in dnevnik if "link" in d]
# prethodno popunjavanje (bez provjere datuma) se briše i radi ponovo;
# prvi pokušaj nije imao oznaku, pa se briše sve što je starije od uvođenja dnevnika
UVEDEN = datetime(2027, 1, 1, 14, 12, tzinfo=ZoneInfo("Europe/Sarajevo")).timestamp()
dnevnik = [d for d in dnevnik if not d.get("popunjeno") and d.get("vrijeme", 0) >= UVEDEN]
postojeci = {bot.clean_url(d["link"]) for d in dnevnik}
novi = [n for n in nadjeni if bot.clean_url(n["link"]) not in postojeci]
dnevnik += novi
dnevnik.sort(key=lambda d: d["vrijeme"])
json.dump(dnevnik, open(bot.DNEVNIK_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=0)

# večernji sažetak neka obuhvati cijeli današnji dan
json.dump({"zadnji": ponoc}, open("sazetak_stanje.json", "w", encoding="utf-8"))

print(f"Dodano u dnevnik: {len(novi)}")
for n in novi:
    print(f"  {'(bez datuma) ' if n.get('bez_datuma') else ''}{n['portal']}: {n['naslov']} | {n['link']}")
