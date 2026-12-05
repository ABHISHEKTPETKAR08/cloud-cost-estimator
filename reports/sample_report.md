# Cloud Cost Estimate: Startup web app - launching on a new account

*Generated 2026-12-04 · AWS us-east-1 (US East, N. Virginia) · prices as of 2026-12 · free tier: Always Free (any account)*

## Summary

| | |
|---|---|
| **Estimated monthly cost (today)** | **$76.64** |
| Estimated annual cost at today's usage | $919.73 |
| Monthly budget | $150.00 |
| Budget status | ✓ Within budget: Estimate uses 51% of the budget; $73.36 headroom left. |
| Saved by free tier | $9.00 / month |
| Chance of staying within budget for 24 months | **10%** |
| Expected spend over 24 months | $3,859 (likely $2,503–$5,601) |

## Budget forecast

Assumes traffic grows 6%/month (range 1% to 12%), with ±10% month-to-month swings, across 400 simulated futures. Account: brand-new account (free trials + sign-up credits).

### Decision timeline

- **Month 1: Commit to your virtual servers for 1 year.** From here a 1-yr Reserved Instance saves about $6.42/month (42%). Commit only to the baseline you will keep all year.
- **Month 1: Commit to your databases for 1 year.** From here a 1-yr Reserved Instance saves about $3.65/month (29%). Commit only to the baseline you will keep all year.
- **Month 3: Sign-up credits used up.** The $100 credit covers the bill until month 2. From month 3 you pay the full amount, about $82.74/month.
- **Month 5: Traffic outgrows 2 servers.** Add server #3. On the expected path you will run about 7 servers by month 24.
- **Month 9: Overspend risk begins.** From here at least 1 in 10 simulated futures go over the $150 budget.
- **Month 10: 80% budget alert likely to fire.** Expected cost reaches $120.97 (81% of budget).
- **Month 14: Expected to exceed budget.** Expected cost $153.89 vs $150 budget. Raise the budget or act on the savings in the recommendations.

### Month by month

| Month | Free-tier plan | Low (P10) | Expected (P50) | High (P90) | Servers | Chance under budget |
|---:|---|---:|---:|---:|---:|---:|
| 1 | Always Free (any account) | $0.00 | $0.00 | $0.00 | 2 | 100% |
| 2 | Always Free (any account) | $49.91 | $55.95 | $73.64 | 2 | 100% |
| 3 | Always Free (any account) | $75.72 | $82.74 | $101.06 | 2 | 100% |
| 4 | Always Free (any account) | $76.80 | $85.26 | $105.86 | 2 | 100% |
| 5 | Always Free (any account) | $81.19 | $99.83 | $111.72 | 3 | 100% |
| 6 | Always Free (any account) | $82.27 | $103.62 | $117.09 | 3 | 100% |
| 7 | Always Free (any account) | $84.71 | $106.57 | $122.43 | 3 | 100% |
| 8 | Always Free (any account) | $97.06 | $112.29 | $140.61 | 3 | 98% |
| 9 | Always Free (any account) | $97.98 | $116.19 | $152.21 | 3 | 88% |
| 10 | Always Free (any account) | $99.84 | $120.97 | $159.64 | 3 | 83% |
| 11 | Always Free (any account) | $103.70 | $136.93 | $178.60 | 4 | 70% |
| 12 | Always Free (any account) | $103.58 | $140.84 | $191.49 | 4 | 61% |
| 13 | Always Free (any account) | $106.99 | $148.59 | $214.14 | 4 | 52% |
| 14 | Always Free (any account) | $107.86 | $153.89 | $224.91 | 4 | 44% |
| 15 | Always Free (any account) | $111.25 | $162.94 | $252.92 | 4 | 38% |
| 16 | Always Free (any account) | $115.68 | $180.04 | $264.20 | 5 | 32% |
| 17 | Always Free (any account) | $115.54 | $187.77 | $292.29 | 5 | 30% |
| 18 | Always Free (any account) | $119.33 | $195.52 | $312.92 | 5 | 27% |
| 19 | Always Free (any account) | $120.33 | $210.96 | $344.49 | 5 | 22% |
| 20 | Always Free (any account) | $123.88 | $220.70 | $376.59 | 6 | 19% |
| 21 | Always Free (any account) | $139.30 | $232.68 | $410.78 | 6 | 18% |
| 22 | Always Free (any account) | $138.82 | $249.98 | $445.95 | 7 | 16% |
| 23 | Always Free (any account) | $139.80 | $263.47 | $507.81 | 7 | 15% |
| 24 | Always Free (any account) | $145.24 | $274.68 | $530.85 | 7 | 11% |

