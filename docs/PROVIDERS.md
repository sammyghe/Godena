# Providers: plumber and electrician sign-up and check loop

Pilot (Sammy's decision, 15 Dec 2026): **Kampala plumbers first, then electricians.**
Godena never touches money. It finds, checks, connects and steps back.

## The loop

| Step | Who | How | Result |
|---|---|---|---|
| 1. Sign up | Plumber | Bot: send `4` or `join` (WhatsApp or Telegram). Or `POST /api/join` | Pending, with a ref like `G-6E4602`. Kept in the open registry by consent, not shown in search |
| 2. Check | No staff | Their own number is confirmed (joined from it on WhatsApp, or tapped 'Share my number' on Telegram), and 2 different customers send `VOUCH G-6E4602` | Verified, shown in search |
| 2b. Hand check (optional) | A checker | Bot: `OK G-6E4602 note` or `NO G-6E4602 reason` | Verified, or rejected |
| 3. Stay | Plumber | Every 90 days, bot: `STILL G-6E4602` | Stays verified. After 90 days with no reply: stale, hidden |
| 4. Rate | Customer | After contact, bot: `RATE 1-5` | 3+ ratings since the last check averaging under 2.5: flagged, hidden until a new check |
| 5. Leave | Plumber | Bot: `STOP G-6E4602` | Removed: phone, name and area blanked. A rejected check also blanks the phone |

Checkers send `PENDING` to the bot to see who is waiting (name, area, phone).

## Where things live

- Rules: `providers.py` (plain code, no AI).
- Ledger: `data/providers.json` (public, by consent at sign-up).
- Sync: `.github/workflows/providers.yml` runs every 2 hours. It pulls new sign-ups from the Space
  (owner check with the existing `HF_TOKEN`), applies the rules and commits the ledger.
  The Space reloads the ledger every 30 minutes, so a check shows in search within about 2.5 hours.
- Limits: `/api/join` takes 5 sign-ups an hour from one address. Refs are random.
- Public view: `GET /api/providers` (counts and checked providers).

## Checks by hand (no bot)

```
python seeders/sync_providers.py --check G-6E4602 --by "Kasule" --note "called, confirmed Ntinda"
python seeders/sync_providers.py --reject G-6E4602 --by "Kasule" --note "not a plumber"
```

## Setup

- No setup needed. Vouches do the checking.
- `CHECKERS` (optional Space secret): comma list of checker phones (2567XXXXXXXX) or Telegram chat ids.
  Default is Sammy's business number, so he can pass or reject anyone by hand.
- Why vouches: the same idea as references on marketplaces. Real customers vouch, ratings catch bad ones later, and a hand check stays possible.
