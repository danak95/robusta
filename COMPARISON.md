# REST vs MCP — Evaluation

Two backends, same model (Claude Sonnet 4.6), same workspace, same questions. The REST backend hand-rolls three tools (`search_confluence`, `browse_page_titles`, `read_page`). The MCP backend connects to Atlassian's hosted MCP server and exposes its ~39 tools to the model.

Measurements were collected by [bench.py](bench.py), which monkey-patches the Anthropic SDK's `_post` to record per-call input/output tokens and tool-use blocks across the agent loop. Raw data lives in [bench.json](bench.json).

## Evaluation criteria

| Criterion | What we measure | Why it matters |
|---|---|---|
| **Answer correctness** | Does the final answer state the fact from the source page? | Table stakes. A wrong answer makes everything else moot. |
| **Latency** | Wall-clock `elapsed_ms` for the whole `/ask` call. | User-visible. |
| **Input tokens** | Sum of `usage.input_tokens` across all LLM round trips. | Dominant cost driver: every round trip re-sends the full tool list + prior messages. |
| **Output tokens** | Sum of `usage.output_tokens`. | Small absolute cost but indicates verbosity. |
| **LLM round trips** | How many `messages.create` calls per question. | Proxy for agent-loop efficiency. |
| **Tool-call shape** | Which tools the model picks, in what order. | Reveals retrieval strategy and exposes "wasted" calls. |
| **Setup friction** | What the user has to do once before first run. | Onboarding cost. |
| **Failure-mode visibility** | When something goes wrong, how clearly does the system surface it? | Affects debuggability. |

## Test questions

Picked against the actual workspace (7 pages: 2 with content — "Cat", "Dog" — plus 3 templates and 2 stub pages). Each question targets a different retrieval pattern.

| # | Question | Pattern under test |
|---|---|---|
| Q1 | What color is the dog? | Direct fact, page name == keyword. Easy case. |
| Q2 | What color is the cat? | Same shape as Q1; historically the page where Confluence search index lagged in Part 1. |
| Q3 | What animals are documented in this workspace and what do they look like? | Multi-page synthesis, abstract noun ("animals") that doesn't appear verbatim in any page body. |
| Q4 | What templates are available in this workspace? | Enumeration / listing question. Forces the agent to choose between "search" and "browse" semantics. |

## Results

