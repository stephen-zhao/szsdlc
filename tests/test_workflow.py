"""Steps with phases: how they expand, move, gate, schedule and read (WI-0134)."""

from __future__ import annotations

import pytest

from szsdlc import config as C
from szsdlc.cli import main
from szsdlc.errors import ConfigError
from szsdlc.graph import Graph
from szsdlc.model import load_all
from szsdlc.roadmap import has_reached
from szsdlc.validate import uncovered_definitions

#: The pipeline ADR-0006 describes, with the way back from `execute` to `design`
#: that the shipped workflow has too.
STEPS = {
    "idea": {"to": ["groom", "dropped"]},
    "groom": {"phases": ["active", "finished"], "to": ["design", "plan", "execute", "dropped"],
              "labels": {"active": "grooming", "finished": "groomed"}},
    "design": {"phases": ["queued", "active", "finished"], "to": ["plan", "execute", "dropped"],
               "requires_artifact": ["design.md"], "labels": {"active": "designing", "finished": "designed"}},
    "plan": {"phases": ["queued", "active", "finished"], "to": ["execute", "dropped"],
             "requires_artifact": ["plan.md"]},
    "execute": {"phases": ["queued", "active", "finished"], "to": ["review", "design", "dropped"]},
    "review": {"phases": ["queued", "active"], "to": ["revise", "merge", "dropped"],
               "requires_artifact": ["review.md"]},
    "revise": {"phases": ["queued", "active"], "to": ["review", "dropped"]},
    "merge": {"phases": ["queued"], "to": ["done", "dropped"]},
    "done": {"terminal": True, "requires_tasks_complete": True},
    "dropped": {"terminal": True, "abandoned": True},
}


def pipeline(**changes) -> dict:
    return {"entity_types": {"work_item": {
            "artifacts": ["design.md", "plan.md", "review.md", "journal.md"], "workflow": {
                "initial": "idea", "states": {"_replace": True, **STEPS, **changes}}}},
            "roadmaps": {"roadmap": {"requires_scheduling": {"work_item": "groom"}}}}


@pytest.fixture
def project(make_project):
    return make_project(pipeline())


@pytest.fixture
def run(project, capsys):
    def invoke(*argv: str):
        code = main(["-C", str(project.root), *argv])
        captured = capsys.readouterr()
        return code, captured.out.strip(), captured.err

    assert invoke("new", "work_item", "--title", "Widget")[0] == 0
    return invoke


@pytest.fixture
def item(run, project):
    """Move the item, and write what a gate wants."""
    def status() -> str:
        return next(iter(load_all(project).of_type("work_item"))).status

    def write(name: str, text: str = "x\n") -> None:
        (next(project.dir_for("work_item").glob("WI-0001-*")) / name).write_text(text, encoding="utf-8")

    def to(*statuses: str) -> None:
        for target in statuses:
            step, _, phase = target.partition(".")
            if phase in ("queued", "active"):  # which somebody has to hold
                code, _, err = run("assignee", "set", "WI-0001", "--who", "ada", "--step", step,
                                   *(["--queue"] if phase == "queued" else []))
                assert code == 0, err
                continue
            code, _, err = run("set", "WI-0001", f"status={target}")
            assert code == 0, err
        assert status() == statuses[-1]

    to.write, to.status = write, status
    return to


def refused(run, target: str, *extra: str) -> str:
    code, _, err = run("set", "WI-0001", f"status={target}", *extra)
    assert code != 0, f"{target} was allowed"
    return err


def fix_of(err: str) -> list[str]:
    line = next(line for line in err.splitlines() if line.startswith("Fix: szsdlc "))
    return line.removeprefix("Fix: szsdlc ").split()


# ---------------------------------------------------------------------------
# What tools read
# ---------------------------------------------------------------------------


def test_the_schema_reports_steps_phases_order_and_labels(project):
    workflow = project.type_for("work_item").workflow
    assert list(workflow.steps) == list(STEPS)
    assert workflow.steps["design"].phases == ("queued", "active", "finished")
    assert workflow.steps["idea"].phases == ()
    state = workflow.states["design.active"]
    assert (state.step, state.phase, state.label) == ("design", "active", "designing")
    assert [s for s in workflow.states if s.startswith("review")] == ["review.queued", "review.active"]


