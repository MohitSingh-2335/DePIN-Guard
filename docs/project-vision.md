# DePIN-Guard — Project Vision and Development Boundaries

**Version:** 1.0 (maintainer-approved baseline, placed at `docs/project-vision.md` on `ml-improvements`)  
**Date:** 26 December 2026  
**Status:** Vision and scope reference; not an implementation plan or authorization to change code.  
**Owner:** Mohit Singh, original AI/ML contributor and current maintainer.

## 1. Origin and purpose

DePIN-Guard originated as a four-person B.Tech capstone in IoT and blockchain. It combined the team's interests in industrial IoT, machine learning, security, frontend development and backend/ledger engineering. The initial idea was explored with AI assistance rather than derived from a validated industrial customer requirement. Mohit focused on AI/ML and now maintains the wider application because the other contributors are no longer actively developing it. Preserve their historical contributions; do not retroactively describe the capstone as a solo project.

The project is intended to demonstrate how a factory could monitor equipment continuously, identify abnormal behavior, investigate potentially connected incidents and preserve verifiable evidence of what was reported and how it was handled. The hoped-for benefits are earlier investigation, fewer unnecessary manual inspections, reduced downtime and better incident accountability. These benefits are objectives, not measured business outcomes.

The immediate goal is a credible, understandable, end-to-end engineering portfolio prototype. A real industrial product is a long-term possibility, not a current commitment. The project has no confirmed industrial customer, physical installation, production safety certification or guaranteed operating budget.

## 2. Intended users and workflow

Primary users are factory operators and maintenance engineers; supervisors or factory managers may review incidents. Manufacturer/service organizations and auditors are potential parties to the audit process. Their precise legal and operational responsibilities are not yet established.

Intended workflow:

1. Identifiable equipment and sensors emit timestamped telemetry, with operating context when available.
2. The ingestion layer authenticates and validates incoming data, records its provenance, and distinguishes missing or invalid readings from valid measurements.
3. A local temporal detector evaluates each component's own history. A suspicious observation becomes an alert associated with that component, rather than a diagnosis of damage.
4. A relational analysis stage investigates relevant connected components and their recent histories when a local alert warrants escalation. It looks for related abnormalities, shared dependencies and possible propagation.
5. The dashboard presents the affected equipment, time, measured evidence, uncertainty and a suggested inspection action where justified.
6. Significant alerts and incident updates are recorded in the audit ledger. The initial detection is retained even if nobody acknowledges or acts on it.
7. Authorized personnel may investigate, acknowledge, record findings, and resolve or dismiss an incident. Subsequent records must not erase the original detection. Normal readings after an alert are evidence of recovery, not proof that maintenance succeeded.

Steps 4, 5 and 7 describe intended improvements, not a claim that all such functionality already exists. The application is advisory and human-in-the-loop; it must not operate industrial machinery or bypass existing safety systems.

## 3. AI/ML responsibilities

### 3.1 Local temporal anomaly detection — LSTM track

**Question:** Is this particular component behaving unusually compared with its expected temporal and operating patterns?

The LSTM autoencoder or forecasting model is intended to detect suspicious multivariate behavior such as spikes, drift, level shifts, flatlines and unusual combinations of readings. Each sequence must belong to the same identifiable component or documented process and preserve meaningful chronology. Use appropriate operating context, train-only preprocessing and causal inference.

An alert should eventually include:

- Component ID and observation time, affected measurements and recent history.
- Anomaly score, threshold, model version and data-quality status; distinguish a heuristic severity score from a calibrated probability.
- Observable reasons, such as unusually large feature residuals or sustained deviation, where the scoring method supports them. Do not describe these as causal explanations.
- A tentative fault category only if supported by a validated classifier or explicitly documented rule; otherwise show unknown.
- A safe inspection suggestion (for example, compare the reading against an independent sensor or have an authorized technician inspect the component according to its procedures).

