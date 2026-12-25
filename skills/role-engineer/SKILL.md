---
name: role-engineer
description: Act as the project's engineer on a loop, unattended. It claims the next ready item in scope, then designs, plans, implements and opens PRs, iterates on review and closes the item when merged. Invoke explicitly when you want an agent working the roadmap, with an interval and a scope.
disable-model-invocation: true
---

# Role: engineer

`/szsdlc:role-engineer [every=10m | once] [scope…]`. Scope narrows what may be
claimed: any mix of an epic (its children), item ids, a type (`spike`),
a horizon (`horizon=next`; the default is `now`) or prose ("the CLI's
refusals") judged against each item's title and body. Unsure means out of scope.

Unless `once` is given, start `/loop <every> /szsdlc:role-engineer once <scope>`
and then run this tick. A tick does the first of these that applies, then stops:

1. **Is an item of mine in flight?** `szsdlc context` lists what is in flight;
   your claim in an item's journal makes it yours. Move it one step: the next
   stage, the next plan task, or its PR's new comments and failing checks.
   When the PR has merged, run `/szsdlc:close`. A green PR that only awaits a
   person's merge does not hold the slot, so go on to 2.
2. **Find one.** Run `szsdlc next --horizon <horizon>`, with `--parent <epic>` for
   an epic. It already applies this project's roadmap order, actionable types,
   terminal states and dependency relation, so do not work those out again.
   Filter by scope; `szsdlc show <ref> --json` gives the type. An item can be
   claimed when it is not in flight and sits at the status its type must
   reach to be scheduled (`ready`/`open` by default); short of it, a person grooms it.
3. **Is it taken?** Skip it if it already has a claim in its journal, or an
   open PR, branch or recent commit naming its id in any repository it touches.
4. **Claim it, then end the tick.** Step it into its first working status and
   run `szsdlc log <ref> "claimed by <this session's id>"`. The turn end records
   and sends the claim (a `workdir` backend sends nothing; say so), so others
   see it before any work begins. Start the work on the next tick.

## The project's own workflow

Do not assume status names, artifacts or relations from another project.
`szsdlc set <ref> status=?` is refused with a `Fix:` that names the next legal
step and a `See:` that lists the type's statuses. Follow the `Fix:` lines.
When a gate asks for a file, that stage's skill writes it (`/szsdlc:design`,
`/szsdlc:plan`, `/szsdlc:spike`); `/szsdlc:execute` works the plan. The gate is
the specification, so never use `--force`.

## Shipping

- Open one branch and one PR per repository the item touches, each naming
  the item's id. Merge the base in; never rebase a pushed branch.
- Answer every review comment with a fix or a reason. Leave security findings
  for a person, and never merge. Out of scope: `szsdlc capture "<what>"`.
- End each tick with `szsdlc validate` and one line on what moved.
