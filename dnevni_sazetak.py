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
PROBA = os.getenv("PROBA", "") == "true"   # test: print to the log instead of Discord, keep state
ZONA = ZoneInfo("Europe/Sarajevo")
MAX_CLANAKA = 40                           # keep the AI request small (free-tier token limit)
BOJA = 0x1E5AA8

UPUTA = (
    "Ti si sportski novinar koji piše za navijače FK Željezničar Sarajevo. "
    "Dobit ćeš numerisanu listu današnjih članaka (broj, naslov, portal, kratak uvod). "
    "Više portala često piše o istoj vijesti. Uradi dvije stvari:\n"
    "1) Grupiši članke po vijesti: članci o istom događaju idu u istu grupu. "
    "Svaka grupa dobije kratak naslov na bosanskom (do 8 riječi). Članak koji nema "
    "para je sam u svojoj grupi. Svaki broj članka mora biti u tačno jednoj grupi. "
    "Grupe poredaj po važnosti, najvažnija prva.\n"
    "2) Napiši dnevni sažetak: 3 do 7 tačaka, svaka jedna ili dvije rečenice, "
    "najvažnije prve, jedna tačka po vijesti.\n"
    "Koristi samo informacije iz članaka, ništa ne izmišljaj i ne nagađaj. "
    "Različite vijesti (npr. isti igrač, ali druga tema) ne spajaj.\n"
    "Odgovori samo JSON objektom ovog oblika: "
    '{"tacke": ["...", "..."], "grupe": [{"naslov": "...", "clanci": [1, 4]}]}'
)

def load(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return default


def ai_summary(clanci: list[dict]) -> dict | None:
    """Ask GitHub Models for bullet points and story groups; None if not available.
    Returns {"tacke": [str], "grupe": [{"naslov": str, "clanci": [0-based indexes]}]}."""
    if not GITHUB_TOKEN:
        print("⚠️ Nema GITHUB_TOKEN, sažetak bez AI-ja")
        return None
    lista = "\n".join(
        f"[{i}] {c['naslov']} ({c['portal']}): {c.get('uvod', '')[:300]}"
        for i, c in enumerate(clanci, 1)
    )
    body = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": UPUTA},
            {"role": "user", "content": "Današnji članci:\n" + lista},
        ],
        "temperature": 0.2,
        "max_tokens": 1500,
        "response_format": {"type": "json_object"},
    }).encode()
    sadrzaj = None
    for pokusaj in range(1, 4):
        req = Request(AI_URL, data=body, headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "zeljo-news-bot",
        })
        sirovo = b""
        try:
            with urlopen(req, timeout=90) as resp:
                sirovo = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    import gzip
                    sirovo = gzip.decompress(sirovo)
                status = resp.status
            odgovor = json.loads(sirovo)
            sadrzaj = odgovor["choices"][0]["message"]["content"].strip()
            break
        except HTTPError as e:
            print(f"⚠️ GitHub Models odbio zahtjev ({e.code}), pokušaj {pokusaj}: {e.read()[:500]!r}")
            if e.code not in (429, 500, 502, 503, 504):
                return None
        except Exception as e:
            print(f"⚠️ GitHub Models, pokušaj {pokusaj}: {e} | odgovor: {sirovo[:500]!r}")
        time.sleep(10 * pokusaj)
    if sadrzaj is None:
        return None
    try:
        podaci = json.loads(sadrzaj.removeprefix("```json").removesuffix("```").strip())
    except json.JSONDecodeError:
        print("⚠️ AI nije vratio ispravan JSON, koristi se samo tekst")
        return {"tacke": [sadrzaj], "grupe": []}
    tacke = [str(t).strip().removeprefix("•").strip() for t in podaci.get("tacke", []) if str(t).strip()]
    # provjeri grupe: samo postojeći brojevi, svaki članak u jednoj grupi
    grupe, iskoristeni = [], set()
    for g in podaci.get("grupe", []):
        brojevi = []
        for b in g.get("clanci", []):
            try:
                idx = int(b) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(clanci) and idx not in iskoristeni:
                brojevi.append(idx)
                iskoristeni.add(idx)
        if brojevi:
            naslov = str(g.get("naslov") or clanci[brojevi[0]]["naslov"]).strip()
            grupe.append({"naslov": naslov, "clanci": brojevi})
    # članci koje AI nije stavio ni u jednu grupu idu svaki u svoju
    for idx in range(len(clanci)):
        if idx not in iskoristeni:
            grupe.append({"naslov": clanci[idx]["naslov"], "clanci": [idx]})
    return {"tacke": tacke, "grupe": grupe}

