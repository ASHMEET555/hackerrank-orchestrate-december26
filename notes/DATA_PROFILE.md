# Phase 0 · Campaign Dataset Profile (`dataset/`)

> **Scope:** Read-only empirical investigation of `dataset/` as of 2026-12-13. No solution architecture, production code, predictions, or execution plans are proposed here.
> **Companion Appendix:** Exhaustive 131-file inventory, full per-column schema/missingness tables, and all-30-campaign matrix are in [DATA_PROFILE_APPENDIX.md](DATA_PROFILE_APPENDIX.md).

---

## 1. What Is in the Dataset?

### Plain-English Guide: How This Marketing Business Works

Imagine you run a performance marketing agency managing **30 client campaigns** (from Starbucks and IKEA to GitHub Copilot and Stripe). On budget review day, an account team hands you a **request** (`case_id`) with a specific remaining dollar **budget** (`budget_usd`), a reporting cutoff date (`as_of`), a primary goal to optimize (`objective`), and a guardrail metric (`secondary_metric`, `secondary_operator`, `secondary_limit_pct`) that funded ads must not violate.

Take **`case_01` (Starbucks, `campaign_03`, `as_of = 2026-06-05`, `$180` budget)** as a concrete example of every core entity:

- **Campaign (`campaign_03`, `campaign_briefs/starbucks.md`):** The shared client program — get adults with iPhones in Seattle and Boston to install the Starbucks app and place their first fulfilled paid in-app order. One brief is shared across all 19 Starbucks requests (3 sample + 16 scored).
- **Case / Request (`case_01` in `sample_marketing_requests.csv`):** One specific budget decision on `2026-06-05` (deadline `2026-06-07`) with `$180` left to allocate, minimizing `cost_per_outcome` for `first_fulfilled_attributed_app_order` while keeping `seven_day_uninstall_rate <= 10.0%`.
- **Scope (`scope_29` Seattle, `scope_110` Boston in `case_scopes.sqlite`):** A bookable market/audience/placement slice belonging to a single `case_id`. Each client scope carries an `eligible` flag (`1` = can receive new spend, `0` = ineligible archive/reserve market) and an optional scope-level spend cap (`max_spend_usd`: `$110` for Seattle `scope_29`, `$70` for Boston `scope_110`).
- **Ad (`ad_12` text-only, `ad_13` video in `ads.sqlite`):** A reusable creative variant in the shared catalog (`ad_copy`, `cta`, `media_path`, `ad_source = 'campaign'`). The same `ad_id` can be delivered across many cases and scopes.
- **Delivery (`delivery_01`..`delivery_04` in `delivery_report.sqlite`):** One historical run of a specific `ad_id` in a specific `scope_id` on a `delivery_date`, recording `impressions`, `clicks`, `interactions`, `video_starts`, and historical `spend_usd`.
- **Report Snapshots (`outcome_reports.sqlite`, `secondary_reports.sqlite`):** Time-stamped downstream results linked by `delivery_id`. Each delivery can have **multiple** snapshots over time (`reported_on`), including pending placeholders (`count = NULL` or `numerator = NULL`, with a future `settles_on` date) and **post-cutoff reports** (`reported_on > as_of`) that exist in the database but were **not knowable** on `as_of`. In `case_01`, Seattle text `delivery_04` had `secondary-report_04` (`numerator = NULL`, `settles_on = 2026-06-08`) on `2026-06-05`; its settled `0/28` report (`secondary-report_05`) was published on `2026-06-08` — three days after cutoff.
- **Ad Limit (`ad-limit_01` in `ad_limits.sqlite`):** An operational or financial cap on a specific `(scope_id, ad_id)` pair (`max_spend_usd = $55`, `remaining_capacity = 12` for Boston text `ad_12`), which can be tighter than the scope cap (`$70`) and can itself have temporal revisions (`reported_on` and `effective_on`).
- **Test Arm (`ab-test_01` in `ab_tests.sqlite`):** A completed randomized comparison linking `arm_01` (`delivery_01`, Boston video `ad_13`, `$72`) and `arm_02` (`delivery_02`, Boston text `ad_12`, `$72`) with explicit `changed_element` and `held_fixed` metadata.
- **Creative Asset & Video Segments (`media/starbucks/scheduled-pickup-1094349916323568.mp4`, `video_segment_metrics.sqlite`):** The raw `.jpg` or `.mp4` creative linked via `ads.media_path`, plus per-window playback and CTA click telemetry (`video-segment_01` `0–3000 ms`, `video-segment_02` `3000–4000 ms`, etc.).

**Shared vs. per-request records:**
- **Shared across cases:** `campaign_briefs/*.md` (30 files), `ads.sqlite` (221 ads: 207 campaign + 14 peer), `media/` (88 files), and peer records (45 peer `case_scopes` with `case_id = NULL`, 45 peer `delivery_report` rows, 90 peer `outcome_reports`, 28 peer `secondary_reports`).
- **Belonging to one `case_id`:** Client `case_scopes` (1,194 rows), client `delivery_report` (2,110 rows), `ad_limits` (792 rows), `ab_tests` (210 rows across 98 comparisons — each comparison belongs to exactly 1 `case_id`), client `outcome_reports` (4,481 rows), client `secondary_reports` (2,165 rows), and `video_segment_metrics` (594 rows).

### Verified Totals vs. Statement Counts

Every file named in `problem_statement.md` is present, readable, and matches the published counts:

| Asset (`dataset/...`) | Statement Count | Verified Count | Actual Format | Readability |
|---|---:|---:|---|---|
| `marketing_requests.csv` | 500 | 500 rows × 13 cols | UTF-8 CSV | Readable |
| `sample_marketing_requests.csv` | 37 | 37 rows × 13 cols | UTF-8 CSV | Readable |
| `sample_output.csv` | 37 | 37 rows × 8 cols | UTF-8 CSV | Readable |
| `output.csv` | Header only | 0 rows × 8 cols | UTF-8 CSV | Readable |
| `output_json.md` | Field guide | 108 lines | UTF-8 Markdown | Readable |
| `campaign_briefs/` | 30 campaigns | 30 `.md` files | UTF-8 Markdown | Readable |
| `case_scopes.sqlite` (`case_scopes`) | Not stated | 1,239 rows × 13 cols | SQLite 3 | Readable |
| `ad_limits.sqlite` (`ad_limits`) | Not stated | 792 rows × 8 cols | SQLite 3 | Readable |
| `ads.sqlite` (`ads`) | Not stated | 221 rows × 7 cols | SQLite 3 | Readable |
| `delivery_report.sqlite` (`delivery_report`) | Not stated | 2,155 rows × 9 cols | SQLite 3 | Readable |
| `outcome_reports.sqlite` (`outcome_reports`) | Not stated | 4,571 rows × 8 cols | SQLite 3 | Readable |
| `secondary_reports.sqlite` (`secondary_reports`) | Not stated | 2,193 rows × 8 cols | SQLite 3 | Readable |
| `ab_tests.sqlite` (`ab_tests`) | Not stated | 210 rows × 7 cols | SQLite 3 | Readable |
| `video_segment_metrics.sqlite` (`video_segment_metrics`) | Not stated | 594 rows × 8 cols | SQLite 3 | Readable |
| `media/` | Not stated | 88 files (60 `.jpg`, 28 `.mp4`) | JPEG (60), MP4/isom (28) | Readable |
| **Total files in `dataset/`** | — | **131 files** | — | **131/131 Readable** |

### Top Consequential Findings

