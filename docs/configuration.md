# Configuration

`faultline.yaml` is found in the current directory or the nearest one above. Unknown keys are errors.

```yaml
version: 1
project: my-app
home: .faultline          # relative to this file
offline: true             # refuse live replay

capture:
  capture_inputs: true
  capture_outputs: true
  capture_exceptions: true
  redact: true
  extra_sensitive_fields: [iban]
  extra_patterns: ['CUST-\d{6}']
  skip_names: [read_medical_record]   # never store this tool's content

pricing:                  # US dollars per million tokens
  my-model: {input: 1.0, output: 4.0}

retention: {keep_last: 5000}          # used by `faultline clean`; labelled traces are kept

agents:
  support:
    target: my_app.agents:support_agent
    variables:
      prompt: {default: v1, choices: [v1, v2]}
    live:                 # only with `replay --live`
      models: true
      tools: [search_*]
      side_effects: []
      hosts: [api.openai.com]
      max_calls: 50
      max_cost_usd: 0.50

test_files: ["faultline_tests/*.yaml"]
```

A cost is shown only when the provider reports one or a price is configured. It is never guessed.

## Regression tests

```yaml
name: refund-policy
agent: support
mode: run                 # run, fixture or counterfactual
baseline: refund-policy.jsonl
config: {prompt: v2}
rules: [outcome_success]
allow_divergence: uncertain   # none, uncertain or any
```

- `run` executes the agent for real, side effects included. The network is blocked, loopback too, except for `allow_hosts: [127.0.0.1]`.
- `fixture` serves every tool and model call from the baseline.
- `counterfactual` applies `config` on top of the baseline's.

A test that lacks a recorded answer is `invalid`. It does not pass.
