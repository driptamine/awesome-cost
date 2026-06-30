# CommonCrawl Infrastructure Cost Analysis

**Region:** AWS us-east-1 (where CC S3 data lives)
**Data sourced from:** CommonCrawl (free, publicly hosted on S3 via `s3://commoncrawl/`)
**Last updated:** June 2026

---

## Pricing Reference

| Resource | On-Demand (hr) | Spot (hr) | On-Demand (mo) | Spot (mo) |
|---|---|---|---|---|
| `r6i.2xlarge` (8 vCPU, 64 GB) | $0.504 | ~$0.17 | ~$368 | ~$124 |
| `r6i.4xlarge` (16 vCPU, 128 GB) | $1.008 | ~$0.33 | ~$736 | ~$240 |
| `r6i.8xlarge` (32 vCPU, 256 GB) | $2.016 | ~$0.66 | ~$1,472 | ~$480 |
| `r6i.12xlarge` (48 vCPU, 384 GB) | $3.024 | ~$1.00 | ~$2,207 | ~$730 |
| `r6i.16xlarge` (64 vCPU, 512 GB) | $4.032 | ~$1.32 | ~$2,943 | ~$960 |
| `i4i.4xlarge` (16 vCPU, 128 GB, 3.75 TB NVMe) | $1.008 | ~$0.33 | ~$736 | ~$240 |
| `i4i.8xlarge` (32 vCPU, 256 GB, 7.5 TB NVMe) | $2.016 | ~$0.66 | ~$1,472 | ~$480 |

| Storage | Price |
|---|---|
| EBS gp3 | $0.08/GB-month |
| Instance store (NVMe) | Included in EC2 price |
| S3 Standard | $0.023/GB-month |
| S3 Egress (first 10 TB/mo) | $0.09/GB |
| S3 Egress (next 40 TB/mo) | $0.085/GB |
| Data transfer EC2 ↔ S3 (same region) | $0.00 (free) |

---

## CommonCrawl Data Sizing (per crawl)

| Format | Compressed | Uncompressed | Files | Notes |
|---|---|---|---|---|
| WARC (raw HTTP) | ~87 TiB | ~421 TiB | 100,000 | Full HTML + headers + binaries |
| WAT (metadata) | ~17 TiB | ~85 TiB | 100,000 | HTTP headers + metadata only |
| WET (extracted text) | ~7 TiB | ~35 TiB | 100,000 | Plaintext, no HTML tags |
| Columnar URL index (Parquet) | ~215 GB | ~1 TB | 900 | URLs, domains, status, timestamps |

> A crawl = ~2.3–3 billion pages from ~40–50 million domains.

---

## Elasticsearch Sizing Guidelines

| Metric | Rule of thumb |
|---|---|
| Heap per node | 50% of RAM (max 32 GB heap) |
| Data per heap GB (search workload) | ~5–10 GB of raw text |
| Inverted index overhead | 1x–2x source text size |
| Replication factor | 1 (for spot resilience use 2) |
| Storage per node (EBS gp3) | Max 4 TB recommended |
| Hot/warm tier ratio | Hot: 20% of data, Warm: 80% |

---

## Scenario A: Single Crawl — MVP (~3B pages)

**Goal:** Index one CC crawl's WET text (~7 TB compressed) in ES + URL metadata in ClickHouse.

### Elasticsearch Cluster

| Item | Config | Nodes | Compute Cost |
|---|---|---|---|
| **Instance** | `r6i.4xlarge` (16 vCPU, 128 GB, 64 GB heap) | 12 | |
| **Storage (EBS gp3)** | 1.5 TB per node (18 TB total) | | |
| **EBS cost** | 18 TB × $0.08 = **$1,440** | | |
| **On-demand** | | | **$8,832** |
| **Spot** | | | **$2,880** |

Data breakdown:
- WET text to index: ~7 TB compressed, ~35 TB uncompressed
- Inverted indexes: ~10–14 TB
- With 1 replica: ~20–28 TB raw storage needed
- At 1.5 TB per node: **12–18 nodes**

### ClickHouse Cluster (URL metadata only)

| Item | Config | Nodes | Cost |
|---|---|---|---|
| **Instance** | `r6i.2xlarge` (8 vCPU, 64 GB) | 3 | |
| **Storage (EBS gp3)** | 200 GB per node (600 GB total) | $48 | |
| **On-demand** | | | **$1,104** |
| **Spot** | | | **$372** |

- ~3B rows × ~50 bytes compressed = ~150 GB
- With 2x replication for spot resilience = ~300 GB

### Total: Scenario A

