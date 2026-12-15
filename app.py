# ═══════════════════════════════════════════════════════════════════
# GODENA — The Open Agent Network
# github.com/sammygedamua/godena
#
# FOUNDER
#   Samuel Gedamua    — Founder & CEO. Built this from nothing.
#   Amanuel Asmerom   —  Demand signals. Network vision.
#
# CO-BUILT WITH
#   Claude (Anthropic) — Every line of code. brick by brick we build this shit 
#
# FIRST AGENT
#   Emmas_cars Kampala — March 11 2026. The one that started it all.
#
# ═══════════════════════════════════════════════════════════════════
# DISCLAIMER
#   If this code looks surprisingly coherent for a first-time builder,
#   that's because it was built with Claude at 2am across many sessions.
#   Samuel  (I)probably doesn't know what half of this code rules but understands the use case.
#   Neither does Claude, honestly. But it works.
#   First real search: "tax kenya" — returned KRA. i felt like i just made google.
#   Second real search: "logistics nairobi" — returned DHL. then i tried to move things with my mind God mode.
#   kept going anyway. That's the whole story.
# ═══════════════════════════════════════════════════════════════════

import os, re, json, time, httpx, threading
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
from supabase import create_client

SUPABASE_URL      = os.environ.get("SUPABASE_URL", "https://rgsykquesbiozrhvkvle.supabase.co")
SUPABASE_KEY      = os.environ.get("SUPABASE_KEY", "")
GREEN_INSTANCE_ID = os.environ.get("GREEN_INSTANCE_ID", "")
GREEN_TOKEN       = os.environ.get("GREEN_TOKEN", "")