Distinguish anomaly detection, fault classification, diagnosis, and failure forecasting. An anomaly may be a real fault, normal operating transition, sensor glitch, data-quality issue or security incident. The current project does not predict remaining useful life or future breakdowns. Predictive maintenance is an optional later extension requiring suitable failure labels and lead-time evaluation. A one-step sensor forecaster is not itself a future-failure predictor.

Start with understandable rules and evidence-based explanation templates. A language model is not necessary for the portfolio release; if ever added, it may summarize verified evidence but must not invent diagnoses or unsafe repair instructions.

### 3.2 Relational anomaly and incident correlation — GNN/GCN track

**Question:** Is this local anomaly isolated, or might it be associated with a wider disturbance involving connected equipment?

The original intent is to identify situations such as an upstream fault that creates downstream symptoms, multiple components affected by a shared resource, or a small disturbance that develops into a larger incident. The graph stage should add information beyond independently classifying each component.

Preferred target design: an event-triggered analysis of a bounded neighborhood after a local anomaly, using synchronized recent telemetry and local anomaly scores, with access to both abnormal and apparently normal neighbors. Maintain enough context before an alert to analyze onset order. A periodic or continuous graph mode may be evaluated later if evidence shows that local-trigger gating misses meaningful coordinated weak anomalies. Triggering on local alerts trades compute for detection coverage; it is not a guaranteed optimization.

Graph requirements:

- Nodes represent identifiable sensors, equipment or process components; state which granularity is used.
- Edges represent documented physical/process dependencies, shared resources or explicitly statistical relationships learned from training data only. Do not invent a physical topology to satisfy a desired node count.
- Preserve direction and time lags when relevant; no future observations enter online scores.
- Outputs may include a related-incident score, potentially affected components, and candidate source rankings if the available evidence supports those tasks. A high graph score is not proof of a shared cause, a cascade or an attack.
- Root-cause ranking and propagation claims require relevant scenario or source labels, or a separately validated physical model. Otherwise report suspected relationships and uncertainty only.

Compare with simple time-coincidence rules, topology-neighborhood aggregation of local scores, and non-graph models with equivalent features, supervision and evaluation targets. Include an independent/no-edge ablation or an appropriate matched graph baseline. Measure incremental value, missed incidents, false alarms and delay. Do not restore runtime graph inference simply because a model can load or has high validation accuracy.

The preserved historical DeviceGCN is a custom PyTorch graph model, not PyTorch Geometric. Its historical consecutive-time pseudo-nodes do not validate physical multi-machine analysis. SKAB supports useful sensor-level experiments on a pump testbed, but cannot by itself validate the original factory-wide objective. Investigate an appropriately documented interconnected benchmark or a clearly labeled simulator before claiming the latter.

## 4. Security and the meaning of fraud

The initial project used "fraud" broadly for suspicious behavior, disruption and manipulation. Prefer the following precise categories in new documentation and user-facing claims:

| Category | Example | Appropriate evidence or response |
|---|---|---|
| Equipment/process anomaly | Unexpected vibration, pressure or temperature | Temporal/process evidence and human inspection |
| Sensor/data-quality fault | Stuck sensor, missing packet, impossible value | Validation, redundancy where available, and data-quality status |
| Telemetry integrity or identity issue | Unauthorized or invalidly authenticated telemetry | Authentication and integrity checks; distinguish rejection from an ML alert |
| Suspected cyber-physical incident | Related abnormal process observations or contradictory reported values | Correlate process and security evidence; human investigation |
| Audit-integrity issue | A stored record fails integrity verification | Cryptographic and cross-peer verification; report failure explicitly |

A mechanical failure and malicious manipulation can produce similar observations. Neither LSTM nor GNN can reliably distinguish them without supporting evidence and suitable evaluation data. The default category for ambiguous cases is suspected anomaly or unknown cause, not confirmed fraud or attack. A valid signature establishes authenticity under the relevant key/trust assumptions, not that a sensor value is physically true.

