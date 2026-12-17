"""The watchdog's judgement: a run that never reached its code is not a run."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import watchdog as W                                              # noqa: E402

NOW = dt.datetime(2026, 9, 24, 12, 0, tzinfo=dt.timezone.utc)


def run(hours_ago=1, status="completed", conclusion="failure"):
    t = (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": 1, "created_at": t, "status": status, "conclusion": conclusion}


def steps(build="success"):
    return [{"name": "Set up job", "conclusion": "success"},
            {"name": "Check out akv2011/stream-site", "conclusion": "success"},
            {"name": "Build", "conclusion": build}]


def test_recent_run_that_reached_its_step_is_silent_even_when_red():
    """Red means the checker worked. That is not the watchdog's business."""
    assert W.judge("checks.yml", "Build", 50, run(conclusion="failure"), steps("failure"), NOW) == []


def test_run_that_died_before_its_step_fires():
    """The 10-of-10 dead-at-checkout runs look exactly like this."""
    out = W.judge("checks.yml", "Build", 50, run(), steps("skipped"), NOW)
    assert out and "never reached its 'Build' step" in out[0]


def test_stale_workflow_fires_and_names_the_60_day_rule():
    out = W.judge("live-check.yml", "Build", 8, run(hours_ago=30), steps(), NOW)
    assert any("60 days" in p for p in out)


def test_never_run_fires():
    assert W.judge("checks.yml", "Build", 50, None, None, NOW)


def test_renamed_step_fires_rather_than_passing():
    out = W.judge("checks.yml", "Build the site", 50, run(), steps(), NOW)
    assert out and "no step named" in out[0]


def test_in_progress_run_is_not_judged_on_its_partial_steps():
    assert W.judge("checks.yml", "Build", 50, run(status="in_progress"), None, NOW) == []


def test_workflow_state_is_read_before_the_keepalive(monkeypatch, tmp_path):
    """disabled_inactivity is the only place GitHub records the 60-day rule firing."""
    import json
    calls = []

    def fake_api(method, path):
        calls.append((method, path))
        if path.endswith("/runs?per_page=1&exclude_pull_requests=true"):
            return 200, {"workflow_runs": []}
        if method == "GET" and path.startswith("/actions/workflows/"):
            return 200, {"state": "disabled_inactivity"}
        return 204, None

    monkeypatch.setattr(W, "api", fake_api)
    monkeypatch.setattr(sys, "argv", ["watchdog.py", "--summary", str(tmp_path / "s.json")])
    assert W.main() == 1
    probs = json.loads((tmp_path / "s.json").read_text())["problems"]
    assert any("disabled_inactivity" in p and "keepalive did not stop" in p for p in probs)
    gets = [i for i, c in enumerate(calls) if c == ("GET", "/actions/workflows/live-check.yml")]
    puts = [i for i, c in enumerate(calls) if c == ("PUT", "/actions/workflows/live-check.yml/enable")]
    assert gets and puts and gets[0] < puts[0], "state must be read BEFORE re-enabling hides it"


def test_every_watched_step_exists_in_its_workflow():
    """A misspelt step reads as 'never reached' on every run, forever."""
    import re
    from pathlib import Path
    wf_dir = Path(__file__).resolve().parent.parent / ".github" / "workflows"
    for wf, (step, _limit) in W.WATCHED.items():
        names = re.findall(r"^\s*- name:\s*(.+?)\s*$", (wf_dir / wf).read_text(), re.M)
        assert step in names, f"{wf} has no step named {step!r}"


def test_every_watched_workflow_is_kept_alive():
    """A watched schedule GitHub disables after 60 days is the failure watched for."""
    assert set(W.WATCHED) <= set(W.KEEPALIVE)


def _runs_and_steps(*spec):
    """spec: (conclusion, watched-step conclusion) newest first; returns runs and a steps lookup."""
    rs, by = [], {}
    for i, (concl, step) in enumerate(spec):
        r = {**run(hours_ago=i + 1, conclusion=concl), "id": i}
        rs.append(r)
        by[i] = steps(step)
    return rs, lambda r: by[r["id"]]


def test_a_green_run_that_chose_to_skip_is_passed_over():
    """sync.yml force=true ships a code fix and skips the crawl on purpose (12-18): judge the run before it."""
    rs, st = _runs_and_steps(("success", "skipped"), ("success", "success"))
    r, s = W.pick(rs, st, "Build")
    assert r["id"] == 1 and W.judge("sync.yml", "Build", 50, r, s, NOW) == []


def test_a_red_run_that_died_before_its_step_is_still_judged():
    rs, st = _runs_and_steps(("failure", "skipped"), ("success", "success"))
    r, s = W.pick(rs, st, "Build")
    assert r["id"] == 0 and W.judge("sync.yml", "Build", 50, r, s, NOW)


def test_a_run_still_going_is_taken_as_it_is():
    rs, st = _runs_and_steps(("success", "success"))
    rs[0]["status"] = "in_progress"
    r, s = W.pick(rs, st, "Build")
    assert r["id"] == 0 and s is None
