#!/usr/bin/env python3
"""Static file server, cached EDHREC proxy (EDHREC sends no CORS headers), and owned-card
lookup against Scryfall's oracle bulk data, re-downloaded when over a week old, and a
cached Commander Spellbook proxy for combos.

Accounts: users.json holds the logins (admins add users, nobody signs up), sessions.json the
logged-in browsers, and users/<name>/ each user's decks.json, Cards.txt, additions.json and
state.json. The first start moves the data from before accounts into the first admin's folder.
`python server.py passwd NAME [--admin]` sets a password from the command line (and creates
the account if it doesn't exist), e.g. when the admin password is forgotten."""
import datetime
import hashlib
import hmac
import gzip
import http.server
import json
import os
import pathlib
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import io
import zipfile

PORT = int(sys.argv[1]) if sys.argv[1:2] and sys.argv[1].isdigit() else 8000
HERE = pathlib.Path(__file__).parent
DB = HERE / "cards-db-v5.json"  # bump the name when slim() gains fields to force a fresh download
OLD_DBS = ["cards-db.json", "cards-db-v2.json", "cards-db-v3.json", "cards-db-v4.json"]
USER_FILES = ["decks.json", "Cards.txt", "additions.json", "state.json"]  # per user, in users/<name>/
USERS = HERE / "users.json"
SESSIONS = HERE / "sessions.json"
DATA = HERE / "users"
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,31}")
SESSION_AGE = 60 * 86400
MIN_PASSWORD = 8
# Files the browser may load; everything else in this folder (other users' data) stays private.
STATIC = re.compile(r"/(index\.html|style\.css|favicon\.svg|js/[a-z]+\.js)")
CACHE = HERE / "edhrec-cache"
EDHREC_PATH = re.compile(r"/edhrec/((?:commanders|cards|average-decks)/[a-z0-9-]+(?:/[a-z0-9-]+)?)")
decks_lock, state_lock, auth_lock = threading.Lock(), threading.Lock(), threading.Lock()
MAX_AGE = 7 * 86400
HEADERS = {"User-Agent": "deckbuilder/1.0", "Accept": "application/json"}
# Scryfall Tagger oracle tags (curated by hand, child tags included), from their bulk file:
# roles drive the deck template, playtest odds and cut suggestions; strategies group the deck list.
ROLE_TAGS = {"ramp": "ramp", "draw": "draw", "removal": "spot-removal", "wipe": "sweeper", "tutor": "tutor"}
# label -> tag slug(s). Staples are what most decks run; themes are what a deck is built around.
STAPLES = {
    "Ramp": "ramp", "Card draw": "draw", "Removal": "removal", "Board wipe": "sweeper",
    "Counterspell": "counterspell", "Tutor": "tutor", "Protection": "protection", "Recursion": "recursion",
}
THEMES = {
    "Lifegain": "lifegain", "Lifegain payoff": "lifegain-matters", "Drain": "drain-life",
    "Landfall & lands": "lands-matter", "Extra land drops": "extra-land",
    "+1/+1 counters": "gives-pp-counters", "Counters matter": "counters-matter",
    "Tokens": "repeatable-token-generator", "Token payoff": "synergy-token", "Treasure": "repeatable-treasures",
    "Sacrifice outlet": "sacrifice-outlet", "Death triggers": "death-trigger",
    "Reanimation": "reanimate", "Self-mill": "mill-self", "Graveyard payoff": "cards-in-graveyard-matter",
    "Cast from graveyard": "castable-from-graveyard", "Mill": "mill",
    "Spellslinger": ["synergy-instant", "synergy-sorcery", "synergy-noncreature"], "Spell copy": "copy-spell",
    "Artifacts matter": "synergy-artifact", "Enchantments matter": "synergy-enchantment",
    "Equipment": ["synergy-equipment", "quick-equip"], "Auras": "synergy-aura", "Vehicles": "synergy-vehicle",
    "Legends matter": "synergy-legendary", "Flicker": "flicker", "Copy & clones": "copy",
    "Anthem": "anthem", "Evasion": "gives-evasion", "Haste": "gives-haste", "Extra combat": "extra-combat-phase",
    "Attack triggers": "attack-trigger", "Loot & discard": ["loot", "rummage", "discard-outlet"],
    "Discard payoff": "discard-matters", "Wheels": "wheel", "Impulse draw": "impulse",
    "Cost reduction": "cost-reducer", "Untap": "untapper", "Theft": "theft", "Bounce": "bounce",
    "Burn": "burn", "Group slug": "group-slug", "Group hug": "group-hug", "Tax": "tax", "Fog": "fog",
    "Extra turns": "extra-turn", "Poison": "poison-mechanics", "Energy": "energy-generator",
    "Typal": "typal", "Trigger doubling": "trigger-doubler",
}
STRATEGIES = {**STAPLES, **THEMES}
db, db_mtime, db_lock = [], 0, threading.Lock()


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=120)


