# Reference

The model, the command surface, configuration, hooks, and how to work on the
code. For *why* any of this is shaped the way it is, and for what it costs, see
the szsdlc-szsdlc project (`szsdlc` tracks its own SDLC; run `szsdlc backend`) — the
research, the measurements, the decisions and the delivered plan all live there
as entities rather than as prose in this repo.

```bash
szsdlc capture "users keep losing unsaved drafts"     # → IDEA-0007
szsdlc refine IDEA-0007 --into work_item --title "Autosave drafts"
szsdlc schedule WI-0042 --horizon now --after WI-0031
szsdlc next                                           # what to do, in order
szsdlc context                                        # the whole project, ~33 tokens
```

## Model

| Concept | What it is |
|---|---|
| **Entity** | Anything trackable, with an opaque id (`WI-0042`). Frontmatter is the only hand-authored state |
| **Relations** | Typed, cross-entity, authored on one side only — inverses are generated |
| **Roadmap** | One record of horizon buckets; the single home for priority and placement |
| **Views** | Generated markdown: inbox, board, roadmap, rollups, registers, traceability |
| **Records** | A project-defined dataset rendered through a template |
| **Standards** | Conventions with `applies_to` globs, injected only when a matching file is edited |

Entity types are configuration, not code. Idea, epic, requirement, spike, work
item and decision ship as replaceable defaults, each declaring capability flags
(`intake`, `actionable`, `tracks_progress`, `can_parent`, `schedulable`,
`persistent`) so behaviour follows declared capability rather than a hardcoded
type name.

Each type also declares a `layout`, which names **what one entry occupies** —
so that storage cost matches fidelity, and nothing above this line has to know
which it got:

| `layout` | One entry is | For |
|---|---|---|
| `section` | a section of one shared file, named by a `## <ID> — title` heading | High-volume intake. Ten one-line thoughts should not cost ten files |
| `file` | `<dir>/<ID>-<slug>.md` | A thought that has outgrown a section but carries nothing beside it |
| `directory` | `<dir>/<ID>-<slug>/entity.md`, plus artifacts | Anything with a design, a plan or a journal |
| `dynamic` | any of the three, per entry, and it may be laid out again later | Types whose fidelity is not known at capture time. `idea` ships on this |

An artifact is named by its path inside the entity's directory, usually a plain
file name such as `journal.md`. A name that leads out of it (`../notes.md`, an
absolute path) is refused in the config. A link that leads out is neither read
nor written, and `validate` reports it.

The same goes for everything szsdlc writes: a folder or file of the project may
be a link to somewhere else inside it, but a command that would write through a
link out of the project, or into its `.git`, is refused, and `validate` names
the link. A linked view is left alone and the others are still drawn.

A section is *a whole entity document* — the same frontmatter and body the
other two layouts store — with a heading above it carrying the name its
filename would have carried. A heading delimits an entry only if it parses as
an id of that type, so a `## Notes` written inside a body does not split it.
`section_file` names the shared file, and defaults to `index.md` inside the
type's own directory.

`dynamic` follows from that. `szsdlc layout <ref> <layout>` lays an entry out
again — same id, same bytes, same links, because a section is already a whole
document and no relation has ever named a path. It is `convert` for the other
axis: `convert` changes what an entry *is*, `layout` changes what it
*occupies*. A thought arrives as a section (`initial_layout`, default
`section`), earns its own file if it grows, and earns a directory the moment
something has to live beside it; asking to `log` against one gives it that
directory rather than refusing. The new layout is written before the old one is
removed, so an interruption leaves the id claimed twice — which `validate`
reports, with both paths — rather than not at all. `convert` works the same
way: the old entity goes only once its tombstone is saved. Everything in its
directory goes along, subfolders and links between its own files included;
links that lead out of it do not. A type or layout with no directory has
nowhere for them, so the command is refused and names them. A convert that fails
before that changes nothing, and one interrupted after it leaves both entities,
which `validate` reports with what to delete.

Three properties fall out of that, and they are the ones worth knowing:

- **Derived facts are never stored.** Whether a requirement is covered, whether
  it is delivered, how far an epic has got — all computed from the graph when
  read. Finishing work against a requirement changes not one byte of the
  requirement's file.
- **Priority is placement.** There is no `priority` field. An item is not
  urgent in isolation; it is ahead of the others, and that is a fact about the
  roadmap.
- **Invalidity is representable.** An unparseable entity, a dangling reference,
  a status outside the workflow — all load and get *reported* rather than
  raising, so a broken project still renders and can be repaired.

[`examples/research-lab`](../examples/research-lab) is the proof that none of
this is software-specific: a wet lab with five entity types, six relations and
three horizons, none of them shared with the defaults, rendered by the same
shipped templates.

## Commands

```
init                    scaffold a project: config, directories, an empty roadmap, .gitattributes
capture [text]          capture an idea from an argument, stdin or $EDITOR
refine <ref> --into T   spawn a typed entity from an idea
inbox                   unrefined ideas, oldest first
drop <ref> --reason ..  close an idea that went nowhere, with a reason
new <TYPE> --title ..   create a typed entity directly; --status to import
set <ref> field=value   set scalar fields; enforces the workflow; --force for exceptions
tag|untag <ref> <tag>   add or remove tags, normalized on write
link|unlink a <r> b     author or remove one edge; inverses are generated
convert <ref> <TYPE>    reclassify, leaving a resolving tombstone
layout <ref> <LAYOUT>   lay an entry out as a section, file or directory
log <ref> [msg]         append a dated line to the journal artifact
body set <ref> [text]   replace the text below the frontmatter
schedule <ref> -H h     place on a roadmap; --after/--before/--top
unschedule <ref>        take off the roadmap
next                    actionable work, in roadmap order, unblocked
show <ref> [--context]  one entity, or a budgeted context bundle
context                 in-flight work and the counters block
list [filters]          by type, status, tag, parent, coverage, placement
trace <ref> [--depth]   relations both ways, back to the idea
standards match <path>  conventions governing these paths
render                  regenerate every view and record; silent, never validates
validate                every consistency rule; silent when clean
sync                    render, then sync the project sdlc store
refresh [--force]       take the sdlc backend's latest; sends nothing
migrate [--apply]       bring the project to this szsdlc's format; previews
backend                 the sdlc backend in effect, and why
```

### Importing existing history

`new <TYPE> --title "..." --status <S>` creates an entity already at `S`, so
finished work can be imported without walking every transition and without
writing `status:` by hand. `S` must be a status of the type's workflow, and
intake types are refused: an idea's status is written by `capture`, `refine`
and `drop`.

Entry gates are not checked at creation, because a new entity has no artifacts
yet. The success line names whatever the status still owes, and `validate`
reports it as a gate disagreement until the artifacts are written:

```
$ szsdlc new work_item --title "Old work" --status done
WI-0031  work-items/WI-0031-old-work/entity.md  done; owes: plan.md is missing
```

### Exceptions to the workflow

`set <ref> status=<s> --force --reason "<why>"` makes a status change the
workflow does not list: moving back, skipping ahead, recovering from a status
the workflow does not declare, and reopening a terminal item. It names no type
and no state, so it works on any workflow.

- `--reason` is required, from the flag or from stdin, and is echoed in the
  output. `--force` without a `status=` assignment is refused.
- It lifts only the path. The target must be a declared status other than the
  current one, and **its gates still apply**: forcing to `done` needs every
  task ticked.
- Forcing a move the workflow already allows is an ordinary move, and is not
  recorded as forced.
- A forced move appends `- <date> forced <from> → <to>: <reason>` to the
  journal where the type has one, and writes the same move to `forced_reason`
  where the type declares that field (every default type does). The field
  holds only the latest forced move; the journal is the history.
- Reopening a terminal item reports what reaching it had done: the item is off
  every roadmap (`szsdlc schedule` puts it back), its dependents are blocked
  again, and its parent may be closed. `dropped_reason` is kept.

