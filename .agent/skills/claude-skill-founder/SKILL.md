---
name: claude-skill-founder
description: Complete startup founder toolkit consisting of 14 specialized skills for validation, strategy, copywriting, fundraising, and progress tracking. Outputs are persisted to the founder/ directory. Triggers when the user asks for claude-skill-founder, founder skills, startup validation, idea scorecard, pricing strategy, MVP scoping, pitch deck, or founder metrics.
---

# Claude Skill Founder Toolkit

The **Claude Skill Founder** (Founder) toolkit is a modular suite of 14 skills specifically crafted for solo founders, entrepreneurs, and startup teams. It handles the critical business, strategy, and validation half of building a company directly from the terminal.

## How It Works: The `founder/` State Directory

Unlike one-off prompts, all founder skills share an interconnected memory loop in the `founder/` directory of your project:
- `founder/facts.md`: Contains verified founder facts (stage, metrics, pricing, target audience, constraints) so you never have to re-enter them.
- `founder/<skill-name>.md`: Output of each executed skill. Subsequent skills automatically read relevant context from previous runs (e.g., `/pricing-strategy` reads `/competitor-matrix` and `/product-brief`).

## The 14 Integrated Skills

### 1. Validation & Research
* **`validate-idea`**: 7-dimension scorecard (problem severity, market size, willingness to pay, competition gap, distribution, timing, founder fit) delivering a clear Build / Pivot / Kill verdict.
* **`product-brief`**: Turns a one-sentence concept into an executive product brief (target personas, MVP features, 90-day goals).
* **`competitor-matrix`**: Comprehensive feature-comparison tables, positioning gaps, and competitor teardowns.
* **`persona-gen`**: Highly targeted ideal customer profiles (ICPs) and buyer personas with prioritization matrices.
* **`user-interviews`**: "Mom Test" customer discovery scripts and objective interview analysis frameworks.

### 2. Strategy & Product Scoping
* **`mvp-scope`**: Ruthless feature triage (categorizing into Must Have, Should Have, Won't Have) to prevent scope bloat.
* **`pricing-strategy`**: Pricing model selection, tier structuring, unit economics sanity checks, and pricing psychology.
* **`go-to-market`**: Pre-launch tactics, launch-day checklist, and 90-day growth engine roadmap.

### 3. Messaging & Copywriting
* **`landing-page`**: High-converting section-by-section hero, social proof, and value proposition copywriting.
* **`email-sequence`**: Automated onboarding, activation, and sales email sequences.

### 4. Fundraising & Metrics
* **`pitch-deck`**: 12-slide investor deck structure with specific narrative guidance for each slide.
* **`fundraise-prep`**: Readiness scorecard, investor targeting criteria, and 12-week fundraising pipeline.
* **`metrics-dashboard`**: Key metrics that matter most for your specific stage (North Star, leading & lagging indicators).
* **`founder-status`**: Reads the entire `founder/` folder and generates a comprehensive progress report and next-step recommendation.

All 14 skills are installed and individually available in `.agents/skills/`.