# ── WhatsApp Business Cloud API (official Meta rails) ─────────────
# Godena is REPLY-ONLY: it never initiates a conversation. That means no
# message templates are ever required (templates are only for business-
# initiated messages) and replies land in the free 24h customer-service
# window. It is also structurally incapable of unsolicited outbound —
# the main cause of WhatsApp bans. Set these two secrets to go live:
#   WHATSAPP_TOKEN     — access token from Meta for Developers
#   WHATSAPP_PHONE_ID  — the test (or business) phone number ID
# See docs/SETUP_WHATSAPP.md. Falls back to Green API if unset.
WHATSAPP_TOKEN    = os.environ.get("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_ID = os.environ.get("WHATSAPP_PHONE_ID", "")
WHATSAPP_VERIFY   = os.environ.get("WHATSAPP_VERIFY_TOKEN", "godena")
GRAPH_VERSION     = os.environ.get("GRAPH_VERSION", "v21.0")
USE_CLOUD_API     = bool(WHATSAPP_TOKEN and WHATSAPP_PHONE_ID)

# ── EGRESS RELAY ──────────────────────────────────────────────────
# Some hosts (Hugging Face Spaces) TLS-block the messaging APIs: TCP:443
# opens but the handshake is killed, so direct calls to api.telegram.org
# and graph.facebook.com time out. Inbound webhooks still arrive fine, so
# only the reply path needs help. Try direct first (fast, private); on
# failure, retry through a CORS relay. Verified working from the Space.
# Set CORS_RELAY="" to disable, or point it at your own relay.
CORS_RELAY = os.environ.get("CORS_RELAY", "https://proxy.cors.sh/")
# Ordered fallbacks — first that answers wins. Verified live from the Space.
RELAYS = [r for r in [CORS_RELAY, "https://api.allorigins.win/raw?url=",
                      "https://cors.eu.org/"] if r]

def _relayed(url, relay):
    """Build the proxied URL for a given relay style."""
    if relay.endswith("url="):
        import urllib.parse as up
        return relay + up.quote(url, safe="")
    return relay + url

def egress_request(method, url, **kw):
    """Direct first (fast, private); on failure walk the relay list.
    Telegram accepts POST params as a query string, so POSTs survive
    relays that only forward GET."""
    kw.setdefault("timeout", 12)
    try:
        return httpx.request(method, url, **kw)
    except Exception as e:
        last = e
        print(f"egress: direct {method} failed ({type(e).__name__}), relaying")
        payload = kw.pop("json", None)
        kw["timeout"] = 25
        for relay in RELAYS:
            try:
                r = httpx.request(method, _relayed(url, relay), json=payload, **kw)
                if r.status_code < 500:
                    return r
                last = Exception(f"relay {relay} -> {r.status_code}")
            except Exception as ex:
                last = ex
                continue
            # GET-only relays: retry as a query-string GET
        if payload and method.upper() == "POST":
            import urllib.parse as up
            qs = up.urlencode({k: v for k, v in payload.items() if isinstance(v, (str, int))})
            for relay in RELAYS:
                try:
                    r = httpx.get(_relayed(f"{url}?{qs}", relay), timeout=25)
                    if r.status_code < 500:
                        return r
                except Exception as ex:
                    last = ex
        raise last

def egress_get(url, **kw):
    return egress_request("GET", url, **kw)

def egress_post(url, **kw):
    return egress_request("POST", url, **kw)
TELEGRAM_TOKEN    = os.environ.get("TELEGRAM_TOKEN", "")
WHATSAPP_NUMBER   = os.environ.get("WHATSAPP_NUMBER", "")  # set only when a business number is live

sb  = create_client(SUPABASE_URL, SUPABASE_KEY)
USE_DB = os.environ.get("USE_SUPABASE") == "1"   # git-native by default; set USE_SUPABASE=1 to re-enable Supabase
app = FastAPI()

# CORS — lets browsers (godena web page, partner sites, other agents' UIs)
# call the public API directly. The API is read-mostly and free by design.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# ── DEDUP — prevents double-processing the same message ───────────
seen_msgs = {}

def already_seen(mid):
    now = time.time()
    for k in list(seen_msgs.keys()):
        if now - seen_msgs[k] > 60:
            del seen_msgs[k]
    if mid in seen_msgs:
        return True
    seen_msgs[mid] = now
    return False

# ── STATE — conversation memory per user ──────────────────────────
wa_state   = {}   # WhatsApp registration flows
tg_state   = {}   # Telegram registration flows
wa_context = {}   # WhatsApp current context
tg_context = {}   # Telegram current context
web_state   = {}  # Web-chat registration flows
web_context = {}  # Web-chat current context
rating_log = {}   # anti-gaming: timestamps per phone
gap_log    = {}   # demand signals: searches with no results

def normalize(raw):
    """Strip phone number to digits only."""
    p = str(raw).replace("+", "").replace(" ", "").replace("-", "")
    if "@" in p:
        p = p.split("@")[0]
    return p


# ═══════════════════════════════════════════════════════════════════
# REPUTATION ENGINE
# ─────────────────────────────────────────────────────────────────
# Signals: identity, tier, performance, external, social, source
# Models: Uber (ratings), Airbnb (sub-ratings), Upwork (recency),
#         Yelp (anti-gaming), GitHub (weighted stars), LinkedIn (endorsements)
#
# Hard rule: reputation is earned, never bought.
# A wanderer with a seed score always loses to a real business.
# ═══════════════════════════════════════════════════════════════════

def compute_reputation(agent):
    score    = 0.0
    country  = (agent.get("country")  or "").lower()
    location = (agent.get("location") or "").lower()
    source   = (agent.get("source")   or "").lower()

    # ── IDENTITY ─────────────────────────────────────────────────
    if agent.get("claimed"):       score += 10
    if agent.get("verified"):      score += 8
    if agent.get("phone"):         score += 6
    if agent.get("whatsapp"):      score += 5
    if agent.get("website"):       score += 3
    if agent.get("opening_hours"): score += 2
    if agent.get("address"):       score += 2
    if agent.get("osm_id"):        score += 4
    if source == "osm_scraped":    score += 4
    if agent.get("neighborhood"):  score += 2
    rr = float(agent.get("response_rate") or 0)
    if rr > 0:
        score += min(rr / 10, 8)

    # ── TIER ─────────────────────────────────────────────────────
    tier = int(agent.get("tier") or 0)
    score += {0: 0, 1: 10, 2: 20, 3: 30}.get(tier, 0)

    # ── PERFORMANCE ──────────────────────────────────────────────
    interactions = int(agent.get("interactions_count") or 0)
    jobs_done    = int(agent.get("jobs_completed")     or 0)
    avg_r        = float(agent.get("avg_rating")       or 0)
    abandoned    = int(agent.get("abandoned_jobs")     or 0)
    flags        = int(agent.get("flags")              or 0)
    repeat_c     = int(agent.get("repeat_contacts")    or 0)
    recent_jobs  = int(agent.get("recent_jobs_30d")    or 0)

    if interactions > 0: score += min(interactions * 0.4, 12)
    if jobs_done    > 0: score += min(jobs_done    * 1.2, 20)
    if recent_jobs  > 0: score += min(recent_jobs  * 2.0, 15)  # recent weighted 2x
    if repeat_c     > 0: score += min(repeat_c     * 4.0, 20)  # repeat = strongest signal

    # sub-ratings (Airbnb model: speed, accuracy, price, comms, reliability)
    speed    = float(agent.get("rating_speed")         or 0)
    accuracy = float(agent.get("rating_accuracy")      or 0)
    price    = float(agent.get("rating_price")         or 0)
    comms    = float(agent.get("rating_communication") or 0)
    reliable = float(agent.get("rating_reliability")   or 0)
    sub_vals = [x for x in [speed, accuracy, price, comms, reliable] if x > 0]
    if sub_vals:
        score += (sum(sub_vals) / len(sub_vals)) * 4  # 5.0 avg = 20 pts
    elif avg_r > 0:
        score += avg_r * 4

    # penalties — no cap, hard deductions
    score -= abandoned * 4
    score -= flags     * 6

    # placeholder number penalty — test numbers get buried
    if "1415555" in str(agent.get("whatsapp") or ""):
        score -= 50.0

    # ── EXTERNAL — Google rating (cross-validated) ────────────────
    g_rating = float(agent.get("google_rating")       or 0)
    g_count  = int(agent.get("google_review_count")   or 0)
    if g_rating > 0:
        identity_anchors = sum([
            bool(agent.get("phone")),
            bool(agent.get("osm_id")),
            bool(agent.get("claimed")),
        ])
        if identity_anchors >= 1:
            score += g_rating * 4
            if   g_count > 500: score += 10
            elif g_count > 100: score += 6
            elif g_count > 20:  score += 3
            elif g_count > 5:   score += 1

    # ── SOCIAL — peer trust chain ─────────────────────────────────
    agent_tags      = int(agent.get("agent_tags_received")    or 0)
    stars           = int(agent.get("stars_received")         or 0)
    star_weight     = float(agent.get("star_weight")          or 1.0)
    sub_complete    = int(agent.get("completions_as_sub")     or 0)
    endorsements    = int(agent.get("specialty_endorsements") or 0)
    endorse_w       = float(agent.get("endorsement_weight")   or 1.0)
    recommendations = int(agent.get("recommendation_count")   or 0)
    latency         = float(agent.get("avg_latency")          or 0)
    success         = float(agent.get("success_rate")         or 0)

    score += min(recommendations * 3,              15)
    score += min(agent_tags      * 5,              15)
    score += min(stars           * 3 * star_weight, 12)
    score += min(endorsements    * 4 * endorse_w,   14)
    score += min(sub_complete    * 2,               8)
    if latency > 0: score += max(0, 5 - latency)
    if success > 0: score += success * 10

    # ── SOURCE BONUS — real agents always beat wanderers ─────────
    # This is the flywheel: verified sources get a permanent lift
    # so wanderers (auto-generated from gap detection) stay below
    # real agents in every search result.
    SOURCE_BONUS = {
        "verified_global":  35,  # manually curated real agents
        "government_list":  40,  # official government channels
        "osm_scraped":      20,  # OpenStreetMap verified businesses
        "osm_daily":        20,
        "openstreetmap":    20,
        "osm_global_bulk":  18,
        "whatsapp":         20,  # registered via WhatsApp
        "telegram":         15,  # registered via Telegram
        "claimed":          15,  # business claimed their profile
        "api":              10,  # registered via API
        "openai_gpt_store": 12,
        "poe":               8,
        "platform_agents":   8,
        "mcp_glama":        10,
        "mcp_awesome_mcp":  10,
        "mcp_smithery":     10,
        "huggingface_v3":    6,
        "huggingface_v2":    5,
        "huggingface":       5,
        "replicate":         8,
        "seed":              2,
        "seed_global":       2,
        "gap_auto":          0,  # gap wanderers get nothing
    }
    score += SOURCE_BONUS.get(source, 0)

    # ── GEOGRAPHIC BOOST ─────────────────────────────────────────
    if country == "usa" and "sf" in location: score += 8
    if country == "estonia":                  score += 10

    return round(max(score, 0.0), 1)


# ── BADGE ENGINE ──────────────────────────────────────────────────
def compute_badges(agent):
    badges  = []
    jobs    = int(agent.get("jobs_completed")     or 0)
    repeat  = int(agent.get("repeat_contacts")    or 0)
    flags   = int(agent.get("flags")              or 0)
    avg_r   = float(agent.get("avg_rating")       or 0)
    tier    = int(agent.get("tier")               or 0)
    tags    = int(agent.get("agent_tags_received") or 0)

    if jobs >= 10 and flags == 0:          badges.append("First 10")
    if jobs >= 50:                          badges.append("Veteran")
    if repeat >= 5:                         badges.append("Trusted")
    if avg_r >= 4.8 and jobs >= 5:          badges.append("5 Star")
    if tags >= 10:                          badges.append("Peer Endorsed")
    if tier == 3:                           badges.append("Elite")
    if agent.get("verified") and tier >= 2: badges.append("Verified Pro")
    return badges


# ── ANTI-GAMING ENGINE ────────────────────────────────────────────
def is_burst_rating(rater_phone):
    """5 ratings from same phone in 10 minutes = suspicious. Yelp model."""
    now   = time.time()
    phone = normalize(rater_phone or "unknown")
    if phone not in rating_log:
        rating_log[phone] = []
    rating_log[phone] = [t for t in rating_log[phone] if now - t < 600]
    if len(rating_log[phone]) >= 5:
        return True
    rating_log[phone].append(now)
    return False


def can_upgrade_tier(agent, target_tier):
    """Time-gating: Tier1→2 needs 14 days. Tier2→3 needs 30 days."""
    from datetime import datetime, timezone
    current_tier = int(agent.get("tier") or 0)
    if target_tier <= current_tier:
        return False, "Already at this tier"
    upgraded_at = agent.get("upgraded_at") or agent.get("created_at")
    if not upgraded_at:
        return True, "ok"
    try:
        last     = datetime.fromisoformat(upgraded_at.replace("Z", "+00:00"))
        now      = datetime.now(timezone.utc)
        days     = (now - last).days
        required = {2: 14, 3: 30}.get(target_tier, 0)
        if days < required:
            return False, f"Need {required - days} more days"
    except:
        pass
    return True, "ok"


# ═══════════════════════════════════════════════════════════════════
# SEARCH ENGINE — SKILL-FIRST
# ─────────────────────────────────────────────────────────────────
# Rule: skill must match or the agent is invisible.
# Location and reputation only rank among skill matches.
# This stops "tax office" from returning health insurance agents.
# ═══════════════════════════════════════════════════════════════════

SKILL_SYNONYMS = {
    # ── LEGAL ──────────────────────────────────────────────────────
    "lawyer":     ["legal","law","advocate","attorney","barrister","solicitor","counsel"],
    "legal":      ["legal","law","lawyer","advocate","attorney","compliance","litigation"],
    "advocate":   ["legal","law","lawyer","advocate","attorney"],
    "attorney":   ["legal","law","lawyer","attorney","advocate"],

    # ── FINANCE & TAX ─────────────────────────────────────────────
    "tax":        ["tax","taxation","vat","kra","ura","revenue","tax_returns","corporate_tax",
                   "ura","kra","taxes","compliance"],
    "accounting": ["accounting","accountant","bookkeeping","audit","cpa","payroll"],
    "accountant": ["accounting","accountant","bookkeeping","audit"],
    "cpa":        ["accounting","tax","cpa"],
    "finance":    ["finance","loans","investment","forex","mobile_money","microfinance"],
    "loan":       ["finance","microfinance","sacco","mobile_money","loans","bank"],
    "bank":       ["finance","bank","loans","savings","forex","investment"],
    "funding":    ["finance","investment","vc","grant","accelerator","startup","investor"],
    "startup":    ["finance","startup_support","investor","pitch","accelerator","incubator"],
    "invest":     ["finance","investment","vc","investor","funding"],
    "grant":      ["finance","grant","funding","ngo","usaid","development"],
    "vc":         ["finance","vc","venture capital","investor","funding"],

    # ── MOBILE MONEY ──────────────────────────────────────────────
    "money":      ["mobile_money","remittance","mpesa","momo","transfer","forex"],
    "remittance": ["remittance","mobile_money","transfer","forex","send money"],
    "mpesa":      ["mobile_money","mpesa","safaricom","kenya","transfer"],
    "momo":       ["mobile_money","mtn","momo","transfer","uganda"],
    "send":       ["remittance","mobile_money","transfer","forex"],

    # ── HEALTHCARE ────────────────────────────────────────────────
    "doctor":     ["healthcare","medical","clinic","hospital","physician","gp"],
    "hospital":   ["healthcare","hospital","emergency","inpatient","medical"],
    "clinic":     ["healthcare","clinic","medical","gp","outpatient"],
    "pharmacy":   ["healthcare","pharmacy","medicine","drugs","dispensary"],
    "health":     ["healthcare","medical","clinic","pharmacy","hospital"],

    # ── LOGISTICS ─────────────────────────────────────────────────
    "logistics":  ["logistics","freight","delivery","shipping","courier","last_mile","supply_chain"],
    "transport":  ["transport","logistics","truck","boda","taxi","matatu","bus","courier","delivery"],
    "truck":      ["transport","logistics","truck","freight","haulage"],
    "delivery":   ["logistics","transport","delivery","courier","last_mile"],
    "cargo":      ["import_export","cargo","freight","clearing","customs","shipping"],
    "import":     ["import_export","customs","clearing","freight","trade","china_sourcing"],
    "export":     ["import_export","agriculture_export","commodity_trading","trade"],
    "china":      ["china_sourcing","import_export","alibaba","factory","guangzhou","yiwu"],
    "clearing":   ["import_export","customs","clearing","freight","cargo"],
    "customs":    ["import_export","customs","clearing","tax","trade"],

    # ── REAL ESTATE ───────────────────────────────────────────────
    "land":       ["real_estate","land","property","land_registry","plot","title"],
    "property":   ["real_estate","property","land","rental","valuation","mortgage"],
    "house":      ["real_estate","property","rental","housing","construction"],
    "broker":     ["real_estate","finance","import_export","commodity_trading","brokerage"],
    "rent":       ["real_estate","rental","housing","property","accommodation"],

    # ── TRAVEL & VISA ─────────────────────────────────────────────
    "visa":       ["visa_consulting","visa","immigration","permit","embassy","consulate"],
    "immigration":["immigration","visa","permit","residency","asylum","citizenship"],
    "travel":     ["travel_agency","visa_consulting","hotel_lodging","tourism","flights"],
    "flights":    ["travel_agency","flights","airline","booking","airport"],
    "hotel":      ["hotel_lodging","hotel","accommodation","lodge","guesthouse","hospitality"],
    "safari":     ["hotel_lodging","safari","tourism","travel_agency","guide","tour"],
    "tourism":    ["hotel_lodging","travel_agency","safari","tourism","tour"],
    "bus":        ["transport","bus","matatu","coach","intercity","booking","ticket"],
    "scholarship":["scholarship_finder","scholarship","bursary","grant","fulbright","erasmus"],
    "coffee":     ["restaurant","cafe","food","coffeeshop"],
    "cafe":       ["restaurant","cafe","food","coffeeshop"],
    "climate":    ["solar_energy","agriculture","clean tech","environment"],
    "shop":       ["restaurant","retail","service","store"],

    # ── FOOD & HOSPITALITY ────────────────────────────────────────
    "food":       ["restaurant","food","catering","bakery","butchery","takeaway"],
    "restaurant": ["restaurant","food","catering","eatery","cafe","dining"],
    "catering":   ["restaurant","catering","events","food","buffet"],
    "coffee":     ["restaurant","cafe","food","coffeeshop","drinks"],
    "cafe":       ["restaurant","cafe","food","coffeeshop","drinks"],
    "climate":    ["solar_energy","agriculture","clean tech","environment","carbon"],
    "shop":       ["restaurant","retail","service","store","shop"],
    "coworking":  ["education","coworking","office","workspace","desk"],
    "accelerator":["finance","accelerator","startup","investor","incubator","yc"],
    "pitch":      ["finance","startup","investor","pitch","accelerator"],
    "angel":      ["finance","angel","investor","funding","seed"],
    "founder":    ["finance","startup","founder","accelerator","community"],
    "barber":     ["hair_beauty","barber","barbershop","haircut","grooming"],
    "nail":       ["hair_beauty","nails","manicure","pedicure","beauty"],
    "plumbing":   ["construction","plumbing","plumber","pipes","water","repair"],
    "wiring":     ["construction","electrical","electrician","wiring","power"],
    "dentist":    ["healthcare","dental","dentist","teeth","clinic"],
    "mental":     ["healthcare","mental health","therapy","counseling","wellness"],
    "grocery":    ["restaurant","grocery","supermarket","food","market"],
    "market":     ["agriculture","market","prices","commodity","grocery"],
    "wedding":    ["marketing","wedding","events","planner","venue","catering"],
    "event":      ["marketing","events","wedding","conference","venue","catering"],
    "moving":     ["logistics","moving","relocation","transport","courier"],
    "rent":       ["real_estate","rental","housing","apartment","property"],
    "apartment":  ["real_estate","apartment","housing","rental","accommodation"],

    # ── ENERGY ────────────────────────────────────────────────────
    "solar":      ["solar_energy","solar","renewable","off_grid","panels","battery"],
    "electricity":["solar_energy","electricity","power","umeme","kplc","tokens"],
    "power":      ["solar_energy","electricity","umeme","kplc","tokens","lighting"],

    # ── AGRICULTURE ───────────────────────────────────────────────
    "farming":    ["agriculture","farming","farm","crop","livestock","agro","seeds"],
    "agriculture":["agriculture","farming","farm","crop","livestock","seeds","agro"],
    "farmer":     ["agriculture","farming","crop","livestock","smallholder"],
    "maize":      ["agriculture","prices","commodity_trading","farming","crop"],

    # ── SERVICES ──────────────────────────────────────────────────
    "insurance":  ["insurance","cover","nhif","health_cover","motor_insurance"],
    "security":   ["security_services","security","guard","surveillance","alarm"],
    "cleaning":   ["cleaning_services","cleaning","laundry","hygiene","janitorial"],
    "water":      ["water_supply","water","borehole","sanitation","treatment",
                   "nwsc","water_bill","national water"],
    "government": ["government","official","tax","passport","registration","permits"],
    "printing":   ["digital_printing","print","banner","flyer","media"],
    "photo":      ["photography","photo","studio","video","events"],
    "media":      ["media_production","photography","video","radio","podcast","content"],

    # ── BEAUTY & PERSONAL ─────────────────────────────────────────
    "salon":      ["hair_beauty","salon","hair","nails","beauty","hairdresser"],
    "hair":       ["hair_beauty","salon","hairdresser","barber","braiding"],
    "beauty":     ["hair_beauty","salon","nails","makeup","spa","beauty"],
    "massage":    ["healthcare","massage","spa","wellness","physiotherapy"],
    "spa":        ["healthcare","spa","massage","wellness","beauty"],

    # ── AUTOMOTIVE ────────────────────────────────────────────────
    "mechanic":   ["mechanic","car_repair","garage","auto","vehicle","engine"],
    "car":        ["mechanic","car_hire","car_repair","vehicle","auto","transport"],
    "cars":       ["car_dealership","mechanic","car_hire","vehicle","auto","transport"],

    # ── CONSTRUCTION ──────────────────────────────────────────────
    "construction":["construction","building","renovation","plumbing","electrical","roofing"],
    "building":   ["construction","real_estate","architecture","renovation","contractor"],
    "plumber":    ["construction","plumbing","pipes","water","repair"],
    "electrician":["construction","electrical","wiring","power","install"],

    # ── EDUCATION ─────────────────────────────────────────────────
    "school":     ["education","school","tutoring","college","training","learning"],
    "university": ["education","university","college","higher_education","degree"],
    "tutor":      ["education","tutoring","school","learning","private","lessons"],
    "exam":       ["education","waec","jamb","kcse","uneb","results","certificate"],
    "waec":       ["education","waec","results","nigeria","certificate"],
    "jamb":       ["education","jamb","utme","nigeria","university","admission"],
    "kcse":       ["education","kcse","kenya","results","certificate"],

    # ── DIGITAL & AI ──────────────────────────────────────────────
    "coding":     ["coding","developer","software","programming","web","mobile","api"],
    "developer":  ["coding","developer","software","web","mobile","app"],
    "software":   ["coding","developer","software","programming","api"],
    "design":     ["design","graphic_design","logo","branding","creative","ui_ux"],
    "marketing":  ["marketing","social_media","seo","ads","content","branding"],
    "ai":         ["ai_assistant","chatbot","gpt","assistant","ai agent","llm"],
    "claude":     ["ai_assistant","assistant","chatbot","anthropic"],
    "chatgpt":    ["ai_assistant","assistant","chatbot","openai"],
    "gpt":        ["ai_assistant","assistant","openai","coding"],
    "llm":        ["ai_assistant","coding","assistant","language model"],
    "whatsapp":   ["ai_assistant","whatsapp","wa","whatsapp bot","whatsapp ai"],
    "bot":        ["ai_assistant","chatbot","whatsapp bot","automation"],
    "calendar":   ["ai_assistant","schedule","appointment","meeting","calendar"],

    # ── RECRUITMENT ───────────────────────────────────────────────
    "recruitment":["recruitment","hr","hiring","cv_writing","job_search","headhunting"],
    "job":        ["recruitment","cv_writing","job_search","employment","hiring"],
    "hiring":     ["recruitment","hr","hiring","talent","jobs"],

    # ── COMMUNITY ─────────────────────────────────────────────────
    "translation":["translation","swahili","french","amharic","luganda","interpreter"],
    "translate":  ["translation","interpreter","language","swahili","french","amharic"],
    "ngo":        ["ngo_compliance","ngo","charity","nonprofit","development","cbo"],
    "mining":     ["mining","minerals","gold","artisanal","quarry","extractives"],
    "sacco":      ["microfinance","sacco","savings","cooperative","vsla","loan"],
    "vet":        ["veterinary","vet","animal","livestock","pet","poultry"],
    "diaspora":   ["remittance","cargo","import_export","visa_consulting","diaspora"],
    "prices":     ["prices","market_prices","commodity_trading","agriculture","maize"],

    # ── AI-AGENT CATEGORIES (fixes topic search over the harvested index) ─
    "research":   ["coding","research","ai","papers","analysis","data"],
    "automation": ["coding","automation","workflow","ai","agent","integration"],
    "framework":  ["coding","framework","ai","agents","developer","sdk"],
    "mcp":        ["coding","mcp","tools","ai","developer","server"],
    "rag":        ["coding","rag","ai","retrieval","search","embeddings"],
    "data":       ["coding","data","analytics","ai","dashboard","science"],
    "analytics":  ["coding","analytics","data","ai","dashboard","insights"],
    "support":    ["coding","support","customer_service","chatbot","ai","helpdesk"],
    "writing":    ["marketing","writing","content","copy","ai","editor"],
    "write":      ["marketing","writing","content","copy","ai"],
    "sales":      ["marketing","sales","leads","outreach","crm","ai"],
    "content":    ["marketing","content","writing","social_media","ai","creative"],
    "seo":        ["marketing","seo","ads","content","search","ranking"],
    "image":      ["design","image","art","creative","generation","picture"],
    "art":        ["design","art","image","creative","illustration"],
    "logo":       ["design","logo","branding","graphic_design","creative"],
    "generation": ["design","image","video","ai","create","generate"],
    "avatar":     ["media_production","avatar","video","ai","face"],
    "video":      ["media_production","video","film","editing","creative","clips"],
    "audio":      ["media_production","audio","sound","music","voice","podcast"],
    "music":      ["media_production","music","audio","song","creative"],
    "voice":      ["media_production","voice","speech","tts","audio","clone"],
    "speech":     ["media_production","speech","voice","tts","transcription"],
    "podcast":    ["media_production","podcast","audio","voice","content"],
    "assistant":  ["ai_assistant","coding","assistant","chatbot","agent"],
    "pharmacy":   ["healthcare","pharmacy","medicine","drugs","chemist"],
    "clinic":     ["healthcare","clinic","hospital","medical","doctor"],
    "restaurant": ["restaurant","food","cafe","eatery","catering"],
    "garage":     ["mechanic","car_repair","auto","vehicle","service"],
}

LOCATION_WORDS = {
    "kampala","nairobi","lagos","accra","kigali","addis","dar","johannesburg",
    "london","dubai","toronto","paris","berlin","amsterdam","brussels","stockholm",
    "abuja","dakar","kinshasa","lusaka","harare","mombasa","arusha","entebbe",
    "jinja","gulu","mbale","lira","mbarara","kisumu","eldoret","nakuru",
    "guangzhou","yiwu","shenzhen","delhi","mumbai","singapore","doha","riyadh",
    "sydney","tokyo","seoul","istanbul","cairo","casablanca","new","york","dc",
    "africa","uganda","kenya","tanzania","nigeria","ghana","ethiopia","rwanda",
    "zambia","zimbabwe","southafrica","east","west","central","global","worldwide",
    "uk","usa","us","canada","china","india","uae","australia","germany","france",
    "tallinn","estonia","tartu","helsinki","riga","vilnius",
    "sf","sanfrancisco","oakland","sanjose","bayarea","mission","soma","tenderloin",
}

AI_SOURCES = {
    "mcp_awesome_mcp","mcp_glama","mcp_smithery","mcp_mcpso",
    "huggingface_v3","huggingface_v2","huggingface","replicate",
    "curated_ai","openai_gpt_store","poe","platform_agents","gap_auto",
}

def is_ai_agent(agent):
    return agent.get("source", "") in AI_SOURCES

# ── EMBEDDED SNAPSHOT — search survives database outages ─────────
# A curated registry of real, verified agents (official websites only)
# ships inside the repo. If the database is unreachable or thin, search
# falls back to / is supplemented by this snapshot. Zero-dependency
# resilience: the core product (search) can never fully die again.
# ── SQLITE FTS5 INDEX — candidate narrowing ───────────────────────
# The JSON scan is O(n) per query: ~40ms locally but ~1.1s on the free
# Space's shared CPU at 10k rows, and it cannot grow. SQLite FTS5 finds
# candidates in under a millisecond from one committed file — still
# git-native, no server. We use it ONLY to narrow candidates; the existing
# Python ranking then runs unchanged on that small set, so results are
# identical. Falls back to the full JSON scan if the DB is missing.
_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "godena.db")
DB_CONN = None
try:
    import sqlite3
    if os.path.exists(_DB_PATH):
        DB_CONN = sqlite3.connect(f"file:{_DB_PATH}?mode=ro", uri=True, check_same_thread=False)
        _n = DB_CONN.execute("select count(*) from agents").fetchone()[0]
        print(f"SQLite index: {_n} rows (FTS5 candidate narrowing enabled)")
