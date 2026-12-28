"""szsdlc schedule and unschedule."""

from __future__ import annotations



# ---------------------------------------------------------------------------
# schedule / unschedule
# ---------------------------------------------------------------------------


def test_schedule_reports_the_new_neighbours(run, ready):
    run("schedule", "EPIC-0001", "--horizon", "now")
    code, output, _ = run("schedule", "WI-0001", "--horizon", "now")
    assert code == 0
    assert output.strip() == "WI-0001: now[1] — after EPIC-0001"


def test_schedule_positions(run, ready):
    run("schedule", "EPIC-0001", "--horizon", "now")
    _, output, _ = run("schedule", "WI-0001", "--horizon", "now", "--top")
    assert output.strip() == "WI-0001: now[0] — before EPIC-0001"


def test_unschedule_confirms(run, ready):
    run("schedule", "WI-0001", "--horizon", "now")
    code, output, _ = run("unschedule", "WI-0001")
    assert code == 0
    assert output.strip() == "WI-0001: off roadmap"


def test_rescheduling_touches_only_the_roadmap_file(run, ready, project):
    import hashlib

    run("schedule", "EPIC-0001", "--horizon", "now")
    run("schedule", "WI-0001", "--horizon", "now")

    def fingerprint():
        return {p.relative_to(project.root).as_posix():
                hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(project.root.rglob("*")) if p.is_file()}

    before = fingerprint()
    run("schedule", "WI-0001", "--horizon", "later")
    after = fingerprint()
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    # The roadmap and the view drawn from it. Nothing else: not the work item
    # that moved, not its epic, not a view that does not show the order.
    assert changed == {"roadmaps/roadmap.yml", "views/roadmap.md"}
