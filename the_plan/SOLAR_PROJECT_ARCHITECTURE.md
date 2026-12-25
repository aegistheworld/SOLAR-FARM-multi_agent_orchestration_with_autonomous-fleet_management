# SOLAR PROJECT — SYSTEM ARCHITECTURE

## What we are actually doing right now (simulation, one solar block)

One single system, a small set of nodes in one loop, running fully in simulation on one solar block — and the point is that both branches **do real work**, not just detect. Simulated thermal, RGB, LiDAR, inverter telemetry, and weather streams come in, get cleaned and time-synced at the edge, and perception turns them into understanding: hotspot detection, tracking, panel-ID association, fusion, and VLM classification of *hotspot vs dust vs shadow vs cell defect*. That updates a world model that knows every panel, its expected temperature curve, and its history. The agent sits on top, reasons about the fault, checks panel history and baseline, and decides what to actually do — and that decision splits into two branches of the same system. In the **non-robot branch**, the agent does real software work: it opens a work order in the O&M system, flags the string for shutdown through the inverter API, schedules a cleaning crew if it's dust, updates the panel's maintenance record, notifies the right human with the evidence, and logs everything — no human had to sit and watch. In the **robot branch**, the same agent, through the same safety gate, tasks a simulated ground rover to drive to that exact panel, take a close-up thermal confirmation, and then **physically act**: brush the dust off the panel and re-scan to verify the temperature dropped, or if it's a real fault, drive to the string combiner box and trip the disconnect to isolate the bad string — then record video evidence and feed the result back. Same detection, same world model, same agent, same tools — one policy toggle decides whether the dispatch goes to an API or to a robot. Every event, decision, and outcome flows back into the world model so it corrects its beliefs and learns. One loop, learned brain inside a deterministic safety envelope, both branches doing real work, running end-to-end in sim.

### The ground everything stands on — the Spatial Twin (Main Step 1, done)

The block is modelled as a locked, versioned, queryable **static twin**:

- locked `site_spec.yaml` v0.1 (`faafebc57ba3…`) + `site_spec.lock` + drift detection + explicit relock
- 77 coordinate frames — `wgs84 → site_enu → block_origin → array_origin → R-01…R-08 → P-0001…P-0040` + sensors, assets, robots, gate
- ontology — 26 classes, 7 zones, 284 relationships
- USD scene (`solar_block.usda`, Isaac) + MuJoCo scene (`solar_block.xml`, 78 bodies / 93 geoms)
- panel registry — 40 panels, 2 strings, `CB-01`, `DS-01`/`DS-02`, `INV-01` — + baselines (6-point curves, $T = T_{\text{ambient}} + (\text{irradiance}/1000)\times 25$)
- tf2 tree live over ROS 2 — 74 static + 2 dynamic (`RV-01`, `DR-01`)
- twin versioning — `twin_manifest.json` v0.1 (8 hashed artifacts), per-version snapshots, append-only history, diff tool
- query interface — `query_twin.py` answers panel / frame / string questions, `--json`, refuses drifted data

**Boundary rule:** the twin is *static truth* — what the site is supposed to be. Live state (temperature, position, dust, history) belongs to the world model. Nobody writes live state into the twin.

---

## Flow diagram — solar block practice system (hub-and-spoke, upgraded)

