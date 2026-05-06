# Sales Ice-Breaker Profile Aggregator — Project Notes

> Working notes for a tool that pulls public, profession-focused information about a prospect from multiple sources and produces a short, fact-grounded brief that a sales agent can use as an ice-breaker on first contact.

---

## 1. Problem & Goal

**Problem.** Sales agents spend 15–30 minutes per prospect manually researching across LinkedIn, news, podcasts, and personal sites — and most cold outreach still lands generic. When agents skip the research, reply rates stay low; when they do it thoroughly, throughput drops.

**Goal.** Given minimal input (name + company, or email, or a LinkedIn URL), produce a one-page brief in under 30 seconds containing:
- A snapshot of the prospect's current professional context.
- 3–5 *specific*, *recent*, *factual* talking points the agent can drop into a first email or call.
- Source citations next to every claim, so the agent can verify before using.

**Non-goals (explicitly out of scope).**
- Personal / private life information.
- Anything behind a login wall that requires impersonation.
- Lead scoring or ICP fit — this is a brief generator, not a ranking engine.
- Drafting the outbound message itself (we surface ammo; the agent writes the message).

---

## 2. User Flow

1. Sales agent opens the tool (web UI / CRM sidebar / CLI).
2. Pastes prospect info — minimum is **email**, **(name + company)**, or a **LinkedIn URL**.
3. Tool resolves identity, fans out to data sources in parallel.
4. Aggregator merges results, LLM produces the brief.
5. Agent sees brief in ~20–30s and copies talking points into outreach.

Edge cases to handle:
- **Common name (multiple matches):** show top candidates with disambiguators (company, photo, location).
- **Sparse digital footprint:** degrade gracefully — say "limited public info" rather than fabricate.
- **Stale data:** timestamp every fact; surface a "last updated" age.

---

## 3. Inputs & Outputs

### Input schema
```
{
  "email"?: string,
  "full_name"?: string,
  "company"?: string,
  "linkedin_url"?: string,
  "twitter_handle"?: string,
  "domain"?: string
}
```
At least one identifier is required. The more provided, the more reliable identity resolution becomes.

### Output schema (the "brief")
```
{
  "prospect": { name, current_role, current_company, location, photo_url },
  "career_snapshot": [ { role, company, dates } ],
  "recent_activity": [ { date, type, title, url, source } ],
  "achievements":    [ { title, year, source } ],
  "topics":          [ { topic, evidence_count } ],
  "ice_breakers":    [ { text, evidence: [ { claim, source_url } ] } ],
  "metadata": {
    "generated_at":  iso8601,
    "sources_hit":    [...],
    "sources_missed": [...],
    "confidence":    "high" | "medium" | "low"
  }
}
```

Renderable as Markdown, HTML, or PDF for paste into Salesforce / HubSpot / Outreach.

---

## 4. Data Sources

| Source              | What we pull                              | Access method                              | Cost / rate notes        |
|---------------------|-------------------------------------------|--------------------------------------------|--------------------------|
| LinkedIn            | Profile, work history, recent posts       | Proxycurl API (licensed) — no direct scrape| ~$0.10 / profile         |
| Twitter / X         | Bio, recent posts, pinned topics          | X API v2 (paid) or Nitter mirror (best-effort) | API: $100+/mo        |
| GitHub              | Public repos, languages, OSS activity     | GitHub REST API                            | Free, 5k req/hr authed   |
| Personal site / blog| Recent posts, "about" page                | HTTP fetch + readability extraction        | Free; respect robots.txt |
| Google News         | Press mentions                            | SerpAPI or NewsAPI                         | ~$0.005 / query          |
| Podcasts            | Guest appearances                         | ListenNotes API                            | ~$0.001 / lookup         |
| YouTube             | Talks, interviews                         | YouTube Data API                           | Free quota               |
| Conference sites    | Speaking history                          | Targeted scrapers (per-site)               | Free                     |
| Crunchbase          | Company funding, exec list                | Crunchbase API                             | Paid                     |
| Email enrichment    | Email → LinkedIn / handle / role          | Apollo / Clearbit / Hunter                 | $0.03–0.10 / lookup      |

**Source reliability tiers** — informs how much we trust / weight each source in the brief:
- **Tier A (canonical):** LinkedIn, GitHub, personal site, official podcast feeds.
- **Tier B (curated):**   News articles, conference programs, YouTube official channels.
- **Tier C (best-effort):** Twitter scrape, third-party aggregators.

---

## 5. System Architecture (logical view)

