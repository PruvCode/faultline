# Troubleshooting

Start with `faultline doctor`.

**No traces appear.** A decorator records only inside `with faultline.trace(...)`, or under `faultline record -- ...`. Check that
the program and the CLI use the same data directory: both take the nearest `.faultline`, or `FAULTLINE_HOME`.

**"recording is off".** Storage or `faultline.yaml` could not be opened. The message has the reason. `FAULTLINE_STRICT=1` raises it.

**A replay is `invalid`.** The agent asked something the recording cannot answer. The message names the first field that differs.
If the field changes in every run, pass `--ignore field`. If the request depends on the time or random numbers, take them from
the input. If the call is free and local, mark it `local=True`.

**"cannot be rebuilt".** The recorded result was an object without a JSON form. Return JSON data, annotate the return type, or
pass `rebuild=`.

**A harmless difference is called meaningful.** Compare with `--all` to see the evidence. Give the tool names that say what they
do, mark side effects, and state the outcome.

**Costs are "not reported".** Add the model under `pricing`.

**The dashboard has not been built.** In a source checkout, run `scripts/build_web.sh`. It needs Node 22.

**`import faultline` finds something else.** The PyPI package `faultline` is a different project. Uninstall it, then reinstall
`faultline-ai`.
