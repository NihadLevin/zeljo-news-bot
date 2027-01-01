"""
Daily summary bot
-----------------
Once a day (evening) it reads the articles the news bot posted since the last
summary (objavljeno_dnevnik.json), asks Google Gemini (free tier, API key in the
GEMINI_API_KEY secret) to write a short summary in Bosnian and to group articles
about the same story, and posts it to Discord with the links grouped by story.
Without a key, or if Gemini fails, only the list of links is posted.
"""

import json
import os
import re
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

WEBHOOK = os.getenv("DISCORD_WEBHOOK", "")
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "")   # optional override, e.g. gemini-2.5-flash

DNEVNIK_FILE = "objavljeno_dnevnik.json"   # written by zeljo-news-bot.py
STANJE_FILE = "sazetak_stanje.json"        # when the last summary was posted
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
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


def gemini_request(path: str, body: dict | None = None) -> dict:
    req = Request(f"{GEMINI_API}/{path}", data=json.dumps(body).encode() if body else None,
                  headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"})
    with urlopen(req, timeout=90) as resp:
        return json.loads(resp.read())


def gemini_models() -> list[str]:
    """Flash models that can write text, newest first (non-lite before lite, stable before preview)."""
    if GEMINI_MODEL:
        return [GEMINI_MODEL.removeprefix("models/")]
    try:
        modeli = gemini_request("models?pageSize=200").get("models", [])
    except Exception as e:
        print(f"⚠️ Gemini lista modela: {e}")
        return ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
    imena = []
    for m in modeli:
        ime = m.get("name", "").removeprefix("models/")
        if "generateContent" not in m.get("supportedGenerationMethods", []) or "flash" not in ime:
            continue
        if any(x in ime for x in ("image", "tts", "audio", "live", "thinking", "embedding")):
            continue
        imena.append(ime)

    def kljuc(ime: str):
        broj = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", ime)[:1]] or [0.0]
        return ("lite" in ime, "preview" in ime or "exp" in ime, -broj[0], ime)

    return sorted(imena, key=kljuc)[:4]


def ai_summary(clanci: list[dict]) -> dict | None:
    """Ask Gemini for bullet points and story groups; None if not available.
    Returns {"tacke": [str], "grupe": [{"naslov": str, "clanci": [0-based indexes]}]}."""
    if not GEMINI_KEY:
        print("ℹ️ Nema GEMINI_API_KEY, šalje se samo lista članaka")
        return None
    lista = "\n".join(
        f"[{i}] {c['naslov']} ({c['portal']}): {c.get('uvod', '')[:300]}"
        for i, c in enumerate(clanci, 1)
    )
    body = {
        "systemInstruction": {"parts": [{"text": UPUTA}]},
        "contents": [{"role": "user", "parts": [{"text": "Današnji članci:\n" + lista}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2000,
                             "responseMimeType": "application/json"},
    }
    sadrzaj = None
    for model in gemini_models():
        try:
            odgovor = gemini_request(f"models/{model}:generateContent", body)
            dijelovi = odgovor["candidates"][0]["content"]["parts"]
            sadrzaj = "".join(d.get("text", "") for d in dijelovi).strip()
            print(f"Gemini model: {model}")
            break
        except HTTPError as e:
            print(f"⚠️ Gemini {model} odbio zahtjev ({e.code}): {e.read()[:300]!r}")
        except Exception as e:
            print(f"⚠️ Gemini {model}: {e}")
    if not sadrzaj:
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
