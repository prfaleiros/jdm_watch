# JDM Watch Business — Project Context

Personal side-hustle app for Paulo: buys Japanese Domestic Market (JDM) watches on Buyee
(Japanese auction aggregator), ships them to the US, refurbishes/inspects on the bench, then
sells on eBay and Reddit (r/Watchexchange). Focus: solar-powered, radio-controlled (atomic
sync), titanium-case pieces hard to find in the US market.

This replaced a spreadsheet. Goals: cost visibility, automated pricing tiers, a max-bid
calculator (no more Saturday-morning auction guessing), lifecycle tracking, S3 as the source
of truth for photos, and generated eBay listing copy from structured data.

This is a side hustle, not a startup — favor low-friction fixes over new services/patterns.
Don't push the LLC/sales-tax-permit angle; Paulo knows and is deliberately deferring it.

## Architecture

- **Backend:** AWS CDK v2 (Python) — `cdk/stacks/watch_stack.py`. Lambda (Python 3.12) +
  DynamoDB single-table design + API Gateway REST with API-key auth.
- **Frontend:** Streamlit multi-page app in `streamlit_app/`, deployed on Streamlit Community
  Cloud (public repo, viewer auth restricted to Paulo's email via Google/GitHub login
  allowlist). No longer run locally — mobile access via the Cloud URL is the primary way
  Paulo uses this app now. Auto-redeploys on push to `main`.
- **Pricing engine:** `lambdas/shared/python/pricing.py` + config loaded from
  `lambdas/shared/python/config.py`, which reads `config/config.json` from an S3 config
  bucket (cached in Lambda memory — see Known Gotchas). `config/fees.csv` is legacy/dead —
  nothing reads it since 2026-05-13; don't resurrect it.
- **Photos:** S3, presigned PUT for upload / GET for display (24h TTL). Any Lambda
  generating presigned GET URLs needs `photos_bucket.grant_read(...)` in CDK. Both
  `watches/list` and `watches/get` presign `thumbnail_url` from `thumbnail_key` — if a third
  read path for a watch record gets added, remember it too (`watches/get` had no
  `thumbnail_url` at all until 2026-08-19). `2_Watch.py` and `7_Offer_Analyzer.py`'s headers
  render it inline via `st.image(watch["thumbnail_url"])` when present.
- **Photo order (2026-12):** `photo_order` on the watch record lists S3 keys in display order;
  photo 1 is the **lead**, and the lead is always the `thumbnail_key` (`api.set_photo_order`
  writes both). Keys missing from `photo_order` (new uploads, older records) follow by filename,
  and before any order is saved the existing thumbnail leads — see
  `lambdas/shared/python/photos.py`. The listing report returns photos in this order, so eBay
  Drafts' first photo is the lead. `DELETE /watches/{id}/photos?key=...` deletes from S3 for
  good (Photos tab asks to confirm) and promotes the next photo if the lead was deleted.
  Re-uploading into a filled slot replaces that file in place. Upload URLs must be requested
  with the file's real `content_type`, or S3 rejects the signed PUT.

## Pricing model (as of 2026-12)

Profit target per tier = `max(cost_basis × roi_pct, min_profit_usd)`.

- ROI targets: Fast 20%, Standard 33%, Patient 50% (`target_roi_pct_*` in config.json)
- Minimum profit floor: **$70** after all costs (raised from $50 on 2026-12-28) (`min_profit_usd`) — protects cheap pieces
  from being priced/bid below viable margin, and flags when ad spend eats too far into a
  thin-margin listing. Applied in both `forward_price()` (listing price) and
  `backward_max_bid()` (bid calculator — the more conservative of the ROI or floor constraint
  wins).
