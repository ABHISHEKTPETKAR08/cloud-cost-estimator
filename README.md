# Cloud Cost Estimator

Two tools in one project:

1. **Bill Planner for AWS** (new, `server/` + `web/`): a website where anyone describes what they'll run on AWS and for how long, and gets the bill AWS would send, month by month. Prices come live from AWS's own public price files, so no AWS account or sign-up is needed. The visitor's location picks the nearest region, the currency and the local tax. Every estimate can be saved as a PDF report on the visitor's computer. Ready to deploy on Vercel.
2. **Budget forecaster** (`app.py`, Streamlit): forecasts when a cloud budget will break across AWS, Azure and Google Cloud, with On-Demand vs Reserved and serverless vs provisioned comparisons and stakeholder reports.

---

## Quick start

```bash
pip install -r requirements.txt                 # the website only
uvicorn server.main:app --port 8000             # Bill Planner at http://localhost:8000  (API docs: /api/docs)

pip install -r requirements-dev.txt             # everything: website, forecaster, tests
streamlit run app.py                            # Budget forecaster at http://localhost:8501
python cli.py --scenario scenarios/startup_new_account.json --out reports --name sample_report
pytest -q                                       # 105 tests, no network needed
```

The Bill Planner needs outbound HTTPS to `b0.p.awsstatic.com`, `pricing.us-east-1.amazonaws.com` and `open.er-api.com` for live prices. Without it, the site still works on saved prices and says so on the page.

## Project structure

```
cloud-cost-estimator/
├── server/main.py               Bill Planner web server (FastAPI): page, JSON API, PDF download
├── server/report.py             PDF report (fpdf2); server/fonts holds IBM Plex as TrueType
├── web/                         Bill Planner page: index.html, styles.css, app.js, fonts/ (no framework, no build step)
├── estimator/aws_live/
│   ├── feeds.py                 Downloads and parses AWS's public price files; cache and fallback
│   ├── billing.py               Month-by-month bill: hours, proration, free usage, credits, tax, currency
│   ├── location.py              Time zone -> country, currency and tax defaults
│   └── regions.py               34 AWS regions with coordinates; nearest-region search
├── data/
│   ├── aws_saved_prices.json    Fallback snapshot of AWS prices + exchange rates (used only when AWS can't be reached)
│   ├── timezones.json           IANA time zones -> country and coordinates (built by scripts/build_timezones.py)
│   ├── cache/                   Downloaded price files (created at runtime, safe to delete)
│   └── pricing/                 Forecaster datasets: aws.json, azure.json, gcp.json
├── estimator/                   Forecaster engine: pricing, calculator, comparisons, multicloud, forecast, report
├── app.py, cli.py               Forecaster UI and command line
├── scenarios/, reports/         Forecaster example inputs and a sample report
├── docs/UAT.md                  User acceptance scenarios for the Bill Planner
├── pyproject.toml, uv.lock      What Vercel installs and runs (website only, exact versions)
├── .vercelignore                Files kept out of the Vercel upload (forecaster, tests, samples)
├── requirements*.txt            pip installs: website / + forecaster / + tests
└── tests/                       105 tests (55 for the Bill Planner)
```

---

## Bill Planner for AWS

### What a visitor does

1. **Where you are.** The page reads the browser's time zone (no permission prompt) and suggests the closest AWS region the visitor can use straight away, their currency and their local tax. "Use my exact location" asks the browser for coordinates and re-ranks regions by distance. Everything can be changed by hand.
2. **How long.** A start and end date, or a shortcut (1 week, 30 days, 3/6/12 months).
3. **What you'll run.** Any mix of virtual servers (EC2 + disk), databases (RDS MySQL/PostgreSQL), file storage (S3), functions (Lambda) and data sent to users. Servers and databases can run always, during working hours (10 h, Mon to Fri) or on custom hours.
4. **Your AWS account.** A new account gets sign-up credits taken off the first bills.

The receipt on the right updates as they type. Below it is the itemised bill for each calendar month, the same setup priced in nearby regions, and where every price came from.

### Saving and sharing an estimate

