#!/usr/bin/env python3
"""
Geev -> Telegram alert bot
==========================
Surveille les nouveaux dons sur Geev (geev.com) et t'envoie une notification
Telegram (photo, titre, description, ville, état, distance, lien) dès qu'une
annonce correspond à une de tes alertes.

Tout se configure depuis Telegram :
  /new      créer une alerte (mots-clés, catégories, lieu, périmètre)
  /alerts   voir / mettre en pause / supprimer / modifier tes alertes
  /check    lancer une vérification immédiate
  /pause    /resume   couper / relancer toutes les notifications
  /status   état du bot

Source des données : l'API publique utilisée par le site web geev.com
(POST https://prod.geev.fr/v2/search/items/geo). Aucun identifiant Geev requis.

Aucune dépendance externe : Python 3.9+ standard library uniquement.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# .env
# ---------------------------------------------------------------------------
def load_env(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE). Real environment variables win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_env(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
ALLOWED_CHAT_IDS = {
    int(x) for x in re.split(r"[,\s]+", os.environ.get("TELEGRAM_CHAT_ID", ""))
    if re.fullmatch(r"-?\d+", x.strip() or "x")
}
# Vérification toutes les 10 s par défaut (minimum 3 s). Les recherches tournent en
# parallèle, donc un cycle complet dure ~1-2 s même avec plusieurs alertes.
POLL_INTERVAL = max(3, int(os.environ.get("GEEV_POLL_INTERVAL", "10")))
# Les annonces sont triées par date : à 10 s d'intervalle, 1 page suffit.
PAGES_PER_SEARCH = max(1, min(5, int(os.environ.get("GEEV_PAGES", "1"))))
WORKERS = max(2, min(16, int(os.environ.get("GEEV_WORKERS", "8"))))
# 0 = recherche "intelligente" de Geev (veste -> manteau, blouson…)
# 1 = le titre doit contenir le mot-clé (accents/majuscules ignorés)
STRICT_KEYWORDS = os.environ.get("GEEV_STRICT_KEYWORDS", "0").strip().lower() in ("1", "true", "yes", "oui")

# --- Mode GitHub Actions ---------------------------------------------------
# Arrêt propre après N secondes (0 = jamais). Les jobs Actions durent 6 h max.
MAX_RUNTIME = int(os.environ.get("GEEV_MAX_RUNTIME", "0") or 0)
# Commande lancée après chaque modification de state.json (sauvegarde chiffrée).
SAVE_CMD = os.environ.get("GEEV_SAVE_CMD", "").strip()
# Les logs Actions d'un dépôt public sont publics : on masque lieux, ids, titres.
PRIVATE_LOGS = (os.environ.get("GITHUB_ACTIONS") == "true"
                or os.environ.get("GEEV_PRIVATE_LOGS", "0") == "1")
MAX_NOTIFS_PER_CHECK = 15
SEEN_CAP = 3000

STATE_FILE = BASE_DIR / "state.json"
DETECTIONS_LOG = BASE_DIR / "detections.jsonl"

TG_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
GEEV_SEARCH_URL = "https://prod.geev.fr/v2/search/items/geo"
GEEV_ITEM_URL = "https://prod.geev.fr/v3/items/{id}"
GEEV_WEB_ITEM_URL = "https://www.geev.com/fr/annonce/{cat}/{slug}/{id}"
GEOCODE_URL = "https://data.geopf.fr/geocodage/search"
REVERSE_URL = "https://data.geopf.fr/geocodage/reverse"

GEEV_HEADERS = {
    "Origin": "https://www.geev.com",
    "Referer": "https://www.geev.com/",
    "User-Agent": "Mozilla/5.0 (compatible; geev-telegram-alerts/1.0)",
    "language": "fr",
}

# Rappels pour les annonces urgentes (envies du profil + très grosses pépites)
URGENT_EVERY = max(30, int(os.environ.get("GEEV_URGENT_EVERY", "60") or 60))
URGENT_REPEATS = max(0, min(30, int(os.environ.get("GEEV_URGENT_REPEATS", "10") or 10)))

SIZES = ["XS", "S", "M", "L", "XL", "XXL"]
NUMERIC_SIZES = {"34": "XS", "36": "S", "38": "M", "40": "L", "42": "L", "44": "XL", "46": "XXL"}
ADULT_CLOTHES = {"clothes_women", "clothes_men", "sportwear"}
GEM_CATEGORIES = ["headphones", "audio", "phone", "computer_tablet", "tv", "video_game",
                  "smart_device", "photo_video", "bike", "scooter_skate",
                  "clothes_men", "clothes_women", "shoes_men", "bags", "sportwear", "sport_shoes"]
HOT_CATEGORIES = {"headphones", "phone", "computer_tablet", "video_game", "bike", "photo_video"}
BRANDS = ["sony", "bose", "apple", "airpods", "jbl", "sennheiser", "marshall", "beats",
          "samsung", "iphone", "ipad", "macbook", "playstation", "ps4", "ps5", "nintendo",
          "xbox", "dyson", "gopro", "canon", "nikon", "garmin", "logitech", "nike", "adidas",
          "north face", "levis", "levi's", "lacoste", "ralph lauren", "carhartt", "patagonia",
          "moncler", "canada goose", "tommy hilfiger"]
DEFECT_RE = re.compile(r"\b(hs|casse[es]?|ne (fonctionne|marche) (pas|plus)|pour pieces|en panne|defectueux|defectueuse|a reparer)\b")
ACCESSORY_RE = re.compile(r"\b(coque|housse|etui|chargeur|cable|boite|embouts?|support|protection|notice|pochette|boitier|kit|moto|(ecouteur|oreillette)\b.*\b(droit|gauche))\b")

RADIUS_CHOICES = [1, 2, 5, 10, 20, 30, 50]  # km (Geev accepte 50 km max)

# Catégories Geev (codes de l'API -> libellés FR)
CATEGORY_GROUPS = [
    ("fashion", "👕 Mode", [
        ("clothes_women", "Vêtements femme"), ("shoes_women", "Chaussures femme"),
        ("accessories_women", "Accessoires femme"), ("clothes_men", "Vêtements homme"),
        ("shoes_men", "Chaussures homme"), ("accessories_men", "Accessoires homme"),
        ("clothes_kid", "Vêtements enfant"), ("shoes_kid", "Chaussures enfant"),
        ("accessories_kid", "Accessoires enfant"), ("jewels", "Bijoux"), ("bags", "Sacs"),
    ]),
    ("furniture", "🛋 Mobilier", [
        ("table", "Table"), ("sofa", "Canapé"), ("armchair", "Fauteuil"),
        ("seating", "Chaises & assises"), ("desk", "Bureau"),
        ("small_storage", "Petit rangement"), ("large_storage", "Grand rangement"),
        ("bed", "Lit & literie"), ("kitchen", "Meuble de cuisine"),
        ("other_furniture", "Autre meuble"),
    ]),
    ("home", "🏠 Maison", [
        ("tableware", "Vaisselle"), ("kitchen_ustensil", "Ustensiles cuisine"),
        ("cookware", "Casseroles & poêles"), ("wall_decor", "Déco murale"),
        ("decoration", "Décoration"), ("lightning", "Luminaires"), ("rug", "Tapis"),
        ("curtain_bind", "Rideaux & stores"), ("home_linen", "Linge de maison"),
        ("storage", "Rangement"), ("cleaning", "Entretien"),
        ("other_home_equipement", "Autre équipement"),
        ("voucher_giftcards", "Bons & cartes cadeaux"),
    ]),
    ("garden_outdoor", "🌿 Jardin", [
        ("outdoor_furniture", "Mobilier de jardin"), ("plants", "Plantes"),
        ("seed", "Graines"), ("flower_pot", "Pots"), ("mower", "Tondeuse"),
        ("garden_care", "Outils de jardin"), ("bbq", "Barbecue"),
        ("pool_spa", "Piscine & spa"), ("outdoor_games", "Jeux d'extérieur"),
        ("firewood", "Bois de chauffage"), ("stone_rubble", "Pierres & gravats"),
        ("other_outdoor", "Autre extérieur"),
    ]),
    ("diy", "🔨 Bricolage", [
        ("hand_tool", "Outils à main"), ("power_tool", "Outils électriques"),
        ("hardware", "Quincaillerie"), ("painting", "Peinture"),
        ("plumbing", "Plomberie"), ("electrical_supply", "Électricité"),
        ("building_material", "Matériaux"), ("wood_board_pallet", "Bois & palettes"),
        ("carpentry", "Menuiserie"), ("vehicle_maintenance", "Entretien véhicule"),
        ("cardboard", "Cartons"),
    ]),
    ("appliances", "🧊 Électroménager", [
        ("fridge", "Réfrigérateur"), ("freezer", "Congélateur"),
        ("dishwasher", "Lave-vaisselle"), ("washer", "Lave-linge"),
        ("dryer", "Sèche-linge"), ("stove", "Cuisinière"), ("hob", "Plaque de cuisson"),
        ("hood", "Hotte"), ("oven", "Four"), ("microwave", "Micro-ondes"),
        ("drink_maker", "Cafetière & boissons"), ("toaster", "Grille-pain"),
        ("cooking_robot", "Robot cuisine"), ("vaccum", "Aspirateur"),
        ("heat_ac", "Chauffage & clim"), ("other_appliance", "Autre électroménager"),
    ]),
    ("tech_electronics", "💻 High-tech", [
        ("tv", "TV"), ("computer_tablet", "Ordinateur & tablette"),
        ("printing", "Imprimante"), ("charger_cable", "Chargeurs & câbles"),
        ("computer_hardware", "Matériel informatique"), ("phone", "Téléphone"),
        ("phone_accessories", "Accessoires téléphone"), ("headphones", "Casque & écouteurs"),
        ("audio", "Audio"), ("photo_video", "Photo & vidéo"),
        ("smart_device", "Objets connectés"), ("electronics", "Électronique"),
    ]),
    ("beauty", "💄 Beauté", [
        ("hygiene_care", "Hygiène & soin"), ("makeup", "Maquillage"),
        ("fragance", "Parfum"), ("hygiene_protection", "Protections hygiéniques"),
        ("beauty_accessories", "Accessoires beauté"), ("beauty_appliance", "Appareils beauté"),
    ]),
    ("leasure_game_culture", "📚 Loisirs", [
        ("book", "Livres"), ("movie", "Films"), ("music", "Musique"),
        ("board_game", "Jeux de société"), ("video_game", "Jeux vidéo"),
        ("toy_game", "Jouets"), ("office_supplies", "Fournitures"),
        ("art_supply", "Loisirs créatifs"), ("sewing", "Couture"),
        ("musical_instruments", "Instruments"), ("outdoor_game", "Jeux plein air"),
        ("ticket", "Billets"),
    ]),
    ("baby", "🍼 Bébé", [
        ("stroller_car_seat", "Poussette & siège auto"), ("baby_furniture", "Mobilier bébé"),
        ("baby_decoration", "Déco bébé"), ("baby_clothes", "Vêtements bébé"),
        ("baby_care", "Soins bébé"), ("baby_linen", "Linge bébé"),
        ("baby_toys", "Jouets bébé"), ("baby_accessories", "Accessoires bébé"),
        ("maternity", "Maternité"), ("baby_related", "Puériculture"),
        ("baby_food", "Alimentation bébé"),
    ]),
    ("sport_mobility", "🚲 Sport", [
        ("bike", "Vélo"), ("bike_accessorie", "Accessoires vélo"),
        ("scooter_skate", "Trottinette & skate"), ("vehicle", "Véhicule"),
        ("sport_machine", "Appareils de sport"), ("ball", "Ballons"),
        ("racket", "Raquettes"), ("mountain", "Montagne"),
        ("pool_beach", "Piscine & plage"), ("sport_equipement", "Équipement sportif"),
        ("sportwear", "Vêtements de sport"), ("sport_shoes", "Chaussures de sport"),
    ]),
    ("pets", "🐾 Animaux", [
        ("animal", "Animaux"), ("animal_toy", "Jouets animaux"),
        ("animal_accessories", "Accessoires animaux"),
        ("animal_equipement", "Équipement animaux"), ("animal_care", "Soins animaux"),
    ]),
    ("food", "🍎 Alimentation", [("food", "Nourriture")]),
]
CATEGORY_LABELS = {code: label for _, _, kids in CATEGORY_GROUPS for code, label in kids}

STATE_LABELS = {
    "like_new": "Comme neuf", "good": "Bon état", "worn": "Usé", "broken": "Abîmé",
    "new": "Neuf",
}

BOT_COMMANDS = [
    ("new", "Créer une alerte"),
    ("alerts", "Mes alertes"),
    ("profil", "Mon profil : tailles, envies, pépites"),
    ("stop", "Arrêter les rappels urgents"),
    ("check", "Vérifier maintenant"),
    ("pause", "Couper les notifications"),
    ("resume", "Relancer les notifications"),
    ("status", "État du bot"),
    ("cancel", "Annuler la création en cours"),
    ("help", "Aide"),
]

# ---------------------------------------------------------------------------
# ÉTAT
# ---------------------------------------------------------------------------
lock = threading.RLock()
POOL = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="geev-io")
force_check = threading.Event()
stop_event = threading.Event()
drafts: dict[int, dict] = {}          # alertes en cours de création (mémoire)
runtime = {"last_check": None, "last_error": None, "checks": 0, "started": time.time(),
           "version": 0, "persisted": 0}


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"owner": None, "chats": {}}


state = _load_state()


def save_state() -> None:
    with lock:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
        runtime["version"] += 1


def persist(force: bool = False) -> None:
    """Run GEEV_SAVE_CMD (e.g. encrypt + push state) if state changed."""
    if not SAVE_CMD:
        return
    with lock:
        version = runtime["version"]
    if not force and version == runtime["persisted"]:
        return
    import subprocess
    try:
        res = subprocess.run(SAVE_CMD, shell=True, timeout=120,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if res.returncode == 0:
            runtime["persisted"] = version
        else:
            log(f"Sauvegarde échouée (code {res.returncode}) : {res.stdout[-300:]}")
    except Exception as e:
        log(f"Sauvegarde échouée : {e}")


def persist_loop() -> None:
    while not stop_event.wait(60):
        persist()


def priv(text) -> str:
    """Hide personal details (places, ids, titles) from public logs."""
    return "…" if PRIVATE_LOGS else str(text)


def chat_data(chat_id: int) -> dict:
    with lock:
        return state["chats"].setdefault(
            str(chat_id),
            {"alerts": [], "next_id": 1, "paused": False, "last_location": None},
        )


def find_alert(chat_id: int, alert_id: int) -> dict | None:
    with lock:
        for a in chat_data(chat_id)["alerts"]:
            if a["id"] == alert_id:
                return a
    return None


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def log_detection(chat_id: int, alert: dict, item: dict) -> None:
    try:
        entry = {
            "ts": datetime.now(timezone.utc).astimezone().isoformat(),
            "chat": chat_id, "alert": alert["id"], "id": item.get("_id"),
            "title": item.get("title"), "category": item.get("category"),
        }
        with DETECTIONS_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def http_json(url: str, body=None, headers=None, timeout: float = 25):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h,
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# GEEV
# ---------------------------------------------------------------------------
def geev_search_page(alert: dict, text: str | None, after: str | None = None) -> dict:
    body = {
        "latitude": alert["lat"],
        "longitude": alert["lon"],
        "distance": int(min(50, max(0.5, alert["radius_km"])) * 1000),
        "type": ["donation"],
    }
    if alert.get("categories"):
        body["category"] = list(alert["categories"])
    if text:
        body["text"] = text
    url = GEEV_SEARCH_URL + ("?" + urllib.parse.urlencode({"after": after}) if after else "")
    return http_json(url, body, GEEV_HEADERS)


def _collect_keyword(alert: dict, text: str | None, pages: int) -> list[dict]:
    out, after = [], None
    for _ in range(pages):
        payload = geev_search_page(alert, text, after)
        data = payload.get("data") or []
        for item in data:
            if not item.get("_id"):
                continue
            if STRICT_KEYWORDS and text and fold(text) not in fold(item.get("title")):
                continue
            out.append(item)
        after = (payload.get("paging") or {}).get("after")
        if not after or not data:
            break
    return out


def collect_alert_items(alert: dict, pages: int = PAGES_PER_SEARCH) -> dict[str, dict]:
    """All listings currently matching an alert (union over its keywords, fetched in parallel)."""
    keywords = alert.get("keywords") or [None]
    found: dict[str, dict] = {}
    for items in POOL.map(lambda t: _collect_keyword(alert, t, pages), keywords):
        for item in items:
            found.setdefault(item["_id"], item)
    return found


def geev_details(item_id: str) -> dict:
    try:
        return http_json(GEEV_ITEM_URL.format(id=item_id), headers=GEEV_HEADERS)
    except Exception as e:  # details are best effort
        log(f"  détails indisponibles pour {item_id}: {e}")
        return {}


def is_available(item: dict) -> bool:
    """Still worth notifying. Reserved items ARE sent (flagged 🔒), given/closed are not."""
    return (item.get("available", True) and not item.get("closed") and not item.get("given"))


def is_reserved(item: dict, det: dict | None = None) -> bool:
    return bool(item.get("reserved") or (det or {}).get("reserved"))


_CONTACT_KEY = re.compile(r"contact|request|interest|demand|conversation|discussion|candidate|asker|chat", re.I)
_logged_keys = False


def contact_count(item: dict, det: dict | None = None) -> int | None:
    """How many people already contacted the giver, or None if Geev doesn't say.

    The exact field name isn't documented, so look for any count/list/flag whose
    name mentions contacts / requests / interested users / conversations."""
    global _logged_keys
    best = None
    for src in (det or {}, item):
        for key, val in src.items():
            if not _CONTACT_KEY.search(key) or key in ("contactable",):
                continue
            if isinstance(val, bool):
                n = 1 if val else 0
            elif isinstance(val, (int, float)):
                n = int(val)
            elif isinstance(val, (list, tuple)):
                n = len(val)
            else:
                continue
            best = n if best is None else max(best, n)
    if not _logged_keys:
        _logged_keys = True
        keys = sorted({k for k in {**item, **(det or {})} if _CONTACT_KEY.search(k)})
        log(f"  champs 'contact' vus dans l'API Geev : {keys or 'aucun'}")
    return best


# ---------------------------------------------------------------------------
# GÉOCODAGE (Géoplateforme IGN / data.gouv - gratuit, sans clé)
# ---------------------------------------------------------------------------
def geocode(query: str) -> dict | None:
    url = GEOCODE_URL + "?" + urllib.parse.urlencode({"q": query, "limit": 1})
    data = http_json(url, timeout=15)
    feats = data.get("features") or []
    if not feats:
        return None
    lon, lat = feats[0]["geometry"]["coordinates"]
    p = feats[0]["properties"]
    label = p.get("label") or query
    if p.get("type") != "municipality" and p.get("city") and p.get("city") not in label:
        label = f"{label}, {p['city']}"
    return {"lat": lat, "lon": lon, "place": label}


def reverse_geocode(lat: float, lon: float) -> str:
    try:
        url = REVERSE_URL + "?" + urllib.parse.urlencode(
            {"lat": lat, "lon": lon, "limit": 1, "index": "address"})
        feats = http_json(url, timeout=10).get("features") or []
        if feats:
            p = feats[0]["properties"]
            return p.get("city") or p.get("label") or "Ma position"
    except Exception:
        pass
    return "Ma position"


# ---------------------------------------------------------------------------
# UTILITAIRES
# ---------------------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fold(text) -> str:
    """Lowercase + strip accents, for accent-insensitive matching."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return text.lower()


