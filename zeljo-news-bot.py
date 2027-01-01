"""
Objavljuje nove članke s lokalnih portala u Discord kanal preko webhooka.

Pokreće se jednom (GitHub Actions ga pokreće svakih 15 minuta):
provjeri izvore, objavi nove članke koji spominju ključne riječi i završi.
Objavljeni članci se pamte u vijesti_vidjene.json.
"""

import calendar
import json
import os
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote_plus, urljoin, urlsplit
from urllib.request import Request, urlopen

import feedparser

# ---------- podešavanja ----------

WEBHOOK = os.getenv("DISCORD_WEBHOOK", "")  # postavlja se u GitHub Secrets

# "sve": True znači da se objavljuje svaki članak, bez filtera ključnih riječi.
SPORTDC_UZORAK = r"^https://(www\.)?sportdc\.net/vest/\d+-[a-z0-9-]+$"
OSL_UZORAK = r"^https://www\.oslobodjenje\.ba/sport/fudbal/[a-z0-9-]+/[a-z0-9-]+$"

IZVORI = [
    # RSS
    {"naziv": "Klix.ba", "rss": "https://www.klix.ba/rss"},
    # i stranica Nogomet: na busy danima članak brzo ispadne iz RSS-a (Klix objavljuje puno)
    {"naziv": "Klix.ba", "stranica": "https://www.klix.ba/sport/nogomet",
     "uzorak": r"^https://www\.klix\.ba/sport/nogomet/[a-z0-9-]+/\d+$"},
    # BosnaInfo: sport.bosnainfo.ba nema RSS za fudbal, čita se stranica Fudbal;
    # članak je sport.bosnainfo.ba/fudbal/<naslov>/ (bočne trake imaju i druge sportove)
    {"naziv": "BosnaInfo", "stranica": "https://sport.bosnainfo.ba/fudbal/",
     "uzorak": r"^https://sport\.bosnainfo\.ba/fudbal/[a-z0-9-]+$"},
    # Vijesti.ba nema RSS za fudbal: čita se stranica kategorije Fudbal;
    # članak je vijesti.ba/clanak/<broj>/<naslov>
    {"naziv": "Vijesti.ba", "stranica": "https://www.vijesti.ba/kategorija/fudbal",
     "uzorak": r"^https://www\.vijesti\.ba/clanak/\d+/[a-z0-9-]+$"},
    # Fokus.ba: samo RSS rubrike Fudbal (u RSS-u je samo kratak uvod, pa bot otvara članke)
    {"naziv": "Fokus.ba", "rss": "https://www.fokus.ba/sport/fudbal/feed/", "otvori": True},
    {"naziv": "Jabuka.tv", "rss": "https://www.jabuka.tv/sport/feed", "otvori": True},
    # SportDC u RSS-u daje samo kratak uvod, pa bot otvara nove članke da pročita tekst.
    # Pokriva i niže lige (Željezničar Banja Luka i drugi), pa za njega važi
    # strože pravilo: samo "Željezničar" nije dovoljno (vidi STROGE_RIJECI)
    {"naziv": "SportDC", "rss": "https://www.sportdc.net/rss", "otvori": True, "strogo": True},
    # i stranice kategorija (nemaju RSS); isto strogo pravilo; članak je sportdc.net/vest/<broj>-<naslov>
    {"naziv": "SportDC", "stranica": "https://www.sportdc.net/news/128-fudbal-premijer-liga-bih", "strogo": True,
     "uzorak": SPORTDC_UZORAK},
    {"naziv": "SportDC", "stranica": "https://www.sportdc.net/news/127-fudbal-prva-liga-rs", "strogo": True,
     "uzorak": SPORTDC_UZORAK},
    {"naziv": "SportDC", "stranica": "https://www.sportdc.net/news/181-fudbal-prelazni-rok", "strogo": True,
     "uzorak": SPORTDC_UZORAK},
    {"naziv": "SportDC", "stranica": "https://www.sportdc.net/news/129-fudbal-lige-federacije", "strogo": True,
     "uzorak": SPORTDC_UZORAK},
    {"naziv": "SportDC", "stranica": "https://www.sportdc.net/news/134-fudbal-ostalo-bih", "strogo": True,
     "uzorak": SPORTDC_UZORAK},
    # N1: samo RSS rubrike Nogomet (ne cijeli portal). U RSS-u je samo kratak uvod,
    # pa bot otvara nove članke da pročita cijeli tekst
    {"naziv": "N1 BiH", "rss": "https://n1info.ba/sport/nogomet/feed/", "otvori": True},
    {"naziv": "FK Željezničar", "rss": "https://fkzeljeznicar.ba/feed/", "sve": True},
    # navijačka grupa The Maniacs: sve njihove objave su o Želji, pa se objavljuje sve
    {"naziv": "The Maniacs", "rss": "https://themaniacs.org/feed/", "sve": True},
    # Reprezentacija.ba i MeridianSport.ba: RSS samo za domaći fudbal (ne cijeli portal)
    {"naziv": "Reprezentacija.ba", "rss": "https://reprezentacija.ba/rubrika/domaci-fudbal/feed", "otvori": True},
    {"naziv": "MeridianSport.ba", "rss": "https://meridiansport.ba/fudbal/premijer-liga-bih/rss", "otvori": True},
    {"naziv": "MeridianSport.ba", "rss": "https://meridiansport.ba/fudbal/federacija-bih/rss", "otvori": True},
    {"naziv": "MeridianSport.ba", "rss": "https://meridiansport.ba/fudbal/republika-srpska/rss", "otvori": True},
    # Oslobođenje: čitaju se stranice kategorija domaćeg fudbala; članak je
    # .../sport/fudbal/<kategorija>/<naslov-clanka>/
    {"naziv": "Oslobođenje", "stranica": "https://www.oslobodjenje.ba/sport/fudbal/wwin-liga-bih/", "uzorak": OSL_UZORAK},
    {"naziv": "Oslobođenje", "stranica": "https://www.oslobodjenje.ba/sport/fudbal/kup-bih/", "uzorak": OSL_UZORAK},
    {"naziv": "Oslobođenje", "stranica": "https://www.oslobodjenje.ba/sport/fudbal/nize-lige-bih/", "uzorak": OSL_UZORAK},
    {"naziv": "Oslobođenje", "stranica": "https://www.oslobodjenje.ba/sport/fudbal/omladinski-fudbal/", "uzorak": OSL_UZORAK},
    {"naziv": "Oslobođenje", "stranica": "https://www.oslobodjenje.ba/sport/fudbal/ostalo/", "uzorak": OSL_UZORAK},
    {"naziv": "Oslobođenje", "stranica": "https://www.oslobodjenje.ba/sport/fudbal/futsal/", "uzorak": OSL_UZORAK},
    # SportBC.ba: RSS samo za kategorije domaćeg fudbala
    {"naziv": "SportBC.ba", "rss": "https://sportbc.ba/c/premijer-liga-bih/feed/", "otvori": True},
    {"naziv": "SportBC.ba", "rss": "https://sportbc.ba/c/fudbal/kup-bih/feed", "otvori": True},
    {"naziv": "SportBC.ba", "rss": "https://sportbc.ba/c/fudbal/prva-liga-fbih/feed/", "otvori": True},
    {"naziv": "SportBC.ba", "rss": "https://sportbc.ba/c/fudbal/ostale-bh-lige/feed/", "otvori": True},
    # SportskeVijesti.com: RSS kategorije BH nogomet (daje cijeli tekst članka)
    {"naziv": "SportskeVijesti.com", "rss": "https://sportskevijesti.com/category/nogomet/bh-nogomet/feed/"},
    # SOP.ba: RSS kategorije Fudbal (daje cijeli tekst članka)
    {"naziv": "SOP.ba", "rss": "https://sop.ba/kategorija/sport/fudbal/feed/"},
    # SportskiPuls.ba: RSS samo za kategorije domaćeg nogometa
    {"naziv": "SportskiPuls.ba", "rss": "https://sportskipuls.ba/kategorija/nogomet/wwin-liga/feed/", "otvori": True},
    {"naziv": "SportskiPuls.ba", "rss": "https://sportskipuls.ba/kategorija/nogomet/kup-bih/feed/", "otvori": True},
    {"naziv": "SportskiPuls.ba", "rss": "https://sportskipuls.ba/kategorija/nogomet/1-liga-fbih/feed/", "otvori": True},
    {"naziv": "SportskiPuls.ba", "rss": "https://sportskipuls.ba/kategorija/nogomet/1-liga-rs/feed/", "otvori": True},
    # Sport.ba nema RSS: čita se stranica Vijesti; članak je sport.ba/news/<naslov>
    {"naziv": "Sport.ba", "stranica": "https://sport.ba/news",
     "uzorak": r"^https://sport\.ba/news/[a-z0-9-]+$"},
    # čitanje stranice
    # SportSport: čita se stranica BiH fudbala. Ako ga Cloudflare blokira, bot
    # sam prelazi na rezervu (čitač, pa Bing pretraga)
    {"naziv": "SportSport.ba", "stranica": "https://sportsport.ba/fudbal/bosna-i-hercegovina/"},
    # SCsport.ba: čitaju se stranice kategorija Premijer liga BiH i Ostale bh. lige
    {"naziv": "SCsport.ba", "stranica": "https://scsport.raport.ba/kategorija/fudbal/premijer-liga-bih"},
    {"naziv": "SCsport.ba", "stranica": "https://scsport.raport.ba/kategorija/fudbal/ostale-bh-lige"},
    # BHFudbal.ba: kategorija Domaći fudbal; članak je bhfudbal.ba/post/<broj>/<naslov>
    {"naziv": "BHFudbal.ba", "stranica": "https://bhfudbal.ba/kategorija/2/domaci-fudbal",
     "uzorak": r"^https://bhfudbal\.ba/post/\d+/[a-z0-9-]+$"},
    # Sportske.ba nema RSS: čitaju se stranice kategorija domaćeg fudbala
    {"naziv": "Sportske.ba", "stranica": "https://sportske.ba/k/fudbal/premijer-liga-bih/"},
    {"naziv": "Sportske.ba", "stranica": "https://sportske.ba/k/fudbal/nize-lige/"},
    {"naziv": "Sportske.ba", "stranica": "https://sportske.ba/k/fudbal/omladinski-fudbal/"},
    # Avaz.ba nema RSS: čita se stranica Nogomet; članak je avaz.ba/sport/nogomet/<broj>/<naslov>
    {"naziv": "Avaz.ba", "stranica": "https://avaz.ba/sport/nogomet",
     "uzorak": r"^https://avaz\.ba/sport/nogomet/\d+/[a-z0-9-]+$"},
    # Faktor.ba nema RSS: čita se stranica Fudbal; članak je faktor.ba/sport/fudbal/<naslov>/<broj>
    # (bočne trake "Najnovije"/"Najčitanije" imaju i druge teme, pa se uzimaju samo fudbal linkovi)
    {"naziv": "Faktor.ba", "stranica": "https://faktor.ba/sport/fudbal",
     "uzorak": r"^https://faktor\.ba/sport/fudbal/[a-z0-9-]+/\d+$"},
    # Radio Sarajevo nema RSS, ali ima stranicu samo za FK Željezničar
    {"naziv": "Radio Sarajevo", "stranica": "https://radiosarajevo.ba/tagovi/FK%20%C5%BDeljezni%C4%8Dar"},
    # i stranica Nogomet, za članke o Želji koji nemaju tag; članak je .../sport/nogomet/<naslov>/<broj>
    {"naziv": "Radio Sarajevo", "stranica": "https://radiosarajevo.ba/sport/nogomet",
     "uzorak": r"^https://radiosarajevo\.ba/sport/nogomet/[a-z0-9-]+/\d+$"},
]