def write_atomic(path, text):
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    tmp.write_text(text)
    tmp.replace(path)


def search_names(q):
    """All card names matching a Scryfall search (search endpoint allows 2 requests/s)."""
    names, url = set(), "https://api.scryfall.com/cards/search?q=" + urllib.parse.quote(q)
    while url:
        page = json.load(get(url))
        names.update(c["name"] for c in page["data"])
        url = page.get("next_page")
        time.sleep(0.5)
    return names


def hidden(c):
    """Cards Scryfall search leaves out unless asked (checked against search results)."""
    return c["set_type"] in ("memorabilia", "token", "alchemy") or "playtest" in c.get("promo_types", [])


def oracle_tags(*mappings):
    """For each {label: tag slug} mapping, {oracle_id: [labels]} from Scryfall's Oracle Tags bulk file."""
    meta = json.load(get("https://api.scryfall.com/bulk-data/oracle-tags"))
    with get(meta["jsonl_download_uri"]) as r, gzip.open(r, "rt", encoding="utf-8") as lines:
        tags = {t["id"]: t for t in map(json.loads, lines)}
    by_slug = {t["slug"]: t for t in tags.values()}

    def oracle_ids(t, seen):
        if t["id"] in seen:
            return set()
        seen.add(t["id"])
        ids = {x["oracle_id"] for x in t["taggings"]}
        for child in t["child_ids"]:
            if child in tags:
                ids |= oracle_ids(tags[child], seen)
        return ids

    out = []
    for mapping in mappings:
        index = {}
        for label, slugs in mapping.items():
            ids = set().union(*(oracle_ids(by_slug[s], set()) for s in ([slugs] if isinstance(slugs, str) else slugs) if s in by_slug))
            for oid in ids:
                index.setdefault(oid, []).append(label)
        out.append(index)
    return out


strategies_cache = [None, None]  # [db_mtime, body]


def strategies_json():
    """Each strategy's kind, Scryfall query and share of Commander-legal cards that have it."""
    load_db()
    if strategies_cache[0] != db_mtime:
        pool = [c for c in db if not c["hidden"] and c["legalities"].get("commander") == "legal" and "Land" not in c["type_line"]]
        counts = {}
        for c in pool:
            for t in c["tags"]:
                counts[t] = counts.get(t, 0) + 1
        slugs = lambda v: [v] if isinstance(v, str) else v
        body = {label: {"kind": "staple" if label in STAPLES else "theme",
                        "query": " or ".join(f"otag:{x}" for x in slugs(v)),
                        "rate": counts.get(label, 0) / len(pool)} for label, v in STRATEGIES.items()}
        strategies_cache[:] = [db_mtime, json.dumps(body).encode()]
    return strategies_cache[1]


def slim(c, commanders, roles, strategies):
    faces = c.get("card_faces") or [c]
    f = lambda k: c.get(k) or faces[0].get(k)
    stat = lambda k: [x[k] for x in [c, *faces] if x.get(k) is not None]
    return {
        "name": c["name"],
        "cmc": c.get("cmc", 0),
        "mana_cost": f("mana_cost") or "",
        "type_line": c.get("type_line", ""),
        "oracle_text": c.get("oracle_text") or "\n".join(x.get("oracle_text", "") for x in faces),
        "colors": c.get("colors") or sorted({col for x in faces for col in x.get("colors", [])}),
        "color_identity": c["color_identity"],
        "produced_mana": c.get("produced_mana", []),
        "power": stat("power"), "toughness": stat("toughness"), "loyalty": stat("loyalty"),
        "commander": c["name"] in commanders,
        "game_changer": c.get("game_changer", False),
        "roles": roles.get(c.get("oracle_id") or faces[0].get("oracle_id"), []),
        "tags": strategies.get(c.get("oracle_id") or faces[0].get("oracle_id"), []),
        "hidden": hidden(c),
        "legalities": c["legalities"],
        "edhrec_rank": c.get("edhrec_rank"),
        "usd": c.get("prices", {}).get("usd"),
        "image_uris": {"small": (f("image_uris") or {}).get("small")},
    }


