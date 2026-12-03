# Geev → Telegram alerts

Get a Telegram notification (photo, title, description, city, distance, condition,
link) as soon as a new **free donation** that matches your criteria is posted on
[Geev](https://www.geev.com). You set everything up from Telegram: keywords,
categories, location and radius.

- **No Geev account or password needed.** It reads the same public search API the
  geev.com website uses (`prod.geev.fr/v2/search/items/geo`).
- **No dependencies.** It uses only the Python standard library (Python 3.9+).

## Run it 24/7 on GitHub Actions (free)

The workflow [`.github/workflows/geev-bot.yml`](.github/workflows/geev-bot.yml)
keeps the bot running non-stop. Each job runs for about 5h40, saves its state,
and starts the next job. An hourly schedule restarts the chain if it ever breaks.

**Your data is never public.** Alerts, chat id and locations are encrypted
(AES-256) with your `STATE_KEY` secret and stored on the `state` branch. The bot
also hides places, ids and titles in the (public) Actions logs.

### One-time setup

1. **Telegram token.** Create a bot with **@BotFather** (`/newbot`) and copy its token.
2. **Encryption key.** Run this in PowerShell. It generates a random key and copies
   it to your clipboard:
   ```powershell
   $b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b) | Set-Clipboard
   ```
3. **Add the secrets.** In the repo, go to **Settings → Secrets and variables → Actions →
   New repository secret** and add:
   | Secret | Value |
   |---|---|
   | `TELEGRAM_TOKEN` | the BotFather token |
   | `STATE_KEY` | the key from step 2. Keep a copy: if you lose or change it, your saved alerts can't be read anymore |
   | `TELEGRAM_CHAT_ID` | *(optional, add it after step 5)* your chat id |
4. **Start it.** Go to **Actions → Geev bot → Run workflow**.
5. **Talk to your bot.** Send `/start` in Telegram. The bot replies with your
   **chat id**. Add it as the `TELEGRAM_CHAT_ID` secret so nobody else can use the bot.

Optional **variables** (same page, *Variables* tab): `GEEV_POLL_INTERVAL`,
`GEEV_PAGES`, `GEEV_STRICT_KEYWORDS` (see Settings below).

> Don't run the bot on your PC and on Actions at the same time with the same
> token. Telegram only lets one copy of a bot receive messages at a time.

## Run it on your PC instead (5 minutes)

1. **Create the Telegram bot.** In Telegram, open **@BotFather**, send `/newbot`,
   choose a name, and copy the **token**.
2. **Configure.** Double-click `start.bat`. The first run creates `.env` and opens it.
   Paste the token after `TELEGRAM_TOKEN=`, save, and close.
3. **Run.** Double-click `start.bat` again, or run:
   ```powershell
   python geev_bot.py
   ```
4. **Talk to your bot.** Open it in Telegram and send `/start`. The first chat that
   messages the bot becomes its owner, and the console prints your chat id. Put that
   id in `TELEGRAM_CHAT_ID=` in `.env` so nobody else can ever use the bot.

## Profil, envies et pépites

`/profil` règle ce que tu ne veux surtout pas rater :

- **Tailles** (ex : M, L) : les vêtements qui indiquent clairement une autre taille (ou une taille enfant) sont ignorés.
- **Envies** (ex : `casque bluetooth`) : cherchées en permanence, même sans alerte. Chaque trouvaille envoie
  l'annonce puis un rappel toutes les 60 s (10 fois) jusqu'à **✅ J'ai vu** ou `/stop`.
- **Pépites** : envoie aussi les très bons objets hors de tes filtres (marques connues, casques, téléphones,
  ordinateurs, consoles, vélos… en bon état). Les très bonnes déclenchent aussi les rappels.
- **Lieu et rayon** propres au profil.

Réglages facultatifs : `GEEV_URGENT_EVERY` (secondes), `GEEV_URGENT_REPEATS` (0 = pas de rappel).
Ton profil est stocké dans l'état chiffré, jamais en clair sur GitHub.

## Using it

| Command | What it does |
|---|---|
| `/new` | Step-by-step setup: keywords → categories (buttons) → place (city, postcode or 📍 location pin) → radius (1–50 km) |
| `/new veste, jean` | Shortcut: starts with these keywords already filled in |
| `/alerts` | List your alerts, each with ⏸ Pause · 📏 Radius · 🔍 Last 5 · 🗑 Delete buttons |
| `/check` | Check right now instead of waiting |
| `/pause` / `/resume` | Mute or unmute all alerts |
| `/status` | Last check, number of alerts, errors |

Examples:
- **All clothes near me**: `/new` → *No keyword* → 👕 Mode → *Tout Mode* → Validate → send location → 5 km
- **Only "vélo" in Paris 15**: `/new vélo` → *All categories* → `Paris 15` → 10 km

Creating an alert does **not** flood you with what's already online. It records the
current listings and only sends **new** ones. Tap 🔍 to preview the latest ones.

## Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `GEEV_POLL_INTERVAL` | `180` | Seconds between checks (min 60). Please stay ≥ 120 to be gentle with Geev. |
| `GEEV_PAGES` | `2` | Pages of 20 results read per search |
| `GEEV_STRICT_KEYWORDS` | `0` | `0` = Geev's smart search ("veste" also finds manteaux). `1` = the title must contain the keyword |

## Files

- `geev_bot.py`: the bot
- `state.json`: your alerts and already-seen listings (created automatically; delete it to reset)
- `detections.jsonl`: a log of every listing that was sent

## Notes

- Only **donations** are tracked (not paid "sales"). Reserved or given items are skipped.
- On your PC, the bot must stay running to send alerts. On GitHub Actions there's
  a gap of a few seconds to a few minutes between two jobs (about every 5h40).
  Messages sent during that gap are handled when the next job starts.
- GitHub's terms are aimed at CI/CD, so running a bot non-stop on Actions is a gray
  area. If GitHub ever objects, run it on a PC, a Raspberry Pi or a small VPS instead.
- This uses an undocumented Geev API. It may change without notice. Keep the check
  interval reasonable and use it for personal alerts only.
- The `geev-unofficial-api` Python package was **not** used: it needs a request-signing
  key (`GEEV_SIGNING_KEY`) taken from Geev's Android app, which the package doesn't
  provide. Public search doesn't need it.