| Tier | On-Demand | Spot |
|---|---|---|
| ES (12× r6i.4xlarge + 18 TB EBS) | $8,832 + $1,440 = **$10,272** | $2,880 + $1,440 = **$4,320** |
| ClickHouse (3× r6i.2xlarge + 600 GB EBS) | $1,104 + $48 = **$1,152** | $372 + $48 = **$420** |
| **Monthly Total** | **~$11,424** | **~$4,740** |

> Cost per page indexed: **$0.0000016** (spot)

---

## Scenario B: Multiple Crawls — Growth (~30B pages, cumulative)

**Goal:** Index ~30B pages (multiple CC crawls, deduplicated) — ~70 TB compressed WET.

### Elasticsearch Cluster

| Item | Config | Nodes | Compute Cost |
|---|---|---|---|
| **Instance** | `r6i.8xlarge` (32 vCPU, 256 GB, 32 GB heap) | 32 | |
| **Storage (EBS gp3)** | 3 TB per node (96 TB total) | | |
| **EBS cost** | 96 TB × $0.08 = **$7,680** | | |
| **On-demand** | | | **$47,104** |
| **Spot** | | | **$15,360** |

Data breakdown:
- WET text: ~70 TB compressed, ~350 TB uncompressed
- Inverted indexes: ~100–150 TB
- With 1 replica: ~200–300 TB raw
- At 3 TB per node: **~65–100 nodes** (32 shown above with partial replica)

Actually at 30B pages with ~2 KB text each = ~60 TB text. Inverted index ~1.5× = ~90 TB. With 1 replica = ~180 TB. With 3 TB per node = **60 nodes**.

### ClickHouse Cluster (URL metadata only)

| Item | Config | Nodes | Cost |
|---|---|---|---|
| **Instance** | `r6i.2xlarge` (8 vCPU, 64 GB) | 5 | |
| **Storage (EBS gp3)** | 500 GB per node (2.5 TB total) | $200 | |
| **On-demand** | | | **$1,840** |
| **Spot** | | | **$620** |

- ~30B rows × ~50 bytes compressed = ~1.5 TB
- With 2x replication = ~3 TB

### Total: Scenario B

| Tier | On-Demand | Spot |
|---|---|---|
| ES (60× i4i.4xlarge, 3.75 TB NVMe each, no EBS) | $44,160 | **$14,400** |
| ClickHouse (5× r6i.2xlarge + 2.5 TB EBS) | $1,840 + $200 = **$2,040** | $620 + $200 = **$820** |
| **Monthly Total** | **~$46,200** | **~$15,220** |

> Using i4i with NVMe instance store eliminates EBS cost for ES = **35% savings**.

---

## Scenario C: Full CC Index — Web-Scale (~100B URLs)

**Goal:** Index all CommonCrawl data (cumulative ~100B pages) + full WET text for most recent crawls.

Using instance-store instances to avoid EBS costs at this scale:

### Elasticsearch Cluster

| Item | Config | Nodes | Compute Cost |
|---|---|---|---|
| **Instance** | `i4i.8xlarge` (32 vCPU, 256 GB RAM, 7.5 TB NVMe) | 60 | |
| **Storage** | 7.5 TB NVMe each (450 TB total) — **included** | $0 | |
| **On-demand** | | | **$88,320** |
| **Spot** | | | **$28,800** |

Data breakdown:
- Full text across recent crawls (~50B pages, ~300 TB raw text)
- Inverted indexes: ~450 TB
- With 1 replica: ~900 TB
- 60 nodes × 7.5 TB = 450 TB (stores ~225 TB of actual data with 2x replication via 2 shards per node)

### ClickHouse Cluster

| Item | Config | Nodes | Cost |
|---|---|---|---|
| **Instance** | `i4i.2xlarge` (8 vCPU, 64 GB, 1.875 TB NVMe) | 6 | |
| **Storage** | NVMe included | $0 | |
| **On-demand** | | | **$2,208** |
| **Spot** | | | **$720** |

- 100B URLs × ~50 bytes = ~5 TB compressed
- With 2x replication = ~10 TB
- 6 nodes × 1.875 TB = 11.25 TB — sufficient

### Total: Scenario C

| Tier | On-Demand | Spot |
|---|---|---|
| ES (60× i4i.8xlarge, NVMe included) | **$88,320** | **$28,800** |
| ClickHouse (6× i4i.2xlarge, NVMe included) | **$2,208** | **$720** |
| **Monthly Total** | **~$90,528** | **~$29,520** |

> Cost per page indexed: **$0.0000003** (spot)

---