def download_db():
    print("downloading Scryfall oracle bulk data...", flush=True)
    commanders = search_names("is:commander")
    roles, strategies = oracle_tags(ROLE_TAGS, STRATEGIES)
    meta = json.load(get("https://api.scryfall.com/bulk-data/oracle-cards"))
    with get(meta["jsonl_download_uri"]) as r, gzip.open(r, "rt", encoding="utf-8") as lines:
        cards = [slim(c, commanders, roles, strategies) for c in map(json.loads, lines) if c["layout"] != "art_series"]
    write_atomic(DB, json.dumps(cards))
    for old in OLD_DBS:  # previous formats
        (HERE / old).unlink(missing_ok=True)


def load_db():
    global db, db_mtime
    with db_lock:  # requests run in threads; only one should download
        if not DB.exists() or time.time() - DB.stat().st_mtime > MAX_AGE:
            try:
                download_db()
            except Exception as e:
                if not DB.exists():
                    raise
                print(f"download failed, using existing copy: {e}", flush=True)
        if DB.stat().st_mtime != db_mtime:
            db, db_mtime = json.loads(DB.read_text()), DB.stat().st_mtime


def one_per_name(cards):
    """Tokens and other hidden cards can share a name with a real card (Llanowar Elves); keep the real one."""
    best = {}
    for c in cards:
        if c["name"] not in best or best[c["name"]]["hidden"] and not c["hidden"]:
            best[c["name"]] = c
    return list(best.values())


def find_cards(names):
    """Database entries for card names, ignoring case; a double-faced card also matches its front name."""
    want = {n.lower() for n in names}
    return one_per_name(c for c in db if c["name"].lower() in want or c["name"].split(" // ")[0].lower() in want)


def parse_collection(text):
    """{lowercase name: [name, copies]} from lines like "Sol Ring", "1 Sol Ring" or "1 Sol Ring (C21) 263"."""
    counts = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(?:(\d+)x?\s+)?(.+?)(?:\s+\([^)]+\).*)?\s*$", line)
        if m and m.group(2).strip():
            name = m.group(2).strip()
            counts.setdefault(name.lower(), [name, 0])[1] += int(m.group(1) or 1)
    return counts


def owned_cards(home):
    load_db()
    collection = home / "Cards.txt"
    counts = parse_collection(collection.read_text() if collection.exists() else "")
    out = []
    for c in db:
        n = counts.get(c["name"].lower()) or counts.get(c["name"].split(" // ")[0].lower())
        if n:
            out.append({**c, "owned": n[1]})
    return one_per_name(out)


def replace_collection(home, body):
    """Save a new Cards.txt and record which cards gained copies since the previous one."""
    collection = home / "Cards.txt"
    new = parse_collection(body.decode("utf-8", "replace"))
    added = {}
    if collection.exists():
        old = parse_collection(collection.read_text())
        added = {name: n - old.get(k, [0, 0])[1] for k, (name, n) in new.items() if n > old.get(k, [0, 0])[1]}
        write_atomic(home / "additions.json", json.dumps({"date": datetime.date.today().isoformat(), "cards": added}))
    collection.write_bytes(body)
    return added


def slim_edhrec(page):
    """The parts of an EDHREC page the client uses: card lists as [name, synergy, inclusion]."""
    lists = []
    for cl in page.get("container", {}).get("json_dict", {}).get("cardlists", []):
        cards = [[c["name"], round(c.get("synergy") or 0, 3),
                  round(c["num_decks"] / c["potential_decks"], 3) if c.get("potential_decks") else 0]
                 for c in cl.get("cardviews", [])]
        lists.append({"header": cl.get("header"), "cards": cards})
    panels = page.get("panels") or {}
    deck = [c for cs in ((page.get("deck") or {}).get("cards") or {}).values() for c in cs]
    return {"lists": lists, "themes": panels.get("taglinks") or [], "curve": panels.get("mana_curve"), "deck": deck}