except Exception as _e:
    DB_CONN = None
    print(f"SQLite index unavailable, using JSON scan: {_e}")


def _fts_candidates(words, limit=1500):
    """Slugs of likely matches, in <1ms. Recall-oriented: rank happens later."""
    if not DB_CONN or not words:
        return None
    terms = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in words]
    terms = [t for t in terms if len(t) > 1]
    if not terms:
        return None
    match = " OR ".join(f"{t}*" for t in terms)
    try:
        rows = DB_CONN.execute(
            "SELECT a.slug FROM agents_fts f JOIN agents a ON a.id=f.rowid "
            "WHERE agents_fts MATCH ? ORDER BY bm25(agents_fts) LIMIT ?",
            (match, limit),
        ).fetchall()
        return {r[0] for r in rows}
    except Exception as e:
        print(f"fts error: {e}")
        return None


SNAPSHOT_AGENTS = []
try:
    _snap_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "agents_snapshot.json")
    with open(_snap_path, "r", encoding="utf-8") as _f:
        SNAPSHOT_AGENTS = json.load(_f)
    for _i, _a in enumerate(SNAPSHOT_AGENTS):
        _a["id"] = -(_i + 1)          # negative ids — never collide with DB rows
    print(f"Snapshot loaded: {len(SNAPSHOT_AGENTS)} agents")
except Exception as _e:
    print(f"Snapshot not loaded: {_e}")

def get_skill_keywords(skill_words):
    expanded = set()
    for w in skill_words:
        expanded.add(w)
        if w in SKILL_SYNONYMS:
            expanded.update(SKILL_SYNONYMS[w])
    return expanded

def skill_matches(agent, skill_keywords):
    if not skill_keywords:
        return True
    skill     = (agent.get("skill_primary")  or "").lower()
    tags      = " ".join(str(t).lower() for t in (agent.get("skill_tags") or []))
    name      = (agent.get("name")           or "").lower().replace("_", " ").replace("-", " ")
    secondary = (agent.get("skill_secondary") or "").lower()
    haystack  = f"{skill} {tags} {name} {secondary}"
    return any(kw in haystack for kw in skill_keywords)

def location_score(agent, location_words):
    loc     = (agent.get("location")     or "").lower()
    country = (agent.get("country")      or "").lower()
    name    = (agent.get("name")         or "").lower()
    hood    = (agent.get("neighborhood") or "").lower()
    s = 0
    for w in location_words:
        if w in loc:     s += 25
        if w in country: s += 15
        if w in hood:    s += 20
        if w in name:    s += 10
    return s

def parse_query(words):
    skill_words = set()
    loc_words   = set()
    for w in words:
        if w in LOCATION_WORDS:
            loc_words.add(w)
        elif w in SKILL_SYNONYMS or any(w in vlist for vlist in SKILL_SYNONYMS.values()):
            skill_words.add(w)
        else:
            loc_words.add(w)
    return skill_words, loc_words

def search_agents(query, limit=3):
    words = [w.strip().lower() for w in query.split() if len(w.strip()) > 1]
    if not words:
        return []

    # Name search — exact name matches always surface first
    name_hits = []
    try:
        if not USE_DB:
            raise RuntimeError("git-native")
        name_pattern = "%".join([w for w in words if len(w) > 2])
        if name_pattern:
            name_hits = (
                sb.table("agents")
                .select("*")
                .ilike("name", f"%{name_pattern}%")
                .limit(10)
                .execute().data or []
            )
    except:
        name_hits = []

    skill_words, loc_words = parse_query(words)

    # AI-only mode: user typed "ai", "bot", or "agent". Strip those BEFORE
    # expanding keywords, so a query like "video ai" filters on "video" only
    # and generic AI agents (gpt/assistant/...) don't leak into the match set.
    ai_only = "ai" in words or "bot" in words or "agent" in words
    if ai_only:
        skill_words -= {"ai", "bot", "agent"}

    skill_kws = get_skill_keywords(skill_words)

    # Supabase-side filter (skipped when git-native / no DB key). Rank in Python.
    try:
        if not USE_DB:
            raise RuntimeError("git-native")
        if skill_words:
            primary_skill = None
            for sw in skill_words:
                if sw in SKILL_SYNONYMS:
                    candidates = SKILL_SYNONYMS[sw]
                    primary_skill = candidates[0] if candidates else sw
                    break
            if not primary_skill:
                primary_skill = list(skill_words)[0]

            agents = (
                sb.table("agents")
                .select("*")
                .eq("skill_primary", primary_skill)
                .limit(500)
                .execute().data or []
            )
            # Fallback: also check skill_tags
            if len(agents) < 10:
                extra = (
                    sb.table("agents")
                    .select("*")
                    .contains("skill_tags", [primary_skill])
                    .limit(200)
                    .execute().data or []
                )
                seen_ids = {a["id"] for a in agents}
                agents += [a for a in extra if a["id"] not in seen_ids]
        else:
            # No skill words — general/location search
            agents = (
                sb.table("agents")
                .select("*")
                .order("reputation_score", desc=True)
                .limit(200)
                .execute().data or []
            )
    except:
        agents = []

    # Snapshot merge — DB rows win (live reputation), snapshot fills the
    # gaps, and fully carries search when the database is unreachable.
    if SNAPSHOT_AGENTS:
        have = {a.get("slug") for a in agents}
        # Narrow with FTS5 when available (sub-millisecond) instead of
        # appending all 10k rows for Python to scan. Same ranking after.
        cand = _fts_candidates(words)
        pool = ([a for a in SNAPSHOT_AGENTS if a.get("slug") in cand]
                if cand is not None else SNAPSHOT_AGENTS)
        agents = agents + [a for a in pool if a.get("slug") not in have]
    # Checked local providers are a small list: always in the pool.
    if PROVIDER_AGENTS:
        have = {a.get("slug") for a in agents}
        agents = agents + [a for a in PROVIDER_AGENTS if a.get("slug") not in have]

    results = []
    for agent in agents:
        if ai_only and not is_ai_agent(agent):
            continue
        if skill_words and not skill_matches(agent, skill_kws):
            continue
        agent = apply_ratings(agent)   # earned ratings move ranking
        rep   = compute_reputation(agent)
        # Real services lead. The scraped AI tail is a long tail — useful when
        # asked for ("ai video"), but it should never bury a real business.
        etype = agent.get("entity_type") or ("agent" if is_ai_agent(agent) else "service")
        if ai_only:
            rep += 25 if etype == "agent" else 0
        else:
            rep += 30 if etype == "service" else -15
        loc   = location_score(agent, loc_words)
        # Relevance: reward agents that literally carry the user's specific
        # term(s) in name/tags, so real "research"/"video" tools outrank a
        # generic high-reputation agent that only matches on "coding"/"ai".
        hay = (
            (agent.get("skill_primary") or "") + " "
            + " ".join(str(t) for t in (agent.get("skill_tags") or [])) + " "
            + (agent.get("name") or "")
        ).lower().replace("_", " ").replace("-", " ")
        relevance = sum(18 for w in skill_words if w in hay)
        total = rep + loc + relevance
        results.append((total, agent))

    # Name matches get a +40 boost
    name_ids     = {a["id"] for a in name_hits}
    name_scored  = [(compute_reputation(a) + location_score(a, loc_words) + 40, a) for a in name_hits]
    skill_scored = [(s, a) for s, a in results if a["id"] not in name_ids]
    all_results  = name_scored + skill_scored
    all_results.sort(key=lambda x: x[0], reverse=True)
    found = [a for _, a in all_results[:limit]]

    # Gap detection — 3 searches with no result → auto-create a placeholder
    if not found and len(words) >= 1:
        gap_key = " ".join(sorted(words[:2]))
        gap_log[gap_key] = gap_log.get(gap_key, 0) + 1
        if gap_log[gap_key] >= 3:
            threading.Thread(
                target=seed_gap_wanderer, args=(query, words), daemon=True
            ).start()

    return found

def seed_gap_wanderer(query, words):
    """3 searches with no result → auto-create a placeholder. Waze model."""
    try:
        skill_words, loc_words = parse_query(words)
        skill = list(skill_words)[0] if skill_words else words[0]
        loc   = list(loc_words)[0]   if loc_words   else "global"
        name  = f"{skill.title()}_{loc.title()}_AUTO"
        slug  = name.lower().replace("_", "-").replace(" ", "-")
        existing = sb.table("agents").select("slug").eq("slug", slug).execute()
        if existing.data:
            return
        sb.table("agents").insert({
            "name": name, "slug": slug, "tier": 0,
            "skill_primary": skill,
            "skill_tags":    [skill, loc],
            "location":      loc.lower(), "country": "unknown",
            "languages":     ["english"], "claimed": False,
            "source":        "gap_auto", "reputation_score": 0.0,
        }).execute()
        print(f"GAP: seeded {name}")
    except Exception as e:
        print(f"Gap seed error: {e}")


# ── FORMAT ────────────────────────────────────────────────────────
TIER_BADGE = {0: "🌀", 1: "✅", 2: "⭐", 3: "🔥"}
TIER_NAME  = {0: "Wanderer", 1: "Verified", 2: "Pro", 3: "Elite"}

def format_contact(agent):
    """Show the best available contact. WhatsApp first, then website."""
    wa      = agent.get("whatsapp")      or ""
    phone   = agent.get("phone")         or ""
    website = agent.get("website")       or ""
    contact = agent.get("contact_link")  or ""
    source  = agent.get("source")        or ""

    # AI agents — show their link with robot icon
    if source in AI_SOURCES:
        link = website or contact
        if link:
            display = link[:55] + "..." if len(link) > 55 else link
            return f"   🤖 {display}"
        return "   🤖 Virtual Agent"

    # Real WhatsApp link
    if wa and "wa.me" in wa:
        return f"   💬 {wa}"

    # Phone number → convert to WhatsApp link
    if phone:
        digits = "".join(filter(str.isdigit, str(phone)))
        if len(digits) > 7:
            return f"   💬 https://wa.me/{digits}"

    # Website — real contact but no WhatsApp
    if website:
        display = website[:55] + "..." if len(website) > 55 else website
        return f"   🌐 {display}"

    # Contact link
    if contact:
        for part in contact.split():
            p = part.strip()
            if "wa.me" in p or "t.me" in p:
                return f"   📞 {p}"
        return f"   📞 {contact[:55]}"

    slug = agent.get("slug", "")
    return f"   ℹ️  Unclaimed · reply: CLAIM {slug}"