1. **171 exact-duplicate request pairs in `marketing_requests.csv` have distinct underlying database records** ([Section 3](#3-what-varies-across-requests-and-campaigns)): 342 of 500 scored rows form 171 pairs identical across all 12 non-`case_id` columns, yet each `case_id` has its own scopes, spends, and reports (e.g., `case_37` vs `case_526`).
2. **`ad_limits.sqlite` has temporal revisions AND future-effective limits** ([Section 4](#4-what-was-knowable-by-as_of)): Out of 792 rows, **116** have `reported_on > as_of` (74 cases) and **68** have `reported_on <= as_of < effective_on` (68 cases, e.g., `case_62` where current capacity is `$0` while a `$125` release is announced on `as_of` but effective 4 days later). Furthermore, `ad_limits.reason` carries signed per-order contribution terms needed for `net_value` requests (`case_59`).
3. **Naive joins multiply spend and outcomes across multiple snapshot tables** ([Section 2](#2-how-do-the-records-connect), [Section 4](#4-what-was-knowable-by-as_of)): `outcome_reports` has 167 `(delivery_id, event)` pairs with 2–3 snapshots (82 revised pre-cutoff, 53 post-cutoff), `secondary_reports` has 76 multi-snapshot pairs, `ad_limits` has 194 multi-row `(scope_id, ad_id)` pairs, and `ab_tests` has 14 comparisons where an arm spans 2 deliveries.
4. **`ads.media_path` contains newline-separated carousel paths** ([Section 5](#5-what-do-comparisons-and-creative-assets-actually-contain)): 3 distinct `media_path` values store `\n`-separated lists of 3 or 8 `.jpg` files. Treating `media_path` as a single path produces 3 false "broken links"; splitting on `\n` resolves **88/88** media files with **0** broken links and **0** unreferenced files.
5. **Major coverage gaps between the 37 worked samples and the 500 scored requests** ([Section 3](#3-what-varies-across-requests-and-campaigns), [Section 6](#6-how-do-the-worked-answers-use-the-data)): Worked samples contain **0/37** cases with `incentive_cost_usd` (10 in scored), **0/37** with uncertainty bounds (2 in scored: `case_642`, `case_643`), **0/37** with language checks (4 in scored), **0/37** with post-cutoff `outcome_reports` (53 in scored), **0/37** with `fits_deadline` or `ad_variant_id: null`, and only **2/37** with `ab_tests` (96 in scored).
6. **10 scored cases have extra non-matching metrics in `secondary_reports.sqlite`** ([Section 4](#4-what-was-knowable-by-as_of)): 30 rows across 10 cases report a different secondary metric than `request.secondary_metric` alongside rows that do match — filtering by `metric = request.secondary_metric` is mandatory.
7. **Briefs vs. requests diverge within the same campaign** ([Section 3](#3-what-varies-across-requests-and-campaigns)): None of the 30 briefs state secondary metrics or limits; request rows override `objective` (e.g., `campaign_02` Target brief specifies `max_confirmed_outcomes` while some scored requests optimize `net_value`), swap secondary metrics/operators (`<=` vs `>=`), and specify much smaller remaining budgets (`$0–$215` vs brief totals `$440–$810`).

### Table Semantics (Grain, Keys, Documented vs. Inferred Meaning)

Full per-column types, nulls, empty strings, whitespace counts, distinct counts, and examples are in [Appendix B](DATA_PROFILE_APPENDIX.md#appendix-b--exhaustive-column-level-schema--missingness). Every SQLite database contains exactly one table with **0 declared foreign keys** (all joins are logical).

| Table / CSV | Grain (1 Row =) | Primary / Unique Key | Notable Nullable / Empty Fields (Exact Counts) | Meaning Basis |
|---|---|---|---|---|
| `marketing_requests.csv` (500) & `sample_marketing_requests.csv` (37) | One budget/plan decision request | `case_id` (unique across both: 537 total, 0 overlap) | `outcome_value_usd` empty in 464/500 & 35/37; `incentive_cost_usd` empty in 490/500 & 37/37 | Documented in statement; `outcome_value_usd` & `incentive_cost_usd` formulas inferred from `sample_output.csv` & question text |
| `case_scopes` (1,239) | One market/audience/placement slice | `scope_id` (PK) | `case_id` NULL (45 = peer scopes); `eligible` NULL (45 = peer); `max_spend_usd` NULL (593: all 45 peer + 468 ineligible + 80 eligible uncapped); `language` NULL (2: `scope_29`, `scope_110` in `case_01`) | Documented; `case_id IS NULL` = peer scope is empirically verified (100% alignment with `ad_source = 'peer'`) |
| `ads` (221) | One creative variant | `ad_id` (PK) | `ad_copy` NULL (3: `ad_36`, `ad_115`, `ad_116`); `cta` NULL (18); `media_path` empty `""` (8 text-only ads: `ad_12`, `ad_58`–`ad_62`, `ad_162`, `ad_163`) | Documented; `\n`-delimited carousel `media_path` inferred from disk paths |
| `delivery_report` (2,155) | One historical ad delivery cohort | `delivery_id` (PK) | `video_starts` NULL (1,252 = non-video image/text deliveries) | Documented |
| `outcome_reports` (4,571) | One dated funnel or outcome snapshot for a delivery | `report_id` (PK) | `count` NULL (62) iff `settles_on` NOT NULL (62); `measurement_definition` NULL (4,049; populated for all 90 peer rows + 432 client rows) | Documented; `stage` ∈ `{funnel, outcome}` |
| `secondary_reports` (2,193) | One dated guardrail-metric snapshot for a delivery | `report_id` (PK) | `numerator` NULL (77) iff `settles_on` NOT NULL (77); `denominator` never NULL and never 0 | Documented; rate = `100 * numerator / denominator` (percent scale) |
| `ad_limits` (792) | One dated spend/capacity/finance approval for `(scope_id, ad_id)` | `limit_id` (PK) | `remaining_capacity` NULL (774; populated in 18 rows, e.g., `ad-limit_01` cap=12, `ad-limit_138` cap=0) | Documented for spend/fulfillment caps; `reason` also carries signed per-order contribution terms (inferred from `case_59` etc.) |
| `ab_tests` (210) | One delivery assigned to an arm of a completed comparison | `(comparison_id, arm_id, delivery_id)` (composite PK) | 0 nulls/empties; `arm_id` ∈ `{arm_01, arm_02}` | Documented |
| `video_segment_metrics` (594) | One playback time-window telemetry row for a video delivery | `segment_report_id` (PK) | 0 nulls/empties; `segment_start_ms`, `segment_end_ms` in milliseconds from video start | Documented |

---

## 2. How Do the Records Connect?

### Relationship Map

```
campaign_briefs/*.md  (30 files; campaign_id in text)
        ▲  1:N (campaign_id)
        │
requests (500 scored + 37 sample; PK: case_id)
   │  1:N (case_id)                                   ┌─ 1:N (campaign_id) ─► ads (221; PK: ad_id; ad_source ∈ {campaign, peer})
   ▼                                                  │                              │  N:M (newline-split media_path)
case_scopes (1,239; PK: scope_id)                     │                              ▼
   │  [1,194 client (case_id != NULL)]                │                        media/ (88 files: 60 .jpg, 28 .mp4)
   │  [45 peer (case_id IS NULL)]                     │
   ├── 1:N (scope_id) ──► delivery_report (2,155; PK: delivery_id; FK: scope_id, ad_id) ──┘
   │                         ├── 1:N (delivery_id) ──► outcome_reports (4,571; PK: report_id)
   │                         ├── 1:N (delivery_id) ──► secondary_reports (2,193; PK: report_id)
   │                         ├── 1:0..1 (delivery_id) ─► ab_tests (210; PK: comparison_id, arm_id, delivery_id)
   │                         └── 1:0..N (delivery_id) ─► video_segment_metrics (594; PK: segment_report_id)
   └── 1:N (scope_id) ──► ad_limits (792; PK: limit_id; FK: scope_id, ad_id)
```

### Join Audit & Double-Counting Hazards

All foreign-key-like joins have **0 orphan references** across all 8 databases. Every primary key is globally unique. However, **five joins are 1:N and will silently double- or triple-count spend or outcomes if joined without prior deduplication/filtering**:

| Left Table (Key) | Right Table (Key) | Expected | Observed Multiplicity | Unmatched Left | Unmatched Right | Double-Counting / Fan-Out Hazard |
|---|---|---|---|---:|---:|---|
| `requests` (`campaign_id`) | `campaign_briefs` (`campaign_id`) | N:1 | 17–21 reqs per brief | 0 | 0 | None (lookup) |
| `requests` (`case_id`) | `case_scopes` (`case_id`) | 1:N | 1–4 scopes/case | 0 | 45 (`case_id IS NULL` peer scopes) | None if grouped by `scope_id` |
| `case_scopes` (`scope_id`) | `delivery_report` (`scope_id`) | 1:N | 0–5 delivs/scope | 3 (`scope_210`, `scope_243`, `scope_1457` — all `eligible=0`) | 0 | Do not sum `case_scopes.max_spend_usd` across deliveries |
| `ads` (`ad_id`) | `delivery_report` (`ad_id`) | 1:N | 1–31 delivs/ad | 0 | 0 | Same `ad_id` appears in multiple cases & scopes |
| `delivery_report` (`delivery_id`) | `outcome_reports` (`delivery_id`) | 1:N | 1–4 rows/deliv (2: 1,874; 3: 235; 4: 24; 1: 22) | 0 | 0 | **HIGH:** Joining directly multiplies `spend_usd` by 2–4× (both `funnel` + `outcome` stages AND 167 multi-snapshot revisions) |
| `delivery_report` (`delivery_id`) | `secondary_reports` (`delivery_id`) | 1:N | 0–4 rows/deliv (0: 59; 1: 2,004; 2: 88; 3: 3; 4: 1) | 59 (42 campaign + 17 peer) | 0 | **HIGH:** 76 multi-snapshot `(delivery_id, metric)` pairs + 10 cases with 2 distinct metrics |
| `delivery_report` (`scope_id, ad_id`) | `ad_limits` (`scope_id, ad_id`) | 1:N | 1–3 limit rows per `(scope_id, ad_id)` (1: 230; 2: 20; 3: 174) | — | 0 | **HIGH:** Joining multiplies deliveries by up to 3×; must filter by `reported_on <= as_of` and `effective_on <= as_of` |
| `delivery_report` (`delivery_id`) | `ab_tests` (`delivery_id`) | 1:0..1 | 0 or 1 row/deliv; 2–3 rows per `comparison_id` | 1,945 | 0 | **MEDIUM:** 14/98 comparisons have 2 deliveries in one arm (pooling required; e.g. `ab-test_412`) |
| `delivery_report` (`delivery_id`) | `video_segment_metrics` (`delivery_id`) | 1:0..N | 2–4 segments/video deliv (270 delivs) | 1,885 | 0 | **HIGH:** Joining multiplies `spend_usd` by 2–4× |
| `delivery_report` (`scope_id, ad_id`) | self (uniqueness check) | 1:1? | **10 `(scope_id, ad_id)` pairs have 2 deliveries** (e.g., `scope_135`, `ad_146` → `delivery_536` $528.08 + `delivery_537` $352.08) | — | — | `(scope_id, ad_id)` is **NOT** unique in `delivery_report`; always join reports by `delivery_id` first, then pool if appropriate |

### Client vs. Peer Separation & Coverage (Scored vs. Sample)

Client and peer records are 100% cleanly partitioned with **0** cross-contamination (`delivery_report` has 0 `campaign_id` mismatches between request and ad):
- **Campaign deliveries (2,110):** Always `ad_source = 'campaign'` + `case_scopes.case_id IS NOT NULL` (`1,387` in `eligible = 1` scopes, `723` in `eligible = 0` scopes).
- **Peer deliveries (45):** Always `ad_source = 'peer'` (14 peer ads across 10 campaigns / 10 competitor brands) + `case_scopes.case_id IS NULL` + `eligible IS NULL` + `max_spend_usd IS NULL`. Peer data links to a client request **only via `ads.campaign_id`**, never via `case_id`.

| Evidence Layer | Scored Cases (out of 500) | Sample Cases (out of 37) |
|---|---:|---:|
| Has ≥1 `case_scopes` row | 500 (100%) | 37 (100%) |
| Has ≥1 `eligible = 1` scope | 500 (100%) | 37 (100%) |
| Has ≥1 `delivery_report` row | 500 (100%) | 37 (100%) |
| Has ≥1 `outcome_reports` row | 500 (100%) | 37 (100%) |
| Has ≥1 `secondary_reports` row | 500 (100%) | 37 (100%) |
| Has ≥1 `ad_limits` row | 248 (49.6%) | 7 (18.9%) |
| Has ≥1 `ab_tests` comparison | **96 (19.2%)** | **2 (5.4%)** |
| Has ≥1 `video_segment_metrics` row | 26 (5.2%) | 17 (45.9%) |
| Campaign has peer ads in `ads.sqlite` | 168 (33.6%) | 15 (40.5%) |

---

## 3. What Varies Across Requests and Campaigns?

### Shared by Campaign vs. Varying by Request

Every one of the 30 campaigns appears in both `sample_marketing_requests.csv` (1–3 cases each) and `marketing_requests.csv` (16–20 cases each). See [Appendix C](DATA_PROFILE_APPENDIX.md#appendix-c--all-30-campaigns-summary-briefs-vs-requests) for the complete 30-campaign matrix.

- **Fixed per campaign (shared across requests):** Brand, product/offer context, qualifying `success_event` (exact 1:1 mapping: 30 campaigns ↔ 30 distinct `success_event` names), brief-level total campaign budget (`$440`–`$810`), brief-level testing allowance (`$220`–`$420`), and relative decision window (`2–4 days` after cutoff).
- **Changes by request (`case_id`) within the same campaign:**
  - **`objective`:** 3 distinct values across 537 requests — `cost_per_outcome` (418 scored / 34 sample; lower is better), `net_value` (52 scored / 2 sample; higher is better), `max_confirmed_outcomes` (30 scored / 1 sample; higher is better). **11 campaigns change `objective` across requests!** For example, `campaign_02` (Target brief states "Net fulfilled units... within the campaign budget" = `max_confirmed_outcomes`) has both `max_confirmed_outcomes` and `net_value` requests; `campaign_03` (Starbucks) has both `cost_per_outcome` and `max_confirmed_outcomes`; `campaign_07`, `campaign_18`, `campaign_20`, `campaign_22`, `campaign_27` have both `cost_per_outcome` and `net_value` (with `incentive_cost_usd`).
  - **`secondary_metric`, `secondary_operator`, and `secondary_limit_pct`:** Never stated in the 30 briefs; always defined on the request row. Even within a single campaign, requests switch both the metric name and the direction (`<=` ceiling vs `>=` floor)! Example: `campaign_04` (Cadbury) uses `approved_poster_share_of_qr_entries >= 85% / 88%`, `gift_claim_rejection_rate <= 8% / 11%`, and `rejected_eligible_area_claim_rate <= 8% / 11%`. Overall: `<=` in 490 scored / 33 sample; `>=` in 10 scored / 4 sample.
  - **`budget_usd`:** Request-level remaining budget (`$120`–`$215` scored; `$0`–`$200` sample, including `$0` in `case_34` where spend is already assigned and only a video opening test is requested).
  - **`outcome_value_usd` & `incentive_cost_usd`:** `outcome_value_usd` is populated only for `campaign_11` (`$26.0`, 18 scored / 1 sample) and `campaign_26` (`$42.0`, 18 scored / 1 sample). `incentive_cost_usd` (`$0.55`–`$3.00`) is populated in **10 scored cases** (`campaign_07`, `18`, `20`, `22`, `27`) and **0 sample cases**. Another 6 scored `net_value` cases (`case_36`, `case_44`, `case_158`, `case_296`, `case_532`, etc.) leave both CSV columns empty and specify per-order contribution in `ad_limits.reason` or `question`.
  - **`as_of` and `decision_deadline`:** Span `2026-01-13` to `2026-12-23` (2–4 days apart).

### Request Ask-Type Taxonomy & Sample Coverage Gaps

Regex classification across all 537 `question` texts (categories overlap because one request often combines allocation + test + creative inspection):

| Ask Category | Sample (n=37) | Scored (n=500) | Example IDs & Short Quote | Worked Example Coverage |
|---|---:|---:|---|---|
| Budget allocation / rollout | 22 (59.5%) | 379 (75.8%) | `case_01` ("Divide the $180..."), `case_36` ("run one more $125 block") | Well covered |
| Creative inspection / edit | 15 (40.5%) | 320 (64.0%) | `case_01` ("propose a single opening-shot test"), `case_71` ("Look at the framing") | Covered (7 non-empty in sample) |
| A/B test / comparison | 11 (29.7%) | 182 (36.4%) | `case_32` ("Recover the observed difference..."), `case_58` ("Reconstruct the assigned-arm") | **Sparse** (only 2 `analyzed` in sample vs 96 in scored) |
| Capacity / cap / limit | 15 (40.5%) | 89 (17.8%) | `case_35` ("Use the two signed ad limits"), `case_62` ("Which additional spend...") | Covered |
| Test deadline / timing | 3 (8.1%) | 80 (16.0%) | `case_34`, `case_43` ("before the booking deadline") | **Gap:** 0 sample outputs include `fits_deadline` |
| Peer / competitor benchmark | 1 (2.7%) | 57 (11.4%) | `case_33` ("Meesho's first-order ad..."), `case_46` | Minimal (1 sample) |
| Net value / contribution / incentive | 3 (8.1%) | 44 (8.8%) | `case_12` (`outcome_value_usd=26`), `case_59` (`incentive_cost_usd=0.55`) | **Gap:** 0 sample cases have `incentive_cost_usd` or full-budget all-or-nothing choice |
| Forecast / projection | 1 (2.7%) | 33 (6.6%) | `case_59` ("project whole qualifying outcomes by multiplying... rounding down") | **Gap:** 0 sample outputs have `status="projected"` |
| Test pricing / fees | 3 (8.1%) | 26 (5.2%) | `case_636`, `case_637` ("$25 of media for each arm") | Covered for `fits_budget` (2 samples), 0 with one-time fees |
| Delayed / pending / incomplete | 4 (10.8%) | 13 (2.6%) | `case_01`, `case_24`, `case_54` | Covered for pending secondary; **0** for pending/post-cutoff primary |
| New creative brief | 1 (2.7%) | 5 (1.0%) | `case_216`, `case_268`, `case_275`, `case_456` | **Gap:** 0 sample outputs use `ad_variant_id: null` |
| Language check | **0 (0.0%)** | **4 (0.8%)** | `case_388`, `case_455` ("inside the approved language"), `case_642`, `case_643` | **No worked example** |
| Uncertainty / worst-case bounds | **0 (0.0%)** | **2 (0.4%)** | `case_642`, `case_643` ("Report the best- and worst-case rates, the most additional misroutes...") | **No worked example** |

### Exact-Duplicate Questions in `marketing_requests.csv`

Exact string matching on `question` found **329 distinct questions across 500 scored rows** (316 after stripping numbers/dates; **0** exact overlap with the 37 sample questions). Specifically, **342 scored rows form 171 exact pairs** (multiplicity = 2 for all 171) where **all 12 non-`case_id` columns in `marketing_requests.csv` are 100% identical**.

However, inspection of the paired database records proves they are **distinct decision scenarios with different numbers**:
- Example: `case_37` and `case_526` (`campaign_21`, identical question, `as_of`, budget, and limits) have completely separate scopes and historical deliveries: `case_37` spends `[$1,045.00, $1,045.00, $1,110.34]`, while `case_526` spends `[$903.87, $903.87, $960.41]`.

---

## 4. What Was Knowable by `as_of`?

### Date Fields & Ranges

All 13 date columns across the CSVs and SQLite databases use ISO-8601 `YYYY-MM-DD` format with **0 invalid dates** and **0 timezone offsets** (only `campaign_briefs/cadbury.md` mentions `23:59 UK time` in prose).

| Table.Column | Role | Total | Null | Earliest | Latest |
|---|---|---:|---:|---|---|
| `marketing_requests.as_of` | Evidence cutoff (scored) | 500 | 0 | `2026-01-13` | `2026-12-20` |
| `marketing_requests.decision_deadline` | Plan deadline (scored) | 500 | 0 | `2026-01-17` | `2026-12-23` |
| `sample_marketing_requests.as_of` | Evidence cutoff (sample) | 37 | 0 | `2026-01-17` | `2026-12-17` |
| `sample_marketing_requests.decision_deadline` | Plan deadline (sample) | 37 | 0 | `2026-01-20` | `2026-12-19` |
| `delivery_report.delivery_date` | When historical ad ran | 2,155 | 0 | `2025-02-18` | `2026-12-09` |
| `outcome_reports.reported_on` | Publication date of funnel/outcome snapshot | 4,571 | 0 | `2025-02-19` | `2026-12-22` |
| `outcome_reports.settles_on` | Expected settlement date (pending rows only) | 4,571 | 4,509 | `2026-01-12` | `2026-12-20` |
| `secondary_reports.reported_on` | Publication date of secondary snapshot | 2,193 | 0 | `2025-02-21` | `2026-12-25` |
| `secondary_reports.settles_on` | Expected settlement date (pending rows only) | 2,193 | 2,116 | `2026-01-18` | `2026-12-23` |
| `ad_limits.reported_on` | Publication date of limit/terms | 792 | 0 | `2026-01-08` | `2026-12-17` |
| `ad_limits.effective_on` | Date limit/terms take effect | 792 | 0 | `2026-01-08` | `2026-12-21` |
| `ab_tests.reported_on` | Publication date of completed comparison | 210 | 0 | `2025-07-28` | `2026-12-17` |
| `video_segment_metrics.reported_on` | Publication date of video window telemetry | 594 | 0 | `2026-02-05` | `2026-12-12` |

### Real Timelines

1. **Post-cutoff secondary settlement (`case_01`, Starbucks, `as_of = 2026-06-05`, `decision_deadline = 2026-06-07`):**
   - `2026-05-26`: Boston deliveries `delivery_01` (`ad_13`) & `delivery_02` (`ad_12`) run.
   - `2026-05-27`: Seattle video `delivery_03` (`ad_13`) runs; video segments reported `2026-05-28`; outcomes reported `2026-05-30`; 7-day uninstalls reported `2026-06-04`.
   - `2026-05-31`: Seattle text `delivery_04` (`ad_12`) runs; outcomes reported `2026-06-03` (`9` orders).
   - `2026-06-03`: `ab-test_01` and Boston secondary reports (`secondary-report_01`, `02`) published.
   - **`2026-06-05` (`as_of`):** `ad-limit_01` (`$55` cap) published & effective; `secondary-report_04` for `delivery_04` published with `numerator = NULL`, `denominator = 28`, `settles_on = 2026-06-08`.
   - `2026-06-07` (`decision_deadline`): Plan due before Seattle text settles.
   - `2026-06-08` (**POST-CUTOFF**): `secondary-report_05` (`0/28 = 0%`) published — exists in SQLite but **unusable** at `as_of`.
2. **Pre-cutoff announcement of a future-effective limit (`case_62`, Cursor, `as_of = 2026-10-07`):**
   - `ad-limit_138`: `reported_on = 2026-10-07`, `effective_on = 2026-10-07`, `max_spend_usd = $0.0`, `remaining_capacity = 0` ("Updated operations approval...").
   - `ad-limit_139`: `reported_on = 2026-10-07`, `effective_on = 2026-10-11`, `max_spend_usd = $125.0` ("Next release for worker slots...").
   - Both rows are knowable on `as_of`, but only `ad-limit_138` (`$0`) is effective on `as_of`; `ad-limit_139` (`$125`) takes effect 4 days later.

### Post-Cutoff Rows, Revisions, and Ties

- **Zero post-cutoff rows** in `delivery_report` (0/2,110 client), `ab_tests` (0/210), and `video_segment_metrics` (0/594).
- **Zero same-day `reported_on` ties** in `outcome_reports`, `secondary_reports`, or `ad_limits` for any `(delivery_id, event)`, `(delivery_id, metric)`, or `(scope_id, ad_id)` group.
- **`outcome_reports` (4,481 client rows + 90 peer rows):**
  - `reported_on < as_of`: 4,327; `== as_of`: 100; **`> as_of`: 54 rows** (53 scored cases, **0 sample cases**, 54 deliveries).
  - **167 `(delivery_id, event)` pairs have >1 snapshot:** 82 have 2 settled snapshots both `<= as_of` (e.g., `delivery_649` revised from `90` on `2026-09-14` to `83` on `2026-09-25`); 30 have pending `NULL` + settled both `<= as_of`; 32 have pending `NULL` `<= as_of` + settled `> as_of`; 21 have settled `<= as_of` + revised settled `> as_of`; 2 have 3 snapshots.
  - All 62 `count IS NULL` rows are identically the 62 `settles_on IS NOT NULL` rows (30 later settled `<= as_of`, 32 settle `> as_of`).
- **`secondary_reports` (2,165 client rows + 28 peer rows):**
  - **`reported_on > as_of`: 71 rows** across 42 cases (including 31 of 37 sample cases!) and 71 deliveries.
  - **76 `(delivery_id, metric)` pairs have >1 snapshot:** 69 are pending `NULL` `<= as_of` followed by settled `> as_of`; 4 have 2 settled `<= as_of`; 1 pending + settled both `<= as_of`; 1 settled `<= as_of` + revised `> as_of`; 1 has 3 snapshots.
  - All 77 `numerator IS NULL` rows are identically the 77 `settles_on IS NOT NULL` rows (all 77 have `reported_on <= as_of < settles_on`).
  - `window_days` distribution: `3d` (1,660), `7d` (502), `6d` (10), `4d` (6), `5d` (6), `8d` (6), `2d` (3).
- **`ad_limits` (792 client rows):**
  - **`reported_on > as_of`: 116 rows** (74 cases).
  - **`effective_on > as_of`: 184 rows** (142 cases) — which splits into the 116 post-cutoff rows plus **68 rows with `reported_on <= as_of < effective_on`** (68 cases).
  - **194 `(scope_id, ad_id)` pairs have 2–3 rows** (20 with 2 rows, 174 with 3 rows: provisional → signed → post-cutoff revision, as seen in `case_50` `scope_287`/`ad_01`).

### Funnel, Metric Arithmetic, Zeroes, and Budget/Limit Reconciliation

- **Funnel vs. qualifying outcome:** Every client `stage = 'outcome'` row matches `request.success_event` (**2,237/2,237 = 100%**), and every client `stage = 'funnel'` row is an upstream step (`2,244/2,244`, e.g., `attributed_new_install`, `copilot_app_installed`).
- **Metric definitions verified from `sample_output.csv` (270/270 exact matches):**
  - `cost_per_outcome` (USD): `spend_usd / qualifying_outcomes` (rounded to 2 decimals).
  - `max_confirmed_outcomes` (count): `qualifying_outcomes`.
  - `net_value` (USD): `qualifying_outcomes * outcome_value_usd - spend_usd` (in `case_12`, `case_27`); for the 10 `incentive_cost_usd` scored cases (`case_59`, `case_145`, etc.), the question explicitly specifies: `floor(reservation_price * hist_outcomes / hist_spend) * (signed_contribution - incentive_cost_usd) - reservation_price`, where `signed_contribution` and `reservation_price` appear in `ad_limits.reason`.
  - Secondary rate (`percent`, 0–100 scale): `100 * numerator / denominator` (rounded to 2 decimals), compared against `secondary_limit_pct` using `secondary_operator` (`<=` or `>=`).
- **Zeroes vs. missing values:**
  - `outcome_reports.count == 0`: **40 rows** (20 `funnel`, 20 `outcome`) — creates a zero denominator for `cost_per_outcome` (briefs for `campaign_04`, `05`, `06` explicitly say "leave the ratio blank"; `output_json.md` uses `value: null, status: "unavailable"`).
  - `secondary_reports.denominator == 0`: **0 rows**. `numerator == 0`: **95 rows** (explicit measured `0.0%`, distinct from the 77 `numerator IS NULL` pending rows). `numerator > denominator`: **0 rows**.
  - `delivery_report`: **0 rows** with `spend_usd <= 0`, `impressions <= 0`, `clicks == 0`, or `clicks > impressions`.
- **Secondary metric mismatch trap (10 scored cases, 30 rows):** Cases `case_76`, `189`, `209`, `349`, `358`, `380`, `382`, `389`, `429`, `431` have rows in `secondary_reports` for BOTH the requested `secondary_metric` AND a second, different metric (e.g., `case_189` asks for `correct_practice_org_share_of_workflow_starts >= 82%`, while `secondary_reports` holds 4 matching rows plus 3 rows for `workflow_verification_failure_rate`).
- **Budget & limit reconciliation:**
  - **Reconcilable:** `sum(allocations_json.allocation_usd) + unallocated_budget_usd == request.budget_usd` (37/37 exact in `sample_output.csv`). Each placement is bounded by `min(scope.max_spend_usd, effective ad_limit.max_spend_usd)` when present, and only `scope.eligible == 1` scopes can receive rollout spend.
  - **Not reconcilable to brief totals:** `campaign_briefs` list campaign-level "Total budget" (`$440–$810`) and "Testing allowance" (`$220–$420`), which do **not** sum to or reconcile with `request.budget_usd` (`$0–$215`) or historical `delivery_report.spend_usd` (which can exceed `$1,000` per delivery in some scored cases). Request-level `budget_usd` governs the case decision.

---

## 5. What Do Comparisons and Creative Assets Actually Contain?

### Completed A/B Comparisons (`ab_tests.sqlite`)

- **98 completed comparisons** (210 rows total: **96** in scored cases, **2** in sample cases: `ab-test_01` in `case_01` and `ab-test_32` in `case_32`).
- Every comparison has **2 arms** (`arm_01`, `arm_02`), belongs to **1 `case_id`**, compares **2 different `ad_id`s** (0 same-ad comparisons), and has `reported_on <= as_of`.
- **94/98** keep `scope_id` identical across both arms; **4/98** span 2 different scopes across arms.
- **14/98** have **3 rows** (one arm spans 2 deliveries, e.g., `ab-test_412` where `arm_01` is `delivery_535` `$880.16` and `arm_02` pools `delivery_536` `$528.08` + `delivery_537` `$352.08` = `$880.16`).
- **Confounding:** `ab-test_32` (CHAGEE, `case_32`) compares `ad_102` vs `ad_101` at equal `$36` spend in `scope_123`, holding audience/placement/caption fixed, **but both flavor (Da Hong Pao oolong vs. Matcha) and cup count (1 cup vs. 2 cups) changed simultaneously** — supporting only a whole-ad comparison, not a cup-count attribution.

### Peer Comparability

- **45 peer deliveries** across **14 peer ads** and **10 campaigns** (10 competitor brands: Meesho, Ford Pro UK, Anker soundcore, Square, New Balance, Dunkin', Gong cha Vietnam, Google Pixel, Lindt, Best Buy).
- **45/45** peer outcome rows include a non-null `measurement_definition` (and **45/45** peer funnel rows do too), plus `case_scopes` gives peer country/region/audience/platform and `delivery_report` gives `delivery_date`. However, **17/45** peer deliveries have **no `secondary_reports` row**, and peer events often differ from the client's qualifying outcome (e.g., `fulfilled_returning_shopper_order` or `qualified_e_transit_enquiry`), enabling explicit non-comparability checks.

### Media Inventory, Carousel Paths, & Video Duration Checks

- **88 files on disk** under `dataset/media/`: **60 `.jpg`** (JPEG magic bytes) and **28 `.mp4`** (ISO BMFF `isom` magic bytes).
- **8 text-only ads** have `media_path = ""` (`ad_12`, `ad_58`–`ad_62`, `ad_162`, `ad_163`).
- **3 carousel `media_path` values** store `\n`-separated lists of multiple `.jpg` files (`ad_103`/`ad_104` CHAGEE 3-card, `ad_106` CHAGEE 3-card, DailyObjects 8-card). Once split on `\n`: **0 broken links** and **0 unreferenced files** on disk.
- **56 media paths are shared across multiple ads** (up to 9 ads sharing `media/flipkart/apparel-first-order-2747340085716616.jpg`).
- **Video durations vs. `video_segment_metrics`:** All **28/28** `.mp4` durations parsed from `mvhd` boxes range from **6,016 ms to 53,939 ms**. Across all **594** `video_segment_metrics` rows (270 deliveries, all `.mp4`), **0/594** exceed video duration, **0/594** have `segment_end_ms <= segment_start_ms`, **0/594** have `playbacks_at_start == 0`, and **0/594** have `playbacks_at_end > playbacks_at_start`.

### Direct Raw Media Inspection (5 of 88 Files Inspected for Content; 83 Inventoried Only)

1. **`media/starbucks/scheduled-pickup-1094349916323568.mp4`** (`ad_13`, `case_01` & `case_34`, 9s vertical MP4):
   - `00:00–00:01`: Woman in a green knit sweater inside a car holding a green iced matcha cup; top badge `STARBUCKS® REWARDS` + `[FUNKY MUSIC]`; center white text `Coffee break?` → `Coffee break? We've got you.`
   - `00:02–00:03`: Hand holding car keys and smartphone outdoors; center text `Order ahead in the app`. (Note: `video-segment_02` covers `3000–4000 ms`, `00:03–00:04`, cited in `case_01`.)
   - `00:04–00:06`: Macro espresso crema background; text `Pick the time that works for you`; dark green UI overlay `Pickup time / 3–6 mins or schedule / ASAP in 3–6 mins` expanding at `00:06` to `11:10-11:15` and `11:15-11:20` (cited in `case_34` via `00:04–00:07.8`).
   - `00:07–00:09`: `Download the app and join` + bottom disclaimer `At participating stores. Restrictions apply. See Starbucks.com/rewards/terms for details.`
2. **`media/chagee/tiramisu-teas-1-1714832280077078-01.jpg`** (`ad_102`, `case_32`):
   - Top logo `CHAGEE`. Polaroid frame showing **one** tall amber cup of `CHAGEE` milk tea topped with dark cocoa dusting, plus a second smaller polaroid of a tea swirl. Handwritten labels: `layered, creamy, indulgent`, `Silky cap & cocoa dusting`, `tiramisu Base`, `Da Hong Pao tea`, bottom title `tea'ramisu Da Hong Pao Milk tea with Cap`.
3. **`media/chagee/tiramisu-teas-1-1714832280077078-02.jpg`** (`ad_101`, `case_32`):
   - Top logo `CHAGEE`, header `① tea'ramisu Matcha Latte (earthy, creamy, smooth)`. Single polaroid showing **two** green-and-cream layered cups (`①` without cap, `②` with cocoa cap). Callouts: `tiramisu base`, `Matcha tea base`, `Silky cap`; bottom title `② tea'ramisu Matcha Latte with Cap (layered, creamy, indulgent)`. Confirms both **cup count** and **drink flavor** differ from `-01.jpg`.
4. **`media/meesho/first-order-offer-953573607005202.jpg`** (`ad_91`, peer creative in `case_33`):
   - White-background product flat-lay of a cream-and-gold-bordered lehenga skirt with red tassels, red embroidered blouse, and folded dupatta; bottom-left code `s-10022669`. **No promotional text in the image** — all bundled incentives (`up to 35% off on your first order`, `Free Delivery`, `Cash-on-delivery`, `Easy returns`) exist solely in `ads.ad_copy`.
5. **`media/amul/nashik-scooping-parlour-1931441694681199.jpg`** (`ad_71`, `ad_74`, `ad_188`, `campaign_16`):
   - Storefront illustration reading `Amul` / `अमूल` (Devanagari) `Ice-cream Parlour` with orange chairs; blue lower banner reading `YOUR FAVOURITE FLAVOURS, NOW CLOSER TO YOU.` and bottom address: `PLOT NO.-29, GUTTA NO-170, MAHAVEER NAGAR CIDCO WALUJ MAHANAGAR, SAMBHAJINAGAR, MAHARASHTRA-431136`. **Notable mismatch:** Filename and `ad_copy` say Nashik (`Panchvati, Nashik`), while the embedded image address is Sambhajinagar (431136) — illustrating why filenames cannot be trusted without inspection.

### Anomalies, Embedded Instructions, and Language Checks

- **Prompt-injection / model-instruction scan (full text scan across all 537 questions, 30 briefs, 221 ads, 1,239 scopes, 792 ad limits, 4,571 outcome definitions, 210 A/B test rows):** **0 hits** matching instruction-override or model-addressing patterns. (Only ordinary ad CTAs like `"Order now"` / `"Shop Now"` appear.)
- **Language distribution:**
  - `case_scopes.language`: 24 distinct non-null locale codes + 2 `NULL`s (`scope_29`, `scope_110`). Predominantly English (`en-US`: 909, `en-IN`: 128, `en-GB`: 114, `en`: 33, `en-CA`: 17), plus non-English locales (`es-US`: 4, `ja-JP`: 3, `mr-IN`: 3, `hi-IN`: 2, `cy-GB`: 2, `es-MX`: 2, `vi`: 2, `te-IN`: 2, `ko-KR`: 1, `nl-NL`: 1, `fr-FR`: 1, `de-DE`: 1, `sv-SE`: 1, `pt-BR`: 1, `es-ES`: 1).
  - `ads.ad_copy`: **2 non-English ads** out of 221 — `ad_188` (`campaign_16`, Amul, Marathi Devanagari: `"पंचवटी, नाशिकमध्ये आहात? अमूल स्कूपिंग पार्लरला भेट द्या..."`) and `ad_191` (`campaign_23`, Stripe, Spanish: `"Prueba el proceso de Payment Link en modo de prueba..."`).

---

## 6. How Do the Worked Answers Use the Data?

### Full Audit of All 37 Worked Samples (`sample_output.csv`)

Checked all 37 rows against `problem_statement.md`, `dataset/output.csv` (exact 8-column header match), `dataset/output_json.md`, and the underlying SQLite records:

- **0/37** JSON parse errors; **0/37** budget balance discrepancies (`sum(allocations) + unallocated == budget_usd`); **0/270** `decision_metrics_json` arithmetic or `meets_limit` discrepancies; **0/752** unknown `source_id`s in `evidence_refs_json`; **0/752** post-cutoff report citations.
- **Empty arrays (`[]`):** `allocations_json` empty in 2/37 (`case_13` all blocked/pending; `case_34` `$0` budget); `decision_metrics_json` empty in 0/37; `creative_recommendations_json` empty in 30/37; `comparisons_json` empty in 30/37; `evidence_refs_json` empty in 0/37.
- **Schema extensions observed in `sample_output.csv` beyond `output_json.md`:**
  - `decision_metrics_json`: 266/270 objects add top-level `spend_usd` and `qualifying_outcomes` (only `case_01`'s 4 objects omit them); 4/270 (`case_636`, `case_637`) also add `numerator` and `denominator` inside `secondary`.
  - `creative_recommendations_json`: 4/7 objects add `reason` and `source_id` beyond `ad_variant_id`, `element`, `proposed_change`, `reference`.
- **Documented values never exercised in `sample_output.csv`:** `primary.status` is `'confirmed'` in 270/270 (never `pending`, `unavailable`, `partial_window`, or `projected`); `secondary.status` is only `'confirmed'` (206) or `'pending'` (64) (never `unavailable`); `creative_recommendations_json.ad_variant_id` is never `null`; `comparisons_json` never includes `fits_deadline`.
- **Fields that look plausible but are easy to fake without evidence verification:**
  - `evidence_refs_json`: Valid `source_id`s (`outcome-report_02`, `ad-limit_01`) paired with fabricated or post-cutoff `detail` strings.
  - `comparisons_json.varied` / `held_fixed`: Claiming an element was isolated when media inspection shows confounding (`case_32` CHAGEE).
  - `creative_recommendations_json.reference`: Citing a plausible timestamp or copy snippet that does not match the actual `.mp4` frame or `ads.ad_copy`.
  - `decision_metrics_json`: Reporting a post-cutoff settled secondary rate (e.g., `0%` from `secondary-report_05` in `case_01`) instead of `status: "pending", value: null, meets_limit: null`.

### Four Contrasting Worked Walkthroughs

#### 1. `case_01` (Starbucks · Completed A/B + Pending Secondary + Ad Limit + Video Segment)
- **Request:** `campaign_03`, `as_of = 2026-06-05`, `deadline = 2026-06-07`, `$180`, minimize `cost_per_outcome`, `seven_day_uninstall_rate <= 10%`.
- **Raw data & arithmetic:**
  - Boston (`scope_110`, `eligible=1`, scope cap `$70`, `ab-test_01`): `delivery_01` (`ad_13` video, `$72`, 12 orders → `$6.00/order`, `secondary-report_01`: `3/25 = 12.0%` **FAIL**); `delivery_02` (`ad_12` text, `$72`, 8 orders → `$9.00/order`, `secondary-report_02`: `1/25 = 4.0%` **PASS**, capped at `$55` by `ad-limit_01`).
  - Seattle (`scope_29`, `eligible=1`, scope cap `$110`): `delivery_03` (`ad_13` video, `$90`, 15 orders → `$6.00/order`, `secondary-report_03`: `1/30 = 3.33%` **PASS**; `video-segment_02` at `3000–4000 ms` has 36 CTA clicks from 690 starts); `delivery_04` (`ad_12` text, `$90`, 9 orders → `$10.00/order`, `secondary-report_04`: `NULL/28` pending until `2026-06-08`; post-cutoff `secondary-report_05` ignored).
- **8 output cells:** `allocations_json` = `$55` (`ad_12`, `scope_110`) + `$110` (`ad_13`, `scope_29`) = `$165`; `unallocated_budget_usd` = `15` (`180 - 165`, because Boston is capped at `$55` and Seattle at `$110`); `decision_metrics_json` = 4 rows; `creative_recommendations_json` = open `ad_13` with `00:03–00:04` phone shot; `comparisons_json` = `ab-test_01` (`analyzed`) + Seattle opener test (`proposed`); `evidence_refs_json` = 13 IDs; `rationale` explains Boston text, Seattle pending cutoff, and opener test.

#### 2. `case_24` (Stripe · Explicit Zero `0%` vs. Blank/Pending `NULL` + Ineligible Scopes)
- **Request:** `campaign_23`, `as_of = 2026-10-08`, `$177`, minimize `cost_per_outcome`, `test_checkout_misrouting_rate <= 4%`.
- **Raw data & arithmetic:** 4 scopes (`scope_19` Dublin `eligible=0`, `scope_83` Amsterdam `eligible=0` — excluded; `scope_38` US Eastern `eligible=1` cap `$84`; `scope_66` US Pacific `eligible=1` cap `$98`).
  - In `scope_38`: `ad_107` (`delivery_390`: `$51 / 17 = $3.00`, `secondary-report_435`: **`0/30 = 0.0%` confirmed PASS**); `ad_112` (`delivery_391`: `$82 / 13 = $6.31`, `secondary-report_436`: **`NULL/14` pending** until `2026-10-09`, post-cutoff `secondary-report_437` `0/14` ignored); `ad_108` (`17.39%` FAIL); `ad_111` (`8.33%` FAIL).
  - In `scope_66`: `ad_108` (`delivery_398`: `$82 / 17 = $4.82`, `secondary-report_444`: `1/28 = 3.57%` PASS); `ad_107` pending (`NULL/15`); `ad_111` (`20.0%` FAIL); `ad_112` (`8.33%` FAIL).
- **8 output cells:** `allocations_json` = `$84` (`ad_107`, `scope_38`) + `$93` (`ad_108`, `scope_66`) = `$177`; `unallocated_budget_usd` = `0`; `decision_metrics_json` = all 8 eligible-scope `(ad, scope)` pairs (excluding ineligible Dublin/Amsterdam); `creative_recommendations_json` = `[]`; `comparisons_json` = `[]`; `evidence_refs_json` = 22 IDs; `rationale` contrasts explicit `0/30` with pending blank `ad_112`.

#### 3. `case_32` (CHAGEE · Confounded Completed A/B Test Dependent on Media Inspection)
- **Request:** `campaign_22`, `as_of = 2026-07-12`, `$40`, minimize `cost_per_outcome`, `paid_pickup_cancellation_rate <= 8%`.
- **Raw data & arithmetic:** Single eligible scope `scope_123` (LA, cap `$40`), `ab-test_32`: `arm_01` `delivery_517` (`ad_102`, `$36`, 18 pickups → `$2.00`, `2/100 = 2.0%` PASS) vs `arm_02` `delivery_518` (`ad_101`, `$36`, 12 pickups → `$3.00`, `3/100 = 3.0%` PASS). Equal spend yields +6 pickups (+50% lift) for `ad_102`.
- **Media-dependent finding:** Direct inspection of `-01.jpg` (`ad_102`) vs `-02.jpg` (`ad_101`) proves both **flavor** (oolong vs. matcha) and **cup count** (1 vs. 2) changed.
- **8 output cells:** `allocations_json` = `$40` (`ad_102`, `scope_123`); `unallocated_budget_usd` = `0`; `creative_recommendations_json` = make a 2-cup oolong still; `comparisons_json` = `ab-test_32` (`analyzed`, `varied: ["flavor", "composition"]`) + matched oolong 1-cup vs 2-cup test (`proposed`); `evidence_refs_json` = 11 IDs (including `ad_101`, `ad_102`, `ab-test_32`).

#### 4. `case_636` vs. `case_637` (GitHub Copilot · Priced Test Feasibility: `fits_budget: true` vs. `false`)
- **Identical setup:** Both are `campaign_30`, `as_of = 2026-11-22`, `$150` budget, `workflow_verification_failure_rate <= 6%`, proposed 2-arm test at `$25/arm` (`estimated_cost_usd = $50`). Both have identical historical deliveries (`ad_139`: `$80 / 19 = $4.21`, `1/20 = 5.0%` PASS; `ad_142`: `$80 / 22 = $3.64`, `2/24 = 8.33%` FAIL).
- **Single difference (`ad_limits`):** `case_636` has `ad-limit_69` capping `ad_139` at **`$90`** → `unallocated_budget_usd = 60` → `available_for_test_usd = 60 >= 50` → **`fits_budget: true`** (`$10` room). `case_637` has `ad-limit_70` capping `ad_139` at **`$120`** → `unallocated_budget_usd = 30` → `available_for_test_usd = 30 < 50` → **`fits_budget: false`** (`$20` shortfall; `$15/arm` max). Notice rollout allocations alone determine `unallocated_budget_usd` — test cost is never deducted from `unallocated_budget_usd`.

---

## 7. Open Questions from `PHASE0_PROBLEM.md` & Verification Summary

| Open Question (`PHASE0_PROBLEM.md`) | Verified Finding / Status | Classification |
|---|---|---|
| Do file contents, headers, counts, and sample pairings match statement? | Yes: 500 scored, 37 sample (1:1 matched & ordered with `sample_output.csv`), 30 briefs, 8 SQLite DBs, 88 media files, exact 8-col header. | **Verified fact** |
| Which IDs repeat, and where do links fail? | `case_id`, `scope_id`, `ad_id`, `delivery_id`, `report_id`, `limit_id`, `segment_report_id` are unique PKs. `(scope_id, ad_id)` repeats in `delivery_report` (10 pairs) and `ad_limits` (194 pairs); `(delivery_id, event)` repeats in `outcome_reports` (167); `(delivery_id, metric)` repeats in `secondary_reports` (76). 0 orphan FK links; 3 ineligible scopes have 0 deliveries; 3 carousel `media_path`s require `\n` splitting. | **Verified fact** |
| What metric definitions, units, directions, denominators, budget balances, and overlapping limits appear? | 3 objectives (`cost_per_outcome`, `net_value`, `max_confirmed_outcomes`); 2 secondary operators (`<=`, `>=`); 0–100% scale; 20 outcome rows have `count=0` (zero denominator); `alloc + unalloc = budget_usd`; caps can overlap across `case_scopes.max_spend_usd` and `ad_limits.max_spend_usd` (+ `remaining_capacity` in 18 rows). Brief totals (`$440–$810`) do not reconcile to request `budget_usd` (`$0–$215`). | **Verified fact** + **Tension** (brief vs request objective/budget) |
| Which timestamps govern availability? How often are snapshots repeated, incomplete, or post-cutoff? | `reported_on <= as_of` governs visibility across `outcome_reports` (54 post-cutoff), `secondary_reports` (71 post-cutoff), and `ad_limits` (116 post-cutoff); `effective_on <= as_of` additionally filters 68 future-effective `ad_limits`. 0 same-day ties. | **Verified fact** |
| Which comparisons have both arms linked, and what varies? Which records distinguish peer goals, audiences, windows? | All 98/98 comparisons link both `arm_01` and `arm_02` (14 with multi-delivery arms, 4 cross-scope). Peer deliveries (45) are identified by `ad_source='peer'` + `case_id IS NULL` and include 45/45 `measurement_definition` rows (17/45 lack secondary reports). | **Verified fact** |
| Which media formats, languages, playback windows, missing assets, and instruction-like passages occur? | 60 `.jpg` + 28 `.mp4` (6,016–53,939 ms); 0/594 out-of-bounds video segments; 0 missing files after `\n` split; 24 locale codes + 2 NULLs in `case_scopes.language`; 2 non-English ads (`ad_188` Marathi, `ad_191` Spanish); 0 prompt-injection hits across all text tables/briefs. | **Verified fact** |
| Allowed metric statuses, secondary check values, and comparison labels? | Documented in `dataset/output_json.md`: `status` ∈ `{confirmed, pending, unavailable, partial_window, projected}`; `meets_limit` ∈ `{true, false, null}`; comparison `status` ∈ `{analyzed, proposed}`. Creative action tags and evaluator verdict labels remain **unstated**. | **Resolved** (from `output_json.md`) / **Unresolved** (evaluator verdicts) |
| Which requests specify forecasts, bounds, prices, fees, or deadlines? | Scored requests: 33 forecast/projection, 2 uncertainty bounds (`case_642`, `case_643`), 26 test pricing/fees, 80 deadline/timing, 10 `incentive_cost_usd`. Sample outputs only demonstrate `fits_budget` (2 cases) and never demonstrate `fits_deadline`, `projected`, `unavailable`, `partial_window`, or `ad_variant_id: null`. | **Verified fact** |
| Official scoring formula, tolerances, refusal/escalation rules? | **Not stated** anywhere in `problem_statement.md` or `dataset/`. | **Unresolved** |

### Audit Coverage & Integrity Statement

- **Full scans performed (100% of records):** File inventory & magic-byte format check (131/131 files); CSV & SQLite schema/null/empty/whitespace/distinct audit (all 4 CSVs, all 8 SQLite DBs); FK join & multiplicity checks; all 30 campaign briefs; all 537 request rows; all 13 date columns vs. `as_of`; all 28 `.mp4` durations vs. all 594 `video_segment_metrics` rows; prompt-injection & language scan across all text columns and briefs; all 37 `sample_output.csv` rows (JSON parse, budget balance, 270 metric calculations, 752 `source_id` references).
- **Spot checks performed:** Direct visual/video content inspection of **5/88 media files** (1 MP4 + 4 JPEGs); **83/88 media files** were inventoried (existence, size, magic bytes, duration for MP4) only and not visually inspected for embedded text/anomalies.
- **Unperformed checks:** Audio transcription / OCR across the 83 uninspected media files (potential hidden text or instruction-like content inside uninspected images/videos is unverified).
- **Input integrity:** `dataset/` was accessed strictly read-only (`mode=ro` for SQLite); zero files under `dataset/` were modified.