```
                              ┌──────────────────────────────────────────┐
                              │          OPERATOR / C2 (HITL)            │
                              │  HUD · live_media · alert_dispatch ·     │
                              │  audit_replay · external_API ·           │
                              │  decision_record_view                    │
                              └────────┬────────────────────┬────────────┘
                                       │query/HITL          │override/audit
                                       │··▶                 │··▶
                                       ▼                    ▼
      ┌────────────────────────────────────────────────────────────────────────┐
      │     IDENTITY & ASSET REGISTRY (sensors·robots·panels·certs)            │
      │     + ADVERSARY DEFENCE (signed streams·sensor attestation·            │
      │       command whitelists·anti-spoof)                                   │
      └───────────────────────────────┬────────────────────────────────────────┘
                                      │auth to every node
                                      ▼
      ┌────────────────────────────────────────────────────────────────────────┐
      │  COMMS / NETWORK (5G·mesh·Starlink·PTP/chrony·comms_denied)             │
      │  + TIME AUTHORITY (one clock: sim time / wall time — same everywhere)   │
      └───────────────────────────────┬────────────────────────────────────────┘
                                      │transport
                                      ▼
      ┌────────────────────────────────────────────────────────────────────────┐
      │     PHYSICAL (simulated) SOLAR BLOCK                                   │
      │  thermal · RGB · LiDAR · inverter telemetry · weather                  │
      │  ground rover (brush + arm) · drone-in-box ·                            │
      │  string disconnect box · siren                                         │
      └───────┬──────────────────────────────────────────────┬─────────────────┘
              │raw streams                                   │robot telemetry
              ▼                                              ▼
   ┌──────────────────────────────────┐        ┌────────────────────────────────────┐
   │  EDGE COMPUTE (on-prem)          │        │  ROBOT ONBOARD STACK (per robot)   │
   │  drivers · PTP · preprocess      │        │  onboard sensors · compute ·       │
   │  radiometric/CLAHE · calib       │        │  local_tracker · local_safety ·    │
   │  edge_fusion · health · power    │        │  local_planner (Nav2/tf) ·         │
   │  STALENESS · DEGRADED check      │        │  controller (MPC/WBC/FOC) ·        │
   └───────┬──────────────────────────┘        │  arm/brush controller ·            │
           │DDS                                │  battery_mgr · comms_fallback      │
           ▼                                   └──────────────┬─────────────────────┘
   ┌──────────────────────────────────────────────────────────┴─────────────────┐
   │                        PERCEPTION                                          │
   │  det_thermal · det_RGB · lidar_cluster · radar_CFAR ·                      │
   │  tracker (ByteTrack/Kalman) · multi_sensor_fusion (CI/JPDA) ·              │
   │  panel_id_association (uses twin COVERAGE MAP) ·                           │
   │  state_est · predictor (temp trend) · anomaly ·                            │
   │  VLM_classifier (hotspot vs dust vs shadow vs defect) ·                    │
   │  event_generator → structured fault JSON                                   │
   └───────┬───────────────────────────────┬───────────────────────────────────┘
           │DDS                            │DDS
           ▼                               ▼
   ┌───────────────────────┐  ┌────────────────────────┐  ┌──────────────────────────┐
   │    SPATIAL TWIN       │  │     PANEL REGISTRY     │  │      WORLD MODEL         │
   │    (static truth)     │◀▶│  panel IDs ·           │◀▶│  scene_graph ·           │
   │  locked spec (v0.1) · │  │  expected temp curve · │  │  knowledge_graph ·       │
   │  frames (77) ·        │  │  history ·             │  │  learned_dynamics ·      │
   │  ontology ·           │  │  maintenance log ·     │  │  uncertainty_engine ·    │
   │  USD + MuJoCo scene · │  │  baseline store        │  │  memory · world_query    │
   │  tf2 tree ·           │  └──────────┬─────────────┘  └───────────┬──────────────┘
   │  COVERAGE MAP ·       │             │                            │
   │  twin manifest ·      │             │◀─▶ query/update            │◀─▶ query/update
   │  query API            │             ▼                            ▼
   └──────────┬────────────┘
              │◀─▶ twin query (perception, world model, agent, robots)
              └───────────────────────────────────────────────────┐
                                                                  ▼
   ┌───────────────────────────────────────────────────────────────────────────┐
   │                             AGENT                                         │
   │  reasoning_agent (LLM/VLM) · planner ·                                    │
   │  tool_registry · policy_engine (L0–L3) ·                                  │
   │  AUTHORITY MATRIX (action × zone × robot × site) ·                        │
   │  HITL · task_dispatcher · multi_agent_coordinator                          │
   └───────┬────────────────────────────────────────┬──────────────────────────┘
           │ non-robot branch                       │ robot branch
           │ (real software work)                   │ (real physical work)
           ▼                                        ▼
   ┌────────────────────────────────────────────────────────────────────────────┐
   │            SAFETY / ACTION GATE  (same gate, both branches)                │
   │  permission · AUTHORITY MATRIX · confirmation ·                           │
   │  reversibility / undo-log · geofence · CBF/reachability ·                 │
   │  runtime_verifier · kill_switch · power · comms-loss fail-safe ·          │
   │  stale / contradictory → HOLD SAFE                                        │
   └───────┬──────────────────────────────────────────┬─────────────────────────┘
           │ allow (software actions)                 │ allow (robot actions)
           ▼                                          ▼
   ┌────────────────────────┐              ┌────────────────────────────────────┐
   │ WORK-ORDER / O&M API   │              │            ACTUATION               │
   │ open work order ·      │              │  rover: drive → confirm →          │
   │ schedule cleaning crew │              │    brush dust off → re-scan        │
   │ flag string shutdown · │              │    OR trip string disconnect       │
   │ update panel record ·  │              │    at combiner box                 │
   │ notify human ·         │              │  drone: close-up thermal           │
   │ log evidence           │              │  siren · video evidence            │
   └─────────┬──────────────┘              └───────────┬────────────────────────┘
             │                                         │ result + evidence
             ▼                                         ▼
   ┌────────────────────────────────────────────────────────────────────────────┐
   │   RESTORE / UNDO PATH  (re-energize the string after the fix · verify it ·  │
   │   close the work order · undo log for electrical actions)                  │
   └───────────────────────────────────┬────────────────────────────────────────┘
                                       ▼
   ┌────────────────────────────────────────────────────────────────────────────┐
   │   FEEDBACK → WORLD MODEL (panel state, belief correction,                  │
   │   outcome label, audit history)                                            │
   │   + DECISION RECORD / PROVENANCE (inputs snapshot, twin version,           │
   │     model version, evidence, trace id) — reproducible audit replay         │
   └────────────────────────────────────────────────────────────────────────────┘

   Cross-cutting wrappers:
     EVENT BUS (DDS ║ Kafka/MQTT) ·
     DATA & LEARNING (rosbag2·data_lake·model_registry·training·continual·OTA) ·
     SIMULATION (Isaac/MuJoCo·noise_models·domain_random·scenario_runner·sim_to_real) ·
     FLEET MANAGER (task_queue·robot_state·charging·fleet_health·OTA) ·
     INFRASTRUCTURE (k8s·observability·secrets·SBOM·signed models·audit log·PTP) ·
     TIME AUTHORITY (PTP/chrony · sim time / wall time, one clock everywhere) ·
     DEGRADED-MODE (health · staleness · contradiction → hold safe, tell operator) ·
     DECISION RECORD / PROVENANCE (inputs snapshot · twin version · model version · trace id) ·
     ADVERSARY DEFENCE (signed streams · sensor attestation · command whitelists · anti-spoof)
```

