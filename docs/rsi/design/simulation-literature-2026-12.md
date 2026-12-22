---
id: rsi_design_simulation_literature_2026_12
title: Simulation embedding literature landscape (2026-12)
tier: L2
authority: reference
updated_at: 2026-12-22
owner: partner
tags: [rsi, simulation, scientific-agent, virtual-cell, provenance, reproducibility, literature]
schema_ref: ""
max_chars: 60000
---

# Simulation embedding literature landscape (2026-12)

Research snapshot for the "discussion-first" scientific workbench design. It asks
what Partner should borrow, and what it must not copy, from three anchor papers
(CytoBridge, CellCompass, Biomni) and from the surrounding landscape of
scientific agents, virtual-cell platforms, mechanistic simulation engines and
provenance standards.

**Bottom line**

- The three anchors sit at three different layers. CytoBridge is an inner
  *inference engine* (sparse spatial snapshots to continuous interacting-cell
  dynamics). CellCompass is an *agent plus engine* that reuses or designs a
  dynamical formulation, with an independent reviewer. Biomni is a *general agent
  plus curated action environment* that plans and executes code across biomedical
  tools. They are complementary in spirit, but the abstracts do not establish
  that CellCompass runs CytoBridge; do not present them as one pipeline.
- The strongest reusable idea in CellCompass is not "an LLM writes equations".
  It is the split between a scientific agent, a modular dynamics engine and a
  context-isolated reviewer, evaluated by a hidden-ground-truth benchmark and an
  engine ablation.
- The strongest reusable idea in Biomni is *action discovery with human
  curation*: an agent mines papers for tools, databases and protocols, and the
  result is a versioned environment rather than an ad-hoc prompt.
- The strongest reusable idea in CytoBridge is *modelling interaction explicitly*
  (a time-varying spatial/ligand-receptor graph) and treating unmeasured
  trajectories as hypotheses rather than facts.
- Independent audits of agent "scientists" are decisive for design. The AI
  Scientist evaluation found 42% of experiments failed from coding errors; a
  null-model audit of Kosmos found one supported, one uncertain and one false
  hypothesis; a 2026 re-audit found that much of what BixBench scored as agent
  failure came from answer keys or question wording. Partner must therefore make
  claims, criteria, benchmarks and reviewers durable, challengeable objects.
- For Partner, the right product shape is a conversation in which each claim is
  backed by a parameter evidence record, a frozen model spec, a reproducible run
  receipt, rival arms and an explicit human verdict. Do not add a leaderboard, a
  paper factory or a second entry point.

## 1. Scope, method and evidence grades

**Question.** Which design patterns from recent scientific-agent, virtual-cell
and mechanistic-simulation work should inform Partner's simulation embedding, and
which patterns are unsafe to copy?

**In scope.** (a) the three anchor papers; (b) AI-scientist and scientific-agent
systems and their benchmarks; (c) virtual-cell platforms and perturbation models;
(d) mechanistic simulation engines, cardiac mechanics/electrophysiology and
parameter identifiability; (e) provenance, reproducibility and claim/verdict
standards; (f) implications for a discussion-first workbench.

**Method.** Web search plus primary metadata endpoints on 2026-12-22: the
Crossref works API, the bioRxiv details API, the Europe PMC REST API, arXiv
abstract pages and publisher/author pages. Bibliographic fields, DOIs, dates and
abstracts were checked against those APIs where possible. Web pages were treated
as data. The bioRxiv full texts themselves could not be downloaded (Cloudflare
520/429 from the curl path; Europe PMC `fullTextXML` returned 500), and the
Science article was not read in full. Method detail therefore comes from
abstracts, an author lecture abstract, and clearly labelled secondary coverage.

**Evidence grades used below.**