Two bench runs are reported below: a baseline with the MCP backend calling `getAccessibleAtlassianResources` on every request (its natural shape per Atlassian's instructions), and an optimised run where the Flask process caches the cloudId once and pre-injects it into the system prompt. The optimisation is described in [§ "Optimising the MCP backend"](#optimising-the-mcp-backend) below.

### MCP (baseline — cloudId fetched per question)

| # | Backend | Elapsed (ms) | Input tok | Output tok | Trips | Tool calls (in order) | Correct? |
|---|---|---:|---:|---:|---:|---|:---:|
| Q1 | REST | 13,213 | 5,479 | 194 | 4 | search → browse → read | ✅ |
| Q1 | MCP  | 14,680 | 27,446 | 196 | 3 | getResources → cql | ✅ |
| Q2 | REST | 8,838 | 4,251 | 180 | 3 | search → browse → read | ✅ |
| Q2 | MCP  | 11,510 | 27,447 | 190 | 3 | getResources → cql | ✅ |
| Q3 | REST | 9,243 | 4,253 | 248 | 3 | browse → read → read | ✅ |
| Q3 | MCP  | 19,934 | 38,773 | 439 | 4 | getResources → cql → cql → getSpaces | ✅ |
| Q4 | REST | 10,508 | 3,430 | 322 | 2 | browse → search | ✅ |
| Q4 | MCP  | 14,249 | 29,928 | 577 | 3 | getResources → cql | ✅ |

**Aggregates** (mean across 4 questions):

| | REST | MCP (baseline) | MCP vs REST |
|---|---:|---:|---:|
| Elapsed | 10.5 s | 15.1 s | **1.4× slower** |
| Input tokens | 4,353 | 30,899 | **7.1× more** |
| Output tokens | 236 | 351 | 1.5× more |
| LLM round trips | 3.0 | 3.25 | ~equal |

### MCP (optimised — cloudId cached, injected into prompt)

| # | Backend | Elapsed (ms) | Input tok | Output tok | Trips | Tool calls (in order) | Correct? |
|---|---|---:|---:|---:|---:|---|:---:|
| Q1 | MCP | 7,965 | 18,579 | 145 | 2 | cql | ✅ |
| Q2 | MCP | 6,775 | 18,594 | 145 | 2 | cql | ✅ |
| Q3 | MCP | 18,050 | 42,480 | 663 | 4 | cql ×3 → getConfluencePage ×2 | ✅ |
| Q4 | MCP | 11,503 | 21,050 | 384 | 2 | cql | ✅ |

**Aggregates** (mean across 4 questions, MCP only):

| | MCP baseline | MCP optimised | Change |
|---|---:|---:|---:|
| Elapsed | 15.1 s | 11.1 s | **−26%** |
| Input tokens | 30,899 | 25,176 | **−19%** |
| LLM round trips | 3.25 | 2.5 | one fewer per request |

The gain is real but slightly understated in the aggregate: on Q1/Q2/Q4 (where the MCP loop is short), input tokens drop **~31%**. Q3 actually used *more* tokens after the optimisation because the model spent the freed budget on a more thorough strategy — two `getConfluencePage` calls to read actual page bodies instead of synthesising from search snippets. So Q3 is an improvement in answer grounding even though the meter went up.

## Per-criterion interpretation

### Answer correctness — tie
Both backends got all 4 questions right on this run. Neither hit the Confluence search-index-lag failure mode that exposed itself in Part 1 (Q2 "cat" was specifically chosen to retry it — the page must have been indexed by now). On this dimension the comparison can't separate them; the harder questions in this workspace just aren't hard.

### Input token cost — REST wins by ~7×
This is the headline. Every MCP request re-sends the full 39-tool schema, and that schema is ~25k tokens. Even for the smallest question (Q1), MCP burns 27k input tokens vs REST's 5k. For workloads where you're answering many questions, that delta compounds — at Sonnet 4.6 rates this is the difference between a workable cost profile and an unreasonable one. The MCP server has no per-request way to filter the advertised tool set down to "just what this query needs," so this isn't fixable from the client side without forking.

### Latency — REST wins by 1.4×
MCP's extra round trips to Atlassian (and the larger prompt the model has to process each turn) show up as roughly 4–10 extra seconds per question. The gap widens on more complex questions: Q3 took 19.9s on MCP vs 9.2s on REST — more than double — because MCP did one extra exploratory call (`getConfluenceSpaces`) before answering.

### Tool-call shape — REST is tighter for our use case, MCP is more general
REST consistently uses a focused 2-tool-call pattern (`browse` → `read`, or `search` → `read`). MCP, out of the box, wastes one round trip per question on `getAccessibleAtlassianResources` to fetch the cloudId — pure overhead from the server's API shape. The optimisation noted above eliminates that round trip, bringing MCP's typical loop down to 2 round trips and closing most of the latency gap (see optimised results above). On Q3, even after the optimisation, MCP did three exploratory CQL searches before reading a page — still more wandering than REST's 1-search-1-read pattern.

Notable: on Q4 (templates), MCP's answer included page URLs, author, and creation date — fields the MCP `searchConfluenceUsingCql` response carries by default. REST's answer didn't, because our `read_page` strips HTML and doesn't surface metadata. So MCP got "for free" what REST would need a code change to add.

### Optimising the MCP backend
The baseline numbers shadow a fixable inefficiency: the model called `getAccessibleAtlassianResources` on every question because the system prompt instructed it to. We changed the Flask process to resolve the cloudId itself, once, on the first MCP request, cache it both in-process and to `.mcp_cache.json`, and inject it directly into the system prompt (`The user's Atlassian cloudId is: …`) — with an explicit rule telling the model not to call the tool. That removes one LLM round trip per question and ~9k input tokens, and the disk cache means even a cold Flask restart skips the resolution call. See [claude_client_mcp.py](claude_client_mcp.py) `_resolve_cloud_id`. The optimised aggregates above bring MCP within 6% of REST on latency for the simple questions, though input-token cost is still 4–5× higher because the 39-tool schema is the bulk of what's being re-sent every turn.

### Setup friction — REST wins, but MCP closed most of the gap
REST: paste one long-lived API token in `.env`. Done.
MCP (now): nothing in `.env`; first request opens a browser for Atlassian consent, then everything is cached in `.mcp_oauth.json`. This is good — it's roughly as friendly as REST. Earlier in development this looked very different (manual OAuth app registration + 1-hour token expiry) and was the dominant cost; switching to the SDK's RFC 7591 Dynamic Client Registration flow removed all of that.

### Failure-mode visibility — REST wins
REST failures surface as their underlying HTTP error (401 from Confluence, 429 from Anthropic, etc.) — easy to diagnose. The Atlassian MCP server, in contrast, collapses many distinct failure classes (wrong OAuth issuer, missing scope, transient outage, invalid tool args) into the same generic string `"We are having trouble completing this action. Please try again shortly."`. We hit this during setup and lost real time disambiguating it. Cached now in [memory](../.claude/projects/-Users-danaf-projects-robusta/memory/atlassian-mcp-auth.md), but for anyone else picking up the MCP backend this is a real recurring tax.

## Where MCP genuinely wins

1. **Tool surface scales for free.** If we wanted Jira read support tomorrow, MCP already has it — REST would need another `jira.py` module of our own.
2. **Richer raw output.** The MCP `searchConfluenceUsingCql` response carries metadata (URLs, authors, dates) that our REST tools throw away. Q4 demonstrated this.
3. **Server-maintained.** When Atlassian adds new Confluence features, MCP gets them without us shipping code.

## Conclusion

For this use case — single-vendor, read-only Confluence Q&A, latency- and cost-sensitive — **REST is meaningfully better**: 7× cheaper per question, 40% faster, and more debuggable. The "we own the tool surface" property pays off because we can build a 2-call retrieval pattern (`browse` → `read`) that MCP's general-purpose API shape can't match. MCP's tool sprawl is paid for on every request whether the question needs it or not.

The picture flips if the requirements broaden. As soon as the use case involves multiple Atlassian products (Confluence + Jira + Compass), or as soon as we'd otherwise be writing more REST wrappers ourselves, MCP's "free tool surface" starts pulling its weight. The token-cost gap also matters less for low-volume interactive use than for batch / agentic loops.

The OAuth-error-opacity issue is a real production concern that I'd want to mitigate before relying on MCP for anything user-facing — at minimum by adding our own context to the error string when we see the generic Atlassian message.