def edhrec(path):
    """A slimmed EDHREC page, cached on disk for a week; pages EDHREC doesn't have are cached as empty."""
    file = CACHE / (path.replace("/", "__") + ".json")
    if file.exists() and time.time() - file.stat().st_mtime < MAX_AGE:
        cached = file.read_bytes()
        if not cached.startswith(b'{"lists": [], "themes": [], "curve": null, "deck": []}'):  # empty: a redirect cached before they were followed
            return cached
    try:
        url = path
        for _ in range(3):  # a pair named in the other order is {"redirect": "/commanders/<canonical>"}
            with get(f"https://json.edhrec.com/pages/{url}.json") as r:
                page = json.load(r)
            if "redirect" not in page:
                break
            url = page["redirect"].strip("/")
        body = json.dumps(slim_edhrec(page))
    except urllib.error.HTTPError as e:
        if e.code not in (403, 404):
            raise
        body = json.dumps({"lists": [], "themes": [], "curve": None, "deck": [], "missing": True})
    except Exception:
        if file.exists():
            return file.read_bytes()  # stale beats nothing
        raise
    CACHE.mkdir(exist_ok=True)
    write_atomic(file, body)
    return body.encode()


def combos(req):
    """Commander Spellbook combos in a deck and one card away, cached for a day.
    req: {"commanders": [names], "main": [names]}"""
    body = json.dumps({"commanders": [{"card": n} for n in sorted(req["commanders"])],
                       "main": [{"card": n} for n in sorted(req["main"])]}).encode()
    file = CACHE / f"spellbook__{hashlib.sha1(body).hexdigest()}.json"
    if file.exists() and time.time() - file.stat().st_mtime < 86400:
        return file.read_bytes()
    out, url = {"included": [], "almostIncluded": []}, "https://backend.commanderspellbook.com/find-my-combos"
    while url:
        r = urllib.request.Request(url, data=body, headers={**HEADERS, "Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=60) as resp:
            page = json.load(resp)
        for key in out:
            out[key] += [{
                "id": c["id"],
                "cards": [u["card"]["name"] for u in c["uses"]],
                "produces": [p["feature"]["name"] for p in c["produces"]],
                "mv": c.get("manaValueNeeded"),
                "popularity": c.get("popularity") or 0,
                "prereq": "\n".join(x for x in (c.get("easyPrerequisites"), c.get("notablePrerequisites")) if x),
                "steps": c.get("description", ""),
            } for c in page["results"].get(key, [])]
        url = page.get("next")
    text = json.dumps(out)
    CACHE.mkdir(exist_ok=True)
    write_atomic(file, text)
    return text.encode()


def read_json(path):
    return json.loads(path.read_text()) if path.exists() else {}


def update_json(path, lock, key, value):
    """Set (or with value None, delete) one key of a JSON object file."""
    with lock:
        data = read_json(path)
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
        write_atomic(path, json.dumps(data))


def decks_zip(home):
    """A zip of every deck as a plain text decklist, in the sections the import dialog reads back."""
    decks = read_json(home / "decks.json")
    out, used = io.BytesIO(), set()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, d in sorted(decks.items()):
            qty = d.get("qty") or {}
            lines = []
            cmdrs = [n for n in (d.get("commander"), d.get("partner")) if n]
            if cmdrs:
                lines += ["Commander", *(f"1 {n}" for n in cmdrs), ""]
            lines += ["Deck", *(f"{qty.get(n, 1)} {n}" for n in sorted(d.get("cards", []))), ""]
            if d.get("maybe"):
                lines += ["Maybeboard", *(f"1 {n}" for n in d["maybe"]), ""]
            base = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" .") or "deck"
            file, i = base, 2
            while file.lower() in used:
                file, i = f"{base} {i}", i + 1
            used.add(file.lower())
            folder = re.sub(r'[\\/:*?"<>|]+', "_", d.get("folder") or "").strip(" .")
            z.writestr(f"{folder}/{file}.txt" if folder else f"{file}.txt", "\n".join(lines))
    return out.getvalue()


# --- accounts ---------------------------------------------------------------------------

class Refused(Exception):
    """A request that can't be done, with the reason shown to the user."""


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt, hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 300_000).hex()


def check_password(user, password):
    salt, digest = (user["salt"], user["hash"]) if user else ("00" * 16, "")
    return hmac.compare_digest(hash_password(password, salt)[1], digest) and bool(user)  # hashes even for unknown names


