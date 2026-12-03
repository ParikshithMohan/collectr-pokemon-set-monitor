# Collectr Pokemon Set Monitor

24/7 cloud monitor for English and Japanese Pokemon card sets on Collectr (`app.getcollectr.com`), running on GitHub Actions even when your PC is off and pushing alerts to your phone via [ntfy](https://ntfy.sh).

## What it tracks
- **New sets** added to Collectr English (`?language=english`) or Japanese (`?language=japanese`) pages.
- **Card-count changes** (`number_of_cards_in_group`) on any existing English or Japanese set.

## What it logs
Every detection is appended to `changes_log.json` before the notification is sent, so nothing is
lost if the push fails. A set-level entry carries the Collectr set URL, the Scrydex expansion
search URL and the Rare Candy search URL. A card-level entry carries the card's own Collectr
product URL, its number, rarity, price and image URL. The local pipeline reads this file first
when it drains the holding, so a set detected while the PC was off is still queued.

## Phone setup
1. Install the **ntfy** app on iOS or Android.
2. Tap **+** to subscribe to your private topic (kept in the repository's `NTFY_TOPIC` secret).
3. Whenever a change is detected, GitHub Actions pushes a notification to that topic and updates `baseline.json`.