For this prototype, maintain and test existing device authentication, authorization, input validation, replay/freshness controls and ledger verification. Controlled security tests must use synthetic data and authorized local/test environments. The goal is not a comprehensive industrial intrusion detection system. NIST OT security guidance and MITRE ATT&CK for ICS describe realistic categories such as manipulation of operator view, unauthorized reporting and loss of visibility; use them as future threat-model references, not as claims of coverage.

## 5. Ledger and accountability

Blockchain was included because of the team's academic specialization and its potential to provide shared, verifiable incident history. The intended value is accountability: a recorded alert should remain traceable even if it was ignored, corrected, disputed or resolved later.

Current reported implementation is a custom two-organization cryptographic audit ledger inspired by Hyperledger Fabric, with SHA-256 digests, Ed25519 signatures and cross-peer integrity verification. The manufacturer and maintenance identities represent illustrative trust roles; they are not independently operated real companies. Do not call the deployed implementation a full Hyperledger Fabric network or claim legal-grade non-repudiation, absolute immutability or guaranteed availability. Fabric migration is optional and not needed for the current portfolio objective.

Recommended record design, subject to later schema review:

- Stable incident ID, source/component ID, observation and detection timestamps, model/rule version, score and relevant evidence reference.
- Explicit detection status and ledger commitment/verification status; never display a pending or partially synchronized write as verified.
- Append-only linked lifecycle events for acknowledgement, investigation, correction, dismissal and resolution, with authorized actor and time. A dashboard may present the latest state without changing historical evidence.
- Store routine raw telemetry in the ordinary database with a documented retention policy. Commit significant incident evidence or references/digests rather than every sample. Define exactly what is logged; avoid unnecessary personal or secret data on the ledger.
- Record retry or partial synchronization status and preserve consistent incident identity. Do not claim all alerts are durably recorded when storage or peers are unavailable.

A ledger can provide evidence that the recorded alert existed and that verified records have not been altered under the documented trust model. It cannot establish the actual cause of a factory incident, guarantee the accuracy of incoming telemetry, force a human to respond, or prevent all attacks. Loss of keys, compromised parties, unavailable storage and incomplete logging are limitations. The current partial-write/idempotency/reconciliation backlog remains relevant.

## 6. Virtual factory: an important product direction, not an immediate rewrite

The original team considered physical sensors but lacked the budget. Mohit's desired alternative is a virtual factory that generates its own ongoing telemetry and contains meaningful relationships between equipment. A car factory is an illustrative example, not an industry choice already made.

Distinguish:

- Existing demonstration: replay of historical/synthetic CSV data with simulated device identifiers. Not an actual live physical factory or validated digital twin.
- Proposed virtual factory: a small stateful, explicitly synthetic industrial process simulator with named components, documented dependencies and repeatable fault scenarios. It generates new timestamped observations from its state rather than merely relabeling rows.
- Future digital twin: a validated representation connected to a real physical system with appropriate synchronization and fidelity. Do not claim this now.

A candidate first simulation is a small pump/process loop, chosen only as a recommendation because process relationships can be made understandable and SKAB offers a relevant external benchmark. A manufacturing line is an alternative. The exact domain, components, topology and feature schema require a feasibility review and maintainer approval. There is no requirement to preserve exactly 33 machines; a small system with genuine simulated dependencies is preferable to thousands of unrelated pseudo-devices.

If approved later, start with a minimal number of components, a seeded generator with explicit state transitions, normal operating modes, local fault and shared/propagating fault scenarios, consistent timestamps, units and ground-truth scenario IDs. Ground truth belongs in test/evaluation metadata, not in model inputs. Include noise and ordinary transitions and document the simplifying assumptions. Test a model on unseen scenarios or independent seeds; do not train and evaluate on identical generated faults and treat that as external evidence.

