# mtg_deckbuilder

Commander deckbuilder over your own collection:

- **Search**: Scryfall search with owned cards first, sortable by EDHREC synergy for the deck's commander.
- **Fit check**: paste cards, review a whole set, check what the last Cards.txt upload added, or press "Fit?" on any card. Every card is scored against each of your decks (color identity, EDHREC synergy and inclusion, EDHREC's top commanders for the card, creature types the deck is built around, Commander Spellbook combos it completes, partners and backgrounds), with one-click add, swap for a suggested cut (same role first: ramp for ramp, removal for removal), or maybeboard.
- **New sets**: sets released in the last 60 days or being previewed show up as alerts with how many cards fit your decks, and again a few weeks later once EDHREC has data on them.
- **Deck view**: the whole deck on one page as a list (with mana costs and prices), card images, or overlapping stacks; grouped by type, mana value, color, strategy, role or ownership; sorted by mana value, name, price or EDHREC synergy; with stats and history alongside. Click a card for its rules text, ownership, EDHREC stats, roles and strategies (click one to filter the deck), and the other decks running it.
- **Tune deck**: cut candidates, owned upgrades, a diff against EDHREC's average deck, EDHREC themes, and combos in the deck or one card away. Role chips (ramp, card draw, removal... and the deck's top strategies) filter every section, with the deck's count against the usual template.
- **Playtest**: exact opening hand and land drop odds, and sample hands with mulligans.
- **Collection**: shopping list with prices, cards used by more decks than you own copies of, and which of your commanders your collection already covers best.
- **Sidebar**: decklist import (Moxfield, Archidekt, MTGA, plain text), add with autocomplete (`/`, Shift+Enter for a fit check), partner / background commanders, quantities for basics, maybeboard, stats (curve, lands/ramp/draw/removal/wipes from Scryfall's role tags, with + to search for more of each, color sources, Game Changers and two-card combos for brackets, value), a per-deck history with undo, and "Copy unowned" for proxies.
- **Backups**: "Back up all" on the Decks tab downloads a zip with every deck as a text decklist (by folder), in the format Import reads back.
- **Phones**: the deck sidebar becomes a "Deck" tab.
- **Accounts**: a login page in front of everything; each user has their own decks, collection and settings. There's no sign-up: admins add users from the account menu (top right), where everyone can also change their password or log out.

Code: `deckbuilder/server.py` (static files, card database, EDHREC and Commander Spellbook proxies with caches), `deckbuilder/index.html` + `style.css`, and `deckbuilder/js/` (plain scripts sharing globals, loaded in order by `index.html`).

Test: `tests/run.sh` serves a copy of the app with a small fixture collection and drives every feature in headless Chromium (needs Node 18+).

## Deckbuilder hosting (Docker Compose + nginx)

Serves `deckbuilder/` on `127.0.0.1:8000` behind nginx. Everything the server writes lives in the mounted folder and is gitignored, so pulls never touch it: `users.json` (accounts, salted PBKDF2 password hashes), `sessions.json` (logged-in browsers), `users/<name>/` with each user's `Cards.txt`, `decks.json`, `additions.json` (cards gained in the last Cards.txt upload) and `state.json` (settings such as reviewed sets), `cards-db-v5.json`, and the shared `edhrec-cache/` folder (EDHREC pages refreshed weekly, combos daily).

1. Clone and add your collection:
   ```bash
   git clone https://github.com/Bennibraun/mtg_deckbuilder.git ~/mtg_deckbuilder
   cp /path/to/Cards.txt ~/mtg_deckbuilder/deckbuilder/   # or use "Upload Cards.txt" on the page
   ```
2. Start on boot:
   ```bash
   sudo systemctl enable docker
   cd ~/mtg_deckbuilder/deckbuilder && docker compose up -d
   docker compose logs -f   # first start downloads the card database
   ```
3. Logins: the first start creates an admin account called `admin` (or `$DECKBUILDER_ADMIN`) with a random password printed in the log (or `$DECKBUILDER_ADMIN_PASSWORD`). Any decks and Cards.txt from before accounts existed become theirs. Log in, change the password from the account menu, and add users there. Forgot a password? `docker exec -it deckbuilder python server.py passwd NAME` sets a new one (`--admin` to make them admin).
4. nginx site at `/etc/nginx/sites-available/deckbuilder`:
   ```nginx
   server {
       listen 80;
       server_name deck.example.com;
       client_max_body_size 10m;  # Cards.txt uploads
       location / {
           proxy_pass http://127.0.0.1:8000;
           proxy_read_timeout 300s;  # weekly database download on first request
       }
   }
   ```
   ```bash
   sudo ln -s /etc/nginx/sites-available/deckbuilder /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   ```
5. HTTPS, required because the login page sends the password in plain text over HTTP:
   ```bash
   sudo apt install certbot python3-certbot-nginx
   sudo certbot --nginx -d deck.example.com
   ```
6. Auto-update every 15 minutes (`sudo crontab -e`, replace `/home/you`):
   ```
   */15 * * * * cd /home/you/mtg_deckbuilder && git fetch -q && [ "$(git rev-parse HEAD)" != "$(git rev-parse @{u})" ] && git pull -q && docker restart deckbuilder
   ```
   If git refuses with "dubious ownership", put the line in your own crontab instead and add yourself to the docker group (`sudo usermod -aG docker you`, then log in again).
