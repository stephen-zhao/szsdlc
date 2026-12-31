"""szsdlc context: in-flight work and the counters block."""

from __future__ import annotations

import json

from .conftest import entities


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------
def test_context_reports_in_flight_work_and_the_current_task(run, world):
    code, output, _ = run("context")
    assert code == 0
    assert "in flight:" in output
    assert "WI-0001" in output and "executing" in output and "Add config" in output
    assert "current task (WI-0001): two" in output
    # WI-0002 is `ready` — the front of the workflow, so backlog, not in flight.
    assert "WI-0002" not in output


def test_context_ends_in_a_counters_line_of_scalars(run, world):
    _, output, _ = run("context")
    counters = output.strip().splitlines()[-1]
    assert "inbox 1" in counters
    assert "uncovered reqs 1" in counters
    assert "unscheduled 4" in counters
    assert "entities 7" in counters


def test_context_is_capped_regardless_of_project_size(run, bulk, project):
    bulk()
    for number in range(1, 30):
        entity = entities(project).by_text(f"WI-{number:04d}")
        for status in ("designing",):
            entity.set_status(status)
        entity.save()
    _, output, _ = run("context")
    assert len(output) <= 1800
    assert "more — szsdlc next" in output


def test_context_json_exposes_the_same_counters(run, world):
    _, output, _ = run("context", "--json")
    payload = json.loads(output)
    assert payload["counters"]["inbox"] == 1
    assert payload["current_entity"] == "WI-0001"


def test_an_empty_project_still_reports_its_counters(run, project):
    code, output, _ = run("context")
    assert code == 0
    assert "entities 0" in output
    assert "in flight" not in output


def test_context_counts_work_in_flight_by_phase(team):
    output = team("context")
    assert "in flight (2 queued, 3 active, 2 finished):" in output
    team("new", "spike", "--title", "no phases", "--status", "researching")
    assert "in flight (8, of which 2 queued, 3 active, 2 finished):" in team("context")