# Članak se objavljuje ako naslov, link ili uvod (kod RSS-a) spominje nešto s ovih lista.
# - Svejedno je da li se piše sa ili bez kvačica, velikim ili malim slovima.
# - Traže se cijele riječi; * na kraju znači "bilo koji nastavak":
#   "grbavic*" hvata Grbavica, Grbavici, Grbavicu...
# - Za ljude uvijek piši ime I prezime ("amar* osim*"), jer samo "osim"
#   znači i "osim toga" i hvatalo bi svašta.

KLUB = [
    "zeljeznicar*",            # Željezničar, Željezničara, Željezničaru...
    "zeljo",                   # samo "Željo" ("željom", "želje" su obične riječi)
    "fkz", "fk zeljeznicar*",
    "grbavic*",                # stadion Grbavica
    "manijac*",                # navijači Manijaci
    "plavo bijel*", "plavo-bijel*",
]

LJUDI = [
    "ivic* osim*", "svabo",    # Ivica Osim, Švabo
    "amar* osim*",
    "muslera*",                # trener (prema Wikipediji, od jula 2026)
    # Dodaj igrače i ljude iz kluba, ime + prezime, npr.:
    # "sulejman* krpic*",
]

KLJUCNE_RIJECI = KLUB + LJUDI

# Za izvore sa "strogo": True (trenutno samo SportDC) samo "Željezničar" nije dovoljno,
# jer se može raditi o drugom klubu tog imena. Članak mora imati jasan znak da je o
# Želji iz Sarajeva: nešto s ove liste ili nekog iz LJUDI.
STROGE_RIJECI = [
    "zeljeznicar* sarajev*",   # Željezničar Sarajevo, FK Željezničar Sarajeva...
    "sarajevsk* zeljeznicar*", # sarajevski Željezničar
    "zeljo",
    "grbavic*",
    "manijac*",
] + LJUDI

