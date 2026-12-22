# Solar Farm (multi-agent orchestration & autonomous fleet management)

## What we are actually doing right now (simulation, one solar block)

One single system, a small set of nodes in one loop, running fully in simulation on one solar block — and the point is that both branches **do real work**, not just detect. Simulated thermal, RGB, LiDAR, inverter telemetry, and weather streams come in, get cleaned and time-synced at the edge, and perception turns them into understanding: hotspot detection, tracking, panel-ID association, fusion, and VLM classification of *hotspot vs dust vs shadow vs cell defect*. That updates a world model that knows every panel, its expected temperature curve, and its history. The agent sits on top, reasons about the fault, checks panel history and baseline, and decides what to actually do — and that decision splits into two branches of the same system. 

In the **non-robot branch**, the agent does real software work: it opens a work order in the O&M system, flags the string for shutdown through the inverter API, schedules a cleaning crew if it's dust, updates the panel's maintenance record, notifies the right human with the evidence, and logs everything — no human had to sit and watch. 

In the **robot branch**, the same agent, through the same safety gate, tasks a simulated ground rover to drive to that exact panel, take a close-up thermal confirmation, and then **physically act**: brush the dust off the panel and re-scan to verify the temperature dropped, or if it's a real fault, drive to the string combiner box and trip the disconnect to isolate the bad string — then record video evidence and feed the result back. Same detection, same world model, same agent, same tools — one policy toggle decides whether the dispatch goes to an API or to a robot. Every event, decision, and outcome flows back into the world model so it corrects its beliefs and learns. One loop, learned brain inside a deterministic safety envelope, both branches doing real work, running end-to-end in sim.

---

## Flow diagram — solar block practice system (hub-and-spoke)

```
                              ┌────────────────────────────────────┐
                              │        OPERATOR / C2 (HITL)        │
                              │  HUD · live_media · alert_dispatch │
                              │  audit_replay · external_API       │
                              └───────┬───────────┬────────────────┘
                                      │query/HITL │override/audit
                                      │··▶        │··▶
                                      ▼           ▼
      ┌────────────────────────────────────────────────────────────────────┐
      │        IDENTITY & ASSET REGISTRY (sensors·robots·panels·certs)     │
      └───────────────────────────────┬────────────────────────────────────┘
                                      │auth to every node
                                      ▼
      ┌────────────────────────────────────────────────────────────────────┐
      │   COMMS / NETWORK  (5G·mesh·Starlink·PTP/chrony·comms_denied)      │
      └───────────────────────────────┬────────────────────────────────────┘
                                      │transport
                                      ▼
      ┌────────────────────────────────────────────────────────────────────┐
      │   PHYSICAL (simulated) SOLAR BLOCK                                 │
      │  thermal · RGB · LiDAR · inverter telemetry · weather              │
      │  ground rover (brush + arm) · drone-in-box ·                      │
      │  string disconnect box · siren                                     │
      └───────┬───────────────────────────────────────┬────────────────────┘
              │raw streams                            │robot telemetry
              ▼                                       ▼
   ┌──────────────────────────────┐      ┌──────────────────────────────────┐
   │ EDGE COMPUTE (on-prem)       │      │ ROBOT ONBOARD STACK (per robot)  │
   │ drivers · PTP · preprocess   │      │ onboard sensors · compute ·      │
   │ radiometric/CLAHE · calib    │      │ local_tracker · local_safety ·   │
   │ edge_fusion · health · power │      │ local_planner (Nav2/tf) ·        │
   └───────┬──────────────────────┘      │ controller (MPC/WBC/FOC) ·       │
           │DDS                          │ arm/brush controller ·           │
           ▼                             │ battery_mgr · comms_fallback     │
   ┌─────────────────────────────────────┴──────────────────────────────┐
   │                      PERCEPTION                                     │
   │  det_thermal · det_RGB · lidar_cluster · radar_CFAR ·               │
   │  tracker (ByteTrack/Kalman) · multi_sensor_fusion (CI/JPDA) ·       │
   │  panel_id_association · state_est · predictor (temp trend) ·        │
   │  anomaly · VLM_classifier (hotspot vs dust vs shadow vs defect) ·   │
   │  event_generator → structured fault JSON                            │
   └───────┬──────────────────────┬──────────────────────────────────────┘
           │DDS                   │DDS
           ▼                      ▼
   ┌────────────────────┐   ┌──────────────────────────┐
   │  PANEL REGISTRY    │◀─▶│      WORLD MODEL         │
   │  panel IDs ·       │   │  scene_graph ·           │
   │  expected temp     │   │  knowledge_graph ·       │
   │  curve · history · │   │  learned_dynamics ·      │
   │  maintenance log · │   │  uncertainty_engine ·    │
   │  baseline store    │   │  memory · world_query    │
   └─────────┬──────────┘   └───────────┬──────────────┘
             │◀─▶ query/update         │◀─▶ query/update
             ▼                          ▼
   ┌────────────────────────────────────────────────────┐
   │                    AGENT                           │
   │  reasoning_agent (LLM/VLM) · planner ·             │
   │  tool_registry · policy_engine (L0–L3) ·           │
   │  HITL · task_dispatcher · multi_agent_coordinator  │
   └───────┬──────────────────────────────┬─────────────┘
           │ non-robot branch             │ robot branch
           │ (does real software work)    │ (does real physical work)
           ▼                              ▼
   ┌────────────────────────┐    ┌──────────────────────────┐
   │ WORK-ORDER / O&M API   │    │      SAFETY GATE         │
   │ open work order ·      │    │  geofence · permission · │
   │ schedule cleaning crew │    │  CBF/reachability ·      │
   │ flag string shutdown · │    │  runtime_verifier ·      │
   │ update panel record ·  │    │  kill_switch · power ·   │
   │ notify human ·         │    │  comms-loss fail-safe    │
   │ log evidence           │    └───────────┬──────────────┘
   └─────────┬──────────────┘                │ allow
             │                               ▼
             │                 ┌──────────────────────────────┐
             │                 │        ACTUATION             │
             │                 │  rover: drive → confirm →    │
             │                 │    brush dust off → re-scan  │
             │                 │    OR trip string disconnect │
             │                 │    at combiner box           │
             │                 │  drone: close-up thermal     │
             │                 │  siren · video evidence      │
             │                 └───────────┬──────────────────┘
             │                             │ result + evidence
             ▼                             ▼
   ┌──────────────────────────────────────────────────────────────┐
   │   FEEDBACK → WORLD MODEL (panel state, belief correction,     │
   │   outcome label, audit history)                              │
   └──────────────────────────────────────────────────────────────┘

   Cross-cutting wrappers: EVENT BUS (DDS ║ Kafka/MQTT) ·
   DATA & LEARNING (rosbag2·data_lake·model_registry·training·continual·OTA) ·
   SIMULATION (Isaac/MuJoCo·noise_models·domain_random·scenario_runner·sim_to_real) ·
   FLEET MANAGER (task_queue·robot_state·charging·fleet_health·OTA) ·
   INFRASTRUCTURE (k8s·observability·secrets·SBOM·signed models·audit log·PTP)
```

**The one toggle:** `robot_enabled` in the policy engine — ON sends the dispatch through the safety gate to the robot that physically cleans or isolates; OFF routes the same dispatch to the work-order API that opens a ticket, schedules a crew, and flags the string. Everything upstream is identical.