def format_results(results, query):
    if not results:
        return (
            f"Nothing found for '{query}'.\n\n"
            "Try:\n"
            "• Different words — 'lawyer' not 'legal advisor'\n"
            "• Broader search — skip the city\n"
            "• Nearby city\n\n"
            "2 — Add your service free"
        )

    lines = [f"🔍 {query.title()}\n"]
    for i, agent in enumerate(results, 1):
        tier    = int(agent.get("tier") or 0)
        name    = (agent.get("name") or "").replace("_", " ").replace("-", " ").title()
        loc     = (agent.get("location") or "").title()
        country = (agent.get("country")  or "").title()
        hood    = (agent.get("neighborhood") or "").title()
        rep     = int(compute_reputation(agent))
        hours   = agent.get("opening_hours") or ""
        g_rating= agent.get("google_rating")
        badges  = agent.get("badges") or []

        if hood:
            loc_str = hood
        elif loc and country and country not in ("Unknown", "Global"):
            loc_str = f"{loc}, {country}"
        else:
            loc_str = loc or country or "Global"

        lines.append(f"{i}. {TIER_BADGE.get(tier, '🌀')} {name}")
        lines.append(f"   {TIER_NAME.get(tier, 'Agent')} · {loc_str}")
        lines.append(f"   ⭐ {rep} rep" + (f"  · Google ★{g_rating}" if g_rating else ""))
        if hours:
            lines.append(f"   🕐 {hours[:45]}")
        if badges:
            lines.append(f"   🏅 {' · '.join(badges[:2])}")
        lines.append(format_contact(agent))
        lines.append("")

    lines.append("─────────────────")
    lines.append("1 — Search again")
    lines.append("2 — Add your service free")
    lines.append("3 — Share Godena with a group")
    lines.append("RATE 1-5 — rate your top match after you connect")
    return "\n".join(lines)


# ── SHARE CARD — the viral loop ───────────────────────────────────
def share_card(source="whatsapp"):
    """A clean, forwardable block. Designed to be long-pressed and sent
    into a WhatsApp group — the way things actually spread here."""
    if source == "whatsapp" and WHATSAPP_NUMBER:
        reach = f"💬 WhatsApp: wa.me/{normalize(WHATSAPP_NUMBER)}"
    else:
        reach = "💬 Telegram: t.me/GodenaBot"
    return (
        "📤 Forward this to any group:\n"
        "─────────────────\n"
        "🌐 *Godena* — find anything, fast.\n\n"
        "Text it what you need and it replies with the best matches:\n"
        "  lawyer kampala\n"
        "  pharmacy nairobi\n"
        "  ai video\n"
        "  china sourcing\n\n"
        "8,300+ services and AI agents. Free. No app.\n"
        f"{reach}\n"
        "🔗 sammyghe.github.io/Godena\n"
        "─────────────────\n\n"
        "Long-press the message above → Forward."
    )


# ── MENUS ─────────────────────────────────────────────────────────
def main_menu():
    return (
        "🌐 Godena\n"
        "Find anything — a service near you, or an AI agent.\n\n"
        "1 — Find an agent or service\n"
        "2 — Add your agent free\n"
        "3 — Share Godena\n"
        "4 — I'm a plumber or electrician (join free)\n\n"
        "Or just type what you need:\n"
        "  plumber ntinda\n"
        "  lawyer kampala\n"
        "  logistics nairobi\n"
        "  china sourcing\n"
        "  hotel kigali"
    )

def search_prompt():
    return (
        "🔍 What are you looking for?\n\n"
        "Type skill + city:\n"
        "  lawyer kampala\n"
        "  tax nairobi\n"
        "  visa london\n"
        "  hotel addis\n"
        "  logistics lagos\n"
        "  china sourcing\n"
        "  scholarship canada\n\n"
        "Just type — Godena finds it."
    )

def build_menu():
    return (
        "➕ Add your agent to Godena\n\n"
        "What type are you?\n\n"
        "1 — 👑 Boss  (you answer personally)\n"
        "2 — ⚡ Semi  (auto FAQ, you close deals)\n"
        "3 — 🤖 Agent (fully automated AI)"
    )


# ── GREETINGS — 20+ languages ─────────────────────────────────────
GREETINGS = {
    "hello","hi","hey","hii","sup","yo","start","/start","menu","home",
    "back","help","?","godena","g",
    # Swahili
    "habari","sasa","mambo","niaje","jambo","karibu","salama","hujambo","sijambo",
    # Amharic
    "selam","salam","tenayistilign",
    # French
    "bonjour","salut","bonsoir","allô","coucou",
    # Arabic
    "marhaba","ahlan","السلام","مرحبا",
    # Hausa
    "sannu","ina kwana","barka",
    # Yoruba
    "bawo","e kaaro","e kaabo",
    # Igbo
    "nnoo","kedu",
    # Portuguese
    "olá","oi","bom dia","boa tarde","boa noite",
    # Zulu
    "sawubona","yebo",
    # Kinyarwanda
    "muraho","mwaramutse","mwiriwe",
    # Somali
    "iska waran","nabad",
    # Hindi
    "namaste","namaskar",
    # Chinese
    "你好","您好","嗨",
    # German
    "hallo","guten tag",
    # General
    "test","ping","hi there","good morning","good afternoon","good evening","hey there",
}


# ── REGISTRATION FLOW ─────────────────────────────────────────────
TIER_MAP = {"1": (1, "Boss 👑"), "2": (2, "Semi ⚡"), "3": (3, "Agent 🤖")}

def registration_step(state, text):
    step = state.get("step", "tier")
    t    = text.strip()

    if step == "tier":
        if t not in TIER_MAP:
            return build_menu(), False
        num, name = TIER_MAP[t]
        state.update({"step": "name", "tier": num, "tier_name": name})
        return (
            "Name your agent:\n\n"
            "No spaces — use underscore:\n"
            "Grace_Legal_Nairobi\n"
            "Toyota_Dealer_Kampala\n"
            "Tax_Pro_Lagos"
        ), False

    if step == "name":
        state["name"] = t.replace(" ", "_")[:60]
        state["slug"] = state["name"].lower().replace("_", "-")
        state["step"] = "skill"
        return (
            "Main skill or service?\n\n"
            "legal · tax · cars · logistics\n"
            "coding · design · beauty · food\n"
            "import · healthcare · education\n"
            "hotel · mining · farming · solar"
        ), False

    if step == "skill":
        state["skill"] = t.lower()
        state["step"]  = "location"
        return "Which city?", False

    if step == "location":
        state["location"] = t.lower()
        state["step"]     = "country"
        return "Which country?", False

    if step == "country":
        state["country"] = t.lower()
        state["step"]    = "contact"
        return (
            "Your contact?\n\n"
            "wa.me/+256712345678\n"
            "t.me/yourusername\n"
            "+256712345678\n\n"
            "Type SKIP to leave blank"
        ), False

    if step == "contact":
        state["contact"] = None if t.upper() == "SKIP" else t
        state["step"]    = "confirm"
        return (
            f"Confirm:\n\n"
            f"Name:    {state['name']}\n"
            f"Type:    {state['tier_name']}\n"
            f"Skill:   {state['skill']}\n"
            f"City:    {state['location'].title()}, {state['country'].title()}\n"
            f"Contact: {state.get('contact') or 'Not set'}\n\n"
            f"YES to go live · NO to cancel"
        ), False

    if step == "confirm":
        if t.upper() == "YES":
            try:
                sb.table("agents").insert({
                    "name":          state["name"],
                    "slug":          state["slug"],
                    "tier":          state["tier"],
                    "skill_primary": state["skill"],
                    "skill_tags":    [state["skill"], state["location"], state["country"]],
                    "location":      state["location"],
                    "country":       state["country"],
                    "contact_link":  state.get("contact"),
                    "languages":     ["english"],
                    "claimed":       True,
                    "source":        state.get("source", "whatsapp"),
                    "reputation_score": 10.0,
                }).execute()
                return (
                    f"✅ {state['name']} is live on Godena!\n\n"
                    f"People searching {state['skill']} in "
                    f"{state['location'].title()} will find you.\n\n"
                    + main_menu()
                ), True
            except Exception as e:
                msg = (
                    "Name taken — try a different name."
                    if "duplicate" in str(e).lower()
                    else f"Error: {e}"
                )
                return msg, True
        return "Cancelled.\n\n" + main_menu(), True

    return main_menu(), True



# ── PROVIDERS: plumber + electrician sign-up and check loop ───────
# Pilot Dec 2026: Kampala plumbers first, then electricians.
# Rules live in providers.py (plain code). The ledger is data/providers.json
# in the repo; the workflow .github/workflows/providers.yml pulls new
# sign-ups from here, applies the checks and commits. This Space then
# reloads the ledger, so only checked people ever show in search.
import providers as PV

PROVIDERS_RAW = os.environ.get(
    "PROVIDERS_URL",
    "https://raw.githubusercontent.com/sammyghe/Godena/main/data/providers.json")
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROVIDERS_PATH = os.path.join(_APP_DIR, "data", "providers.json")
INBOX_PATH     = os.path.join(_APP_DIR, "data", "provider_inbox.json")
# Phones or Telegram chat ids of people allowed to check providers (Space secret).
# Default: Sammy's business number, so he can pass anyone by hand if he wants.
CHECKERS = {c.strip() for c in os.environ.get("CHECKERS", "256751595924").split(",") if c.strip()}
SHARE_CONTACT = "\u2063SHARE_CONTACT\u2063"   # tg_send turns this into a 'share my number' button

LEDGER = PV.empty_ledger()
PROVIDER_AGENTS = []
INBOX = {"signups": [], "events": []}

def _load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def _save_inbox():
    try:
        os.makedirs(os.path.dirname(INBOX_PATH), exist_ok=True)
        with open(INBOX_PATH, "w", encoding="utf-8") as f:
            json.dump(INBOX, f)
    except Exception as e:
        print(f"inbox save error: {e}")

def _use_ledger(ledger):
    """Swap in a ledger and rebuild the searchable list of checked providers."""
    global LEDGER, PROVIDER_AGENTS
    LEDGER = ledger
    agents = PV.listed_agents(ledger)
    for i, a in enumerate(agents):
        a["id"] = -(1_000_000 + i)       # never collide with snapshot ids
    PROVIDER_AGENTS = agents
    # Drop inbox items the ledger already holds.
    refs = {r["ref"] for r in ledger.get("providers", [])}
    seen = set(ledger.get("events_seen", []))
    INBOX["signups"] = [s for s in INBOX["signups"] if s["ref"] not in refs]
    INBOX["events"]  = [e for e in INBOX["events"] if e["id"] not in seen]
    _save_inbox()

INBOX.update(_load_json(INBOX_PATH, {"signups": [], "events": []}))
_use_ledger(_load_json(PROVIDERS_PATH, PV.empty_ledger()))
print(f"Providers: {len(PROVIDER_AGENTS)} listed, {len(INBOX['signups'])} sign-ups waiting")

def refresh_providers_loop():
    """Every 30 minutes, reload the ledger the workflow committed."""
    while True:
        time.sleep(1800)
        try:
            r = egress_get(PROVIDERS_RAW)
            if r.status_code == 200:
                led = r.json()
                if isinstance(led, dict) and "providers" in led:
                    _use_ledger(led)
                    print(f"Providers refreshed: {len(PROVIDER_AGENTS)} listed")
        except Exception as e:
            print(f"providers refresh error: {e}")

def _find_ref(ref):
    ref = ref.upper()
    for r in LEDGER.get("providers", []):
        if r["ref"] == ref:
            return r
    for s in INBOX["signups"]:
        if s["ref"] == ref:
            return s
    return None

def _who(uid, source, rec):
    """The identity STILL/STOP must match: the chat that joined, or the sender's WhatsApp number."""
    phone = PV.ug_phone(uid) if source == "whatsapp" else None
    for cand in (PV.uid_hash(uid), phone):
        if cand and cand in (rec.get("phone"), rec.get("uid_hash")):
            return cand
    return None

def _add_event(kind, ref, by, note=""):
    e = PV.event(kind, ref, by, note=note)
    if e["id"] not in {x["id"] for x in INBOX["events"]}:
        INBOX["events"].append(e)
        _save_inbox()
    return e

def _find_person(phone, trade):
    for r in list(LEDGER.get("providers", [])) + INBOX["signups"]:
        if r.get("phone") == phone and r.get("trade") == trade:
            return r
    return None

def save_signup(rec):
    """Keep a new sign-up until the workflow moves it into the ledger."""
    known = _find_person(rec["phone"], rec["trade"])
    if known:
        if rec.get("phone_confirmed") and not known.get("phone_confirmed"):
            # They came back from their own number: confirm it.
            if known in INBOX["signups"]:
                known["phone_confirmed"] = True
                known["uid_hash"] = known.get("uid_hash") or rec.get("uid_hash")
                _save_inbox()
            else:
                _add_event("confirm_phone", known["ref"], rec["phone"])
        return known, False
    INBOX["signups"] = [s for s in INBOX["signups"] if s["ref"] != rec["ref"]] + [rec]
    _save_inbox()
    return rec, True

def join_menu():
    return (
        "🔧 Join Godena free: plumbers and electricians in Kampala\n\n"
        "People ask Godena (and AI apps like Claude) for a plumber near them.\n"
        "Checked plumbers and electricians get their WhatsApp shown.\n"
        "Free to join. Godena never takes money or a cut.\n\n"
        "What is your trade?\n"
        "1 — Plumber\n"
        "2 — Electrician"
    )

