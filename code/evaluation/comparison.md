# Phase 7 Agent vs Baseline & Ablation Comparison

- **Development cases evaluated:** `27`
- **Fixed observation-only deterministic baseline feasible:** `27/27`
- **Active Phase 6 agent feasible:** `27/27` (matches policy optimal: `27/27`)
- **Media ablation:** creative cases emitted=`2`, completed media calls=`0`, failed media calls=`5`. Removing media removes grounded visual timestamps; agent currently had 0 completed media calls due to equal start/end interval calls on Qwen3-1.7B.
- **Comparison ablation:** completed comparison cases=`2`, analyzed emitted=`2`, without comparison evidence=`0`.
- **Fresh-repeat variance (10 probes x 2):** `unmeasured (saved-trace deterministic ablation run without GPU contention)`.