# Kod portala s RSS-om bot čita i cijeli tekst članka. Ako se klub ne spominje u
# naslovu ni uvodu, članak se objavi kad se u tekstu spomene bar ovoliko puta.
# 1 = svako spominjanje, 2 = bar dva spominjanja, 0 = ne gledaj tekst.
# Kod portala bez RSS-a bot za svaki novi članak otvori njegovu stranicu i pročita tekst.
TEKST_MIN_SPOMINJANJA = 1

MAX_STAROST_SATI = 48    # stariji članci se preskaču
# True = ista vijest s istim naslovom na dva portala objavi se samo jednom.
# False = objavi se sa svakog portala. Isti link se nikad ne objavljuje dvaput.
DUPLIKATI_PO_NASLOVU = False

PRVI_PUT_SATI = 24       # pri prvom pokretanju objavi sve članke iz zadnjih ovoliko sati
SEEN_FILE = "vijesti_vidjene.json"
DNEVNIK_FILE = "objavljeno_dnevnik.json"  # objavljeni članci, za dnevni sažetak (dnevni_sazetak.py)
UA = ("Mozilla/5.0 (Linux; Android 14; SM-S911B) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36")

# ---------- pamćenje objavljenih ----------

seen: dict[str, float] = {}


def load_seen() -> bool:
    """Vraća True ako je ovo prvo pokretanje."""
    global seen
    if not os.path.exists(SEEN_FILE):
        return True
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            seen = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print("⚠️ vijesti_vidjene.json je prazan ili oštećen, krećem ispočetka")
        seen = {}
        return True
    return not seen  # prazna lista = kao prvo pokretanje


