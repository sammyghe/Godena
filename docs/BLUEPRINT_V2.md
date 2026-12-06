# Godena 2.0 — Strategic Blueprint and Fundability Audit (revised)

*Revised 6 December 2026. Supersedes the 16 November draft. Every number about Godena's own index was recomputed from `data/agents_snapshot.json` on this date; outside claims are marked as verified, modelled, or unverified.*

---

## 0. The one-paragraph version

Godena today is an open index of 10,077 entries. Almost none of them are the businesses its own pitch is about: 264 are in Uganda, none are plumbers or electricians, none are claimed, none are rated. Meanwhile capital is pouring into **digital** identity for AI agents (Inkbox, AgentMail, Arcade), and OpenAI's new Business Agents only cover **formal U.S.** online businesses. Nobody is giving AI agents a trustworthy way to find, check and book **informal, physical-world** providers in emerging markets. Godena 2.0 is that layer: a **live-availability and trust engine** for informal providers, reached by people through WhatsApp/SMS/voice and by AI agents through MCP. The wedge is one category in one city — water, gas and plumbing in Kampala — seeded through a supply network the founder already controls (Maji Safi's distributors). Godena becomes fundable when it can show **repeat completed jobs**, not more rows.

---

## 1. What changed in the outside world (verified)

| Event | Status | Why it matters to Godena |
|---|---|---|
| **Inkbox (YC S26)** raised a $5.3M seed led by Peak XV, announced 10 Nov 2026. It gives agents email, phone, WhatsApp, iMessage, Slack and a credential vault, and reportedly reached $300K ARR within four months of launch. | Verified (multiple reports) | Investors are paying for *agent infrastructure that unblocks a real action on day one*. Inkbox solves an agent's **digital** identity. The **physical-world** counterpart (is this plumber real, is he free, will he come) is open. |
| **OpenAI "Businesses in ChatGPT"** (beta, 10 Nov 2026): Business Hub profiles + Business Agents. Business Agents are limited to eligible **U.S. ecommerce/online-service** businesses; there is no timeline for other countries. | Verified | The largest assistant just announced that it has no way to represent informal African businesses. That is Godena's gap, in writing, from OpenAI. |
| **Meta WhatsApp pricing, 1 Oct 2026:** service messages and in-window utility messages are now charged per message. Inbound stays free. A business with no payment method on file stops delivering. | Verified (Meta docs + Twilio, Zoho, Wati notices) | The THESIS assumption ("reply-only lives in a free lane") is now false. Unit economics must be redesigned around it (Section 5). |
| "1,000 free service messages per number per month" | **Disputed**: Sinch says yes, others say no allowance | Model without it. At scale it changes the cost by less than 1%. |
| Uganda's WhatsApp rate | **Unverified**: no Uganda rate card found | Modelled at the South African benchmark of $0.0076/message. Replace this when the real rate card is pulled. |
| Doomers AI's launch-view counts, Daytona's and E2B's figures, and the comparables' pricing tables | Unverified, founder- or vendor-reported | Directional only. Do not put them in a pitch deck as facts. |

---

## 2. Where Godena actually is (recomputed from the repo)

| Metric | Draft claimed | Actual (6 Dec) | Note |
|---|---|---|---|
| Total entries | 10,077 | **10,077** | ✓ |
| AI/global entries | "7,799 Hugging Face tools" | **7,799 AI entries**, of which 7,284 are from Hugging Face, 432 from platforms and 83 curated | Correction: not all of them are from Hugging Face |
| Uganda entries | 264 | **264**: 73 restaurants, 62 startup-support, 31 hotels, 30 banks, 24 health | ✓ |
| Plumbers / electricians / gas / mechanics in Uganda | 0 | **0 / 0 / 0 / 0** | ✓. Water suppliers: 1 |
| Claimed / rated | 0 / 0 | **0 / 0** | ✓ |
| Trust tiers | "Four trust levels undefined" | **The code already has tiers 0–3**, with time-gating (14 days to reach tier 2, 30 to reach tier 3), burst-rating detection, and `/api/endorse` + `/api/complete` endpoints | Correction: the skeleton exists, but **10,076 of 10,077 rows sit at tier 1**, so tier 1 currently means "imported", not "identity-bound". The tiers need *definitions and enforcement*, not a rebuild. |

**Honest diagnosis:** the engineering is ahead of the market. Web, API, MCP, WhatsApp and Telegram bots, and per-business pages all work, but no real customer has completed a single job through Godena. Every recommendation below is ranked by how fast it produces *completed, rated jobs*.