`--force` is for exceptions and for a person's decision. A move a project makes
routinely belongs in its workflow, as a `to:` entry, not in a habit of forcing.

### The text of an item: `body set`

```bash
szsdlc body set WI-0042 "What it is, and why."
szsdlc body set WI-0042 < notes.md
szsdlc body set WI-0042                # opens $EDITOR on the body there is
```

Replaces the whole body, the Markdown below the frontmatter, and leaves the
frontmatter byte for byte. Editing the file by hand is still fine; this is for
a caller that should not touch files, such as a viewer.

- An empty text is refused, so a failed pipe cannot erase a body.
- `$EDITOR` starts from the current body. If the item changes while it is
  open, the write is refused. Whenever a write from the editor is refused, or
  the editor itself fails, the text typed is kept in a file the refusal names.
- Entries that share one file (the `section` layout, as ideas do) are split at
  headings that name an id, so a body holding `## IDEA-0002` is refused there.
  Any other heading, or level, is fine.

### Who holds an item: `assignee`

```bash
szsdlc assignee set WI-0042 [--who W] [--session S] [--worktree P] [--branch B]
                            [--step S] [--queue]     # in a workflow with phases
szsdlc assignee show WI-0042 [--json]
szsdlc assignee clear WI-0042 [--who W] [--force --reason "why"]
szsdlc next --unassigned          # free to take: nobody holds it, or its holder went stale
szsdlc next --assignee W          # what W holds; list takes both filters too
szsdlc next --who W               # what W should do: first what W holds, then what is free
```

`next --who` shows what W holds even when something it depends on is not finished:
it was started already. Dependencies hold back only what is free to take. So does a
roadmap that wants an item scheduled before it goes on: `--who` and `--unassigned`
leave the item out until it is, because `assignee set` would refuse it.

A row marked `(startable)` (`startable` in `--json`) can be taken as it is: it is
free, nothing it depends on is unfinished, and it has reached the status its type
must be scheduled at (`requires_scheduling`) and is on that roadmap. Where that is a
step with phases, the step's last phase will do. A free row without the mark is still
a person's to groom or to schedule. With `--review`, it is a review that is open to
another reviewer. `show --json` has each type's `requires_scheduling`, per roadmap.

The word is Jira's; the rule is stricter. An assignee is a **lock**, not a
label: `set` is refused while someone else holds the item and is still heard
from, so two agents working one roadmap never both start the same thing.

- **Who and where.** `--who` defaults to `$SZSDLC_AGENT`, then, for a person
  at a terminal, git's `user.name`. An agent must name itself: every agent on
  a machine shares that `user.name`, so inside a Claude Code turn `set` and
  `clear` are refused without a name. `--session` defaults to
  `$SZSDLC_SESSION`; `--worktree` and `--branch` to the working directory's.
- **Heartbeat and staleness.** The holder's own `set` again is a heartbeat,
  and silent. An assignment with no heartbeat for
  `assignee_stale_after_hours` (default 24; 0 is never) is stale: `next`
  marks it, `--unassigned` includes it, and the next `set` takes it over and
  journals from whom. A person takes one over at any time with
  `clear --force --reason`, journaled as a forced move is.
- **Ends with the work.** Reaching a terminal status clears it. `set` cannot
  write the fields: they are behind the lock.
