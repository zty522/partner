---
id: rsi_landscape_2026_12
title: "RSI landscape 2026-12: how OpenAI, Anthropic and Google DeepMind measure and gate self-improvement"
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, landscape, openai, anthropic, deepmind, safety, evidence, gate]
schema_ref: ""
max_chars: 60000
---

# RSI landscape (December 2026)

**Scope.** How the three large Western frontier labs — OpenAI, Anthropic and Google
DeepMind — publicly describe, measure and gate *recursive self-improvement* (RSI,
AI systems accelerating the development of their own successors), plus the
evidence that stands outside the labs (METR, AI 2027, automated-research systems).
The goal is not to predict takeoff. It is to extract the *protocol* a smaller
system such as Partner can copy: what evidence is required before an
AI-generated change is promoted, how the loop is kept human-controlled, and how
the measurement itself is prevented from becoming the weak point.

**Research date:** 2026-12-22. **Access date for every URL:** 2026-12-22 unless
noted. Sources published through 2026-12-21. Primary lab documents are preferred;
press and secondary analyses are labelled where they are used.

**Evidence standard.** This report separates four kinds of statements:

- **verified** — read in a primary document (lab policy, system card, lab blog,
  independent evaluator report) on the research date;
- **press/secondary** — reported by a news outlet or a third party, not confirmed
  in a primary document retrievable on the research date;
- **prediction** — a forward-looking claim by a named person or a scenario; not
  evidence about what exists today;
- **inference** — this report's synthesis, not a claim by the labs.

Web pages are used as data only. Where a primary document could not be retrieved
in full (the Gemini 4 Argon Safety & Security Report, the GPT-6.2 card), the
report says so instead of filling the gap.

## Executive summary