- **Sale platforms are config, not code** (as of 2026-10-17): the `platforms` block in
  `config.json` (eBay 15% + $0.40, Chrono24 6.5%, Reddit/PayPal 2.9% + $0.30) drives everything.
  Fee = `fee_rate × (price + buyer sales tax if fee_on_tax) + fee_flat_usd`, deducted from the
  payout. Buyer sales tax defaults to `default_sales_tax_pct` (8) and is overridable per call
  (`sales_tax_pct`); ad rate (default 5%) only applies to `supports_ads` platforms (eBay).
  To add a platform, add a block, upload config.json, force a cold start — it appears in
  Close Sale, the Listing tab, Offer Analyzer and Bid Calculator. Formulas live only in
  `pricing.py`; `streamlit_app/fees.py` imports that module (the repo is checked out whole on
  Streamlit Cloud) and loads config via `GET /config`, falling back to the repo's config.json
  with a warning. `forward_price()` returns `prices: {platform: price}` per tier (plus legacy
  `ebay_price`/`reddit_price`). `direct`/`other` stay selectable on old sale records only.
- **Sales channel priority: eBay.** Build new listing/sales features for eBay only. Chrono24 is
  slow, Facebook Marketplace is full of scammers, and Reddit is hostile without a transaction
  history; they stay selectable but get no new features.
- Shipping to buyers: free USPS domestic (absorbed as $6 flat cost). International buyer
  shipping is quoted from weight/size per sale; there is **no flat international rate** (an
  old "flat $40 UPS" line was removed from listing copy in 2026-12).
- **Import costs come from the Buyee shipment invoice, not config.** Config holds defaults for
  estimates only: Buyee service fee ¥500 (always charged) + inspection plan ¥500 (varies by
  plan/purchase mode); international shipping varies with weight; DHL charges a ¥1,200
  customs clearance fee per package. Import duty is **12.5%** since 2026-11-30 (`customs_rate`;
  it was 15% before, so older records legitimately show the old rate).
- Full fee/config schema lives in `config/config.json` — read it directly rather than
  trusting a stale summary.

## Cost model (as of 2026-08-18)

Three distinct buckets, split out for reconciling against real eBay/Buyee numbers — see
`lambdas/shared/python/costs.py` for the single source of truth (used by every handler that
touches these fields; don't reintroduce a local copy):

- **`total_landed_cost_usd`** — pure acquisition only: auction price + customs duty + customs
  clearance + intl shipping + Buyee fees. Does NOT include any `ADDCOST` amounts.
- **`customs_clearance_usd`** (2026-12) — the carrier's clearance fee (DHL ¥1,200/package).
  Records from before this field keep clearance inside `buyee_fees_usd`; no migration was run,
  so never fill it on an old record without also lowering `buyee_fees_usd`.
- **`auction_charged_usd`** (2026-12) — the actual USD card charge for the auction win. When
  above 0 it replaces `auction_price_usd` in landed cost (`costs.auction_usd()`), so any page
  that shows the auction cost must use the same rule. `fx_rate_effective` (JPY per USD) and
  `fx_rate_source` (`actual`/`estimate`) are labels only; no formula reads them.
- **Sale close extras** (2026-12) — `POST /watches/{id}/close` also takes `ad_rate_pct`
  (computes ad spend from the sale price when `ad_spend_usd` isn't sent; an entered amount,
  including 0, wins) and `extra_cost_usd`/`extra_cost_notes` (gift or surprise cost, stored as
  an `ADDCOST` in category `other`). The profit formula itself didn't change.
- **`buyee_fees_usd`** (as of 2026-08-19) — the *actual* USD card charge for Buyee
  platform+inspection+domestic-shipping fees combined, when known. Prefer this over deriving
  it from the auction's own JPY/USD rate (`costs.buyee_fees_usd()` handles the fallback) —
  Buyee fees are often charged in a separate transaction from the auction win, at a different
  FX rate, and that rate genuinely drifts (this business has seen ~150 to ~155 JPY/USD over
  time). Records without it show an estimated `~$X.XX` in the Watch page's Cost Breakdown;
  records with it show the real `$X.XX`. No migration was run to backfill old records — there
  was no better historical source to pull it from, so old records just keep the estimate.
- **`total_presale_costs_usd`** — sum of `ADDCOST` records categorized `part`/`consumable`/
  `tool` (bench/repair costs). `PRESALE_CATEGORIES` in `costs.py`. `shipping`/`advertising`/
  `other` categories are deliberately NOT auto-classified as pre-sale — timing is ambiguous,
  so they're left out unless corrected via the Watch page's Admin tab.
- **`total_cost_basis_usd`** — `landed + presale`, i.e. true all-in cost before a sale. This
  is what the pricing engine, Financials' "Capital Deployed", and the main inventory grid's
  "Landed ($)" column all actually use now (with a fallback to bare landed for pre-split
  records) — don't reintroduce bare `total_landed_cost_usd` as a display figure without
  checking whether cost_basis is what's actually wanted.
- `total_additional_costs_usd` — unchanged, still sum of *all* `ADDCOST` regardless of
  category. `net_profit_usd`'s formula is unchanged in substance (still subtracts landed +
  all-additional-costs once total); only the breakdown changed, not the bottom line — verified
  against all 24 real sold watches during the migration (totals matched exactly, $981.72).
