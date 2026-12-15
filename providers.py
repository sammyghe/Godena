"""Godena providers: sign-up and check loop for real local trades.

Pilot (Dec 2026): Kampala plumbers first, then electricians.

The loop, in plain words:
  1. SIGN UP   A plumber joins over WhatsApp, Telegram or POST /api/join.
               They land as "pending". Pending people are NOT shown in search.
  2. CHECK     No staff needed: their own number is confirmed (they joined from
               it on WhatsApp, or shared it with the Telegram button) AND two
               different customers send VOUCH <ref>. Then they are "verified"
               and show in search. A checker can also pass them by hand (OK <ref>).
  3. STAY      Every 90 days they must confirm they still take jobs
               (reply STILL <ref>). If not, they go "stale" and are hidden.
  4. RATE      After a handoff people rate them. Three or more ratings that
               average under 2.5 make them "flagged" (hidden until re-checked).
  5. LEAVE     STOP <ref> from their own number removes them and blanks
               the phone number.

Godena never touches money: no prices, booking or payment here. It finds,
checks, connects and steps back.

The ledger is data/providers.json (git-native, public, by consent).
All rules here are plain code: no AI, no database, no API key.
"""

import datetime as _dt
import hashlib
import re

LEDGER_PATH = "data/providers.json"

# Which trades the pilot accepts, and how each is searched.
TRADES = {
    "plumber": {
        "skill_primary": "plumbing",
        "tags": ["plumbing", "plumber", "pipes", "water", "repair"],
        "label": "Plumber",
    },
    "electrician": {
        "skill_primary": "electrical",
        "tags": ["electrical", "electrician", "wiring", "power", "install"],
        "label": "Electrician",
    },
}
TRADE_WORDS = {
    "1": "plumber", "plumber": "plumber", "plumbing": "plumber", "fundi wa maji": "plumber",
    "2": "electrician", "electrician": "electrician", "electrical": "electrician",
    "fundi wa umeme": "electrician",
}

CITY = "kampala"
COUNTRY = "uganda"
STALE_DAYS = 90
VOUCHES_NEEDED = 2
FLAG_MIN_RATINGS = 3
FLAG_BELOW = 2.5

STATUSES = ("pending", "verified", "stale", "flagged", "rejected", "removed")
LISTED = ("verified",)

CONSENT = (
    "By joining you agree that Godena keeps your name, trade, area and phone number "
    "in its open, public registry, and shows them to people looking for help once "
    "you are checked. Reply STOP <ref> at any time to be removed."
)


def today():
    return _dt.date.today().isoformat()


def ug_phone(raw):
    """Return a Ugandan number as 256XXXXXXXXX (12 digits), or None."""
    if not raw:
        return None
    d = re.sub(r"\D", "", str(raw).split("@")[0])
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("0") and len(d) == 10:
        d = "256" + d[1:]
    elif len(d) == 9 and d[0] in "37":
        d = "256" + d
    if len(d) == 12 and d.startswith("256") and d[3] in "37":
        return d
    return None


def make_ref():
    """Random ref. It must not be worked back into a phone number."""
    import secrets
    return "G-" + secrets.token_hex(3).upper()


def clean_name(raw):
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    name = re.sub(r"[^\w\s.'&-]", "", name)
    return name[:60]


def clean_area(raw):
    return re.sub(r"\s+", " ", str(raw or "")).strip()[:40]


def uid_hash(uid):
    """Short private tag for a chat id, so a Telegram user can STILL/STOP their own entry."""
    return hashlib.sha1(f"godena:{uid}".encode()).hexdigest()[:12] if uid else None


