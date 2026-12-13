# Phase 5 independent review

The selected local media configuration meets the development pilot gate. This does not measure final campaign recommendation accuracy.

## Measured live results

The judge reran all 25 frozen v3 probes with Qwen3-VL, prompt observe.v2.frame_evidence, eight-frame input budget and 8192-token context. No external APIs were called.

| Configuration | Required facts | Timed cues | Invented audio | Negatives | Result |
|---|---|---|---|---|---|
| Qwen3-VL uniform frames plus local audio | 23/25, 92% | 8/9, 88.9% | 0 | 5/5 | Pass |
| Qwen3-VL targeted frames plus local audio | 21/25, 84% | 5/9, 55.6% | 0 | 5/5 | Fail, experimental |

Sampled GPU usage reached 2627 MiB. The live uniform route's recorded average response latency was 3964 ms, excluding server initialization and some shared audio/coarse-processing work. This is not full-run throughput. Cache replay reports zero inference latency and must not replace the live measurement.

Local inventory independently passed 60/60 decoded images, 28/28 videos and 594/594 reconciled segment rows, including ten explained container-padding cases.

## Fixes made

- Invalidated stale pre-decoder-change observations using extraction version phase5.extract.v2.fullspan8.
- Increased bounded local frame coverage and context. Added explicit frame-handle evidence instructions so Python supplies original timestamps.
- Selected measured Qwen3-VL as the default candidate. Preserved rejected LFM3 baseline and targeted-route failures.
- Prevented local replay misses from launching vision or ASR inference. Added case/content/model-bound audio-service caching.
- Moved the shared local speech/audio service to media/audio.py so Phase 6 tools do not import evaluator code.
- Added explicit model/route subset arguments and corrected local reports that previously displayed cloud pricing estimates.

## Remaining limitations

The uniform route missed one of the two city/copy facts in p02 and the copy/CTA fact in p18. The tone was identified but not localized precisely in p08. Two targeted responses exceeded their JSON output budget and failed validation. These remain reported failures, not erased labels. Targeted inspection is available for experiments but is not the accepted default.

Hold-out results, complete investigator reasoning, allocation explanations, clean CPU release performance and the 500-case run remain unmeasured. Phase 6 may integrate the selected uniform configuration with existing validation and explicit uncertainty handling.