- **`shipping_label_source`** (`"platform"` / `"external"`) — whether the shipping label came
  from the sales platform or an outside source (e.g. stamps.com). Captured alongside
  `shipping_cost_usd` at sale-close time or via Admin tab patch.
- **Ad campaigns** (`lambdas/campaigns/`) — a shared ad cost covering multiple watches at
  once (eBay Offsite Ads, Reddit promotion), modeled on the existing `Shipment` pattern but
  split **evenly** across linked watches rather than weighted by value. Allocating creates one
  `ADDCOST(category="advertising")` per watch via the existing `additional_cost_item()` — no
  new profit-calc path. UI: `streamlit_app/pages/10_Ad_Campaigns.py`.
- **Migration**: `scripts/migrate_cost_split.py` (dry-run by default, `--apply` to write) was
  run once against all 51 existing watches to backfill landed/presale/cost_basis. Deterministic
  reclassification only — no watch had an ambiguous `shipping`/`other` cost to flag for review.
- **Admin tab** (`2_Watch.py`, 7th tab) — a raw cost-field audit table + a generic "Quick
  Patch" (any `EDITABLE_FIELDS` value via the existing `PATCH /watches/{id}`) + a read-only
  full JSON dump. Built so Paulo stops hand-editing DynamoDB during reconciliation.

## Streamlit pages

`app.py` (inventory/App tab) · `2_Watch.py` (detail: edit, photos incl. photo-first spec
lookup via Claude, costs, danger-zone delete) · `3_New_Watch.py` · `4_Shipment.py` ·
`5_Bid_Calculator.py` (backward max-bid from an expected sale price; see Market Research +
Custom Profit Range below) · `6_Import_Shipment.py` · `7_Offer_Analyzer.py` (real-time eBay
offer evaluation + counter suggestions, "listed" status only) · `8_eBay_Drafts.py` (generates
an eBay bulk-upload draft CSV from selected watches) · `9_Financials.py` (Capital Deployed /
Realized P&L / Style Performance aggregated from existing watch records, plus "Ask Your
Data" — sends the full inventory+sales CSV to `claude-opus-4-5` for free-form analysis
instead of canned reports; excludes `is_personal` watches from all financial calcs) ·
`10_Ad_Campaigns.py`.

**eBay listing helper (2026-12, JDM-16):** `streamlit_app/listing.py` (no Streamlit, tested) builds
the title, HTML and item specifics for the Watch page's Listing tab and for eBay Drafts.
- Every fact comes from a record field or typed text. A section without data is dropped with a
  warning, never filled in. Typed text is HTML-escaped; links and contact details block copying.
