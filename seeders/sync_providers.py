"""Sync and check Godena providers (plumbers, electricians). Plain code, no AI.

Run by .github/workflows/providers.yml every 2 hours:
  1. Pull new sign-ups, events and ratings from the Space (owner only, uses HF_TOKEN).
  2. Merge them into data/providers.json.
  3. Apply the check rules in providers.py (pending, verified, stale, flagged).

Manual use (Sammy, a checker or a Claude session):
  python seeders/sync_providers.py --check G-1A2B3C --by "Kasule" --note "called, confirmed Ntinda"
  python seeders/sync_providers.py --reject G-1A2B3C --by "Kasule" --note "not a plumber"
  python seeders/sync_providers.py --offline        # rules only, no Space call
"""

import argparse
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import providers as PV  # noqa: E402

LEDGER = os.path.join(ROOT, PV.LEDGER_PATH)
SPACE = os.environ.get("GODENA_SPACE", "https://sammygh-godena.hf.space")


def load():
    try:
        with open(LEDGER, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return PV.empty_ledger()


def save(ledger):
    with open(LEDGER, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=1, ensure_ascii=False, sort_keys=True)
        f.write("\n")


def pull():
    tok = os.environ.get("HF_TOKEN", "")
    if not tok:
        print("no HF_TOKEN: skipping the Space pull")
        return None
    req = urllib.request.Request(f"{SPACE}/api/providers/export",
                                 headers={"Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
    except Exception as e:
        print(f"Space pull failed ({type(e).__name__}): rules still run")
        return None
    if "error" in data:
        print(f"Space said: {data['error']}")
        return None
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--check")
    ap.add_argument("--reject")
    ap.add_argument("--by", default="sammy")
    ap.add_argument("--note", default="")
    a = ap.parse_args()

    ledger = load()
    ratings = {}
    if not a.offline and not (a.check or a.reject):
        data = pull()
        if data:
            added, applied = PV.merge(ledger, data.get("signups", []), data.get("events", []))
            ratings = data.get("ratings", {})
            print(f"pulled: {added} new sign-ups, {applied} events applied")
    if a.check or a.reject:
        ref = (a.check or a.reject).upper()
        kind = "check_ok" if a.check else "check_no"
        _, applied = PV.merge(ledger, [], [PV.event(kind, ref, a.by, note=a.note)])
        print(f"{kind} {ref}: {'applied' if applied else 'not found or already done'}")
    # No Space data: apply_checks keeps the rating totals already in the ledger.
    counts = PV.apply_checks(ledger, ratings or None)
    save(ledger)
    print("counts: " + ", ".join(f"{k} {v}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
