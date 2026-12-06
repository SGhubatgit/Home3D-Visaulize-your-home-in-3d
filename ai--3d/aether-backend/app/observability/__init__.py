"""P3-OBSERVABILITY-001: traces, GenAI spans and metrics.

`tracing` records OpenTelemetry spans into the app's own database (one trace
per project run, keyed by the run's correlation id); `metrics` derives the
operational figures from what the app already persists. Both carry ids,
counts, model names and durations only - never a brief, a prompt, an image or
a key.
"""
