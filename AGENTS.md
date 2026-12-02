# Workspace Guidelines & Skills Configuration

This project is configured with two specialized, project-scoped skill packages:
1. **`startup-skill`** (by ferdinandobons)
2. **`claude-skill-founder`** (by emotixco)

These skills are strictly scoped to this workspace (`D:\w\Tailoring`) under `.agents/skills/` and are active for all planning, market research, and business validation workflows.

---

## 1. `startup-skill` Suite
Designed for rigorous, radical-honesty startup strategy and validation.

* **`startup-design`**: Complete 8-phase startup validation & design framework (from pre-flight check to 30-day validation experiment scorecard and financial model).
* **`startup-competitors`**: 3-wave deep competitive intelligence, competitor battle cards, pricing landscapes, and feature matrices.
* **`startup-positioning`**: April Dunford positioning framework, Jobs-to-be-Done (JTBD), and Marty Neumeier's Onliness Test.
* **`startup-pitch`**: Multi-format investor pitch generation (10m, 5m, 2m elevator, slide-by-slide deck outline, and Q&A prep).
* **`startup-skill`**: Master coordinating skill.

---

## 2. `claude-skill-founder` Suite
Designed for startup founders to handle business, pricing, go-to-market, and fundraising operations. All outputs persist to the `founder/` state directory.

* **`validate-idea`**: 7-dimension scorecard (Problem severity, Market size, Willingness to pay, Competition gap, Distribution, Timing, Founder fit) with Build / Pivot / Kill verdict.
* **`product-brief`**: Converts an idea into a structured product brief with target personas, 5-7 MVP features, and 90-day targets.
* **`competitor-matrix`**: Direct/indirect competitor comparisons, feature matrices, and positioning gaps.
* **`persona-gen`**: Ideal Customer Profiles (ICPs) and buyer personas with priority matrices.
* **`user-interviews`**: "Mom Test" customer discovery scripts and interview analysis frameworks.
* **`mvp-scope`**: Ruthless feature triage (Must Have, Should Have, Won't Have).
* **`pricing-strategy`**: Pricing model selection, tier design, and unit economics sanity checks.
* **`go-to-market`**: Pre-launch tactics, launch-day checklist, and 90-day growth engine roadmap.
* **`landing-page`**: Conversion-optimized landing page copywriting.
* **`email-sequence`**: Automated onboarding, activation, and sales email sequences.
* **`pitch-deck`**: 12-slide investor deck structure with narrative recommendations.
* **`fundraise-prep`**: Readiness evaluation, investor targeting criteria, and 12-week timeline.
* **`metrics-dashboard`**: Core metrics for early-stage tracking (North Star, leading/lagging indicators).
* **`founder-status`**: Reads `founder/` state folder and gives an executive summary of progress and recommended next steps.

---

## Conventions for Execution

- **Persistence**: Save startup design outputs according to the skill's deliverables directory, and founder outputs to `founder/<skill-name>.md` and `founder/facts.md`.
- **Honesty First**: Never provide false encouragement. Ground all market claims in real web research or explicitly flag them as estimates.