def new_signup(trade, name, area, phone, source, phone_confirmed=False, now=None, uid=None):
    """Build a pending record. Returns (record, error). Error is plain words."""
    trade = TRADE_WORDS.get(str(trade or "").strip().lower(), str(trade or "").strip().lower())
    if trade not in TRADES:
        return None, "We only take plumbers and electricians for now."
    name = clean_name(name)
    if len(name) < 2:
        return None, "Please send your name or business name."
    area = clean_area(area)
    if len(area) < 2:
        return None, "Please send your area in Kampala, for example Ntinda or Makindye."
    p = ug_phone(phone)
    if not p:
        return None, "Please send a Ugandan phone number, for example 0772 123456."
    now = now or today()
    ref = make_ref()
    return {
        "ref": ref,
        "trade": trade,
        "name": name,
        "area": area,
        "city": CITY,
        "phone": p,
        "source": source,
        "phone_confirmed": bool(phone_confirmed),
        "uid_hash": uid_hash(uid),
        "consent": True,
        "status": "pending",
        "joined": now,
        "checked_by": None,
        "check_date": None,
        "last_confirmed": now,
        "flagged_at": None,
        "vouches": [],
        "note": "",
    }, None


def event(kind, ref, by, when=None, note=""):
    """kind: check_ok | check_no | still | stop | vouch. 'by' is a phone, a chat tag or a name."""
    when = when or today()
    eid = hashlib.sha1(f"{kind}:{ref}:{by}:{when}".encode()).hexdigest()[:10]
    return {"id": eid, "kind": kind, "ref": ref.upper(), "by": str(by), "date": when, "note": note}


def merge(ledger, signups=(), events=()):
    """Add new sign-ups and apply events. Idempotent: safe to run twice."""
    by_ref = {r["ref"]: r for r in ledger.get("providers", [])}
    seen = set(ledger.get("events_seen", []))
    added = 0
    for s in signups:
        r = by_ref.get(s["ref"])
        if r is None:
            same = [x for x in by_ref.values()
                    if x.get("phone") == s["phone"] and x["trade"] == s["trade"]]
            if same:
                continue          # already joined with this number and trade
            by_ref[s["ref"]] = dict(s)
            added += 1
        elif r["status"] == "removed":
            # They chose to leave; a new sign-up from the same number re-joins.
            r.update({k: s[k] for k in ("name", "area", "phone", "source", "joined")})
            r.update({"status": "pending", "checked_by": None, "check_date": None,
                      "last_confirmed": s["joined"], "phone_confirmed": s["phone_confirmed"]})
            added += 1
    applied = 0
    for e in sorted(events, key=lambda x: x["date"]):
        if e["id"] in seen:
            continue
        r = by_ref.get(e["ref"])
        seen.add(e["id"])
        if r is None:
            continue
        k = e["kind"]
        if k == "check_ok" and r["status"] != "removed":
            if r["status"] == "rejected":
                r["status"] = "pending"
            r["checked_by"], r["check_date"] = e["by"], e["date"]
            if r.get("flagged_at"):
                # A new check after a flag starts the rating window again.
                r["rating_base"] = {"sum": r.get("rating_sum", 0), "count": r.get("rating_count", 0)}
            r["last_confirmed"] = max(r.get("last_confirmed") or "", e["date"])
            r["note"] = e.get("note", "")
        elif k == "check_no" and r["status"] != "removed":
            r.update({"status": "rejected", "phone": None, "uid_hash": None,
                      "note": e.get("note") or "did not pass the check"})
        elif k == "still" and r["status"] != "removed" and e["by"] in (r["phone"], r.get("uid_hash")):
            r["last_confirmed"] = max(r.get("last_confirmed") or "", e["date"])
        elif k == "vouch" and r["status"] not in ("removed", "rejected") \
                and e["by"] not in (r.get("phone"), r.get("uid_hash")):
            v = r.setdefault("vouches", [])
            if e["by"] in [x["by"] for x in v]:
                continue
            v.append({"by": e["by"], "date": e["date"]})
        elif k == "confirm_phone" and e["by"] == r.get("phone"):
            r["phone_confirmed"] = True
        elif k == "stop" and e["by"] in (r["phone"], r.get("uid_hash")):
            r.update({"status": "removed", "phone": None, "uid_hash": None,
                      "name": "", "area": "", "note": "removed at their request"})
        else:
            continue
        applied += 1
    ledger["providers"] = sorted(by_ref.values(), key=lambda r: (r["joined"], r["ref"]))
    ledger["events_seen"] = sorted(seen)
    return added, applied