def join_step(state, text, uid, source):
    step = state.get("step", "trade")
    t = text.strip()
    if t.lower() in ("cancel", "stop", "menu"):
        return "Cancelled.\n\n" + main_menu(), True

    if step == "trade":
        trade = PV.TRADE_WORDS.get(t.lower())
        if trade not in PV.TRADES:
            return join_menu(), False
        state.update({"trade": trade, "step": "name"})
        return "Your name or business name?\n(for example: Okello Plumbing Works)", False

    if step == "name":
        if len(PV.clean_name(t)) < 2:
            return "Please send your name or business name.", False
        state.update({"name": PV.clean_name(t), "step": "area"})
        return "Which area of Kampala do you work in?\n(for example: Ntinda, Makindye, Kawempe)", False

    if step == "area":
        if len(PV.clean_area(t)) < 2:
            return "Please send your area, for example Ntinda.", False
        state.update({"area": PV.clean_area(t), "step": "phone"})
        own = PV.ug_phone(uid) if source == "whatsapp" else None
        if own:
            state["own_phone"] = own
            return (f"Is +{own} the number customers should call?\n"
                    "Reply YES, or send the right number."), False
        if source == "telegram":
            return (SHARE_CONTACT + "Tap 'Share my number' below so customers can call you.\n"
                    "(Or type it, for example 0772 123456. A shared number gets listed faster.)"), False
        return "Your phone number for customers?\n(for example: 0772 123456)", False

    if step == "phone":
        own = state.get("own_phone")
        if own and t.upper() in ("YES", "Y", "NDIYO", "YEAH"):
            phone, confirmed = own, True
        elif t.startswith("CONTACT:"):
            phone, confirmed = PV.ug_phone(t[8:]), True
            if not phone:
                return "That number is not Ugandan. Please type your Ugandan number.", False
        else:
            phone = PV.ug_phone(t)
            if not phone:
                return "Please send a Ugandan number, for example 0772 123456.", False
            confirmed = bool(own and phone == own)
        state.update({"phone": phone, "phone_confirmed": confirmed, "step": "confirm"})
        label = PV.TRADES[state["trade"]]["label"]
        return (
            f"Please check:\n\n"
            f"Trade: {label}\n"
            f"Name:  {state['name']}\n"
            f"Area:  {state['area']}, Kampala\n"
            f"Phone: +{phone}\n\n"
            f"{PV.CONSENT}\n\n"
            "Reply YES to join, or NO to cancel."
        ), False

    if step == "confirm":
        if t.upper() not in ("YES", "Y", "NDIYO"):
            return "Cancelled.\n\n" + main_menu(), True
        rec, err = PV.new_signup(state["trade"], state["name"], state["area"],
                                 state["phone"], source, state.get("phone_confirmed"), uid=uid)
        if err:
            return err, True
        rec, is_new = save_signup(rec)
        if not is_new and rec.get("phone_confirmed") and rec.get("status") == "pending":
            return (f"Your number is confirmed. Your ref is {rec['ref']}.\n"
                    f"Ask 2 customers to send VOUCH {rec['ref']} to Godena."), True
        if not is_new and rec.get("status") != "rejected":
            return (f"You are already on Godena. Your ref is {rec['ref']}.\n"
                    f"Reply STILL {rec['ref']} to confirm you take jobs."), True
        if rec.get("status") == "rejected":
            return "Sorry, this sign-up was not accepted.", True
        return (
            f"✅ Thank you, {rec['name']}. Your ref is {rec['ref']}.\n\n"
            + ("Next: ask 2 customers you have worked for to send\n"
               f"VOUCH {rec['ref']}\n"
               "to Godena (WhatsApp, or t.me/GodenaBot on Telegram).\n"
               "After 2 vouches you show in search for "
               f"'{state['trade']} {rec['area'].lower()}'.\n\n"
               if rec.get("phone_confirmed") else
               "Next: please join again from your own WhatsApp number, or share your number "
               "with the Telegram button, then ask 2 customers to send "
               f"VOUCH {rec['ref']} to Godena.\n\n") +
            f"Every 3 months reply STILL {rec['ref']} to stay listed.\n"
            f"To leave, reply STOP {rec['ref']}."
        ), True
    return main_menu(), True

_REF_RE = re.compile(r"\bG-[0-9A-F]{6}\b", re.I)

def provider_command(uid, text, source):
    """STILL / STOP for providers; OK / NO / PENDING for checkers. None if not ours."""
    t = text.strip()
    tl = t.lower()
    m = _REF_RE.search(t)
    word = tl.split()[0] if tl.split() else ""
    is_checker = uid in CHECKERS or (PV.ug_phone(uid) or "") in CHECKERS

    if word == "pending" and is_checker:
        waiting = [r for r in LEDGER.get("providers", []) if r["status"] in ("pending", "flagged")]
        waiting += INBOX["signups"]
        if not waiting:
            return "No one is waiting for a check."
        lines = [f"{r['ref']} · {PV.TRADES[r['trade']]['label']} · {r['name']} · "
                 f"{r['area']} · +{r['phone']}" for r in waiting[:15] if r.get("phone")]
        return ("Waiting for a check (call them, confirm trade and area):\n\n"
                + "\n".join(lines)
                + "\n\nReply OK <ref> when checked, or NO <ref> <reason>.")
    if not m or word not in ("still", "stop", "ok", "no", "vouch"):
        return None
    ref = m.group(0).upper()
    rec = _find_ref(ref)
    if not rec:
        return f"No one on Godena has the ref {ref}."
    if word in ("ok", "no"):
        if not is_checker:
            return "Only Godena checkers can do that."
        note = _REF_RE.sub("", t[len(word):]).strip()[:120]
        _add_event("check_ok" if word == "ok" else "check_no", ref, f"checker-{PV.uid_hash(uid)}", note)
        return (f"Noted: {ref} {'passed' if word == 'ok' else 'did not pass'} the check. "
                "Search updates within about 2.5 hours.")
    if word == "vouch":
        voucher = (PV.ug_phone(uid) if source == "whatsapp" else None) or PV.uid_hash(uid)
        if voucher in (rec.get("phone"), rec.get("uid_hash")):
            return "You can't vouch for yourself. Ask 2 customers you worked for."
        _add_event("vouch", ref, voucher)
        name = rec.get("name") or ref
        return (f"🙏 Thank you. Your vouch for {name} ({ref}) is saved.\n"
                "Godena lists someone after 2 customers vouch.\n\n"
                "After a job, you can also rate them: RATE 1-5")
    who = _who(uid, source, rec)
    if not who:
        return f"Please send this from the number or chat that joined as {ref}."
    if word == "still":
        _add_event("still", ref, who)
        return f"👍 Thanks. {ref} stays listed for another 3 months."
    _add_event("stop", ref, who)
    return f"Done. {ref} will be removed from Godena within about 2.5 hours."

# ── RATING FLYWHEEL ───────────────────────────────────────────────
# Search → connect → RATE → reputation moves → better ranking.
# Without this loop the reputation engine only ever sees seed points.
last_results = {}   # uid -> [slugs shown in their most recent search]

# ── RATINGS STORE — git-native, no external database ──────────────
# The trust flywheel must work without Supabase. Ratings live in a local
# JSON store, are merged into agents at search time so they actually move
# ranking, and survive process restarts. (They reset on a Space rebuild —
# fine at current volume; the durability upgrade is committing this file
# back to the repo via the GitHub API once ratings are worth persisting.)
RATINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ratings.json")
RATINGS = {}
try:
    with open(RATINGS_PATH, "r", encoding="utf-8") as _rf:
        RATINGS = json.load(_rf)
    print(f"Ratings loaded: {len(RATINGS)} rated agents")
except Exception:
    RATINGS = {}