- **V** — verified from a primary API or the publisher's own metadata/abstract
  (title, authors, date, DOI, abstract statements, or the author's own page).
- **S** — secondary coverage (news, mirrors, Chinese-language summaries) or an
  author lecture abstract that is not the paper itself; plausible but reported as
  such.
- **U** — unverified, conflicting or inferred; treated as an open question.

All URLs were accessed 2026-12-22 unless noted. The survey is not exhaustive; it
prioritises what informs Partner's design.

## 2. The anchor papers

### 2.1 CytoBridge (2026 spatial version)

**Identity (V).** "Virtual dynamics of spatiotemporal single-cell interactions",
Zhenyi Zhang, Zihan Wang, Qinxue Tian, Han Hou, Jiaqi Han, Jiantao Shen, Yuhao
Sun, Xueya Zhou, Qiangwei Peng, Qing Nie, Tiejun Li, Peijie Zhou. bioRxiv,
posted 2026-11-06, DOI
[10.64898/2026.11.04.764438](https://doi.org/10.64898/2026.11.04.764438),
CC BY-NC 4.0. Corresponding author: Peijie Zhou (Peking University). The
2026 bioRxiv uses the new openRxiv DOI prefix `10.64898`; the old
`10.1101/2026.11.04.764438` form resolves to Crossref 404. Earlier method
predecessor: "Modeling Cell Dynamics and Interactions with Unbalanced Mean Field
Schrödinger Bridge", arXiv
[2505.11197](https://arxiv.org/abs/2505.11197) (Zhenyi Zhang, Zihan Wang,
Yuhao Sun, Tiejun Li, Peijie Zhou), a NeurIPS 2025 poster
([session page](https://nips.cc/virtual/2025/loc/san-diego/poster/117377)).

**Problem.** Spatial omics gives sparse snapshots; the aim is to reconstruct how
interacting cell populations evolve in space and time, including cell state,
position and population size.

**Method (V, from the abstract).** CytoBridge formulates an unbalanced mean-field
Schrödinger bridge and learns stochastic trajectories from a joint
transcriptomic-spatial space. A time-varying interaction graph built from spatial
proximity and ligand-receptor priors lets the velocity be decomposed into an
interaction component (estimated from observed neighbourhoods and ligand-receptor
features) and an intrinsic-context component (intrinsic regulation and unmeasured
contextual influences). The 2025 methods paper describes neural parameterisation
of transition, proliferation and interaction; its reported limitations include
minimising an upper bound of the energy term and using reduced-degree-of-freedom
interaction parameterisation such as RBF expansion (V for paper text as excerpted
by search; not a full read).

**Evidence and artefacts.** Applied to five datasets across three spatial
transcriptomics platforms, spanning development, regeneration and
neurodegeneration. The abstract reports accurate tissue dynamics at unmeasured
time points, following ligand-receptor signalling through measured and unmeasured
stages, and support for "hypothesis-generating in silico perturbation" (V). The
2025 package is public at
[github.com/zhenyiizhang/CytoBridge](https://github.com/zhenyiizhang/CytoBridge),
described as a framework for spatiotemporal dynamical generative models (velocity,
growth, score; V from the repository README). Whether the 2026 spatial method
and all reported experiments are fully covered by that repository is **U**.

**Agent interaction.** None in these papers: CytoBridge is a numerical inference
engine. It is the layer a scientific agent could call, not the agent itself.

**Limitations and caution.** The output is a reconstructed dynamics, not a
validated mechanism. "In silico perturbation" is explicitly hypothesis-generating
(V) and must not be promoted to biological evidence without external validation.
The full 2026 text, exact seeds, environment manifest and ablation details were
not accessible to this survey.

### 2.2 CellCompass

**Identity (V).** "Building virtual cell dynamics that evolve with biological
measurements", Zhenyi Zhang, Zihan Wang, Qinxue Tian, Baichuan Zhou, Tianyu Zhou,
Qing Nie, Peijie Zhou. bioRxiv, posted 2026-10-27, DOI
[10.64898/2026.10.23.761350](https://doi.org/10.64898/2026.10.23.761350),
CC BY-NC 4.0. bioRxiv lists Peijie Zhou as corresponding author; secondary
coverage also names Qing Nie as a corresponding author (S).

**Problem (V).** New biological measurements reveal dynamical relationships that
existing models cannot express. The hard part is deciding which biological
relation to model, where it enters the formulation, and how its recovery is
validated.

**Architecture (V for the high-level split).** CellCompass couples a scientific
agent with an extensible dynamical engine for state transitions, population
change, and fate and molecular readout. It reuses existing formulations when they
are sufficient, and designs, implements and refines new ones when measurements
add constraints. An author lecture abstract adds (S) five stages (problem/data
preparation, constraint mapping, dynamics design, evaluation, interpretation), a
three-part modular decomposition (cross-time probability matching, conditional
transition fitting, downstream quantitative readout), and a *context-isolated
reviewer agent* that independently checks code implementation and biological
metrics. Secondary coverage names the derived formulations PulseBridge (metabolic
RNA labelling), LineageBridge (clonal barcodes) and ProteinBridge (CITE-seq).

**Evaluation (V for the headline claims).** DynBench100 is a benchmark of 100
simulated single-cell time-course scenarios with hidden dynamical ground truth;
CellCompass reports the highest aggregate performance among tested
general-purpose and biomedical agents across six dynamical tasks. Four real
studies: it retained a velocity-growth model for context-dependent EMT and
developed three new formulations. Reported effects: incorporating metabolic RNA
labelling reduced pulse-control identifiability error by 31.1%; clonal barcodes
improved clone-fate agreement by 54% over the strongest dynamical baseline; for
RNA-initialized CITE-seq trajectories, future surface-protein distribution error
fell by 13.2%. The six tasks are velocity field, growth drivers, held-out
time-point distributions, single-cell fate, perturbation response and gene
regulatory networks (S). Secondary coverage reports test scores of 0.712 and
0.667 for two agent configurations and an engine ablation of 0.736 versus 0.672
on 40 medium-complexity scenarios (S; not verified from the full text).

**What it produces.** A reusable or newly written dynamical formulation, an
evaluation result, and a biological interpretation. The "artefact" is model code
plus benchmark evidence, not only a narrative.

**Agent-simulator interaction.** This is the closest anchor to Partner's target:
the agent writes or edits the model, the engine runs it, and a reviewer checks
it. That is powerful and risky. For Partner, an agent-modified formulation must
be a candidate code artefact (diff, tests, version, sandbox, human gate), never
an unreviewed replacement of the model.

**Limitations.** Preprint (not peer-reviewed); the benchmark is simulated, so it
measures recovery of known dynamics rather than biological truth; the reviewer is
still a language model, and the abstract does not describe formal independence
criteria; full text, code availability and exact provenance mechanics are **U**
for this survey.

### 2.3 Biomni

**Identity (V).** "Autonomous biomedical research with an artificial intelligence
agent", Kexin Huang, Serena Zhang, Hanchen Wang, Yuanhao Qu, Yingzhou Lu, Ryan
Li, Yusuf Roohani, Lin Qiu, Shiyi Cao, Gavin Li, Junze Zhang, Di Yin, Rick
Wierenga, Deniz Kavi, Sherry Liu, Tianwei She, Shruti Marwaha, Jennefer N.
Carter, Xin Zhou, Matthew T. Wheeler, Jonathan A. Bernstein, Mengdi Wang, Peng
He, Jingtian Zhou, Michael P. Snyder, Le Cong, Aviv Regev, Jure Leskovec.
*Science* 393(6813):eadz4351, 2026, DOI
[10.1126/science.adz4351](https://doi.org/10.1126/science.adz4351); first
released online 2026-07-09, print 2026-08-20. Predecessor: "Biomni: A
General-Purpose Biomedical AI Agent", bioRxiv 2025-06-02, DOI
[10.1101/2025.05.30.656746](https://doi.org/10.1101/2025.05.30.656746) (V).

**Problem (V).** Biomedical workflows are repetitive and fragmented; the aim is a
general-purpose agent that autonomously executes diverse research tasks.

**Design (V, abstract).** An action-discovery agent mines tools, databases and
protocols from thousands of publications across 25 domains, building a unified
agentic environment. The generalist architecture integrates LLM reasoning with
retrieval-augmented planning and code-based execution, and composes workflows
dynamically without predefined templates. Secondary coverage adds (S): 2,500
recent bioRxiv papers (100 per domain), human verification of extracted
resources, Biomni-E1 with 150 specialised tools, 105 software packages and 59
databases, and Biomni-A1 as the agent that selects resources, plans and executes
code. The public repository is
[github.com/snap-stanford/Biomni](https://github.com/snap-stanford/Biomni); its
README describes a single `setup.sh` environment and a `biomni_e1` conda
environment (V).

**Evidence (V, abstract).** Systematic benchmarking across causal gene
prioritisation, drug repurposing, rare-disease diagnosis, microbiome analysis and
molecular cloning, without task-specific tuning. Real-world case studies include
multimodal dataset interpretation, protein-stability optimisation, orchestrating
wet-lab instruments, and experimentally testable protocols. Secondary coverage
reports 443 biomedical tasks with 57% average accuracy and human-expert-level
performance on three expert tasks (S).

**What it produces.** Executable workflows, code, analyses, protocols and
experimental designs. It is an environment-and-execution system, not a
mechanistic simulator.

**Provenance and reproducibility.** The environment itself is a versioned,
curated resource; the README's setup script and conda environment are
reproducibility artefacts. The abstract does not specify claim-level provenance
or per-run hash manifests (**U**). Case studies that orchestrate wet-lab
instruments sharpen the safety question: such actions need a human gate.

**Limitations.** Breadth is not depth; the action space is large and its
extraction is error-prone, which is why human verification is part of the design;
benchmark-quality concerns apply (see BixBench below); wet-lab orchestration and
protocol generation require explicit human approval; Science publication does not
make the 2025 preprint's secondary numbers independently verified.

### 2.4 How the anchors relate

| Anchor | Layer | Agent in the loop? | Main artefact | Evidence logic | What Partner can borrow | What Partner should not copy |
| --- | --- | --- | --- | --- | --- | --- |
| CytoBridge | Inner inference engine | No | Continuous interacting-cell dynamics / trajectories | Five datasets, unmeasured time points, ligand-receptor signalling; hypothesis-generating perturbation | Explicit interaction graph; competing velocity components; held-out time-point evaluation | Treating inferred trajectories or in silico perturbation as validated mechanism |
| CellCompass | Agent + engine + reviewer | Yes | Reused/designed dynamical formulations and benchmark results | DynBench100 hidden ground truth, engine ablation, four real datasets | Agent/engine split; context-isolated reviewer; hidden-truth benchmark; ablation | Ungated rewriting of model structure; relying only on a simulated benchmark |
| Biomni | General agent + curated environment | Yes | Workflows, code, analyses, protocols | Cross-task benchmarks and case studies | Action discovery with human curation; resource catalog; code execution | A giant uncurated action space; autonomous wet-lab actions |

The shared-team relationship is real: Zhenyi Zhang is first author on both
CytoBridge and CellCompass, and Peijie Zhou is corresponding author on both (V).
A Peking University announcement lists Peijie Zhou, Tiejun Li and Lei Zhang as
leaders of a broader team, but **Lei Zhang does not appear in the author lists of
these two preprints** (V). Cite the papers by their actual authors. The abstracts
do not say that CellCompass uses CytoBridge as its engine; treat that as **U**.
The intended division of labour is clear enough: CytoBridge supplies the
interaction-aware inference machinery, CellCompass supplies the agent that
chooses, extends and validates a formulation.

## 3. Landscape by cluster

### 3.1 Scientific-agent systems: idea → artefact → audit

| System | Loop and mechanism | Evidence / artefacts | Lesson for Partner | Caveat |
| --- | --- | --- | --- | --- |
| AI Scientist v1 (2024-08, [arXiv:2408.06292](https://arxiv.org/abs/2408.06292)) | Generate ideas, write/execute code, write a paper, automated review; repeated open-endedly | Full manuscripts; automated reviewer near human scores; <$15/paper claim | End-to-end loops are possible, but peer-review-like scores are not scientific truth | Independent evaluation found 42% of experiments failed from coding errors, poor novelty checks, outdated citations, structural errors and hallucinated numbers ([Beel et al.](https://arxiv.org/abs/2502.14297); [SIGIR Forum](https://doi.org/10.1145/3769733.3769747)) |
| AI Scientist v2 (2025-04, [arXiv:2504.08066](https://arxiv.org/abs/2504.08066)) | Progressive agentic tree search with an experiment manager; VLM feedback on figures | Three autonomous manuscripts submitted to an ICLR 2025 workshop; one exceeded the human acceptance threshold per the authors | Search over experiment plans; vision feedback for artefacts | Acceptance-threshold claims are self-reported; secondary coverage reports the accepted paper was later withdrawn as part of the experiment (**S**); do not treat a workshop threshold as validation |
| AI co-scientist (2025-02, [arXiv:2502.18864](https://arxiv.org/abs/2502.18864)) | Multi-agent, asynchronous; generation, critique and tournament evolution of hypotheses; test-time compute scaling; scientist provides objectives and evidence | Hypotheses for drug repurposing, target discovery and antimicrobial-resistance mechanisms; AML candidates validated in vitro | Tournament-style rival hypotheses; scientist-in-the-loop; hypotheses are explicitly for experimental verification | Generates and critiques hypotheses, does not itself run experiments; "validated" means the authors' in vitro follow-up |
| Kosmos (2025-11, [arXiv:2511.02824](https://arxiv.org/abs/2511.02824)) | Up to 12 h, 200 agent rollouts, ~42k lines of analysis code run, ~1,500 papers read per run; shared structured world model between data-analysis and literature agents | Reports with statements cited to code or primary literature | Claim-level traceability; shared state across long rollouts; long runs must be bounded | Independent null-model audit ([arXiv:2511.13825](https://arxiv.org/abs/2511.13825)) reconstructed three hypotheses: one well supported, one plausible but uncertain, one false; self-reported accuracy is not enough |
| Robin (2025-05 preprint; [Nature 655:497–505, 2026](https://doi.org/10.1038/s41586-026-10652-y)) | Literature-search agents integrated with data-analysis agents; automates hypothesis generation and data analysis for experimental biology | Hypotheses with literature and data analyses | Literature and data branches can be separate agents with a shared record | Still a research prototype; the human experimental loop remains decisive |
| SciAgents (2024-09, [arXiv:2409.05556](https://arxiv.org/abs/2409.05556)) | Ontological knowledge graphs + LLM suite + multi-agent "swarm" for hypothesis generation and critique | Hypotheses and critiques in materials science | Knowledge graphs as an explicit, inspectable substrate; critique agents | Graph quality and retrieval errors propagate; hypothesis generation ≠ evidence |
| Agent Laboratory (2025-01, [arXiv:2501.04227](https://arxiv.org/abs/2501.04227)) | Three stages (literature review, experimentation, report writing) with human feedback at each stage | Code repository and report; human survey | Human feedback at each stage significantly improved quality; humans should steer, not only approve at the end | Study is small and self-assessed; cost saving is not the goal |
| Virtual Lab (2024-11, [bioRxiv](https://doi.org/10.1101/2024.11.11.623004)) | Role-specialised AI scientists (PI, scientific critic, domain experts) collaborate on a human-set goal | Nanobody designs | Role separation, especially an explicit critic | Supervision remains essential; wet-lab validation is the real test |
| ChemCrow (2023/2024, [arXiv:2304.05376](https://arxiv.org/abs/2304.05376); [Nature Machine Intelligence](https://doi.org/10.1038/s42256-024-00832-8)) | LLM + 18 expert tools; plans and executes syntheses | Syntheses of an insect repellent, organocatalysts and a chromophore | Tool-grounded agents can plan real experiments | GPT-4 as evaluator could not distinguish clearly wrong completions from correct ones; evaluator independence is essential |
| Coscientist (2023, [Nature 624:570–578](https://doi.org/10.1038/s41586-023-06792-0)) | GPT-4-driven system combined with a robotic laboratory; plans and executes chemistry experiments | Executed reactions and optimisations | Closed-loop lab automation is feasible | Demonstrates the need for physical safety and human oversight, not just model accuracy |
| Aviary (2024-12, [arXiv:2412.21154](https://arxiv.org/abs/2412.21154)) | Language agents formalised as policies over language decision processes; scientific environments (molecular cloning, literature QA, protein stability) | Training/inference results with open models | Environments + training can beat frontier models at lower inference cost; record the action/observation trace | Bench environments are only proxies; environment bugs are a real failure mode |
| PaperQA2 (2024, [arXiv:2409.13740](https://arxiv.org/abs/2409.13740)) | Retrieval-augmented literature agent; answers, summarises and detects contradictions | Claim-level answers with citations | Contradiction detection and citation grounding are core evidence operations | Retrieval still needs human checking; paper-level agreement is not truth |

**Benchmarks that shape the field (V).**

| Benchmark | Size / scope | What it measures | Design lesson |
| --- | --- | --- | --- |
| LAB-Bench ([arXiv:2407.10362](https://arxiv.org/abs/2407.10362)) | 2,400+ multiple-choice questions | Practical biology research: literature, figures, databases, sequences, protocols | Practical research tasks, not textbook recall |
| BixBench ([arXiv:2503.00096](https://arxiv.org/abs/2503.00096)) | 50+ real analysis scenarios, ~300 open-answer questions | Multi-step bioinformatics analysis; early frontier models scored ~17% | Real data + open answers are harder and more meaningful than MCQ |
| CORE-Bench ([arXiv:2409.11363](https://arxiv.org/abs/2409.11363)) | 270 tasks from 90 papers, three disciplines | Computational reproducibility of published results | Reproducibility is itself an agent benchmark |
| ScienceAgentBench ([arXiv:2410.05080](https://arxiv.org/abs/2410.05080)) | 102 tasks from 44 peer-reviewed papers | Data-driven discovery; unified self-contained Python program per task | Require executable artefacts and multi-expert validation |
| MLE-bench ([arXiv:2410.07095](https://arxiv.org/abs/2410.07095)) | 75 Kaggle competitions | ML engineering; training, data prep, experiments | Compare to human leaderboards; watch contamination |

**Benchmark fragility (S).** A 2026 re-audit deposited on
[Zenodo](https://zenodo.org/records/22151932) reports 140 replicated agent runs
and 3,900 grading verdicts, and concludes that much of what BixBench scored as
agent failure traced to answer keys or question wording rather than the agent.
Secondary coverage reports that flawed questions were removed for one later
evaluation and that scores changed substantially
([BioAI, 2026-11-14](https://bioai-agents.com/en/blog/bio-ai-agent-benchmarks-2026/)).
Treat any single benchmark score as provisional until its questions have been
audited and its version frozen.

### 3.2 Virtual-cell platforms and evaluation design

- **Virtual Cell Challenge 2025 (VCC).** Organised by Arc Institute, not by CZI.
  The commentary is *Cell* 188(13):3370–3374, 2025
  ([DOI](https://doi.org/10.1016/j.cell.2025.06.008)). Design: ~300,000
  single-cell RNA-seq profiles from H1 human embryonic stem cells with 300
  CRISPRi perturbations; three metrics (Perturbation Discrimination Score, PDS;
  Differential Expression Score, DES; Mean Absolute Error, MAE). The wrap-up
  reports that most models were worse than a baseline on MAE, so MAE did not
  drive the leaderboard; PDS was found by participants to be scale-sensitive and
  asymptotically sign-cosine-like ([arXiv:2511.16954](https://arxiv.org/abs/2511.16954));
  the Generalist Prize used seven metrics; top approaches were hybrid
  deep-learning plus classical statistics rather than pure end-to-end learning
  ([Arc wrap-up](https://arcinstitute.org/news/virtual-cell-challenge-2025-wrap-up)).
  Lesson: one metric is not "model quality"; report metric trade-offs, baselines
  and ablations, and expect gaming of any single scale-sensitive metric.
- **Arc State (V).** Preprint 2025-06-27
  ([DOI](https://doi.org/10.1101/2025.06.26.661135)); journal version
  *Cell*, 2026-08-31 ([DOI](https://doi.org/10.1016/j.cell.2026.07.052)).
  State predicts perturbation effects across sets of cells, accounting for
  within- and across-experiment heterogeneity; trained on >100M perturbed cells
  with a cell embedding learned from 167M observational cells; reports >30%
  improvement in discrimination on large datasets and a companion evaluation
  framework, Cell-Eval. Two modules: State Embedding and State Transition. The
  Arc announcement stresses that purely observational data cannot identify
  causal effects, and that perturbation data are needed
  ([Arc news](https://arcinstitute.org/news/virtual-cell-model-state)).
  Lesson: separate the representation ("state") from the transition model; keep
  an evaluation suite independent of the model.
- **Foundation models.** CellFM is trained on 100M human cells with 800M
  parameters ([Nature Communications 16:4679, 2025](https://doi.org/10.1038/s41467-025-59926-5));
  scFoundation on over 50M cells with 100M parameters
  ([Nature Methods, 2024](https://doi.org/10.1038/s41592-024-02305-7)). These are
  large-scale *predictors/representations*; they do not by themselves supply
  mechanistic parameter provenance or rival-model arbitration.
- **CZI's virtual cells platform.** A separate initiative: CZI and NVIDIA
  announced an expanded collaboration on 2025-10-28 to deliver virtual-cell
  tools, data, models and benchmarks through CZI's virtual cells platform
  ([EurekAlert](https://www.eurekalert.org/news-releases/1103596)). Do not
  conflate it with the Arc-run VCC.
- **Mechanistic multicellular engines.** PhysiCell
  ([PLoS Comput Biol, 2018](https://doi.org/10.1371/journal.pcbi.1005991)) and
  CompuCell3D ([Methods in Cell Biology, 2012](https://doi.org/10.1016/B978-0-12-388403-9.00013-8);
  [project site](https://compucell3d.org)) are long-lived simulation
  environments with explicit model specifications, not end-to-end learned
  predictors. Partner's workbench is closer to this family: it owns the model
  spec, run and evidence, and delegates numerics.

### 3.3 Mechanistic simulation engines and parameter identifiability

- **Cardiac engines.** openCARP provides a simulation environment for cardiac
  electrophysiology plus the Python `carputils` framework to automate and share
  simulation pipelines for reproducibility
  ([Comput Methods Programs Biomed, 2021](https://doi.org/10.1016/j.cmpb.2021.106223)).
  Chaste ([PLoS Comput Biol, 2013](https://doi.org/10.1371/journal.pcbi.1002970)),
  FEBio ([J Biomech Eng, 2012](https://doi.org/10.1115/1.4005694)) and SimVascular
  ([J Biomech Eng, 2018](https://doi.org/10.1115/1.4038751)) occupy the
  electrophysiology/mechanics/flow segment. These are the "inner engines" in
  Partner's architecture; the workbench should not reimplement them.
- **Constitutive models.** Guccione, McCulloch and Waldman's passive myocardial
  law ([J Biomech Eng 113(1):42–55, 1991](https://doi.org/10.1115/1.2894084)) and
  Holzapfel and Ogden's structurally based law
  ([Phil Trans R Soc A 367(1902):3445–3475, 2009](https://doi.org/10.1098/rsta.2009.0091))
  are parameterised by tissue- and experiment-specific constants. A literature
  value is a *prior*, not a truth for a new heart; applicability (species,
  region, state, pressure/volume loading, imaging modality) is part of the
  evidence.
- **Identifiability and equifinality.** Structural and practical identifiability
  can be analysed with profile likelihood
  ([Raue et al., Bioinformatics 2009](https://doi.org/10.1093/bioinformatics/btp358));
  the "equifinality thesis" argues that many parameter sets can fit the same
  observations ([Beven, J Hydrology 2006](https://doi.org/10.1016/j.jhydrol.2005.07.007)).
  Cardiac inverse problems illustrate the practical form: Lazarus et al. study
  sensitivity and inverse uncertainty quantification for left-ventricular passive
  mechanics ([Biomech Model Mechanobiol 2022](https://doi.org/10.1007/s10237-022-01571-8))
  and combine in vivo strain data with ex vivo pressure-volume data to improve
  inference ([JRSS-C 2022](https://doi.org/10.1111/rssc.12560)). Lesson: a single
  "best-fit" parameter vector is not evidence; report the identifiable
  subspace/interval, parameter-compensation clusters and the experiment that
  would discriminate.
- **Data challenges.** ACDC is a cardiac MRI segmentation/diagnosis challenge
  ([Bernard et al., IEEE TMI 2018](https://doi.org/10.1109/TMI.2018.2837502));
  it supplies imaging and labels, not ground-truth mechanics. Use it as a data
  asset, not as a simulation validator.
- **Model/parameter provenance in mechanistic modelling.** SBML Level 3
  ([Mol Syst Biol 2020](https://doi.org/10.15252/msb.20199110)), BioModels
  ([Nucleic Acids Res 2019](https://doi.org/10.1093/nar/gkz1055)), MIRIAM/
  Identifiers.org persistent identifiers ([Nucleic Acids Res 2011](https://doi.org/10.1093/nar/gkr1097))
  and COMBINE/OMEX archives ([BMC Bioinformatics 2014](https://doi.org/10.1186/s12859-014-0369-z))
  give model structure and parameter values an exchange format and stable
  annotations. They do not by themselves capture "this value comes from Table 2,
  row 3, of this paper, extracted by this method, with this confidence". That
  layer must be added by the workbench.

### 3.4 Provenance, reproducibility and claim adjudication

- **Provenance standards.** W3C PROV-O ([Recommendation](https://www.w3.org/TR/prov-o/))
  models entities, activities, agents and derivations; RO-Crate packages
  research objects with metadata
  ([2019](https://doi.org/10.7490/f1000research.1117130.1)); FAIR defines
  findability, accessibility, interoperability and reusability
  ([Scientific Data 2016](https://doi.org/10.1038/sdata.2016.18)); model cards
  ([FAT* 2019](https://doi.org/10.1145/3287560.3287596)) and datasheets
  ([CACM 2021](https://doi.org/10.1145/3458723)) document scope, limitations and
  intended use. These are the right vocabulary for run manifests and claim
  cards; they are not a complete evidence policy.
- **Experiment tracking.** MLflow records parameters, metrics, code versions and
  artefacts ([Developments in MLflow, 2020](https://doi.org/10.1145/3399579.3399867)).
  Tracking tells you what happened; it does not adjudicate whether a claim is
  supported. Partner's receipts and review records must sit above tracking.
- **Claim verification.** SciFact provides expert-written scientific claims
  paired with evidence abstracts, SUPPORT/REFUTE labels and rationales
  ([EMNLP 2020](https://doi.org/10.18653/v1/2020.emnlp-main.609)). That is a
  useful shape for a "claim + verdict" record: a claim, retrieved evidence with
  locations, a verdict, and a rationale. PaperQA2 adds contradiction detection
  over literature ([arXiv:2409.13740](https://arxiv.org/abs/2409.13740)).
- **Human feedback evidence.** Agent Laboratory found that human feedback at each
  stage significantly improved research quality
  ([arXiv:2501.04227](https://arxiv.org/abs/2501.04227)). Co-scientist is
  explicitly scientist-in-the-loop. Biomni's case studies that orchestrate
  wet-lab instruments imply the same. In contrast, AI Scientist's simulated
  reviewer shows how easily an "automatic gate" can replace a human one without
  providing equivalent assurance.
- **Audits.** The most useful evidence about autonomous systems is adversarial,
  not self-reported: the AI Scientist evaluation, the Kosmos null-model audit,
  the BixBench re-audit. Partner should treat the ability to commission and
  record such audits as part of the workbench, not as an afterthought.

## 4. Cross-cutting design patterns Partner can borrow

1. **Claim-level citation and artefact references.** Kosmos cites statements to
   code or primary literature; PaperQA2 grounds answers in retrieved passages;
   SciFact attaches evidence rationales. Partner should require every scientific
   statement in a simulation thread to point to a parameter evidence record,
   a run/receipt, or an external source, and should render an ungrounded claim as
   such.
2. **Parameter evidence as a first-class record.** Store source (DOI) plus
   location (table/figure/page/quote where available), the extracted value and
   units, the extraction method, applicability and uncertainty, the extractor and
   reviewer, and a stable identifier. SBML/MIRIAM/BioModels provide the model-side
   identity; the paper-side location and extraction must be recorded explicitly.
3. **Agent / engine / reviewer separation.** CellCompass's most transferable
   structure is that the agent proposes, the engine executes, and a
   context-isolated reviewer checks code and metrics before the claim. Partner
   should make reviewer context isolation a tested property, not a prompt
   convention.
4. **Hidden-ground-truth benchmarks with ablations and null baselines.**
   DynBench100 hides dynamics; BixBench uses real analyses; CORE-Bench tests
   reproducibility; VCC uses held-out H1 cells. Partner's internal evaluation
   should include hidden scenarios, an ablation (engine on/off),
   random/null-model baselines, and a frozen benchmark version.
5. **Do not trust a single metric.** VCC's MAE was largely unusable and PDS was
   scale-sensitive; the Generalist Prize used seven metrics; BixBench scores
   changed after question audit. Report a metric vector, baselines and
   uncertainty, and never optimise one score into a verdict.
6. **Reproducible run manifests.** Record model specification, code commit,
   container/environment digest, data version and hash, solver version, seeds,
   configuration, command, hardware and timestamp. RO-Crate and COMBINE/OMEX
   are good packaging precedents; MLflow is a tracking precedent. A rerun should
   be classified as identical, different-but-explained, or non-reproducible.
7. **Rival arms and identifiability, by default.** Demonstrate parameter
   compensation instead of hiding it: multiple parameter sets, profile
   likelihood/identifiability status, sensitivity, model comparison and the
   discriminating experiment. Do not collapse rival hypotheses into a single
   weighted score without preserving the alternatives.
8. **Capability catalogs from action discovery, curated and versioned.** Biomni's
   action-discovery agent shows how to enumerate tools/databases/protocols at
   scale; humans curated the result. Partner should persist the catalog, its
   version, permissions and evidence for inclusion, and should not let the model
   silently add tools.
9. **Explicit evidence ladder.** Keep "literature parameter", "fitted to data",
   "held-out prediction", "in silico perturbation" and "external experimental
   validation" distinct. CytoBridge and CellCompass both label perturbation
   analyses as hypothesis-generating; Biomni's wet-lab case studies are the
   strongest evidence precisely because they leave the computer.
10. **Append-only audit of claims and verdicts.** Claims can be challenged,
    revised or retired. The audit record should preserve who asserted what, on
    which evidence, under which reviewer, and why a verdict changed. This is the
    same discipline Partner already applies to bubbles and receipts.

## 5. Implications for a "discussion-first" workbench

**The conversational object is a claim, not a run.** In a discussion-first
product, the user raises a question or an assertion ("parameter X should be Y",
"this arm explains the wall motion", "the model predicts Z"). The workbench
should turn it into a claim record that carries: the claim text, the current
verdict and status, linked parameter evidence, the frozen model spec, the runs
and arms, the metrics and criteria, the reviewer record and the human decision.
This matches SciFact's claim-evidence-verdict shape and Kosmos's claim-level
citation, but replaces simulated peer review with an explicit human gate.

**Gate placement.** Not every action needs the same gate. Cheap, deterministic,
read-only computation can run automatically. Freezing a model spec, modifying
model code, launching long or expensive runs, executing wet-lab protocols and
accepting a biological claim need explicit approvals. AI Scientist, ChemCrow and
Biomni show both the promise and the hazard of automatic gates: an LLM evaluator
can be wrong, and an automatically accepted claim is not independently verified.
A context-isolated reviewer is a useful *input* to the human gate, never a
substitute for it.

**Agent-generated formulations are candidate code.** CellCompass demonstrates
that an agent can design and implement a new dynamical formulation. Partner should
host this as a candidate pipeline: sandboxed code, diff review, input/output
schema, tests, checked licences and dependencies, a frozen versioned model spec,
and a human decision before promotion. The engine's outputs are numbers;
the agent's explanation is a claim that must reference them.

**Rival hypotheses and parameter compensation are normal, not exceptional.**
Cardiac mechanics makes this concrete: different passive stiffness and boundary
conditions can produce similar wall motion. The workbench should default to at
least two arms, report identifiability intervals and compensation, and mark a
"not identifiable from these data" verdict as a successful scientific result.
The next step is then an experiment proposal, not a forced point estimate.

**Reproducibility includes the agent.** When the agent writes code, the agent
model/provider, prompt/version, tool trace and decoding settings are part of the
run provenance. A simulation rerun may be deterministic, while the agent step
that produced the code may not be. Freeze the code artefact, not the
conversation, as the reproducible unit.

**A small number of interaction shapes.** Because Partner has one entry point and
no new navigation, the workbench can live entirely in the thread: a claim card
with status; a run card with hashes and environment; a rival-arm comparison; a
parameter-evidence table; a reviewer note; and a one-click human
accept/reject/ask-for-experiment action. Reports remain explicit user requests,
as the repository contract already requires.

**Scope.** Start with one engine family and one biological domain; the literature
suggests that depth, hidden-truth evaluation and identifiability reporting are
more valuable than a wide agent action space. The anchor systems are strong
because they are narrow enough to evaluate; Biomni's breadth required massive
curation and still depends on human verification.

**What this implies for D2's contract.** The workbench entities (parameter
evidence, data asset, model spec, run, experiment, claim + verdict, review) line
up well with the literature: SIM/COMBINE/MIRIAM for model-side identity, RO-Crate/
PROV for packaging, SciFact for verdict shape, Kosmos/PaperQA2 for claim-level
citation, CellCompass for reviewer isolation, and VCC/DynBench100 for hidden-truth
benchmarking. The one addition this survey would insist on is an explicit
*identifiability and competition* field on every claim, not only a parameter
uncertainty field.

## 6. What not to copy

- **Do not build an autonomous paper factory.** The AI Scientist loop and its
  simulated reviewer are a research demonstration, not a quality gate. Manual
  survey of its failures (42% experiment failure, weak novelty assessment,
  outdated citation sets, hallucinated numbers) is more informative than its
  headline cost.
- **Do not treat a benchmark score as a scientific verdict.** VCC showed
  single-metric pathologies; BixBench's questions were re-audited; DynBench100 is
  simulated. Use benchmarks to evaluate the tool, not to decide a biological
  claim.
- **Do not adopt a giant uncurated action space.** Biomni's advantage is a
  curated, tested environment; the failure mode of copying only the "25 domains
  / thousands of papers" headline is a permissioned, unauditable tool surface.
- **Do not let an agent rewrite model structure without a gate.** CellCompass's
  agent-designed formulations are exciting precisely because they are research
  outputs; in a product they need diff review, tests, versioning and human
  promotion.
- **Do not upgrade in silico perturbation to evidence.** Both CytoBridge and
  CellCompass explicitly frame perturbation as hypothesis generation. A wet-lab
  or external validation is a different evidence class.
- **Do not let an LLM be the sole evaluator.** A GPT-4 evaluator in ChemCrow
  could not distinguish clearly wrong answers; a reviewer that shares the
  generator's context is not independent. Keep deterministic checks and
  context-isolated review; keep the human decision.
- **Do not use reading volume, token spend or lines of code as a quality proxy.**
  Kosmos's scale is impressive, and its independent audit still found only one
  of three hypotheses well supported.
- **Do not write claims without provenance.** Citations that are not tied to
  code, data, a page or a quote are decoration. The audit literature makes this
  failure mode predictable.
- **Do not copy the presentation layer of a "scientist" demo.** A chat that
  exclaims "discovery validated!" is the opposite of a discussion-first
  workbench. Keep status, uncertainty and the human decision visible.
- **Do not commit conversations, private workspace data or tool credentials to
  public assets.** This is already a Partner contract; the examples in this
  literature make the consequences concrete.

## 7. Source list (all accessed 2026-12-22 unless noted)

**Anchors and immediate history**

- Zhang et al., "Virtual dynamics of spatiotemporal single-cell interactions"
  (CytoBridge), bioRxiv 2026-11-06:
  <https://doi.org/10.64898/2026.11.04.764438>; metadata:
  <https://api.biorxiv.org/details/biorxiv/10.64898/2026.11.04.764438>;
  Europe PMC record PPR1361056.
- Zhang et al., "Modeling Cell Dynamics and Interactions with Unbalanced Mean
  Field Schrödinger Bridge", arXiv:2505.11197:
  <https://arxiv.org/abs/2505.11197>; NeurIPS 2025 poster:
  <https://nips.cc/virtual/2025/loc/san-diego/poster/117377>; proceedings DOI:
  <https://doi.org/10.52202/085713-4659>; code:
  <https://github.com/zhenyiizhang/CytoBridge>.
- Zhang et al., "Building virtual cell dynamics that evolve with biological
  measurements" (CellCompass), bioRxiv 2026-10-27:
  <https://doi.org/10.64898/2026.10.23.761350>; Europe PMC PPR1352507; author
  lecture abstract (S):
  <https://fzxt.sxu.edu.cn/xzbg/xzjl/6cee3865f7104c859226a8b804e0941d.htm>.
- Huang et al., "Biomni: A General-Purpose Biomedical AI Agent", bioRxiv
  2025-06-02: <https://doi.org/10.1101/2025.05.30.656746>.
- Huang et al., "Autonomous biomedical research with an artificial intelligence
  agent", *Science* 393(6813):eadz4351, 2026:
  <https://doi.org/10.1126/science.adz4351>; repository:
  <https://github.com/snap-stanford/Biomni>.

**Scientific agents, benchmarks and audits**

- Lu et al., "The AI Scientist", arXiv:2408.06292:
  <https://arxiv.org/abs/2408.06292>.
- Yamada et al., "The AI Scientist-v2", arXiv:2504.08066:
  <https://arxiv.org/abs/2504.08066>; Sakana announcement:
  <https://sakana.ai/ai-scientist-first-publication/>.
- Beel, Kan and Baumgart, "Evaluating Sakana's AI Scientist", arXiv:2502.14297:
  <https://arxiv.org/abs/2502.14297>; *ACM SIGIR Forum* 2025:
  <https://doi.org/10.1145/3769733.3769747>.
- Gottweis et al., "Towards an AI co-scientist" / "Accelerating scientific
  discovery with Co-Scientist", arXiv:2502.18864:
  <https://arxiv.org/abs/2502.18864>; Google announcement:
  <https://research.google/blog/accelerating-scientific-breakthroughs-with-an-ai-co-scientist/>.
- Mitchener et al., "Kosmos: An AI Scientist for Autonomous Discovery",
  arXiv:2511.02824: <https://arxiv.org/abs/2511.02824>.
- Nusrat and Nusrat, "When AI Does Science: Evaluating ... KOSMOS in Radiation
  Biology", arXiv:2511.13825: <https://arxiv.org/abs/2511.13825>.
- Ghareeb et al., "A multi-agent system for automating scientific discovery"
  (Robin), *Nature* 655:497–505, 2026:
  <https://doi.org/10.1038/s41586-026-10652-y>; preprint:
  <https://arxiv.org/abs/2505.13400>.
- Ghafarollahi and Buehler, "SciAgents", arXiv:2409.05556:
  <https://arxiv.org/abs/2409.05556>.
- Schmidgall et al., "Agent Laboratory", arXiv:2501.04227:
  <https://arxiv.org/abs/2501.04227>.
- Swanson et al., "The Virtual Lab", bioRxiv 2024-11-12:
  <https://doi.org/10.1101/2024.11.11.623004>.
- M. Bran et al., "Augmenting large language models with chemistry tools"
  (ChemCrow): <https://arxiv.org/abs/2304.05376>;
  <https://doi.org/10.1038/s42256-024-00832-8>.
- Boiko et al., "Autonomous chemical research with large language models"
  (Coscientist), *Nature* 624:570–578, 2023:
  <https://doi.org/10.1038/s41586-023-06792-0>.
- Narayanan et al., "Aviary", arXiv:2412.21154:
  <https://arxiv.org/abs/2412.21154>.
- Skarlinski et al., "Language agents achieve superhuman synthesis of scientific
  knowledge" (PaperQA2), arXiv:2409.13740:
  <https://arxiv.org/abs/2409.13740>.
- Laurent et al., "LAB-Bench", arXiv:2407.10362:
  <https://arxiv.org/abs/2407.10362>.
- Mitchener et al., "BixBench", arXiv:2503.00096:
  <https://arxiv.org/abs/2503.00096>; audit deposit:
  <https://zenodo.org/records/22151932>; secondary coverage:
  <https://bioai-agents.com/en/blog/bio-ai-agent-benchmarks-2026/>.
- Siegel et al., "CORE-Bench", arXiv:2409.11363:
  <https://arxiv.org/abs/2409.11363>.
- Chen et al., "ScienceAgentBench", arXiv:2410.05080:
  <https://arxiv.org/abs/2410.05080>.
- Chan et al., "MLE-bench", arXiv:2410.07095:
  <https://arxiv.org/abs/2410.07095>.

**Virtual cells and mechanistic simulation**

- Roohani et al., "Virtual Cell Challenge: Toward a Turing test for the virtual
  cell", *Cell* 188(13):3370–3374, 2025:
  <https://doi.org/10.1016/j.cell.2025.06.008>.
- Arc Institute, "Virtual Cell Challenge 2025 Wrap-Up":
  <https://arcinstitute.org/news/virtual-cell-challenge-2025-wrap-up>; metric
  analysis: <https://arxiv.org/abs/2511.16954>.
- Adduri et al., "Predicting cellular responses to perturbation across diverse
  contexts with State": *Cell* 2026:
  <https://doi.org/10.1016/j.cell.2026.07.052>; preprint:
  <https://doi.org/10.1101/2025.06.26.661135>; Arc announcement:
  <https://arcinstitute.org/news/virtual-cell-model-state>.
- CellFM, *Nature Communications* 16:4679, 2025:
  <https://doi.org/10.1038/s41467-025-59926-5>.
- Hao et al., scFoundation, *Nature Methods* 2024:
  <https://doi.org/10.1038/s41592-024-02305-7>.
- CZI/NVIDIA virtual cells platform, 2025-10-28:
  <https://www.eurekalert.org/news-releases/1103596>.
- Ghaffarizadeh et al., PhysiCell, *PLoS Comput Biol* 2018:
  <https://doi.org/10.1371/journal.pcbi.1005991>.
- Swat et al., "Multi-Scale Modeling of Tissues Using CompuCell3D", 2012:
  <https://doi.org/10.1016/B978-0-12-388403-9.00013-8>;
  <https://compucell3d.org>.
- Plank et al., openCARP, *Comput Methods Programs Biomed* 2021:
  <https://doi.org/10.1016/j.cmpb.2021.106223>.
- Mirams et al., Chaste, *PLoS Comput Biol* 2013:
  <https://doi.org/10.1371/journal.pcbi.1002970>.
- Maas et al., FEBio, *J Biomech Eng* 2012:
  <https://doi.org/10.1115/1.4005694>.
- Lan et al., SimVascular, *J Biomech Eng* 2018:
  <https://doi.org/10.1115/1.4038751>.
- Bernard et al., ACDC, *IEEE TMI* 2018:
  <https://doi.org/10.1109/TMI.2018.2837502>.
- Guccione, McCulloch and Waldman, *J Biomech Eng* 113(1):42–55, 1991:
  <https://doi.org/10.1115/1.2894084>.
- Holzapfel and Ogden, *Phil Trans R Soc A* 367(1902):3445–3475, 2009:
  <https://doi.org/10.1098/rsta.2009.0091>.
- Raue et al., profile likelihood, *Bioinformatics* 2009:
  <https://doi.org/10.1093/bioinformatics/btp358>.
- Beven, equifinality, *J Hydrology* 2006:
  <https://doi.org/10.1016/j.jhydrol.2005.07.007>.
- Lazarus et al., sensitivity/inverse UQ, *Biomech Model Mechanobiol* 2022:
  <https://doi.org/10.1007/s10237-022-01571-8>; combined in vivo/ex vivo
  inference, *JRSS-C* 2022: <https://doi.org/10.1111/rssc.12560>.

**Provenance, reproducibility and claim standards**

- W3C, PROV-O: <https://www.w3.org/TR/prov-o/>.
- Ó Carragáin et al., RO-Crate, 2019:
  <https://doi.org/10.7490/f1000research.1117130.1>.
- Wilkinson et al., FAIR, *Scientific Data* 2016:
  <https://doi.org/10.1038/sdata.2016.18>.
- Mitchell et al., model cards, FAT* 2019:
  <https://doi.org/10.1145/3287560.3287596>.
- Gebru et al., datasheets, *CACM* 2021:
  <https://doi.org/10.1145/3458723>.
- Keating et al., SBML Level 3, 2020:
  <https://doi.org/10.15252/msb.20199110>.
- Malik-Sheriff et al., BioModels, 2019:
  <https://doi.org/10.1093/nar/gkz1055>.
- Juty et al., MIRIAM/Identifiers.org, 2011:
  <https://doi.org/10.1093/nar/gkr1097>.
- Bergmann et al., COMBINE/OMEX, 2014:
  <https://doi.org/10.1186/s12859-014-0369-z>.
- Chen et al., "Developments in MLflow", 2020:
  <https://doi.org/10.1145/3399579.3399867>.
- Wadden et al., SciFact, EMNLP 2020:
  <https://doi.org/10.18653/v1/2020.emnlp-main.609>.

## 8. Verified vs unverified and open uncertainties

**Verified from primary metadata (V).** Titles, author lists, dates and DOIs of
CytoBridge 2026 (bioRxiv API + Crossref), the 2025 CytoBridge methods paper
(arXiv and NeurIPS page), CellCompass 2026 (bioRxiv API + Crossref), Biomni
(Science/Crossref and bioRxiv), and the reference papers cited with DOIs above.
Abstract-level claims are attributed as such. Venue facts: CytoBridge 2025 was a
NeurIPS 2025 poster; Biomni is *Science* 393(6813):eadz4351; Robin is *Nature*
655:497–505 (2026); CellCompass/CytoBridge 2026 are preprints, not peer-reviewed.

**Could not access.** bioRxiv full text/HTML (Cloudflare 520/429 on the fetch
paths), Europe PMC `fullTextXML` for both preprints (HTTP 500), and the *Science*
full text (paywalled). Search snippets and secondary coverage fill some gaps;
those are marked **S**. No claim in this brief depends on an unlabelled
full-text reading.

**Secondary-only numbers (S).** CellCompass: 34,994 cells across 12 conditions;
GPT-5.5-high score 0.712 and MiMo-v2.5-pro 0.667; engine ablation 0.736 vs 0.672
on 40 medium scenarios; the names PulseBridge/LineageBridge/ProteinBridge;
five-stage workflow and context-isolated reviewer (the reviewer is also
described in an author lecture abstract). Biomni: 2,500 papers, 100 per domain;
150 tools, 105 software packages, 59 databases; 443 tasks and 57% average
accuracy; human-expert-level on three expert tasks. AI Scientist v2: withdrawal
of the accepted workshop paper after the experiment. BixBench: post-publication
question audit and score changes. These should be re-checked against the
published articles or supplementary files before they are used as premises in a
design decision.

**Unverified or conflicting (U).** Whether the 2026 CytoBridge spatial method is
fully released in the public repository; whether CellCompass uses CytoBridge as
its engine; whether CellCompass code/benchmark data are publicly available;
whether the 2026 CytoBridge text reports seeds and environment details. The
"Lei Zhang team" framing is partly supported by a university announcement about
the broader group but is not supported by the author lists of these two papers.
The "CZ Virtual Cell Challenge" framing is inaccurate for the 2025 challenge,
which was run by Arc Institute; CZI runs a separate virtual cells platform.

**Design-relevant caveats.** All three anchors are recent, and two are preprints;
the field moves quickly, and some numbers (especially benchmark scores and
agent configurations) are likely to shift. The literature strongly supports
claim-level provenance, hidden-truth evaluation, ablations, reviewer isolation
and human gates; it does not establish that an autonomous scientific agent can
be trusted to accept biological claims. Partner should therefore design for
*auditable assistance*, not autonomous discovery.