@pytest.mark.parametrize("status,label", [
    ("design.queued", "To design"), ("design.finished", "designed"),
    ("plan.active", "plan · active"), ("done", "done")])
def test_a_label_is_generated_given_or_plain(project, status, label):
    assert project.type_for("work_item").workflow.states[status].label == label


def test_phases_are_ordered_however_they_are_written(make_project):
    config = make_project(pipeline(plan={**STEPS["plan"], "phases": ["finished", "active"]}))
    assert config.type_for("work_item").workflow.steps["plan"].phases == ("active", "finished")


def test_a_new_item_starts_in_the_first_phase_of_the_initial_step(make_project):
    spec = pipeline()
    spec["entity_types"]["work_item"]["workflow"]["initial"] = "groom"
    del spec["entity_types"]["work_item"]["workflow"]["states"]["idea"]
    assert make_project(spec).type_for("work_item").workflow.initial == "groom.active"


@pytest.mark.parametrize("changes,says", [
    ({"done": {"terminal": True, "phases": ["active"]}}, "done.phases"),
    ({"plan": {**STEPS["plan"], "phases": ["finished"]}}, "queued or active"),
    ({"merge": {**STEPS["merge"], "labels": {"active": "merging"}}}, "merge.labels.active"),
    ({"plan": {**STEPS["plan"], "phases": ["waiting"]}}, "plan.phases"),
    ({"plan": {**STEPS["plan"], "to": ["execute.active"]}}, "plan.to"),
])
def test_a_step_that_means_nothing_is_refused(make_project, changes, says):
    with pytest.raises(ConfigError) as excinfo:
        make_project(pipeline(**changes))
    assert says in f"{excinfo.value.problem} {excinfo.value.fix}"


# ---------------------------------------------------------------------------
# Walking it
# ---------------------------------------------------------------------------


def test_the_pipeline_can_be_walked_with_a_round_of_revise(run, item, project):
    item("groom.active", "groom.finished")
    assert run("schedule", "WI-0001", "--horizon", "now")[0] == 0
    item("design.queued", "design.active")
    item.write("design.md")
    item("design.finished", "plan.active")
    item.write("plan.md", "- [x] one\n")
    item("plan.finished", "execute.queued", "execute.active", "execute.finished", "review.queued", "review.active")
    item.write("review.md")
    item("revise.queued", "revise.active", "review.active", "merge.queued")
    assert run("validate")[0] == 0
    item("done")
    assert run("validate")[0] == 0


@pytest.fixture
def designing(run, item):
    item("groom.active", "groom.finished")
    run("schedule", "WI-0001", "--horizon", "now")
    item("design.active")
    return item


@pytest.mark.parametrize("target,why", [
    ("design.queued", "not a legal transition"),  # back within the step
    ("plan.active", "not a legal transition"),    # out of it unfinished
    ("design.finished", "design.md is missing"),
    ("plan", "is a step of work_item, not a status"),
    ("design.reviewed", "is not a status of work_item"),
])
def test_an_illegal_move_is_refused_with_a_fix(run, designing, target, why):
    err = refused(run, target)
    assert why in err and "Fix: " in err
    assert designing.status() == "design.active"


def test_an_unknown_status_is_answered_with_every_legal_move(run, designing):
    assert "See: from design.active: design.finished, dropped; statuses: idea, " in refused(run, "?")


def test_a_step_name_is_answered_with_the_status_to_use(run, designing):
    designing.write("design.md")
    designing("design.finished")
    assert fix_of(refused(run, "plan")) == "assignee set WI-0001 --who <name> --step plan".split()


def test_a_step_with_no_finished_phase_is_gated_on_the_way_out(run, designing):
    designing.write("design.md")
    designing("design.finished", "execute.active", "execute.finished", "review.active")
    assert "review.md is missing" in refused(run, "merge.queued")
    # Forcing it back is not finishing the review, so it need not be written up.
    assert run("set", "WI-0001", "status=execute.active", "--force", "--reason", "wrong branch")[0] == 0


def test_a_step_listed_in_its_own_to_can_be_reopened(make_project):
    config = make_project(pipeline(plan={**STEPS["plan"], "to": ["execute", "plan"]}))
    workflow = config.type_for("work_item").workflow
    assert workflow.can_move("plan.finished", "plan.active")
    assert not workflow.can_move("plan.active", "plan.queued")