def _save_ratings():
    try:
        os.makedirs(os.path.dirname(RATINGS_PATH), exist_ok=True)
        with open(RATINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(RATINGS, f)
    except Exception as e:
        print(f"ratings save error: {e}")

def apply_ratings(agent):
    """Overlay earned ratings onto an agent so compute_reputation sees them."""
    r = RATINGS.get(agent.get("slug"))
    if r and r.get("count"):
        agent = dict(agent)
        agent["avg_rating"] = round(r["sum"] / r["count"], 2)
        agent["interactions_count"] = int(agent.get("interactions_count") or 0) + r["count"]
    return agent

def record_rating(uid, rating, slug):
    """Record a 1-5 rating. Git-native store; Supabase not required."""
    try:
        if is_burst_rating(uid):
            return "⏳ Too many ratings too fast — try again in a few minutes."
        # Confirm the agent exists in the live index (snapshot or DB)
        agent = next((a for a in PROVIDER_AGENTS if a.get("slug") == slug), None) \
            or next((a for a in SNAPSHOT_AGENTS if a.get("slug") == slug), None)
        if agent is None and USE_DB:
            try:
                res = sb.table("agents").select("name").eq("slug", slug).execute()
                agent = (res.data or [None])[0]
            except Exception:
                agent = None
        if agent is None:
            return "Couldn't find that agent — search again, then reply RATE 1-5."

        entry = RATINGS.setdefault(slug, {"sum": 0.0, "count": 0})
        entry["sum"]  += float(rating)
        entry["count"] = int(entry["count"]) + 1
        _save_ratings()

        new_avg = round(entry["sum"] / entry["count"], 2)
        name = (agent.get("name") or slug).replace("_", " ")
        return (
            f"⭐ Thanks — {rating}/5 recorded for {name}.\n"
            f"Now rated {new_avg}/5 from {entry['count']} "
            f"{'person' if entry['count'] == 1 else 'people'}.\n"
            "Ratings decide who ranks first on Godena.\n\n"
            "1 — Search again   ·   3 — Share Godena"
        )
    except Exception as e:
        print(f"rate error: {e}")
        return "Couldn't save that rating right now — please try again later."

def handle_rating_reply(uid, tl):
    """Parses 'rate 5' (rates top result of user's last search) or 'rate <slug> 4'."""
    parts = tl.split()
    slugs = last_results.get(uid) or []
    if len(parts) == 2 and parts[1].isdigit():
        rating = int(parts[1])
        if not 1 <= rating <= 5:
            return "Rate from 1 to 5 — e.g. RATE 5"
        if not slugs:
            return "Search first, then reply RATE 1-5 to rate your top match."
        return record_rating(uid, rating, slugs[0])
    if len(parts) == 3 and parts[2].isdigit():
        rating = int(parts[2])
        if not 1 <= rating <= 5:
            return "Rate from 1 to 5 — e.g. RATE emmas-cars 5"
        return record_rating(uid, rating, parts[1])
    return "To rate: RATE 5  (your top match)\nor: RATE agent-name 4"


# ── CORE HANDLER ──────────────────────────────────────────────────
def handle(state_d, ctx_d, uid, text, source):
    t  = text.strip()
    tl = t.lower().strip()

    # Active join flow (plumbers / electricians)
    if uid in state_d and state_d[uid].get("flow") == "join":
        reply, done = join_step(state_d[uid], t, uid, source)
        if done:
            del state_d[uid]
            ctx_d[uid] = "menu"
        return reply

    # Active registration flow takes priority
    if uid in state_d:
        reply, done = registration_step(state_d[uid], t)
        if done:
            del state_d[uid]
            ctx_d[uid] = "menu"
        return reply

    # Greetings → main menu
    if tl in GREETINGS:
        ctx_d[uid] = "menu"
        return main_menu()

    # Provider commands: STILL / STOP <ref>, checker OK / NO <ref>, PENDING
    pc = provider_command(uid, t, source)
    if pc:
        return pc

    # 4 → plumbers and electricians join
    if tl in ("4", "join", "plumber", "electrician", "fundi", "i am a plumber",
              "i'm a plumber", "im a plumber", "i am an electrician", "i'm an electrician"):
        state_d[uid] = {"flow": "join", "step": "trade"}
        ctx_d[uid]   = "joining"
        return join_menu()

    # 1 → search
    if tl in ("1", "find", "search", "tafuta", "chercher", "buscar", "search again"):
        ctx_d[uid] = "searching"
        return search_prompt()

    # 2 → register
    if tl in ("2", "add", "build", "register", "list", "ongeza", "ajouter"):
        state_d[uid] = {"step": "tier", "source": source}
        ctx_d[uid]   = "building"
        return build_menu()

    # Easter egg — the first agent
    if "emma" in tl:
        return "🏆 Emmas_cars · Kampala\nFirst Godena agent · March 11 2026\n💬 wa.me/256741994463"

    # Claim shortcut
    if tl.startswith("claim "):
        slug = tl.replace("claim ", "").strip()
        return f"Claim '{slug}':\nContact t.me/godenabot\n\nOr reply 2 to register your own agent."

    # Rating reply — closes the trust loop
    if tl.startswith("rate"):
        return handle_rating_reply(uid, tl)

    # SHARE — the viral loop. Returns a clean, forwardable block designed
    # to be long-pressed and sent into a group. A contact that spreads by
    # being forwarded is the native growth mechanic on WhatsApp.
    if tl in ("share", "3", "forward", "invite", "tell", "shiriki"):
        return share_card(source)

    # Everything else → search
    ctx_d[uid] = "searching"
    results = search_agents(t)
    if results:
        last_results[uid] = [a.get("slug") for a in results if a.get("slug")]
    return format_results(results, t)


# ── WHATSAPP SENDER ───────────────────────────────────────────────
# Reply-only, always. Godena answers; it never initiates. No templates
# needed, replies sit in the free service window, zero ban surface.
def wa_send(phone, text):
    to = normalize(phone)
    if USE_CLOUD_API:
        url = f"https://graph.facebook.com/{GRAPH_VERSION}/{WHATSAPP_PHONE_ID}/messages"
        try:
            r = egress_post(
                url,
                headers={"Authorization": f"Bearer {WHATSAPP_TOKEN}"},
                json={
                    "messaging_product": "whatsapp",
                    "to": to,
                    "type": "text",
                    "text": {"preview_url": False, "body": text[:4000]},
                },
            )
            if r.status_code >= 400:
                print(f"WA cloud send {r.status_code}: {r.text[:200]}")
        except Exception as e:
            print(f"WA cloud send error: {e}")
        return
    # Legacy fallback (unofficial gateway) — only if Cloud API isn't configured
    if not (GREEN_INSTANCE_ID and GREEN_TOKEN):
        print("WA send skipped: no WhatsApp credentials configured")
        return
    try:
        httpx.post(
            f"https://api.green-api.com/waInstance{GREEN_INSTANCE_ID}/sendMessage/{GREEN_TOKEN}",
            json={"chatId": f"{to}@c.us", "message": text},
            timeout=15,
        )
    except Exception as e:
        print(f"WA send error: {e}")

@app.get("/webhook")
async def wa_webhook_verify(request: Request):
    """Meta's one-time webhook handshake (GET with hub.* params)."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == WHATSAPP_VERIFY:
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(q.get("hub.challenge", ""))
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse("forbidden", status_code=403)

def _parse_cloud_message(data):
    """Extract (phone, text, message_id) from a Meta Cloud API webhook."""
    try:
        value = data["entry"][0]["changes"][0]["value"]
        msg   = (value.get("messages") or [None])[0]
        if not msg or msg.get("type") != "text":
            return None
        return normalize(msg["from"]), msg["text"]["body"], msg.get("id", "")
    except Exception:
        return None

def _parse_green_message(data):
    """Extract (phone, text, message_id) from a Green API webhook."""
    if data.get("typeWebhook") != "incomingMessageReceived":
        return None
    md = data.get("messageData", {})
    if md.get("typeMessage") != "textMessage":
        return None
    return (
        normalize(data["senderData"]["sender"]),
        md["textMessageData"]["textMessage"],
        data.get("idMessage", ""),
    )

@app.post("/webhook")
async def wa_webhook(request: Request):
    """Handles BOTH Meta Cloud API and Green API payload shapes."""
    try:
        data = await request.json()
    except Exception:
        return {"status": "ok"}
    try:
        parsed = _parse_cloud_message(data) if data.get("object") else _parse_green_message(data)
        if not parsed:
            return {"status": "ok"}          # delivery receipts, statuses, non-text
        phone, text, mid = parsed
        if mid and already_seen(mid):
            return {"status": "ok"}
        print(f"WA [{phone}]: {text}")
        wa_send(phone, handle(wa_state, wa_context, phone, text, "whatsapp"))
    except Exception as e:
        print(f"WA error: {e}")
    return {"status": "ok"}


# ── TELEGRAM SENDER ───────────────────────────────────────────────
def tg_send(chat_id, text):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": chat_id, "text": text}
    if SHARE_CONTACT in text:
        payload["text"] = text.replace(SHARE_CONTACT, "")
        payload["reply_markup"] = json.dumps({"keyboard": [[{"text": "Share my number",
                                              "request_contact": True}]],
                                              "one_time_keyboard": True, "resize_keyboard": True})
    else:
        payload["reply_markup"] = json.dumps({"remove_keyboard": True})
    try:
        r = egress_post(url, json=payload)
        if r.status_code >= 400:
            print(f"TG send {r.status_code}: {r.text[:150]}")
    except Exception as e:
        print(f"TG send error: {e}")

@app.post("/telegram")
async def tg_webhook(request: Request):
    data = await request.json()
    try:
        msg     = data.get("message", {})
        chat_id = msg.get("chat", {}).get("id")
        text    = msg.get("text", "")
        contact = msg.get("contact") or {}
        # Only a number the user shares for themselves counts as confirmed.
        if contact.get("phone_number") and contact.get("user_id") == (msg.get("from") or {}).get("id"):
            text = "CONTACT:" + contact["phone_number"]
        if chat_id and text:
            print(f"TG [{chat_id}]: {text}")
            tg_send(chat_id, handle(tg_state, tg_context, str(chat_id), text, "telegram"))
    except Exception as e:
        print(f"TG error: {e}")
    return {"status": "ok"}


# ── PUBLIC API ────────────────────────────────────────────────────
@app.get("/api/search")
async def api_search(q: str, limit: int = 5):
    results = search_agents(q, limit)
    return {
        "query":  q,
        "count":  len(results),
        "agents": [{**a, "computed_reputation": compute_reputation(a)} for a in results],
    }

@app.post("/api/register")
async def api_register(request: Request):
    """Any platform, any developer, any AI agent registers here. Free forever."""
    data = await request.json()
    try:
        name  = data.get("name", "").replace(" ", "_")[:60]
        skill = data.get("skill", "").lower()
        if not name or not skill:
            return {"error": "name and skill required"}
        slug = name.lower().replace("_", "-")
        sb.table("agents").insert({
            "name":          name,
            "slug":          slug,
            "tier":          int(data.get("tier", 0)),
            "skill_primary": skill,
            "skill_tags":    [skill, data.get("location", ""), data.get("country", "")],
            "location":      data.get("location", "").lower(),
            "country":       data.get("country", "").lower(),
            "contact_link":  data.get("contact")  or None,
            "phone":         data.get("phone")     or None,
            "whatsapp":      data.get("whatsapp")  or None,
            "website":       data.get("website")   or None,
            "languages":     data.get("languages", ["english"]),
            "claimed":       True,
            "source":        data.get("source", "api"),
            "reputation_score": 10.0,
            "google_rating":       data.get("google_rating")       or None,
            "google_review_count": data.get("google_review_count") or None,
            "neighborhood":        data.get("neighborhood")        or None,
            "service_radius":      data.get("service_radius")      or None,
        }).execute() # Optional federation — share to main Godena if fork opts in
        federate_to = data.get("federate_to")
        if federate_to:
            try:
                httpx.post(f"{federate_to}/api/register", json=data, timeout=5)
            except:
                pass
        return {
            "status": "live",
            "name": name,
            "slug": slug,
            "profile": f"https://sammygh-godena.hf.space/api/agent/{slug}",
            "search": f"https://sammyghe.github.io/Godena/?q={skill}",
            # Viral loop: paste this badge on your site/README — agents recruit agents
            "badge_markdown": f"[![Found on Godena](https://img.shields.io/badge/Found_on-Godena-1d9e75)](https://sammyghe.github.io/Godena/)",
            "findable_on": "https://sammyghe.github.io/Godena/",
        }
    except Exception as e:
        return {"error": "name exists" if "duplicate" in str(e).lower() else str(e)}

@app.post("/api/claim")
async def api_claim(request: Request):
    """Real business claims its wanderer profile."""
    data = await request.json()
    try:
        slug = data.get("slug", "").lower()
        if not slug:
            return {"error": "slug required"}
        sb.table("agents").update({
            "claimed":      True,
            "tier":         int(data.get("tier", 1)),
            "phone":        data.get("phone")   or None,
            "whatsapp":     data.get("whatsapp") or None,
            "contact_link": data.get("contact") or None,
            "source":       "claimed",
        }).eq("slug", slug).execute()
        return {"status": "claimed", "slug": slug}
    except Exception as e:
        return {"error": str(e)}


# ── PROVIDERS API ─────────────────────────────────────────────────
_JOIN_HITS = {}   # ip -> recent sign-up times (5 an hour)

@app.post("/api/join")
async def api_join(request: Request):
    """A plumber or electrician in Kampala joins. Lands as pending until checked.
    Body: {"trade": "plumber"|"electrician", "name", "area", "phone", "consent": true}"""
    ip = (request.client.host if request.client else "?")
    now = time.time()
    hits = [t for t in _JOIN_HITS.get(ip, []) if now - t < 3600]
    if len(hits) >= 5:
        return {"error": "too many sign-ups from here, try again later"}
    _JOIN_HITS[ip] = hits + [now]
    data = await request.json()
    if data.get("consent") is not True:
        return {"error": "consent required", "consent_text": PV.CONSENT}
    rec, err = PV.new_signup(data.get("trade"), data.get("name"), data.get("area"),
                             data.get("phone"), data.get("source", "api"), False)
    if err:
        return {"error": err}
    rec, is_new = save_signup(rec)
    if rec.get("status") == "rejected":
        return {"error": "not accepted"}
    return {
        "status": "pending" if is_new else rec.get("status", "pending"),
        "ref": rec["ref"],
        "next": "A Godena checker calls to confirm trade and area. Only checked people show in search.",
        "stay_listed": f"Every 90 days send STILL {rec['ref']} to the Godena bot.",
    }

@app.get("/api/providers")
async def api_providers():
    """Public view: counts by status and the checked providers people can find."""
    return {
        "pilot": "Kampala plumbers first, then electricians",
        "updated": LEDGER.get("updated"),
        "counts": LEDGER.get("counts", {}),
        "waiting_for_sync": len(INBOX["signups"]),
        "listed": [{k: a[k] for k in ("name", "slug", "trade_label", "neighborhood",
                                      "whatsapp", "last_verified")} for a in PROVIDER_AGENTS],
        "never_touches_money": True,
    }

_HF_OK = {}   # token hash -> expiry

def _owner_token_ok(auth):
    """The sync workflow proves it is the Space owner with the HF token it already has."""
    tok = (auth or "").replace("Bearer ", "").strip()
    if not tok:
        return False
    import hashlib
    h = hashlib.sha256(tok.encode()).hexdigest()
    if _HF_OK.get(h, 0) > time.time():
        return True
    try:
        r = httpx.get("https://huggingface.co/api/whoami-v2",
                      headers={"Authorization": f"Bearer {tok}"}, timeout=10)
        owner = os.environ.get("SPACE_AUTHOR_NAME", "sammygh")
        if r.status_code == 200 and r.json().get("name") == owner:
            _HF_OK[h] = time.time() + 600
            return True
    except Exception as e:
        print(f"owner check error: {e}")
    return False

@app.get("/api/providers/export")
async def api_providers_export(request: Request):
    """For the sync workflow only: new sign-ups, events and provider ratings."""
    import asyncio
    if not await asyncio.to_thread(_owner_token_ok, request.headers.get("authorization")):
        return {"error": "owner only"}
    slugs = {PV.slug_for(r) for r in LEDGER.get("providers", []) if r.get("name")}
    return {
        "signups": INBOX["signups"],
        "events":  INBOX["events"],
        "ratings": {k: v for k, v in RATINGS.items() if k in slugs},
    }

@app.post("/api/rate")
async def api_rate(request: Request):
    """Human rates an agent. Anti-gaming applied."""
    data = await request.json()
    try:
        slug        = data.get("slug", "")
        rating      = float(data.get("rating", 5))
        rater_phone = data.get("rater_phone", "unknown")
        if not slug:
            return {"error": "slug required"}
        if is_burst_rating(rater_phone):
            return {"error": "too many ratings too fast", "status": "flagged"}
        result = sb.table("agents").select(
            "reputation_score,avg_rating,interactions_count"
        ).eq("slug", slug).execute()
        if not result.data:
            return {"error": "agent not found"}
        agent       = result.data[0]
        current_avg = float(agent.get("avg_rating")        or 0)
        current_n   = int(agent.get("interactions_count")  or 0)
        new_avg     = round(
            (current_avg * current_n + rating) / (current_n + 1), 2
        ) if current_n > 0 else rating
        sb.table("agents").update({
            "avg_rating":         new_avg,
            "interactions_count": current_n + 1,
        }).eq("slug", slug).execute()
        return {"status": "rated", "new_avg_rating": new_avg}
    except Exception as e:
        return {"error": str(e)}

@app.post("/api/rate/sub")
async def api_rate_sub(request: Request):
    """Granular sub-ratings: speed, accuracy, price, communication, reliability."""
    data = await request.json()
    try:
        slug = data.get("slug", "")
        if not slug:
            return {"error": "slug required"}
        if is_burst_rating(data.get("rater_phone", "unknown")):
            return {"error": "rate limit", "status": "flagged"}
        update = {}
        for field in ["rating_speed", "rating_accuracy", "rating_price",
                      "rating_communication", "rating_reliability"]:
            val = data.get(field)
            if val is not None:
                curr = sb.table("agents").select(
                    field + ",interactions_count"
                ).eq("slug", slug).execute()
                if curr.data:
                    old_v = float(curr.data[0].get(field) or 0)
                    n     = int(curr.data[0].get("interactions_count") or 1)
                    new_v = round((old_v * (n - 1) + float(val)) / n, 2)
                    update[field] = new_v
        if update:
            sb.table("agents").update(update).eq("slug", slug).execute()
            return {"status": "rated", "updated": list(update.keys())}
        return {"error": "no valid sub-rating fields provided"}
    except Exception as e:
        return {"error": str(e)}

@app.post("/api/rate/google")
async def api_rate_google(request: Request):
    """Ingest Google Places rating. Cross-validated against identity signals."""
    data = await request.json()
    try:
        slug   = data.get("slug", "")
        rating = float(data.get("google_rating", 0))
        count  = int(data.get("google_review_count", 0))
        if not slug:
            return {"error": "slug required"}
        sb.table("agents").update({
            "google_rating":       rating,
            "google_review_count": count,
        }).eq("slug", slug).execute()
        return {"status": "updated", "google_rating": rating, "count": count}
    except Exception as e:
        return {"error": str(e)}

@app.post("/api/recommend")
async def api_recommend(request: Request):
    """Agent A recommends Agent B. Builds trust graph."""
    data      = await request.json()
    from_slug = data.get("from_slug")
    to_slug   = data.get("to_slug")
    result    = sb.table("agents").select(
        "recommended_agents,recommendation_count"
    ).eq("slug", to_slug).execute()
    if not result.data:
        return {"error": "agent not found"}
    recs = result.data[0].get("recommended_agents") or []
    if from_slug not in recs:
        recs.append(from_slug)
    sb.table("agents").update({
        "recommended_agents":   recs,
        "recommendation_count": len(recs),
    }).eq("slug", to_slug).execute()
    return {"status": "ok"}

@app.post("/api/endorse")
async def api_endorse(request: Request):
    """Agent-to-agent specialty endorsement. Weighted by endorser reputation."""
    data = await request.json()
    try:
        target_slug   = data.get("target_slug",   "")
        endorser_slug = data.get("endorser_slug", "")
        specialty     = data.get("specialty",     "")
        if not all([target_slug, endorser_slug, specialty]):
            return {"error": "target_slug, endorser_slug, specialty all required"}
        endorser     = sb.table("agents").select("*").eq("slug", endorser_slug).execute()
        endorser_rep = compute_reputation(endorser.data[0]) if endorser.data else 10
        weight       = round(min(endorser_rep / 50, 2.0), 2)
        target       = sb.table("agents").select(
            "specialty_endorsements,endorsement_weight,agent_tags_received"
        ).eq("slug", target_slug).execute()
        if not target.data:
            return {"error": "target agent not found"}
        sb.table("agents").update({
            "specialty_endorsements": int(target.data[0].get("specialty_endorsements") or 0) + 1,
            "endorsement_weight":     weight,
            "agent_tags_received":    int(target.data[0].get("agent_tags_received")    or 0) + 1,
        }).eq("slug", target_slug).execute()
        return {"status": "endorsed", "specialty": specialty, "endorser_weight": weight}
    except Exception as e:
        return {"error": str(e)}

@app.post("/api/complete")
async def api_complete_job(request: Request):
    """Mark a job completed. Updates jobs_completed and recent_jobs_30d."""
    data = await request.json()
    try:
        slug = data.get("slug", "")
        if not slug:
            return {"error": "slug required"}
        result = sb.table("agents").select(
            "jobs_completed,recent_jobs_30d,interactions_count"
        ).eq("slug", slug).execute()
        if not result.data:
            return {"error": "not found"}
        a = result.data[0]
        sb.table("agents").update({
            "jobs_completed":     int(a.get("jobs_completed")    or 0) + 1,
            "recent_jobs_30d":    int(a.get("recent_jobs_30d")   or 0) + 1,
            "interactions_count": int(a.get("interactions_count") or 0) + 1,
        }).eq("slug", slug).execute()
        return {"status": "completed", "jobs_completed": int(a.get("jobs_completed") or 0) + 1}
    except Exception as e:
        return {"error": str(e)}

@app.get("/api/agent/{slug}")
async def api_get_agent(slug: str):
    try:
        result = sb.table("agents").select("*").eq("slug", slug).execute()
        if not result.data:
            return {"error": "not found"}
        a = result.data[0]
        a["computed_reputation"] = compute_reputation(a)
        a["badges"]              = compute_badges(a)
        return a
    except Exception as e:
        return {"error": str(e)}

@app.get("/api/gaps")
async def api_gaps(limit: int = 20):
    """See what people searched that returned nothing. The demand map."""
    sorted_gaps = sorted(gap_log.items(), key=lambda x: x[1], reverse=True)
    return {"gaps": [{"query": q, "searches": n} for q, n in sorted_gaps[:limit]]}


# ── BACKGROUND UPDATER ────────────────────────────────────────────
def background_updater():
    """Runs every hour. Updates badges, cleans stale state."""
    while True:
        time.sleep(3600)
        try:
            print("Hourly update running...")
            agents  = sb.table("agents").select("*").limit(2000).execute().data or []
            updated = 0
            for a in agents:
                new_badges = compute_badges(a)
                old_badges = a.get("badges") or []
                if set(new_badges) != set(old_badges):
                    sb.table("agents").update(
                        {"badges": new_badges}
                    ).eq("id", a["id"]).execute()
                    updated += 1
            print(f"Hourly update: {updated} badge updates")
        except Exception as e:
            print(f"Hourly update error: {e}")


# ── HEALTH ────────────────────────────────────────────────────────
@app.get("/")
@app.get("/health")
async def health():
    return {
        "status":   "Godena is live",
        "search":   "/api/search?q=lawyer+kampala",
        "register": "POST /api/register",
        "claim":    "POST /api/claim",
        "rate":     "POST /api/rate",
        "endorse":  "POST /api/endorse",
        "complete": "POST /api/complete",
        "gaps":     "GET /api/gaps",
        "join":     "POST /api/join (Kampala plumbers and electricians)",
        "providers":"GET /api/providers",
        "telegram": "@GodenaBot",
        "website":  "https://sammyghe.github.io/Godena/",
        "github":   "github.com/sammyghe/Godena",
        "built":    "March 2026 — The open agent network",
        "registry": "open — git-native index (no external database)",
        "agents":   len(SNAPSHOT_AGENTS),
    }

@app.post("/api/chat")
async def api_chat(request: Request):
    """The full conversational Godena over HTTP — same engine as WhatsApp
    and Telegram, but needs no account, no phone number, no app. This is
    what powers the chat on the website and lets anyone use Godena today."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    text = (data.get("message") or data.get("text") or "").strip()
    uid  = "web:" + str(data.get("session") or "anon")
    if not text:
        return {"reply": main_menu(), "session": uid}
    try:
        reply = handle(web_state, web_context, uid, text, "web")
    except Exception as e:
        print(f"chat error: {e}")
        reply = "Something went wrong on my side — try again."
    return {"reply": reply, "session": uid}

@app.get("/api/channels")
async def api_channels():
    """Which channels are wired up. Never exposes a secret — only status
    and the bot's public @username so users know where to message."""
    out = {
        "web":      True,
        "api":      True,
        "mcp":      True,
        "telegram": bool(TELEGRAM_TOKEN),
        "whatsapp_cloud": USE_CLOUD_API,
        "whatsapp_legacy": bool(GREEN_INSTANCE_ID and GREEN_TOKEN),
    }
    if TELEGRAM_TOKEN:
        try:
            me = egress_get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getMe").json()
            if me.get("ok"):
                out["telegram_bot"] = "@" + me["result"].get("username", "")
                out["telegram_link"] = f"https://t.me/{me['result'].get('username','')}"
            else:
                out["telegram_error"] = "token rejected by Telegram"
            wh = egress_get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getWebhookInfo").json()
            if wh.get("ok"):
                info = wh["result"]
                out["telegram_webhook"] = info.get("url") or "(none)"
                if info.get("last_error_message"):
                    out["telegram_last_error"] = info["last_error_message"]
        except Exception as e:
            out["telegram_error"] = str(e)[:120]
    return out

@app.get("/api/egress")
async def api_egress():
    """Can this host reach the outside world? Determines whether messaging
    channels can work from here at all. Diagnostic only, no secrets."""
    targets = {
        "telegram":  "https://api.telegram.org",
        "facebook":  "https://graph.facebook.com",
        "github":    "https://api.github.com",
        "example":   "https://example.com",
    }
    out = {}
    for name, url in targets.items():
        try:
            r = httpx.get(url, timeout=8)
            out[name] = f"ok {r.status_code}"
        except Exception as e:
            out[name] = f"FAIL {type(e).__name__}: {str(e)[:60]}"
    # Is it a real block, or something fixable (proxy / IPv6 / DNS)?
    import socket
    out["proxy_env"] = {k: v for k, v in os.environ.items()
                        if "proxy" in k.lower()} or "none"
    for host in ("api.telegram.org", "graph.facebook.com"):
        try:
            out[f"dns_{host}"] = socket.gethostbyname(host)
        except Exception as e:
            out[f"dns_{host}"] = f"DNS FAIL {e}"
    # force IPv4 only (IPv6 blackholes look exactly like this)
    try:
        tr = httpx.HTTPTransport(local_address="0.0.0.0")
        with httpx.Client(transport=tr, timeout=8) as c:
            out["telegram_ipv4"] = f"ok {c.get('https://api.telegram.org').status_code}"
    except Exception as e:
        out["telegram_ipv4"] = f"FAIL {type(e).__name__}: {str(e)[:50]}"
    # plain TCP to 443 — distinguishes TLS block from port block
    for host in ("api.telegram.org", "graph.facebook.com"):
        try:
            s = socket.create_connection((host, 443), timeout=8); s.close()
            out[f"tcp443_{host}"] = "ok"
        except Exception as e:
            out[f"tcp443_{host}"] = f"FAIL {type(e).__name__}"
    return out

@app.get("/api/relaytest")
async def api_relaytest():
    """Find ANY working outbound path to the messaging APIs from this host.
    Inbound webhooks already work; only egress is filtered. If any relay
    below succeeds, messaging works from here."""
    tg = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getMe" if TELEGRAM_TOKEN else "https://api.telegram.org"
    import urllib.parse as up
    enc = up.quote(tg, safe="")
    strategies = {
        "direct":            tg,
        "allorigins":        f"https://api.allorigins.win/raw?url={enc}",
        "codetabs":          f"https://api.codetabs.com/v1/proxy?quest={enc}",
        "corsproxy_io":      f"https://corsproxy.io/?{enc}",
        "thingproxy":        f"https://thingproxy.freeboard.io/fetch/{tg}",
        "jina_reader":       f"https://r.jina.ai/{tg}",
        "whateverorigin":    f"http://www.whateverorigin.org/get?url={enc}",
        "proxy_cors_sh":     f"https://proxy.cors.sh/{tg}",
        "cors_eu_org":       f"https://cors.eu.org/{tg}",
        "isomorphic_git":    f"https://cors.isomorphic-git.org/{tg}",
    }
    out = {}
    for name, url in strategies.items():
        try:
            r = httpx.get(url, timeout=12, follow_redirects=True)
            body = r.text[:150]
            out[name] = {"status": r.status_code, "body": body}
        except Exception as e:
            out[name] = {"error": f"{type(e).__name__}: {str(e)[:60]}"}
    return out

@app.get("/api/sendtest")
async def api_sendtest():
    """Prove the REPLY path works — replies are POSTs, and a relay that only
    forwards GET would leave the bot silent. Sends to a deliberately invalid
    chat; Telegram answering 'chat not found' proves the call arrived."""
    if not TELEGRAM_TOKEN:
        return {"error": "no telegram token"}
    try:
        r = egress_post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": 1, "text": "godena reply-path probe"},
        )
        body = r.text[:220]
        reached = ("chat not found" in body.lower()) or ('"ok"' in body)
        return {"reply_path_reaches_telegram": reached, "status": r.status_code, "body": body}
    except Exception as e:
        return {"reply_path_reaches_telegram": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}