## Which cloud is cheapest?

Cheapest cloud changes over time: AWS for month 1, then Google Cloud for months 2–3, then Azure for months 4–24.

| Cloud | Servers | Database | Month 1 | Month 24 | 24-month expected total | Chance within budget |
|---|---|---|---:|---:|---:|---:|
| Azure | 2 x B1s | B1ms | $0.00 | $258.70 | $3,332 | 12% |
| AWS | 2 x t3.micro | db.t3.micro | $0.00 | $274.68 | $3,859 | 10% |
| Google Cloud | 2 x e2-micro | db-g1-small | $0.00 | $324.12 | $4,559 | 1% |

## Cost by category (today)

| Category | Monthly cost | Share |
|---|---:|---:|
| Compute | $19.98 | 26% |
| Storage | $11.50 | 15% |
| Database | $18.16 | 24% |
| Networking | $27.00 | 35% |

## Line-by-line breakdown

Free-tier allowances are subtracted from usage first; only the billable remainder is priced.

| Category | Item | Usage | Free tier | Billable | Rate | Monthly cost |
|---|---|---:|---:|---:|---|---:|
| Compute | t3.micro (On-Demand) | 1,460 instance-hours | 0 | 1,460 | $0.0104/h | $15.18 |
| Compute | Block storage (EBS gp3) | 60 GB-month | 0 | 60 | $0.08/GB-month | $4.80 |
| Storage | S3 Standard (frequent access) | 500 GB-month | 0 | 500 | tiered from $0.023/GB-month | $11.50 |
| Database | db.t3.micro (On-Demand) | 730 instance-hours | 0 | 730 | $0.017/h | $12.41 |
| Database | Database storage | 50 GB-month | 0 | 50 | $0.115/GB-month | $5.75 |
| Networking | Data transfer out to internet | 400 GB | 100 | 300 | tiered from $0.09/GB | $27.00 |
| **Total** | | | | | | **$76.64** |

## On-Demand vs committed (Reserved Instances)

| Pricing model | Monthly | Annual | Saving vs On-Demand | Note |
|---|---:|---:|---:|---|
| On-Demand | $76.64 | $919.73 | $0.00 (0%) |  |
| 1-yr Reserved | $66.57 | $798.84 | $10.07 (13%) |  |
| 3-yr Reserved | $63.65 | $763.80 | $12.99 (17%) | database stays 1-yr Reserved (term not offered) |

| Resource | Model | Rate/h | Monthly | Break-even (hours/month) |
|---|---|---:|---:|---:|
| Virtual servers | On-Demand | $0.0104 | $15.18 | – |
| Virtual servers | 1-yr Reserved | $0.006 | $8.76 | 421 h (58%) |
| Virtual servers | 3-yr Reserved | $0.004 | $5.84 | 281 h (38%) |
| Databases | On-Demand | $0.017 | $12.41 | – |
| Databases | 1-yr Reserved | $0.012 | $8.76 | 515 h (71%) |
| Databases | 3-yr Reserved | n/a | n/a | not offered |

## Serverless vs provisioned servers

Workload: 5,000,000 requests/month, 120 ms average, 512 MB memory.

| Option | Monthly cost |
|---|---:|
| Serverless (AWS Lambda + Amazon API Gateway (HTTP API)) | $5.80 |
| Provisioned servers, On-Demand | $15.18 |
| Provisioned servers, 1-yr commitment | $8.76 |