def slugify(text: str, default: str = "annonce") -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:80].strip("-") or default


def listing_url(item_id: str, title: str, category: str | None) -> str:
    return GEEV_WEB_ITEM_URL.format(
        cat=slugify(CATEGORY_LABELS.get(category or "", ""), "objet"),
        slug=slugify(title), id=item_id)


def time_ago(ms: int | None) -> str:
    if not ms:
        return "?"
    s = max(0, time.time() - ms / 1000)
    if s < 60:
        return "à l'instant"
    if s < 3600:
        return f"il y a {int(s // 60)} min"
    if s < 86400:
        return f"il y a {int(s // 3600)} h"
    return f"il y a {int(s // 86400)} j"


def pick_picture(pictures) -> str | None:
    if not pictures:
        return None
    p = pictures[0]
    if isinstance(p, str):
        return p
    if isinstance(p, dict):
        for key in ("resizes1000", "squares600", "default", "squares300", "url"):
            if p.get(key):
                return p[key]
    return None


def esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def alert_name(alert: dict) -> str:
    what = ", ".join(alert.get("keywords") or [])
    if not what:
        cats = alert.get("categories") or []
        what = ", ".join(CATEGORY_LABELS.get(c, c) for c in cats[:3]) or "Tout"
        if len(cats) > 3:
            what += f" +{len(cats) - 3}"
    return f"{what} · {alert['place']} · {fmt_km(alert['radius_km'])}"