def post(payload: dict) -> None:
    if PROBA:
        print("PROBA, poruka bi bila:\n" + json.dumps(payload, ensure_ascii=False, indent=1))
        return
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


def link_chunks(blokovi: list[str]) -> list[str]:
    """Join text blocks into chunks that fit one Discord embed each."""
    dijelovi, trenutni = [], ""
    for blok in blokovi:
        if trenutni and len(trenutni) + len(blok) > 3900:
            dijelovi.append(trenutni)
            trenutni = ""
        trenutni += blok
    if trenutni:
        dijelovi.append(trenutni)
    return dijelovi


def md(text: str) -> str:
    return text.replace("[", "(").replace("]", ")").replace("*", "")


def flat_blocks(clanci: list[dict]) -> list[str]:
    """'[Naslov](link) · Portal' per article (when there are no AI groups)."""
    return [f"[{md(c['naslov'])[:150]}]({c['link']}) · {c['portal']}\n" for c in clanci]


def group_blocks(clanci: list[dict], grupe: list[dict]) -> list[str]:
    """One block per story: title, number of portals, portal names as links."""
    blokovi = []
    for g in grupe:
        clanovi = [clanci[i] for i in g["clanci"]]
        if len(clanovi) == 1:
            c = clanovi[0]
            blokovi.append(f"**{md(g['naslov'])[:150]}**\n[{c['portal']}]({c['link']})\n\n")
            continue
        portali = len({c["portal"] for c in clanovi})
        oznaka = f"{portali} portala" if portali > 1 else f"{len(clanovi)} članka"
        linkovi = " · ".join(f"[{c['portal']}]({c['link']})" for c in clanovi)
        blokovi.append(f"**{md(g['naslov'])[:150]}** ({oznaka})\n{linkovi}\n\n")
    return blokovi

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
        za_ai = clanci[-MAX_CLANAKA:]
        starije = clanci[:-MAX_CLANAKA] if len(clanci) > MAX_CLANAKA else []
        ai = ai_summary(za_ai)
        tacke = ai["tacke"] if ai else []
        sazetak = "\n".join(f"• {t}" for t in tacke)
        embeds = [{
            "title": f"📋 Željo danas, {danas}",
            "description": (sazetak or "Današnje vijesti o Želji:")[:4096],
            "color": BOJA,
            "footer": {"text": f"{len(clanci)} članaka"
                               + (" · sažetak napisao AI, provjeri u člancima" if sazetak else "")},
        }]
        if ai and ai["grupe"]:
            blokovi = group_blocks(za_ai, ai["grupe"]) + flat_blocks(starije)
        else:
            blokovi = flat_blocks(clanci)
        for dio in link_chunks(blokovi):
            embeds.append({"description": dio, "color": BOJA})
        # Discord: najviše 6000 znakova po poruci, pa šaljemo karticu po karticu
        for embed in embeds:
            post({"embeds": [embed]})
        grupa = len(ai["grupe"]) if ai and ai["grupe"] else 0
        print(f"Sažetak poslan: {len(clanci)} članaka, {grupa} vijesti, AI: {'da' if sazetak else 'ne'}")

    if PROBA:
        print("PROBA: vrijeme zadnjeg sažetka se ne mijenja")
        return
    stanje["zadnji"] = time.time()
    with open(STANJE_FILE, "w", encoding="utf-8") as f:
        json.dump(stanje, f)


if __name__ == "__main__":
    main()