def valid_password(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise Refused(f"Passwords need at least {MIN_PASSWORD} characters.")
    return password


def save_user(name, password=None, admin=None):
    """Create or change an account (call with auth_lock held). The first account ever made is an
    admin and takes over the decks and collection from before accounts existed."""
    users = read_json(USERS)
    first = not users
    user = users.setdefault(name, {"admin": False, "created": datetime.date.today().isoformat()})
    if password is not None:
        user["salt"], user["hash"] = hash_password(password)
    if admin is not None or first:
        user["admin"] = admin or first
    home = DATA / name
    home.mkdir(parents=True, exist_ok=True)
    if first:
        for f in USER_FILES:
            if (HERE / f).exists():
                (HERE / f).replace(home / f)
    write_atomic(USERS, json.dumps(users, indent=1))


def setup_accounts():
    """On the very first start, an admin account (DECKBUILDER_ADMIN, default "admin") with
    DECKBUILDER_ADMIN_PASSWORD or a random password printed to the log."""
    with auth_lock:
        if read_json(USERS):
            return
        name = os.environ.get("DECKBUILDER_ADMIN", "admin").lower()
        password = os.environ.get("DECKBUILDER_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
        save_user(name, password, admin=True)
    if not os.environ.get("DECKBUILDER_ADMIN_PASSWORD"):
        print(f"created admin account {name!r}, password {password!r}: change it after logging in", flush=True)


def new_session(name):
    token = secrets.token_urlsafe(32)
    with auth_lock:
        sessions = {t: s for t, s in read_json(SESSIONS).items() if s["expires"] > time.time()}
        sessions[token] = {"user": name, "expires": time.time() + SESSION_AGE}
        write_atomic(SESSIONS, json.dumps(sessions))
    return token


def drop_sessions(keep=lambda token, s: False):
    with auth_lock:
        write_atomic(SESSIONS, json.dumps({t: s for t, s in read_json(SESSIONS).items() if keep(t, s)}))


def session_user(token):
    """The account name a session cookie belongs to, or None."""
    s = read_json(SESSIONS).get(token) if token else None
    if not s or s["expires"] < time.time() or s["user"] not in read_json(USERS):
        return None
    return s["user"]


def users_list():
    out = []
    for name, u in sorted(read_json(USERS).items()):
        decks = read_json(DATA / name / "decks.json")
        out.append({"name": name, "admin": u["admin"], "created": u.get("created"), "decks": len(decks),
                    "collection": (DATA / name / "Cards.txt").exists()})
    return out


def manage_users(me, req):
    """Admin actions: {"action": "add" | "password" | "admin" | "delete", "name": ..., ...}."""
    name = str(req.get("name", "")).strip().lower()
    with auth_lock:
        users = read_json(USERS)
        if req["action"] == "add":
            if not USERNAME.fullmatch(name):
                raise Refused("User names are up to 32 lowercase letters, digits, dots, dashes or underscores.")
            if name in users:
                raise Refused(f"There is already a user called {name}.")
            save_user(name, valid_password(req.get("password")), bool(req.get("admin")))
            return
        if name not in users:
            raise Refused(f"No user called {name}.")
        if req["action"] == "password":
            save_user(name, valid_password(req.get("password")))
        elif req["action"] == "admin":
            if name == me:
                raise Refused("You can't change your own admin rights.")
            save_user(name, admin=bool(req.get("admin")))
        elif req["action"] == "delete":
            if name == me:
                raise Refused("You can't delete your own account.")
            del users[name]
            write_atomic(USERS, json.dumps(users, indent=1))
            if (DATA / name).exists():  # kept in users/.deleted in case it was a mistake
                (DATA / ".deleted").mkdir(exist_ok=True)
                (DATA / name).replace(DATA / ".deleted" / f"{name}-{int(time.time())}")
        else:
            raise Refused("Unknown action.")
    if req["action"] in ("password", "delete"):
        drop_sessions(lambda t, s: s["user"] != name)  # log them out everywhere


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(HERE), **kwargs)  # not the working directory

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")  # revalidate so updates show up without a hard reload
        super().end_headers()

    def token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "session":
                return v
        return None

    def cookie(self, token, age):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return {"Set-Cookie": f"session={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Lax{secure}"}

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        user = session_user(self.token())
        if path in ("/", "/index.html"):  # the app, or the login page when logged out
            return self.send(200, (HERE / ("index.html" if user else "login.html")).read_bytes(), "text/html; charset=utf-8")
        if path == "/favicon.svg":
            return super().do_GET()
        if not user:
            return self.send(401, b'{"error": "Log in first."}')
        home = DATA / user
        if path == "/me.json":
            return self.send(200, json.dumps({"name": user, "admin": read_json(USERS)[user]["admin"]}).encode())
        if path == "/users.json":
            if not read_json(USERS)[user]["admin"]:
                return self.send(403, b'{"error": "Admins only."}')
            return self.send(200, json.dumps(users_list()).encode())
        if path == "/owned.json":
            return self.send(200, json.dumps(owned_cards(home)).encode())
        if path in ("/decks.json", "/additions.json", "/state.json"):
            file = home / path[1:]
            return self.send(200, file.read_bytes() if file.exists() else b"{}")
        if path == "/decks.zip":
            day = datetime.date.today().isoformat()
            return self.send(200, decks_zip(home), "application/zip", {"Content-Disposition": f'attachment; filename="decks-{day}.zip"'})
        if path == "/strategies.json":
            return self.send(200, strategies_json())
        if path == "/commanders.json":  # names Scryfall's is:commander matches
            load_db()
            return self.send(200, json.dumps([c["name"] for c in db if c["commander"]]).encode())
        if STATIC.fullmatch(path):
            return super().do_GET()
        m = EDHREC_PATH.fullmatch(path)
        if not m:
            return self.send(404, b"{}")
        try:
            self.send(200, edhrec(m.group(1)))
        except Exception as e:
            self.send(502, str(e).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            return self.post(urllib.parse.urlsplit(self.path).path, body)
        except Refused as e:
            return self.send(400, json.dumps({"error": str(e)}).encode())

    def post(self, path, body):
        if path == "/login":  # {"name": ..., "password": ...}
            req = json.loads(body)
            name = str(req.get("name", "")).strip().lower()
            if not check_password(read_json(USERS).get(name), str(req.get("password", ""))):
                time.sleep(1)  # slows down guessing
                raise Refused("Wrong user name or password.")
            return self.send(200, b"{}", headers=self.cookie(new_session(name), SESSION_AGE))
        if path == "/logout":
            token = self.token()
            drop_sessions(lambda t, s: t != token)
            return self.send(200, b"{}", headers=self.cookie("", 0))
        user = session_user(self.token())
        if not user:
            return self.send(401, b'{"error": "Log in first."}')
        home = DATA / user
        if path == "/password":  # {"old": ..., "new": ...}; logs out the user's other browsers
            req = json.loads(body)
            if not check_password(read_json(USERS)[user], str(req.get("old", ""))):
                time.sleep(1)
                raise Refused("Your current password is wrong.")
            with auth_lock:
                save_user(user, valid_password(req.get("new")))
            token = self.token()
            drop_sessions(lambda t, s: s["user"] != user or t == token)
            return self.send(200, b"{}")
        if path == "/users.json":
            if not read_json(USERS)[user]["admin"]:
                return self.send(403, b'{"error": "Admins only."}')
            manage_users(user, json.loads(body))
            return self.send(200, json.dumps(users_list()).encode())
        if path == "/Cards.txt":  # replace the collection, returns {name: copies gained}
            return self.send(200, json.dumps(replace_collection(home, body)).encode())
        if path == "/cards.json":  # database entries for a JSON list of names
            load_db()
            return self.send(200, json.dumps(find_cards(json.loads(body))).encode())
        if path == "/decks.json":  # {"name": ..., "deck": {...}} saves one deck, "deck": null deletes it
            req = json.loads(body)
            update_json(home / "decks.json", decks_lock, req["name"], req["deck"])
            return self.send(200, b"{}")
        if path == "/state.json":  # {"key": ..., "value": ...} the user's settings, shared across their devices
            req = json.loads(body)
            update_json(home / "state.json", state_lock, req["key"], req["value"])
            return self.send(200, b"{}")
        if path == "/combos.json":
            try:
                return self.send(200, combos(json.loads(body)))
            except Exception as e:
                return self.send(502, json.dumps(str(e)).encode())
        self.send(404, b"{}")

    def send(self, code, body, kind="application/json", headers={}):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if sys.argv[1:2] == ["passwd"]:  # python server.py passwd NAME [--admin]
    import getpass
    name = sys.argv[2].lower()
    if not USERNAME.fullmatch(name):
        sys.exit("User names are up to 32 lowercase letters, digits, dots, dashes or underscores.")
    password = getpass.getpass(f"New password for {name}: ")
    try:
        valid_password(password)
    except Refused as e:
        sys.exit(str(e))
    with auth_lock:
        save_user(name, password, True if "--admin" in sys.argv else None)
    drop_sessions(lambda t, s: s["user"] != name)
    print(f"saved {name}")
    sys.exit()

setup_accounts()
load_db()
http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
