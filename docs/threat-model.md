# Threat model

FAULTLINE stores what your agent saw and did, which may include customer data and secrets. It runs as you, on your machine.

| Threat | What is done | What remains |
|---|---|---|
| Secrets written to disk | Known key formats and field names are masked before storage and again on export | Unknown formats, binary artifacts, and secrets split over several fields. Add patterns, or `skip_names` |
| Private model reasoning | Known reasoning fields and blocks are dropped even with redaction off | Reasoning written into ordinary text |
| A web page reading the local server | Loopback only, Host header check, no CORS, custom header for writes, strict CSP | Other programs running as you can read the server and the files |
| Exposure on the network | A non-loopback address needs `--allow-remote` and `FAULTLINE_TOKEN` | No TLS and one shared token. Put a TLS proxy in front |
| Script in a trace | The dashboard renders text only; artifacts download, never open | |
| Hostile import file | JSON only, no pickle; limits on size, depth and count; content is never run | A large valid file still uses disk space |
| Replay repeating an action | Side effects are blocked unless allowed by name with `--live` | A tool not marked `side_effect`, or not wrapped at all, runs when your code calls it |
| Replayed code reaching the network | Outgoing connections are blocked in-process | Subprocesses and native code. This is not a sandbox |
| Hostile `faultline.yaml` | Safe YAML loader | It names Python code to import. Treat it like code, as you would `conftest.py` |
| Uploads | FAULTLINE makes no request of its own; there is no telemetry | The OpenAI Agents SDK uploads traces unless you call `install()` |

The database is not encrypted. File permissions are those of your user. Traces store a hash of the machine name, not the name.
Before sharing: `faultline export TRACE --no-content` leaves out inputs, outputs and artifacts.