The virtual factory should be a separate producer feeding the existing ingestion interface where feasible. Do not replace the live feed or six-channel schema until compatibility and migration are reviewed. It does not require a 3D factory, game engine, paid simulation platform, thousands of sensors, or always-on hosting to prove the core idea.

The longer-term ambition is an internet-accessible, continuously generating factory with potentially 10,000-20,000 sensors. That is a future capacity goal, not an MVP requirement or a demonstrated throughput. Start with a bounded local/on-demand demonstration. Free hosting can sleep, restart or exhaust quotas; do not promise 24/7 generation or introduce paid services without approval. Clearly show when telemetry is stale, stopped or replayed. A simulator is useful for integration testing but does not substitute for a physical benchmark or industrial validation.

## 7. Current implementation boundary and evidence

Based on the supplied engineering reports (original baseline text preserved below, followed by a dated status update):

- PR #4 runtime/deployment fixes and documentation were published; the application is a deployed portfolio demo, not a certified industrial production system.
- The live AI subsystem has one LSTM model; historical DeviceGCN remains offline. The existing LSTM has documented weak recall and methodological limitations. Preserve these artifacts and historical results without treating them as the target design.
- Existing original sensor and PLC CSVs are separate synthetic data sources with mismatched timestamps and sampling rates. Positional joining is a legacy demo construction, not scientifically validated sensor fusion.
- The isolated ML branch `ml-improvements` contains Phase 2A infrastructure and Phase 2B baseline work. The latest supplied report at initial drafting recorded 53 passing tests, 84 evaluation records, and no new LSTM/GNN training or locked-test model evaluation.
- SKAB is the pinned external pump-testbed benchmark. The strongest reported validation baselines include operating-regime range detection on the synthetic dataset (86.1% fixed-threshold F1) and global range detection on SKAB (63.6% fixed-threshold F1). These are dataset-specific validation results, not independent test results or industrial deployment claims.
- Docker build verification, some hosting checks, dataset redistribution verification, uncertainty estimates and final benchmark evaluation remain open. Track deferred production security/reliability work separately from research.

**Status update (26 December 2026 — adopted into `docs/project-vision.md`):**
- `main @ 8366038` holds the merged PR #4 runtime/docs state (`41` passing tests).
- `ml-improvements` progressed through offline LSTM evaluation (`24` trained models across `seed` sensitivity, `SKAB` shift ablations, revised baselines, duration-aware metrics, and paired 95% block/run bootstrap intervals; `59` passing tests, `2` pre-existing `starlette` warnings). `sensor_data` `diagnostic_test` and `SKAB` `locked_test` remain untouched. Local Docker build verification remains blocked while Docker Desktop is offline.

## 8. Scientific and engineering acceptance rules

Use traceable dataset provenance and licenses, genuine feature definitions, stable asset identity and time alignment. Separate training, validation and test data by chronological segments or independent experimental runs. Fit preprocessing and graph edges using training data only. Do not bridge gaps, split boundaries or independent runs. Preserve locked test sets until candidate and threshold selection is frozen.

Use comparable targets, timestamps, supervision and feature budgets. Report unadjusted precision, recall, F1, average precision, event recall, alert burden, detection delay, coverage and uncertainty where feasible. Include simple rules and non-graph baselines. No point-adjustment inflation, metric cherry-picking, fabricated faults or arbitrary accuracy targets. Synthetic results must be labeled synthetic, and graph detection does not imply causal diagnosis.

Keep the software simple enough for one junior engineer to maintain. Use existing dependencies and hosting where feasible. Prefer readable functions, explicit inputs, small tests and documented error handling over premature abstraction. No placeholder production features, fabricated test outputs, misleading README badges or unnecessary libraries. Document failure cases, privacy/security assumptions and limitations.

## 9. Portfolio release: scope and definition of done

The following is a proposed bounded completion target, not a requirement to implement every future ambition now.