def save_seen() -> None:
    granica = time.time() - 14 * 86400  # zaboravi starije od 14 dana (članci stariji od 48 h se ionako preskaču)
    for k in [k for k, t in seen.items() if t < granica]:
        del seen[k]
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(seen, f)


def zapisi_u_dnevnik(objavljeni: list[dict]) -> None:
    """Doda objavljene članke u dnevnik za večernji sažetak (čuva zadnja 3 dana)."""
    if not objavljeni:
        return
    try:
        with open(DNEVNIK_FILE, encoding="utf-8") as f:
            dnevnik = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        dnevnik = []
    granica = time.time() - 3 * 86400
    dnevnik = [d for d in dnevnik if d.get("vrijeme", 0) >= granica]
    for it in objavljeni:
        tekst = it.get("uvod") or it.get("tekst") or ""
        dnevnik.append({
            "naslov": it["title"], "link": it["link"], "portal": it["source"],
            "vrijeme": time.time(), "uvod": " ".join(tekst.split())[:400],
        })
    with open(DNEVNIK_FILE, "w", encoding="utf-8") as f:
        json.dump(dnevnik, f, ensure_ascii=False, indent=0)


# ---------- pomoćne ----------

def fold(text: str) -> str:
    """Mala slova, bez kvačica: 'Željezničar' -> 'zeljeznicar'."""
    text = text.lower().replace("đ", "dj")
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))


def keyword_regex(k: str) -> str:
    """'ivic* osim*' -> cijele riječi, * = bilo koji nastavak, razmak = bilo kakav razmak/crtica."""
    parts = []
    for word in fold(k).replace("-", " ").split():
        star = word.endswith("*")
        word = re.escape(word.rstrip("*"))
        parts.append(word + ("[a-z0-9]*" if star else ""))
    return r"(?<![a-z0-9])" + r"[^a-z0-9]+".join(parts) + r"(?![a-z0-9])"


KLJUCNE = re.compile("|".join(keyword_regex(k) for k in KLJUCNE_RIJECI)) if KLJUCNE_RIJECI else None


def matches(text: str) -> bool:
    return KLJUCNE is None or bool(KLJUCNE.search(fold(text)))


STROGE = re.compile("|".join(keyword_regex(k) for k in STROGE_RIJECI))


def matches_strict(text: str) -> bool:
    return bool(STROGE.search(fold(text)))


def mentions(text: str) -> int:
    return len(KLJUCNE.findall(fold(text))) if KLJUCNE and text else 0


def clean_url(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path}".rstrip("/")


def domain(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "bs-BA,bs;q=0.9,hr;q=0.8,en;q=0.7",
    "Referer": "https://www.google.com/",
}