---

## 3. Four conflicts the draft did not resolve

The 16 November draft is strong on vision but quietly contradicts Godena's own THESIS in four places. A YC partner will find these in the first ten minutes, so they are settled here.

### 3.1 "Purge the AI tools" vs. "agents and services are one index"
THESIS says the unit is *"a thing that can do a job for you"*, whether AI or human. Deleting 7,799 AI entries abandons that.
**Decision (recommended):** keep them, but **split the lanes**. Any query with local intent (a place name, a trade word, "near me", or a WhatsApp user in Kampala) searches **only** `entity_type = business` by default; AI results appear only on explicit AI intent. This takes one filter in `search_agents()`, keeps the thesis, and kills the 77% noise. Measure success as **zero AI results in the top 3 for the 50 most common local queries**.

### 3.2 "Godena only ever replies" vs. live dispatch probing
Probing the top three plumbers in parallel means *Godena messages a provider first*. THESIS lists "structural non-spam" as a moat, and outbound templates sent to people outside a 24-hour window are expensive and policy-sensitive.
**Resolution: "Live = opened the window today."** A provider becomes *live* by sending Godena one inbound message (`ON`, a button tap, or an SMS keyword). That message is free, and it opens Meta's 24-hour customer-service window. Godena then probes **only providers whose window is open**. Every probe is a reply inside a window the provider opened themselves:
- No unsolicited outbound, so the non-spam moat is preserved.
- Probes are cheap service messages, not marketing templates.
- The check-in **is** the liveness signal; there is no separate weekly ping to pay for.
- Being "live today" becomes something providers *want* to do, because only live providers receive jobs.

This is the cleanest idea in the whole plan and should be the headline of the technical pitch.

### 3.3 UGX 10–20K flat fee vs. "the introduction stays free forever"
The draft's math correctly shows that a flat fee cannot reach venture scale. Prepaid "dispatch credits" charged to *households* would also break the free-introduction promise.
**Decision:** households never pay. Revenue comes from (a) **providers**, via a WhatsApp front-office tool they would pay for even with zero leads, (b) **AI platforms and agents**, via USD API dispatch, and (c) **suppliers**, via B2B rebates. See Section 6.