| Required for a credible portfolio release | Explicitly not required for this release |
|---|---|
| Stable reproducible local setup and deployed demo, with honest availability status | Guaranteed 24/7 uptime or enterprise SLA |
| Traceable telemetry and identifiable demo components, clearly labeled replay or simulation | Real factory installation, 20,000 sensors or high-fidelity digital twin |
| Demonstrable local anomaly detection with a fair, documented evaluation and clear alert evidence | Guaranteed prediction of equipment failure or automatic diagnosis |
| Reproducible relational research with meaningful nodes/edges and honest baseline comparison; integrate a graph stage only if justified and compatible | Proven multi-machine root cause, comprehensive attack detection or graph deployment at any cost |
| A small set of demo scenarios (normal, local anomaly, related abnormality if supported) showing the workflow and limitations | Simulating every industrial fault or attack |
| Verified audit-record lifecycle for supported actions, clear failure/pending status, and appropriate access controls | Full Fabric network, real independent enterprise peers, absolute immutability |
| Clear dashboard, no known critical correctness/security blocker, CI and smoke tests, accurate README and reproducibility instructions | Perfect UI, exhaustive security compliance or zero bugs forever |
| Maintainer can demonstrate and explain the data flow, models, metrics, ledger limitations and trade-offs | Mastery of every framework or manually implementing every line alone |

A release should be tagged or otherwise identified after acceptance. Remaining research, feature wishes and known non-critical limitations belong in a backlog. A credible release may retain an offline GNN and a simpler live detector if evidence does not justify integration. If so, label the original larger-system goal as partially achieved, not complete. Do not force a weaker model into production solely to keep a resume technology list.

## 10. Ordered development priorities

1. Keep the verified demo stable; triage serious security, data-integrity and availability risks promptly. Do not wait for ML research to fix a confirmed critical issue.
2. Finish the bounded offline LSTM investigation from Phase 2C, including temporal baselines and methodological corrections. Check what has already been authorized or executed; do not duplicate work.
3. Before GNN implementation, review dataset/task feasibility against the original local-to-system incident objective. SKAB sensor graphs are a first experiment; a topology-aware multi-component benchmark or a small simulator may be appropriate for subsequent work. No dataset acquisition or scope change without approval.
4. Freeze selected candidates and run final external benchmark evaluation under the recorded protocol. Preserve negative results. Decide whether a new model is suitable for runtime and document compatibility, resource and rollback requirements.
5. Review the smallest virtual-factory demonstration, incident lifecycle, and remaining PR #5/#6 work. Prioritize only the changes needed for the portfolio release; no automatic rewrite or feature expansion.
6. Verify the release end to end, update the resume with supported claims, and maintain a short learning/demo guide. New ideas can be parked for a later release without blocking completion.

These priorities guide planning rather than override the existing issue list or authorize implementation. Security-critical fixes can take precedence. Avoid parallel large experiments that leave the maintainer unable to explain the work.

## 11. Maintainer learning and ownership

The immediate career priority is entry-level AI/ML work and interview readiness. Prioritize Python, data analysis, ML fundamentals, PyTorch, evaluation and debugging. Learn enough backend, security, frontend and ledger fundamentals to explain and maintain the integrated demo; do not try to become a specialist in every subsystem before applying for jobs.

For each major change, the coding assistant should provide a concise explanation of why it exists, input/output examples, relevant tests, known limitations and reproduction steps. The maintainer should be able to demonstrate a small working example independently. AI-assisted development is acceptable; claiming independent implementation or industrial validation without evidence is not. Preserve original teammate attribution and distinguish capstone contributions from subsequent maintenance.

Prefer bounded project sessions over indefinite redesign. Do not block job applications while optional features are incomplete. Avoid paid services or unbounded computation without approval.

## 12. Permanent development guardrails for coding assistants

Before proposing a major change, read this vision, current architecture, relevant evaluation reports and engineering rules. Explain which concrete user need it serves, whether it is required for the current release, what evidence supports it, what it costs to maintain, and how it can be tested or reversed. If it conflicts with this vision, raise the conflict for approval rather than silently changing the goal.