- **Download PDF report** (on the receipt and above the itemised bill) saves a PDF straight to the visitor's downloads folder, named like `aws-estimate-ap-south-1-2026-12-05-to-2027-03-04.pdf`. It is built on the server (`server/report.py`), so it looks the same in every browser: the total, what was priced, a month-by-month summary, every line of every monthly bill, nearby regions, where each price came from, how the estimate was worked out, and a link back to the estimate online.
- **Copy link** shares the estimate. The whole form is stored in the link itself; nothing is saved on the server, and the visitor's coordinates are left out. Whoever opens the link sees the same estimate, with a note that it was shared with them and the same PDF button.
- **Print** prints the itemised bill; **Download as JSON** saves the raw request and quote.

Browsers only save files when the visitor clicks something, so the PDF is one click rather than automatic. A page that downloads files on its own is blocked or questioned by Chrome and Safari.

### Where prices come from

| Service | Source file | What's read |
|---|---|---|
| EC2 | `b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/{region}/{Linux,Windows}/index.json` | On-Demand hourly rate, vCPU, memory |
| EBS | `.../ec2/USD/current/ebs.json` | gp3 / gp2 per GB-month |
| S3 | `.../s3/USD/current/s3.json` | Standard tiers (50 TB / 450 TB / over 500 TB), Standard-IA |
| Lambda | `.../lambda/USD/current/lambda.json` | per request, per GB-second (x86 and Arm) |
| RDS | `.../rds/USD/current/rds-{mysql,postgresql}-ondemand.json`, `rds-storage.json` | Single-AZ and Multi-AZ hourly rates, storage per GB-month |
| Data transfer | AWS Price List Bulk API, `AWSDataTransfer/current/{region}/index.json` | tiers for data out to the internet |
| Region names | `b0.p.awsstatic.com/locations/1.0/aws/current/locations.json` | region code -> pricing name |
| Exchange rates | `open.er-api.com/v6/latest/USD` (attribution shown on the page) | USD -> local currency, daily |

These are the files AWS's own pricing pages load. Each carries a publication date, which the page shows.

**When AWS can't be reached**, each service falls back on its own, in this order: a copy downloaded in the last 12 hours, an older downloaded copy, then the saved snapshot in `data/aws_saved_prices.json`. A region without a saved snapshot uses US East (N. Virginia) prices as a stand-in, labelled as such. The page header says whether prices are live, mixed or saved, and offers "Check again". Every parsed price is checked against a sanity range, so a format change at AWS falls back instead of producing nonsense.

### How the bill is calculated

AWS bills per calendar month, so a stay from 10 Dec to 28 Feb produces three bills (22, 31 and 28 days). For each month:

| Line | Formula |
|---|---|
| Servers, databases | hours = count × hours per day × active days × (days per week ÷ 7); cost = hours × hourly rate |
| Disks, database storage | GB-months = GB × count × (active days ÷ days in month); billed even while the server is stopped |
| S3 | GB-months across all buckets of a class, priced on S3's volume tiers |
| Lambda | requests and GB-seconds (requests × seconds × memory GB), minus the monthly free 1M requests and 400,000 GB-seconds |
| Data transfer out | GB minus the free 100 GB a month, then AWS's tiers |

Then: **subtotal** → minus **sign-up credits** (new accounts: $100 by default, up to $200; applied to the earliest bills, only within the first 12 months) → plus **tax** on what is left → **bill for the month**. Amounts are converted from US dollars at the day's exchange rate. In a part-month, monthly usage (requests, GB stored, GB sent) is scaled by the active days; the free allowances are not, because AWS grants them per calendar month.

### Location and privacy

The time zone gives a country and a reference city (from the IANA time zone database); the nearest regions are found by great-circle distance. Opt-in regions (those that must be switched on in an AWS account first) are listed but not recommended by default. Coordinates are only used if the visitor presses "Use my exact location", are rounded to about 100 m, are never stored on the server, and are left out of shared links. Tax defaults are standard national rates (for example 18% GST in India, 19% VAT in Germany, 0% plus a note about state sales tax in the US); visitors can change them.

### Known limits

- On-Demand prices only. Savings Plans, Reserved Instances and Spot are covered by the forecaster, not yet by the Bill Planner.
- One region per estimate; data transfer between regions or availability zones isn't priced.
- AWS converts currencies at its own rate, and tax depends on the billing entity and address on the account, so the local-currency total is a close estimate rather than an exact figure.
- Sign-up credits are counted from the first month of the estimate.