## Architecture Diagram (spot-optimized)

```
                         ┌──────────────────────┐
                         │  Django App (Postgres)│ ← 1 × t4g.medium on-demand
                         │  websites/            │    ~$30/mo
                         └──────────┬───────────┘
                                    │
                    ┌───────────────┴──────────────────┐
                    │        Load Balancer              │
                    └───────┬──────────────────┬────────┘
                            │                  │
              ┌─────────────┴──────┐    ┌──────┴──────────────┐
              │  Elasticsearch     │    │  ClickHouse         │
              │  (spot fleet)      │    │  (spot fleet)       │
              │  ┌───┐ ┌───┐ ┌───┐ │    │  ┌───┐ ┌───┐ ┌───┐ │
              │  │ H │ │ H │ │ H │ │    │  │ C │ │ C │ │ C │ │
              │  └───┘ └───┘ └───┘ │    │  └───┘ └───┘ └───┘ │
              │  ┌───┐ ┌───┐ ┌───┐ │    └────────┬────────────┘
              │  │ W │ │ W │ │ W │ │             │
              │  └───┘ └───┘ └───┘ │             │
              └────────┬───────────┘             │
                       │                         │
              ┌────────┴─────────────────────────┴──────┐
              │              S3 (commoncrawl bucket)     │
              │  Columnar Parquet index (free to query)  │
              │  WET files (downloaded on demand)        │
              │  ES snapshots (hourly, for recovery)     │
              └─────────────────────────────────────────┘
```

---

## Spot Instance Survival Strategy

### For Elasticsearch

| Risk | Mitigation | Cost Impact |
|---|---|---|
| Node termination | S3 snapshots every 15 min via ES snapshot lifecycle | S3 storage for snapshots ~$50/TB-month |
| Cluster rebalancing | 3 hot nodes on-demand as anchor + rest on spot | ~$2,208/mo for 3 on-demand r6i.4xlarge |
| Full cluster loss | Cross-region S3 backup of index | 2× S3 storage cost |

### For ClickHouse

| Risk | Mitigation | Cost Impact |
|---|---|---|
| Node termination | S3-backed MergeTree — data survives in S3 | S3 storage included, no extra cost |
| Query disruption | 2 spare nodes in ASG ready to attach | Minimal (not running) |

### Recommended: Hybrid On-Demand + Spot (Scenario A)

```
3 × r6i.4xlarge on-demand (ES hot tier)   = $2,208/mo
9 × r6i.4xlarge spot     (ES warm tier)    = $2,160/mo
3 × r6i.2xlarge spot     (ClickHouse)      =   $372/mo
EBS + S3 storage                           = $1,500/mo
Total:                                       ~$6,240/mo
```

---

## Comparison Table

| Scenario | Pages | ES Nodes | CH Nodes | On-Demand | Spot | Hybrid |
|---|---|---|---|---|---|---|
| **A: Single crawl** | 3B | 12 i4i.4xlarge | 3 r6i.2xlarge | $11,424 | $4,740 | $6,240 |
| **B: Multi-crawl** | 30B | 60 i4i.4xlarge | 5 r6i.2xlarge | $46,200 | $15,220 | $18,500 |
| **C: Full CC** | 100B | 60 i4i.8xlarge | 6 i4i.2xlarge | $90,528 | $29,520 | $35,000 |

> Hybrid = ~20% on-demand (hot tier) + ~80% spot (warm tier) + S3 snapshots. Estimates include storage.

---

## Freshness Layer (if you need recent data)

CC data is 2–6 months stale. If you need fresh results, add this:

| Component | Config | Spot/mo |
|---|---|---|
| Crawler workers | 10 × t4g.medium spot | ~$200 |
| Proxy rotation | Residential proxy pool (200 GB/mo) | ~$2,000–4,000 |
| Fresh index | 2 × r6i.2xlarge spot (ES) | ~$250 |
| **Freshness total** | | **~$2,450–4,450/mo** |

---

## Key Takeaways

1. **CC data is free** — you only pay for compute and storage to index it
2. **Single crawl MVP** (~3B pages) is viable on spot for **~$5–6k/month**
3. **Instance store (i4i series)** eliminates EBS cost = ~30%+ savings at scale
4. **Hybrid on-demand/spot** is the sweet spot — a few hot nodes survive termination, warm nodes are cheap
5. **ClickHouse cost is negligible** (~5% of total) — the expense is ES for full-text search
6. **Brave/Google-scale** (100B+ pages with text) costs **~$19–35k/month** on hybrid spot
7. **Freshness** adds another ~$2–4k/month if you need real-time results
