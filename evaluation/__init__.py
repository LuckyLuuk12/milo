"""Automated LLM-based evaluation framework for MILO. See README.md."""

import os

# DeepEval sends anonymous telemetry by default; keep benchmark runs local.
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
os.environ.setdefault("ERROR_REPORTING", "NO")
