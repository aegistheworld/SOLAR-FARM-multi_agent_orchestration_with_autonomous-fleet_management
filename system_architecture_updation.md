## 1) The architecture — shape is right, a few things need strengthening

The core loop is honest and closed: streams → perception → world model → agent → two branches → feedback, with the safety gate, the `robot_enabled` toggle and the cross-cutting layers. That's not a toy — it's the real closed loop. No redesign needed. But these are the gaps I'd fix before trusting it long-term:

- **The non-robot branch also changes the physical world.** "Flag string for shutdown through the inverter API" is a physical act — it cuts power. On the diagram it sits outside the safety gate because it's "only an API". It still needs a gate (permission, confirmation, reversibility). And nothing in the architecture brings the string back after the fix — there's a **trip, no restore** path. Add a re-energize/undo workflow and an undo path for electrical actions.

- **No degraded / stale-data mode.** What happens when a camera dies, a value is 5 minutes old, comms drop, or thermal and LiDAR disagree? Right now only the robot has a comms fail-safe. The whole loop needs one rule: *if data is stale or contradictory, don't act — hold safe, tell the operator.* Plus one time authority (sim time vs wall time — same clock everywhere).

- **The twin can go stale.** The versioning loop says "re-capture → diff → version → publish", but nothing in the architecture actually *captures* the world — the twin only changes by editing the spec. In reality perception will see something the twin doesn't (a missing panel, a moved fence, a new sensor). Add a **reconciliation path**: perception vs twin mismatch → propose a spec change → human approves → relock → new twin version. The twin must be able to hear when the world disagrees with it.

- **Decision record / provenance.** "Audit replay" only works if you record what the agent *saw*, not just what it said: the inputs snapshot, the twin version, the model version, the evidence. Then a decision is reproducible — same inputs, same answer.

- **Authority is too coarse.** One global `robot_enabled` plus L0–L3 is fine for the practice block, but real use is per action / zone / robot / site — e.g. cleaning allowed by rover, isolation only with human approval. Write the authority matrix now, implement later.

- **Adversary — later, but this is a defense company.** The diagram assumes honest sensors and links. Identity registry is authentication; eventually you want signed streams, sensor attestation, command whitelists, anti-spoof. Not urgent for solar, urgent for the goal.

## 2) The 8 micro-steps — the twin is complete, but three gaps will bite later

What's there is solid: locked static truth, verified, versioned, queryable, refuses drift. But the twin stops at *"where everything is."*

- **Coverage map — which sensor sees which panel.** We have frames + ontology, but the twin doesn't say: *this thermal camera at yaw 56°, pitch 15° down sees P-0001…P-0005*. That's a pure-geometry frustum test from frames + intrinsics. Perception's panel-ID association lives or dies on this, and sensor sim needs it too. This is the one extra piece I'd add **before** sensor simulation.

- **Sensor intrinsics + noise model.** Extrinsics live in frames; intrinsics (FOV, resolution, focal length, temperature range, noise) belong in the spec. Without them nothing can project a detection onto a panel. If they're already in `site_spec.yaml`, fine — otherwise it's a small addition.

- **The robot model is a placeholder.** In MuJoCo the rover and drone are bodies at their dock poses — no wheels, no joints, no actuators, no arm/brush, no mass/inertia. The robot branch later needs a truly controllable model. That can wait for the robot step, but know it isn't there yet.

- **One boundary rule worth writing down now:** the twin is *static truth* — what the site is supposed to be. Live state (temperature, position, dust, history) belongs to the world model. If the agent writes live state into the twin, you lose the difference between "known" and "expected".

- **A small physical sanity check** in the spec verify — row spacing vs array size, string panel count vs string capacity, gate width vs rover width. The lock stops changes, not a typo made on day one.