**The one toggle:** `robot_enabled` in the policy engine — ON sends the dispatch through the safety gate to the robot that physically cleans or isolates; OFF routes the same dispatch to the work-order API that opens a ticket, schedules a crew, and flags the string. Everything upstream is identical. Both branches pass through the same safety / action gate — the toggle only changes the dispatch target (API vs robot), never whether the action is vetted.

---

## Strengthening upgrades — the why and the where

### 1. Both branches pass through the safety gate — the non-robot branch is physical too

"Flag string for shutdown through the inverter API" is a physical act — it cuts power. In the first version it sat outside the safety gate because it was "only an API". It now goes through the same **SAFETY / ACTION GATE**: permission, confirmation, reversibility, undo-log.

```
   AGENT decision
        │
        ├─ non-robot branch ─▶ SAFETY / ACTION GATE ─ allow ─▶ WORK-ORDER / O&M API
        │                         (permission · authority matrix ·       │
        │                          confirmation · reversibility ·        ▼
        │                          undo-log · stale → HOLD SAFE)    RESTORE / UNDO
        │                                                           (re-energize · close WO)
        │
        └─ robot branch ─────▶ SAFETY / ACTION GATE ─ allow ─▶ ACTUATION (rover · drone)
                                  (geofence · CBF/reachability · runtime_verifier ·
                                   kill_switch · power · comms-loss fail-safe)
```

### 2. Restore / undo — the trip is not one-way

The first version tripped a string; nothing in the architecture brought it back. Added the **RESTORE / UNDO PATH**: re-energize the string after the fix, verify the fix, close the work order, keep an undo log for electrical actions and a full audit trail.

### 3. Degraded / stale-data mode — one rule everywhere

What if a camera dies, a value is 5 minutes old, comms drop, or thermal and LiDAR disagree? Only the robot had a comms fail-safe. The whole loop now has one rule: **if data is stale or contradictory, don't act — hold safe, tell the operator, log the event.**

```
   every node (edge · perception · twin world model · agent · robot)
        │ health · staleness · contradiction check
        ├─ fresh & agreed ───────────────────────────▶ continue the loop
        └─ stale · contradictory · comms lost ───────▶ HOLD SAFE (no action)
                                                       · tell the operator
                                                       · log the event
```