def fmt_km(km: float) -> str:
    return f"{km:g} km"


def summarize_categories(cats) -> str:
    if not cats:
        return "Toutes"
    labels = [CATEGORY_LABELS.get(c, c) for c in cats]
    # Compacte un groupe entièrement sélectionné
    out, used = [], set()
    for _, glabel, kids in CATEGORY_GROUPS:
        codes = {c for c, _ in kids}
        if len(kids) > 1 and codes <= set(cats):
            out.append(f"{glabel} (tout)")
            used |= codes
    out += [CATEGORY_LABELS.get(c, c) for c in cats if c not in used]
    return ", ".join(out) if out else ", ".join(labels)


# ---------------------------------------------------------------------------
# PROFIL : tailles, envies, pépites
# ---------------------------------------------------------------------------
def has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(fold(word))}s?(?![a-z0-9])", text) is not None


def item_text(item: dict, det: dict | None = None) -> str:
    det = det or {}
    return fold(f"{det.get('title') or item.get('title')} {det.get('description') or item.get('description') or ''}")


def size_ok(item: dict, det: dict, sizes: list) -> bool:
    """False only if a clothing listing clearly states sizes that are not mine."""
    category = item.get("category")
    if not sizes:
        return True
    if category in ("clothes_kid", "baby_clothes", "shoes_kid"):
        return False
    if category not in ADULT_CLOTHES:
        return True
    text = item_text(item, det)
    if re.search(r"\b\d+\s*(ans|mois)\b", text):
        return False
    found = set()
    for chunk in re.findall(r"\b(?:taille|t\.?)\s*:?\s*((?:(?:xxl|xl|xs|s|m|l|\d{2})(?![a-z0-9])[\s/,-]*)+)", text):
        for tok in re.findall(r"xxl|xl|xs|s|m|l|\d{2}", chunk):
            size = NUMERIC_SIZES.get(tok) if tok.isdigit() else tok.upper()
            if size:
                found.add(size)
    found |= {t.upper() for t in re.findall(r"(?<![a-z0-9'])(xxl|xl|xs)(?![a-z0-9])", text)}
    return not found or bool(found & set(sizes))


def wish_match(wish: str, item: dict, det: dict | None = None) -> bool:
    text = item_text(item, det)
    category = item.get("category")
    if DEFECT_RE.search(text) or (det or {}).get("state") == "broken":
        return False
    words = [w for w in re.split(r"\s+", fold(wish)) if len(w) > 1]
    for w in words:
        if w in ("bluetooth", "wireless"):
            if not any(has_word(text, x) for x in ("bluetooth", "sans fil", "wireless", "airpods")):
                return False
        elif w == "casque" and category == "headphones":
            continue
        elif not has_word(text, w):
            return False
    if "casque" in words and category in ("bike_accessorie", "mountain", "scooter_skate"):
        return False
    title = fold(item.get("title"))
    return not (ACCESSORY_RE.search(title) and not any(ACCESSORY_RE.search(w) for w in words))


def gem_score(item: dict, det: dict | None = None) -> int:
    """How interesting a free listing is. >= 4 : pépite, >= 6 : urgent."""
    text = item_text(item, det)
    title = fold(item.get("title"))
    state_ = (det or {}).get("state")
    if DEFECT_RE.search(text) or state_ == "broken":
        return 0
    score = 0
    if any(has_word(text, b) for b in BRANDS):
        score += 3
    if item.get("category") in HOT_CATEGORIES:
        score += 2
    if has_word(text, "bluetooth") or has_word(text, "sans fil"):
        score += 1
    if has_word(title, "neuf") or has_word(title, "neuve") or state_ in ("new", "like_new"):
        score += 1
    if state_ == "worn":
        score -= 1
    if ACCESSORY_RE.search(title):
        score -= 3
    return score