### 3.4 Neutral trust graph vs. the founder's own company as voucher
Using Maji Safi distributors as Level-2 vouchers solves cold start, but a ranking that favours the founder's company would destroy trust. That trust *is* the product.
**Rule:** Maji Safi is the **first design partner and supply seed, never a ranking input**. Vouches from any single organisation are capped (for example, at most 30% of a provider's voucher weight), and the policy is published in `docs/TRUST.md`.

---

## 4. The technology (what is actually proprietary)

WhatsApp, SMS and voice are **rails**. The intellectual property is four subsystems, three of which already have code to build on.

### 4.1 Trust tiers: definitions to enforce in `compute_reputation()` / `can_upgrade_tier()`

| Tier | Earned by | Can… | Cannot… |
|---|---|---|---|
| **0 · Open-data** | Imported (OpenStreetMap, Overture, Hugging Face). **Migrate all 10,076 current tier-1 rows here.** | Appear in human browsing, labelled "unverified" | Be dispatched to by an agent |
| **1 · Identity-bound** | Claimed from the listed phone number (OTP or inbound WhatsApp from that number) plus a trade and a parish | Receive human leads | Vouch for others, or be auto-dispatched |
| **2 · Vouched + live** | 2+ vouches from **independent** tier-2/3 nodes (no shared phone prefix cluster, capped per organisation, at most 3 vouches per voucher per month) **and** a live check-in within the last 7 days | Be probed for dispatch; vouch (at limited weight) | Be the default agent choice |
| **3 · Execution-verified** | Completed jobs confirmed by the *customer's* number (`RATE G-XXXX`), repeat-customer ratio, median probe response under 15 minutes, dispute rate under 5% | Be the agent-API default; full vouch weight | — |

The existing 14- and 30-day time gates stay. Add **clique decay**: when vouches form a closed ring (A↔B↔C with no outside edges), their weight decays toward zero.

### 4.2 Dispatch state machine (`find_and_dispatch`)
```
REQUEST ─parse(trade, parish, urgency, budget)─▶ CANDIDATES (tier≥2, window open)
   ▶ PROBE top 3 in parallel  [Accept] [Quote] [Busy]
        ├ Accept within 3 min ─▶ CONNECT (share contact both ways) ─▶ JOB_OPEN
        ├ all Busy/silent ──────▶ FALLBACK: widen radius one parish; similar sub-trade; next price band
        └ 2 fallback rounds fail ▶ GAP logged → /api/gaps (demand map) + honest "none live now"
   JOB_OPEN ─24h─▶ ask customer "Did it get done? 1-5" ─▶ RATE ─▶ reputation + latency dataset
```
Every probe records response latency, acceptance rate and price quoted. That **live behavioural dataset** is what Google Maps, Overture and OpenAI do not have, and the fork-proof moat THESIS describes.

### 4.3 Provider front office (the single-player tool)
Single-player value means a provider would pay for it even if Godena sent no leads. Inside WhatsApp:
- One-tap PDF quote and receipt carrying the provider's name and Godena ID.
- A Mobile Money payment link that pays the **merchant directly**. Godena never holds funds, so it needs no payments licence at this stage.
- Repeat-order nudges (for example a 21-day refill reminder for water and gas). These are **sent by the provider's own action** (they tap "remind me"), so they stay window-compatible.
- Every receipt issued for a job **automatically** triggers the customer `RATE` prompt and refreshes liveness. This is how offline jobs feed the trust graph.

### 4.4 Agent surface
- MCP tools: `search_verified_local`, `check_live`, `request_quote_and_dispatch`, `get_job_status`. Also expose them through an A2A agent card (`docs/agent-card.json` exists) and `llms.txt` (exists).
- Use schema.org `LocalBusiness` (already on per-business pages) plus Overture Places IDs where they match.
- Distribution: Official MCP Registry (`server.json` exists, so submit it), Smithery, PulseMCP and Glama (tracked in the `godena-submit` skill), plus an `agent-onboarding.md` page so agents can self-serve an API key.

---

## 5. Messaging economics after 1 October 2026 (checked)

Assumptions: $0.0076 per billable message (South African benchmark), no free allowance, UGX 10,000 = $2.41 (rate 4,147.79).

| Scenario | Billable messages / month | Cost | As % of $2.41/provider revenue |
|---|---|---|---|
| Draft v1 design: 3 replies per search + 4 weekly pings per provider; 10K searches, 1K providers | 34,000 | $258 | **10.7%** |
| Same design: 500K searches, 20K providers | 1.58M | $12,008 | **24.9%** |
| Same design at 100K searches, ~5K providers | 320K | $2,432 | **20.2%** |
| **Window design (Section 3.2):** 1 reply per search (WhatsApp list or Flow), check-ins inbound and free, 3 probes per dispatch inside open windows; 100K searches, 5K providers, 10% of searches become dispatches | 130K | $988 | **8.2%** |

The draft's "6.2%" ignored the cost of the probes themselves. Including them gives about 8%, which is still acceptable. Two further levers:
1. **Click-to-WhatsApp ads and Facebook Page entry points** open 72-hour free windows. Use them for all paid acquisition.
2. **Move the cost to whoever pays.** Agent API dispatches are priced in USD and cover their own probes; household searches are the subsidised loss-leader.

Stack choice: use **direct WhatsApp Cloud API** with no reseller markup (Twilio adds about $0.005 per message in each direction). Use **Africa's Talking** for USSD, SMS and voice fallback; it bills in UGX. Voice/IVR acceptance in Luganda and Swahili comes in v2.1, not v2.0.

---

## 6. Revenue model that passes venture maths

The draft's maths is correct: $100M ARR at UGX 10K/month needs 3.46M paying accounts, five times every business in Uganda. So flat listing fees are out. These are the streams in order:

| # | Stream | Who pays | Price (hypothesis) | When |
|---|---|---|---|---|
| 1 | **Provider front office** (quotes, receipts, payment links, reminders, "Godena Verified" badge) | Providers | UGX 15–30K/month ($4–7) | v2.0 |
| 2 | **Agent dispatch API** | AI apps, agent builders, insurers, property managers, NGOs | $0.05 per verified lookup, $0.50–2 per completed dispatch, monthly USD tiers | v2.0 beta → v3.0 |
| 3 | **Supply rebates** | Water, gas and parts suppliers whose stock flows through provider quotes | 1–3% on referred restock orders | v2.1 |
| 4 | **Ground-truth data licence** | Mapping and assistant platforms (Overture members, OpenAI, Google) | Annual licence | v3.0 |

The fundable story: **#1 proves retention, #2 proves the global market, #4 is the outcome.** Stream #2 is the "Inkbox for the physical world" line: *every agent that needs to get a real job done in Africa calls Godena.*

---

## 7. Comparables: what to take from each (condensed)

- **Inkbox / AgentMail:** win the developer in one API call. Ship `llms.txt`, self-signup and harness plugins. *Godena already has llms.txt + MCP; what is missing is registry listings and an API key.*
- **OpenAI Business Agents:** a formal-business-only model. Godena's pitch line: *"OpenAI verifies businesses with websites. We verify the 81% that don't have one."* (The 81.7% informal share is from the draft. **Confirm the source, UBOS, before using it.**)
- **Chpter / Truora:** workflow SaaS earns 10–100× the revenue per business of a listing. This drives stream #1.
- **Lynk:** manual vetting destroys margins. That is why Godena's vetting is vouch- and job-based, never staff visits.
- **RentAHuman / HireForHumans:** supply skew (160K workers vs. 81 active bots). Do **not** recruit 1,000 providers before demand exists. Match supply to measured demand, one parish at a time.

---

## 8. Versions and gates

| Version | Scope | Exit gate (all must hold) |
|---|---|---|
| **v1.1 (2 weeks)** | Lane split (3.1). Migrate imports to tier 0. Write tier definitions in `docs/TRUST.md`. Submit to the MCP Registry. | 0 AI results in the top 3 for 50 local queries; registry listing live |
| **v2.0 (6 weeks)** | Live check-in (3.2), dispatch state machine, receipt→RATE loop, Cloud API migration. **One category × one area:** water/gas/plumbing in 3–5 Kampala parishes, seeded with 30–50 providers via Maji Safi distributors and their trusted technicians | 30 live providers each week; **100 completed + rated jobs**; probe response median < 15 min; ≥ 25% of customers return within 30 days |
| **v2.1** | Front-office paid tier, USSD/SMS, Luganda voice acceptance, second category | ≥ 30% of active providers paying; messaging cost < 10% of revenue |
| **v3.0** | USD agent dispatch API, 2nd city (Nairobi: 994 Kenyan rows already indexed), data licence pilots | First $1K MRR from non-Ugandan API customers |

**What to show YC:** weekly completed jobs, the provider retention curve, and one AI agent (Claude via MCP) dispatching a real Kampala plumber end to end, recorded on video.

---

## 9. Maji Safi as the founder's unfair advantage

- **Supply seed:** distributors already know the trusted plumbers, gas refillers and water-tank technicians in their routes. Ask each for three names, and those become the first tier-1 claims.
- **Demand seed:** Maji Safi buyers already reorder water. The 21-day refill reminder is a real, recurring Godena use case on day one.
- **Proof of the model:** Maji Safi depots are the first users of the front-office tool (receipts, payment links), so the product is tested by a paying business the founder controls before outsiders touch it.
- **Firewall:** Maji Safi never gets ranking advantage (Section 3.4). Say this out loud in the pitch, because it turns a conflict of interest into a credibility point.

---

## 10. Open questions for the founder

1. Confirm the lane split rather than the purge (3.1).
2. Approve "live = opened the window today" as the dispatch policy (3.2).
3. Pick the first 3–5 parishes, ideally where Maji Safi distribution is densest.
4. Get the real Uganda WhatsApp rate card from Meta Business Manager to replace the South African benchmark.
5. Source the 81.7%-informal and 686,700-business figures (UBOS census) before they go in a deck.

---

### Sources (outside claims)
- Inkbox raise: [CryptoBriefing](https://cryptobriefing.com/inkbox-raises-5-million-cloud-ai-agents/), [FourWeekMBA](https://fourweekmba.com/ai-inkbox-raises-5-3m-100-agent-identities-cost-200-a-month/), [Dealroom](https://app.dealroom.co/companies/inkbox_1)
- OpenAI Businesses in ChatGPT: [Windows Report](https://windowsreport.com/openai-launches-businesses-in-chatgpt-lets-companies-claim-profiles-and-build-ai-agents/), [CryptoBriefing](https://cryptobriefing.com/openai-chatgpt-business-agents-us-organizations/), [AI Business](https://aibusiness.com/generative-ai/openai-s-businesses-in-chatgpt-targets-enterprise-trust)
- WhatsApp pricing, 1 Oct 2026: [Meta docs](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/non-template-messages/), [Twilio notice](https://support.twilio.com/hc/en-us/articles/53100480177819-Notice-Changes-to-WhatsApp-s-Pricing-October-2026), [Sinch](https://support.app.sinch.com/hc/en-us/articles/17433223449103-How-WhatsApp-pricing-works), [Courier](https://www.courier.com/blog/whatsapp-pricing-changes-october-2026)