```
                   ┌──────────────────────────┐
                   │  Sales Agent             │
                   │  (browser / CRM / CLI)   │
                   └────────────┬─────────────┘
                                │  prospect input
                                ▼
                   ┌──────────────────────────┐
                   │     API Gateway          │
                   │  (auth, rate limit)      │
                   └────────────┬─────────────┘
                                ▼
                   ┌──────────────────────────┐
                   │  Identity Resolver       │
                   │  email→LinkedIn, etc.    │◄─────┐
                   └────────────┬─────────────┘      │
                                ▼                    │
                   ┌──────────────────────────┐      │
                   │      Orchestrator        │      │
                   │  (fan-out, timeouts,     │──────┤
                   │   partial-failure ok)    │      │     ┌─────────────────┐
                   └────┬───┬───┬───┬───┬─────┘      ├────►│  Cache Layer    │
                        │   │   │   │   │            │     │  (Redis/SQLite, │
                        ▼   ▼   ▼   ▼   ▼            │     │   TTL per src)  │
                   ┌────────────────────────┐        │     └─────────────────┘
                   │   Source Connectors    │        │
                   │  ┌──────────────────┐  │        │
                   │  │ LinkedIn         │──┼────────┘
                   │  │ Twitter / X      │──┼─┐
                   │  │ GitHub           │──┼─┤
                   │  │ News             │──┼─┤
                   │  │ Podcast          │──┼─┤
                   │  │ YouTube          │──┼─┤
                   │  │ Personal site    │──┼─┤
                   │  │ Enrichment APIs  │──┼─┤
                   │  └──────────────────┘  │ │
                   └──────────┬─────────────┘ │
                              ▼               │
                   ┌──────────────────────────┐│
                   │  Aggregator / Normalizer ││
                   │  (dedupe, recency score) ││
                   └──────────┬───────────────┘│
                              ▼                │
                   ┌──────────────────────────┐│
                   │  LLM Summarizer          ││
                   │  (Claude — grounded      ││
                   │   ice-breakers w/ cites) ││
                   └──────────┬───────────────┘│
                              ▼                │
                   ┌──────────────────────────┐│
                   │  Brief Renderer          ││
                   │  (Markdown / HTML / PDF) ││
                   └──────────┬───────────────┘│
                              ▼                │
                   ┌──────────────────────────┐│
                   │  Output to Sales Agent   │┘
                   └──────────────────────────┘
```

### Layered view (good for draw.io swimlanes)

| Layer            | Components                                                                     |
|------------------|--------------------------------------------------------------------------------|
| **Presentation** | Web UI, CRM sidebar, CLI                                                       |
| **API**          | Gateway (auth, rate limit, request logging)                                    |
| **Application**  | Identity Resolver, Orchestrator, Aggregator, LLM Summarizer, Renderer          |
| **Integration**  | Source connectors (one per external system)                                    |
| **Data**         | Cache layer, audit log, generated briefs store                                 |
| **External**     | LinkedIn (via Proxycurl), Twitter, GitHub, News API, Podcast API, YouTube, web |

---

## 6. Component Breakdown

### 6.1 Identity Resolver
- Goal: turn whatever the agent typed into a canonical identity (LinkedIn URL is the anchor).
- Strategies in order of confidence:
  1. LinkedIn URL provided → done.
  2. Email → enrichment API (Clearbit / Apollo) → LinkedIn.
  3. Name + company → search + scoring (company match, role match).
- Output: `IdentitySet` with confidence + evidence trail.

### 6.2 Orchestrator
- Async fan-out to all applicable connectors.
- Per-connector timeout (e.g. 8s) — never block the whole brief on one slow source.
- Partial-failure tolerant: brief still ships if 2/8 sources error.
- Emits per-source status to metadata so the brief can show what's missing.

### 6.3 Source Connectors
Each implements the same interface:
```python
class Connector(Protocol):
    name: str
    def supports(self, identity: IdentitySet) -> bool: ...
    async def fetch(self, identity: IdentitySet) -> SourceData | None: ...
```
- One file per connector → easy to add or remove.
- All HTTP behind a single retrying client with circuit breaker.

### 6.4 Cache Layer
- Key: `sha256(source_name + canonical_id)`.
- TTL by source: LinkedIn 14d, Twitter 24h, GitHub 7d, News 1d.
- Stored as raw response + parsed `SourceData`.
- Rationale: re-pulling a prospect within a sales sequence shouldn't re-bill enrichment APIs.

### 6.5 Aggregator / Normalizer
- Maps each `SourceData` into a common `Fact` schema:
  ```
  Fact { kind, content, date, source, confidence, raw_url }
  kind ∈ { Role, Activity, Achievement, Topic, Mention, Bio }
  ```
- Dedupes (e.g. same talk on personal site + YouTube → one Fact, two sources).
- Sorts by recency-weighted relevance.