def get_profile(chat_id: int) -> dict:
    with lock:
        return chat_data(chat_id).setdefault("profile", {
            "sizes": [], "wishes": [], "gems": False, "lat": None, "lon": None,
            "place": None, "radius_km": 10, "seen": [],
        })


def radar_items(profile: dict) -> dict:
    found = {}
    base = {"lat": profile["lat"], "lon": profile["lon"], "radius_km": profile["radius_km"]}
    searches = [{**base, "keywords": [w], "categories": []} for w in profile["wishes"]]
    if profile["gems"]:
        searches.append({**base, "keywords": [], "categories": GEM_CATEGORIES})
    for items in POOL.map(collect_alert_items, searches):
        found.update(items)
    return found


def classify(profile: dict, item: dict):
    """(header, urgent, details) if the listing deserves a message, else None."""
    wishes = profile["wishes"]
    maybe_wish = any(wish_match(w, item) for w in wishes)
    if not maybe_wish and not wishes and not profile["gems"]:
        return None
    if not maybe_wish and gem_score(item) < 2 and item.get("category") != "headphones":
        return None
    det = geev_details(item["_id"])
    if not size_ok(item, det, profile["sizes"]):
        return None
    for w in wishes:
        if wish_match(w, item, det):
            return f"🚨🚨 TON ENVIE : {esc(w.upper())} 🚨🚨", True, det
    score = gem_score(item, det)
    if profile["gems"] and score >= 4:
        urgent = score >= 6
        return ("🔥 GROSSE PÉPITE 🔥" if urgent else "💎 Pépite"), urgent, det
    return None


def queue_urgent(chat_id: int, item: dict, message_id) -> None:
    if not URGENT_REPEATS:
        return
    with lock:
        state.setdefault("urgent", {})[f"{chat_id}:{item['_id']}"] = {
            "chat": chat_id, "item": item["_id"], "title": item.get("title"),
            "category": item.get("category"), "message_id": message_id,
            "left": URGENT_REPEATS, "next": time.time() + URGENT_EVERY,
        }
    save_state()


def send_reminders() -> None:
    now = time.time()
    with lock:
        due = [(k, dict(u)) for k, u in state.get("urgent", {}).items() if u["next"] <= now]
    for key, u in due:
        if chat_data(u["chat"])["paused"]:
            continue
        left = u["left"] - 1
        markup = ikb([[{"text": "👉 Ouvrir", "url": listing_url(u["item"], u["title"], u.get("category"))}],
                      [btn("✅ J'ai vu, stop", f"ok:{u['item']}")]])
        try:
            send(u["chat"], f"⏰🚨 <b>VITE : {esc(u['title'])}</b>\nRappel — encore {left} après celui-ci.",
                 markup, reply_to_message_id=u.get("message_id"), allow_sending_without_reply=True)
        except Exception as e:
            log(f"  rappel échoué : {e}")
        with lock:
            live = state.get("urgent", {}).get(key)
            if live:
                live.update(left=left, next=time.time() + URGENT_EVERY)
                if left <= 0:
                    state["urgent"].pop(key)
        save_state()


def reminder_loop() -> None:
    while not stop_event.wait(5):
        try:
            send_reminders()
        except Exception as e:
            log(f"Erreur rappels : {e}")


def stop_urgent(chat_id: int, item_id: str | None = None) -> int:
    with lock:
        urgent = state.get("urgent", {})
        keys = [k for k, u in urgent.items()
                if u["chat"] == chat_id and item_id in (None, u["item"])]
        for k in keys:
            urgent.pop(k)
    if keys:
        save_state()
    return len(keys)


def profile_text(p: dict) -> str:
    return ("👤 <b>Mon profil</b>\n"
            f"👕 Tailles : {', '.join(p['sizes']) or 'toutes'}\n"
            f"⭐ Envies (urgentes) : {esc(', '.join(p['wishes'])) or '(aucune)'}\n"
            f"💎 Pépites hors filtres : {'✅ activées' if p['gems'] else '❌ désactivées'}\n"
            f"📍 {esc(p['place'] or 'lieu à définir')} · {fmt_km(p['radius_km'])}\n\n"
            f"Une envie trouvée = alerte + {URGENT_REPEATS} rappels (toutes les {URGENT_EVERY}s) "
            "jusqu'à « J'ai vu ».")


def profile_markup(p: dict) -> dict:
    rows = pairs([btn(("✅ " if x in p["sizes"] else "") + x, f"ps:{x}") for x in SIZES], 3)
    rows.append([btn("⭐ Modifier mes envies", "pw")])
    rows.append([btn("💎 Pépites : " + ("ON" if p["gems"] else "OFF"), "pg")])
    rows.append([btn("📍 Lieu", "pl"), btn("📏 Rayon", "pr")])
    rows.append([btn("🔍 Chercher maintenant", "pn")])
    return ikb(rows)


def show_profile(chat_id: int) -> None:
    p = get_profile(chat_id)
    send(chat_id, profile_text(p), profile_markup(p))


def reset_radar(chat_id: int, show: bool = False) -> None:
    """Record what is already online; optionally preview the best current matches."""
    p = get_profile(chat_id)
    if p["lat"] is None:
        send(chat_id, "📍 Définis d'abord ton lieu dans /profil.")
        return
    if not (p["wishes"] or p["gems"]):
        return
    try:
        items = radar_items(p)
    except Exception as e:
        send(chat_id, f"⚠️ Erreur Geev : {esc(e)}")
        return
    if show:
        shown = 0
        for it in sorted(items.values(), key=lambda i: i.get("creationDateMs") or 0, reverse=True):
            hit = classify(p, it) if is_available(it) else None
            if hit:
                send_listing(chat_id, it, p, header="👀 Déjà en ligne · " + hit[0], det=hit[2])
                shown += 1
            if shown >= 5:
                break
        if not shown:
            send(chat_id, "Rien d'intéressant en ligne pour l'instant. Je surveille.")
    with lock:
        p["seen"] = list(dict.fromkeys(p["seen"] + list(items)))[-SEEN_CAP:]
        p["ready"] = True
    save_state()


def run_radar() -> int:
    with lock:
        jobs = [(int(c), cd["profile"]) for c, cd in state["chats"].items()
                if not cd.get("paused") and cd.get("profile")
                and cd["profile"]["lat"] is not None
                and (cd["profile"]["wishes"] or cd["profile"]["gems"])]
    sent = 0
    for chat_id, p in jobs:
        try:
            items = radar_items(p)
        except Exception as e:
            log(f"  radar : erreur Geev {e}")
            continue
        if not p.get("ready"):
            with lock:
                p["seen"] = list(items)[-SEEN_CAP:]
                p["ready"] = True
            continue
        seen = set(p["seen"])
        fresh = [i for k, i in items.items() if k not in seen]
        first = not p.get("ready")
        for it in sorted(fresh, key=lambda i: i.get("creationDateMs") or 0):
            try:
                hit = classify(p, it) if is_available(it) and not first else None
                if hit:
                    header, urgent, det = hit
                    res = send_listing(chat_id, it, p, header=header, det=det, urgent=urgent)
                    if urgent and not is_reserved(it, det):
                        queue_urgent(chat_id, it, (res or {}).get("message_id"))
                    sent += 1
                    with lock:
                        p["sent"] = (p.get("sent", []) + [it["_id"]])[-500:]
                with lock:
                    p["seen"] = (p["seen"] + [it["_id"]])[-SEEN_CAP:]
            except Exception as e:
                log(f"  radar : envoi échoué {e}")
    return sent


# ---------------------------------------------------------------------------
# TELEGRAM
# ---------------------------------------------------------------------------
class TelegramError(Exception):
    pass


def tg(method: str, _timeout: float = 30, **params):
    params = {k: v for k, v in params.items() if v is not None}
    for _ in range(4):
        try:
            resp = http_json(f"{TG_API}/{method}", params, timeout=_timeout)
            return resp.get("result")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                info = json.loads(raw)
            except ValueError:
                info = {}
            if e.code == 429:
                time.sleep(int((info.get("parameters") or {}).get("retry_after", 5)) + 1)
                continue
            raise TelegramError(f"{method}: {e.code} {info.get('description', raw[:200])}")
    raise TelegramError(f"{method}: trop de requêtes (429)")