- eBay titles are limited to **80** characters (the ticket said 140). Low-priority words drop first.
- **`notes` is the private journal** (invoice numbers, costs) and must never reach a listing or the
  plain-text report. Buyers see `condition_notes`; `listing_specs` holds extra "Label: value" lines.
- The plain-text listing from the API stays for other platforms.

**Collector details (2026-12, JDM-06):** `streamlit_app/record_fields.py` draws the caliber, case
code, box/papers etc. inputs for both Edit and New Watch. The Edit form saves only fields that
differ from the record (`record_fields.changes()`), so opening and saving can't rewrite old costs.

**Close Sale (2026-12, JDM-09)** isn't a Streamlit form, so defaults follow the platform and the
profit updates live. Fee and ad charges are estimates from config rates unless the actual amount is
entered; estimates are noted in the transition. The preview uses `costs.recalc_profit()`.

**One set of numbers (2026-12):** `streamlit_app/metrics.py` (no Streamlit, tested) is the only
place that defines business/personal, active/sold, capital, revenue, profit, days to sell and
days in status. The App tab, Financials and `watch_picker.py` use it; don't recompute these in a
page.
- Both pages load through `inventory.load_watches()`, so they share one query and one cache.
- **Sold = status Sold or Shipped** (not "has a sale price"). Financials lists records whose
  dates or prices don't fit under "Records to check".
- Any count shown must say whether personal pieces are in it (`metrics.count_label()`).
- Money is summed in cents; Style Performance checks that its rows equal the headline totals.
- Days in status comes from the transition history, one `GET /watches/{id}` per active business
  piece (cached until the watch changes). Offers aren't stored, so listings over 30 days are
  flagged on age alone.
- Ticking or unticking "Personal piece" on the Edit tab logs a transition with the same from/to
  status and a note. Those don't restart days in status.

**Invoice import (2026-12):** the money math is in `streamlit_app/invoice_import.py`, tested
without Streamlit.
- Package costs (Buyee service, clearance, intl shipping, duty) are split **by item price**,
  in whole cents, remainder to the most expensive line, so lines always add up to the invoice.
  Skipped lines keep their share (shown as not recorded); it isn't pushed onto the others.
- An actual USD charge (per item, or for the rest of the package) sets the real rate and fills
  `auction_charged_usd`. Without one the record gets `fx_rate_source: estimate`.
- A part added to an existing watch becomes an `ADDCOST` (item + Buyee fees), while its
  clearance/shipping/duty shares are *added to* the watch's own fee fields. Merging *replaces*
  cost fields, but an estimate never replaces a USD price already recorded for the same yen.
- Duplicate warnings (same reference plus serial or price) warn on import and New Watch; they
  never block. There is no purchase date/platform field; import puts those in the notes.