### 6.6 LLM Summarizer
- Model: Claude (Sonnet 4.6 default; Opus 4.7 for premium tier).
- Prompt structure: system message defining role + tool's purpose; user message with structured `Facts` JSON.
- **Critical guardrails:**
  - "Never invent a fact. Every ice-breaker must cite at least one Fact id."
  - "Prefer specific over generic — a podcast episode title beats 'they like podcasts'."
  - "Use professional tone — this goes to executives."
- Output: 3–5 ice-breakers with cited Fact ids; we resolve ids → URLs at render time.
- Validator: post-generation check that every claim's id exists in the input Facts; reject and retry on miss.

### 6.7 Brief Renderer
- Templates: Markdown (default), HTML (CRM paste), PDF (email attachment).
- Always shows: `generated_at`, source coverage, confidence.

---

## 7. Data Flow (sequence)

1. `POST /briefs { prospect_input }`
2. API Gateway authenticates, rate-checks, forwards.
3. Identity Resolver: resolves to `IdentitySet`. Cache hit returns immediately.
4. Orchestrator: builds work list of applicable connectors. Issues parallel async fetches.
5. Each Connector: cache lookup → on miss, hit external API → store result → return `SourceData`.
6. Aggregator: receives all `SourceData` (some may be `None`/error), normalizes to `Fact[]`.
7. LLM Summarizer: produces `IceBreaker[]` from `Fact[]`, validated against citations.
8. Renderer: assembles the full brief, returns to caller.
9. Audit log: who pulled what about whom, for compliance.

---

## 8. Tech Stack (proposed)

- **Language:** Python 3.12 (rich scraping, LLM, and async ecosystem).
- **Web framework:** FastAPI (async, OpenAPI built-in).
- **Async runtime:** native `asyncio` + `httpx.AsyncClient`. Add Celery only if durable retries become necessary.
- **Storage:** SQLite for MVP (cache + audit) → Postgres + Redis when concurrent users > ~10.
- **LLM:** Anthropic Claude API (`claude-sonnet-4-6` default).
- **Frontend (MVP):** Streamlit. Upgrade to React + a CRM-embeddable sidebar when product-market fit is clear.
- **Secrets:** AWS Secrets Manager, or `.env` for local dev.
- **Hosting:** Single Fly.io / Render service for MVP. AWS Lambda per-connector if cold starts become acceptable.
- **Testing:** `pytest`, recorded HTTP cassettes via `vcrpy` for deterministic connector tests.

---

## 9. Phasing

### Phase 1 — MVP (≈1–2 weeks)
- CLI only.
- Connectors: LinkedIn (Proxycurl) + GitHub + Google News.
- LLM summarizer with citations.
- File-based cache (SQLite).
- Output: Markdown brief in terminal.
- Goal: prove the brief is useful enough that a sales rep would actually use it.

### Phase 2 — Hardening (≈2–3 weeks)
- Add Twitter, Podcasts, YouTube, personal-site connectors.
- Identity Resolver with email-only entrypoint.
- Streamlit web UI.
- Per-source TTL cache.
- Audit log.

### Phase 3 — Productization (≈1–2 months)
- CRM integrations (Salesforce / HubSpot).
- Scheduled refresh of briefs for active prospects.
- Multi-tenant auth, billing, per-team rate limits.
- Quality feedback loop ("was this useful?" → fine-tune prompt).

---

## 10. Key Considerations

### Legal / Ethical
- LinkedIn ToS prohibits scraping — we **must** go through a licensed proxy (Proxycurl) or have the agent paste a public profile URL.
- GDPR / CCPA: we surface only public professional info; we do not retain prospect data beyond cache TTL unless the agent saves the brief.
- Provenance is mandatory — every claim cites a source URL the agent can re-verify.
- Honor `robots.txt` and per-site ToS for direct scraping.

### Cost (rough per-brief, fully cold cache)
- Proxycurl: ~$0.10
- Apollo enrichment: ~$0.05
- News API: ~$0.005
- LLM call (Sonnet 4.6, ~3–5k tokens): ~$0.02
- **Cold-cache brief total: ~$0.20.** Warm cache (within TTL): ~$0.02.
- Daily caps per user / per team to prevent runaway bills.

### Quality
- LLM hallucination risk → enforce citation; post-validate every claim's source URL exists in the Facts list.
- Stale data → show timestamp; provide a refresh button.
- Wrong-person risk → disambiguation UI before fetch when name is common.

### Security
- API keys in secrets manager, never in repo.
- PII handling: encrypted-at-rest cache, configurable retention, deletion endpoint.
- Audit trail: who pulled what, when — for compliance and abuse detection.

### Observability
- Per-connector latency + success-rate dashboards.
- Per-brief cost tracking.
- LLM eval harness with golden prospects for regression testing prompt changes.

