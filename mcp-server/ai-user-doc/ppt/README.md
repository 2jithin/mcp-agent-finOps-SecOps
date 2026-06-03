# Deck — `skyfleet-private-ai-platform.pptx`

Regenerable management + engineering deck for the Skyfleet Private AI Platform.
38 slides, 9 sections:

1. **Context** — problem, goals, non-goals
2. **Architecture** — end-to-end diagram, trust zones, data-sharing contract
3. **Components** — every piece that runs, where it runs
4. **MCP Tools** — the 9 tools the LLM can call, sample prompts
5. **Multi-team Platform** — personas, RBAC matrix, isolation diagram, terminal-from-chat, multi-cloud pattern
6. **Enterprise Standards** — compliance, audit/governance, vs-alternatives matrix, OSS bill of materials
7. **Cost & ROI** — 5 pricing tiers, Tier 2 monthly breakdown, ROI cards, token-usage models, chargeback
8. **Technical Deep Dive** — code highlights, testing, 11 production bugs hit + fixed
9. **Roadmap** — shipped this iteration, short-term, mid-/long-term

Plus a cover and a closing slide.

Page numbers are auto-assigned by the generator, so inserting/removing slides
never renumbers the rest of the deck.

## What's in here

| File | Purpose |
|---|---|
| `skyfleet-private-ai-platform.pptx` | The deck. Open in PowerPoint / Keynote / Google Slides (Upload → Open). |
| `generate_deck.py` | The generator. Run it after editing copy or upgrading diagrams. |

The deck draws content from the markdown docs in this folder's parent. The
markdown is the source of truth — when something changes (a new tool, a new
fix, a roadmap item), update the markdown and the relevant Python literal in
`generate_deck.py`, then re-run.

## Regenerate

```bash
# from repo root, with python-pptx installed
python3 -m pip install --user python-pptx     # one-time
python3 mcp-server/ai-user-doc/ppt/generate_deck.py
```

That overwrites `skyfleet-private-ai-platform.pptx` in place; commit the new
`.pptx` alongside whatever content change triggered the regen.

If `rsvg-convert` is on `$PATH` (e.g. `brew install librsvg`), the generator
also re-renders the architecture diagram (`../svgs/e2e-system.svg →
e2e-system.png`) so the deck stays in sync with the mermaid source. Without
the renderer, the architecture slide falls back to a bullet list — no
breakage.

## Why this lives in git as a `.pptx`

- Reviewers without a Python toolchain can just download and open it.
- The generator is the diff-able artifact when content changes; the `.pptx`
  itself is regenerable, but committing it means "the deck the team shipped"
  is unambiguous (no `which build of the script produced this?`).
- The file is ~120 KB — small enough that the git noise is negligible.

## Editing

If a reviewer hand-edits the `.pptx` in PowerPoint (rare — usually for a
single one-off review), those edits won't survive the next `generate_deck.py`
run. Long-term changes should go into `generate_deck.py` or the markdown
docs and be regenerated. The script is intentionally pure-Python with no
template files — there's only one place to change copy.