**Bid Calculator additions (2026-08-21):**
- **Custom Profit Range** — a min/max profit slider (toggle: % of sale or flat $) that
  overrides the fixed Fast/Standard/Patient tiers for one calculation, via a new
  `custom_profit_targets: {"min": x, "max": y}` param on `backward_max_bid()` /
  `POST /pricing/max-bid` (both keys optional, additive — doesn't touch the existing tiers).
  Added because the fixed tiers are dominated by the min-profit floor on cheap watches and can
  undersell what's actually acceptable.
- **Market Research** — free-text watch description → Claude (`claude-sonnet-5`, not Opus;
  this is extraction/synthesis, not hard reasoning) searches eBay/Chrono24/Reddit live via the
  `web_search_20260209` + `web_fetch_20260209` server-side tools and returns a comp-backed
  price range with an explicit domestic-vs-overseas import-friction adjustment per comp,
  ending in a parseable `ESTIMATE: $low-$high` line the page turns into a "use as Expected
  Sale Price" handoff (session-state key `bid_calc_expected_sale`, same pattern as other
  key-bound example-button widgets in this file). **Tuning notes from live testing** — don't
  re-derive these from scratch if touching this code:
  - `max_uses: 10` on both tools ran ~3 min, ~680K input tokens (~$1.50-2/query at Sonnet
    5 pricing), and still sometimes hit `max_tokens` before writing any final text at all
    (empty response, no `text` block). `max_uses: 4/4` sometimes burns the whole search budget
    before ever fetching a page, falling back to a knowledge-only estimate — confirmed live on
    a broad description ("Seiko 5 SNX4xx series", spans several distinct sub-models) that
    needed several searches just to disambiguate. Shipped at **8 search / 4 fetch**,
    `max_tokens: 16000`, `output_config: {"effort": "medium"}` — a middle ground, not a
    guarantee; the query is inherently non-deterministic run to run, and vaguer descriptions
    need more search headroom than an exact reference number does. Tell Paulo to give the
    most specific reference he has — it measurably tightens both the search cost and the
    result (a vague family-level description blends sub-models with different value tiers
    into one wide range instead of pinpointing the one he means).
  - **WatchCharts (watchcharts.com)** is named first in the prompt as a market-pricing
    aggregator to check before raw listing search — when it has a page with a real synthesized
    price for the reference, it's a much better anchor than piecing one together from scratch.
    But it doesn't always have one: for less common/older references its pages can expose only
    locked/placeholder fields with no visible price, and the model correctly falls back to
    eBay/Chrono24/Reddit search in that case (confirmed in testing) — don't assume a WatchCharts
    hit is guaranteed, it's a "check first if available," not a hard dependency.
  - **`COMPS: yes|no`** is a second required line (before `ESTIMATE:`) the prompt asks for,
    parsed separately from the estimate — drives a loud `st.warning` instead of the normal
    `st.info` when the model had to fall back to a knowledge-only guess with no real source
    found. Added after a real early failure: an unconstrained knowledge-based guess for a
    mass-market reference came back **3-5x low** ($45-85 vs. real comps around $200-350) with
    no visual distinction from a comp-backed result — don't let that regress by dropping the
    `COMPS` gate or rendering both cases the same way again.
  - When it can't find real comps in budget, the prompt tells it to say so plainly rather than
    fabricate listings — confirmed working in testing (it flagged missing Chrono24/Reddit data
    and an unconfirmed Reddit "sold" post as color, not a price point, instead of inventing
    either). Don't remove that instruction.
  - **`st.markdown()` treats bare `$...$` as inline KaTeX math** — an AI response full of
    dollar amounts gets silently mangled (a `$` opens a math span, the next `$` closes it,
    everything between renders as garbled LaTeX). Escape every `$` as `\$` before rendering
    any AI-generated text that might contain dollar amounts — this bit both the main
    `st.markdown(result_text)` call and the `st.info(...)`/`st.warning(...)` summary line here.

