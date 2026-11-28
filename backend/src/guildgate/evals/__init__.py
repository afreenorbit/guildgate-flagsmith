"""flagsmith-agent-evals: run an LLM agent's eval suite as a Flagsmith experiment.

Each eval run is a Flagsmith identity. A multivariate flag assigns the run to a variant
(here: the planner strategy), the SDK records the exposure, and the checker's verdict is
sent as conversion events. Flagsmith Experimentation then computes lift, a credible
interval and the chance to win - and the winner ships with the same flag.
"""