### Deploying to Vercel

The repository is ready for Vercel's zero-configuration FastAPI support:

- `pyproject.toml` names the app (`[tool.vercel] entrypoint = "server.main:app"`) and lists only the website's dependencies; `uv.lock` pins exact versions. Without the entrypoint line, Vercel would pick up `app.py`, which is the Streamlit forecaster.
- `.vercelignore` keeps the forecaster, tests and samples out of the upload (about 40 files, 1.4 MB; installed dependencies about 60 MB, well under Vercel's 500 MB function limit).
- The page's `/static` files are served from Vercel's CDN; the API and PDF run as one Vercel Function.
- On Vercel only the temp folder is writable, so downloaded AWS price files are cached in `/tmp/aws-bill-planner-cache` (set `PRICE_CACHE_DIR` to change it). A warm function reuses its cache; a cold one downloads AWS's files again, which takes a few seconds on the first request.

**From your computer** (needs Node.js, which provides `npx`):

```bash
cd cloud-cost-estimator
npx vercel@latest login          # free Hobby account is enough
npx vercel@latest --prod         # accept the defaults; prints your https://<name>.vercel.app address
```

To try it without an account first: `npx vercel@latest deploy --temporary`. This builds on your computer (so it also needs Python 3.12), goes live straight away, and prints a claim link. The site expires unless you claim it, and anyone with the claim link can take the project, so keep it private.

**From GitHub:** push this folder to a repository, then import it at vercel.com/new. Vercel detects FastAPI and redeploys on every push.

After deploying, open the site and check the top of the page says "Live AWS prices". If it says AWS couldn't be reached, open the deployment's Runtime Logs in the Vercel dashboard.

### Adding Azure or Google Cloud

Add a feed module next to `estimator/aws_live/feeds.py` that returns the same `PriceBook` shape (Azure: the public Retail Prices API at `prices.azure.com/api/retail/prices`; Google Cloud: the Cloud Billing Catalog API), add its regions with coordinates, and register a provider switch in `server/main.py`. `billing.py` and the page work unchanged as long as the line types stay the same.

---

## ★ The budget forecaster: how it works

1. **Possible futures.** 400 traffic paths are simulated. Each picks its own monthly growth rate from a triangular distribution (your *low / expected / high* guesses), plus random month-to-month swings (*volatility*). Month 1 is today. All clouds use the **same** paths, so they are compared fairly.
2. **Usage per month.** Traffic scales file storage, data transfer and serverless requests. Servers are added when traffic outgrows the fleet (today's servers are assumed to absorb +20% first). Databases stay as configured.
3. **Cost per month.** Each month is priced by the same engine as the single-month estimate, using the free-tier plan in force *that month*. Trials end (Azure's 12-month free account becomes always-free in month 13), and sign-up credits are drawn down path by path until used up or expired.
4. **Fast and exact enough.** Cost only ever rises with traffic, so each month is priced on a grid of 41 traffic levels and every path is interpolated from that grid. That takes about 1,000 estimates per cloud instead of hundreds of thousands, and the forecast runs in a fraction of a second.
5. **Outputs.**
   - **P10 / P50 / P90** per month: the shaded band holds 8 in 10 futures.
   - **Chance within budget:** the share of futures where *every* month stays within budget.
   - **Decision points**, dated on the expected (P50) path:

| Decision point | Trigger |
|---|---|
| Sign-up credits used up / expire | Credit balance reaches zero, or its validity period ends |
| Free trial allowances end | The free-tier plan changes (e.g. Azure month 13) |
| Traffic outgrows N servers | Expected server count rises above today's |
| Commit for 1 year | A 1-yr commitment becomes cheaper than On-Demand at that month's usage |
| Serverless break-even crossed | Serverless and servers swap places as the cheaper option |
| Overspend risk begins | P90 cost exceeds the budget (1-in-10 chance) |
| 80% budget alert likely | Expected cost reaches 80% of budget |
| Expected to exceed budget | Expected cost exceeds budget |

### Account situations

| Situation | AWS | Azure | Google Cloud |
|---|---|---|---|
| **Brand-new account** | Always Free + $100 credit (6 months) | 12-month free services + $200 credit (30 days) | Always Free + $300 credit (90 days) |
| **Existing account** | Always Free | Always-free services | Always Free |
| **Ignore free tiers** | nothing free | nothing free | nothing free |

---

## Multi-cloud comparison

The workload you enter is matched to equivalent services on each cloud:

| What you need | AWS | Azure | Google Cloud |
|---|---|---|---|
| Virtual servers | EC2 T3 | B-series VMs | E2 (and N2) |
| Server disks | EBS gp3 | Standard SSD | Balanced Persistent Disk |
| File storage | S3 | Blob Storage | Cloud Storage |
| Managed MySQL | RDS | Azure Database for MySQL (Burstable) | Cloud SQL (Enterprise) |
| Serverless | Lambda (+ API Gateway) | Functions Flex Consumption | Cloud Run functions |

**Matching rules**, kept simple enough to explain to anyone:
- **Servers and databases:** the cheapest size with *at least the same memory*.
- **Storage:** the same access pattern (hot / infrequent / cold / archive). If a cloud lacks one, it uses the next *warmer* class, never a colder and riskier one.
- **Commitments:** the same term where offered, otherwise the next shorter term, otherwise On-Demand.

### Pricing mechanics unique to each cloud (all modelled)

- **Google Cloud sustained-use discounts:** N2 machines get cheaper automatically as they run longer in a month. Each quarter of the month is billed at 100%, then 1−⅔d, 1−⁴⁄₃d and 1−2d of the base price, which averages out to the full discount *d* (20% for N2) for a whole month. E2 machines get none.
- **Google Cloud network tiers:** the default Premium tier gives only 1 GB free egress. The tool recommends the Standard tier (200 GB free, $0.085/GB) when it saves money.
- **Azure Functions Flex Consumption:** memory is billed in fixed instance sizes (512 / 2048 / 4096 MB). HTTP triggers are built in.
- **Cloud Run functions:** CPU is billed separately (vCPU-seconds) on top of memory. vCPU comes from memory size, using Google's default table.
- **Commitments that don't exist:** Azure Burstable MySQL and Google's shared-core Cloud SQL have no commitment discount, so the tool falls back to On-Demand and says so.

---

## Pricing formula assumptions

### The core pipeline (every line item)

```
usage            = what you consume this month (hours, GB, requests)
free_applied     = min(usage, free allowance for the plan in force)
billable         = usage − free_applied
cost             = billable × rate            (or a tiered schedule for storage and egress)
monthly total    = Σ cost of all line items
```

The free tier is **always subtracted before any price is applied**. Each line also keeps a `list_cost` (cost with no free tier), so the report can show what the free tier saved.

| Resource | Formula |
|---|---|
| **Servers, On-Demand** | `(count × hours − free hours) × hourly rate × sustained-use factor` |
| **Servers, committed** | `count × 730 × effective hourly rate`: a commitment bills every hour, and free hours don't apply |
| **Server disks** | `(GB − free GB) × price per GB` |
| **Object storage** | `tiered(GB − free GB)` using the class's volume tiers |
| **Database instances** | as servers, × 2 for high availability |
| **Database storage** | `(GB × instances × [2 if HA] − free GB) × price per GB` |
| **Data transfer out** | `tiered(GB − free GB)` using the cloud's egress schedule |
| **Serverless** | `(requests − free)/1M × request price + (GB-s − free) × GB-s price + (vCPU-s − free) × vCPU-s price [+ gateway]` |

### Break-even formulas

```
commitment break-even utilisation = committed effective hourly ÷ on-demand hourly
commitment break-even hours       = utilisation × 730
serverless break-even requests    = bisection search for serverless_cost(requests) = server_cost
```

### General assumptions

- Regions: **AWS us-east-1, Azure East US, Google Cloud us-central1**. Linux, list prices in USD, snapshot **December 2026**.
- **730 hours per month.** Excluded: taxes, support plans, savings plans, storage request charges, snapshots, load balancers, NAT, monitoring and cross-zone traffic.
- **AWS:** the legacy 12-month free tier applied only to accounts opened before 15 Jul 2025, so by December 2026 every such account is past its first year. New accounts get credits instead.
- **Azure:** the B2s 1-yr reservation rate is published. Other B-series sizes and 3-yr terms use the same ratios (1-yr ×0.584, 3-yr ×0.38), which match published Bsv2 rates. Blob storage rates come from Azure's published guides, not its price API. Burstable MySQL can't run high availability, so HA is shown as 2× the burstable rate and the real cost will be higher.
- **Google Cloud:** Commitments are resource-based CUDs: 37% / 55% off on Compute Engine, 25% / 52% on dedicated-core Cloud SQL. The free e2-micro covers one VM for a full month. The free 30 GB of disk is HDD-only, so it isn't applied to Balanced disks.
- **Forecast:** growth applies to traffic-driven usage only; the database stays fixed. The band is statistical, not a guarantee.
- **Prices change.** Confirm against each provider's pricing pages (listed in each JSON's `meta.sources`) before committing to spend.

---

## Budget alerts and recommendations

**Status:** under 80% of budget is *Within budget* ✓, 80–99% is *Approaching budget* !, and 100% or more is *Over budget* ✕. Alert thresholds (50% actual, 80% actual, 100% forecasted, 100% actual) are given for each cloud's own budgeting tool (AWS Budgets, Azure Cost Management, Cloud Billing budgets). The forecast also dates when each alert is likely to fire.

**Recommendation rules** use each cloud's own product names:

| Trigger | Recommendation |
|---|---|
| Estimate > budget | Flag the overspend |
| On-Demand and hours ≥ break-even | Commit for 1 or 3 years (Reserved Instances / Reserved VM Instances / CUDs) |
| Committed and hours < break-even | Warn that the commitment costs more than On-Demand |
| Serverless < 80% of server cost | Consider serverless |
| Hot storage ≥ 100 GB | Lifecycle rule to an infrequent-access class |
| Google Cloud egress | Switch to the Standard network tier |
| Egress cost ≥ $5 | Use a CDN (CloudFront includes 1 TB/month free) |
| Time-limited free tier | Show the bill after the trial ends |
| Credit balance | Months of runway the credits cover |
| Single-zone database | Reliability trade-off: cost of high availability |

---

## Architecture recommendations

1. **Forecast before you commit.** Use the decision timeline to time 1- or 3-year commitments. Commit only to the baseline you'll keep all year, and keep growth On-Demand.
2. **Pick the cloud for the whole journey, not month 1.** Sign-up credits and trials make clouds look cheap early. Compare the 24-month total, not the first bill.
3. **Match the compute model to the traffic shape.** Spiky or low traffic suits serverless; steady, high traffic suits committed servers. Revisit at the serverless break-even point in the timeline.
4. **Tier your storage.** Keep hot data in standard storage and move older objects to infrequent/cold classes with lifecycle rules.
5. **Cut egress.** Cache with a CDN. On Google Cloud, consider the Standard network tier for cost-sensitive traffic.
6. **Use high availability for production databases only.** It roughly doubles database cost.
7. **Put guardrails in place on day one.** Set budget alerts at the thresholds above, turn on anomaly detection, and tag every resource with project, environment and owner.

---

## Updating prices or adding a cloud

- Edit `data/pricing/<cloud>.json` and run `pytest`. The loader validates structure, and the tests catch formula regressions.
- To add a cloud, copy an existing file and give it a new `meta.key`. Every instance needs `memory_gib` (used for matching), every storage class needs an `access` level, and every plan referenced by `account_profiles` must exist. The app and CLI pick up the new file automatically.
- Tiered prices use `{"size_gb": N, "price": P}` blocks ending with `"size_gb": null`.

## Acceptance criteria → where they're met

| Criterion | Evidence |
|---|---|
| Free-tier deductions applied before billed totals | `calculator.apply_free_tier` runs before every price. The report shows usage → free → billable → cost per line, and the forecast switches plans month by month. Tests cover egress, shared server hours, Multi-AZ exclusion, Google's free e2-micro, and Azure's trial ending in month 13 |
| Clear On-Demand vs Reserved comparison | "On-Demand vs Committed" tab and report section with monthly, annual, saving and break-even hours. The forecast also dates the month a commitment starts paying off |
| Easy for non-technical stakeholders | Headline answers first (chance within budget, month the budget breaks, decision timeline in plain English), a traffic-light status, and a printable HTML report |
| Downloadable report with budget alerts | Report tab: HTML, Markdown, line-item CSV, forecast CSV and JSON. Samples are in `reports/` |