---

## 11. Open Questions

- Buy vs build for LinkedIn data? (Proxycurl vs Phantombuster vs in-house — Proxycurl wins for MVP on legal + effort grounds.)
- How much LLM judgment vs deterministic templating in the brief? Start LLM-heavy, dial back if hallucinations appear.
- Single-agent tool or org-wide deployment? Affects auth, billing, multi-tenancy from day one.
- Should the tool also draft the outreach message? (Currently a non-goal; easy to bolt on later.)

---

## 12. Diagram Blueprint (for draw.io)

This section is the working spec for the architecture diagram. Each node and arrow below should map to a shape on the canvas.

### Nodes (suggested shapes)

| Id  | Label                       | Shape                | Group / swimlane |
|-----|-----------------------------|----------------------|------------------|
| N1  | Sales Agent                 | Person / actor       | Presentation     |
| N2  | Web UI / CLI                | Rectangle            | Presentation     |
| N3  | API Gateway                 | Rounded rectangle    | API              |
| N4  | Identity Resolver           | Rectangle            | Application      |
| N5  | Orchestrator                | Rectangle            | Application      |
| N6  | LinkedIn Connector          | Rectangle            | Integration      |
| N7  | Twitter Connector           | Rectangle            | Integration      |
| N8  | GitHub Connector            | Rectangle            | Integration      |
| N9  | News Connector              | Rectangle            | Integration      |
| N10 | Podcast Connector           | Rectangle            | Integration      |
| N11 | YouTube Connector           | Rectangle            | Integration      |
| N12 | Personal Site Connector     | Rectangle            | Integration      |
| N13 | Enrichment Connector        | Rectangle            | Integration      |
| N14 | Aggregator / Normalizer     | Rectangle            | Application      |
| N15 | LLM Summarizer (Claude)     | Rectangle (cloud icon)| Application     |
| N16 | Brief Renderer              | Rectangle            | Application      |
| N17 | Cache (Redis / SQLite)      | Cylinder             | Data             |
| N18 | Audit Log                   | Cylinder             | Data             |
| N19 | LinkedIn (via Proxycurl)    | Cloud                | External         |
| N20 | Twitter / X                 | Cloud                | External         |
| N21 | GitHub                      | Cloud                | External         |
| N22 | News API                    | Cloud                | External         |
| N23 | Podcast API                 | Cloud                | External         |
| N24 | YouTube                     | Cloud                | External         |
| N25 | Anthropic API               | Cloud                | External         |

### Edges (with labels)

- N1 → N2 — *prospect input*
- N2 → N3 — *HTTPS request*
- N3 → N4 — *validated request*
- N4 → N17 — *cache lookup*
- N4 → N13 — *enrich (if needed)*
- N4 → N5 — *IdentitySet*
- N5 → {N6, N7, N8, N9, N10, N11, N12, N13} — *parallel fetch*
- {N6..N13} ↔ N17 — *cache read/write* (dotted)
- N6 → N19, N7 → N20, N8 → N21, N9 → N22, N10 → N23, N11 → N24, N13 → N19/N22 — *external API*
- {N6..N13} → N14 — *SourceData*
- N14 → N15 — *Facts JSON*
- N15 → N25 — *prompt with Facts*
- N25 → N15 — *ice-breakers*
- N15 → N16 — *ice-breakers + facts*
- N16 → N3 → N2 → N1 — *rendered brief*
- N3 → N18 — *audit event* (dotted)
- N16 → N18 — *brief generated event* (dotted)

### Groups / swimlanes (top-to-bottom)
1. **Presentation** — N1, N2
2. **API** — N3
3. **Application core** — N4, N5, N14, N15, N16
4. **Integration (connectors)** — N6–N13
5. **Data** — N17, N18
6. **External services** — N19–N25

### Suggested layout
- Vertical flow top → bottom: Presentation → API → Application → Integration → External.
- Cache + Audit log on the right margin, with dotted arrows to the components that touch them.
- External services grouped on the far right or far bottom — one cloud per source — dotted lines to indicate "outside our boundary".
- Color coding: blue = internal services, green = data stores, gray = external clouds.

---

## 13. Next Steps

1. Confirm scope (especially the non-goals).
2. Pick project location and initialize repo (Python project with `pyproject.toml`, `src/`, `tests/`).
3. Get API keys: Proxycurl, Apollo, NewsAPI, Anthropic.
4. Build Phase 1 vertical slice end-to-end (LinkedIn + GitHub + News → LLM → Markdown).
5. Test with 5 real prospects, iterate prompt + Fact schema.
6. Convert §12 of this doc into the draw.io diagram.