### 4. One time authority

Sim time vs wall time — one clock everywhere: PTP/chrony in the field, `/clock` sim-time in simulation. Lives in COMMS / NETWORK as the TIME AUTHORITY box and in the cross-cutting wrappers.

### 5. Twin reconciliation (re-capture) — the twin can hear the world disagree

The versioning loop says "re-capture → diff → version → publish", but nothing in the architecture actually *captures* the world — the twin only changes by editing `site_spec.yaml`. In reality perception will see something the twin doesn't (a missing panel, a moved fence, a new sensor). Added the path:

```
   perception / sensors ── sees what the twin doesn't (missing panel · moved fence · new sensor)
        ▼
   TWIN MISMATCH  (perception answer ≠ query_twin answer)
        ▼
   PROPOSE SPEC CHANGE  (draft + evidence)
        ▼
   HUMAN APPROVES (HITL)
        ▼
   RELOCK → new spec hash + version
        ▼
   REBUILD: frames → ontology → scenes → registry → tf2 → twin manifest
        ▼
   DIFF → VERSION (v0.x) → PUBLISH  (new twin version is the truth)
```

### 6. Decision record / provenance

"Audit replay" only works if you record what the agent *saw*, not just what it said: the inputs snapshot, the twin version, the model version, the evidence, a trace id. Then a decision is reproducible — same inputs → same answer. Every decision and outcome now carries a trace id + twin version into the DECISION RECORD / PROVENANCE node.

### 7. Authority matrix — per action, not one global toggle

One global `robot_enabled` plus L0–L3 is fine for the practice block; real use is per action / zone / robot / site — e.g. cleaning allowed by rover, isolation only with human approval. Write the matrix now, implement later:

| Dimension | Example values | Effect |
|---|---|---|
| action | cleaning · isolation / disconnect · string shutdown | which action class is being dispatched |
| zone | row R-xx · combiner zone · gate zone | where it happens |
| robot | RV-01 · DR-01 | which unit performs it |
| site | SOLAR-BLK-01 (multi-site later) | which site's policy |
| approval | auto · confirm · human approval required | required authority tier |

### 8. Adversary defence — later, but this is a defense company

The diagram assumes honest sensors and links. The identity registry is authentication; eventually we want **signed streams, sensor attestation, command whitelists, anti-spoof**. Not urgent for solar, urgent for the goal. Placed in the IDENTITY & ASSET REGISTRY box and the cross-cutting wrappers.

### 9. Twin strengthening — coverage map

The twin has frames + ontology, but it doesn't say *which sensor sees which panel*. That is a pure-geometry frustum test from frames + intrinsics: e.g. this thermal camera at yaw 56°, pitch 15° down sees P-0001…P-0005. Perception's panel-ID association lives or dies on this, and sensor sim needs it too. **Do this before sensor simulation.**

### 10. Twin strengthening — sensor intrinsics + noise model

Extrinsics live in frames; intrinsics (FOV, resolution, focal length, temperature range, noise) belong in the spec. Without them nothing can project a detection onto a panel. If they're already in `site_spec.yaml`, fine — otherwise it's a small addition.

### 11. Robot model — placeholder now, controllable later

In MuJoCo the rover and drone are bodies at their dock poses — no wheels, no joints, no actuators, no arm/brush, no mass/inertia. The robot branch later needs a truly controllable model. That can wait for the robot step, but know it isn't there yet.

### 12. Twin boundary — static truth vs live state

The twin is *what the site is supposed to be*. Live state (temperature, position, dust, history) belongs to the world model. If the agent writes live state into the twin, you lose the difference between "known" and "expected".
- **Twin vs world model:** the twin is static truth (design — what the site is supposed to be, versioned and locked). The world model is live state (what is true now). Live state is never written into the twin; design changes go through spec relock → rebuild → new twin version.

### 13. Physical sanity checks in the spec verify

The lock stops changes, not a typo made on day one: row spacing vs array size, string panel count vs string capacity, gate width vs rover width — a small physical sanity check in the spec verify.

**Bottom line:** none of the architecture points block Main Step 2 — they're strengthenings, not a redesign. Of the twin gaps, the only one to do before sensor simulation is the **coverage map + intrinsics**, because the first line of perception needs it.