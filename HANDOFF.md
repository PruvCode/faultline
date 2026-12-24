# Handoff

State: version 0.1.0 is complete on `main`, in a private GitHub repository. CI passes. Status, evidence and open work are in
[FINAL_REPORT.md](FINAL_REPORT.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md); test commands are in
[CONTRIBUTING.md](CONTRIBUTING.md).

Decisions to keep:

- Do not change `src/faultline/divergence` because of a held-out benchmark mistake.
- An unmatched call ends the whole replay, because agents often swallow tool errors.
- An id that the recording or configuration already contains is never matched as a renamed one.
- Tools marked `local=True` run for real in counterfactual replay and are never mixed with recorded answers.
- No price table is shipped. Missing cost or tokens are "not reported", never 0.
- The OpenAI Agents adapter must replace that SDK's trace processors, because the default one uploads.