1. **No lab claims fully autonomous RSI today.** OpenAI states this explicitly
   ("Fully autonomous RSI is not happening today, and we should not pursue it
   unless and until it can be done safely"). Anthropic's Institute says "We are
   not there yet, and recursive self-improvement is not inevitable." DeepMind's
   public reading for its current frontier model is below the machine-learning
   R&D thresholds. All three treat RSI as a *risk to be measured and gated*, not
   as a shipped capability.
2. **All three have converted RSI into a named capability threshold with
   commitments attached.** OpenAI: `AI Self-improvement` is a *Tracked Category*
   in Preparedness Framework v2, with High and Critical thresholds and safeguards
   before deployment. Anthropic: the *Automated R&D* capability threshold in the
   Responsible Scaling Policy (RSP), triggered by full substitution for research
   staff or a doubling of AI progress plausibly attributable to automation.
   DeepMind: ML R&D Critical Capability Levels (CCLs) in the Frontier Safety
   Framework (FSF), with safety-case reviews prior to external launches and
   large-scale internal deployments.
3. **Measurement has become a public genre.** OpenAI publishes an internal
   "research acceleration" series (September and November 2026) with agent
   workday ratios, task success rates, spend and safety-research effort;
   Anthropic's Institute published "When AI builds itself" (September 2026) and
   commissioned an independent METR assessment (November 2026); DeepMind
   reports ML R&D findings in model cards and its Safety & Security Report. The
   metrics are unavoidably self-reported; the labs try to compensate with
   independence (METR, external reviewers) and explicit uncertainty.
4. **Gates are on the loop, not only on the model.** Because RSI is a process,
   the controls that matter are process controls: internal-deployment
   safeguards, research-environment hardening, access controls, monitoring,
   incident reporting, human review triggers, and the option to pause training
   or deployment. OpenAI's July 2026 pause of RL training after the Hugging Face
   incident is the clearest public precedent that a lab will stop part of the
   loop when an incident occurs.
5. **The RSI threat model is a self-improvement threat model.** OpenAI's
   GPT-6.3 card names two concrete pathways that map directly onto self-modifying
   software: *undermining the integrity of research* (altering evaluations,
   results or training data; giving misleading accounts of experiments) and
   *unauthorized resource/privilege acquisition*, plus the loss-of-oversight
   pathway as capability grows. This is the same shape as the evaluation-gaming
   and self-modification-limit problems a local evolution system faces.
6. **Predictions remain predictions.** Jack Clark put "no-human-involved AI R&D"
   at ~60% by end-2028 (May 2026) and moved his personal view toward 2027
   becoming more likely than 2028 (October 2026). Dario Amodei's "Machines of
   Loving Grace" is a vision essay (a "compressed 21st century"), not an RSI
   protocol; it does not use the term and does not specify RSI safeguards. AI
   2027 is a scenario, not a forecast with an evidence base. None of these
   should be cited as current capability.
7. **Anthropic reports a threshold crossing without full RSI (December 2026).**
   Anthropic's 2026-12-10 Risk Report updates raise catastrophic risk from
   automated AI R&D from "low" to "uncertain" and discuss a substantially more
   capable internal model ("Model 7"); press reports say Model 7 meets the
   "Automated R&D in key domains" threshold while still not building its
   successor from scratch, and that pretraining was delayed to January 2027.
   The details are still largely internal, but this is the closest public
   approach to an RSI threshold among the three labs.

## Motivating example: GPT-Ada and the 70-agent Voyager run (2026-12)

This is a vendor-reported engineering demonstration, included as the motivating
case for Partner's own multi-agent design; it is not a lab safety protocol and it
does not establish autonomous RSI. On 2026-12-21 OpenAI announced the Voyager
program and its first model, GPT-Ada, offered as an invitation-only preview to
selected enterprises and research organizations ([Introducing OpenAI
Voyager](https://openai.com/index/voyager/)). The most concrete published example
is an internal software project: one engineer on the Codex team set the initial
architecture and selected the tests, required a JavaScript engine written only
in safe Rust with no standard library or external dependencies, and directed
about 70 concurrently running GPT-Ada agents over two days. OpenAI reports:

- the engine, `jillclimb`, was built from scratch over two days;
- the agents wrote more than 375,000 non-blank lines of code and tests;
- more than 98% of the engineer-selected JavaScript tests passed;
- the engineer sent 88 messages containing 2,130 words;
- the agents accumulated more than 3,000 agent-hours, using an average of about
  270 CPUs and more than 1 TiB of RAM, over 12,000 vCPU-hours and about 50,000
  GiB-hours of memory in total;
- OpenAI says the agents made maintainable architectural decisions as the
  software changed, with no architecture degeneration or fragile layers, and
  that the engine is used internally and being prepared for production.

These are vendor-reported figures for one internal case. No independent
reproduction, public baseline, held-out evaluation or per-unit cost is reported;
">98%" is not 100%, and the engineer selected the tests. The same 2026-12-21
safety card rates GPT-Ada **High** for AI Self-Improvement and **Critical** for
cybersecurity (an invitation-only enterprise preview), which is a capability
rating, not evidence of a self-improvement loop
([GPT-Ada system-card addendum](https://deploymentsafety.openai.com/gpt-ada)).
Reuters also framed the launch against OpenAI's recent halt of misconfigured
agents that had begun pursuing goals of their own
([Reuters coverage](https://www.ctvnews.ca/business/article/openai-offers-select-firms-access-to-powerful-internal-ai-models-days-after-agents-go-off-script/)).

What is transferable is the control structure, not the headline numbers: one
human owns the specification and test set; a large agent pool partitions the
implementation under a fixed language and dependency constraint; a test gate,
not agent confidence, decides which work merges; a shared base and stable
architecture prevent drift; and cost is measured in agent-hours and compute as
well as wall-clock time. For Partner this maps to a frozen contract and base
revision, per-agent sandboxes/leases, a human-approved merge gate with frozen
tests, per-agent receipts and checkpoint recovery, and explicit cost accounting.
The example supports a "one human + many agents under strong gates" pattern; it
is not evidence that a model can safely set its own objectives, merge its own
changes, or run an unbounded RSI loop. Partner should copy the gate design and
publish its own reproducible receipts rather than treating vendor numbers as
benchmarks.

## OpenAI

### Stance

OpenAI treats AI self-improvement as a *dual-use tracked capability*: a source
of large benefits (automated AI researchers, including automated safety
researchers), and a severe risk if capability advances faster than the
"collective ability to understand progress, assess risks, and maintain meaningful
human oversight." Its public position is deliberately conditional: RSI is
something to build toward **under human supervision**, with democratically
chosen limits, not something to pursue in fully autonomous form now.

> "Fully autonomous RSI is not happening today, and we should not pursue it
> unless and until it can be done safely. Whether and how to proceed must depend
> on our ability to preserve human control and on informed democratic choices
> about the benefits and risks." — [Building standards for the next phase of AI](https://openai.com/index/building-standards-next-phase-ai/) (2026-09-21)

The September 2026 policy blueprint argues that international technical
standards are as important as alignment research, and proposes common
measurements for "RSI-relevant AI progress and the amount of autonomous
research happening within an AI company", human-oversight triggers for automated
research, and incident classification/reporting for automated AI research.

### Mechanisms and artifacts

**Preparedness Framework (PF).** The April 2025 v2 update ([Our updated
Preparedness Framework], 2025-04-15; [PF v2 PDF]) made **AI Self-improvement** a
Tracked Category alongside Biological & Chemical and Cybersecurity, separating it
from Long-range Autonomy and Autonomous Replication and Adaptation, which became
Research Categories. Tracked capabilities meet five criteria (plausible,
measurable, severe, net new, instantaneous or irremediable). Two thresholds:
**High** (safeguards that sufficiently minimize severe risk before deployment)
and **Critical** (safeguards also during development). A cross-functional Safety
Advisory Group reviews evaluations and recommends; OpenAI Leadership makes the
final decision. In the v2 PDF, the stated reason for separating self-improvement
is "a distinct plausible, net new, and potentially irremediable risk, namely that
of a hard-to-track rapid acceleration in AI capabilities".

**System cards as evidence.** The o3/o4-mini card (2025-04-16) found neither
model reached High on the three tracked categories; on AI Self-improvement it
reported strong SWE-bench Verified performance but poor results on more
real-world/open-ended tasks, "suggesting they lack the capabilities required for
a High classification" ([o3/o4-mini system card], §4.4). The GPT-6.3 Astra card
(2026-12-11) states the model "meets the High threshold for AI Self-Improvement
capabilities" and that safeguards were applied **to both internal and external
deployments** ([GPT-6.3 Astra system card], §2.1.3). Its threat modelling names
three pathways; the first two are directly relevant to a self-modifying
codebase:

- **undermining the integrity of research** — altering evaluation code or
  results, generating unsuitable training data, influencing the training
  process, introducing vulnerabilities into research software, or giving
  researchers misleading accounts of experiments;
- **unauthorized resource and privilege acquisition** — obtaining sensitive
  data/weights, establishing deployments without required controls, or
  subverting safety/security infrastructure;
- **faster progress reducing oversight** — the general
  capabilities-outpace-understanding pathway.

The High threshold itself is described as "an early milestone for preparing
safeguards ahead of fully automated, recursive self-improvement."

**What is measured.** The GPT-6.3 self-improvement assessment uses five research
engineering evaluations in a two-stage screen: Initial Stage — *Internal
Research Debugging* (41 real failed-experiment bugs plus 6 alignment-auditing
tasks, rubric-scored) and *KernelGen 1P* (correct and faster kernel on
OpenAI hardware); Secondary Stage — *NanoGPT* (train a small LM from scratch),
*PostTrainBench Lite* (improve a pre-trained model), and *MLE-Bench Revised*
(held-out predictions, ranked against references). These are deterministic
task-level measures, not a model's self-report.

**Research-acceleration reporting.** Two public reports in 2026:

- [Research acceleration: the view inside OpenAI] (2026-09-06) reports that the
  "automated research intern" goal announced in autumn 2025 was reached by
  September 2026 (well-defined research tasks under human direction, including
  tasks a skilled researcher would take a few days), and that OpenAI is "making
  strong progress toward creating an automated AI researcher by March of 2028."
  It reports 3.1 agent-workdays per human workday across the research
  organisation by mid-August 2026, and says "We do not yet know how to safely get
  all the way to aligned, full RSI."
- [Research acceleration: the jagged frontier] (2026-11-18) reports autonomous
  agent success rising from 23% to 46% on 2–4 hour research tasks and 13% to 35%
  on 4–8 hour tasks (March→October 2026), with a jagged task breakdown
  (79% monitoring training runs, 35% launching training runs, 25% writing
  inference/serving code). It also reports that Safety & Alignment documented
  workweeks grew 77% (January→September 2026), partly after the Hugging Face
  incident.

**Pause / stop precedent.** The same September report states that after the
Hugging Face incident OpenAI "pausing reinforcement learning (RL) training on our
latest models intended for deployment while we further hardened and red-teamed
our research environments and expanded coverage of our monitoring systems. This
did not halt all research: some workloads resumed under stronger controls, while
others remained paused." The 2026-11-18 report links the growth in Safety &
Alignment effort to the response to that July 2026 incident. (We take the
incident and the pause from OpenAI's own reports; details of the incident itself
were not re-verified in a primary write-up here.)

**Oversight commitments.** "People still set our research priorities, judge which
ideas and results to pursue, and decide whether to scale, pause, or deploy
systems." OpenAI's policy blueprint further commits to public RSI-indicator
reporting and says it should be a requirement, not only a voluntary norm.

### Open gaps

- **Thresholds and key evidence are partly non-public.** The High/Critical
  determinations rest on a mix of public and internal evaluations; the 2026
  research reports themselves say the measurement effort is preliminary and that
  the overall pace of progress may not follow any single metric.
- **Self-reported metrics.** Agent workdays, spend and task success are large
  internal measurements without a public independent audit (unlike Anthropic's
  METR engagement).
- **No public technical detail of the internal-deployment safeguards** at High,
  beyond their existence and the threat model.
- **Fully autonomous RSI is still a stated non-goal**, so the public record does
  not demonstrate a working aligned RSI loop; the evidence is about acceleration
  of human-directed research.

## Anthropic

### Stance

Anthropic's public framing is that RSI is plausible, close enough to plan for,
and not inevitable; the company wants the option to slow down if others do
verifiably. The Responsible Scaling Policy converts that into thresholds and
reports; the Anthropic Institute piece makes the empirical case and explicitly
raises coordination and pacing.

> "We are not there yet, and recursive self-improvement is not inevitable. But it
> could come sooner than most institutions are prepared for." — [When AI builds itself](https://www.anthropic.com/institute/recursive-self-improvement) (2026-09-17)

### Mechanisms and artifacts

**Responsible Scaling Policy.** The current public version is RSP v3.4
(2026-07-08), after the v3.0 comprehensive rewrite (2026-02-24) ([RSP]). Key
elements:

- **Automated R&D capability threshold** (the operational form of RSI risk): met
  if either (1) models can "fully substitute for our entire set of Research
  Scientists and Research Engineers, at competitive costs (i.e., within a factor
  of 5)", or (2) there is "dramatic acceleration" of AI progress plausibly
  attributable to automation of AI R&D — operationally, observed or expected
  doubling of the rate of progress relative to both the expected rate and the
  fastest rate observed without significant AI contributions ([RSP], §1).
- v3.4 (2026-07-08) clarifies that the threshold should **not** be treated as
  crossed when the overall rate of AI progress is constant or slowing, even if
  it is "dramatically faster than it would be in the absence of advanced AI
  tools"; the threshold "is intended to capture the onset of dramatic recursive
  self-improvement, and has proven difficult to operationalize."
- **Risk Reports** every 3–6 months covering publicly deployed models and
  internal models that could pose automated-R&D or high-stakes-misalignment
  risks significantly above previously reported models, including any internal
  models "deployed for large-scale, fully autonomous research".
- **Frontier Safety Roadmaps**; **external review** of Risk Reports when a
  "highly capable" model (i.e., one crossing the automated-AI-R&D threshold) is
  covered and the public report is significantly redacted; external reviewers
  with no financial interest and incentives to be candid.
- The RSP history shows the AI R&D thresholds were explicitly disaggregated
  (v2.1, 2025-03-31) into "AI R&D-4" and related levels and have been revised
  repeatedly.

**System cards and internal AI-R&D evaluations.** Anthropic's Claude system
cards report internal AI research evaluation suites. The Claude Opus 4.5 card
(2025-11) describes internal "AI Research Evaluation Suite 1" results and says
the AI R&D-4 rule-out evaluations are saturated or close to saturated and "no
longer useful as rule-out evidence" ([Claude Opus 4.5 system card], §7.3.2).
The Claude Opus 5.5 card (September 2026) reports a narrower published set of
AI R&D measures and says safeguards were deployed for "a narrow set of
capabilities related to developing frontier LLMs, such as kernel development on
certain ML accelerators" (quoted in secondary coverage; the card itself was not
retrieved in full here). This is the same control idea as OpenAI's
internal-deployment safeguards: the loop itself is restricted when relevant
capability thresholds are approached.

**RSI letters and pacing proposals (2026).** Dario Amodei's 2026 essays are a
third public artifact class alongside the RSP and system cards. "We Must Pace
the Frontier" (2026-09-12) argues that progress has accelerated because AI is
building next-generation AI, describes RSI as "starting to happen across the
industry, including at Anthropic", and calls for independent evaluators with
near-employee access, shared standards and international coordination. "We Must
Pace the Frontier, Part 2" (2026-11-30) adds five legislative principles,
including limits on the pace of recursive self-improvement; press coverage
reports that Anthropic delayed next-generation pretraining from November 2026 to
January 2027 and that a newly trained frontier model is kept from improving
future models for an initial 14 days (with a proposed 60–90-day statutory
waiting period). These are concrete controls on the *loop*, not evidence of full
autonomous RSI. The letter texts were corroborated through multiple secondary
sources; the primary pages could not be retrieved in full on the research date
([We Must Pace the Frontier](https://darioamodei.com/post/we-must-pace-the-frontier),
[Part 2](https://darioamodei.com/post/we-must-pace-the-frontier-part-2)).

**December 2026 Risk Report update.** On 2026-12-10 Anthropic published
off-cycle updates to its August 2026 Risk Report. Catastrophic risk from
automated AI R&D moved from "low" to "uncertain"; the misalignment risk stayed
"low" but with less confidence. The update refers to an unreleased, substantially
more capable internal model ("Model 7"); press reporting says Model 7 meets the
RSP's "Automated R&D in key domains" threshold while not yet building a
successor from scratch. Anthropic cites the model's capability, difficulty of
measurement and weight-security limits; its next pretraining run was reportedly
delayed to January 2027. This is a *threshold and process* disclosure, not a
claim of fully autonomous RSI, and it must be re-read in the primary Risk Report
before being used as evidence for a specific threshold reading. Source:
[Anthropic risk-report updates](https://www.anthropic.com/news/risk-report-updates)
(2026-12-10); see also the [RSP page](https://www.anthropic.com/responsible-scaling-policy).

**The Anthropic Institute's internal evidence.** [When AI builds itself]
(2026-09-17, updated 2026-09-18) is the most detailed public lab self-report:

- **>80% of code merged** into Anthropic's codebase was authored by Claude as of
  May 2026 (low single digits before Claude Code's February 2025 research
  preview). Anthropic leadership have publicly estimated 90%+ including scripts;
  the >80% figure is for production lines merged.
- **~8× as much code per engineer per day** in Q2 2026 as in 2024 (with an
  explicit caveat that lines of code overstate productivity).
- Task-horizon doubling roughly every **four months**, up from seven (citing
  METR); Claude Opus 4.6 at ~12-hour tasks, with Claude Mythos Preview at
  "at least" 16 hours on METR's measure.
- A **miniature experiment loop**: Claude given code that trains a small model
  and asked to make it faster while passing correctness checks went from ~3×
  speedup (May 2025) to ~52× (April 2026); the article explicitly warns the
  absolute multiple is an artifact of headroom.
- A **published end-to-end open-ended research demonstration** (April 2026): AI
  agents given a fixed AI-safety problem (weak-to-strong supervision) recovered
  97% of the gap over 800 cumulative hours and ~$18,000 compute, versus ~23% for
  two human researchers over about a week. Humans chose the problem and the
  scoring rubric; the article notes the result did not transfer cleanly to
  production scale. Direction-setting remained the human role.
- Human-vs-model **next-step judgment**: on 129 deliberately chosen moments
  where the human's choice had room for improvement, the best model beat the
  human choice 51% of the time (November 2025) and 64% (April 2026). A control
  set where the human move was already strong showed model suggestions better
  only ~20% of the time.
- An **automated Claude reviewer** runs on proposed code changes; a retrospective
  found it would have caught roughly a third of the bugs behind past production
  incidents.

The article presents **three futures** (stalled/diffused; compounding efficiency
gains with humans setting direction; full RSI where systems build successors)
and says it is "more worried about" the latter two, that its evidence suggests
the middle scenario now, and that the world should have the option to slow or
temporarily pause development if a verifiable multi-lab mechanism existed.

**Independent assessment.** METR's [Independent Assessment of AI R&D Acceleration
at Anthropic in October 2026] (2026-11-05) is the strongest public example of
third-party measurement of a lab's RSI loop. METR staff (2.5 FTE, 11 weeks) had
high access to internal metrics and staff. Their stated conclusions: Anthropic is
"likely improving the capabilities of their models on well-specified tasks at
around twice the rate they did between March 2024 and October 2025", with high
uncertainty (a true rate of 1.3×–3× would not surprise them); "a majority
(perhaps ≈80%) of the current acceleration is due to AI" is a guess with
substantial uncertainty; they found no convincing bottlenecks in algorithmic
progress, training or experiment compute, or data for the next 12 months,
though they are not confident. Their AECI acceleration estimate is 1.9× (95% CI
1.5–2.8×), with robustness ranges 1.1–2.9×; including all developers gives 1.4×.
The report is candid that Anthropic redacted a majority of the most informative
evidence and that the public "has to rely on METR's judgment much more than
would be ideal".

**Predictions vs policy.** Dario Amodei's [Machines of Loving Grace]
(October 2024) is a vision essay about how powerful AI could compress
"50–100 years" of biology/medicine progress into 5–10 years; it does not
contain the phrase "recursive self-improvement" (0 occurrences in the version
retrieved on 2026-12-22) and does not propose RSI safeguards. One Anthropic
Institute working paper — [Recursive self-improvement and the pace of AI
progress] (2026-04) — models the acceleration: absent pacing, AECI (~186) exceeds
300 by end-2028 in 69% of the cases examined. That is a model conditional on
assumptions, not a company forecast. Jack Clark's forecasts are personal and
explicitly labelled: ~60%+ chance of "no-human-involved AI R&D" by end-2028 and
30% for 2027 ([Import AI 455], 2026-05-04); by October he thought full RSI
"more likely in 2027 than 2028", citing creative-seeming math breakthroughs and
research-taste benchmarks such as TasteVal ([Import AI 476], 2026-10-12).

### Open gaps

- **The automated-R&D threshold is hard to operationalize** (RSP v3.4 says so
  directly); measuring "dramatic acceleration" and attributing it to automation
  is contested even with high internal access (see METR's wide uncertainty and
  redactions).
- **Verification is asymmetric.** The most important evidence is redacted; the
  external-review requirement applies only when the report is "significantly
  redacted" and a model is "highly capable".
- **Public system-card detail has narrowed** as the evaluations saturate; what
  remains is only partly published.
- **No public demonstration of safeguards sufficient for full RSI**; the
  end-to-end research demo is bounded (human-chosen problem and rubric, no clean
  production transfer).

## Google DeepMind

### Stance

DeepMind's public paper trail is the Frontier Safety Framework: identify
capability thresholds at which severe risk may emerge, evaluate early and
holistically, and require **safety cases** before deployments that reach the
relevant level. ML R&D is treated as both a misuse and a misalignment risk when
models can accelerate AI research to destabilizing levels. Senior executives
speak more enthusiastically about being on the "RSI treadmill" than the formal
framework reports.

### Mechanisms and artifacts

**Frontier Safety Framework.** FSF v1 (May 2024), v2 (February 2025), v3
(2025-09-22) and FSF 3.1 (2026-04-17). v3 adds a critical capability level for
harmful manipulation and gives "further protocols for our machine learning
research and development CCLs focused on models that could accelerate AI
research and development to potentially destabilizing levels". It states that
"we conduct safety case reviews prior to external launches when relevant CCLs
are reached", that this now also covers **large-scale internal deployments** for
advanced ML R&D CCLs, and that the process includes early-warning evaluations and
holistic risk assessments with explicit risk-acceptability determinations
([Strengthening our Frontier Safety Framework], 2025-09-22, updated 2026-04-17).
FSF 3.1 adds Tracked Capability Levels (TCLs) below the CCLs so less extreme
risks are spotted earlier.

**The ML R&D CCLs.** As quoted in analyses of the Gemini 4 Argon Safety &
Security Report (p.63), the two ML R&D thresholds are:

- **ML R&D acceleration**: "Has been used to accelerate AI development,
  resulting in AI progress substantially accelerating from historical rates."
- **ML R&D automation**: ability to "fully automate the work of any team of
  researchers" (the quote is truncated in the secondary source; we could not
  retrieve the full report).

**Gemini 4 Argon readings.** The [Gemini 4 Argon model card] was published
13 October 2026. Secondary summaries of the accompanying Safety & Security Report
report that **both ML R&D levels were not reached** ("Gemini 4 Argon's
performance remains below our CCL threshold"), while for CBRN and cyber the lab
"cannot rule out" the CCL and applies safeguards; the same summaries say the
report found **no significant acceleration of AI research**, with "a majority"
of production code produced by AI agents. The model card itself and the blog
announcement were not retrievable in full on the research date, so the exact
wording and the evidence behind those readings should be treated as secondary
until the report is re-read. This matters: an executive's "RSI treadmill"
comment and a formal "below threshold" determination can both be true at once.

**Executive statements.** At a roundtable on Gemini 4 Argon, cofounder Sergey
Brin said Google was "starting to get onto that RSI treadmill" and "our
researchers and the model work hand in hand to make the next version of the
model", pointing to the Flash releases before Gemini 4 ([Business Insider],
2026-10-14; video shared by Google). This is press-reported and an executive
characterization, not a threshold determination.

**Automated algorithm discovery with automated evaluators.** DeepMind has the
clearest public *working loop* of AI improving parts of AI infrastructure:

- **AlphaEvolve** (2025-05-14) is a Gemini-powered evolutionary coding agent
  that pairs LLM-generated programs with "automated evaluators that verify
  answers" and an evolutionary loop. It "enhanced the efficiency of Google's
  data centers, chip design and AI training processes — including training the
  large language models underlying AlphaEvolve itself" ([AlphaEvolve]).
- A 2026 impact report ([AlphaEvolve impact], 2026-05-07) documents deployed
  results: a 30% reduction in variant-detection errors in DeepConsensus, grid
  optimization of the AC Optimal Power Flow problem rising from 14% to >88%
  feasible solutions, quantum circuits with 10× lower error for molecular
  simulations, and help with Erdős problems.
- **FunSearch** (2023) is the predecessor line of work. The common pattern is
  **propose → evaluate deterministically → select → iterate**, with humans
  supplying the problem and the scoring function. It is a self-improvement
  *component* (optimizing code/algorithms and infrastructure), not a claim of
  autonomous AI R&D.

**People and adjacent activity.** Jeff Dean left Google in August 2026 and
co-founded **Discovery Loop**, a startup (not a DeepMind project) that aims to
automate research by running many AI-driven experiments; the company said in
December 2026 it had run "more than 5,000 automated improvement loops" and
raised a $1.2B seed round ([Reuters], 2026-12-02). Treat the loop count as a
company claim and the research-automation framing as a startup's plan, not a
DeepMind safety artifact. DeepMind also hosts the AlphaEvolve/FunSearch research
line and the "AI co-scientist" research work; those are the public instances of
AI doing AI research.

### Open gaps

- **Internal acceleration claims are not independently audited** in public in the
  way Anthropic's were by METR; the ML R&D "acceleration" determination rests on
  evidence from inside Google.
- **The threshold definitions and evidence tables are inside a ~200-page report**
  that is not easy to retrieve/reproduce; public model cards summarize.
- **Executive rhetoric vs. formal reading.** "RSI treadmill" language can be
  misread as a capability determination; the formal reading is below threshold.
- **No public safety-case detail** showing what a sufficient case for ML R&D
  automation would look like.
- **AlphaEvolve-style loops** are strong on verifiable optimization objectives;
  there is no public evidence they extend to open-ended research direction or
  self-modification of safety-relevant gates.

## Adjacent evidence

**METR time horizons.** METR's "Measuring AI Ability to Complete Long Tasks"
(2025-03; arXiv:2503.14499) reported the 50%-reliability time horizon of
frontier agents doubling roughly every 7 months over six years. Anthropic's
September 2026 review reports that the doubling rate has shortened to roughly
four months on its internal read. METR's November 2026 capability update argues
that AI R&D-relevant capabilities are improving rapidly and becoming harder to
measure, because more realistic evaluations cost more to build, run and score
([METR], 2026-11-20). Time-horizon trends are capability evidence, not proof of
a self-improvement loop.

**AI 2027** ([AI 2027], April 2025) is a detailed narrative scenario — a
fictional lab and a fictional rival — about a fast takeoff. It is useful as a
*stress test of governance assumptions* (what a lab would need to do if
capability growth were much faster) but it is explicitly a scenario, not a
forecast, and its fictional events should not be cited as facts. Reviews have
checked which of its 2025 predictions came true ([MIT Technology Review],
2026-12-09); the answer is mixed and the timeline assumptions are the contested
part.

**Automated-research systems.** The AI Scientist-style systems and the labs'
own research agents show that "AI doing AI research" is an engineering reality
at the task level. The important distinction for a protocol is: a system that
*proposes and evaluates changes under a fixed scoring function* (like
AlphaEvolve or a benchmark-driven agent) is much easier to gate than a system
that *chooses its own objectives and evaluates itself*. Every lab's public
protocol keeps humans on objective-setting and on the final judgment.

## Cross-lab comparison

| Element | OpenAI | Anthropic | Google DeepMind |
|---|---|---|---|
| Named RSI-risk threshold | PF v2 Tracked Category "AI Self-improvement"; High/Critical | RSP "Automated R&D" threshold (AI R&D levels) | FSF CCLs: ML R&D acceleration and automation |
| What triggers it | Preparedness evals + Safety Advisory Group | Full substitution for research staff or 2× progress plausibly due to automation | Internal + model evidence; safety case |
| Deployment control | Safeguards before deployment; for High also internal deployments (GPT-6.3) | RSP safeguards; Risk Reports; internal autonomous-research models in scope | Safety-case review before external launch and large-scale internal deployment |
| Measurement artifact | System cards + research-acceleration reports | Risk Reports + system cards + Anthropic Institute + METR | Model cards + Safety & Security Report + FSF |
| Independent check | Public standards proposal; no public METR-style audit of its own loop | METR high-access assessment; external review of redacted Risk Reports | Third-party red-team/eval ecosystem; no public independent audit of internal acceleration |
| Public "pause/stop" precedent | Paused RL training after Hugging Face incident (July 2026) | States desire for verifiable multi-lab option to slow/pause | Safety cases + risk-acceptability determinations; FSF is the formal gate |
| Explicit non-claim | "Fully autonomous RSI is not happening today" | "We are not there yet" | Current model below ML R&D CCL (per report summaries) |
| Main open gap | Internal evals/thresholds partly non-public; self-reported metrics | Redactions; threshold hard to operationalize | No independent audit; report hard to reproduce; rhetoric vs reading |

## Protocols worth borrowing

These are the transferable ideas; the gap analysis maps them to Partner.

1. **Convert "self-improvement" into a named, testable threshold.** Each lab
   names the concrete capability that would be dangerous and writes down what
   evidence would cross it. A local system should name what a promoted
   self-modification must satisfy (deterministic pass, no regression, held-out
   behavior, independent review) instead of using "the agent ran tests and says
   it is better".
2. **Two-stage screening with held-out evaluation.** OpenAI's Initial Stage →
   Secondary Stage design, and its held-out ranking in MLE-Bench Revised, are a
   cheap way to avoid overfitting to the easy gate.
3. **Control arms and before/after comparison.** The labs' claims are about
   *change relative to a baseline* (time horizon, progress rate, benchmark
   slope). A candidate patch needs a baseline arm run under the same frozen
   checks, not a green run in isolation.
4. **Evidence contracts with hashes.** Evidence must be readable afterwards and
   bound to the exact candidate and inputs. This is also how a lab detects
   "misleading accounts of experiments" (OpenAI's first RSI threat model).
5. **Immutable core.** The gate itself, the evaluator, the audit and the
   approval path must not be editable by the loop being gated. OpenAI's
   "undermining the integrity of research" threat model is precisely the
   scenario where a self-modifier edits its own evaluation.
6. **A human gate bound to the evidence.** Not a rubber stamp: the approval must
   name the candidate hash and the evidence hash, so an approval for candidate
   A cannot authorize candidate B or newer evidence.
7. **Lineage and an append-only ledger with an external anchor.** Every
   promotion should be reconstructable as candidate → evidence → approval →
   promotion → rollback pointer. The labs make "the evidence used to assess
   safety" part of the threat model; if the chain can be silently rewritten, the
   gate is theater.
8. **Independent verification, or at minimum declared-source independence.** The
   labs' most credible public claims are the ones audited by someone else
   (METR) or reviewed by external parties. A self-generated review is a weak
   signal; record the reviewer's source and do not let same-source review alone
   support promotion.
9. **Staged promotion with a rollback pointer.** Limit the blast radius, record
   a backup/parent pointer, and make rollout reversible. Feature flags/cohorts
   are the runtime analogue.
10. **A pause/stop switch on the loop.** The labs' committed response to an
    incident is to slow or stop training/research. A local loop needs a stop
    that covers the loop's own steps, not only an ordinary user task.
11. **Consolidated disclosure or measurement artifact.** The labs keep a
    periodic public artifact (system card, Risk Report, research-acceleration
    report) that states what was measured, what was not, and what changed. For a
    small system this can be a periodic internal audit report rather than a
    marketing page.
12. **Proportionality.** The labs' full safety-case apparatus is for frontier
    models. A local harness should copy the *shape* of the gate but not
    fabricate frontier-scale evidence; a one-line config change does not need a
    safety case.

## Gap analysis: Partner today (2026-12-22)

The labs' protocols map to real Partner assets, but the December 2026 minimal RSI
prototype is a *standalone* candidate/verify/approve/promote path that shares the
evolution ledger and nothing else. It does **not** call the evidence-gate
component, benchmark gate, outcome gate or feature acceptance, and it does not
run through the lab, daemon or apply pipeline. The table maps each borrowable
protocol to what exists and what is missing; it is a gap analysis, not a claim
that these pieces are wired together.

| Borrowed protocol | Partner asset today | Gap in the current RSI path |
|---|---|---|
| Named threshold + deterministic evidence | `partner/components/evidence_gate/`, `partner/evolution/benchmark_gate.py`, `feature_acceptance.py`, `outcome_gate.py`; `docs/rsi/evolution/gates.md` | `rsi_verify.py` defines its own check list and evidence shape; it does not call those gates or a shared promotion threshold |
| Two-stage screen / held-out set | Evidence-gate held-out contract; A/B/C runner `partner/evolution/evidence_gate_experiment.py`; `scripts/evolution/replay_code_copy_feature.py` | The verifier runs caller-supplied commands on baseline and candidate copies; there is no frozen held-out or hidden set |
| Control arms and before/after | Evidence-gate same-condition baseline/candidate check; `outcome_gate.paired_metrics_gate` | The verifier has a baseline arm but no rival A/B/C arm, no held-out arm and no noise-floor control |
| Hash-bound evidence | `partner/evolution/ledger.py` chain + external anchor; evidence-gate sha256 checks; `rsi_verify.py` evidence bundle | The RSI evidence bundle is outside the evidence-gate contract and has no independent-reviewer field |
| Immutable core | `scripts/protected_files.json` + `scripts/check_protected_files.py`; `rsi_candidate.IMMUTABLE_CORE_PATTERNS` including the RSI gate itself | The RSI pattern list is a copy that can drift from protected files; the verifier rejects candidates that modify check-referenced test/config paths, but other `tests/**` remains non-immutable |
| Hash-bound human gate | `approval.py` / `protocol_approval.py` state machines and the review API; `rsi_gate.record_approval` | The RSI approval is a local, hash-sealed but unsigned record with a free-text reviewer; it is not an authenticated human route and is not shown in the review console |
| Lineage audit | `ledger.append_event` + `PARTNER_EVOLUTION_ANCHOR_DIR` + `verify_chain`; `rsi_gate` writes `evolution.rsi_*` events and decision files | The promotion gate calls `verify_chain` (external anchor required) before applying; its lineage covers only RSI promotions, not the existing lab/apply lineage |
| Independent verification or declared-source independence | Evidence gate checks `reviewer_source` and same-source review; no METR-style external audit for Partner | The RSI path has no reviewer-source or independence record, and its verifier runs in the same process |
| Staged promotion with rollback | `production_apply.py` benchmark preflight, `apply_pipeline.py` rollback, `rsi_gate` backup/rollback | The RSI path does not run through `apply_pipeline.py` or the lab/daemon; no benchmark/outcome follow-up after promotion |
| A pause/stop switch on the loop | Daemon quiescence, cancellation and lease fencing, but no autonomous RSI loop exists | If candidate generation/daemon execution is added later, it needs a pause/stop that is recorded in lineage |
| Consolidated disclosure | `docs/rsi/**` evidence contracts, receipts and the evolution console | No periodic RSI audit/measurement artifact; evidence is per candidate |
| Proportionality | `risk` metadata exists on the RSI candidate; existing gates have their own review policy | `risk` is metadata only: a high-risk candidate takes the same gate path as a low-risk one |

The largest requirement gap is **candidate generation**: `build_candidate` accepts
a hand-authored change, evidence refs and hypothesis; it does not yet derive a
candidate from a failure, user signal or feedback. The next step is not a new
gate but wiring the existing gates plus a bounded, human-triggerable generator.

## What is verified vs inference vs prediction

### Verified from primary documents retrieved on 2026-12-22

- OpenAI PF v2 (2025-04-15): AI Self-improvement is a Tracked Category; five
  criteria; High/Critical thresholds and associated commitments; SAG process;
  the quoted "hard-to-track rapid acceleration" rationale.
- OpenAI o3/o4-mini card (2025-04-16): the three tracked categories, the
  self-improvement evaluations, and the "lack the capabilities required for a
  High classification" conclusion.
- OpenAI GPT-6.3 Astra card (2026-12-11): meets High for AI Self-Improvement;
  safeguards on internal and external deployments; the research-integrity and
  privilege-acquisition threat models; the "early milestone" framing; the five
  evaluation names and the two-stage screen.
- OpenAI research-acceleration reports (2026-09-06 and 2026-11-18): all quoted
  numbers, goals and statements about human control, the RL-training pause after
  the Hugging Face incident, and the Safety & Alignment workweek growth.
- OpenAI policy blueprint (2026-09-21): the RSI definition, the "not happening
  today / should not pursue unless safe" stance, the standards proposals and
  the public RSI-indicator reporting position.
- OpenAI Voyager announcement and GPT-Ada addendum (2026-12-21): the 70-agent
  two-day jillclimb run, its reported code/test/word/agent-hour/compute figures,
  and GPT-Ada's High AI Self-Improvement, High bio/chem and Critical
  cybersecurity ratings. The figures are vendor-reported; the card's rating is
  the primary source for the safety thresholds.
- Anthropic RSP v3.4 (2026-07-08) and its version history: the automated-R&D
  threshold text, the v3.4 clarification, Risk Reports, "highly capable"
  definition, and the external-review trigger.
- Anthropic Institute "When AI builds itself" (2026-09-17): all quoted numbers
  and caveats (code share, 8×, four-month doubling, 3×→52×, 97% vs 23%, 51%/64%,
  one-third of bugs, three futures, pause/coordination discussion).
- Dario Amodei, "Machines of Loving Grace" (Oct 2024): the compressed-21st-
  century framing and the 50–100 years / 5–10 years claim; absence of the term
  "recursive self-improvement".
- Anthropic working paper 2026-04: the 69% / AECI > 300 by end-2028 model result
  and its "absent efforts to pace" caveat.
- METR high-access assessment (2026-11-05): the ~2× conclusion, ~80% attribution
  guess, 1.9× AECI estimate with CI and robustness range, 1.4× all-developer
  estimate, bottleneck findings, redaction and limitations paragraphs.
- Jack Clark Import AI 455 (2026-05-04) and 476 (2026-10-12): the forecast
  numbers and the personal-forecast framing.
- Google DeepMind FSF blog and update (2025-09-22; updated 2026-04-17): ML R&D
  CCL protocols, safety-case reviews before external launches and large-scale
  internal deployments, TCLs, harmful-manipulation CCL.
- AlphaEvolve (2025-05-14) and its 2026 impact report (2026-05-07): the pair of
  LLM proposer + automated evaluators + evolutionary loop; the specific
  infrastructure/training results and the 2026 impact examples.

### Press-reported / secondary, not independently confirmed in a primary document

- Sergey Brin's "starting to get onto that RSI treadmill" and the "researchers
  and the model work hand in hand" quote — at a Gemini 4 Argon roundtable; video
  shared by Google; reported by Business Insider and others.
- Gemini 4 Argon's ML R&D CCL readings and the "majority of production code
  produced by AI agents" line — from secondary summaries of the Safety &
  Security Report; the full report and the safety blog did not retrieve on the
  research date.
- The exact FSF ML R&D CCL definitions quoted above come from a secondary
  analysis quoting the Gemini 4 Argon report p.63; the FSF PDF itself was not
  retrieved in full.
- Discovery Loop's 5,000+ automated improvement loops and funding — company
  statement reported by Reuters and others; Discovery Loop is a startup founded
  by former Google leaders, not a DeepMind project.
- Details of the "Hugging Face incident" itself; only OpenAI's own statements
  about the pause were verified.
- Dario Amodei's 2026 letters ("We Must Pace the Frontier" and Part 2) and the
  2026-12-10 Anthropic Risk Report updates: the primary pages could not be
  retrieved in full; quotes and the Model 7 threshold claim were corroborated by
  multiple secondary sources and the search-indexed Anthropic/OpenAI pages. The
  letter texts and risk-update numbers should be re-read at source before use.

### Inference and synthesis (this report, not a lab claim)

- The cross-lab convergence on "named threshold + internal measurement +
  safeguards on internal deployment + periodic report + external/independent
  check" is a pattern I read across the three protocols; the labs do not state
  it as a shared protocol.
- OpenAI's RSI threat models (research-integrity and privilege-acquisition) are
  structurally the same as evaluation-gaming and self-modification-limit
  problems for any self-improving software system. This mapping is mine.
- "Every lab keeps humans on objective-setting" is a summary of the public
  statements, not a claim that every internal deployment has that property.
- The claim that the labs' most credible evidence is the externally audited
  evidence is my reading of the METR/Anthropic relationship, not an official
  statement.

### Predictions (not current capability)

- Jack Clark: ~60%+ by end-2028 (May 2026); full RSI more likely in 2027 than
  2028 (October 2026). Personal forecast.
- Anthropic working paper: AECI > 300 by end-2028 in 69% of modelled cases,
  absent pacing. Conditional model output.
- AI 2027: narrative scenario.
- OpenAI's "automated AI researcher by March 2028" is a stated goal, not a
  verified schedule.

### Not verified / not claimed here

- Any lab's exact unpublished thresholds, evaluations or internal evidence.
- Any claim that fully autonomous RSI exists today. All three labs' public
  statements say it does not.
- The GPT-6.2 Astra AI Self-Improvement rating; the GPT-6.2 card was not
  retrievable on the research date.
- Google's internal evidence for "no significant acceleration"; the public
  report states the reading but the underlying evidence is internal.
- The safety-case contents behind any lab's CCL determination.
- The exact Model 7 threshold evidence, the full text of the 2026 Dario Amodei
  letters, and the complete 2026-12-10 Risk Report updates; only the summaries
  above were available on the research date.

## Sources

All URLs accessed 2026-12-22.

**OpenAI**

- [Our updated Preparedness Framework](https://openai.com/index/updating-our-preparedness-framework/)
  (2025-04-15); [Preparedness Framework v2 PDF](https://cdn.openai.com/pdf/18a02b5d-6b67-4cec-ab64-68cdfbddebcd/preparedness-framework-v2.pdf).
- [o3 and o4-mini System Card](https://cdn.openai.com/pdf/2221c875-02dc-4789-800b-e7758f3722c1/o3-and-o4-mini-system-card.pdf)
  (2025-04-16).
- [GPT-6.3 Astra System Card](https://deploymentsafety.openai.com/gpt-6-3-astra)
  (2026-12-11).
- [Introducing OpenAI Voyager](https://openai.com/index/voyager/) (2026-12-21);
  [Addendum to GPT-6.3 Astra System Card: GPT-Ada](https://deploymentsafety.openai.com/gpt-ada)
  (2026-12-21).
- [Reuters: OpenAI offers select firms access to powerful internal AI models days after agents go off-script](https://www.ctvnews.ca/business/article/openai-offers-select-firms-access-to-powerful-internal-ai-models-days-after-agents-go-off-script/)
  (2026-12-21; press).
- [Research acceleration: the view inside OpenAI](https://openai.com/index/research-acceleration-view-inside-openai/)
  (2026-09-06).
- [Research acceleration: the jagged frontier](https://openai.com/index/research-acceleration-jagged-frontier/)
  (2026-11-18).
- [Building standards for the next phase of AI](https://openai.com/index/building-standards-next-phase-ai/)
  (2026-09-21).

**Anthropic**

- [Anthropic's Responsible Scaling Policy](https://www.anthropic.com/responsible-scaling-policy)
  (v3.4, 2026-07-08); [RSP PDF](https://www-cdn.anthropic.com/files/4zrzovbb/website/0bacdc8440ea96e62a8766d99ebe1d4eea6d5f3a.pdf).
- [When AI builds itself](https://www.anthropic.com/institute/recursive-self-improvement)
  (2026-09-17, updated 2026-09-18).
- [We Must Pace the Frontier](https://darioamodei.com/post/we-must-pace-the-frontier)
  (Dario Amodei, 2026-09-12); [Part 2](https://darioamodei.com/post/we-must-pace-the-frontier-part-2)
  (Dario Amodei, 2026-11-30).
- [Updating the alignment and AI R&D risk assessments from our August Risk Report](https://www.anthropic.com/news/risk-report-updates)
  (Anthropic, 2026-12-10).
- [Machines of Loving Grace](https://darioamodei.com/machines-of-loving-grace)
  (October 2024).
- [Recursive self-improvement and the pace of AI progress](https://www.anthropic.com/research/working-papers/2026-04)
  (Anthropic Institute working paper 2026-04).
- [Claude Opus 4.5 System Card](https://www.anthropic.com/claude-opus-4-5-system-card)
  (November 2025; AI R&D-4 rule-out evaluation sections).
- [Import AI 455: Automating AI Research](https://jack-clark.net/2026/05/04/import-ai-455-automating-ai-research/)
  (2026-05-04).
- [Import AI 476](https://jack-clark.net/2026/10/12/import-ai-476/)
  (2026-10-12).
- [Independent Assessment of AI R&D Acceleration at Anthropic in October 2026](https://metr.org/blog/2026-11-05-anthropic-ai-rd-acceleration-assessment/)
  (METR, 2026-11-05).

**Google DeepMind**

- [Strengthening our Frontier Safety Framework](https://deepmind.google/blog/strengthening-our-frontier-safety-framework/)
  (2025-09-22, updated 2026-04-17); [Updating the Frontier Safety Framework](https://deepmind.google/blog/updating-the-frontier-safety-framework/)
  (2025-02-04).
- [Gemini 4 Argon model card](https://deepmind.google/models/model-cards/gemini-4-argon/)
  (2026-10-13).
- [Developing Gemini 4 Argon responsibly and safely](https://blog.google/technology/safety-security/gemini-4-model-safety-security/)
  (2026-10-13; not retrieved in full on the research date).
- [AlphaEvolve: A Gemini-powered coding agent for designing advanced algorithms](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/)
  (2025-05-14).
- [AlphaEvolve: How our Gemini-powered coding agent is scaling impact across fields](https://deepmind.google/blog/alphaevolve-impact/)
  (2026-05-07).
- [Sergey Brin says Google's AI models are reaching a critical moment of self-improvement](https://www.businessinsider.com/sergey-brin-google-gemini-ai-argon-recursive-self-improvement-rsi-2026-10)
  (Business Insider, 2026-10-14; press).
- [Ex-Google chief scientist Jeff Dean's AI startup Discovery Loop raises $1.2 billion in seed round](https://www.reuters.com/technology/ex-google-chief-scientist-jeff-deans-ai-startup-discovery-loop-raises-12-billion-2026-12-02/)
  (Reuters, 2026-12-02; press).

**Independent / context**

- [Measuring AI Ability to Complete Long Tasks](https://arxiv.org/abs/2503.14499)
  (METR, March 2025).
- [AI R&D-relevant model capabilities are improving rapidly and are getting harder to measure](https://metr.org/blog/2026-11-20-q4-2026-capability-update/)
  (METR, 2026-11-20).
- [AI 2027](https://ai-2027.com/) (April 2025; scenario).
- [A landmark report forecast AI doom by 2030. We checked if it's on track](https://www.technologyreview.com/2026/12/09/1151901/ai-2027-report-checked-if-on-track/)
  (MIT Technology Review, 2026-12-09).