**Serverless** is cheaper by $9.38/month at this traffic. Break-even: about 10M requests/month vs On-Demand servers (7.1M vs committed). Below that, serverless wins.

## Budget alerts (set in AWS Budgets)

| Alert at | Amount | Type | Would today's estimate trigger it? | Action |
|---:|---:|---|---|---|
| 50% | $75.00 | Actual | Yes | Informational email to the owning team. |
| 80% | $120.00 | Actual | No | Notify the team lead and finance; review the largest line items. |
| 100% | $150.00 | Forecasted | No | Early warning before the bill lands; pause non-essential resources. |
| 100% | $150.00 | Actual | No | Escalate to the budget owner; approve overspend or cut usage. |

## Recommendations

1. **[High] Commit to your virtual servers (Reserved Instances)** *(saves ~$6.42/month)* - They run 730 h/month, above the 421 h break-even. A 1-yr commitment saves $6.42/month (42%); 3-yr Reserved saves $9.34/month. Only commit for resources you are confident will run all year.
2. **[High] Commit to your databases (Reserved Instances)** *(saves ~$3.65/month)* - They run 730 h/month, above the 515 h break-even. A 1-yr commitment saves $3.65/month (29%); 1-yr Reserved saves $3.65/month. Only commit for resources you are confident will run all year.
3. **[Medium] Serve downloads through a CDN (CloudFront)** *(saves ~$27.00/month)* - Data transfer out costs $27.00/month. CloudFront includes 1 TB/month of free transfer out and caches content closer to users; savings of up to $27.00/month.
4. **[Medium] Serverless could be cheaper at this traffic level** *(saves ~$9.38/month)* - At 5,000,000 requests/month, AWS Lambda + Amazon API Gateway (HTTP API) costs about $5.80 vs $15.18 for always-on servers. Worth it for spiky or low traffic, if the app fits short, stateless requests.
5. **[Medium] Move cold files to a cheaper storage class** *(saves ~$2.62/month)* - Add a lifecycle rule that moves objects untouched for 30+ days to S3 Standard-Infrequent Access. If half your 500 GB is rarely read, that saves about $2.62/month. (Cheaper classes charge to read data back, so keep hot data where it is.)
6. **[Low] Use your promotional credits wisely** - A $100.00 credit balance covers about 1.3 month(s) of this bill. Sign-up credits expire, so track the balance in the billing console.
7. **[Low] Production databases: consider Multi-AZ** *(adds ~$18.16/month)* - A standby copy in another zone gives automatic failover. It roughly doubles database cost (about +$18.16/month at list price) - a reliability choice, not a saving.

### Cost guardrails

- Create a budget in AWS Budgets with the alert thresholds above, sent to email and a team chat channel.
- Turn on AWS Cost Anomaly Detection so unusual spikes are flagged within a day.
- Tag every resource with project, environment and owner (cost allocation tags) so costs can be traced.
- Review this estimate monthly against the actual bill and update usage inputs.

## Assumptions

- Published list prices for us-east-1, Linux, shared tenancy. Taxes, support plans and Savings Plans are excluded.
- Reserved rates are 'effective hourly' (upfront amortised over the term). EC2 T3 1-yr is about 42% and 3-yr about 62% below On-Demand.
- The legacy 12-month free tier only applied to accounts opened before 15 Jul 2025; by December 2026 every such account is past its first year.
- 730 hours per month. Commitments are billed for every hour of the term.
- Free-tier hours apply only to On-Demand usage of eligible instance types.
- Forecast: traffic drives file storage, data transfer and serverless requests. Servers are added when traffic outgrows the fleet (today's servers absorb +20%); databases stay as configured.
- Forecast band: 80% of simulated futures fall between the low (P10) and high (P90) lines.
- Cross-cloud matching: the cheapest size with at least the same memory; storage with the same access pattern; the same commitment term where offered.
