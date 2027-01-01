"""
Daily summary bot
-----------------
Once a day (evening) it reads the articles the news bot posted since the last
summary (objavljeno_dnevnik.json), asks a free AI model on GitHub Models to write
a short summary in Bosnian, and posts it to Discord with the list of links.

No extra account or key: inside GitHub Actions the built-in GITHUB_TOKEN can call
GitHub Models when the workflow has `permissions: models: read`.
If the AI call fails, only the list of headlines is posted.
"""

import json
import os
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

WEBHOOK = os.getenv("DISCORD_WEBHOOK", "")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

DNEVNIK_FILE = "objavljeno_dnevnik.json"   # written by zeljo-news-bot.py
STANJE_FILE = "sazetak_stanje.json"        # when the last summary was posted
MODEL = "openai/gpt-4o-mini"               # free on GitHub Models
AI_URL = "https://models.github.ai/inference/chat/completions"
ZONA = ZoneInfo("Europe/Sarajevo")
MAX_CLANAKA = 40                           # keep the AI request small (free-tier token limit)
BOJA = 0x1E5AA8

UPUTA = (
    "Ti si sportski novinar koji piše za navijače FK Željezničar Sarajevo. "
    "Dobit ćeš listu današnjih članaka (naslov, portal, kratak uvod). "
    "Napiši kratak dnevni sažetak na bosanskom jeziku: 3 do 7 tačaka, svaka "
    "tačka jedna ili dvije rečenice, najvažnije vijesti prve. Ako više članaka "
    "govori o istoj temi, spoji ih u jednu tačku. Koristi samo informacije iz "
    "članaka, ništa ne izmišljaj i ne nagađaj. Bez uvoda i zaključka, samo tačke "
    "koje počinju sa '• '."
)


def load(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return default


def ai_summary(clanci: list[dict]) -> str | None:
    """Ask GitHub Models for the summary; None if it is not available."""
    if not GITHUB_TOKEN:
        print("⚠️ Nema GITHUB_TOKEN, sažetak bez AI-ja")
        return None
    lista = "\n".join(
        f"- {c['naslov']} ({c['portal']}): {c.get('uvod', '')[:300]}" for c in clanci
    )
    body = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": UPUTA},
            {"role": "user", "content": "Današnji članci:\n" + lista},
        ],
        "temperature": 0.3,
        "max_tokens": 900,
    }).encode()
    req = Request(AI_URL, data=body, headers={
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        odgovor = json.loads(urlopen(req, timeout=90).read())
        return odgovor["choices"][0]["message"]["content"].strip()
    except HTTPError as e:
        print(f"⚠️ GitHub Models odbio zahtjev ({e.code}): {e.read()[:300]!r}")
    except Exception as e:
        print(f"⚠️ GitHub Models: {e}")
    return None


def post(payload: dict) -> None:
    body = json.dumps({**payload, "username": "Vijesti",
                       "allowed_mentions": {"parse": []}}).encode()
    for _ in range(5):
        req = Request(WEBHOOK, data=body, headers={"Content-Type": "application/json",
                                                   "User-Agent": "vijesti-bot"})
        try:
            urlopen(req, timeout=20)
            time.sleep(1)
            return
        except HTTPError as e:
            if e.code != 429:
                raise
            time.sleep(float(json.loads(e.read() or b"{}").get("retry_after", 2)) + 0.5)
    raise RuntimeError("Discord stalno odbija poruke (429)")


def link_lines(clanci: list[dict]) -> list[str]:
    """'[Naslov](link) · Portal' lines, split into chunks that fit one embed each."""
    dijelovi, trenutni = [], ""
    for c in clanci:
        naslov = c["naslov"].replace("[", "(").replace("]", ")")[:150]
        red = f"[{naslov}]({c['link']}) · {c['portal']}\n"
        if len(trenutni) + len(red) > 3900:
            dijelovi.append(trenutni)
            trenutni = ""
        trenutni += red
    if trenutni:
        dijelovi.append(trenutni)
    return dijelovi


def main() -> None:
    if not WEBHOOK.startswith("https://"):
        raise SystemExit("Nedostaje DISCORD_WEBHOOK (GitHub → Settings → Secrets → Actions).")

    stanje = load(STANJE_FILE, {})
    # sve od zadnjeg sažetka; prvi put: zadnja 24 sata
    od = stanje.get("zadnji", time.time() - 86400)
    clanci = [c for c in load(DNEVNIK_FILE, []) if c.get("vrijeme", 0) > od]
    clanci.sort(key=lambda c: c["vrijeme"])
    danas = datetime.now(ZONA).strftime("%d.%m.%Y.")

    if not clanci:
        print("Danas nije objavljen nijedan članak, sažetak se ne šalje")
    else:
        sazetak = ai_summary(clanci[-MAX_CLANAKA:])
        embeds = []
        opis = sazetak or "Današnje vijesti o Želji:"
        embeds.append({
            "title": f"📋 Željo danas, {danas}",
            "description": opis[:4096],
            "color": BOJA,
            "footer": {"text": f"{len(clanci)} članaka"
                               + (" · sažetak napisao AI, provjeri u člancima" if sazetak else "")},
        })
        for dio in link_lines(clanci):
            embeds.append({"description": dio, "color": BOJA})
        # Discord: najviše 10 kartica po poruci i 6000 znakova ukupno, pa šaljemo po jednu
        for embed in embeds:
            post({"embeds": [embed]})
        print(f"Sažetak poslan: {len(clanci)} članaka, AI: {'da' if sazetak else 'ne'}")

    stanje["zadnji"] = time.time()
    with open(STANJE_FILE, "w", encoding="utf-8") as f:
        json.dump(stanje, f)


if __name__ == "__main__":
    main()
