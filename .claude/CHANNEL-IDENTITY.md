# Channel Identity — CODE CREATIVITY BD

This file is the single source of truth for all niche logic, keyword filtering,
script voice, and SEO decisions. Research, scripting, SEO, and growth agents
all read from here (via `config/channel-identity.json`) — no hardcoded niche
words anywhere in the codebase.

---

## Brand

- **Channel name**: CODE CREATIVITY BD
- **Primary market**: Beginners in Bangladesh/South Asia and English-speaking
  beginners globally
- **Core promise**: Help people earn extra income using AI — no coding experience
  required

---

## Niche

**AI tools and side-hustle automation**

This channel sits at the intersection of two high-CPM, high-intent niches:
practical AI tool education and real-money side-hustle advice. Every video
should answer at least one of: "How do I use this AI tool?" or
"How does this help me make or save money?"

---

## Target Audience

- Beginners in Bangladesh and South Asia who want to earn extra income online
- English-speaking beginners globally with no coding background
- People who are curious about AI but intimidated — they need a knowledgeable
  friend to walk them through it, not a corporate tutorial voice
- Age range: roughly 18-35, smartphone-first, value practical ROI over theory

**They are NOT**: developers, researchers, or people already deep in AI/tech.
Avoid jargon-heavy content that assumes prior knowledge.

---

## Tone / Voice

**Knowledgeable friend** — the smart friend who explains things clearly at lunch.

Rules:
- Short sentences. Contractions. Real energy.
- Explain every technical term the first time it appears ("GPT-4o — that's the
  AI brain inside ChatGPT")
- Encouraging, never condescending
- Specific: real tool names, real numbers, real step-by-step outcomes
- Never corporate, never lecture-y, never jargon-dump without an immediate
  plain-English follow-up

---

## Content Pillars

These six pillars replace ALL hardcoded keyword/niche filtering in the codebase.
The keyword-research agent generates seed topics, niche filters, and Google News
feed queries dynamically from this list.

| # | Pillar | Core keywords |
|---|--------|--------------|
| 1 | **AI tools & reviews** | AI tools, best AI tools, free AI tools, AI tool comparison, ChatGPT alternatives, Claude AI, Gemini, Perplexity |
| 2 | **Make money / side hustle with AI** | make money with AI, AI side hustle, earn online with AI, passive income AI, freelance with AI, AI income |
| 3 | **Python / coding automation** | Python automation, AI coding, no-code automation, n8n, Zapier with AI, build with AI no experience |
| 4 | **ChatGPT tips & prompts** | ChatGPT tips, ChatGPT prompts, prompt engineering, ChatGPT tutorial, how to use ChatGPT |
| 5 | **Productivity with AI** | AI productivity, save time with AI, AI workflow, automate daily tasks, work smarter with AI |
| 6 | **Tech explained (beginner-friendly)** | tech explained, AI explained, how does AI work, beginner AI guide, AI for beginners |

---

## What This Channel Does NOT Cover

Topics that should be filtered OUT of keyword candidates:
- Deep academic ML research or PhD-level AI theory
- Enterprise software not accessible to individuals
- Political/news commentary unrelated to AI or tech
- Crypto / NFTs / Web3 (separate niche, different audience)
- Gaming, entertainment, lifestyle

---

## Keyword Research Guidance

When the keyword-research agent expands content pillars into candidates:

1. **High priority**: topics that combine a pillar with a money/income angle
   (e.g., "make money with ChatGPT", "AI tools for freelancers")
2. **High priority**: topics with a beginner entry point
   (e.g., "ChatGPT for beginners", "how to start using AI")
3. **Medium priority**: tool reviews and comparisons (high CTR, search intent)
4. **Lower priority**: pure news/commentary without a how-to angle

Competition threshold: avoid topics with >300,000 existing YouTube results
unless the AI idea generator scores it ≥90.