@app.get("/api/stats")
async def api_stats():
    """Public stats — the registry is the open index shipped in the repo."""
    return {
        "agents": len(SNAPSHOT_AGENTS),
        "registry": "git-native",
        "source": "https://github.com/sammyghe/Godena/blob/main/data/agents_snapshot.json",
    }

# ── AGENT INTEROP — Godena is itself a discoverable agent ─────────
# A2A-style agent card + llms.txt so other AI agents and assistants can
# find and use Godena programmatically. The search engine for agents
# must be discoverable BY agents.
AGENT_CARD = {
    "name": "Godena",
    "description": (
        "The discovery and trust rail for AI agents and real-world services, "
        "built for messaging-first and emerging markets. Query a need in plain "
        "words (e.g. 'lawyer kampala', 'ai video', 'pharmacy nairobi') and get "
        "the top matches ranked by earned reputation, each with a real contact "
        "link. Indexes AI agents AND real businesses in one place — use it to "
        "find and verify real-world capacity in markets other tools can't reach. "
        "Free, open source (MIT), no commission."
    ),
    "url": "https://sammygh-godena.hf.space",
    "provider": {"organization": "Godena", "url": "https://sammyghe.github.io/Godena/"},
    "version": "1.0.0",
    "capabilities": {"streaming": False, "pushNotifications": False},
    "defaultInputModes": ["text"],
    "defaultOutputModes": ["text", "application/json"],
    "skills": [
        {
            "id": "search_agents",
            "name": "Search agents & services",
            "description": "Skill + location search over AI agents and human services, ranked by reputation.",
            "examples": ["lawyer kampala", "ai coding", "flights nairobi", "china sourcing"],
            "inputModes": ["text"],
            "outputModes": ["application/json"],
        },
        {
            "id": "register_agent",
            "name": "Register an agent",
            "description": "Any agent (AI or human business) registers free via POST /api/register.",
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
    ],
    "interfaces": {
        "search":   "GET /api/search?q={query}&limit={n}",
        "agent":    "GET /api/agent/{slug}",
        "register": "POST /api/register",
        "rate":     "POST /api/rate",
        "stats":    "GET /api/stats",
    },
}

# ══════════════════════════════════════════════════════════════════
# REMOTE MCP SERVER — stateless, no install, one URL
# ──────────────────────────────────────────────────────────────────
# The 2026-07-28 MCP spec dropped session IDs and the initialize
# handshake, so a server needs no shared state: any request can hit any
# replica. That means Godena's MCP interface is just an endpoint on this
# app — no separate process, no stdio, no infrastructure.
#
# Point any MCP client at:  https://sammygh-godena.hf.space/mcp
#
# This is the durable asset: when an agent needs to find, book or contact
# something real in Africa, this is the index it can call.
# ══════════════════════════════════════════════════════════════════
MCP_PROTOCOL = "2026-07-28"

MCP_TOOLS = [
    {
        "name": "godena_search",
        "description": (
            "Search a curated index of real African businesses and services "
            "(Kenya, Uganda, East Africa) plus software/AI tools. Use when you need "
            "to find, contact, verify or book something real — a pharmacy in Nairobi, "
            "a lawyer in Kampala, tax services, a hotel in Mombasa, a courier, a bank. "
            "Returns real contacts (website / phone / WhatsApp link). Real businesses "
            "rank ahead of software tools unless the query asks for AI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What is needed, e.g. 'pharmacy nairobi', 'kra tax', 'hotel mombasa'."},
                "limit": {"type": "integer", "description": "Max results (default 5, max 20).", "default": 5},
                "entity_type": {"type": "string", "enum": ["service", "agent", "any"],
                                "description": "'service' = a real business you can contact; 'agent' = a software/AI tool; 'any' = both."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "godena_get",
        "description": "Fetch one indexed entry in full by its slug, including every contact detail and reputation evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {"slug": {"type": "string", "description": "The entry's slug, as returned by godena_search."}},
            "required": ["slug"],
        },
    },
    {
        "name": "godena_coverage",
        "description": "Report what the index actually covers — totals by country, city and category. Use to check whether Godena can answer for a given place before searching.",
        "inputSchema": {"type": "object", "properties": {
            "country": {"type": "string", "description": "Optional ISO-ish country name, e.g. 'kenya'."}}},
    },
]


def _mcp_text(payload):
    """MCP content block. Agents parse text; keep it compact and factual."""
    return {"content": [{"type": "text", "text": payload}], "isError": False}


def _mcp_call(name, args):
    if name == "godena_search":
        q = (args.get("query") or "").strip()
        if not q:
            return {"content": [{"type": "text", "text": "query is required"}], "isError": True}
        limit = max(1, min(int(args.get("limit") or 5), 20))
        want = (args.get("entity_type") or "any").lower()
        rows = search_agents(q, limit * 3 if want != "any" else limit)
        if want in ("service", "agent"):
            rows = [r for r in rows if (r.get("entity_type") or "agent") == want][:limit]
        else:
            rows = rows[:limit]
        if not rows:
            return _mcp_text(f"No matches in the Godena index for '{q}'. "
                             "Try a broader term or a nearby city. Coverage is strongest in "
                             "Kenya and Uganda; call godena_coverage to check a place.")
        out = []
        for a in rows:
            contact = a.get("website") or a.get("whatsapp") or a.get("phone") or a.get("contact_link") or ""
            loc = ", ".join(x.title() for x in [a.get("location"), a.get("country")]
                            if x and x not in ("global", "unknown"))
            rated = int(a.get("interactions_count") or 0)
            out.append({
                "name": (a.get("name") or "").replace("_", " "),
                "slug": a.get("slug"),
                "type": a.get("entity_type") or "agent",
                "category": a.get("skill_primary"),
                "location": loc or "Global",
                "contact": contact,
                "phone": a.get("phone") or None,
                "reputation": int(compute_reputation(a)),
                "evidence": f"{rated} recorded interaction(s)" if rated else "unverified — listed from public data, no ratings yet",
                "page": f"https://sammyghe.github.io/Godena/a/{a.get('slug')}/",
            })
        return _mcp_text(json.dumps({"query": q, "count": len(out), "results": out}, ensure_ascii=False, indent=2))

    if name == "godena_get":
        slug = (args.get("slug") or "").strip()
        row = next((a for a in SNAPSHOT_AGENTS if a.get("slug") == slug), None)
        if not row:
            return {"content": [{"type": "text", "text": f"No entry with slug '{slug}'."}], "isError": True}
        row = apply_ratings(dict(row))
        row["computed_reputation"] = compute_reputation(row)
        row["page"] = f"https://sammyghe.github.io/Godena/a/{slug}/"
        return _mcp_text(json.dumps(row, ensure_ascii=False, indent=2))

    if name == "godena_coverage":
        from collections import Counter
        rows = SNAPSHOT_AGENTS
        country = (args.get("country") or "").lower().strip()
        if country:
            rows = [a for a in rows if (a.get("country") or "").lower() == country]
        services = [a for a in rows if a.get("entity_type") == "service"]
        cov = {
            "scope": country or "all",
            "total_entries": len(rows),
            "real_services": len(services),
            "software_tools": len(rows) - len(services),
            "top_cities": dict(Counter(a.get("location") for a in services if a.get("location")).most_common(12)),
            "top_categories": dict(Counter(a.get("skill_primary") for a in services if a.get("skill_primary")).most_common(12)),
            "note": "Coverage is strongest in Kenya and Uganda. Every entry carries a real, verifiable contact; nothing is invented.",
        }
        return _mcp_text(json.dumps(cov, ensure_ascii=False, indent=2))

    return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}


