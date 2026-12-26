# SOLAR PROJECT — SYSTEM ARCHITECTURE

## What we are actually doing right now (simulation, one solar block)

One single system, a small set of nodes in one loop, running fully in simulation on one solar block — and the point is that both branches **do real work**, not just detect. Simulated thermal, RGB, LiDAR, radar, inverter telemetry, and weather streams come in, get cleaned and time-synced at the edge, and perception turns them into understanding: hotspot detection, tracking, panel-ID association, fusion, and VLM classification of *hotspot vs dust vs shadow vs cell defect*. That updates a world model that knows every panel, its expected temperature curve, and its history. The agent sits on top, reasons about the fault, checks panel history and baseline, and decides what to actually do — and that decision splits into two branches of the same system. In the **non-robot branch**, the agent does real software work: it opens a work order in the O&M system, flags the string for shutdown through the inverter API, schedules a cleaning crew if it's dust, updates the panel's maintenance record, notifies the right human with the evidence, and logs everything — no human had to sit and watch. In the **robot branch**, the same agent, through the same safety gate, tasks a simulated ground rover to drive to that exact panel, take a close-up thermal confirmation, and then **physically act**: brush the dust off the panel and re-scan to verify the temperature dropped, or if it's a real fault, drive to the string combiner box and trip the disconnect to isolate the bad string — then record video evidence and feed the result back. Same detection, same world model, same agent, same tools — one policy toggle decides whether the dispatch goes to an API or to a robot. Every event, decision, and outcome flows back into the world model so it corrects its beliefs and learns. One loop, learned brain inside a deterministic safety envelope, both branches doing real work, running end-to-end in sim.

---

![alt text](<samples/transform+sensor publish.png>)

## Flow diagram — solar block practice system (hub-and-spoke, upgraded)

