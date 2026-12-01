# __TITLE__

Study slug: `__SLUG__` · Category: `__CATEGORY__`

Fill this spec **before** pulling any data. Copy the matching spec from `docs/plan.md` section 7.

## Question
<!-- One sentence. -->

## Why it matters (role signal)
<!-- exchange ops / listings-BD / risk / treasury -->

## Hypotheses
- H1:
- H2:
- H3:

## Data
| Source | URL | Format | Window |
|---|---|---|---|

Cutoff: YYYY-MM-DD · Window: YYYY-MM-DD → YYYY-MM-DD

## Simulator
- **What the reader controls (inputs):**
- **What updates (outputs):**
- **Frozen files it reads:** `data/frozen/*.csv`

## Story (narrative piece)
- Hook / opening scene:
- Tension:
- Turn (what the data reveals):
- Landing (so what):

## Case study (practitioner piece)
- Context:
- Problem:
- Approach:
- Key results (with numbers):
- What a desk / exchange should do:

## Checklist
- [ ] pull.py run, raw files saved
- [ ] build.py → frozen data + manifest; `just check __SLUG__` passes
- [ ] simulator works on frozen data, mobile-friendly
- [ ] story drafted
- [ ] case study drafted
- [ ] limitations + "what would change my view" in case study
- [ ] hero image 1200×630
- [ ] delomite.com summary + social thread drafted