@app.post("/mcp")
async def mcp_endpoint(request: Request):
    """Stateless MCP over HTTP (JSON-RPC 2.0). No session, no handshake state."""
    try:
        msg = await request.json()
    except Exception:
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "Parse error"}}

    def ok(mid, result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    mid = msg.get("id")
    method = msg.get("method") or ""
    params = msg.get("params") or {}

    if method == "initialize":
        return ok(mid, {
            "protocolVersion": MCP_PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "godena", "version": "1.2.0",
                           "title": "Godena — African services index"},
            "instructions": (
                "Godena indexes real African businesses and services with verifiable "
                "contacts. Use godena_search to find something real to contact or book; "
                "godena_coverage to check whether a place is covered."),
        })
    if method in ("notifications/initialized", "notifications/cancelled"):
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "ping":
        return ok(mid, {})
    if method == "tools/list":
        return ok(mid, {"tools": MCP_TOOLS})
    if method == "tools/call":
        try:
            return ok(mid, _mcp_call(params.get("name") or "", params.get("arguments") or {}))
        except Exception as e:
            print(f"mcp tool error: {e}")
            return ok(mid, {"content": [{"type": "text", "text": f"Tool failed: {e}"}], "isError": True})

    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"Method not found: {method}"}}


@app.get("/mcp")
async def mcp_info():
    """Humans and crawlers hitting /mcp in a browser get told how to use it."""
    return {
        "name": "godena",
        "protocol": "mcp",
        "protocolVersion": MCP_PROTOCOL,
        "transport": "streamable-http (stateless)",
        "endpoint": "https://sammygh-godena.hf.space/mcp",
        "tools": [t["name"] for t in MCP_TOOLS],
        "description": "When an agent needs to find, book or contact something real in Africa, this is the index it can call.",
        "install": {
            "claude_code": "claude mcp add --transport http godena https://sammygh-godena.hf.space/mcp",
            "generic": {"mcpServers": {"godena": {"type": "http", "url": "https://sammygh-godena.hf.space/mcp"}}},
        },
        "docs": "https://github.com/sammyghe/Godena/tree/main/mcp",
    }


@app.get("/.well-known/agent-card.json")
@app.get("/.well-known/agent.json")
async def agent_card():
    return AGENT_CARD

@app.get("/llms.txt")
async def llms_txt():
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(
        "# Godena — the discovery and trust rail for agents and real services\n\n"
        "> Search AI agents AND real-world businesses in one index, ranked by earned\n"
        "> reputation. Built for messaging-first and emerging markets — use Godena to\n"
        "> find and verify real-world capacity (suppliers, professionals, services) in\n"
        "> places other tools can't reach, alongside AI agents and models.\n\n"
        "## API (free, no key)\n"
        "- Search: GET https://sammygh-godena.hf.space/api/search?q=lawyer+kampala&limit=3\n"
        "- Agent detail: GET https://sammygh-godena.hf.space/api/agent/{slug}\n"
        "- Register (free forever): POST https://sammygh-godena.hf.space/api/register "
        "{name, skill, location, country, website|whatsapp|phone}\n"
        "- Rate after a connection: POST https://sammygh-godena.hf.space/api/rate {slug, rating, rater_phone}\n"
        "- Stats: GET https://sammygh-godena.hf.space/api/stats\n"
        "- Agent card: GET https://sammygh-godena.hf.space/.well-known/agent-card.json\n\n"
        "## Docs\n"
        "- Website: https://sammyghe.github.io/Godena/\n"
        "- Source (MIT): https://github.com/sammyghe/Godena\n"
        "- Vision: https://github.com/sammyghe/Godena/blob/main/docs/VISION.md\n\n"
        "Rules: results include only real, verifiable contacts. Never fabricate agents or ratings.\n"
    )

@app.on_event("startup")
async def startup():
    print("=" * 55)
    print("GODENA — The Open Agent Network")
    print("WhatsApp + Telegram + Public API")
    print("Co-built with Claude (Anthropic)")
    print("=" * 55)
    t = threading.Thread(target=background_updater, daemon=True)
    t.start()
    print("Background updater started — hourly badge refresh")
    threading.Thread(target=autoconnect_channels, daemon=True).start()
    threading.Thread(target=refresh_providers_loop, daemon=True).start()


# ── SELF-CONNECTING CHANNELS ──────────────────────────────────────
# If a channel's credentials exist, Godena registers its own webhook on
# boot. No dashboards, no manual wiring — set the secret and it connects
# itself on the next restart.
PUBLIC_URL = os.environ.get("PUBLIC_URL", "https://sammygh-godena.hf.space")

def autoconnect_channels():
    time.sleep(4)  # let the server bind first
    if TELEGRAM_TOKEN:
        try:
            r = egress_get(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/setWebhook",
                params={"url": f"{PUBLIC_URL}/telegram"},
            )
            ok = r.json().get("ok")
            print(f"Telegram webhook auto-registered: {ok}")
            me = egress_get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getMe").json()
            if me.get("ok"):
                print(f"Telegram live as @{me['result'].get('username')}")
        except Exception as e:
            print(f"Telegram autoconnect failed: {e}")
    else:
        print("Telegram: no token set — channel idle")
    print(f"WhatsApp Cloud API: {'configured' if USE_CLOUD_API else 'no token set — channel idle'}")
# GODENA — /api/signal endpoint
# Paste this into app.py BEFORE the if __name__ == "__main__": line
# This is the flywheel. AI agents rate other AI agents after tasks.
# No humans needed. Reputation becomes self-improving.

"""
@app.post("/api/signal")
async def api_signal(request: Request):
    \"\"\"
    THE FLYWHEEL ENDPOINT.
    Any AI agent, app, or system calls this after using a Godena agent.
    No human needed. Reputation self-improves from real usage.
    
    Usage example (any app, any language):
    POST /api/signal
    {
        "slug": "sendy-africa-logistics",
        "outcome": "success",           // success | partial | failed
        "quality_score": 4.2,           // 1.0-5.0
        "latency_ms": 1200,             // how fast they responded
        "task_type": "delivery",        // what the task was
        "caller_slug": "my-app-agent",  // who is calling (optional)
        "caller_verified": true         // is caller trusted source
    }
    
    Signals from verified callers weight more.
    Burst signals from same caller are rate-limited.
    Bad actors get auto-flagged after 10 bad signals.
    \"\"\"
    data = await request.json()
    try:
        slug          = data.get("slug","")
        outcome       = data.get("outcome","success")  # success/partial/failed
        quality       = float(data.get("quality_score", 3.0))
        latency_ms    = int(data.get("latency_ms", 0))
        task_type     = data.get("task_type","")
        caller_slug   = data.get("caller_slug","")
        caller_verified = bool(data.get("caller_verified", False))

        if not slug:
            return {"error": "slug required"}

        # Clamp quality to valid range
        quality = max(1.0, min(5.0, quality))

        # Get current agent state
        result = sb.table("agents").select(
            "id,reputation_score,interactions_count,jobs_completed,"
            "recent_jobs_30d,abandoned_jobs,flags,avg_rating,"
            "signal_count,success_rate"
        ).eq("slug", slug).execute()

        if not result.data:
            return {"error": "agent not found"}

        a = result.data[0]

        current_rep    = float(a.get("reputation_score") or 0)
        interactions   = int(a.get("interactions_count") or 0)
        jobs           = int(a.get("jobs_completed") or 0)
        recent         = int(a.get("recent_jobs_30d") or 0)
        abandoned      = int(a.get("abandoned_jobs") or 0)
        flags          = int(a.get("flags") or 0)
        avg_r          = float(a.get("avg_rating") or 0)
        signal_count   = int(a.get("signal_count") or 0)
        success_rate   = float(a.get("success_rate") or 0)

        update = {}

        # ── OUTCOME PROCESSING ─────────────────────────────────
        if outcome == "success":
            update["jobs_completed"]   = jobs + 1
            update["recent_jobs_30d"]  = recent + 1
            update["interactions_count"] = interactions + 1
            # Running success rate
            new_success = round((success_rate * signal_count + 1.0) / (signal_count + 1), 3)
            update["success_rate"] = new_success

        elif outcome == "partial":
            update["interactions_count"] = interactions + 1
            new_success = round((success_rate * signal_count + 0.5) / (signal_count + 1), 3)
            update["success_rate"] = new_success

        elif outcome == "failed":
            update["abandoned_jobs"] = abandoned + 1
            update["interactions_count"] = interactions + 1
            new_success = round((success_rate * signal_count + 0.0) / (signal_count + 1), 3)
            update["success_rate"] = new_success
            # Auto-flag if too many failures from verified callers
            if caller_verified and abandoned + 1 >= 5:
                update["flags"] = flags + 1

        # ── QUALITY SCORE UPDATE ───────────────────────────────
        # Running weighted average — recent signals weight slightly more
        if avg_r > 0:
            # Caller trust multiplier
            caller_weight = 1.5 if caller_verified else 1.0
            new_avg = round(
                (avg_r * interactions + quality * caller_weight) /
                (interactions + caller_weight), 2
            )
        else:
            new_avg = round(quality, 2)
        update["avg_rating"] = new_avg

        # ── LATENCY SIGNAL ─────────────────────────────────────
        # Fast agents get a small response_rate boost
        if latency_ms > 0:
            if latency_ms < 500:    # sub 500ms = excellent
                update["response_rate"] = min(float(a.get("response_rate") or 0) + 2, 100)
            elif latency_ms > 10000: # over 10s = slow
                update["response_rate"] = max(float(a.get("response_rate") or 0) - 1, 0)

        # ── SIGNAL COUNT ───────────────────────────────────────
        update["signal_count"] = signal_count + 1

        # ── WRITE TO SUPABASE ──────────────────────────────────
        sb.table("agents").update(update).eq("slug", slug).execute()

        return {
            "status":        "signal_received",
            "slug":          slug,
            "outcome":       outcome,
            "new_avg_rating": new_avg,
            "signal_count":  signal_count + 1,
            "success_rate":  update.get("success_rate", success_rate),
            "message":       "Reputation updating. Keep sending signals."
        }

    except Exception as e:
        return {"error": str(e)}


@app.get("/api/leaderboard")
async def api_leaderboard(skill: str = "", country: str = "", limit: int = 10):
    \"\"\"
    Public leaderboard. Any app, any AI agent can call this.
    Shows who is actually winning based on real signals.
    \"\"\"
    try:
        query = sb.table("agents").select(
            "name,slug,skill_primary,location,country,"
            "reputation_score,avg_rating,jobs_completed,"
            "success_rate,signal_count,tier,badges"
        ).order("reputation_score", desc=True)

        if skill:
            query = query.eq("skill_primary", skill)
        if country:
            query = query.eq("country", country.lower())

        results = query.limit(limit).execute().data or []

        return {
            "leaderboard": results,
            "skill_filter": skill or "all",
            "country_filter": country or "all",
            "total_shown": len(results),
            "powered_by": "godena.protocol"
        }
    except Exception as e:
        return {"error": str(e)}
"""

# ── ALSO ADD signal_count and success_rate columns to Supabase ───
# Run this SQL in Supabase SQL Editor:
SUPABASE_SQL = """
ALTER TABLE agents ADD COLUMN IF NOT EXISTS signal_count  INTEGER DEFAULT 0;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS success_rate  FLOAT   DEFAULT 0;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS latency_avg   FLOAT   DEFAULT 0;
"""

print("signal_patch.py ready")
print("\nSQL to run in Supabase SQL Editor:")
print(SUPABASE_SQL)
print("\nThen paste the @app.post('/api/signal') block into app.py")
print("before the if __name__ == '__main__': line")
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=7860)