```
                         ┌────────────────────────────────────────────┐
                         │            OPERATOR / C2  (HITL)           │
                         │ HUD · live_media · alert_dispatch ·        │
                         │ audit_replay · external_API ·              │
                         │ decision_record_view · override · kill     │
                         └──────────────────────┬─────────────────────┘
                                                │ query / HITL · override / audit
                                                │ ··▶
                                                ▼
      ┌──────────────────────────────────────────────────────────────────────────┐
      │  IDENTITY & ASSET REGISTRY (sensors · robots · panels · certs)            │
      │  + ADVERSARY DEFENCE (signed streams · sensor attestation ·              │
      │    command whitelists · anti-spoof)                                      │
      └───────────────────────────────────┬──────────────────────────────────────┘
                                          │ auth to every node
                                          ▼
      ┌──────────────────────────────────────────────────────────────────────────┐
      │  COMMS / NETWORK (5G · mesh · Starlink · PTP/chrony · comms_denied)      │
      │  + TIME AUTHORITY (one clock: sim time / wall time · monotonic in epoch) │
      │  + RUN / EPOCH (epoch_id · dataset_fingerprint · clock jump = new epoch) │
      └───────────────────────────────────┬──────────────────────────────────────┘
                                          │ transport
                                          ▼
      ┌──────────────────────────────────────────────────────────────────────────┐
      │  PHYSICAL (simulated) SOLAR BLOCK                                        │
      │  thermal · RGB · LiDAR · radar · inverter telemetry · weather            │
      │  ground rover (brush + arm) · drone-in-box ·                             │
      │  string disconnect box · siren                                           │
      └─────────┬───────────────────────────────────────────────┬────────────────┘
                │ raw streams                                   │ robot telemetry
                ▼                                               ▼
   ┌───────────────────────────────┐             ┌───────────────────────────────────────┐
   │  STREAM CONTRACT (sim ⇄ real) │             │  ROBOT ONBOARD STACK (per robot)      │
   │  schema · units · frame_id    │             │  onboard sensors · compute ·          │
   │  stamp = time authority       │             │  local_tracker · local_safety ·       │
   │  version envelope:            │             │  local_planner (Nav2/tf) ·            │
   │  twin · sim · epoch · sensor  │             │  controller (MPC/WBC/FOC) ·           │
   │  refuse mismatched envelope   │             │  arm/brush controller ·               │
   └───────────────┬───────────────┘             │  battery_mgr · comms_fallback         │
                   │ DDS                          └──────────────────┬────────────────────┘
                   ▼                                                │
   ┌──────────────────────────────────┐                             │
   │  EDGE COMPUTE (on-prem)          │                             │
   │  drivers · PTP · preprocess      │                             │
   │  radiometric/CLAHE · calib       │                             │
   │  edge_fusion · health · power    │                             │
   │  STALENESS · DEGRADED check      │                             │
   │  stale / conflicting → HOLD SAFE │                             │
   └───────────────┬──────────────────┘                             │
                   │ DDS                                            │
                   ▼                                                ▼
   ┌──────────────────────────────────────────────────────────────────────────┐
   │                        PERCEPTION                                        │
   │  det_thermal · det_RGB · lidar_cluster · radar_CFAR ·                   │
   │  tracker (ByteTrack/Kalman) · multi_sensor_fusion (CI/JPDA) ·           │
   │  panel_id_association (uses twin SENSOR VISIBILITY GRAPH) ·             │
   │  state_est · predictor (temp trend) · anomaly ·                         │
   │  VLM_classifier (hotspot vs dust vs shadow vs defect) ·                 │
   │  event_generator → structured fault JSON                                │
   └───────┬──────────────────────────────────┬───────────────────────────────┘
           │ DDS                              │ DDS
           ▼                                  ▼
   ┌──────────────────────────┐  ┌──────────────────────────┐  ┌──────────────────────────┐
   │     SPATIAL TWIN         │  │     PANEL REGISTRY       │  │      WORLD MODEL         │
   │     (static truth)       │◀▶│  panel IDs ·             │◀▶│  scene_graph ·           │
   │  locked spec ·           │  │  expected temp curve ·   │  │  knowledge_graph ·       │
   │  frames (77) ·           │  │  history ·               │  │  learned_dynamics ·      │
   │  ontology ·              │  │  maintenance log ·       │  │  uncertainty_engine ·    │
   │  USD + MuJoCo scene ·    │  │  baseline store          │  │  memory · world_query ·  │
   │  tf2 tree ·              │  └────────────┬─────────────┘  │  belief correction ·     │
   │  SENSOR VISIBILITY GRAPH │               │                │  epoch-scoped state      │
   │  twin manifest ·         │               │                └────────────┬─────────────┘
   │  query API               │               │◀─▶ query/update             │
   └──────────┬───────────────┘               │                             │
              │◀─▶ twin query (perception · world model · agent · robots) │
              └─────────────────────────────┐                             │
                                            ▼                             ▼
   ┌───────────────────────────────────────────────────────────────────────────┐
   │                                AGENT                                       │
   │  reasoning_agent (LLM/VLM) · planner · arbitration (multi-fault priority) │
   │  tool_registry · policy_engine (L0–L3) · robot_enabled toggle             │
   │  AUTHORITY MATRIX (action × zone × robot × site) · HITL ·                 │
   │  task_dispatcher · multi_agent_coordinator                                 │
   └──────────┬─────────────────────────────────────────────┬──────────────────┘
              │ non-robot branch (software work)            │ robot branch (physical work)
              ▼                                             ▼
   ┌───────────────────────────────────────────────────────────────────────────┐
   │            SAFETY / ACTION GATE  (same gate, both branches)               │
   │  permission · AUTHORITY MATRIX · gate-owned truth (twin+registry+sensors)│
   │  confirmation · reversibility / undo-log · geofence · CBF/reachability ·  │
   │  runtime_verifier · kill_switch · power · comms-loss fail-safe ·          │
   │  stale / contradictory → HOLD SAFE → tell operator → log event           │
   └──────────┬─────────────────────────────────────────────┬──────────────────┘
              │ allow (software actions)                    │ allow (robot actions)
              ▼                                             ▼
   ┌──────────────────────────┐  ┌───────────────────────────────────────────────┐
   │  WORK-ORDER / O&M API    │  │                 ACTUATION                      │
   │  open work order ·       │  │  rover : drive → confirm → brush dust off →   │
   │  schedule cleaning crew ·│  │          re-scan  OR  trip string disconnect  │
   │  flag string shutdown ·  │  │          at combiner box                      │
   │  update panel record ·   │  │  drone : close-up thermal · video evidence ·  │
   │  notify human ·          │  │  siren : alert                                │
   │  log evidence            │  └────────────────────────┬──────────────────────┘
   └──────────┬───────────────┘                           │
              │ result + evidence                         │ result + evidence
              ▼                                           ▼
   ┌────────────────────────────────────────────────────────────────────────────┐
   │   ACTION LIFECYCLE   proposed → gated → dispatched → executed →           │
   │                      effect verified → closed                              │
   │                      failed → retry → ESCALATE → OPERATOR / C2 + WO        │
   │   RESTORE / UNDO PATH   re-energize string after fix · verify · close WO · │
   │                         undo log for electrical actions                    │
   └───────────────────────────────────┬────────────────────────────────────────┘
                                       ▼
   ┌────────────────────────────────────────────────────────────────────────────┐
   │   FEEDBACK → WORLD MODEL  (panel state · belief correction ·              │
   │   outcome label · audit history · epoch-scoped)                           │
   │   DECISION RECORD / PROVENANCE  (inputs snapshot · twin version ·          │
   │   model version · epoch_id · evidence · trace id)                         │
   └───────────────────────────────────┬────────────────────────────────────────┘
                                       ▼
   ┌───────────────────────────────────┐
   │   EVALUATION HARNESS              │
   │  truth-keyed scorecard (frozen)   │
   │  P/R per class · false alarms ·   │
   │  latency · decision · effect ·    │
   │  robustness (severity / noise)    │
   │  CERTIFICATION GATE               │
   │  no model / policy goes live      │
   │  without passing                  │
   └───────────────┬───────────────────┘
                   ▼
          MODEL REGISTRY (promote / hold)

   Cross-cutting wrappers:
     EVENT BUS (DDS ║ Kafka/MQTT)
     DATA & LEARNING (rosbag2 · data_lake · model_registry · training · continual · OTA)
     EVALUATION / CERTIFICATION (truth-keyed scorecard · frozen benchmark · go-live gate)
     SIMULATION (Isaac/MuJoCo · noise_models · domain_random · scenario_runner ·
                 degradation_injector · sim_to_real · sim_fidelity monitor)
     FLEET MANAGER (task_queue · robot_state · charging · fleet_health · OTA)
     INFRASTRUCTURE (k8s · observability · secrets · SBOM · signed models · audit log · PTP)
     TIME AUTHORITY (PTP/chrony · sim/wall one clock · monotonic inside an epoch)
     RUN / EPOCH (epoch_id · dataset_fingerprint · reset state on clock jump)
     STREAM CONTRACT (schema · units · frame_id · stamp · version envelope — sim ⇄ real seam)
     DEGRADED-MODE (health · staleness · contradiction → hold safe, tell operator)
     DECISION RECORD / PROVENANCE (inputs snapshot · twin · model · epoch · trace id)
     ADVERSARY DEFENCE (signed streams · sensor attestation · command whitelists · anti-spoof)

   THE ONE TOGGLE: robot_enabled (policy engine) — same detection, same world model,
   same agent, same tools, same SAFETY GATE; only the dispatch target differs (API ⇄ robot).
```

The one toggle: robot_enabled in the policy engine — ON sends the dispatch through the safety gate to the robot that physically cleans or isolates; OFF routes the same dispatch to the work-order API that opens a ticket, schedules a crew, and flags the string. Everything upstream is identical. Both branches pass through the same safety / action gate — the toggle only changes the dispatch target (API vs robot), never whether the action is vetted.