def fetch_page(url: str) -> tuple[str, str]:
    """Vraća (html, konačna adresa nakon preusmjeravanja)."""
    resp = urlopen(Request(url, headers=HEADERS), timeout=20)
    return resp.read().decode("utf-8", errors="replace"), resp.geturl()


def get_html(url: str) -> str:
    return fetch_page(url)[0]


def fetch_via_reader(url: str) -> str:
    """Rezerva za portale koji blokiraju GitHub: stranicu otvori besplatni servis r.jina.ai
    (s drugih servera i s pravim browserom, pa radi i za stranice na JavaScriptu)."""
    req = Request("https://r.jina.ai/" + url, headers={
        "User-Agent": UA, "X-Return-Format": "html", "X-Timeout": "25"})
    return urlopen(req, timeout=40).read().decode("utf-8", errors="replace")


# Više jednostavnih upita; rezultati se spajaju. Starost članka bot provjerava sam (MAX_STAROST_SATI).
REZERVA_UPITI = ["Željezničar", "Željo", "Grbavica", "Amar Osim"]


def unwrap_bing(link: str) -> str:
    """bing.com/news/apiclick.aspx?...&url=<pravi link> -> pravi link"""
    p = urlsplit(link)
    if p.netloc.endswith("bing.com") and "apiclick" in p.path:
        return parse_qs(p.query).get("url", [link])[0]
    return link


def read_search(izvor: dict) -> list[dict]:
    """Bing News pretraga samo jednog portala (za portale koji blokiraju bota).
    Besplatno, bez računa i ključa; Bing odmah daje pravi link na članak."""
    dom = domain(izvor.get("pretraga") or izvor.get("stranica") or izvor.get("sajt") or izvor.get("rss"))
    entries, po_upitu = [], []
    for upit in REZERVA_UPITI:
        q = quote_plus(f"site:{dom} {upit}")
        url = (f"https://www.bing.com/news/search?format=rss&q={q}"
               '&qft=interval%3d"8"&setmkt=hr-HR&setlang=hr')  # zadnja sedmica
        nadjeno = feedparser.parse(url, agent=UA).entries
        po_upitu.append(f"{upit} {len(nadjeno)}")
        entries += nadjeno
    print(f"   Bing ({dom}): " + " · ".join(po_upitu))
    items, linkovi = [], set()
    for i, e in enumerate(entries):
        link = unwrap_bing(e.get("link", ""))
        if not link or link in linkovi or domain(link) != dom:  # Bing zna vratiti i druge portale
            continue
        linkovi.add(link)
        naslov = unescape(e.get("title", "")).strip()
        ts = calendar.timegm(e.published_parsed) if e.get("published_parsed") else time.time() - i
        uvod = re.sub(r"<[^>]+>", " ", unescape(e.get("summary", "")))[:1000]
        # pretraga je već tražila ključne riječi i u tekstu članka, pa se članak ne filtrira ponovo
        items.append({"title": naslov or link, "link": link, "ts": ts, "uvod": uvod, "pretraga": True})
    return items


