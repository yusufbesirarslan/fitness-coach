"""Server-side attempt evidence: parse `[AI-USAGE]` lines (app/services/ai_usage.py).

The same parser serves the mocked dry-run (lines captured from the in-process
`fitx.ai_usage` logger) and staging (lines read from the web container's
stdout by an operator-authorized read-only command). Events carry no prompt,
reply, email or credential (ai_usage contract).
"""
import hashlib
import json
import subprocess
import time

MARKER = "[AI-USAGE] "
PROVIDER_ATTEMPT_OUTCOMES = frozenset({"success", "provider_error", "timeout", "client_disconnect"})
LIGHT_MODELS = frozenset({"claude-haiku-5-5", "claude-haiku-4-5", "gpt-4o-mini"})


def parse_lines(lines):
    events = []
    for line in lines:
        if MARKER not in line:
            continue
        try:
            event = json.loads(line.split(MARKER, 1)[1].strip())
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "ai_usage":
            events.append(event)
    return events


def summarize(events):
    attempts = [e for e in events if e.get("outcome") in PROVIDER_ATTEMPT_OUTCOMES]
    kinds = {"heavy": 0, "light": 0, "probe": 0}
    for e in attempts:
        if e.get("feature") == "health_probe":
            kinds["probe"] += 1
        elif e.get("provider") == "openai" or e.get("model") in LIGHT_MODELS or e.get("fallback"):
            kinds["light"] += 1
        else:
            kinds["heavy"] += 1
    return {
        "attempts": len(attempts),
        "kinds": kinds,
        "retries": sum(1 for e in attempts if (e.get("attempt") or 1) > 1),
        "max_tool_round": max([e.get("tool_round") or 0 for e in attempts] or [0]),
        "fallback": any(e.get("fallback") for e in attempts) or kinds["light"] > 0,
        "guard_rejected": sum(1 for e in events if e.get("outcome") == "guard_rejected"),
        "budget_rejected": sum(1 for e in events if e.get("outcome") == "input_budget_rejected"),
        "outcomes": sorted({e.get("outcome") for e in attempts}),
        "models": sorted({str(e.get("model")) for e in attempts}),
    }


class _Dedup:
    def __init__(self):
        self._seen = set()

    def new(self, lines):
        fresh = []
        for line in lines:
            key = hashlib.sha256(line.encode("utf-8", "replace")).hexdigest()
            if key not in self._seen:
                self._seen.add(key)
                fresh.append(line)
        return fresh


class ListUsageSource:
    """In-process source: a logging handler appends lines to `self.lines`."""

    def __init__(self):
        self.lines = []
        self._dedup = _Dedup()

    def collect(self):
        return parse_lines(self._dedup.new(list(self.lines)))


class CommandUsageSource:
    """Staging source: an authorized read-only command printing recent `[AI-USAGE]` lines.

    `argv` is run as given with `--since <unix_ts>` appended; stdout only. A
    non-zero exit or timeout returns None (unreconciled -> charged worst case).
    Lines already seen are ignored, so overlapping windows never double-count.

    After each successful read the window start moves up to `overlap` seconds
    before that read began. 20 Dec: a window fixed at the run start outgrew
    the operator command's 20,000-byte listing cap (SSM keeps 24,000
    characters) after about 29 lines; a growing window would turn every later
    read into a failure. Each line carries its own `ts` and `request_id`, so
    the overlap is deduplicated exactly.
    """

    def __init__(self, argv, since, timeout=60, overlap=120.0, clock=time.time):
        self.argv = list(argv)
        self.since = float(since)
        self.timeout = timeout
        self.overlap = float(overlap)
        self._clock = clock
        self._dedup = _Dedup()

    def collect(self):
        started = self._clock()
        try:
            done = subprocess.run(self.argv + ["--since", str(int(self.since))],
                                  capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0:
            return None
        events = parse_lines(self._dedup.new(done.stdout.splitlines()))
        self.since = max(self.since, started - self.overlap)
        return events