def test_no_status_leads_to_itself(make_project):
    """`review.active` is both the last phase of its step and a way into it."""
    config = make_project(pipeline(review={**STEPS["review"], "to": ["review", "revise", "merge", "dropped"]}))
    states = config.type_for("work_item").workflow.states
    assert states["review.active"].to[0] == "review.queued"
    assert not [name for name, state in states.items() if name in state.to]


def test_work_can_be_dropped_from_any_phase(run, designing):
    assert run("drop", "WI-0001", "--reason", "not wanted")[0] == 0
    assert designing.status() == "dropped"


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------


def test_an_item_cannot_leave_the_step_unscheduled(run, item):
    item("groom.active")
    assert "has not reached groom.finished" in run("schedule", "WI-0001", "--horizon", "now")[2]
    err = refused(run, "design.active", "--force", "--reason", "now")
    assert run(*fix_of(err))[0] == 0  # finishes the step first: only then can it be scheduled
    assert item.status() == "groom.finished"
    assert run("validate")[0] == 0  # waiting there unscheduled is fine
    err = refused(run, "design.active")
    assert "must be scheduled before it leaves groom" in err
    assert "must be scheduled" in refused(run, "design.queued", "--force", "--reason", "now")
    assert run(*fix_of(err))[0] == 0
    item("design.active")


def test_a_branch_round_the_step_does_not_need_it(make_project, run, item, project):
    make_project(pipeline(idea={"to": ["groom", "quick", "dropped"]}, quick={"to": ["done", "dropped"]}))
    item("quick")
    assert run("validate")[0] == 0
    assert run("schedule", "WI-0001", "--horizon", "now")[0] == 0  # but may be


def test_validate_reports_an_item_taken_off_after_it_left(run, designing):
    run("unschedule", "WI-0001")
    code, output, _ = run("validate")
    assert code != 0 and "must be scheduled before it leaves groom" in output


@pytest.mark.parametrize("status,threshold,expected", [
    ("idea", "groom", False),
    ("groom.active", "groom", False),
    ("groom.finished", "groom", False),
    ("design.queued", "groom", True),
    ("revise.active", "groom", True),
    # `execute` can go back to `design`, and `revise` to `review`.
    ("plan.active", "design", False),  # groom goes straight to plan too
    ("review.active", "execute", True),
    ("revise.queued", "review", True),
    ("review.queued", "review", False),
    ("execute.active", "review", False),
    ("nonsense", "groom", None),
])
def test_a_way_back_does_not_undo_having_left_a_step(project, status, threshold, expected):
    assert has_reached(project.type_for("work_item").workflow, status, threshold) is expected


def test_a_definition_is_not_settled_while_its_last_step_is_under_way(make_project, write_entity):
    states = {"draft": {"to": ["agree"]}, "agree": {"phases": ["queued", "active"], "to": ["retired"]},
              "retired": {"terminal": True}}
    config = make_project({"entity_types": {"requirement": {"workflow": {
        "initial": "draft", "states": {"_replace": True, **states}}}}})
    write_entity("requirement", 1, "title: R\nstatus: agree.active\nopened: 2026-08-16\n")
    assert not uncovered_definitions(load_all(config), Graph(config, load_all(config)))


def test_a_flat_workflow_with_a_way_back_to_its_threshold(make_project):
    states = {"open": {"to": ["ready"]}, "ready": {"to": ["doing"]},
              "doing": {"to": ["ready", "over"]}, "over": {"terminal": True}}
    workflow = make_project({"entity_types": {"spike": {"workflow": {
        "initial": "open", "states": {"_replace": True, **states}}}},
        "roadmaps": {"roadmap": {"requires_scheduling": {"spike": "ready"}}}}).type_for("spike").workflow
    assert [has_reached(workflow, s, "ready") for s in ("open", "ready", "doing")] == [False, True, True]


def test_the_shipped_workflows_are_flat():
    for entity_type in C.default_config(".").entity_types.values():
        workflow = entity_type.workflow
        assert list(workflow.steps) == list(workflow.states)
        assert all(s.label == name and s.phase is None and s.to == workflow.steps[name].to
                   for name, s in workflow.states.items())