- Keep `main` stable. Reuse `ml-improvements` for related unfinished work; use simple descriptive branches for genuinely separate work. Preserve commit history; do not manufacture commits or rewrite history for appearance.
- Do not push, merge, deploy, spend money, modify production credentials or data, acquire additional datasets, replace model artifacts, or introduce major frameworks without the required explicit approval. Prior approvals remain limited to their stated scope.
- Protect existing historical artifacts and production interfaces while experimenting offline. Never include secrets or unlicensed data in Git; do not publish raw restricted datasets or experimental checkpoints in production images.
- Keep the implementation appropriate to a junior engineer and the available free-tier resources. Use official documentation for unfamiliar or changing APIs and preserve source attribution.
- Record verified facts separately from hypotheses and future proposals. Do not silently change historical metrics, call a simulation real telemetry, label uncalibrated scores as probabilities, call the custom ledger Fabric, or present an alert as a confirmed cause or attack.
- Update the roadmap with an explicit acceptance criterion and stopping point. Put optional ideas in a future backlog. Do not add autonomous control, LLMs, 3D visualization, a new cloud stack or enterprise-scale infrastructure merely to make the project look advanced.
- At every handoff, report files changed, actual tests, evidence, limitations, and the single recommended next action. Never claim to have executed work not performed.

## 13. Decisions deliberately left open

These are not blockers to adopting the vision document:

- Final virtual factory domain, number of components, topology, generation frequency and hosting approach.
- Whether a graph model adds value for the stated relational task and which benchmark supports it.
- Exactly which incidents and lifecycle transitions to commit; notification recipients and acknowledgement/resolution policy.
- Whether real hardware, always-on paid infrastructure, predictive maintenance, richer fault explanations, or external organizational peers are useful after the portfolio release.
- Which existing production issues must be corrected before release, based on severity and the current repository state.

The proposed human incident lifecycle, small pump-loop starting point and release criteria are design recommendations, not original requirements already confirmed by Mohit. Review and amend them as needed. Changes to the vision require explicit maintainer approval and a short dated rationale.

## 14. References and source of decisions

Owner discussion (26 December 2026): original academic motivation, team responsibilities, local anomaly alerts, system-level relationship investigation, incident evidence, virtual factory ambition, free-budget constraints and job-first scope. Internal evidence: `DEPIN_ML_PHASE1_DATASET_FEASIBILITY.md`, `DEPIN_ML_PHASE2A_EVALUATION_INFRASTRUCTURE.md`, `DEPIN_ML_PHASE2B_BASELINE_EVALUATION.md`, `DEPIN_ML_PHASE2C_LSTM_EVALUATION.md`, and PR #4 verification reports. These are historical evidence, not substitutes for checking current code.

External technical references consulted for terminology and scope (not claims of project compliance):

- NIST SP 800-82 Rev. 3, Guide to Operational Technology Security: https://csrc.nist.gov/pubs/sp/800/82/r3/final
- MITRE ATT&CK for ICS, techniques: https://attack.mitre.org/techniques/ics/
- MITRE, Manipulation of View: https://attack.mitre.org/techniques/T0832/
- MITRE, Unauthorized Reporting Message: https://attack.mitre.org/techniques/T1692/002/
- NIST IR 8202, Blockchain Technology Overview: https://csrc.nist.gov/pubs/ir/8202/final
- Hyperledger Fabric endorsement policies: https://hyperledger-fabric.readthedocs.io/en/latest/endorsement-policies.html
- NIST, Digital Twins for Advanced Manufacturing: https://www.nist.gov/programs-projects/digital-twins-advanced-manufacturing
- Render free instance limitations: https://render.com/docs/free
- SKAB official benchmark: https://github.com/waico/SKAB
- BATADAL candidate benchmark (simulated hydraulic network): https://www.batadal.net/data.html

**End of vision. Adoption of this document does not itself authorize any code change or new research phase.**