class PageParser(HTMLParser):
    """Skuplja linkove (href + tekst) i RSS linkove iz <head>."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.feeds: list[str] = []
        self._href = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a":
            self._href = a.get("href")
            self._text = []
        elif tag == "link" and "alternate" in (a.get("rel") or "") \
                and any(t in (a.get("type") or "") for t in ("rss", "atom")) and a.get("href"):
            self.feeds.append(a["href"])

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def parse_page(url: str) -> PageParser:
    parser = PageParser()
    parser.feed(get_html(url))
    return parser


# ---------- čitanje izvora ----------

def read_rss(url: str) -> list[dict]:
    feed = feedparser.parse(url, agent=UA)
    items = []
    for i, e in enumerate(feed.entries):
        title, link = e.get("title", "").strip(), e.get("link")
        if not title or not link:
            continue
        ts = calendar.timegm(e.published_parsed) if e.get("published_parsed") else time.time() - i
        uvod = re.sub(r"<[^>]+>", " ", unescape(e.get("summary", "")))[:1000]
        tekst = " ".join(c.get("value", "") for c in e.get("content", []))
        tekst = re.sub(r"<[^>]+>", " ", unescape(tekst))
        items.append({"title": title, "link": link, "ts": ts, "uvod": uvod, "tekst": tekst})
    return items


NIJE_CLANAK = re.compile(r"/(tag|tags|tagovi|kategorija|category|autor|author|page|search|pretraga)/")


def looks_like_article(url: str, base: str) -> bool:
    if domain(url) != domain(base) or NIJE_CLANAK.search(url):
        return False
    path = urlsplit(url).path.strip("/")
    last = path.split("/")[-1] if path else ""
    return bool(re.search(r"\d{4,}", path)) or last.count("-") >= 3


def read_page(izvor: dict, preko_citaca: bool = False) -> list[dict]:
    url = izvor["stranica"]
    if preko_citaca:
        html = fetch_via_reader(url)
    else:
        html, url = fetch_page(url)  # url = konačna adresa (npr. scsport.ba -> scsport.raport.ba)
    parser = PageParser()
    parser.feed(html)
    if preko_citaca:  # čitač zna vratiti i markdown: [naslov](link)
        parser.links += [(h, t) for t, h in re.findall(r"\[([^\]]{3,300})\]\((https?://[^)\s]+)\)", html)]
    # preko čitača linkovi znaju biti malo drugačiji, pa tada važi opće pravilo
    uzorak = re.compile(izvor["uzorak"]) if izvor.get("uzorak") and not preko_citaca else None

    titles: dict[str, str] = {}  # isti članak zna imati više linkova (slika, naslov)
    for href, text in parser.links:
        link = clean_url(urljoin(url, href))
        ok = uzorak.match(link) if uzorak else looks_like_article(link, url)
        if ok and (link not in titles or len(text) > len(titles[link])):
            titles[link] = text
    if preko_citaca and not titles:
        tekst = " ".join(re.sub(r"<[^>]+>", " ", html).split())
        print(f"   čitač vratio {len(html)} znakova, linkova {len(parser.links)}: {tekst[:160]!r}")

    now = time.time()
    items = []
    for i, (link, text) in enumerate(titles.items()):  # prvi na stranici je najnoviji
        dijelovi = [d for d in urlsplit(link).path.strip("/").split("/") if not d.isdigit()]
        slug = dijelovi[-1] if dijelovi else ""  # npr. .../salko-hamzic-junak/267500 -> salko-hamzic-junak
        from_slug = len(text) < 15
        title = re.sub(r"[-_]+", " ", re.sub(r"\d{4,}", "", slug)).strip() if from_slug else text
        items.append({"title": title or link, "link": link, "ts": now - i, "slug": from_slug,
                      "stranica": True})
    return items


TITLE_PATTERNS = [  # redom: og:title, twitter:title, <title>
    re.compile(r'<meta[^>]+(?:property|name)=["\']og:title["\'][^>]*content="([^"]+)"', re.I),
    re.compile(r'<meta[^>]+content="([^"]+)"[^>]*(?:property|name)=["\']og:title["\']', re.I),
    re.compile(r'<meta[^>]+name=["\']twitter:title["\'][^>]*content="([^"]+)"', re.I),
    re.compile(r'<title[^>]*>([^<]+)</title>', re.I),
]


def real_title(url: str) -> str | None:
    """Pravi naslov sa stranice članka (kad ga sa naslovne nije bilo moguće pročitati)."""
    try:
        html = get_html(url)
    except Exception:
        try:
            html = fetch_via_reader(url)  # portal blokira GitHub
        except Exception:
            return None
    for pattern in TITLE_PATTERNS:
        m = pattern.search(html)
        if m and m.group(1).strip():
            return unescape(m.group(1)).strip()
    return None


rss_cache: dict[str, str | None] = {}  # naziv -> pronađeni RSS (None = nema, čitaj stranicu)


def discover_rss(sajt: str) -> str | None:
    try:
        for href in parse_page(sajt).feeds:
            return urljoin(sajt, href)
    except Exception:
        pass
    for path in ("feed/", "rss", "rss.xml", "feed", "index.rss"):
        url = urljoin(sajt, path)
        if feedparser.parse(url, agent=UA).entries:
            return url
    return None


RSS_STRANICA = 3  # WordPress RSS daje samo ~10 članaka; čitaj i starije stranice (?paged=2, 3)


def read_rss_all(url: str) -> list[dict]:
    items = read_rss(url)
    if items and re.search(r"/feed/?$", url):  # WordPress feed podržava straničenje
        vidjeni = {it["link"] for it in items}
        for page in range(2, RSS_STRANICA + 1):
            try:
                more = [it for it in read_rss(f"{url}?paged={page}") if it["link"] not in vidjeni]
            except Exception:
                break
            if not more:
                break
            vidjeni.update(it["link"] for it in more)
            items += more
    return items


def read_source(izvor: dict) -> list[dict]:
    if "pretraga" in izvor:
        return read_search(izvor)
    if "rss" in izvor:
        return read_rss_all(izvor["rss"])
    if "stranica" in izvor:
        return read_page(izvor)

    naziv = izvor["naziv"]
    if naziv not in rss_cache:
        rss_cache[naziv] = discover_rss(izvor["sajt"])
        found = rss_cache[naziv] or "nije nađen, čitam stranicu"
        print(f"🔎 {naziv}: RSS {found}")
    if rss_cache[naziv]:
        items = read_rss_all(rss_cache[naziv])
        if items:
            return items
    return read_page({"stranica": izvor["sajt"]})


def fetch_all() -> list[dict]:
    items, status = [], []
    for izvor in IZVORI:
        try:
            found = read_source(izvor)
        except Exception as e:
            found = []
            print(f"⚠️ {izvor['naziv']}: {e}")
        stranica = izvor.get("stranica") or izvor.get("sajt")
        if not found and stranica:  # blokiran ili prazan: probaj preko čitača
            try:
                found = read_page({**izvor, "stranica": stranica}, preko_citaca=True)
                print(f"↪️ {izvor['naziv']}: preko čitača {len(found)}")
            except Exception as e:
                print(f"⚠️ {izvor['naziv']} (čitač): {e}")
        if not found and not izvor.get("sve") and "pretraga" not in izvor:  # i dalje ništa: pretraga
            try:
                found = read_search(izvor)
                print(f"↪️ {izvor['naziv']}: preko pretrage {len(found)}")
            except Exception as e:
                print(f"⚠️ {izvor['naziv']} (pretraga): {e}")
        for it in found:
            it["source"] = izvor["naziv"]
            it["sve"] = izvor.get("sve", False)
            it["otvori"] = izvor.get("otvori", False)
            it["strogo"] = izvor.get("strogo", False)
        status.append(f"{izvor['naziv']} {len(found)}")
        items.extend(found)
    print("Izvori: " + " · ".join(status))
    return items


DATUM = [
    re.compile(r'<meta[^>]+(?:property|name|itemprop)=["\'](?:article:published_time|datePublished|pubdate|date)["\'][^>]*content="([^"]+)"', re.I),
    re.compile(r'"datePublished"\s*:\s*"([^"]+)"'),
    re.compile(r'<time[^>]+datetime="([^"]+)"', re.I),
]


def parse_date(text: str) -> float | None:
    from email.utils import parsedate_to_datetime
    from datetime import datetime, timezone
    text = text.strip()
    for parse in (lambda t: datetime.fromisoformat(t.replace("Z", "+00:00")), parsedate_to_datetime):
        try:
            d = parse(text)
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
        except Exception:
            pass
    return None


def article_text(html: str) -> str:
    """Tekst članka: paragrafi unutar <article> (bez menija, bočnih traka i tabela)."""
    html = re.sub(r"<(script|style|nav|aside|footer|header)\b.*?</\1>", " ", html, flags=re.S | re.I)
    m = re.search(r"<article\b.*?</article>", html, flags=re.S | re.I)
    dio = m.group(0) if m else html
    paragrafi = re.findall(r"<p\b[^>]*>(.*?)</p>", dio, flags=re.S | re.I)
    return unescape(re.sub(r"<[^>]+>", " ", " ".join(paragrafi)))


def page_details(it: dict) -> None:
    """Za članke s portala bez RSS-a: otvori članak i dopuni tekst, datum i naslov."""
    try:
        html = get_html(it["link"])
    except Exception:
        return
    it["tekst"] = article_text(html)
    for pattern in DATUM:
        m = pattern.search(html)
        if m and (ts := parse_date(m.group(1))):
            it["ts"] = ts
            break
    if it.get("slug"):
        for pattern in TITLE_PATTERNS:
            m = pattern.search(html)
            if m and m.group(1).strip():
                it["title"], it["slug"] = unescape(m.group(1)).strip(), False
                break


def new_items(items: list[dict], max_sati: float = MAX_STAROST_SATI) -> list[dict]:
    now = time.time()
    novi = []
    ovaj_krug: set[str] = set()  # isti članak s dva izvora u istom pokretanju
    for it in sorted(items, key=lambda x: x["ts"]):
        key = clean_url(it["link"])
        if key in seen or key in ovaj_krug:  # isti link nikad dvaput
            continue
        it["kljucevi"] = [key]
        if DUPLIKATI_PO_NASLOVU:
            title_key = "t:" + fold(it["title"])
            if title_key in seen or title_key in ovaj_krug:
                continue
            it["kljucevi"].append(title_key)
        ovaj_krug.update(it["kljucevi"])
        novi.append(it)

    # portali bez RSS-a: otvori nove članke (paralelno) da se vidi tekst i pravi datum
    def vec_jasno(it: dict) -> bool:  # naslov/uvod već dovoljni, ne treba otvarati članak
        zaglavlje = " ".join((it["title"], it["link"], it.get("uvod", "")))
        return matches_strict(zaglavlje) if it.get("strogo") else matches(zaglavlje)

    otvori = [it for it in novi if it.get("stranica") or (it.get("otvori") and not vec_jasno(it))]
    if otvori:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(page_details, otvori))
        print(f"📖 otvoreno {len(otvori)} novih članaka da se pročita tekst")

    fresh = []
    for it in novi:
        tekst = " ".join((it["title"], it["link"], it.get("uvod", "")))
        u_tekstu = TEKST_MIN_SPOMINJANJA > 0 and mentions(it.get("tekst", "")) >= TEKST_MIN_SPOMINJANJA
        if it.get("strogo"):  # SportDC: mora biti jasno da je Željo iz Sarajeva
            provjeren = matches_strict(tekst + " " + it.get("tekst", ""))
        else:
            provjeren = it["sve"] or it.get("pretraga") or matches(tekst) or u_tekstu
        if provjeren and now - it["ts"] <= max_sati * 3600:
            fresh.append(it)
        else:  # ne objavljuje se: zapamti odmah da se ne otvara ponovo
            for k in it["kljucevi"]:
                seen[k] = now

    return sorted(fresh, key=lambda x: x["ts"])


# ---------- objava na Discord ----------

def escape_md(text: str) -> str:
    return re.sub(r"([*_`~|>\\])", r"\\\1", text)


BOJA = 0x1E5AA8  # plava linija sa strane svake objave


def article_embed(it: dict) -> dict:
    """Jedan članak = jedna kartica: naslov (klik vodi na članak), portal i vrijeme. Bez slika."""
    embed = {
        "title": it["title"][:256],
        "url": it["link"],
        "color": BOJA,
        "footer": {"text": f"📰 {it['source']}"},
    }
    if it.get("ts") and abs(time.time() - it["ts"]) < 7 * 86400:
        embed["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(it["ts"]))
    return embed


def post(embed: dict) -> None:
    # link je samo u kartici, ne u tekstu poruke, pa Discord ne dodaje pregled sa slikom
    body = json.dumps({"embeds": [embed], "username": "Vijesti",
                       "allowed_mentions": {"parse": []}}).encode()
    for _ in range(5):
        req = Request(WEBHOOK, data=body, headers={"Content-Type": "application/json",
                                                   "User-Agent": "vijesti-bot"})
        try:
            urlopen(req, timeout=20)
            time.sleep(1)  # da ne prekoračimo Discordov limit
            return
        except HTTPError as e:
            if e.code != 429:
                raise
            wait = json.loads(e.read() or b"{}").get("retry_after", 2)
            time.sleep(float(wait) + 0.5)
    raise RuntimeError("Discord stalno odbija poruke (429)")


def main() -> None:
    if not WEBHOOK.startswith("https://"):
        raise SystemExit("Nedostaje DISCORD_WEBHOOK (GitHub → Settings → Secrets → Actions).")

    first_run = load_seen()
    # prvo pokretanje: sve iz zadnjih PRVI_PUT_SATI, inače svi novi članci
    fresh = new_items(fetch_all(), PRVI_PUT_SATI if first_run else MAX_STAROST_SATI)

    objavljeno = 0
    za_dnevnik: list[dict] = []
    try:
        for it in fresh:
            if it.get("slug"):  # naslov je bio samo iz linka, uzmi pravi sa stranice članka
                it["title"] = real_title(it["link"]) or it["title"]
            try:
                post(article_embed(it))
                objavljeno += 1
                za_dnevnik.append(it)
            except HTTPError as e:
                if e.code == 429 or e.code >= 500:
                    raise  # Discord trenutno ne radi: ostali se objave u sljedećem pokretanju
                # Discord odbija baš ovaj članak (npr. neispravan naslov): preskoči ga
                print(f"⚠️ Discord odbio članak ({e.code}): {it['link']}")
            # članak se pamti kao objavljen tek kad je stvarno poslan (ili odbijen)
            for k in it["kljucevi"]:
                seen[k] = time.time()
    finally:
        save_seen()  # sačuvaj i ako objava pukne na pola; neobjavljeni se pokušaju ponovo
        zapisi_u_dnevnik(za_dnevnik)
        print(f"{time.strftime('%d.%m. %H:%M')} objavljeno {objavljeno}/{len(fresh)}")


if __name__ == "__main__":
    main()