**Convention (2026-10-17): no watch dropdowns.** Picking a watch goes through the shared
`streamlit_app/watch_picker.py` — a filterable, clickable table (single-row = click to open,
`multi=True` = tick rows). Used by the App tab, Watch page (no selection → list; "← All
watches" returns), Offer Analyzer (listed only), Shipment, eBay Drafts, Ad Campaigns, and the
batch status update. Selection state: `selected_watch_id` (Watch page, set by App/New Watch)
and `offer_watch_id`; call `reset_picker(key)` after acting on a pick or the old row is
re-selected. Not converted: the per-invoice-line merge/assign selectors in
`6_Import_Shipment.py` (many inline pickers per page). Also: `st.markdown`/`st.caption` with
two or more `$` needs `\$` escapes (bit the Listing tab's cost line again).

**Listed date:** `listed_date` on the watch record is stamped by the transition handler on the
*first* move to `listed` (a relist keeps it; `listed_date` is patchable). Financials'
days-to-sell is `sale_date − listed_date` (sales lacking it, or sold before it, are excluded and
counted in a caption), not record age. Backfill existing watches with `scripts/migrate_listed_date.py`
(dry-run default, `--apply` to write).

## Known gotchas

- **PATCHing a field to null removes it** (`db.update_fields`, since 2026-12; it used to be ignored).
  Don't send null for "unchanged". Table reads must go through `db.read_all()`: DynamoDB returns
  1 MB per call and the rest would silently go missing.

- **AWS profile:** always `export AWS_PROFILE=prfaleiros` before CDK/CLI commands — default
  profile has stale credentials.
- **Lambda config cache:** `config.py` caches `config.json` in memory; updates to the S3 file
  don't take effect until a cold start. Force one with
  `aws lambda update-function-configuration --function-name <name> --environment "Variables={CACHE_BUST=$(date +%s),...}"`
  or just redeploy.
- **Presigned S3 URLs (photos)** expire in 24h — relevant for the eBay Drafts CSV photo
  column; generate and use the same session.
- **`st.column_config.NumberColumn` format strings:** a leading `$` in the format string
  (e.g. `"$%.2f"`) is parsed as a POSIX positional sigil and breaks numeric sort — put the
  `$` in the column label instead, keep `format="%.2f"`.
- Don't guess AWS resource names (bucket names, etc.) in commands — look them up
  (`aws s3 ls --profile prfaleiros`) rather than fabricating a plausible pattern.
- **Local dev venv drift:** the root `.venv` can fall behind `streamlit_app/requirements.txt`
  (e.g. `anthropic` was in requirements.txt but not actually installed locally). If a page
  that calls Claude throws `ModuleNotFoundError` locally, run
  `.venv/Scripts/pip.exe install -r streamlit_app/requirements.txt` before assuming it's a
  code bug — Streamlit Cloud installs fresh from requirements.txt every deploy, so this only
  bites local testing.
- `manage.sh` assumes `streamlit` is on PATH; in a fresh shell without the venv activated,
  call `.venv/Scripts/streamlit.exe` directly instead.
- Streamlit widgets that are set programmatically (e.g. an "example question" button filling
  a text area) need a stable `key=` bound to `st.session_state`, not just `value=`— without a
  key, the value is lost on the next rerun (e.g. when a separate submit button is clicked).
  This bit both `2_Watch.py`'s pitch text area (pre-existing, unfixed) and an early version of
  `9_Financials.py`'s "Ask Your Data" box (fixed).
- **`costs.py`'s recalc functions (`recalc_landed`, `recalc_profit`, etc.) must stay
  defensive** (`_safe_float` fallback to 0 instead of raising) — they now run on *every*
  `watches/update` PATCH, not just sale-related ones, because the Admin tab's Quick Patch can
  put arbitrary text into any `EDITABLE_FIELDS` value. An unguarded `float()` on a bad value
  (e.g. a string in `sale_price_usd`) would 502 on that watch's every future edit, including
  the corrective one — a self-locking bug, caught during testing before it hit real data. If
  you add a new recalc path, coerce through `_safe_float`, don't add a bare `float()`.
- Streamlit's fancy `st.selectbox`/`st.multiselect` (BaseWeb components, not native
  `<select>`) don't reliably respond to browser-automation `form_input` calls the way a plain
  `<select>` would — a selectbox set this way can silently keep its prior value while a
  submit button click still fires. Prefer opening the dropdown and clicking the option, or
  verify via a follow-up read rather than trusting the "filled" confirmation alone.

## Deferred / open TODOs

- Live eBay API push (currently CSV bulk-upload draft, still a manual Seller Hub step)
- Automated FX rate lookup for the bid calculator (currently manual entry)
- Bulk photo upload (currently one presigned URL at a time)
- `export.py` (DynamoDB → CSV) exists but untested end-to-end
- No delete/edit endpoint for lifecycle transitions — correcting a duplicate stage-transition
  currently means patching `total_labor_hours` directly, which is a hack