def send(chat_id: int, text: str, markup: dict | None = None, **extra):
    return tg("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
              disable_web_page_preview=True, reply_markup=markup, **extra)


def edit(chat_id: int, message_id: int, text: str, markup: dict | None = None):
    try:
        tg("editMessageText", chat_id=chat_id, message_id=message_id, text=text,
           parse_mode="HTML", disable_web_page_preview=True, reply_markup=markup)
    except TelegramError as e:
        if "not modified" not in str(e):
            raise


def btn(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def ikb(rows) -> dict:
    return {"inline_keyboard": rows}


def pairs(buttons, n=2):
    return [buttons[i:i + n] for i in range(0, len(buttons), n)]


REMOVE_KB = {"remove_keyboard": True}


def send_listing(chat_id: int, item: dict, alert: dict, header: str = "🆕 Nouvelle annonce",
                 det: dict | None = None, urgent: bool = False):
    item_id = item["_id"]
    det = geev_details(item_id) if det is None else det
    title = det.get("title") or item.get("title") or "(sans titre)"
    desc = (det.get("description") or item.get("description") or "").strip()
    category = item.get("category") or det.get("categoryLvl2")
    loc = det.get("location") or {}
    city = loc.get("city")
    postal = loc.get("postalCode")
    cond = STATE_LABELS.get(det.get("state") or "", det.get("state"))
    ilat = (item.get("location") or {}).get("latitude") or loc.get("latitude")
    ilon = (item.get("location") or {}).get("longitude") or loc.get("longitude")
    dist = haversine_km(alert["lat"], alert["lon"], ilat, ilon) if ilat and ilon else None
    url = listing_url(item_id, title, category)

    lines = [f"{header}", f"<b>{esc(title)}</b>", ""]
    where = " ".join(x for x in [city, f"({postal})" if postal else None] if x)
    if where or dist is not None:
        lines.append("📍 " + " · ".join(x for x in [
            esc(where) if where else None,
            f"~{dist:.1f} km" if dist is not None else None] if x))
    meta = [esc(CATEGORY_LABELS.get(category or "", category or "")) or None,
            f"État : {esc(cond)}" if cond else None]
    if any(meta):
        lines.append("🏷 " + " · ".join(m for m in meta if m))
    lines.append(f"⏱ Publiée {time_ago(item.get('creationDateMs'))}")
    reserved = is_reserved(item, det)
    contacts = contact_count(item, det)
    status = ["🔒 RÉSERVÉ" if reserved else "🟢 Disponible"]
    if contacts is not None:
        status.append(f"👥 {contacts} personne(s) ont déjà contacté" if contacts
                      else "✅ Personne n'a encore contacté")
    lines.append(" · ".join(status))
    if "id" in alert:
        lines.append(f"🔔 {esc(alert_name(alert))}")

    head = "\n".join(lines)
    room = 1000 - len(head)
    if desc and room > 40:
        d = desc if len(desc) <= room - 4 else desc[: room - 5].rstrip() + "…"
        caption = head + "\n\n" + esc(d)
        if len(caption) > 1024:
            caption = head
    else:
        caption = head

    rows = [[{"text": "👉 Voir l'annonce sur Geev", "url": url}]]
    if urgent and not reserved:
        rows.append([btn("✅ J'ai vu, stop", f"ok:{item_id}")])
    markup = ikb(rows)
    photo = pick_picture(det.get("pictures") or item.get("pictures"))
    if photo:
        try:
            return tg("sendPhoto", chat_id=chat_id, photo=photo, caption=caption,
                      parse_mode="HTML", reply_markup=markup)
        except TelegramError as e:
            log(f"  sendPhoto a échoué ({e}), envoi en texte")
    return send(chat_id, caption, markup)


# ---------------------------------------------------------------------------
# ACCÈS
# ---------------------------------------------------------------------------
def authorized(chat_id: int) -> bool:
    if ALLOWED_CHAT_IDS:
        return chat_id in ALLOWED_CHAT_IDS
    with lock:
        owner = state.get("owner")
        if owner is not None:
            return owner == chat_id
        state["owner"] = chat_id
        save_state()
    log(f"Propriétaire enregistré : chat_id={priv(chat_id)}")
    try:
        send(chat_id,
             f"🔑 Tu es maintenant le propriétaire de ce bot.\n"
             f"Ton chat id : <code>{chat_id}</code>\n"
             "Ajoute-le en <b>TELEGRAM_CHAT_ID</b> (fichier .env ou secret GitHub) "
             "pour verrouiller définitivement l'accès.")
    except Exception:
        pass
    return True


# ---------------------------------------------------------------------------
# TEXTES
# ---------------------------------------------------------------------------
HELP = (
    "👋 <b>Geev Alertes</b>\n"
    "Je surveille les nouveaux dons sur Geev et je t'envoie chaque annonce qui "
    "correspond à tes critères (photo, description, ville, distance, lien).\n\n"
    "<b>Commandes</b>\n"
    "/new — créer une alerte (mots-clés, catégories, lieu, périmètre)\n"
    "   ↳ raccourci : <code>/new veste, manteau</code>\n"
    "/profil — tailles, envies urgentes, pépites\n"
    "/stop — arrêter les rappels urgents\n"
    "/alerts — gérer mes alertes (pause, rayon, suppression, aperçu)\n"
    "/check — vérifier tout de suite\n"
    "/pause · /resume — couper / relancer toutes les notifications\n"
    "/status — état du bot\n"
    "/cancel — annuler la création en cours\n\n"
    f"⏱ Vérification automatique toutes les {POLL_INTERVAL} s."
)


def alert_card(alert: dict) -> str:
    status = "✅ active" if alert.get("active", True) else "⏸ en pause"
    kws = ", ".join(alert.get("keywords") or []) or "(aucun)"
    return (
        f"🔔 <b>Alerte #{alert['id']}</b> — {status}\n"
        f"🔎 Mots-clés : {esc(kws)}\n"
        f"🏷 Catégories : {esc(summarize_categories(alert.get('categories')))}\n"
        f"📍 {esc(alert['place'])} · rayon {fmt_km(alert['radius_km'])}\n"
        f"📬 {alert.get('hits', 0)} annonce(s) envoyée(s)"
    )


def alert_markup(alert: dict) -> dict:
    aid = alert["id"]
    toggle = "⏸ Pause" if alert.get("active", True) else "▶️ Reprendre"
    return ikb([
        [btn(toggle, f"ap:{aid}"), btn("📏 Rayon", f"ae:{aid}")],
        [btn("🔍 5 dernières", f"al:{aid}"), btn("🗑 Supprimer", f"ad:{aid}")],
    ])


# ---------------------------------------------------------------------------
# CRÉATION D'ALERTE (wizard)
# ---------------------------------------------------------------------------
def parse_keywords(text: str) -> list[str]:
    kws = [k.strip().lower() for k in re.split(r"[,;\n]+", text) if k.strip()]
    return list(dict.fromkeys(kws))[:10]


def start_draft(chat_id: int, arg: str) -> None:
    drafts[chat_id] = {"step": "keywords", "keywords": [], "categories": []}
    if arg.strip():
        drafts[chat_id]["keywords"] = parse_keywords(arg)
        send(chat_id, f"🔎 Mots-clés : <b>{esc(', '.join(drafts[chat_id]['keywords']))}</b>")
        ask_categories(chat_id)
        return
    send(chat_id,
         "🆕 <b>Nouvelle alerte</b> — étape 1/4\n\n"
         "Envoie un ou plusieurs <b>mots-clés</b> séparés par des virgules\n"
         "(ex : <code>vêtements, veste, jean</code>)\n\n"
         "…ou appuie sur le bouton pour filtrer uniquement par catégorie.",
         ikb([[btn("➡️ Pas de mot-clé", "kw:none")]]))


def cat_text(selected) -> str:
    return ("🏷 <b>Catégories</b> — étape 2/4\n"
            "Choisis une ou plusieurs catégories puis appuie sur ✔️ Valider.\n\n"
            f"Sélection : <b>{esc(summarize_categories(selected))}</b>")


def cat_groups_markup(selected) -> dict:
    sel = set(selected)
    buttons = []
    for gi, (_, glabel, kids) in enumerate(CATEGORY_GROUPS):
        if len(kids) == 1:
            mark = " ✅" if kids[0][0] in sel else ""
            buttons.append(btn(glabel + mark, f"ct:{kids[0][0]}:-1"))
        else:
            n = sum(1 for c, _ in kids if c in sel)
            mark = f" ({n})" if n else ""
            buttons.append(btn(glabel + mark, f"cg:{gi}"))
    rows = pairs(buttons)
    rows.append([btn("🌐 Toutes catégories", "call"), btn("✔️ Valider", "cdone")])
    return ikb(rows)


def cat_sub_markup(gi: int, selected) -> dict:
    sel = set(selected)
    _, glabel, kids = CATEGORY_GROUPS[gi]
    all_sel = all(c in sel for c, _ in kids)
    rows = [[btn(("✅ " if all_sel else "⬜ ") + f"Tout {glabel}", f"ca:{gi}")]]
    rows += pairs([btn(("✅ " if c in sel else "⬜ ") + label, f"ct:{c}:{gi}") for c, label in kids])
    rows.append([btn("⬅️ Retour", "cback"), btn("✔️ Valider", "cdone")])
    return ikb(rows)


def ask_categories(chat_id: int) -> None:
    d = drafts[chat_id]
    d["step"] = "categories"
    send(chat_id, cat_text(d["categories"]), cat_groups_markup(d["categories"]))


def ask_location(chat_id: int) -> None:
    d = drafts[chat_id]
    d["step"] = "location"
    rows = [[{"text": "📍 Envoyer ma position", "request_location": True}]]
    last = chat_data(chat_id).get("last_location")
    if last:
        rows.append([{"text": f"↩️ {last['place']}"}])
    send(chat_id,
         "📍 <b>Lieu</b> — étape 3/4\n\n"
         "Tape une <b>ville</b>, un <b>code postal</b> ou une adresse "
         "(ex : <code>Paris 15</code>, <code>93110</code>)\n"
         "…ou envoie ta position avec le bouton ci-dessous.",
         {"keyboard": rows, "resize_keyboard": True, "one_time_keyboard": True})


def ask_radius(chat_id: int, prefix: str = "rad", text: str | None = None) -> None:
    buttons = [btn(fmt_km(km), f"{prefix}:{km}") for km in RADIUS_CHOICES]
    send(chat_id,
         text or "📏 <b>Périmètre</b> — étape 4/4\nDans quel rayon autour de ce lieu ?",
         ikb(pairs(buttons, 4)))


def set_draft_location(chat_id: int, loc: dict) -> None:
    d = drafts[chat_id]
    if d.get("profile"):
        drafts.pop(chat_id)
        p = get_profile(chat_id)
        with lock:
            p.update(lat=loc["lat"], lon=loc["lon"], place=loc["place"], ready=False)
            chat_data(chat_id)["last_location"] = {k: loc[k] for k in ("lat", "lon", "place")}
        save_state()
        send(chat_id, f"📍 Lieu : <b>{esc(loc['place'])}</b>", REMOVE_KB)
        reset_radar(chat_id)
        show_profile(chat_id)
        return
    d.update(lat=loc["lat"], lon=loc["lon"], place=loc["place"])
    with lock:
        chat_data(chat_id)["last_location"] = {k: loc[k] for k in ("lat", "lon", "place")}
    save_state()
    d["step"] = "radius"
    send(chat_id, f"📍 Lieu : <b>{esc(loc['place'])}</b>", REMOVE_KB)
    ask_radius(chat_id)


def finish_draft(chat_id: int, radius_km: float) -> None:
    d = drafts.pop(chat_id, None)
    if not d or "lat" not in d:
        send(chat_id, "Cette création a expiré. Recommence avec /new.")
        return
    with lock:
        cd = chat_data(chat_id)
        alert = {
            "id": cd["next_id"], "keywords": d["keywords"], "categories": d["categories"],
            "lat": d["lat"], "lon": d["lon"], "place": d["place"], "radius_km": radius_km,
            "active": True, "seen": [], "hits": 0, "created": int(time.time()),
        }
        cd["next_id"] += 1
    send(chat_id, "⏳ Création de l'alerte et lecture des annonces actuelles…")
    try:
        current = collect_alert_items(alert)
    except Exception as e:
        send(chat_id, f"⚠️ Impossible de joindre Geev ({esc(e)}). Réessaie /new dans un moment.")
        return
    alert["seen"] = list(current)[-SEEN_CAP:]
    with lock:
        chat_data(chat_id)["alerts"].append(alert)
    save_state()
    log(f"Alerte #{alert['id']} créée ({priv(alert_name(alert))}) - {len(current)} annonce(s) existante(s)")
    send(chat_id,
         f"✅ <b>Alerte #{alert['id']} créée !</b>\n\n{alert_card(alert)}\n\n"
         f"Il y a actuellement <b>{len(current)}</b> annonce(s) qui correspondent. "
         f"Je t'enverrai chaque <b>nouvelle</b> annonce dès qu'elle apparaît.",
         ikb([[btn("🔍 Voir les 5 dernières", f"al:{alert['id']}"),
               btn("📋 Mes alertes", "list")]]))


def rebaseline(chat_id: int, alert_id: int) -> int:
    alert = find_alert(chat_id, alert_id)
    if not alert:
        return 0
    current = collect_alert_items(dict(alert))
    with lock:
        alert["seen"] = list(dict.fromkeys(alert["seen"] + list(current)))[-SEEN_CAP:]
    save_state()
    return len(current)


# ---------------------------------------------------------------------------
# HANDLERS
# ---------------------------------------------------------------------------
def list_alerts(chat_id: int) -> None:
    with lock:
        alerts = [dict(a) for a in chat_data(chat_id)["alerts"]]
        paused = chat_data(chat_id)["paused"]
    if not alerts:
        send(chat_id, "Tu n'as aucune alerte. Crée-en une avec /new.")
        return
    if paused:
        send(chat_id, "⏸ Les notifications sont <b>en pause</b> (/resume pour relancer).")
    for a in alerts:
        send(chat_id, alert_card(a), alert_markup(a))


def show_latest(chat_id: int, alert_id: int, n: int = 5) -> None:
    alert = find_alert(chat_id, alert_id)
    if not alert:
        send(chat_id, "Alerte introuvable.")
        return
    alert = dict(alert)
    try:
        items = list(collect_alert_items(alert, pages=1).values())
    except Exception as e:
        send(chat_id, f"⚠️ Erreur Geev : {esc(e)}")
        return
    items = [i for i in items if is_available(i)]
    items.sort(key=lambda i: i.get("creationDateMs") or 0, reverse=True)
    if not items:
        send(chat_id, "Aucune annonce disponible pour cette alerte en ce moment.")
        return
    for it in items[:n]:
        try:
            send_listing(chat_id, it, alert, header="👀 Aperçu")
        except Exception as e:
            log(f"  aperçu échoué: {e}")
        time.sleep(0.4)


def status_text(chat_id: int) -> str:
    with lock:
        cd = chat_data(chat_id)
        n = len(cd["alerts"])
        active = sum(1 for a in cd["alerts"] if a.get("active", True))
        hits = sum(a.get("hits", 0) for a in cd["alerts"])
        paused = cd["paused"]
    last = runtime["last_check"]
    last_s = datetime.fromtimestamp(last).strftime("%H:%M:%S") if last else "jamais"
    err = f"\n⚠️ Dernière erreur : {esc(runtime['last_error'])}" if runtime["last_error"] else ""
    return (
        f"🤖 <b>État</b>\n"
        f"Notifications : {'⏸ en pause' if paused else '✅ actives'}\n"
        f"Alertes : {active} active(s) / {n}\n"
        f"Annonces envoyées : {hits}\n"
        f"Dernière vérification : {last_s} (#{runtime['checks']})\n"
        f"Intervalle : {POLL_INTERVAL} s (dernier cycle : {runtime.get('last_duration', 0):.1f} s){err}"
    )


def handle_message(msg: dict) -> None:
    chat_id = msg["chat"]["id"]
    if not authorized(chat_id):
        send(chat_id, "🔒 Ce bot est privé.")
        return
    text = (msg.get("text") or "").strip()
    d = drafts.get(chat_id)

    if text.startswith("/"):
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd in ("/start", "/help"):
            chat_data(chat_id)
            save_state()
            send(chat_id, HELP)
        elif cmd == "/new":
            start_draft(chat_id, arg)
        elif cmd == "/profil":
            drafts.pop(chat_id, None)
            show_profile(chat_id)
        elif cmd == "/stop":
            send(chat_id, f"🔕 {stop_urgent(chat_id)} rappel(s) arrêté(s).")
        elif cmd == "/alerts":
            list_alerts(chat_id)
        elif cmd == "/check":
            force_check.set()
            send(chat_id, "🔄 Vérification lancée…")
        elif cmd in ("/pause", "/resume"):
            with lock:
                chat_data(chat_id)["paused"] = cmd == "/pause"
            save_state()
            send(chat_id, "⏸ Notifications en pause." if cmd == "/pause"
                 else "▶️ Notifications relancées.")
        elif cmd == "/status":
            send(chat_id, status_text(chat_id))
        elif cmd == "/cancel":
            drafts.pop(chat_id, None)
            send(chat_id, "❌ Création annulée.", REMOVE_KB)
        elif cmd == "/skip" and d and d["step"] == "keywords":
            ask_categories(chat_id)
        else:
            send(chat_id, "Commande inconnue. /help")
        return

    if not d:
        send(chat_id, "Pour créer une alerte tape /new (ou /help pour l'aide).")
        return

    step = d["step"]
    if step == "wishes":
        drafts.pop(chat_id, None)
        p = get_profile(chat_id)
        with lock:
            p["wishes"] = [] if fold(text) in ("aucune", "rien") else parse_keywords(text)
            p["ready"] = False
        save_state()
        reset_radar(chat_id, show=True)
        show_profile(chat_id)
        return
    if step == "keywords":
        kws = parse_keywords(text)
        if not kws:
            send(chat_id, "Envoie au moins un mot-clé, ou appuie sur « Pas de mot-clé ».")
            return
        d["keywords"] = kws
        send(chat_id, f"🔎 Mots-clés : <b>{esc(', '.join(kws))}</b>")
        ask_categories(chat_id)
    elif step == "location":
        if msg.get("location"):
            lat, lon = msg["location"]["latitude"], msg["location"]["longitude"]
            set_draft_location(chat_id, {"lat": lat, "lon": lon,
                                         "place": reverse_geocode(lat, lon)})
            return
        last = chat_data(chat_id).get("last_location")
        if last and text == f"↩️ {last['place']}":
            set_draft_location(chat_id, last)
            return
        if not text:
            send(chat_id, "Tape une ville / un code postal ou envoie ta position.")
            return
        try:
            loc = geocode(text)
        except Exception as e:
            send(chat_id, f"⚠️ Géocodage indisponible ({esc(e)}). Réessaie ou envoie ta position.")
            return
        if not loc:
            send(chat_id, "❓ Lieu introuvable. Essaie un code postal ou une autre orthographe.")
            return
        set_draft_location(chat_id, loc)
    elif step == "categories":
        send(chat_id, "Utilise les boutons ci-dessus pour choisir les catégories, puis ✔️ Valider.")
    elif step == "radius":
        m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*(km)?\s*", text, re.I)
        if m:
            finish_draft(chat_id, min(50.0, max(0.5, float(m.group(1).replace(",", ".")))))
        else:
            send(chat_id, "Choisis un rayon avec les boutons (ou tape un nombre de km).")


def handle_callback(cq: dict) -> None:
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    mid = msg.get("message_id")
    try:
        tg("answerCallbackQuery", callback_query_id=cq["id"])
    except TelegramError:
        pass
    if chat_id is None or not authorized(chat_id):
        return
    d = drafts.get(chat_id)

    # --- profil et rappels ----------------------------------------------
    if data.startswith("ok:"):
        stop_urgent(chat_id, data[3:])
        send(chat_id, "✅ Rappels arrêtés pour cette annonce.")
        return
    if data.startswith(("ps:", "prr:")) or data in ("pw", "pg", "pl", "pr", "pn"):
        p = get_profile(chat_id)
        if data.startswith("ps:"):
            with lock:
                x = data[3:]
                p["sizes"].remove(x) if x in p["sizes"] else p["sizes"].append(x)
            save_state()
            edit(chat_id, mid, profile_text(p), profile_markup(p))
        elif data == "pg":
            with lock:
                p["gems"] = not p["gems"]
                p["ready"] = False
            save_state()
            edit(chat_id, mid, profile_text(p), profile_markup(p))
            if p["gems"]:
                reset_radar(chat_id, show=True)
        elif data == "pw":
            drafts[chat_id] = {"step": "wishes"}
            send(chat_id, "⭐ Envoie tes envies séparées par des virgules\n"
                          "(ex : <code>casque bluetooth, doudoune</code>) — ou <code>aucune</code>.")
        elif data == "pl":
            drafts[chat_id] = {"step": "location", "profile": True}
            ask_location(chat_id)
            drafts[chat_id]["profile"] = True
        elif data == "pr":
            ask_radius(chat_id, prefix="prr", text="📏 Rayon de ton profil ?")
        elif data.startswith("prr:"):
            with lock:
                p["radius_km"] = float(data[4:])
                p["ready"] = False
            save_state()
            reset_radar(chat_id)
            edit(chat_id, mid, profile_text(p), profile_markup(p))
        elif data == "pn":
            reset_radar(chat_id, show=True)
        return

    # --- wizard ---------------------------------------------------------
    if data == "kw:none":
        if d and d["step"] == "keywords":
            ask_categories(chat_id)
        return
    if data.startswith(("cg:", "ct:", "ca:")) or data in ("cback", "call", "cdone"):
        if not d or d["step"] != "categories":
            send(chat_id, "Cette création a expiré. Recommence avec /new.")
            return
        sel = d["categories"]
        if data.startswith("cg:"):
            gi = int(data[3:])
            edit(chat_id, mid, cat_text(sel), cat_sub_markup(gi, sel))
        elif data.startswith("ct:"):
            _, code, gi = data.split(":")
            gi = int(gi)
            if code in sel:
                sel.remove(code)
            else:
                sel.append(code)
            edit(chat_id, mid, cat_text(sel),
                 cat_sub_markup(gi, sel) if gi >= 0 else cat_groups_markup(sel))
        elif data.startswith("ca:"):
            gi = int(data[3:])
            codes = [c for c, _ in CATEGORY_GROUPS[gi][2]]
            if all(c in sel for c in codes):
                d["categories"] = sel = [c for c in sel if c not in codes]
            else:
                sel.extend(c for c in codes if c not in sel)
            edit(chat_id, mid, cat_text(sel), cat_sub_markup(gi, sel))
        elif data == "cback":
            edit(chat_id, mid, cat_text(sel), cat_groups_markup(sel))
        elif data in ("call", "cdone"):
            if data == "call":
                d["categories"] = []
            edit(chat_id, mid, "🏷 Catégories : <b>"
                 f"{esc(summarize_categories(d['categories']))}</b>")
            ask_location(chat_id)
        return
    if data.startswith("rad:"):
        if not d or d["step"] != "radius":
            send(chat_id, "Cette création a expiré. Recommence avec /new.")
            return
        km = float(data[4:])
        edit(chat_id, mid, f"📏 Rayon : <b>{fmt_km(km)}</b>")
        finish_draft(chat_id, km)
        return

    # --- gestion des alertes --------------------------------------------
    if data == "list":
        list_alerts(chat_id)
        return
    m = re.fullmatch(r"(ap|ae|al|ad|adc|adn):(\d+)", data) or \
        re.fullmatch(r"(ar):(\d+):([\d.]+)", data)
    if not m:
        return
    action, aid = m.group(1), int(m.group(2))
    alert = find_alert(chat_id, aid)
    if not alert:
        edit(chat_id, mid, "Cette alerte n'existe plus.")
        return
    if action == "ap":
        with lock:
            alert["active"] = not alert.get("active", True)
        save_state()
        edit(chat_id, mid, alert_card(alert), alert_markup(alert))
    elif action == "al":
        show_latest(chat_id, aid)
    elif action == "ae":
        ask_radius(chat_id, prefix=f"ar:{aid}",
                   text=f"📏 Nouveau rayon pour l'alerte #{aid} "
                        f"(actuel : {fmt_km(alert['radius_km'])}) ?")
    elif action == "ar":
        km = float(m.group(3))
        with lock:
            alert["radius_km"] = km
        save_state()
        edit(chat_id, mid, f"⏳ Rayon de l'alerte #{aid} → <b>{fmt_km(km)}</b>…")
        try:
            n = rebaseline(chat_id, aid)
            edit(chat_id, mid, f"✅ Rayon de l'alerte #{aid} → <b>{fmt_km(km)}</b> "
                               f"({n} annonce(s) actuelle(s) ignorée(s), seules les nouvelles seront envoyées).")
        except Exception as e:
            edit(chat_id, mid, f"✅ Rayon modifié, mais lecture Geev échouée : {esc(e)}")
    elif action == "ad":
        edit(chat_id, mid, alert_card(alert) + "\n\n<b>Supprimer cette alerte ?</b>",
             ikb([[btn("🗑 Oui, supprimer", f"adc:{aid}"), btn("Annuler", f"adn:{aid}")]]))
    elif action == "adn":
        edit(chat_id, mid, alert_card(alert), alert_markup(alert))
    elif action == "adc":
        with lock:
            cd = chat_data(chat_id)
            cd["alerts"] = [a for a in cd["alerts"] if a["id"] != aid]
        save_state()
        edit(chat_id, mid, f"🗑 Alerte #{aid} supprimée.")


def handle_update(update: dict) -> None:
    if "callback_query" in update:
        handle_callback(update["callback_query"])
    elif "message" in update:
        handle_message(update["message"])


# ---------------------------------------------------------------------------
# BOUCLE DE SURVEILLANCE
# ---------------------------------------------------------------------------
def run_check() -> None:
    started = time.time()
    with lock:
        jobs = [(int(cid), dict(a)) for cid, cd in state["chats"].items()
                if not cd.get("paused") for a in cd["alerts"] if a.get("active", True)]
    # Lance toutes les recherches d'alertes en parallèle pendant que le radar tourne.
    futures = [POOL.submit(collect_alert_items, alert) for _, alert in jobs]
    total_new = run_radar()
    errors = []
    for (chat_id, alert), fut in zip(jobs, futures):
        try:
            items = fut.result()
        except Exception as e:
            errors.append(f"#{alert['id']}: {e}")
            log(f"  Alerte #{alert['id']} : erreur Geev {e}")
            continue
        seen = set(alert["seen"])
        unseen_ids = [i for i in items if i not in seen]
        new = [items[i] for i in unseen_ids if is_available(items[i])]
        new.sort(key=lambda i: i.get("creationDateMs") or 0)
        to_send = new[-MAX_NOTIFS_PER_CHECK:]
        skipped = len(new) - len(to_send)
        sent = 0
        dets = list(POOL.map(lambda i: geev_details(i["_id"]), to_send))
        for it, det in zip(to_send, dets):
            try:
                p = get_profile(chat_id)
                if not size_ok(it, det, p["sizes"]):
                    continue
                wish = next((w for w in p["wishes"] if wish_match(w, it, det)), None)
                if it["_id"] in p.get("sent", []):
                    continue  # déjà signalée par le radar
                res = send_listing(chat_id, it, alert, det=det, urgent=bool(wish),
                                   header=f"🚨🚨 TON ENVIE : {esc(wish.upper())} 🚨🚨" if wish else "🆕 Nouvelle annonce")
                if wish and not is_reserved(it, det):
                    queue_urgent(chat_id, it, (res or {}).get("message_id"))
                    with lock:
                        p["seen"] = (p["seen"] + [it["_id"]])[-SEEN_CAP:]
                sent += 1
                log_detection(chat_id, alert, it)
                log(f"  >> #{alert['id']} NOUVEAU : {priv(it.get('title'))}")
            except Exception as e:
                log(f"  envoi échoué ({it.get('_id')}): {e}")
            time.sleep(0.05)
        if skipped:
            try:
                send(chat_id, f"➕ {skipped} autre(s) annonce(s) pour l'alerte #{alert['id']} "
                              "(non envoyées pour éviter le spam).")
            except Exception:
                pass
        with lock:
            live = find_alert(chat_id, alert["id"])
            if live is not None:
                live["seen"] = list(dict.fromkeys(live["seen"] + unseen_ids))[-SEEN_CAP:]
                live["hits"] = live.get("hits", 0) + sent
        total_new += sent
    save_state()
    runtime["checks"] += 1
    runtime["last_check"] = time.time()
    runtime["last_duration"] = time.time() - started
    runtime["last_error"] = "; ".join(errors)[:300] if errors else None
    if total_new or runtime["checks"] % 30 == 0:  # évite 1 ligne de log toutes les 10 s
        log(f"Check #{runtime['checks']} OK ({runtime['last_duration']:.1f}s) - "
            f"{len(jobs)} alerte(s), {total_new} nouvelle(s) annonce(s)")


def poll_loop() -> None:
    time.sleep(2)
    while not stop_event.is_set():
        t0 = time.time()
        try:
            run_check()
        except Exception as e:
            runtime["last_error"] = str(e)
            log(f"Erreur inattendue : {e}")
            traceback.print_exc()
        # cadence fixe : l'intervalle compte depuis le DÉBUT du cycle
        if force_check.wait(timeout=max(0.5, POLL_INTERVAL - (time.time() - t0))):
            force_check.clear()
            if not stop_event.is_set():
                log(">> Vérification manuelle demandée")


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
def main() -> None:
    if not TELEGRAM_TOKEN:
        print("ERREUR : TELEGRAM_TOKEN manquant. Copie .env.example en .env et remplis-le.")
        sys.exit(1)
    try:
        me = tg("getMe")
    except Exception as e:
        print(f"ERREUR : token Telegram invalide ou réseau indisponible ({e})")
        sys.exit(1)
    try:
        tg("setMyCommands", commands=[{"command": c, "description": d} for c, d in BOT_COMMANDS])
    except TelegramError as e:
        log(f"setMyCommands : {e}")

    print("=" * 60, flush=True)
    print(f" Geev -> Telegram  |  bot @{me.get('username')}", flush=True)
    print(f" Intervalle : {POLL_INTERVAL}s  |  pages/recherche : {PAGES_PER_SEARCH}", flush=True)
    if ALLOWED_CHAT_IDS:
        print(f" Chats autorisés : {priv(sorted(ALLOWED_CHAT_IDS))}", flush=True)
    else:
        print(" TELEGRAM_CHAT_ID vide : le 1er chat qui écrit au bot en devient propriétaire",
              flush=True)
    if MAX_RUNTIME:
        print(f" Arrêt automatique après {MAX_RUNTIME}s", flush=True)
    print(" Ouvre Telegram et envoie /start à ton bot.", flush=True)
    print("=" * 60, flush=True)

    poller = threading.Thread(target=poll_loop, daemon=True, name="geev-poll")
    poller.start()
    threading.Thread(target=persist_loop, daemon=True, name="geev-persist").start()
    threading.Thread(target=reminder_loop, daemon=True, name="geev-remind").start()

    deadline = time.time() + MAX_RUNTIME if MAX_RUNTIME else None
    offset = None
    while deadline is None or time.time() < deadline:
        poll = 50 if deadline is None else max(1, min(50, int(deadline - time.time())))
        try:
            updates = tg("getUpdates", _timeout=poll + 15, offset=offset, timeout=poll,
                         allowed_updates=["message", "callback_query"]) or []
        except Exception as e:
            log(f"getUpdates : {e}")
            time.sleep(5)
            continue
        for upd in updates:
            offset = upd["update_id"] + 1
            try:
                handle_update(upd)
            except Exception as e:
                log(f"Erreur de traitement : {e}")
                traceback.print_exc()

    # --- arrêt propre (fin du job GitHub Actions) ---------------------------
    log("Durée maximale atteinte, arrêt propre…")
    if offset is not None:
        try:  # confirme les derniers messages traités pour ne pas les rejouer
            tg("getUpdates", offset=offset, timeout=0, limit=1)
        except Exception:
            pass
    stop_event.set()
    force_check.set()
    poller.join(timeout=240)
    save_state()
    persist(force=True)
    log("Arrêté.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nArrêt.")