def apply_checks(ledger, ratings=None, now=None):
    """Move every record to the status the rules say. Returns counts by status."""
    now = _dt.date.fromisoformat(now or today())
    ratings = ratings or {}
    for r in ledger.get("providers", []):
        if r["status"] in ("removed", "rejected"):
            continue
        if not r.get("phone"):
            r["status"] = "removed"
            continue
        rt = ratings.get(slug_for(r))
        if rt is not None:
            r["rating_sum"] = float(rt.get("sum") or 0)
            r["rating_count"] = int(rt.get("count") or 0)
        tot_s, tot_c = float(r.get("rating_sum") or 0), int(r.get("rating_count") or 0)
        r["rating_avg"] = round(tot_s / tot_c, 2) if tot_c else None
        base = r.get("rating_base") or {}
        cnt = tot_c - int(base.get("count") or 0)          # ratings since the last re-check
        avg = (tot_s - float(base.get("sum") or 0)) / cnt if cnt > 0 else None
        if cnt >= FLAG_MIN_RATINGS and avg < FLAG_BELOW and not r.get("flagged_at"):
            r["flagged_at"] = now.isoformat()
        # A flag clears only with a human check after the flag date.
        if r.get("flagged_at") and not (r.get("check_date") and r["check_date"] > r["flagged_at"]):
            r["status"] = "flagged"
            continue
        if r.get("flagged_at"):
            r["flagged_at"] = None
        v = r.get("vouches") or []
        if not r.get("checked_by") and r.get("phone_confirmed") and len(v) >= VOUCHES_NEEDED:
            r["checked_by"] = f"{len(v)} customer vouches"
            r["check_date"] = sorted(x["date"] for x in v)[VOUCHES_NEEDED - 1]
        if not r.get("checked_by"):
            r["status"] = "pending"
            continue
        last = max(r.get("last_confirmed") or "", r.get("check_date") or "")
        age = (now - _dt.date.fromisoformat(last)).days if last else 9999
        r["status"] = "stale" if age > STALE_DAYS else "verified"
    counts = {s: 0 for s in STATUSES}
    for r in ledger.get("providers", []):
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    ledger["updated"] = now.isoformat()
    ledger["counts"] = counts
    return counts


def slug_for(r):
    base = re.sub(r"[^a-z0-9]+", "-", (r.get("name") or "x").lower()).strip("-")[:40]
    return f"{r['trade']}-{base}-{r['ref'].lower()}"


def to_agent(r):
    """Shape a verified record like a snapshot entry so search can rank it."""
    t = TRADES[r["trade"]]
    area = r["area"].lower()
    return {
        "name": f"{r['name']}",
        "slug": slug_for(r),
        "tier": 1,
        "skill_primary": t["skill_primary"],
        "skill_tags": t["tags"] + [area, CITY, COUNTRY],
        "location": CITY,
        "neighborhood": r["area"],
        "country": COUNTRY,
        "phone": "+" + r["phone"],
        "whatsapp": f"https://wa.me/{r['phone']}",
        "source": "godena_checked",
        "entity_type": "service",
        "claimed": True,
        "verification": "godena_checked",
        "last_verified": r.get("check_date"),
        "reputation_score": 20,
        "ref": r["ref"],
        "trade_label": t["label"],
    }


def listed_agents(ledger):
    return [to_agent(r) for r in ledger.get("providers", []) if r["status"] in LISTED]


def empty_ledger():
    return {"providers": [], "events_seen": [], "updated": today(), "counts": {}}