- **Sent at once.** An assignment is only worth anything once others see it,
  so `assignee set` and `clear` reach the backend straight away, even inside a
  turn — the one exception to a turn being recorded once. On `git`, `set`
  syncs first (taking in others', sending what is unsent here), decides on
  that, writes and syncs again. If another assignment landed in between, the
  rebase cannot cross it: the store is refreshed, which can only replace this
  assignment, and the take is refused naming the winner. On `workdir` and
  `dir` nothing is sent, so the lock holds only between sessions sharing the
  directory.
- **Opt-in by declaration.** A type is assignable when it declares the
  `assignee` field; `assigned`, `assignee_seen`, `assignee_session`,
  `assignee_worktree` and `assignee_branch` are written where declared. The
  default `work_item` and `spike` declare them all.

#### In a workflow whose steps have phases

In a [step with phases](#steps-with-phases), who holds an item and its status are
one fact, so `assignee set` changes both, in one write. Whoever loses a race for
the item loses the move too.

```bash
szsdlc assignee set WI-0042 --who mako --step design          # design.active
szsdlc assignee set WI-0042 --who mako --step design --queue  # design.queued: mako's, to start later
szsdlc assignee set WI-0042 --who mako                        # starts it, or a heartbeat
szsdlc set WI-0042 status=design.finished                     # mako is released
```

- **`--step`** may be left out when the item is in a step already, or when only
  one that an assignee can have may follow.
- **Going straight on.** `--step build` by the holder of `design.active` finishes
  `design`, gates included, and starts `build`. The holder keeps it.
- **`queued` and `active` need a holder.** `set` refuses to enter them without one.
  A forced move goes through and says so. After one, or after a `clear`,
  `validate` warns until someone takes the item. It also warns of an item that is
  held where nobody should have it.
- **Released** on reaching `finished`, or a step that is not an assignee's.
- **`set` and `drop` are as safe as taking it.** A move into, out of or within a step
  with phases, or one that ends the item, first takes in what others sent, then
  decides, and is sent at once. If somebody else changed the item in between,
  nothing is changed and it says so. So these need the sdlc backend within reach;
  moves between open plain statuses do not.
- **Stale** only while `active`. An item that is queued, or waiting for a review
  or a merge, is nobody's to take over; a person can still clear it.
- **`finished_by`** is who last finished a step, kept after they are released.
  During review that is the author.
- **`executed_by`** is everyone who has had the item `active` in execution, whether
  or not they finished it. None of them may [review](#who-reviews-it-review) it.
  Anyone else may, also whoever groomed, designed or planned it, or made the
  changes a reviewer asked for. **Execution** is the last step with an `assignee`
  before a review; other holders' steps in between do not count. So in
  `build → test → review` only the testers are kept out.

A step says whose it is with `holder`:

| `holder` | Who has the item there |
|---|---|
| `assignee` (default) | whoever takes it, or is given it |
| `author` | whoever finished the step before; they get it back on entering |
| `reviewers` | whoever claims it with [`review`](#who-reviews-it-review); `assignee set` is refused |
| `owner` | not an assignee; `assignee set` is refused |

### Who reviews it: `review`

```bash
szsdlc review claim   WI-0042 --who mako [--step S]     # starts it; again is a heartbeat
szsdlc review verdict WI-0042 approve --who mako --at acme/app#7@1a2b3c4
szsdlc review update  WI-0042 --at acme/app#7@5d6e7f8   # new commits; also --without PR
szsdlc review leave   WI-0042 --who mako
szsdlc review show    WI-0042 [--json]
szsdlc next --who mako --review                         # what mako should review, in order
```

For a workflow with a step whose `holder` is `reviewers`:

```yaml
review:
  phases: [queued, active]
  to: [revise, merge, dropped]
  holder: reviewers
  approvals: 1        # how many it needs; the default
  max_reviewers: 2    # how many may review it at once; the default
```

The verdicts are `approve`, `approve-with-comments` and `request-changes`. They
are kept here because agents that share one forge account cannot approve each
other's pull requests there.

- **Claiming** an item that is open for review moves it to `active`. Everyone in
  `executed_by` is refused, also after somebody else has made the changes a
  reviewer asked for, and so is a claim when every place is taken. Claiming again after a verdict takes the verdict back. `leave` does not:
  it is refused for whoever asked for changes, until the review ends.
- **It moves once everyone who claimed it has finished.** Any `request-changes`
  sends it to the step in `to` with `holder: author`, whether or not it has what
  the review step itself requires to end. Nothing else does: `assignee set --step`
  for that step is refused during the review, and names the verdict, or the claim that
  comes first when nobody is reviewing. Otherwise it goes to the
  first other entry of `to` that is not `abandoned`, or, with too few approvals,
  stays open to another reviewer. `set` cannot go round this, but the owner can
  force an item to its end.
- **Coming back** from the author's step, it is `queued` for the same reviewers.
- **Going quiet.** A reviewer who has not finished and gives no sign for
  `assignee_stale_after_hours` drops out, whether or not they had started. That
  happens at the next `review` command on the item; `validate` warns when one is
  due, or when nobody is reviewing it.
- **Commits.** szsdlc does not watch the forge, so tell it: `--at` names a pull
  request, always written the same way, and its commit. The first verdict or `review
  update` says which pull requests there are. From then on a verdict names all of
  them, and is refused for another one or for any commit but the known one.
  After `review update` with a new commit, whoever had finished looks again, and an
  approved item comes back to review. **Whoever pushes runs it:** until then an
  earlier approval stands.
- **What to review next.** `next --who W --review` lists the reviews W has to finish,
  then the items W could claim: nothing W executed, and with a place left. Unfinished
  dependencies do not hide them.
- **Sent at once** and safe against races, as an assignment is. Whoever loses
  decides again on the latest, so they still get a place if there is one.
- **Execution comes first, and has phases.** The config is refused when no step with
  an `assignee` leads to the review, and when one that does has no `active` phase:
  nobody would be known to have done the work. That goes for a plain status too. Give
  one where no work is done, such as `hold` or `approved`, `phases: [queued]` and
  `holder: owner`; for one that only says the work is done, the `finished` phase of
  the step itself will do.
- **Opt-in by declaration.** The type declares `reviews`, `review_commits`,
  `finished_by` and `executed_by`, as the default `work_item` and `spike` do.

### How a role signs what it writes

A role skill (`/szsdlc:role-…`) posts on a forge through a person's account.
So that a reader can tell which agent wrote something, it ends every PR
description, review reply and comment with its own name, alone on the last
line:

```
— engineer-3f9a1c, Agent
```

The name is the role's `as=<name>`, the one it holds items under
(`assignee --who`). Commit messages and journal lines are not signed: git and
the assignment already say who. Every role skill states this rule, and
`tests/test_skills.py` checks that it does.

**Your harness's own line is separate.** Claude Code adds "Generated with
Claude Code" to PR descriptions itself, which names the tool and not the agent.
A skill cannot remove it. A repository can, in its `.claude/settings.json`:

```json
{ "attribution": { "pr": "" } }
```

`attribution.commit` does the same for the commit trailer, and
`attribution.sessionUrl: false` drops the session link. These settings cover
commits and PRs only: a hosted session may still end its GitHub comments with a
footer of its own, and the signature then stands above it.

`sync` is not new and is not deprecated. Up to 0.2.4 it rendered *and*, on a
backend with a remote, reached that remote — a pull before and a push after —
and that is exactly what it still does. The banner in every generated file says
"rerun `szsdlc sync`" and goes on being right.

What is new is **`render`**: the local half on its own, for the case where you
want the views redrawn and nothing sent. Splitting it out is additive, so no
existing command changed what it does.

Every command is designed to be called by an agent. Mutations report the
resulting state in one line, so no confirming read is needed. Refusals are at
most three lines and end in something runnable. Listings are bounded and say so
when they truncate. `--json` is opt-in, because JSON is the more verbose
encoding and must never be what a caller falls into by accident.

Exit codes distinguish the cases a caller would branch on: `2` bad input, `3`
refused, `4` validation failed, `5` configuration error. `141` means that the
reader of its output stopped early, as in `szsdlc list | head -1`: the command
still did all its work. A failure keeps its own code.

### The work item stages

The shipped `work_item` workflow:

```
idea → groomed → ready → designing → designed → planning → planned → executing → review → done
                       ↘ planning   (when the work needs no design)
dropped from any state that is not terminal
```

`szsdlc drop <ref> --reason ..` needs a reason and keeps it wherever the type
has room: in `dropped_reason` when declared (the latest drop), and as
`- <date> dropped (<from> → <to>): <reason>` in its journal when it has one (the
history). The result line echoes it either way, and `show --json` reports it
as `dropped_reason` from whichever is kept.

| Stage | Means | Entry gate |
|---|---|---|
| `designing` | writing `design.md` | |
| `designed` | the design is written | `design.md` |
| `planning` | writing `plan.md` | |
| `planned` | the plan is written | `plan.md` |
| `done` | finished | every task in `plan.md` ticked |

- **Design is optional.** `ready → planning` skips it, for work too small to
  need one.
- **The plan is not optional.** Its boxes are the item's progress, and `done`
  checks them.
- **Moving back without `--force`:** `executing → designing` when building
  shows the design was wrong, `executing → planning` when the design holds but
  the plan does not, and `review → executing`.

**Upgrading from an earlier release.** `planned` used to mean "designed": it
gated `design.md`, and `executing` gated `plan.md`. An item left in `planned`
without a `plan.md` is now reported by `validate` (`is planned but plan.md is
missing or empty`). If its plan is being written, write `plan.md`. Otherwise
move it to the stage it is really in:

```bash
szsdlc set WI-0042 status=designed --force --reason "stages renamed"
```

Items in `designing` keep their meaning. A project that declares its own
`work_item` workflow is unaffected.

### Steps with phases

An entry of a workflow's `states` can say who has the work, not only what kind
of work it is, by declaring `phases`. It is then a *step*, and its statuses are
`<step>.<phase>`, each one value in the frontmatter:

```yaml
states:
  groom:
    phases: [active, finished]
    to: [design, dropped]
  design:
    phases: [queued, active, finished]
    to: [build, dropped]
    requires_artifact: [design.md]
    labels: {active: designing, finished: designed}
  build:
    phases: [queued, active]
    to: [done, dropped]
```

| Phase | Means | Shown as |
|---|---|---|
| `queued` | someone has it and has not started | `To design`, always |
| `active` | someone is working on it | `labels.active`, or `design · active` |
| `finished` | nobody has it, and the next step is open | `labels.finished`, or `design · finished` |

Labels are for display. Commands, filters and files use the status.

- **Inside a step** the order is fixed: queued, active, finished, without those
  the step does not have.
- **Out of a step** only from its last phase, into `queued` or `active` of a step
  in `to`, or to a plain status. An `abandoned` status in `to` can be reached
  from any phase.
- **A step's gates** are checked on entering `finished`. A step without that
  phase is checked on leaving it by a move in `to`, though not to an `abandoned`
  status.
- **Finding work.** `list --step design` is every phase of a step, `list --phase
  queued` a phase of every step, and both work with every other filter. A plain
  status counts as a step without phases. The board has a group per step.
- **To allow going back inside a step,** list the step in its own `to`.
- **`requires_scheduling`** can name a step: `work_item: groom` means an item can
  be scheduled from the step's last phase, and `set` refuses to take it out of
  the step until it is, with `--force` or without.

Adding `phases` to a status that items are already in renames it, so `validate`
reports them. Move each with `set <ref> status=<step>.<phase> --force --reason ..`,
as the `Fix:` says: from a status the workflow does not know, only a forced move works.

An entry without `phases` is a plain status, and nothing about it changes. The
shipped workflows have none.

## Configuration

`.szsdlc/config.yml` is deep-merged over the shipped defaults, so a project can
adjust one flag, delete a type it does not want (`spike: null`), or replace a
whole section outright with `_replace: true`. The full schema is
[`config.schema.json`](../src/szsdlc/schemas/config.schema.json); the shipped
defaults are [`defaults/config.yml`](../src/szsdlc/defaults/config.yml),
written as documentation as much as data.

A status added to a shipped workflow is shown after the one written before it in
the project's own `states`, or before the next one when it is written first. An added `terminal` one comes last.

Two keys name a relation rather than hard-code one. `parent_relation` (default
`parent`) is the grouping axis. `dependency_relation` (default `depends_on`) is
the one whose targets must be terminal before its source can start: `next`
holds blocked work back and a reopen names what it blocks again. A project
whose blocker is called something else says so, as
[research-lab](../examples/research-lab/.szsdlc/config.yml) does with
`dependency_relation: blocked_by`. Naming an undeclared relation is a config
error; leaving the key out where no `depends_on` exists just means nothing
blocks.

## Upgrading

`version` in `.szsdlc/config.yml` is the format the project's files are in.
`init` and `migrate` write it, and nobody else should. A project that does not
say is in format 1. szsdlc writes one format only, the newest it knows, so most
releases need nothing, and one that changes the format needs a migration:

```bash
szsdlc migrate            # what would change, file by file; writes nothing
szsdlc migrate --apply    # change it
```

Let everyone send their work first. An edit that another clone has not sent yet
can conflict with the migration, and then has to be merged by hand.

| The project is | Reading | Changing it |
|---|---|---|
| **behind:** in an older format | works | refused, with `szsdlc migrate` as the fix. `validate`, `context` and the session start say so too. `sync` and `refresh` still work, and draw no views |
| **ahead:** in a newer format | refused, naming the szsdlc it needs | refused. `refresh` still works, in case the others have gone back |

So once one person has migrated, everyone needs that szsdlc: the command, and the
one the plugin's hooks run.

**`--apply` is one change.** It first syncs, so that it migrates what others did
and your unsent edits stay a change of their own. Then every step runs on a copy
of the project's files, without the code they may lie beside. What differs is
written back and synced. Items that changed get a journal line. Nothing is written
while a step has an open question, when `validate` would find an error that is
not there now, when a file changed meanwhile, when a folder the config names is a
link, when a record's schema is outside the project, or when templates at the
project's root work out each other's names while they are drawn. A link inside an item
that moves becomes an ordinary file or folder there; what it led to stays.

**Questions.** What szsdlc cannot decide, it asks. The preview lists each open
question with its options and the recommended one, and nothing is written while one
is open. An answer can bring up another question.

- **In a terminal,** `szsdlc migrate --apply` asks each in turn. Enter takes the
  recommended answer, and Ctrl-C ends it with nothing written.
- **Anywhere else,** give the answers with the command. `migrate --json` has the
  questions for a program to read.

```bash
szsdlc migrate --answer status.work_item.bake=oven    # what would change then
szsdlc migrate --apply --who mako --answers answers.yml
```

`answers.yml` has a line `<id>: <value>` for each question, and `--answer` goes before
it. Who decided is `--who`, or else `$SZSDLC_AGENT` or, for a person, git's
`user.name`. The items' journals say what was decided and by whom. Not every type
has a journal, and a deleted item has none any more, so the commit that szsdlc
makes names every answer too. Where you make the commit yourself, `migrate` prints
what to put in its message.

**Interrupted,** it is finished by running `szsdlc migrate --apply` again. Until
then every command refuses, and no hook syncs, because the files are of two
formats. A file edited in between is not written over: it is named, to be moved
away first. To start a new project in its place instead, `szsdlc init` names what
to delete.

**Going back:** `szsdlc migrate --to <format>` previews it, and `--apply` does it.
What the older format cannot say is asked about, or refused by name, and never
dropped quietly. This szsdlc then refuses to write to the project. It ends by
saying which one can.

Comments in the config survive. A config written as one `{ … }` has to be put on
lines of its own first.

## Changing the config

Change `.szsdlc/config.yml` whenever you like. An addition, such as a status, a
field or a type, needs nothing else. When items no longer fit, because a status
they have is gone or their type is, every write is refused until `szsdlc migrate`
has changed the items too. Reading still works. Putting the config back as it was
ends it as well.

`migrate` shows and applies these changes in the same way as the steps between
formats, and in the same run:

| In the config | What happens to the items |
|---|---|
| a status is gone | they get another: you say which. For a step with phases that is one question, and the phase stays |
| a step of reviewers has another name | reviews in it go to the new one, also those of items that are past it: approvals still count, and reviewers keep their place |
| a step has no phases any more | `bake.active` becomes `bake` |
| a type is gone | they become items of another type, or are deleted: you say which. Links and roadmaps name the new ids |
| a type's `dir`, `section_file` or `layout`, `paths.roadmaps` or `paths.entity_file` changed | the files move |
| a field is gone | its values are dropped, or move to a field that is new: then you say |
| a field is required | items without one get its `default`, or the value you give |
| a field has another type, or other choices | the value is kept where it reads as the new type. Otherwise you give another |
| a relation is gone, or may not lead to a type any more | the links are dropped, or move to a relation that is new: then you say |
| a relation takes only one | where an item names several, you say which stays |
| a horizon or roadmap is gone | its items go to another: you say which |
| a type's `prefix` or `id.pattern` changed | refused. Ids are in commits and texts that szsdlc does not change |

**Nothing goes unsaid.** The preview names every value and link that is dropped and
every status set, and so does the item's journal, if its type keeps one. A field
that the config never had may be a typo, so dropping it is asked about too.

**`.szsdlc/conforms-to.yml`** is how szsdlc knows what changed: the config that the
files last fitted. szsdlc writes it, and nobody else should. Keep it in git. A
project that does not have it yet gets it with the first write, so write once, for
example with `szsdlc render`, before you change the config: without it nobody
notices that a type is gone. While it cannot be read, as after a merge with
conflicts, every write is refused.

One item that somebody broke by hand does not stop the others from writing.
`validate` reports it, and `szsdlc migrate` mends that as well.

## Hooks

The plugin wires five:

```
SessionStart      sync ──► szsdlc context, prepended to the session
UserPromptSubmit  sync                      (silent unless it failed)
PreToolUse        refuse an edit to a generated file, in a project too new to read as well
                  inject the standards governing the path being edited
PostToolUse       render                    (never a backend: Stop is that)
Stop              sync ──┬─ nothing arrived ───────────────────► validate
                         └─ something did ──► reload ──► sync ──► validate
```

`Stop` fires when Claude finishes responding — the closest Claude Code has to a
post-turn event, and **the turn's one boundary**: the whole turn is recorded
there, not once per edit and once per command. One handler rather than two
entries under the event, because each entry is its own process and its own load
of the project.

Why that order:

- **`render` is inside the sync, so it is first.** Nothing records or
  sends a view that no longer matches the entities beside it — and if the next
  sync never comes, that stale view is what is kept.
- **The second pass is not a retry.** A view cannot be drawn from an entity
  that has not arrived yet, so what arrived is drawn, and sent, now rather than
  whenever something next happens to run.
- **`validate` is last, and nothing is gated on it.** An unfinished turn is
  still work, and keeping it on one machine is how it gets lost, so the
  sync happens either way and `validate` reports on what was sent. Last
  rather than merely late because what arrived is what it has to judge: the
  merged state, not the one this machine had before.

This render is the one nobody asked for, so it leaves a hand-edited generated
file alone for `validate` to report: overwritten text cannot be recovered, and
the evidence for that error is the file itself. `szsdlc render` still
overwrites.

**Line endings.** A generated file is compared as LF text. Its content-hash is
over the LF body, and a file read back for `validate`, `render` or a hook has
`\r\n` and a lone `\r` read as `\n`. A checkout that converted it to CRLF
(git for Windows does by default, with `core.autocrlf=true`) is therefore
neither hand-edited nor stale, and `render` leaves it as it is. `init` also
writes a `.gitattributes` that keeps generated files LF in the first place: a
line for the views directory and one for the records directory, which also
cover outputs configured later. It appends only the lines the file lacks, in
the file's own line endings, and never rewrites it (best effort: a symlinked or
unwritable one is left alone, and never fails `init`). For a project made
before that, add the same lines to `.gitattributes` in the project sdlc root:

```
views/** text eol=lf
records/** text eol=lf
```

Every hook is a silent no-op in a project without `.szsdlc/config.yml`, so the
plugin is harmless installed globally. One in a newer format, or half migrated, is
not silent: the hooks say what it needs.

### Settings

Declared in [`.claude-plugin/plugin.json`](../.claude-plugin/plugin.json) under
`userConfig`, edited with `/config`, and reaching the hook process as
`CLAUDE_PLUGIN_OPTION_<KEY>`:

| Setting | Default | What it does |
|---|---|---|
| `render_on_turn_end` | `true` | Draw at the turn end, not only when a source file is written. Off, `Stop` syncs and validates without drawing first |

Off still syncs. Choosing not to redraw is not choosing not to keep the
work. Renamed from `sync_on_turn_end`, which named the wrong operation — it
governed rendering and never the backend — and the old key is still read, for
one release, so a choice already made is not silently dropped.

Not `.szsdlc/config.yml` keys: that file is the project's model, read by the
CLI and by CI, which have no turns to render at.

## Backends

Every project has an **sdlc backend**. By default it is `workdir`: the
project's records sit in the asset root you are working in, and there is
nothing to sync. Any other sdlc backend keeps them elsewhere (another local
directory, or a clone of a remote repository), and szsdlc then writes nothing
into the asset root.

An sdlc backend has two operations, worded without a destination:
- **`sync`** sends a project sdlc store's unsent changes and takes in others'
  changes, as its sdlc backend defines. `workdir` and `dir` have nothing to do.
- **`refresh`** replaces local state with the sdlc backend's latest, and sends
  nothing.

How either is done is the implementation's own business, and is deliberately
not described at this level: no caller may assume a commit, a remote or a
network. `render` is not a backend operation at all; the two are composed one
level up, which is what `szsdlc sync` and every hook call.

### Glossary

These words name the backend model everywhere a person or a caller sees it:
the stores file and its keys, public functions and operations, CLI output,
docs, and the viewer. Code uses no others. (The names of the implementation's
internal classes are its own business.)

**Generic terms**, true of every backend; none of them names a remote or a copy:

| Term | Meaning | Example |
|---|---|---|
| *project* | one model: one `.szsdlc/config.yml` and its entities | the project `szsdlc` |
| **project sdlc root** | the directory holding the project's `.szsdlc/` and its SDLC records (entities, roadmaps, views) | `~/.claude/szsdlc/git/szsdlc-szsdlc-…` |
| **project asset root** | a directory holding the code and other assets the project describes; a project can have several | `~/code/szsdlc-ui-win95` |
| **project sdlc store** | one project's recorded entry, keyed by its project sdlc root: its project sdlc store dir, its sdlc backend type and that backend's state, and the asset roots that use it; loaded, the sdlc backend rebuilt from it (see "The record of project sdlc stores") | the szsdlc project's entry, kept by `git`, with two asset roots |
| **sdlc backend**, **sdlc backend type**, **sdlc backend state** | the strategy that keeps a project sdlc store; which one (`workdir`, `dir`, `git`); the settings that rebuild it | `git`; `{url, branch, subdir}` |
| **project sdlc store dir** | the local directory the sdlc backend reads and writes; the project sdlc root is inside it. For `workdir` it is the asset root; for `dir`, a directory elsewhere; for `git`, the clone | `~/.claude/szsdlc/git/szsdlc-szsdlc-…` |
| **location** | what a person types to name a project: a folder on this computer, or a place an sdlc backend keeps one; `szsdlc.backend.from_location()` asks each backend whether it reads one | `git@github.com:org/tracker.git#main` |
| **unsent changes** | local changes the sdlc backend has not sent yet; always none for `workdir` and `dir` | an edit before `sync` |

**Backend-specific terms** appear only where one backend has something the
others lack, and generic code never uses them:

| sdlc backend type | Term | Meaning |
|---|---|---|
| `git` | **project sdlc store repo** | the remote repository and branch holding the authoritative copy; `sync` pushes to it, `refresh` takes from it |

**Retired words:**
- "where the project is kept": only git has a separate authoritative copy, and
  it is named as such, the project sdlc store repo;
- "working tree" as a szsdlc term: it is git's word for a checkout;
- "relocated", "store" on its own, and "registry".

**Python names:** in `szsdlc.backend`, a backend has `project_sdlc_root`,
`project_sdlc_store_dir` and `has_unsent_changes()`. The module functions are
`project_sdlc_store_for(path)` (the record's answer), `project_sdlc_root(start)`,
`ensure(backend, asset_root=None)`, `project_sdlc_stores()` (the public listing,
of `ProjectSdlcStore`s), `stale_project_sdlc_stores()`,
`prune_project_sdlc_stores()` and
`project_asset_root(start)`, `Context.project_asset_root`, and
`szsdlc.config.find_project_sdlc_root()`.

### Configuring one

Settings are keys in the `env` block of Claude Code's own settings files,
the same files that hold your other Claude Code settings:

| File | Scope |
|---|---|
| `~/.claude/settings.json` | user-wide |
| `<project>/.claude/settings.json` | one project, committed |
| `<project>/.claude/settings.local.json` | one project, personal |

Later rows override earlier ones **key by key**, so a user-wide
`SZSDLC_BACKEND_GIT_CLONE_ROOT` still applies to a project that only overrides
the URL. Inside Claude Code the merged values are already in the environment;
the CLI reads the same files directly, so it behaves the same from a terminal.
A variable exported in the shell overrides every file. `CLAUDE_CONFIG_DIR`
moves the user file, as it does for Claude Code.

`SZSDLC_BACKEND` selects the sdlc backend, and each one reads only its own
`SZSDLC_BACKEND_<TYPE>_*` keys. Keys for backends that are not selected are
ignored, so a git setup can stay configured while one project uses `dir`. An
unknown key in the selected backend's namespace is an error.

| `SZSDLC_BACKEND` | The project sdlc store dir is |
|---|---|
| `workdir` (default) | the asset root. Set it in a project to opt out of a user-wide backend |
| `dir` | another local directory |
| `git` | a clone of the project sdlc store repo, a remote git repository |

What a sync is, per backend:

```
workdir   nothing. the project sdlc store dir is the asset root
dir       nothing. the directory is the only copy
git       commit, fetch, rebase, push        (git's words, and git's alone)
```

**`dir`**

| Key | Default | Meaning |
|---|---|---|
| `SZSDLC_BACKEND_DIR_PATH` | required | the project sdlc store dir: where the project's files are written |

**`git`**

| Key | Default | Meaning |
|---|---|---|
| `SZSDLC_BACKEND_GIT_URL` | required | the project sdlc store repo |
| `SZSDLC_BACKEND_GIT_BRANCH` | the remote's default | the branch to track; the first push creates it if the remote lacks it |
| `SZSDLC_BACKEND_GIT_SUBDIR` | the top | where in the repository the project sdlc root is |
| `SZSDLC_BACKEND_GIT_CLONE_ROOT` | `~/.claude/szsdlc/git` | the directory clones are made under |
| `SZSDLC_BACKEND_GIT_CLONE_PATH` | `<CLONE_ROOT>/<name>-<hash>` | the exact clone, overriding `CLONE_ROOT` |

`{project}` in a path-like value is replaced with the project asset root's
name — the directory holding `.claude/settings*.json`, else the enclosing git
checkout, so a command run from a subdirectory names the same project — and
one directory or repository can hold many projects. Relative paths
resolve against the project for project files, and against the home directory
for the user file.

```json
{
  "env": {
    "SZSDLC_BACKEND": "git",
    "SZSDLC_BACKEND_GIT_URL": "git@github.com:me/tracking.git",
    "SZSDLC_BACKEND_GIT_SUBDIR": "{project}"
  }
}
```

`szsdlc backend` shows the sdlc backend in effect, its project sdlc store dir
and project sdlc root, and which file each value came from; credentials
embedded in a URL are redacted there and everywhere else it is printed.
`szsdlc init` creates the project in the sdlc backend's project sdlc root.

### The record of project sdlc stores

szsdlc records every project it runs on, whatever its sdlc backend type, in
`project_sdlc_stores.json` in its home (`~/.claude/szsdlc/`):

```json
{
  "project_sdlc_stores": {
    "<project sdlc root>": {"asset_roots": ["<project asset root>"], "dir": "<project sdlc store dir>",
                            "backend_type": "git", "backend_state": {"url": "...", "branch": null, "subdir": ""}}
  },
  "asset_roots": {"<project asset root>": "<project sdlc root>"}
}
```

- **One entry per project sdlc store,** keyed by its project sdlc root, so two
  projects in subdirectories of one clone have two entries with the same `dir`.
- **Every path is the real one,** through no symlink and no Windows short name
  (`RUNNER~1`), and a path is looked up by its real path too: a process's
  working directory is always reported that way, however `~/.claude` or the
  project was reached. Entries an older szsdlc recorded for one store under two
  spellings are merged when read, and saved merged by the next command that
  records its store or by `szsdlc backend prune`; one with a `git` or `dir`
  backend wins over a `workdir` one.
- **A link is followed only while it still leads to the same thing:** a git
  store's to a clone of its URL, an asset root's to a folder whose settings
  select that store. Otherwise the entry stays as spelt and serves nothing, and
  `szsdlc backend prune` removes it.
- **Asset roots both ways:** a store lists every asset root that has used it,
  and each asset root links to exactly one project sdlc root. The two are
  always written together, under one lock, in one atomic replace; an asset root
  whose settings start naming another project moves its link and leaves the
  old list in the same write.
- **Only real projects:** a store is recorded once its project sdlc root holds
  `.szsdlc/config.yml` (by `szsdlc init`, or the first command after), never for
  a scratch folder. Each command run from an asset root links it, writing only
  when that changes anything.
- **Settings decide, the record follows.** Wherever settings select a backend,
  they decide which one serves the project, and that run rewrites the record to
  match: a project switched from `workdir` to `git` is recorded as `git` the next
  time it runs. The record is consulted only where settings cannot answer:
  inside a project sdlc store dir kept away from its asset roots (Claude editing
  a file inside a clone, where settings would take the clone itself for an
  asset root). A store nested inside one of its asset roots is reached by that
  root's settings, and a `workdir` store is its asset root. An asset root that
  contains a store only incidentally does not count: one counts only when its
  own settings select that store. Readers that list projects read it too.
- **Never the home folder:** a command run from `~` records nothing for it,
  since `~` is not a project's code and contains every managed clone.
- **Best effort:** recording never blocks a command. A record that cannot be
  read is left exactly as it is (never overwritten), and `szsdlc backend` says
  so, with the fix.
- **Stale entries are reported, never removed silently:** `szsdlc backend` says
  how many entries no longer hold (a project sdlc root or dir that is gone, an
  asset root that is gone, a link to either that now leads elsewhere, the home folder recorded as an asset root by an
  older szsdlc, an asset root that holds a store dir without selecting it, a
  list and a link that disagree), `validate` warns
  about those of its own project (`stale-record`), and `szsdlc backend prune`
  removes them, one line per entry. A drive that is not mounted keeps its
  entries until you prune.
- **Listing it:** `szsdlc.backend.project_sdlc_stores()` is the public way to
  read the record, for tools such as a viewer (the operation
  `project_sdlc_stores`; `szsdlc backend list` on the CLI). It returns every
  recorded store, sorted by project sdlc root, as a `ProjectSdlcStore`: its
  `project_sdlc_root`, `project_sdlc_store_dir`, `asset_roots`, `backend_type`
  and whether it still `exists` (its project sdlc root and dir are both still
  there). It only reads: a store that is gone is listed as gone until it is
  pruned, and backend state (a URL may carry credentials) is not listed. A
  record that cannot be read in full lists only what lookups see; the
  operation's `problem` (and the CLI's first line) says why, with the fix,
  and the file is left as it is. Like every listing, the operation and the
  CLI are bounded (`limit`, 20 by default, 0 for all) and say so when cut.
- **From older versions:** the record used to be `stores.json`, keyed by
  project sdlc store dir, for `dir` and `git` only. Each read converts it in
  memory (real projects only) until the next write saves the new file, under
  the lock, so a read such as `validate` never writes; `stores.json` is left as
  it is for older szsdlc versions and never read again once the new file
  exists. A `stores.json` that cannot be read stops that write rather than lose
  its projects.

An existing clone is used only if it is a clone of `SZSDLC_BACKEND_GIT_URL`
with `SZSDLC_BACKEND_GIT_BRANCH` (or, when unset, the remote's default branch)
checked out; otherwise it is refused rather than repurposed. This is checked
again before every sync. A clone that would contain the project asset root, and
a `SUBDIR` that resolves outside the clone, are refused too.

### When a sync happens

A backend is reached at turn boundaries, not per change:

```
session start, each prompt, turn end     sync
szsdlc sync                              sync, on demand
szsdlc refresh                           take the latest; never sends
szsdlc migrate --apply                   sync, then send the migration as one change
szsdlc render                            render only — local by definition
szsdlc backend                           nothing; it only reports
szsdlc backend list                      nothing; it only reads the record
szsdlc backend prune                     nothing; it edits only the record
after each edit                          render only
each command Claude runs mid-turn        nothing — the turn end does it
each command typed in a terminal         render, then sync if it changed
                                         anything, since no turn end follows
```

A command tells the last two apart by `CLAUDECODE=1`, which Claude Code sets in
the shells it runs commands in.

**A turn of its own work is recorded once.** An edit is not a unit of history:
a turn that touches twelve files is one change to the project, and sending each
write made the record a transcript of Claude's tool calls rather than of what
changed. Nothing is at risk in between — the edits are on disk in the project
sdlc store dir, and `has_unsent_changes` reads it, so the next sync from whichever entry
point reaches it first sweeps in what is sitting there. A session that dies
mid-turn leaves its work unsent; the next session's start syncs it.

Work arriving from elsewhere costs a second pass, for the redraw, because a
view cannot be drawn from an entity that has not arrived yet.

### Taking the latest without sending: `refresh`

`sync` always runs both ways. `szsdlc refresh` runs one way: afterwards the
current state is the sdlc backend's latest, nothing has been sent, and nothing
has been integrated, so nothing can conflict. It renders afterwards,
which is its only local write.

- On `workdir` and `dir` it does nothing, because the directory is the only
  copy.
- When there are unsent changes (uncommitted edits, or local commits on git),
  refreshing would replace them. So the command refuses, with
  `szsdlc refresh --force` as the fix. Replace only when you mean to; otherwise
  `szsdlc sync` sends that work instead.
- The backend operation itself never asks. A caller such as a viewer's Refresh
  decides for itself.

On `git`, a forced refresh first keeps what it replaces: uncommitted changes
are committed in the clone, and `refs/szsdlc/replaced/<time>-<commit>` points
at the result, local commits included. That ref is outside branches and tags,
so nothing sends it. The command prints its name, and `git -C <clone> log <ref>`
recovers it.

### What `git` does, and only `git`

A sync commits everything in the clone, fetches, rebases onto the remote
branch and pushes — in that order, because git cannot rebase a dirty tree. So
there is no operation for "record but do not send", and none is needed: a
sync that cannot reach the remote has already committed. It says so once,
on stderr or in Claude's context, and the next one sends it. A rebase that
fails or times out is aborted, never left half done.

A failure is reported where it belongs. `szsdlc sync`, asked for by name,
refuses — that is the whole of what was asked. The same failure under `szsdlc
capture` is a warning, because the capture worked. Files in the project that
the repository's `.gitignore` excludes are not forced in, but a sync names
them rather than reporting success.

szsdlc saves a file by writing `.<name>.<random>.szsdlc-tmp` beside it and
renaming that over it. A sync never sends or reports those. One left by a killed
save is removed when szsdlc next writes the same file, once it is an hour old.

git runs with prompts disabled and a timeout, so credentials must work without
being typed in, through an SSH agent or a credential helper. Only the `file`,
`git`, `http`, `https` and `ssh` transports are allowed (`GIT_ALLOW_PROTOCOL`,
which a git config setting cannot widen); a `<helper>::<address>` URL, which
would run a `git-remote-<helper>` program, is refused. A whole sync is
held to 50 seconds, so it does not outlast the hook running it. A clone whose
`pushurl` points anywhere but `SZSDLC_BACKEND_GIT_URL` is refused, and its
`.git/config`, which holds the URL, is readable by its owner only.

### Adding a backend

An sdlc backend (sftp, http, ...) is a class implementing the `Backend`
protocol in [`backend/__init__.py`](../src/szsdlc/backend/__init__.py): its
`type`, `keys` and `relocates`, its `project_sdlc_store_dir` and
`project_sdlc_root`, then `from_settings`, `materialize`,
`has_unsent_changes`, `sync` and `refresh`, plus `state`/`restore` so a
project sdlc store found on disk can be recognised again.
- **Optional, for repository-style locations:** a classmethod
  `from_location(text, context)`.
  - **When it recognises `text`:** it returns the backend, built through
    `from_settings` so every check still applies.
  - **When it doesn't:** it returns `None`.
  - **For a form it recognises and refuses:** it raises `ConfigError`.

  `git` reads every URL form git may use, plus `#branch`. `dir` and `workdir`
  don't define it, because a folder resolves as a folder. List it in
`BACKENDS`. Nothing outside that package knows which backend is in use, and
nothing in it is shared between implementations —
[`git.py`](../src/szsdlc/backend/git.py) owns every line about commits and
remotes. [`dir.py`](../src/szsdlc/backend/dir.py) is the smallest example;
[`workdir.py`](../src/szsdlc/backend/workdir.py) is `dir` with the directory
already decided, and is the degenerate case worth reading first.

### Resolving an interpreter

The launchers in [`bin/`](../bin) are all a hook invokes, and have to find a
Python without asking anyone anything. In order:

1. an installed `szsdlc` already on `PATH` — a developer's own venv wins;
2. a venv the launcher built earlier, reinstalled over when the release moved;
3. otherwise build that venv, with the first interpreter that works of: an
   active `VIRTUAL_ENV`; a `.venv` beside the project or in any parent; every
   `python3.N` on `PATH`, newest first (on Windows, everything `py --list`
   reports); `python3`, `python`, `py`; and an interpreter `uv` manages;
4. failing that, run from the checkout with whichever of those already imports
   the three dependencies.

Candidates are probed by running them: on Windows `python` is frequently a
Store stub, which is on `PATH` and cannot run anything, and a `python3` that
is 3.9 on a box also shipping 3.12 is the common case rather than the exotic
one. Step 3 is a loop because a compatible interpreter can still fail to build
a venv where `ensurepip` is packaged separately.

This is in the launcher rather than the package because the interpreter is
already chosen by the time any szsdlc module is imported, and a package cannot
portably re-exec itself into another one — the same reason pip bakes a shebang
at install time, `uv tool` builds one venv per tool, and `py` is a separate
binary. The package's only say is `requires-python`, which the test suite
holds the launchers to.

## In-process API: `szsdlc.ops`

Every command is an operation first, and `szsdlc.ops` is the supported way to
run one from Python. `szsdlc._cli` is one interface on top of it, and is not
an import surface.

```python
from szsdlc import ops

shown = ops.call("show", {"ref": "WI-0042"}, "path/to/project")
ops.call("set", {"ref": "WI-0042", "assignments": ["status=ready"],
                 "expect": shown.hash}, "path/to/project")
```

- **`ops.call(name, params, project)`** runs one operation.
  - `params` is a mapping or the operation's params dataclass.
  - `project` is a loaded `ops.Project`, a path to start from, or `None` for
    the current directory.
- **What comes back** is a typed result: a frozen dataclass whose `to_dict()`
  is JSON-safe. An operation never prints, never reads argv or stdin, and
  knows nothing of HTTP.
- **A mutation's result is its post-state:** what the CLI prints in its one
  line, as data. Every mutation ends by redrawing the views (tolerantly, and
  keeping a hand-edited view), so a caller never needs a hook to keep them
  current.
- **A query that lists** takes `limit` (`0` for all) and always returns
  `total`.
- **`location`** (HTTP and in-process, not the CLI's) says what a location
  names: the sdlc backend that claims it, its project sdlc store dir and
  root, and whether it exists yet. It creates nothing.
  `szsdlc.backend.redact()` and `project_sdlc_store_dir_name()` give the
  forms fit to show.
- **`ops.OPERATIONS`** names every operation with its `params` and `result`
  types, its `kind` (`query` or `mutation`), and the `interfaces` it belongs
  to. `init` is the CLI's alone, and `location` HTTP's.

### Refusals

A refusal is raised as one of `szsdlc.errors`' classes, and
`ops.refusal_to_data(exc)` gives it as `{class, problem, fix, see}`. `fix` is
the call that corrects it, as `{op, params}`, or `None` when the remedy is not
a command, or is a form with a `<placeholder>` to fill in.

| `class` | Raised as | CLI exit |
|---|---|---|
| `bad_input` | `BadInput` | 2 |
| `unknown_reference` | `UnknownReference` (a `BadInput`); its fix names the nearest id | 2 |
| `refused` | `Refused`: a gate or workflow rule declined | 3 |
| `validation_failed` | `ValidationFailed` | 4 |
| `needs_migrating` | `NeedsMigrating` (a `Refused`): the project is in an older format | 3 |
| `stale_precondition` | `StalePrecondition` (a `Refused`) | 3; the CLI sends one only from `body set`'s editor |
| `config_error` | `ConfigError` | 5 |
| `newer_project` | `NewerProject` (a `ConfigError`): the project is in a format only a newer szsdlc knows | 5 |
| `migration_unfinished` | `MigrationUnfinished` (a `ConfigError`) | 5 |
| `internal` | `InternalError`, or anything unexpected | 1 |

Fixes are written as CLI command text, which REQ-0012 holds byte for byte. The
structured `fix` is parsed from that text through the CLI's own parser, so the
two cannot disagree. IDEA-0023 is to reverse this: author fixes as calls and
render the text from them.

### One writer at a time

A mutation holds the lock on its project sdlc store from load to save, so two
commands on one project run one after the other and neither overwrites the
other's write. It is the lock a sync holds, so a hook's pull never lands in
the middle of a command either. `@operation(kind="mutation")` takes it, which
covers the CLI, the hooks and in-process callers alike.

- **The `Project` you pass is loaded again** once the lock is held; the one you
  hold is out of date after the call.
- **Text from stdin or `$EDITOR` is read first,** so nothing waits on a person.
- **Not covered:** a file edited without szsdlc, and a write in another clone,
  which the backend's sync integrates. Queries take no lock.

### Preconditions

`show` returns `hash`, the sha256 of the entity's own text as stored. Every
mutation of an existing entity takes an optional `expect`. Given `expect`, the
mutation refuses with `stale_precondition`, writing nothing, if the entity no
longer hashes to it. A caller that reads, then writes, can't silently
overwrite a change made in between, such as an agent running the CLI on the
same tree. The CLI passes one only when `body set` opens `$EDITOR`.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"       # Windows: .venv/Scripts/pip
.venv/bin/pytest                        # Windows: .venv/Scripts/pytest
```

The suite runs on Python 3.12 and 3.14, on Linux and Windows. Line endings are
pinned by `.gitattributes`: the POSIX launcher needs LF, and the bundled
templates need it too, since a generated file's content-hash would otherwise
differ between platforms.

Venvs are **per platform** and not portable across the Windows/WSL boundary, so
keep one each; `.gitignore` covers `.venv*/`. The Python floor is set by the
*host* rather than by preference: plugin hooks invoke this CLI through the
Windows Python, so the floor has to be whatever both sides can run.

### Adding a command

A new command is an operation first:

- **The operation** is a module `src/szsdlc/ops/<command>.py`, named as the
  command's is. It holds a function `(params, project) -> result`, registered
  with `@operation(...)`, and the frozen dataclasses for both. Import it in
  `ops/__init__.py`.
- **The command** is a module `src/szsdlc/_cli/<command>.py` with:
  - `add_parser(subparsers)`, whose `set_defaults` names the `op` and its
    `to_params`;
  - `to_params(args)`, from the namespace to the params;
  - `run(args)`, which loads the `Project`, calls the operation and prints
    the result.
- **Registration:** a line in `_cli/__init__.py`'s `COMMAND_MODULES`
  (registration order is help order), and a row in `COMMANDS` in
  `_cli/_parser.py`, which is the `--help` budget and is tested as a whole.

`tests/_cli/test_parity.py` fails until the command and the operation agree.

### Changing the project format

A change that makes szsdlc read or write a project's files differently needs a
migration step, so that no project has to be changed by hand. A new config key
with a default, or a new kind of generated file, does not.

1. **The step** is a module `src/szsdlc/migrations/to_<format>.py` with a `STEP`,
   added at the end of `STEPS` in `migrations/__init__.py`. Its number is the next
   one, and its `szsdlc` the version it will be released in. Once released, a
   step is never changed.
2. **`up` and `down`** get the root of a copy of the project, and change any file
   in it: the config, items, roadmaps. Use none of szsdlc's operations, which
   will have moved on when the step is old. Change the config with
   `config_text.replace`, on the smallest key that does it, because a comment
   inside what is replaced goes with it. Look first whether the key is there: most
   projects leave it to the defaults. Journals, views and the format number
   are not the step's to write.
3. **What the other format cannot say is never dropped quietly.** Ask about each
   thing a person has to decide, or raise `Refused` and name what would be lost.
   This is mostly for `down`. Name files as the project does: the root is a
   temporary folder.
   - `where, when = ask(Question(…), Question(…))` gives the answers back. With
     one still open, the step ends there, and what it did is thrown away.
   - Ask in one call what does not depend on another answer. Each call is a round
     for whoever answers.
   - Give options where there are any, saying what each does, and recommend one
     if it is likely. The history quotes the question's id and the answer, so make
     the id say what it is about.
4. **`read`** turns an old project's config, in memory, into what the new code
   understands, with the same meaning. It is how `list`, `next` and `context` work
   before a migration. It also pins any default that the new format changes.
5. **The fixture** is `tests/formats/<format>/`: a project in the new format with
   everything that format can say, without generated files. Never change the older
   ones.
6. **The other tests** make projects that do not say their format, which is then
   format 1, so every write to them is refused. With the first step, let the
   helpers that make them (`tests/conftest.py`) write the current number.

`tests/test_migrations.py` then tries the step: up and down gives the same files,
down from the new fixture asks, refuses or loses nothing, and does with the
answers it offers. A project as `init` leaves it goes up and down too. The project
in each format goes through every later step and back, reading the same before and
after.
It fails while the fixture is missing. Whether a question covers all that would
be lost is for you and the reviewer to check.

### Where a test goes

The test tree mirrors the source tree: the tests for `src/szsdlc/<path>/<module>.py` live
in `tests/<path>/test_<module>.py`. An operation's tests are in `tests/ops/`. A command's tests are in `tests/_cli/test_<command>.py`
when they assert the command's own behaviour (its output, exit code, flags and refusals, or
what it adds on top of the module it calls). A test that only uses a command to reach a
module belongs with that module's tests. Calls used as setup never decide where a test lives.
Fixtures the CLI's tests share are in `tests/_cli/conftest.py`.

### The file map

| Path | Responsibility |
|---|---|
| `.claude-plugin/plugin.json` | Plugin manifest: name `szsdlc`, version, hooks path |
| `hooks/hooks.json` | SessionStart / PreToolUse / PostToolUse / Stop wiring |
| `skills/capture/SKILL.md` | Turn loose conversation into captured ideas |
| `skills/refine/SKILL.md` | Judge what an idea should become; spawn typed entities |
| `skills/spike/SKILL.md` | Run a spike to an answer, write `findings.md` |
| `skills/design/SKILL.md` | Produce `design.md` for a ready work item |
| `skills/plan/SKILL.md` | Produce `plan.md` task list from a design |
| `skills/execute/SKILL.md` | Work the plan task-by-task, tick boxes, log |
| `skills/close/SKILL.md` | Verify completion, transition to terminal status |
| `skills/decide/SKILL.md` | Author a decision entity |
| `skills/roadmap/SKILL.md` | Propose horizon and sequence changes, apply via `schedule` |
| `skills/trace/SKILL.md` | Answer "what satisfies REQ-x / where did WI-y come from" |
| `skills/role-engineer/SKILL.md` | A role: on a loop, take free work in a scope, ship it, revise it when reviewers ask, review what others finished, close it when merged |
| `skills/role-reviewer/SKILL.md` | A role: on a loop, claim an item up for review, read its PRs, record a verdict |
| `bin/szsdlc`, `bin/szsdlc.cmd` | Cross-platform launchers resolving the interpreter |
| `src/szsdlc/cli.py` | The public shim: the entry point, `python -m szsdlc.cli`, and the names other code imports |
| `src/szsdlc/ops/` | The operations, szsdlc's in-process API: one module per operation, named and paired as `_cli`'s are, each with its params and result types; `_registry.py` names them; `_project.py` loads a project; `_refusal.py` gives refusals as data; `_precondition`, `_views`, `_listing` and `_paths` are what mutations and listings share; `_status`, `_journal` and `_queries` are the domain helpers |
| `src/szsdlc/_cli/` | The commands, one module per command (a paired verb shares one: `tag`, `link`, `schedule`): argv in, an operation called, its result printed; `__init__.py` builds the parser, dispatches and parses a `Fix:` back into a call; `set_`, `next_` and `list_` end in an underscore so they cannot shadow the builtins |
| `src/szsdlc/errors.py` | The single error channel: C2 shape, exit codes, and the project/model split |
| `src/szsdlc/config.py` | Load/validate `.szsdlc/config.yml`, apply defaults |
| `src/szsdlc/ids.py` | Id pattern, prefix/key registry, per-(type,key) counters, tombstone resolution |
| `src/szsdlc/text.py` | Every normalization in one place: slugs, tags, edit distance, nearest-match |
| `src/szsdlc/atomic.py` | The one writer of project files: each is replaced whole, so a reader or a killed save never leaves half of one |
| `src/szsdlc/frontmatter.py` | Surgical block-level frontmatter editing: change one field, leave every other byte alone |
| `src/szsdlc/model.py` | Entity parsing for every layout, frontmatter round-trip, progress parsing |
| `src/szsdlc/sections.py` | The `section` layout's storage: split one shared file into entries, and write one back without disturbing its neighbours |
| `src/szsdlc/graph.py` | Relation graph, inverse derivation, derived attributes, cycle detection |
| `src/szsdlc/migrate.py` | The project's format: who may read and write it, and running the steps between formats on a copy |
| `src/szsdlc/conform.py` | What in a project's files does not fit its config after that changed, and putting it right ([what it does](#changing-the-config)) |
| `src/szsdlc/migrations/` | The steps between formats, one module each ([how to write one](#changing-the-project-format)) |
| `src/szsdlc/config_text.py` | Changing one key of a hand-written config, comments kept |
| `src/szsdlc/roadmap.py` | Roadmap records, horizons, placement operations |
| `src/szsdlc/workflow.py` | Status transitions and gate evaluation |
| `src/szsdlc/render.py` | Jinja2 view + record rendering, plus the `compare()` used by both `render` and validate's staleness rule |
| `src/szsdlc/validate.py` | All consistency rules |
| `src/szsdlc/context.py` | Compact state for `SessionStart` and `show --context` |
| `src/szsdlc/standards.py` | Glob matching for standards injection |
| `src/szsdlc/schemas/*.schema.json` | Config, entity, roadmap, record schemas — **inside the package**, so they survive `pip install` |
| `src/szsdlc/defaults/config.yml` | The six default entity types, relations, horizons and views, entirely as data |
| `src/szsdlc/templates/` | Default entity, view, record templates (same packaging reason) |
| `tests/` | pytest suite with fixture projects, mirroring the source tree (below) |
| `README.md`, `AGENTS.md` | Landing page (description + install) and agent entry point |
| `docs/reference.md` | Model, command surface, configuration, hooks, development |

---
