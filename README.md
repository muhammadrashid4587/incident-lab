# incident-lab

An SRE incident simulator with escalation policies, timeline replay,
and postmortem debriefs.
Pure Python 3, standard library only, no dependencies.

## What it is

A training and planning tool for on-call incident response. You define a
service and an escalation policy (primary, secondary, manager, each with an
ack timeout), pick a scenario from a small library of realistic incidents,
and the simulator plays the whole incident out on a simulated clock:

- **page** the primary, **ack** (or time out and **escalate**),
- **mitigate**, then **resolve**.

Every event is recorded with a timestamp into a timeline you can replay and
print, and the response is scored on time-to-ack, time-to-mitigate and
escalations.

## What it is not

Not a real pager. Nothing here pages a real person, sends a real alert, or
talks to PagerDuty, Opsgenie or any incident tool. The clock is simulated
(the whole incident runs instantly), and responder behaviour is fixed by
the scenario, not by real humans.

## Quickstart

```sh
python3 -m incident_lab list
python3 -m incident_lab run disk-full
python3 -m incident_lab run latency-spike
python3 -m incident_lab run disk-full --json
python3 -m incident_lab run latency-spike --policy fast
python3 -m incident_lab run disk-full --difficulty easy
python3 -m incident_lab run disk-full --difficulty hard
python3 -m incident_lab run latency-spike --difficulty 3 --seed 7 --json
python3 -m incident_lab run latency-spike --ack-timeouts 120,300,600
python3 -m incident_lab run latency-spike --ack-timeouts primary=120 L2=300
python3 -m incident_lab run disk-full --policy-file examples/custom-policy.json
python3 -m incident_lab policy-template > my-policy.json
python3 -m incident_lab policy-template fast --out my-fast-policy.json
python3 -m incident_lab run disk-full --policy-file my-policy.json
python3 -m incident_lab run disk-full --rota-file examples/rota.json
python3 -m incident_lab run disk-full --rota-file examples/rota.json --rota-week 1
python3 -m incident_lab run dns-outage --json > /tmp/dns-outage.json
python3 -m incident_lab run disk-full --seed 7 --json
python3 -m incident_lab run disk-full --seed 7 --jitter 0-3 --json
python3 -m incident_lab run disk-full --seeds 1,2,3
python3 -m incident_lab run disk-full --seeds 1-5 --json
python3 -m incident_lab replay /tmp/dns-outage.json
python3 -m incident_lab run latency-spike --json > /tmp/latency-spike.json
python3 -m incident_lab debrief /tmp/latency-spike.json
python3 -m incident_lab debrief /tmp/latency-spike.json --json
python3 -m incident_lab postmortem /tmp/latency-spike.json
python3 -m incident_lab postmortem /tmp/latency-spike.json --out postmortem.html
python3 -m incident_lab postmortem /tmp/latency-spike.json --format pdf --out postmortem.pdf
python3 -m incident_lab run disk-full --seed 1 --json > /tmp/run-seed-1.json
python3 -m incident_lab run disk-full --seed 7 --json > /tmp/run-seed-7.json
python3 -m incident_lab compare /tmp/run-seed-1.json /tmp/run-seed-7.json
python3 -m incident_lab compare /tmp/run-seed-1.json /tmp/run-seed-7.json --json
python3 -m incident_lab stats /tmp/run-seed-1.json /tmp/run-seed-7.json
python3 -m incident_lab stats /tmp/run-seed-1.json /tmp/run-seed-7.json --json
python3 -m incident_lab run payments-outage --policy sev1
python3 -m incident_lab run payments-outage --policy sev1 --json
python3 -m incident_lab run fraud-rules-misfire --policy fast
python3 -m incident_lab run fraud-rules-misfire --policy fast --json
python3 -m incident_lab run key-rotation --policy sev1
python3 -m incident_lab run key-rotation --policy sev1 --json
python3 -m incident_lab run retry-storm --policy fast
python3 -m incident_lab run retry-storm --policy fast --json
python3 -m incident_lab run retry-storm --policy fast --verify-purge per-region
python3 -m incident_lab run retry-storm --policy fast --verify-purge per-region --json
python3 -m incident_lab run waf-rules-block
python3 -m incident_lab run waf-rules-block --json
python3 -m incident_lab run waf-rules-block --verify-purge per-region
python3 -m incident_lab run waf-rules-block --verify-purge per-region --json
python3 -m incident_lab run cache-poisoning
python3 -m incident_lab run cache-poisoning --json
python3 -m incident_lab run cache-poisoning --verify-purge per-region
python3 -m incident_lab run cache-poisoning --verify-purge per-region --json
python3 -m incident_lab run webhook-outage
python3 -m incident_lab run webhook-outage --json
python3 -m incident_lab run webhook-outage --verify-purge per-region
python3 -m incident_lab run webhook-outage --verify-purge per-region --json
python3 -m incident_lab run feature-flag-misfire
python3 -m incident_lab run feature-flag-misfire --json
python3 -m incident_lab run feature-flag-misfire --verify-purge per-region
python3 -m incident_lab run feature-flag-misfire --verify-purge per-region --json
python3 -m incident_lab run payment-processor-outage
python3 -m incident_lab run payment-processor-outage --json
python3 -m incident_lab run payment-processor-outage --verify-purge per-region
python3 -m incident_lab run payment-processor-outage --verify-purge per-region --json
python3 -m incident_lab run vault-outage --policy fast
python3 -m incident_lab run vault-outage --policy fast --json
python3 -m incident_lab run vault-outage --policy fast --verify-purge per-region
python3 -m incident_lab run vault-outage --policy fast --verify-purge per-region --json
python3 -m incident_lab run schema-migration --policy sev1
python3 -m incident_lab run schema-migration --policy sev1 --json
python3 -m incident_lab run schema-migration --policy sev1 --verify-purge per-region
python3 -m incident_lab run schema-migration --policy sev1 --verify-purge per-region --json
python3 -m incident_lab run email-provider-outage --policy sev1
python3 -m incident_lab run email-provider-outage --policy sev1 --json
python3 -m incident_lab run email-provider-outage --policy sev1 --verify-purge per-region
python3 -m incident_lab run email-provider-outage --policy sev1 --verify-purge per-region --json
python3 -m incident_lab run sso-outage
python3 -m incident_lab run sso-outage --json
printf 'ack 2\nmitigate 30\nresolve 20\n' | python3 -m incident_lab drill sso-outage --verify-purge per-region
printf 'ack 2\nmitigate 30\nresolve 20\n' | python3 -m incident_lab drill sso-outage --verify-purge per-region --json
python3 -m incident_lab run config-push
python3 -m incident_lab run config-push --json
python3 -m incident_lab run db-failover
python3 -m incident_lab run db-failover --json
python3 -m incident_lab run network-partition
python3 -m incident_lab run network-partition --json
python3 -m incident_lab run poison-pill
python3 -m incident_lab run poison-pill --json
python3 -m incident_lab run cdn-purge-failure
python3 -m incident_lab run cdn-purge-failure --json
python3 -m incident_lab run cdn-purge-failure --verify-purge per-region
python3 -m incident_lab run cdn-purge-failure --verify-purge per-region --json
python3 -m incident_lab run payments-outage --policy sev1 --json > /tmp/payments-outage.json
python3 -m incident_lab replay /tmp/payments-outage.json
python3 -m incident_lab debrief /tmp/payments-outage.json
python3 -m incident_lab template disk-full > my-disk-full.json
python3 -m incident_lab run disk-full --scenario-file my-disk-full.json
python3 -m incident_lab run cache-down --scenario-file examples/custom-scenario.json
python3 -m incident_lab run disk-full --json > /tmp/disk-full.json
python3 -m incident_lab what-if /tmp/disk-full.json --ack-timeout 10
python3 -m incident_lab what-if /tmp/disk-full.json --difficulty hard
python3 -m incident_lab what-if /tmp/disk-full.json --ack-timeouts primary=2 --json
python3 -m incident_lab what-if /tmp/disk-full.json --policy standard
python3 -m incident_lab what-if /tmp/disk-full.json --policy fast --difficulty hard --json
python3 -m incident_lab run cdn-purge-failure --json > /tmp/cdn-purge-failure.json
python3 -m incident_lab what-if /tmp/cdn-purge-failure.json --verify-purge per-region
python3 -m incident_lab what-if /tmp/cdn-purge-failure.json --verify-purge per-region --json
python3 -m incident_lab what-if /tmp/disk-full.json --ack-timeout 5 --json > /tmp/disk-full-whatif.json
python3 -m incident_lab compare /tmp/disk-full.json /tmp/disk-full-whatif.json
python3 -m incident_lab stats /tmp/run-seed-1.json /tmp/disk-full-whatif.json
python3 -m incident_lab drill disk-full
printf 'ack 3\nmitigate 20\nresolve 12\n' | python3 -m incident_lab drill disk-full --json > /tmp/drill.json
python3 -m incident_lab drill latency-spike --difficulty hard
python3 -m incident_lab replay /tmp/drill.json
python3 -m incident_lab debrief /tmp/drill.json
printf 'ack 3\nmitigate 20\nresolve 12\n' | python3 -m incident_lab drill disk-full --operator ana
python3 -m incident_lab history --operator ana
python3 -m incident_lab history
python3 -m incident_lab bundle /tmp/latency-spike.json
python3 -m incident_lab bundle --check latency-spike-bundle.zip
python3 -m incident_lab shift disk-full latency-spike
python3 -m incident_lab shift disk-full latency-spike --slo 99.5
python3 -m incident_lab shift disk-full latency-spike cert-expiry --json > /tmp/shift.json
python3 -m incident_lab replay /tmp/shift.json
python3 -m incident_lab debrief /tmp/shift.json
python3 -m incident_lab postmortem /tmp/shift.json --out shift-postmortem.html
python3 -m incident_lab postmortem /tmp/shift.json --format pdf --out shift-postmortem.pdf
python3 -m incident_lab bundle /tmp/shift.json
python3 -m incident_lab compare /tmp/shift.json /tmp/shift.json
python3 -m incident_lab stats /tmp/shift.json
python3 scripts/demo.py
```

## JSON output

`run --json` prints the whole result as machine-readable JSON instead of
the human replay: incident, policy (levels with responders and ack
timeouts), the timeline in time order, the score, and any hints asked for
(each with its text and cost). It also carries the escalation chain
(`escalation_chain`, one step per level walked — responder, ack
timeout, acked or missed, impact in effect when paged; see Escalation
chain). The score carries
the acking level's lateness (`ack_late_min`, 0 for an on-time ack) and
the partial credit it kept (`ack_credit`, 1.0 on time). The score also
carries the effective mitigate and resolve delays
(`mitigate_delay_min`, `resolve_delay_min`, `null` when the incident
was never mitigated or resolved), which vary with `--seed`. The score
also carries the error-budget burn (see Error budget): the service's
SLO target (`slo_percent`), the downtime in minutes from declaration
to mitigated (`downtime_min`), and the share of the monthly error
budget that downtime burned (`error_budget_burn_pct`, over 100 when
the incident alone spent the whole month's budget). Unreached milestones
serialize as `null` (for example, an incident nobody acks has
`"time_to_ack_min": null` and `"points": 0`). The top-level `seed` records
the `--seed` value used for the run, or `null` for an unseeded run, and the
top-level `jitter` records the `--jitter` range as `[lo, hi]`, or `null`
for an unseeded run. The top-level `difficulty` records the difficulty
the run was played at (`easy`, `normal` or `hard`; see below), and the
top-level `rota_week` records the rota week the run was played for,
or `null` when no rota file was used (see On-call rota). The top-level
`regions` lists the regions the scenario's remediation must reach
(empty when the scenario has none), `verify_delay_min_by_region`
maps each of those regions to the minutes verifying the fix there
cost (the scenario's own per-region cost, or the 3m default where
it gives none), `purge_verification` records the
mode the run was played with (`off` or `per-region`, see Per-region
purge verification), and the score carries `verify_delay_min` — the
minutes the verification cost, part of `mitigate_delay_min`, or `0`
when verification was off.

A batch run (`--seeds`, below) prints a different JSON shape: `seeds`
(the seed list), `jitter`, `difficulty`, the shared `incident` and
`policy`, every run in full under `runs` (each one a single-run result
as above), and `score_distribution` with the mean, min, max and median
points plus a `per_seed` list of `{"seed": N, "points": P}` entries.

A shift run (`shift --json`, see Shifts) prints a third shape: a
`shift` summary (`slo_percent`, `budget_minutes`, `budget_exhausted`,
`total_burn_pct`, `shift_points`, one `incidents` entry per incident
that ran with its scenario, points, downtime, burn against the shared
budget and cumulative burn, plus `skipped`, `difficulty`, `seed`,
`jitter` and `rota_week`), the shared `policy`, and every incident's
full run under `runs` (each one a single-run result as above, with
its own SLO burn in its own score — the shared-budget burn lives
only in the `shift` summary).

## Shifts

A shift runs several incidents back-to-back against one shared error
budget, instead of each incident's own SLO: `shift disk-full
latency-spike` plays the two incidents in order, and the burn
accumulates — the second incident starts with whatever budget the
first one left. The shared SLO comes from `--slo` (a number from 90
up to but not including 100), or from the first scenario's SLO when
no `--slo` is given; the shift fails when no scenario carries an SLO.
When the cumulative burn reaches 100% the budget is exhausted and
the shift ends early: the remaining incidents are skipped, and the
shift score counts them as 0, so a shift that spends its whole
month's budget part-way through scores down for the incidents it
never got to run. The shift score is the mean points over every
scheduled incident. Each incident is simulated exactly as `run`
would simulate it — same policy, difficulty, seed and rota, with
`--seed N` giving incident `i` the seed `N+i` so the shift replays
exactly — and `replay`, `debrief`, `compare` and `stats` all accept
a saved shift file: `replay` re-prints the shift summary, `debrief`
writes a shift postmortem (per-incident rows plus shift-level
findings about the budget), `compare` diffs two shifts (shift points,
total burn, incidents ran, whether each ran out of budget, and a
per-incident points table for the scenarios both ran; a shift and a
single run cannot be compared), and `stats` aggregates each incident
in a shift as one run, saying how many of its files were shifts.
`postmortem` and `bundle` accept shift files too: `postmortem`
renders the shift postmortem — the shift summary, one row per
incident that ran and one per skipped incident, the shift-level
findings and action items, then one section per incident that ran
with that incident's own debrief findings — as HTML or PDF, and
`bundle` packages the shift JSON with that HTML postmortem and a
manifest carrying the shift's score, total burn and the incidents
that ran and were skipped, validated the same way a run bundle is.

## Replay

`replay <path>` reads a JSON file saved from `run --json` and re-prints
the timeline and score in the same human-readable format `run` uses, so
you can review a past incident without re-running it:

```sh
python3 -m incident_lab run dns-outage --json > dns-outage.json
python3 -m incident_lab replay dns-outage.json
```

A missing file, bad JSON, or a file that is not a saved run fails with
exit code 2 and an error message.

## Debrief

`debrief <path>` reads a JSON file saved from `run --json` and writes
the postmortem for the incident as Markdown: a summary (score and
grade — A at 90, B at 75, C at 50, else D — plus time-to-ack,
time-to-mitigate and time-to-resolve), the timeline, what went well,
what went badly, and action items. Every finding is derived from the
run itself, never invented: a missed page names the responder and
becomes an action to check their paging delivery, a late ack names the
lateness and the credit it kept, and slow mitigation becomes an action
to write or rehearse a runbook. An incident nobody acked lists every
missed level and adds a fallback-page action. Action items carry an
owner — the responder whose page was missed or late, or the on-call
lead for the systemic ones. With `--json` the same postmortem prints
as JSON instead of Markdown.

```sh
python3 -m incident_lab run latency-spike --json > latency-spike.json
python3 -m incident_lab debrief latency-spike.json
```

## HTML postmortem

`postmortem <path>` renders the same debrief as a self-contained HTML
page — inline CSS, no JavaScript, no external resources — so it can be
opened anywhere, attached to a ticket, or pasted into a wiki. It
carries the score and grade, the timeline, what went well and badly,
and action items with owners, plus two things the Markdown debrief does
not show: a per-responder timings table built from the escalation chain
(when each level was paged, when they acked or missed, how late they
were, and the impact in effect when they were paged), and the hints the
run used, with what each one cost. A saved `what-if --json` file renders
its replay with a provenance box naming the overrides, the points delta
against the base run, and the base run's score, so a hypothetical replay
never passes as a run that happened. A saved `shift --json` file renders
the shift postmortem instead: the shift summary, one row per incident
that ran and one per skipped incident, the shift-level findings and
action items, then one section per incident that ran with that
incident's own debrief findings. With `--out PATH` the HTML is
written to a file instead of printed; without it, it prints to stdout.
Every string from the run is escaped, so scenario text can never break
out of the page. A missing file, bad JSON, or a file that is not a saved
run fails with exit code 2 and an error message.

```sh
python3 -m incident_lab run latency-spike --json > latency-spike.json
python3 -m incident_lab postmortem latency-spike.json --out postmortem.html
python3 -m incident_lab what-if latency-spike.json --ack-timeout 5 --json > latency-spike-whatif.json
python3 -m incident_lab postmortem latency-spike-whatif.json
```

## PDF postmortem

`postmortem <path> --format pdf --out file.pdf` renders the same
postmortem as a readable multi-page PDF — scenario, score, timeline,
per-responder timings, hints with cost, findings and action items,
plus the what-if provenance box for a saved `what-if --json` file —
so it can be attached to a ticket or filed where HTML is not wanted.
A saved `shift --json` file renders the shift postmortem as a PDF
instead, with the same sections the HTML shift postmortem carries.
The writer is hand-rolled and standard library only (Letter pages,
Helvetica, no embedded fonts, no new dependency); text is wrapped
to the page width and flows across pages, each page footered with
the generator and the page number. A PDF is binary, so `--out` is
required — `--format pdf` without it fails with exit code 2, as does
a missing file, bad JSON, or a file that is not a saved run. Text
outside Latin-1 is folded to ASCII lookalikes (an em dash becomes
`-`), and parentheses and backslashes in scenario text are escaped,
so run text can never break the file.

```sh
python3 -m incident_lab run latency-spike --json > latency-spike.json
python3 -m incident_lab postmortem latency-spike.json --format pdf --out postmortem.pdf
```

## Postmortem bundle

`bundle <run.json>` packages a saved run into one shareable zip so
the run can be sent to someone else and re-imported: `run.json` (the
saved run, verbatim), `postmortem.html` (the HTML postmortem), and
`manifest.json` (incident-lab version, incident and score, seed and
difficulty, what-if overrides and points delta when the source is a
what-if replay, plus a SHA-256 hash and size for every other member).
A what-if file bundles its replay as `run.json` and its base run as
`base-run.json`, so the comparison stays replayable. The bundle is
validated as it is created — the written zip is re-opened, every hash
is re-checked, and `run.json` is loaded back through `replay` to
prove it re-imports — and a bundle that fails validation is deleted,
never left behind. `bundle --check <bundle.zip>` runs the same
validation on a bundle someone shared. After unzipping, the run is a
plain saved run, so `replay`, `debrief` and `postmortem` all work on
it. With `--out PATH` the zip is written there instead of
`<run>-bundle.zip`; a missing file, bad JSON, or a file that is not a
saved run fails with exit code 2 and an error message.

```sh
python3 -m incident_lab run latency-spike --json > latency-spike.json
python3 -m incident_lab bundle latency-spike.json
python3 -m incident_lab bundle --check latency-spike-bundle.zip
unzip latency-spike-bundle.zip -d shared-run
python3 -m incident_lab replay shared-run/run.json
python3 -m incident_lab shift disk-full latency-spike --json > shift.json
python3 -m incident_lab bundle shift.json
python3 -m incident_lab bundle --check shift-bundle.zip
```

A shift bundle carries the same three members — `run.json` (the
shift JSON, verbatim), `postmortem.html` (the shift HTML postmortem)
and `manifest.json` — with the manifest holding the shift's points
and grade, total burn, and the incidents that ran and were skipped
instead of one incident's score; validation re-loads `run.json` as
a shift and checks the postmortem covers every incident in it.

## Compare

`compare <run-a.json> <run-b.json>` diffs two saved `run --json` runs
side by side: a score table with the delta on each metric (points,
time-to-ack, time-to-mitigate, time-to-resolve, escalations, lateness,
ack credit) and a timeline diff — the events both runs share, with
how each event's time shifted, plus the events only one run has. With
`--json` the same comparison prints as JSON instead. A comparison is
most useful for two runs of the same scenario (for example, two seeds,
or the same incident before and after a policy change); comparing
different scenarios still works, but the report says plainly that the
scores are not directly comparable, and a different policy is flagged
the same way. A milestone one run never reached (nobody acked, never
mitigated) shows as `-` with no delta.

Either side may also be a saved `what-if --json` file: the comparison
then uses the what-if replay and says so plainly, with the overrides
that produced it and how many points the replay gained or lost
against its base run — so comparing a base run against its own
what-if shows exactly what the override was worth, and comparing two
what-if replays shows which override helped more. With `--json` each
side carries a `what_if` entry (`null` for a real run, or the
overrides, points delta and base score for a replay).

```sh
python3 -m incident_lab run disk-full --seed 1 --json > run-seed-1.json
python3 -m incident_lab run disk-full --seed 7 --json > run-seed-7.json
python3 -m incident_lab compare run-seed-1.json run-seed-7.json
```

A missing file, bad JSON, or a file that is not a saved run fails with
exit code 2 and an error message.

## What-if replay

`what-if <path> --ack-timeout N | --ack-timeouts ... | --difficulty X |
--policy NAME | --verify-purge MODE` replays a saved `run --json` run with overridden
parameters and shows how the score and grade would have changed —
what if the primary had had 10 minutes to ack, or the same incident
had been played on hard, or under the standard policy instead of
fast, or with the purge verified in every region before the incident
was declared mitigated? The original run file is never modified; the what-if result
lives only in the output.

`--policy` swaps in a different named escalation policy (built-in, or
from `--policy-file`, the same way `run` loads one; a file policy
with the same name as a built-in one wins, and a file with exactly
one policy needs no `--policy`). The new policy's timeouts are scaled
to the original run's difficulty, so the replay stays at the
difficulty the run was played at unless `--difficulty` is also given.
Behaviour is replayed by chain position — a miss stays a miss — so
if the new chain is shorter than the level that acked, nobody acks.
An unknown policy name fails with exit code 2 and an error message.

The replay rebuilds the incident's actual behaviour from the saved
run: the acking responder's delay is the time-to-ack minus the
timeouts of the levels that missed before it (a miss stays a miss —
a timeout only decides how long the page waits, never whether the
responder acks), and the mitigate and resolve delays are the gaps
between the saved milestones. The recorded delays are replayed
exactly as they happened, so a seeded run's jitter is already baked
in and is not drawn again — with no overrides the what-if reproduces
the original run exactly. The original run's hints are kept, at the
same cost.

`--difficulty` scales the recorded ack timeouts relative to the
original run's difficulty (the saved timeouts already carry the
original difficulty's scaling) and scores against the new
difficulty's targets, so a normal run replayed on hard escalates
faster and is judged against the hard graces. An explicit
`--ack-timeout` or `--ack-timeouts` still wins for the timeouts it
sets, exactly as in `run`. At least one override is required; with
`--json` the output carries both runs in full, the overrides, the
points delta and both grades.

```sh
python3 -m incident_lab run disk-full --policy fast --json > disk-full.json
python3 -m incident_lab what-if disk-full.json --ack-timeout 5
python3 -m incident_lab what-if disk-full.json --difficulty hard --json
python3 -m incident_lab what-if disk-full.json --policy standard
```

Example: `disk-full` on the fast policy scores 48 (grade D) because
the primary's 3m ack is 1m late against the 2m timeout and the late-ack
credit halves the score. Replayed with 5m timeouts it scores 96
(grade A) — the same incident, the same responder, just a policy that
gives them time to answer. Replayed under the standard policy it
scores 96 too: the same ack is on time against the standard 5m
timeout.

## Per-region purge verification

Some remediations only count when they land everywhere: a CDN purge
that reached one region leaves the others serving stale assets, a
fraud-rules rollback that reached one region leaves the others
declining payments, a key rollback that reached some workers leaves
the rest unable to decrypt. Those scenarios carry `regions` — the
regions the fix must reach (`cdn-purge-failure` has four: us-east,
us-west, eu-west, ap-southeast; `fraud-rules-misfire` and
`key-rotation` have three each) — and `run` / `drill` / `shift` take
`--verify-purge per-region` to verify the fix in every region before
the incident is declared mitigated: one check per region, at that
region's own cost, recorded in the timeline as a `verified` event per
region. Verifying is not the same price everywhere: a scenario can
give a region its own cost with `verify_delay_min_by_region` — a far
or slow region costs more to confirm than a near one — and a region
with no cost of its own costs the 3m default. `fraud-rules-misfire`
is the example: a test payment clears in 2m in us-east and us-west,
but takes 5m in eu-west, where the test card must clear 3-D Secure
with a European issuer, so its checks land at 9m, 11m and 16m for a
9m total. `key-rotation` prices its regions the same way: a
saved-card test payment decrypts in 2m in us-east, 4m in us-west and
8m in eu-west, where workers cache the key version longest, so its
checks land at 7m, 11m and 19m for a 14m total — 5m more than the 3m
default, and the verified run scores 27/100 where the default-cost
run scored 28. `cdn-purge-failure` prices its regions the same way:
a cold edge node fetches the new asset in 2m in us-east, 4m in
us-west, 6m in eu-west and 8m in ap-southeast, where the cold edge
node has to pull the new asset across the Pacific before the check
can confirm it, so its checks land at 10m, 14m, 20m and 28m for a
20m total — 8m more than the 3m default, and the verified run scores
30/100 where the default-cost run scored 32. `retry-storm` prices its
regions the same way: a test push clears in 2m in us-east, 5m in
us-west and 8m in eu-west, where the provider's European gateway is
still draining the retry backlog before it accepts a fresh test push,
so its checks land at 5m, 10m and 18m for a 15m total — 6m more than
the 3m default, and the verified run on the fast policy scores 43/100
where the default-cost run scored 44. `config-push` prices its
regions the same way: the edge-config agents pull the new config in
2m in us-east, where the config service lives, 4m in us-west and 7m
in eu-west, where the agents poll on a slower schedule and hold the
bad traffic split in cache longest, so its checks land at 15m, 19m
and 26m for a 13m total — 4m more than the 3m default, and the
verified run scores 23/100 where the default-cost run scored 24. `disk-full` prices its
regions the same way: the storage team confirms the reclaimed volume in
3m in us-east, where the fleet is smallest, 5m in us-west and 9m
in eu-west, where the fleet is largest and the team confirms each
host's volume before signing off, so its checks land at 6m, 11m
and 20m for a 17m total — 8m more than the 3m default, and the
verified run scores 88/100 where the default-cost run scored 92. `db-failover` prices its
regions the same way: the storage team confirms the reclaimed volume in
3m in us-east, where the fleet is smallest, 5m in us-west and 9m
in eu-west, where the fleet is largest and the team confirms each
host's volume before signing off, so its checks land at 25m, 30m
and 39m for a 17m total — 8m more than the 3m default, and the
verified run scores 17/100 where the default-cost run scored 20. `network-partition` prices its
regions the same way: a test checkout completes in 2m in us-east, where traffic already routes, 6m in
us-west, across the healed link, and 9m in eu-west, where the partition spans the most AZs and a clean
checkout takes longest to confirm, so its checks land at 20m, 26m
and 35m for a 17m total — 8m more than the 3m default, and the
verified run scores 25/100 where the default-cost run scored 29. `poison-pill` prices its
regions the same way: a test billing event processes cleanly in 2m in us-east, 4m in us-west and 8m
in eu-west, where the bad deploy rolled out widest and the most consumers have to be confirmed clear
of the bad offset, so its checks land at 11m, 15m and 23m for a 14m total — 5m more than the 3m
default, and the verified run scores 52/100 where the default-cost run scored 55. `dns-outage` prices its
regions the same way: a test lookup resolves in 2m in us-east, where the backup provider's nameservers
answer fastest, 5m in us-west and 8m in eu-west, where resolvers hold the old SERVFAIL longest on their
TTLs, so its checks land at 10m, 15m and 23m for a 15m total — 6m more than the 3m default, and the
verified run scores 58/100 where the default-cost run scored 61. `cache-poisoning` prices its
regions the same way: a test request returns fresh prices in 4m in us-east, 6m in us-west and 9m in
eu-west, where edge caches hold the poisoned entries longest on their TTLs, so its checks land at
16m, 22m and 31m for a 19m total — 10m more than the 3m default, and the verified run scores 33/100
where the default-cost run scored 36. `webhook-outage` prices its
regions the same way: a test webhook delivers in 3m in us-east, where the provider's gateway recovers
first and the queue is shallowest, 5m in us-west, where the backlog of queued events has to drain before
a fresh test delivery is accepted, and 8m in eu-west, where the provider's EU endpoint comes back last
and each queued payload has to be re-signed before it can be delivered, so its checks land at 14m, 19m
and 27m for a 16m total — 7m more than the 3m default, and the verified run scores 45/100 where the
default-cost run scored 47. `feature-flag-misfire` prices its regions the same way: the flag evaluation
cache holds the bad value on its TTL, so a test checkout clears in 3m in us-east, 5m in us-west, 7m in
eu-west and 10m in ap-southeast, where the cache holds the flag longest before it re-evaluates, so its
checks land at 12m, 17m, 24m and 34m for a 25m total — 13m more than the 3m default, and the verified
run scores 57/100 where the default-cost run scored 63. `payment-processor-outage` prices its regions the same way: a test charge clears in 3m in us-east, 6m in us-west and 9m in eu-west, where the secondary processor's EU endpoint settles slowest, so its checks land at 15m, 21m and 30m for an 18m total — 9m more than the 3m default, and the verified run scores 34/100 where the default-cost run scored 37. `vault-outage` prices its regions the same way: a test secret fetches in 2m in us-east, 5m in us-west and 9m in eu-west, where the replica lags the primary longest, so its checks land at 14m, 19m and 28m for a 16m total — 7m more than the 3m default, and the verified run on the fast policy scores 17/100 where the default-cost run scored 18. `schema-migration` prices its regions the same way: a test order writes in 3m in us-east, 6m in us-west and 8m in eu-west, where the replica applies the rollback slowest, so its checks land at 13m, 19m and 27m for a 17m total — 8m more than the 3m default, and the verified run on the sev1 policy scores 32/100 where the default-cost run scored 35. `email-provider-outage` prices its regions the same way: a test email delivers in 3m in us-east, 5m in us-west and 8m in eu-west, where the relay re-authenticates every queued message before it sends, so its checks land at 24m, 29m and 37m for a 16m total — 7m more than the 3m default, and the verified run on the sev1 policy scores 16/100 where the default-cost run scored 19. The verification time is part of the mitigate delay, so the
score, the downtime and the error-budget burn all move with it, and
it is also recorded on its own in `run --json` (`score.verify_delay_min`,
plus the per-region costs in top-level `verify_delay_min_by_region`).

`what-if` takes the same `--verify-purge` as an override, so a saved
run can be replayed with verification on or off: `cdn-purge-failure`
scores 34/100 unverified and 30/100 verified per region — the 20m of
checks push mitigation from 38m to 58m and the burn from 88.0% to
134.3% — and the replay shows exactly what the certainty cost.
`waf-rules-block` is the scenario where verification costs a whole
grade: it scores 100/100 unverified (mitigates in 15m, inside the
grace) and 89/100 verified per region — the 14m ap-southeast check
pushes mitigation to 37m, past the grace, and the grade drops from
A to B.
`debrief` flags the difference both ways: a verified run is credited
with confirming every region, and an unverified run of a scenario
with regions gets an action item to verify per region before the
next mitigation is declared. `compare` diffs the verify delay and
says when the two runs verified differently, `stats` counts the
verified runs and their mean verify delay, and `postmortem` and
`bundle` carry the verification in the summary and the manifest.
`--verify-purge per-region` on a scenario with no regions fails with
exit code 2, as does a what-if replay asking for verification of a
run whose scenario has none; a seeded run's verification time is
never jittered, so the same seed replays the same run exactly.
Scenario files can set their own `regions` (a list of non-empty
strings, no repeats) and their own per-region verification costs
(`verify_delay_min_by_region`, a mapping from a region in `regions`
to a positive integer number of minutes; a region left out costs the
3m default, and a cost for a region the scenario does not list is
rejected); `template` prints them.

## Stats

`stats <run.json>...` aggregates any number of saved `run --json` runs
into a summary: the score spread (mean, median, min, max), the mean
time-to-ack, time-to-mitigate and time-to-resolve over the runs that
reached each milestone, how many runs were acked and resolved, total
and per-run escalations, total hints used, and the grade counts
(A at 90, B at 75, C at 50, else D). With `--json` the same summary
prints as JSON instead, including one row per run. Runs spanning
several scenarios are still aggregated, but the report says plainly
that the averages mix different incidents, and it breaks the runs down
by scenario with a per-scenario mean score.

A saved `what-if --json` file may be passed too: it is aggregated as
its replayed run, and it is flagged as a what-if — the report counts
how many of the runs are hypothetical replays rather than runs that
happened, and each what-if row in `--json` carries its overrides, its
points delta against its base run, and the base run's score — so a
what-if never slips silently into an average of real runs.

```sh
python3 -m incident_lab run disk-full --seed 1 --json > run-seed-1.json
python3 -m incident_lab run disk-full --seed 7 --json > run-seed-7.json
python3 -m incident_lab stats run-seed-1.json run-seed-7.json
```

A missing file, bad JSON, or a file that is not a saved run fails with
exit code 2 and an error message. A batch file from `run --seeds --json`
is not a single run, so it is rejected the same way; pass the runs
one by one instead.

## Incident templates

`template <scenario>` prints a scenario as a shareable JSON template —
the same shape a scenario file uses — so you can save it, edit it, and
hand it to someone else:

```sh
python3 -m incident_lab template disk-full > my-disk-full.json
```

`run <name> --scenario-file <path>` loads named scenarios from a JSON
file, the same way `--policy-file` loads policies. A file scenario with
the same name as a built-in one wins. The file holds a `"scenarios"`
mapping, each entry with `service`, `title`, `severity` (`low`,
`medium`, `high` or `critical`), `description`, `ack_delay_min` (a list
of minutes per escalation level, `null` where a responder never acks),
and `mitigate_delay_min` / `resolve_delay_min`. An entry can also carry
an optional `hints` list of known-good next actions, asked for with
`run --hints N` (see Hints), and an optional `impact_stages` list —
the impact in effect at each escalation count (stage 0 when the
incident is declared, stage 1 after the first missed level, and so
on), so a SEV-1 that nobody acks quickly gets worse while the chain
walks (see Escalation chain):

```json
{"scenarios": {"cache-down": {
  "service": "sessions-cache",
  "title": "Cache cluster unreachable",
  "severity": "high",
  "description": "The sessions cache stopped accepting writes.",
  "ack_delay_min": [2, null, null],
  "mitigate_delay_min": 15,
  "resolve_delay_min": 10
}}}
```

See `examples/custom-scenario.json`. An entry can also carry an
optional `regions` list — the regions the remediation must reach,
so `--verify-purge per-region` can confirm the fix in each one
before the incident is declared mitigated (see Per-region purge
verification). It can also carry an optional
`verify_delay_min_by_region` mapping from a region in `regions` to
the minutes verifying the fix there costs (a region left out costs
the 3m default). A missing file, bad JSON, or an invalid scenario
fails the run with exit code 2 and an error message.

## Scenarios

| name | service | severity | SLO | what happens |
| ---- | ------- | -------- | --- | ------------ |
| disk-full | payments-db | high | 99.9% | primary acks in 3m, mitigates in 20m |
| latency-spike | checkout-api | critical | 99.95% | primary misses the page, secondary acks in 4m, verifying p99 is back under the threshold costs 3m/6m/10m by region |
| cert-expiry | edge-tls | high | 99.9% | primary acks in 2m, quick fix, verifying the renewed cert is serving costs 2m/4m/7m by region |
| deploy-regression | search-api | critical | 99.9% | primary and secondary miss, manager acks in 6m, verifying the rollback took costs 3m/5m/8m by region |
| queue-backlog | orders-queue | high | 99.5% | primary acks in 4m, scales consumers to drain backlog, verifying the lag is actually falling costs 3m/6m/9m by region |
| dns-outage | edge-dns | critical | 99.99% | primary misses the page, secondary acks in 3m, fails over, verifying the failover costs 2m/5m/8m by region |
| payments-outage | payments-api | critical | 99.9% | SEV-1: on-call and senior miss, incident commander acks in 4m; impact grows while paging; verifying a test payment clears costs 4m/7m/11m by region |
| sso-outage | identity-sso | critical | 99.95% | SSO logins failing, pages go to a stale rotation, nobody acks; impact grows while paging; verifying a test login clears costs 3m/5m/8m by region, reached through a drill since a run never acks |
| config-push | edge-config | critical | 99.9% | bad config push routes checkout to a dead pool, primary misses, secondary acks 3m late |
| db-failover | orders-db | critical | 99.95% | primary database down, primary and secondary miss, manager acks 2m late and fails over to the replica |
| network-partition | checkout-mesh | critical | 99.9% | datacenter link drops, primary and secondary miss (paging tooling on the unreachable side), manager acks on time and fails traffic over to one datacenter, verifying the failover costs 2m/6m/9m by region |
| poison-pill | billing-queue | high | 99.5% | one malformed billing event crash-loops the consumers, primary misses (alert storm buries the page), secondary acks in 4m and dead-letters the bad message, verifying the queue is draining costs 2m/4m/8m by region |
| cdn-purge-failure | edge-cdn | high | 99.9% | CDN purge silently fails, stale assets keep serving, primary acks 3m late (purge dashboard says purged) |
| fraud-rules-misfire | payments-fraud | critical | 99.95% | fraud-rules update declines every legitimate payment, primary misses, secondary acks in 2m on the fast policy |
| key-rotation | payments-tokens | critical | 99.95% | KMS key rotation retires the old key before it propagates, saved-card decryption breaks, on-call acks 2m late on the sev1 policy, verifying the rollback costs 2m/4m/8m by region |
| retry-storm | notifications-push | critical | 99.95% | bad deploy drops retry backoff, retry loop floods the push provider, provider rate-limits the account, primary acks 1m late on the fast policy, verifying a test push delivers costs 2m/5m/8m by region |
| waf-rules-block | edge-waf | critical | 99.9% | WAF rules update blocks legitimate checkout traffic, primary acks in 2m on time, verifying the rollback in ap-southeast takes 14m and costs a grade |
| cache-poisoning | storefront-cache | critical | 99.9% | bad deploy writes cache entries that collide across stores, primary misses, secondary acks 2m late, verifying fresh prices costs 4m/6m/9m by region |
| webhook-outage | webhooks-outbound | critical | 99.9% | webhook provider down, deliveries fail and queue, primary misses, secondary acks 1m late, verifying a test delivery costs 3m/5m/8m by region |
| feature-flag-misfire | checkout-flags | critical | 99.9% | flag rollout enables unfinished checkout for everyone, primary misses, secondary acks on time in 4m, verifying the flag is off costs 3m/5m/7m/10m by region |
| payment-processor-outage | checkout-payments | critical | 99.9% | card processor down, checkout cannot take payments, primary misses, secondary acks 2m late and fails over to a secondary processor, verifying a test charge clears costs 3m/6m/9m by region |
| vault-outage | secrets-vault | critical | 99.9% | secrets manager down, services cannot fetch secrets, primary and secondary miss, manager acks 3m late on the fast policy, verifying a test secret fetches costs 2m/5m/9m by region |
| schema-migration | orders-api | critical | 99.9% | schema migration takes an exclusive lock on the orders table, writes time out, primary misses, senior acks 2m late on the sev1 policy, verifying a test order writes costs 3m/6m/8m by region |
| email-provider-outage | comms-email | critical | 99.9% | transactional email provider down, mail never sends, on-call and senior miss, incident commander acks 3m late on the sev1 policy, verifying a test email delivers costs 3m/5m/8m by region |
| clock-skew | checkout-api | critical | 99.9% | NTP daemon dies, fleet clocks drift minutes apart, leases expire early and leader election flaps, primary misses, senior acks 4m late on the sev1 policy, verifying the clocks agree costs 4m/6m/9m by region |
| search-index-corruption | search-index | critical | 99.9% | bad deploy and disk fault corrupt the search index, queries return stale or wrong results, primary misses, senior acks 2m late on the sev1 policy, verifying known queries costs 5m/7m/10m by region |
| object-storage-outage | media-store | critical | 99.9% | bad gateway deploy corrupts the metadata index, images 404 and uploads 500, primary acks on time in 3m, verifying known objects costs 4m/6m/9m by region |
| container-registry-outage | image-registry | critical | 99.9% | registry stops serving image pulls, deploys and rollbacks block, nodes cannot restart, primary acks on time in 4m, verifying a known image pulls and starts costs 3m/6m/11m by region |
| kafka-outage | orders-events | critical | 99.9% | broker cluster loses quorum, producers cannot publish and consumers stall, orders placed but invisible downstream, primary acks on time in 3m, verifying a test event publishes and is consumed costs 2m/5m/9m by region |
| kubernetes-control-plane-outage | kubernetes-control-plane | critical | 99.9% | control plane down, kubectl commands fail and rollouts stick, running workloads keep serving, primary acks on time in 3m, verifying a test deploy rolls out and scales costs 3m/6m/10m by region |
| load-balancer-ingress-outage | edge-ingress | critical | 99.9% | bad ingress config deploy sends external traffic to a dead pool, every request 502s at the edge while services stay healthy, primary acks on time in 3m, verifying a staged test request through the load balancer costs 3m/7m/11m by region |
| cicd-pipeline-outage | ci-cd-pipeline | critical | 99.9% | runner-fleet upgrade takes CI/CD offline, builds queue and deploys block, rollbacks unavailable, primary acks on time in 3m, verifying a test pipeline runs green costs 4m/6m/10m by region |
| observability-outage | telemetry-pipeline | critical | 99.9% | metrics/logs pipeline down, no alerts fire, primary never paged, secondary acks 1m late, verifying a test metric lands costs 3m/6m/10m by region |
| backup-restore-failure | data-backups | critical | 99.9% | nightly backups silently failed for six days, restore from a stale snapshot plus WAL replay, primary acks 1m late, verifying a restored order reads back costs 4m/7m/10m by region |
| connection-pool-exhaustion | checkout-db | critical | 99.9% | slow reporting query holds checkout's DB connections until the pool drains, primary acks on time in 4m, verifying a test checkout completes costs 3m/5m/9m by region |
| memory-leak | recommendations-api | critical | 99.9% | new deploy leaks memory on every request, pods OOM-kill and loop through restarts, primary acks on time in 3m, watching memory stay flat costs 4m/6m/10m by region |
| cold-cache-stampede | catalog-api | critical | 99.9% | cache fleet restart leaves every node cold at once, thundering herd saturates the origin, primary acks on time in 3m, confirming the hit rate recovered costs 3m/6m/9m by region |
| runaway-autoscaler | checkout-api | critical | 99.9% | bad deploy puts a hot loop in the request path, autoscaler scales on CPU and feeds itself, fleet outgrows the cluster, primary acks on time in 3m, confirming the replica count stabilised costs 4m/7m/10m by region |
| third-party-api-quota-outage | checkout-tax | critical | 99.9% | the month's tax-API quota is gone, every tax lookup 429s and no order can complete, primary acks on time in 3m, confirming a test order prices tax correctly costs 3m/5m/9m by region |
| session-store-outage | auth-sessions | critical | 99.9% | session store primary dies, the replica that takes over is hours behind on replication, all users logged out at once and the re-login stampede keeps logins failing, primary acks on time in 4m, confirming a test login succeeds and the session survives a refresh costs 3m/4m/8m by region |
| rate-limiter-misfire | checkout-gateway | critical | 99.9% | a config change drops the gateway's checkout rate limit from 1000 to 10 requests a minute, every checkout past the tenth answers 429 and no order can complete, primary acks on time in 3m, confirming a test checkout clears costs 3m/5m/8m by region |
| cloud-region-outage | checkout-platform | critical | 99.9% | the cloud provider's us-east region goes dark, every service hosted there down at once, the primary's page never arrives, secondary acks on time in 4m, confirming a test checkout completes through the failover costs 4m/7m/10m by region |
| billing-cron-silent-failure | billing-platform | high | 99.9% | the nightly billing cron exits 0 and issues zero invoices, pointed at a read replica with no due invoices, nobody knows until finance notices, primary acks on time in 3m, confirming an invoice is issued costs 3m/6m/9m by region |
| etl-schema-drift-silent-drop | data-platform | high | 99.9% | a source schema change renames a field and the ETL job's strict filter drops every event carrying it, the warehouse goes stale while the job stays green, primary acks on time in 4m, confirming a fresh row has landed costs 5m/8m/11m by region |
| etl-replay-double-count | data-platform | high | 99.9% | a broker rebalance resets the consumer offset twelve hours back and the load replays a day of already-loaded events with no dedup key, order counts and revenue double while the job stays green, primary acks on time in 3m, confirming exactly-once counts costs 4m/7m/10m by region |
| etl-watermark-stuck-late-drop | data-platform | high | 99.9% | a stalled source partition freezes the streaming ETL job's event-time watermark, so every event after it is silently dropped as too late while the job stays green, primary acks on time in 5m, confirming a fresh row has landed costs 6m/9m/12m by region |
| object-storage-lifecycle-purge | object-storage | high | 99.9% | a lifecycle rule's prefix is edited to prod/ and the nightly sweep deletes live production objects while the storage API keeps answering 200, primary acks on time in 4m, confirming a restored object downloads costs 5m/9m/13m by region |
| bgp-route-leak | edge-routing | critical | 99.95% | a bad BGP announcement pulls checkout traffic to a PoP with no checkout capacity and drops it while the service stays healthy, primary acks on time in 3m, confirming traffic lands on the right PoP costs 4m/7m/11m by region |
| replica-lag-stale-reads | orders-db-replica | high | 99.9% | a long-running analytics query blocks replication apply on the orders read replica, it falls behind while still answering every read and customers see paid orders stuck on processing, primary acks on time in 4m, confirming a canary write is readable on the replica costs 5m/8m/12m by region |
| grpc-deadline-cascade | checkout-grpc | high | 99.9% | the checkout gateway propagates the caller's remaining deadline to every downstream gRPC hop, so one slow inventory lookup eats the whole budget and every checkout call fails with DEADLINE_EXCEEDED while each service looks healthy, primary acks on time in 3m, confirming a canary checkout completes inside its deadline costs 6m/9m/14m by region |
| dns-stale-record-migration | storefront-dns | high | 99.9% | a migration moves the storefront to a new origin but the old DNS record was published with a 24-hour TTL, so resolvers keep sending shoppers to the decommissioned origin while the new origin stays healthy, primary acks on time in 4m, confirming a lookup from a cold public resolver returns the new address costs 5m/9m/13m by region |
| webhook-retry-dedup-failure | webhooks-dispatch | high | 99.9% | a deploy changes the dispatcher retry path to skip the dedup-store lookup, so timed-out webhooks are redelivered as brand-new events and subscribers process each order-confirmed event two or three times, primary acks on time in 4m, confirming a test event is delivered exactly once costs 4m/8m/12m by region |
| dependency-release-breakage | checkout-deps | high | 99.9% | a patch release of the money library auto-merges and changes how decimal amounts serialize, so the payments API rejects every order with cents while whole-dollar orders go through, primary acks on time in 4m, confirming a test checkout with a cents amount completes costs 5m/9m/14m by region |
| dnssec-signature-expiry | storefront-dns | high | 99.9% | the zone signer stops re-signing after a key rotation leaves it pointing at a retired key, so validating resolvers return SERVFAIL while the site loads fine for everyone else, primary acks on time in 4m, confirming a lookup through a validating resolver succeeds costs 6m/10m/15m by region |
| db-lock-contention | checkout-db | high | 99.9% | a runaway analytics query holds an exclusive lock on the orders table, so checkout writes queue while reads stay fast, primary acks on time in 4m, confirming a test write lands costs 5m/9m/14m by region |
| model-serving-drift | recommendations-api | high | 99.9% | a retrained recommendations model ships with a training/serving skew, so it serves plausible but irrelevant recommendations while every health check stays green, primary acks on time in 4m, confirming a probe shopper gets relevant recommendations costs 6m/11m/16m by region |
| idempotency-key-collision | payments-idempotency | high | 99.9% | a deploy derives idempotency keys from shopper and cart total instead of from the order, so distinct orders share a key and the processor returns the first order's charge for the second, primary acks on time in 4m, confirming a probe order's charge lands as its own charge costs 4m/8m/13m by region |
| mtls-ca-bundle-lag | service-mesh | high | 99.9% | a rotation ships new mTLS client certificates but the CA bundle on the sidecars still trusts only the old CA, so every service-to-service handshake fails, primary acks on time in 4m, confirming a probe call between checkout and payments succeeds costs 5m/9m/14m by region |
| order-id-sequence-exhaustion | orders-db | high | 99.9% | a retry loop burns the 32-bit order-id sequence to the top of its range, so new orders cannot be inserted, primary acks on time in 4m, confirming a test order inserts and reads back costs 5m/9m/14m by region |
| spot-instance-reclamation | render-fleet | high | 99.9% | a spot-price spike reclaims the render fleet's spot instances, so queued jobs stall while the API and the region stay up, primary acks on time in 3m, confirming render throughput has recovered costs 6m/10m/16m by region |
| metrics-cardinality-explosion | telemetry-metrics | high | 99.9% | a deploy adds a user_id label to a checkout metric, so the series count explodes and the TSDB stops ingesting while every dashboard stays green, primary acks on time in 4m, confirming a canary metric lands and is queryable costs 5m/8m/13m by region |
| webhook-signature-failure | payments-webhooks | high | 99.9% | the payments provider rotates its webhook signing secret, so every inbound webhook fails verification and paid orders never confirm, primary acks on time in 4m, confirming a test webhook verifies costs 4m/7m/12m by region |
| db-split-brain | orders-db | critical | 99.9% | a failed failover promotes a stale replica while the old primary keeps accepting writes, so two primaries diverge and orders land on both sides, primary acks on time in 4m, confirming a canary write on the surviving primary is readable costs 5m/9m/13m by region |

## Escalation policy

The default policy (`standard`) is: primary, 5 minute ack timeout;
secondary, 5 minutes; manager, 10 minutes. Pick a different built-in
policy with `run <scenario> --policy <name>`:

| policy | level 1 | level 2 | level 3 | for |
| ------ | ------- | ------- | ------- | --- |
| standard | primary 5m | secondary 5m | manager 10m | the default chain |
| fast | primary 2m | secondary 2m | manager 5m | critical services where paging delay costs more than a hasty escalation |
| sev1 | on-call 3m | senior 5m | incident commander 10m | SEV-1 incidents: short timeouts, and the impact grows with every missed level |

Override the timeout for every level with `run <scenario> --ack-timeout <minutes>`.
`--ack-timeout` applies on top of whichever policy you picked.

Override timeouts per level with `run <scenario> --ack-timeouts <spec>...`,
either as a list in level order (`--ack-timeouts 120,300,600`) or by name
(`--ack-timeouts primary=120 L2=300`, naming a role or a 1-based level
number). Named overrides may cover any subset and leave the rest of the
policy alone; a positional list must cover every level. Values must be
positive integers in minutes, and a bad value, an unknown level, or the
wrong number of timeouts fails the run with exit code 2 and an error
message. `--ack-timeout` and `--ack-timeouts` cannot be combined. The
effective timeouts are printed in the run output and in the policy
section of `run --json`.

Define your own named policies in a JSON file and load them with
`run <scenario> --policy-file <path> --policy <name>`. A file policy with
the same name as a built-in one wins. If the file holds exactly one
policy, `--policy` is optional. See `examples/custom-policy.json`:

```json
{"policies": {"relaxed": {"levels": [
  {"name": "ana", "role": "primary", "ack_timeout_min": 10},
  {"name": "ben", "role": "secondary", "ack_timeout_min": 10},
  {"name": "carla", "role": "manager", "ack_timeout_min": 20}
]}}}
```

Levels are validated on load: each needs a non-empty `name` and `role`
and a positive integer `ack_timeout_min`, and a policy needs at least
one level. A missing file, bad JSON, or an invalid policy fails the run
with exit code 2 and an error message.

## On-call rota

In real life the person holding the pager changes every week, and the
simulator's fixed names (`ana`, `ben`, `carla`) are just one week's
rotation. A rota file maps each role to a weekly rotation list of
responder names, in rotation order — one name per week — and `run` /
`drill` page whoever is on call for that week:

```json
{"rota": {"primary": ["ana", "dave", "erin"],
          "secondary": ["ben", "fay"],
          "manager": ["carla"]}}
```

```sh
python3 -m incident_lab run disk-full --rota-file examples/rota.json
python3 -m incident_lab run disk-full --rota-file examples/rota.json --rota-week 1
printf 'ack 3\nmitigate 20\nresolve 12\n' | python3 -m incident_lab drill disk-full --rota-file examples/rota.json --rota-week 2
```

`--rota-week N` picks the name at position `N % len(names)` in each
role's list, so the pager moves to the next person each week and wraps
around at the end of the list: week 0 pages `ana`, week 1 pages `dave`,
week 2 pages `erin`, week 3 pages `ana` again. With no `--rota-week`
the run uses the current ISO calendar week, so the same command run
next week pages the next person on the rotation. A role the rota does
not cover keeps the policy's responder, and a rota entry for a role no
level uses changes nothing — only the names change, never the roles,
the order or the ack timeouts, so a rota run scores exactly like the
same run without one. The week is printed in the human-readable output
(`rota week: 1`) and recorded in the `run --json` output (top-level
`rota_week`, `null` without a rota file), and `replay` re-prints it
from a saved run. A `what-if` replay keeps the original run's rota
week when it keeps the original policy, and drops it when the policy
is swapped for a different one (whose responders are that policy's
own). A missing file, bad JSON, an empty rotation list, or a negative
week fails the run with exit code 2 and an error message, as does
`--rota-week` without `--rota-file`.

## Escalation chain

Every run records the escalation chain as it was actually walked, in
the `run --json` output as a top-level `escalation_chain` list — one
step per level paged, with the responder, the ack timeout, whether
they acked or missed, when they were paged and acked, and the impact
in effect when they were paged. The human-readable output prints the
same chain after the timeline. A scenario can carry `impact_stages`
(see Incident templates): the impact in effect at each escalation
count, so a SEV-1 that nobody acks quickly gets worse while the chain
walks — each missed page moves to the next stage, and the escalation
event in the timeline says so (`impact now: ...`). The built-in
`payments-outage` scenario is the SEV-1 for this: run it with the
`sev1` policy (on-call 3m, senior 5m, incident commander 10m), where
the on-call and the senior both miss and the incident commander acks
in 4m, while the impact grows from degraded checkout to checkout down
to payments fully down. It scores 40/100 on the `sev1` policy:
100 - 30 (two escalations) - 7 (12m to ack, past the 5m grace) -
23 (62m to mitigate, past the 15m grace, halved).

`replay` re-prints the chain from a saved run (runs saved before
0.26.0 have no chain and show none), `debrief` adds a finding and an
action item when the impact grew while paging, `compare` diffs the
two runs' chains when they differ, and `stats` records the impact
each run ended at and counts the runs whose impact grew. A `what-if`
replay keeps the original run's impact stages, so the replayed chain
shows the same growth; a drill records the chain the same way `run`
does, one step per level the operator actually decided on.

## Policy templates

`policy-template [name]` prints a built-in policy as a starter JSON
policy file — the same shape `--policy-file` loads — so you can save
it, edit it, and pass it back:

```sh
python3 -m incident_lab policy-template > my-policy.json
python3 -m incident_lab policy-template fast --out my-fast-policy.json
python3 -m incident_lab run disk-full --policy-file my-policy.json
```

With no name it templates the `standard` policy; `fast` templates the
tighter chain. `--out PATH` writes the file directly instead of
printing it. The template is validated through the same loader a
policy file goes through, so it always loads cleanly — what you edit
is up to you:

- **timeouts**: change any level's `ack_timeout_min`, or the
  responders' names and roles. The template's timeouts are the
  normal-difficulty values; `--difficulty` still scales them
  (×1.5 on easy, ×0.6 on hard), exactly as for a built-in policy.
- **escalation rules**: the level order is the escalation order —
  page the first level, wait out its timeout, escalate to the next.
  Add a level to page someone else before the manager, or drop one
  to shorten the chain (a policy needs at least one level).
- **name**: rename the policy in the file to whatever you want to
  call it, and pick it with `run --policy <name>` (or leave
  `--policy` off when the file holds exactly one policy).

An unknown policy name, or an unwritable `--out` path, fails with
exit code 2 and an error message. A file you edited into an invalid
shape fails the same way when a run loads it.

## Scoring

Points start at 100 and are subtracted:

- 15 points per escalation
- 1 point per minute of time-to-ack past the ack grace (5 minutes on
  normal; the difficulty sets it)
- 1 point per 2 minutes of time-to-mitigate past the mitigate grace
  (15 minutes on normal; the difficulty sets it)
- an incident nobody acks scores 0
- 5 points per hint asked for (`run --hints N`)

A late ack still counts, but it only keeps part of the score. The ack
credit is 1.0 up to the acking level's timeout, then decays linearly to
0.0 at twice the timeout, and the effective score is the base score
above scaled by that credit. The acking level's lateness
(`ack_late_min`) and credit (`ack_credit`) are shown in the run output
and in the score section of `run --json`.

Example: `disk-full` acks in 3m and mitigates in 23m with no escalations,
so 100 - 0 - (23-15)//2 = 96. On the `fast` policy the primary's 2m
timeout makes that a 1m-late ack, so the credit is 1 - 1/2 = 0.5 and the
effective score is 96 × 0.5 = 48.

## Error budget

Every scenario carries an SLO target (`slo_percent`, for example 99.9
for `payments-db`), and the run reports how much of the monthly error
budget the incident burned. The budget is the downtime the SLO allows
in a 30-day month — (100 - SLO)% of 43,200 minutes, so 99.9% allows
43.2m and 99.99% allows 4.32m — and the incident's downtime is the
minutes from declaration to mitigated. The burn is downtime / budget
as a percent, rounded to one decimal: `disk-full` is down 23m, so it
burns 53.2% of its 99.9% budget, while `payments-outage` on the `sev1`
policy is down 62m and burns 143.5% — one incident spending the whole
month's budget. The run output shows the downtime and the burn, and
the score section of `run --json` carries `slo_percent`,
`downtime_min` and `error_budget_burn_pct` (all `null` for a scenario
with no SLO, and `downtime_min` / `error_budget_burn_pct` `null` when
the incident was never mitigated). `debrief` flags a burn over 100%
as a finding with an action to review the SLO and the response,
`compare` diffs the burn between two runs, `stats` reports the mean
burn across runs, `what-if` recomputes it from the replayed delays,
and drills record it too. Scenario files can set their own
`slo_percent` (a number from 90 up to but not including 100);
`template` prints it, and a scenario without one reports no burn.

## Hints

`run <scenario> --hints N` asks for N hints during the run: the operator
is stuck while triaging and asks for help. Each hint is one of the
scenario's known-good next actions, drawn in order (the first hint is
the most useful thing to check first), and each one costs 5 points off
the final score, after the late-ack credit scaling, floored at 0. The
hints used are printed after the score, recorded in the `run --json`
output (a top-level `hints` list of `{"text", "cost_points"}` entries,
plus `score.hints_used` and `score.hint_cost_points`), and shown again
by `replay`. Asking for more hints than the scenario has fails the run
with exit code 2 and an error message, as does a negative count;
`--hints` cannot be combined with `--seeds`, since hints are asked for
during one run. Custom scenarios loaded with `--scenario-file` can
carry their own `hints` list; `template` prints a scenario's hints
with it.

```sh
python3 -m incident_lab run disk-full --hints 1
python3 -m incident_lab run disk-full --hints 2 --json
```

Example: `disk-full` with one hint scores 96 - 5 = 91, and the hint
("Check WAL archiving...") is printed with the run.

In a drill the same hints are available mid-drill, when you are
stuck: type `hint` at any prompt to ask for the scenario's next
known-good action, in order, continuing after any hints asked for
up front with `drill --hints N`. Each one costs the same 5 points,
is printed with the milestone that is next and what the scoring
rewards at this point, and is recorded in the drill's JSON exactly
like an up-front hint, so `replay`, `debrief`, `compare` and `stats`
all see it. When the scenario's hints run out, `hint` says so and
costs nothing.

## Interactive drills

`drill <scenario>` plays an incident step by step with you as the
responder, instead of playing the scenario's fixed behaviour the way
`run` does. At each page you decide when to ack (or let the timeout
lapse and escalate), then when to mitigate and resolve, one decision
per line:

```sh
$ python3 -m incident_lab drill disk-full
drill: Disk 97% full on payments-db [high]
service:  payments-db
policy:   standard (ana (primary) 5m, ben (secondary) 5m, carla (manager) 10m)
difficulty: normal
The primary database disk is 97% full and growing. WAL archiving stalled after a bad deploy.

[t=0m] paged ana (primary) — ack timeout 5m.
  ack in how many minutes?
  [ack N, wait] > ack 3
  ana acked at 3m. mitigate in how many minutes?
  [mitigate N] > mitigate 20
  mitigated at 23m. resolve in how many minutes?
  [resolve N] > resolve 12
```

The answers are:

- `ack N` — ack N minutes after the page (`ack` alone means now).
  A delay past the level's timeout is a late ack, with the same
  partial credit `run` gives (see Scoring).
- `wait` — let the timeout lapse and escalate to the next level (on
  the last level the incident goes unacked, exactly as in `run`).
- `mitigate N` / `resolve N` — minutes after the ack / mitigation
  (`mitigate` / `resolve` alone mean now).
- `hint` — ask for the scenario's next known-good action when stuck
  (5 points, like `run --hints`): the hint is printed with the
  milestone that is next and what the scoring rewards at this point,
  and the same prompt is shown again, so a hint never answers the
  decision itself. Hints are drawn in order, continuing after any
  asked for up front with `drill --hints N`; when none are left,
  `hint` says so and costs nothing. A scenario with no hints offers
  no `hint` command.
- `quit` — end the drill cleanly at any prompt.
- `help` — list the answers the current prompt accepts.

The timeouts, the late-ack credit and the scoring are the same as
`run`: a drill that makes the same decisions as a `run` scores the
same. `disk-full` drilled as `ack 3`, `mitigate 20`, `resolve 12`
scores 96, the same as `run disk-full`. The scenario's fixed
ack/mitigate/resolve delays are the behaviour `run` plays, not the
drill's — the drill's delays are your decisions. `drill --operator
NAME` records the drill in the operator's history — see Drill
history below. `drill` takes the
same `--policy`, `--policy-file`, `--scenario-file`,
`--ack-timeout(s)`, `--difficulty` and `--hints N` as `run` (hints
are asked for up front, in order, 5 points each — or mid-drill with
`hint` at any prompt, at the same cost); it takes no
`--seed`, because there is nothing to jitter — your decisions are
the delays.

A drill needs no TTY. Read the decisions from a file with
`--input PATH`, or pipe them in on stdin — a scripted drill is just
a list of decisions, which is how drills are tested:

```sh
printf 'ack 3\nmitigate 20\nresolve 12\n' | python3 -m incident_lab drill disk-full --json > drill.json
python3 -m incident_lab drill disk-full --input decisions.txt --out drill.json
```

Prompts always go to stderr, never to stdout, so `drill --json`
output stays parseable JSON. `--out PATH` writes the result as JSON
to a file as well as printing it.

Quitting, or running out of input (EOF), ends the drill cleanly and
records a partial run: the timeline so far, plus an `abandoned`
event, scored on the milestones it reached (a milestone never
reached costs nothing, because it never happened). The partial run
is the same JSON shape as `run --json`, so `replay`, `debrief`,
`compare` and `stats` all work on drill runs — including partial
ones, whose debrief says plainly that the incident was never
mitigated or resolved instead of claiming nobody acked.

```sh
python3 -m incident_lab drill disk-full --input decisions.txt --json > drill.json
python3 -m incident_lab replay drill.json
python3 -m incident_lab debrief drill.json
python3 -m incident_lab compare drill.json run.json
```

## Drill history

`drill --operator NAME` records the finished drill — or a drill
ended early with `quit` or EOF, flagged as abandoned — in a history
file, so an operator can see whether their practice is paying off.
`history --operator NAME` lists that operator's runs in order with
their scores, grades and response times, plus a summary: runs, mean
and best score, first score vs latest score, and a trend — improving,
declining or steady, from the mean of the second half of their runs
against the mean of the first half (with fewer than two runs there is
nothing to compare yet). Plain `history` summarises every operator
the file knows about, one line each. With `--json` either view prints
as JSON instead.

The history file is `~/.incident-lab/history.json` by default; point
at a different file with `--history-file PATH` on both `drill` and
`history` (for example, one file per team or per training cohort).
A drill without `--operator` records nothing, and `--history-file`
without `--operator` fails with exit code 2 — history is only kept
for a named operator. A missing history file just means no drills
recorded yet; a corrupt one fails with exit code 2 and an error
message. Only drills are recorded: `run` plays a scenario's fixed
behaviour, not an operator's decisions, so there is nothing to learn
from attributing it.

```sh
printf 'ack 3\nmitigate 20\nresolve 12\n' | python3 -m incident_lab drill disk-full --operator ana
python3 -m incident_lab history --operator ana
python3 -m incident_lab history
python3 -m incident_lab history --operator ana --json
```

Example: ana drills `disk-full` three times, scoring 50, then 70,
then 90 — `history --operator ana` shows all three runs and
summarises them as mean 70/100, best 90/100, first → latest 50 → 90
(+40 pts), trend improving.

## Difficulty ladder

`run <scenario> --difficulty <level>` plays the same scenario harder or
easier. Levels are `easy`, `normal` (the default) and `hard`, or the
numbers `1`, `2`, `3`; an unknown level fails the run with exit code 2
and an error message. A difficulty scales three things at once:

| | easy | normal | hard |
| - | ---- | ------ | ---- |
| ack timeouts | ×1.5 (5m → 8m) | ×1.0 | ×0.6 (5m → 3m) |
| ack grace | 8m | 5m | 3m |
| mitigate grace | 20m | 15m | 10m |
| default seeded jitter | 0-0 | 0-1 | 0-3 |

Tighter timeouts mean faster escalation on hard (the secondary is paged
sooner), and the stricter graces mean the same incident scores lower:
`disk-full` scores 99 on easy, 96 on normal and 94 on hard. The
difficulty is printed in the human-readable output, recorded in the
`run --json` output (top-level `difficulty`), and shown again by
`replay` and `debrief` — a debrief also judges mitigation against the
difficulty's own target, so a hard run is not marked against the
normal 15m target. An explicit `--ack-timeout` or `--ack-timeouts`
still wins for the timeouts it sets, but the difficulty's scoring
targets keep applying. With `--seeds` the same difficulty applies to
every run in the batch.

## Layout

```
incident_lab/
  policy.py      escalation chain: responders, ack timeouts; on-call
                 rota files and per-week responder resolution
  incident.py    incident model
  timeline.py    append-only, time-ordered event log
  scenarios.py   built-in incident scenarios + scenario files/templates
  simulator.py   deterministic simulation + scoring
  difficulty.py  difficulty ladder: easy / normal / hard scaling
  replay.py      rebuild a saved --json run for re-printing; also loads
                 a saved what-if file as its replayed run, with the
                 base run and overrides kept as provenance
  debrief.py     structured postmortem from a saved run
  export_html.py self-contained HTML postmortem from a saved run:
                 score and grade, timeline, per-responder timings
                 from the escalation chain, hints used, findings and
                 action items; what-if files render with provenance;
                 shift files render the shift postmortem
  export_pdf.py  same postmortem as a multi-page PDF (stdlib-only,
                 hand-rolled writer: Letter pages, Helvetica, no
                 embedded fonts, text wrapped and flowed across
                 pages); what-if files render with provenance; shift
                 files render the shift postmortem
  bundle.py      shareable postmortem bundle: one zip holding the run
                 JSON, the HTML postmortem and a manifest with
                 provenance and SHA-256 hashes, validated on creation
                 and on `--check`; shift files bundle the same way,
                 with the shift's score and burn in the manifest
  compare.py     side-by-side diff of two saved runs: score deltas,
                 shared-event time shifts, events only one run has
  stats.py       aggregate saved runs: score spread, mean response
                 times, grade counts, per-scenario means
  whatif.py      what-if replay: re-simulate a saved run with
                 overridden ack timeouts, difficulty or policy, show
                 how the score and grade would have changed
  drill.py       interactive drill: the operator decides when to ack,
                 mitigate and resolve, one decision per line; same
                 timeouts, late-ack credit and scoring as run, with
                 scripted input (--input / piped stdin) and a clean
                 quit/EOF path that records a partial run
  history.py     per-operator drill history: record a drill run under
                 an operator name (`drill --operator NAME`), read it
                 back with `history` — one operator's runs and
                 improvement over time, or an overview of all
                 operators — as human text or --json
  cli.py         list / template / policy-template / run / drill /
                 history / replay / debrief / postmortem / bundle /
                 compare / stats / what-if
tests/
  test_incident_lab.py
scripts/
  demo.py        run every scenario, one-line summary each
examples/
  custom-policy.json   sample file for --policy-file
  custom-scenario.json sample file for --scenario-file
```

## Tests

```sh
make test
```

## Seeded runs

`run <scenario> --seed N` jitters each ack delay by up to 1 minute either
way, drawn from a random generator seeded with `N`, so the same seed
replays the same run exactly (same timeline, same score, byte-identical
`--json` output) while different seeds vary the response times. A miss
stays a miss, so the seed never changes who acks or how many escalations
happen — only how quickly the acking responder answers. The same seeded
jitter also applies to the mitigate and resolve delays once someone
acks, drawn from the same generator after the ack draws, so the whole
incident varies with the seed while staying reproducible; the effective
delays are recorded in the `run --json` output as
`score.mitigate_delay_min` and `score.resolve_delay_min` (or `null` for
an incident nobody acks). The seed is recorded in the `run --json`
output (top-level `seed`) and shown in the human-readable output, and
`replay` re-prints it from a saved run.

`run <scenario> --seed N --jitter LO-HI` widens or narrows that jitter:
each ack, mitigate and resolve delay shifts by a magnitude drawn from
`LO` to `HI` minutes, with a random sign, from the same seeded
generator, so reproducibility holds for any range. `--jitter 0-0` means
no jitter at all. The default is `0-1`, the same as `--seed` alone.
`--jitter` requires `--seed` or `--seeds`, and a bad range (negative bounds, or `LO`
greater than `HI`) fails the run with exit code 2 and an error
message. The range is recorded in the `run --json` output (top-level
`jitter`, `[lo, hi]`) and shown in the human-readable output, and
`replay` re-prints it from a saved run.

## Multi-seed batch mode

`run <scenario> --seeds 1,2,3` (or `--seeds 1-5` for an inclusive
range) runs the same scenario once per seed and reports the score
distribution instead of a single timeline: the mean, min, max and
median points across runs, plus the score for each seed. `--seeds`
cannot be combined with `--seed`; `--jitter` works with `--seeds`
and applies the same range to every run. A bad spec (empty entries,
non-integer or negative seeds, a reversed range) fails the run with
exit code 2 and an error message. With `--json` the batch prints
`seeds`, the shared incident and policy, every run in full under
`runs`, and `score_distribution` (mean/min/max/median and a
`per_seed` list); without it the same distribution is printed in
human-readable form.

## Version

0.105.0 — New scenario `db-split-brain`: the primary database stops answering the health checker for ninety seconds — a garbage-collection pause, not a crash — so the failover controller declares it dead and promotes the replica, but the old primary never actually died: it comes back from the pause still believing it is primary and keeps accepting writes, while the promoted replica also accepts writes as the new primary, so the same order IDs land on both sides with different contents and the two databases diverge — and it is distinct from the three neighbours it could be confused with: unlike `db-failover` the primary is down and the replica takes over alone, while here the old primary is alive and writing too; unlike `network-partition` the datacenter link drops and traffic fails over to one side, while here the network is fine, both primaries are reachable and both accept writes; and unlike `replica-lag-stale-reads` a replica falls behind and serves old data, while here the replica is ahead as a second primary and the writes diverge, not the reads lagging — and there is no clean alert, because both primaries report healthy, replication shows no lag because there is no replication between two primaries, and the write error rate stays low — each side accepts its own writes — so nobody knows the data split until a customer sees an order with the wrong items and a look at both primaries shows the same order IDs with different contents, and the team has to fence the old primary so it stops accepting writes, pick the side with the freshest writes and reconcile the divergent orders, because restarting the old primary changes nothing — it comes back believing it is primary again — and waiting for the next failover leaves another day of orders landing on both sides; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (orders landing on both sides while each primary reports healthy to same order IDs with different contents while the write error rate stays low to a day of split orders while every health check shows the database healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a canary write on the surviving primary is confirmed readable in every region: 5m in us-east, 9m in us-west and 13m in eu-west, where the fence has to propagate furthest before a read confirms the old primary stopped accepting writes, so its checks land at 9m, 18m and 31m for a 27m total, 18m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `webhook-signature-failure` costs do. Next: another new scenario for the library.
0.104.0 — New scenario `webhook-signature-failure`: the payments provider rotates its webhook signing secret and publishes the new one, but the checkout service's verifier still holds the cached old secret, so every inbound payment webhook fails its HMAC signature check and is dropped — the payments go through at the processor, but the orders never move to confirmed, because the confirmation never lands — and it is distinct from the three neighbours it could be confused with: unlike `webhook-outage` the provider is down and deliveries fail and queue, while here the provider is up and delivering every webhook on time, it is our side that rejects them; unlike `key-rotation` a KMS key retires before it propagates and saved-card decryption breaks, while here nothing is encrypted or decrypted, the HMAC is computed over a secret that no longer matches; and unlike `idempotency-key-collision` two distinct orders share one idempotency key and the processor returns the first order's charge for the second, while here every charge is its own charge, the payment is fine, only the confirmation webhook is dropped — and there is no clean alert, because the handler logs the mismatch as a warning and returns 200 so the provider never retries, the provider reports every delivery successful, and checkout keeps returning 200, so nobody knows the confirmations stopped landing until support tickets pile up from shoppers whose payments went through but whose orders never confirmed and a look at the verifier logs shows every inbound webhook failing its signature check since the rotation, and the team has to publish the provider's new signing secret and restart the verifier, because restarting the service changes nothing — the same cached old secret loads again — and waiting for the next rotation leaves another day of paid orders with no confirmations; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (paid orders stopping confirming while the provider reports every webhook delivered to unconfirmed orders piling up while checkout keeps returning 200 to a day of paid orders with no confirmations while every dashboard shows the provider healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test webhook verifies in every region: 4m in us-east, 7m in us-west and 12m in eu-west, where the verifier caches the old secret longest before a test webhook verifies, so its checks land at 8m, 15m and 27m for a 23m total, 14m more than the 3m default, and the verified run scores 79/100 (mitigation 57m, 131.9% of the monthly error budget burned) where the default-cost run scored 86; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `metrics-cardinality-explosion` costs do. Next: another new scenario for the library.
0.103.0 — New scenario `metrics-cardinality-explosion`: a deploy adds a user_id label to a checkout metric, so every shopper becomes a new series and the series count explodes from thousands to millions — the TSDB cannot ingest the new series fast enough, writes queue and time out, and fresh metrics stop landing while the dashboards keep showing the last good values and every health check stays green — and it is distinct from the three neighbours it could be confused with: unlike `observability-outage` the metrics and logs pipeline is down and nothing is collected at all, while here the pipeline is up and collecting, it is choking on the series it is being asked to store; unlike `memory-leak` a deploy leaks memory on every request until the pods OOM-kill and loop through restarts, while here the pods are healthy and answering fast, the store is what grows without bound, one new series per shopper; and unlike `etl-watermark-stuck-late-drop` a frozen watermark discards events as too late, while here nothing is discarded as late, the metrics never land because the TSDB cannot ingest them, and the dashboards go stale because the queries time out across millions of series — and there is no clean alert, because the alerts are built on the same metrics that stopped landing, so nothing fires, the dashboards show the last good values, and the ingestion lag looks like a slow afternoon until someone notices the alerts have been silent for hours and a look at the TSDB shows the series count climbing without stopping, and the team has to roll back the label, drop the runaway series and let ingestion catch up, because restarting the TSDB changes nothing — the same millions of series reload again — and waiting for the series to age out leaves another day with no alerts; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (fresh metrics stopping landing while the dashboards keep showing the last good values to alerts staying silent for hours while the series count climbs without stopping to a day with no alerts while every dashboard shows the service healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a canary metric lands and is queryable in every region: 5m in us-east, 8m in us-west and 13m in eu-west, where the TSDB holds the most series before a query returns anything, so its checks land at 9m, 17m and 30m for a 26m total, 17m more than the 3m default, and the verified run scores 76/100 (mitigation 64m, 148.1% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `spot-instance-reclamation` costs do. Next: another new scenario for the library.
0.102.0 — New scenario `spot-instance-reclamation`: a spot-price spike reclaims the render fleet's spot instances, so the workers vanish faster than they can be replaced and queued render jobs stall — the API stays up, the region stays up and on-demand capacity is untouched, but there are no workers left to run the queue — and it is distinct from the three neighbours it could be confused with: unlike `cloud-region-outage` the provider takes every service in the region down at once, while here the region is fine and the API answers, only the spot capacity is gone; unlike `runaway-autoscaler` the autoscaler adds capacity it should not, while here it does nothing wrong, capacity is taken away from underneath it, and the replacements it requests are spot again and get reclaimed too; and unlike `queue-backlog` workers run but cannot keep up, while here the queue grows because the workers are gone, not because they are slow — and there is no clean alert, because the fleet health checks run against the on-demand nodes and pass, the API is up, and the queue depth climbs slowly enough at first to look like a busy afternoon, so nobody knows the workers are gone until the queue age passes the render SLA and a look at the fleet shows spot terminations outpacing replacements, and the team has to flip the fleet to on-demand capacity and drain the queue, because restarting the autoscaler changes nothing — it just requests more spot that gets reclaimed again — and waiting for spot prices to fall leaves another day of renders unstarted; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (queued renders stalling while the API stays up to queue age passing the render SLA while the fleet health checks keep passing to renders unstarted for a day while every dashboard shows the region healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once render throughput recovers in every region: 6m in us-east, 10m in us-west and 16m in eu-west, where the on-demand pool fills slowest before a throughput reading means anything, so its checks land at 9m, 19m and 35m for a 32m total, 23m more than the 3m default, and the verified run scores 72/100 (mitigation 72m, 166.7% of the monthly error budget burned) where the default-cost run scored 83; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `order-id-sequence-exhaustion` costs do. Next: another new scenario for the library.
0.101.0 — New scenario `order-id-sequence-exhaustion`: a retry loop that calls nextval on every attempt burns through the orders table's 32-bit order-id sequence until it hits the top of the range, so the next order has no ID left to take and every insert fails — checkout fails at the final step, after the payment is authorised, while the storefront loads, reads answer fast and the database reports healthy — and it is distinct from the three neighbours it could be confused with: unlike `db-lock-contention` writes queue behind an exclusive lock, while here no lock is held and nothing is waiting, the writes fail outright because the sequence is exhausted; unlike `connection-pool-exhaustion` connections run out and everything fails, while here connections are free and reads are fine, only inserts fail; and unlike `schema-migration` a schema change breaks the table, while here the schema never changed, the ID space ran out — and there is no clean alert, because the database health checks run reads and pass, the connection pool looks normal, and the checkout error rate climbs only on order placement, so nobody knows the IDs ran out until support tickets pile up from shoppers whose payments went through but whose orders never placed and the insert errors show the sequence has no values left, and the team has to alter the sequence and the order-id column to bigint and let the queued checkouts retry, because restarting the service changes nothing — the same exhausted sequence loads again — and waiting for the next deploy leaves another day of paid orders with nowhere to land; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (new orders failing at the final insert to checkout errors climbing while the database reports healthy to revenue stalling while paid orders have nowhere to land), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test order inserts and its ID reads back in every region: 5m in us-east, 9m in us-west and 14m in eu-west, where the replica applies the bigint migration slowest before a fresh insert means anything, so its checks land at 9m, 18m and 32m for a 28m total, 19m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `mtls-ca-bundle-lag` costs do. Next: another new scenario for the library.
0.100.0 — New scenario `mtls-ca-bundle-lag`: a rotation ships new mTLS client certificates signed by a new CA, but the CA bundle deployed to the service-mesh sidecars lags behind and still trusts only the old CA, so every service that presents the new certificate fails its mutual TLS handshake with a certificate-unknown error — checkout's calls to payments fail and internal traffic answers 503 while each service's own health check stays green and the public edge answers fine — and it is distinct from the three neighbours it could be confused with: unlike `cert-expiry` the public TLS certificate lapses and external clients cannot connect at all, while here the edge certificate is valid and shoppers reach checkout, only the services cannot talk to each other; unlike `key-rotation` saved-card decryption breaks because data was encrypted under a retired key, while here nothing is encrypted or decrypted wrongly, the services reject each other's identity before any request is sent; and unlike `network-partition` the datacenter link drops and traffic physically cannot reach the other side, while here the network is fine and the packets flow, the handshake fails on trust, not on reachability — and there is no clean alert, because every service reports healthy and the failures surface as downstream 503s that each team reads as the other service being down, so nobody knows the mesh itself is broken until someone reads a handshake error in a sidecar log and a probe shows the new certificate being rejected by a peer that still trusts only the old CA, and the team has to push the updated CA bundle to every sidecar and reload it, because restarting a service changes nothing — the same stale bundle loads again — and waiting for the next rotation leaves another day of internal calls failing; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 87/100 while burning 94.9% of the monthly error budget — with the impact growing across all three stages (service-to-service calls failing at the handshake to internal traffic answering 503 across the mesh to orders failing at checkout while the edge stays up), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a probe call between checkout and payments succeeds in every region: 5m in us-east, 9m in us-west and 14m in eu-west, where the sidecars pick up the new bundle slowest before a probe call means anything, so its checks land at 9m, 18m and 32m for a 28m total, 19m more than the 3m default, and the verified run scores 73/100 (mitigation 69m, 159.7% of the monthly error budget burned) where the default-cost run scored 83; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `idempotency-key-collision` costs do. Next: another new scenario for the library.
0.99.0 — Backfilled the README scenarios table for #54–#56 (`dnssec-signature-expiry`, `db-lock-contention`, `model-serving-drift`), which shipped in 0.96.0–0.98.0 without table rows, and added a test that the table's rows match the registered scenarios (name, service, severity, SLO) so the table cannot drift behind the registry again. New scenario `idempotency-key-collision`: a deploy to the checkout service changed how idempotency keys are generated — the key is now derived from the shopper and the cart total instead of from the order — so two distinct orders from the same shopper for the same amount share one key, and the payment processor treats the second charge as a retry of the first and returns the first order's charge instead of charging the second order, so the second order ships with no payment taken and the first order's receipt is attached to both — and it is distinct from the three neighbours it could be confused with: unlike `dependency-release-breakage` the payments API rejects malformed amounts with loud errors, while here every request succeeds and the processor returns 200 for every charge; unlike `payment-processor-outage` the processor is down and nothing charges, while here the processor is up and charging, it is charging the wrong order; and unlike `webhook-retry-dedup-failure` subscribers process the same event twice, while here no event is duplicated, a second order is never charged at all — and there is no clean alert, because checkout returns 200, the processor returns 200 and no error rate moves, so nobody knows orders are shipping unpaid until finance reconciles the day's shipments against the day's charges and finds orders with no matching payment, and a probe shows two orders sharing one idempotency key, and the team has to restore per-order key generation, redeploy, and reconcile every shipped-but-unpaid order, because restarting the service changes nothing — the same key derivation loads again — and waiting for the next deploy leaves another day of orders shipping without payment; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (orders shipping with no payment taken to finance finding a pile of shipped-but-unpaid orders to revenue leaking from every repeat order at the same amount), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a probe order's charge lands as its own charge in every region: 4m in us-east, 8m in us-west and 13m in eu-west, where the EU checkout workers hold the cached key derivation longest before they pick up the fix, so its checks land at 8m, 16m and 29m for a 25m total, 16m more than the 3m default, and the verified run scores 75/100 (mitigation 65m, 150.5% of the monthly error budget burned) where the default-cost run scored 83; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `model-serving-drift` costs do. Next: another new scenario for the library.
0.98.0 — New scenario `model-serving-drift`: a retrained recommendations model ships with a training/serving skew — a feature normalised one way in training is normalised another way in serving — so the model scores every shopper wrong and serves recommendations that look plausible, real products at real prices with no errors, but are irrelevant to the shopper, and click-through and conversion quietly slide while the service stays up, fast and green on every dashboard — and it is distinct from the three neighbours it could be confused with: unlike `memory-leak`, which runs on the same service but OOM-kills the pods until nothing answers, while here the pods are healthy and answering fast and only the output is wrong; unlike `deploy-regression` a code change spikes the error rate, while here no code changed, a model artifact changed, and there are no errors at all, only silently wrong output; and unlike `search-index-corruption` the index data is broken and queries return stale or missing results, while here the catalog data is fine and every recommendation is a real product, the ranking model is what scores them wrong — and there is no clean alert, because latency, error rate and pod health are all normal and the model serves 200s for every request, so nobody knows the recommendations went bad until merchandising notices conversion drifting down for days and a sample of served recommendations shows running shoes offered to a shopper buying a crib, and the team has to roll the model back to the previous version and re-validate the feature pipeline, because restarting the service changes nothing — the same skewed model loads again — and waiting for the next weekly retrain leaves another week of shoppers seeing recommendations that do not convert; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 87/100 while burning 97.2% of the monthly error budget — with the impact growing across all three stages (recommendations going irrelevant while the service stays green to conversion drifting down for days to revenue quietly leaking from every product page), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a probe shopper gets relevant recommendations in every region: 6m in us-east, 11m in us-west and 16m in eu-west, where the model artifact propagates slowest before a relevance check means anything, so its checks land at 10m, 21m and 37m for a 33m total, 24m more than the 3m default, and the verified run scores 70/100 (mitigation 75m, 173.6% of the monthly error budget burned) where the default-cost run scored 82; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `db-lock-contention` costs do. Next: another new scenario for the library.
0.97.0 — New scenario `db-lock-contention`: a runaway analytics query took an exclusive lock on the orders table, so every checkout write queues behind the lock while reads keep answering fast — the database is up, connections are plentiful and the product pages load, but no order can be placed — and it is distinct from the three neighbours it could be confused with: unlike `connection-pool-exhaustion` connections run out and everything fails, reads included, while here connections are free and reads are fine and only writes wait; unlike `db-failover` the database is down and nothing answers, while here the primary is healthy and serving reads; and unlike `schema-migration` a schema change breaks the table, while here the schema never changed and a query is holding the lock — and there is no clean alert, because the database health checks run reads and pass, CPU and disk look normal, and the checkout error rate climbs only on writes, so nobody knows a lock is the cause until support tickets pile up from shoppers whose checkouts hang and the lock monitor shows one session blocking hundreds of writers, and the team has to kill the runaway query and let the queued writes drain, because adding connections changes nothing — the writes are waiting on a lock, not a connection — and waiting for the query to finish leaves another hour of checkouts queued behind it; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (checkouts hanging while the site looks fine to the support queue filling to revenue stalling while the storefront looks healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test write lands on the orders table in every region: 5m in us-east, 9m in us-west and 14m in eu-west, where the queued writers take longest to drain before a fresh write commits, so its checks land at 9m, 18m and 32m for a 28m total, 19m more than the 3m default, and the verified run scores 74/100 (mitigation 68m, 157.4% of the monthly error budget burned) where the default-cost run scored 83; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `dnssec-signature-expiry` costs do. Next: another new scenario for the library.
0.96.0 — New scenario `dnssec-signature-expiry`: the zone signer stopped re-signing the storefront zone — a key rotation left the signing service pointing at a retired key, so no fresh signatures were published and the RRSIG validity windows lapsed one by one — so DNSSEC-validating resolvers return SERVFAIL for the storefront while non-validating resolvers answer fine and the site itself is healthy, so some customers see the store as down and others load it normally, split by which resolver their ISP runs — and it is distinct from the three neighbours it could be confused with: unlike `dns-outage` DNS returns SERVFAIL for every domain and nothing resolves anywhere, while here only validating resolvers fail; unlike `dns-stale-record-migration` lookups return a valid record that points at a dead origin, while here the record is right and current and the signatures proving it are what expired; and unlike `cert-expiry` TLS fails after the name resolves, while here the name never resolves for validating resolvers, so TLS is never reached — and there is no clean alert, because the internal health checks query the company's own non-validating resolvers and pass, the origin is up, and the failure rate climbs only for customers behind validating ISP resolvers, so nobody knows the signatures lapsed until support tickets pile up from shoppers who see the site as down and a lookup through a validating resolver returns SERVFAIL while the same lookup through a public resolver answers fine, and the team has to point the signer at the current key, re-sign the zone and publish fresh RRSIGs, because re-publishing the zone without fresh signatures changes nothing — the records were never wrong, the proof was stale — and waiting for the next scheduled signing run leaves another day of validating resolvers rejecting the storefront; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (shoppers behind validating resolvers seeing the store as down to contradictory support reports to revenue draining from the validating slice), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a lookup through a validating resolver succeeds in every region: 6m in us-east, 10m in us-west and 15m in eu-west, where the big ISP resolvers hold the expired signatures longest before they accept the fresh ones, so its checks land at 10m, 20m and 35m for a 31m total, 22m more than the 3m default, and the verified run scores 73/100 (mitigation 69m, 159.7% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `dependency-release-breakage` costs do. Next: another new scenario for the library.
0.95.0 — New scenario `dependency-release-breakage`: a patch release of the shared money library checkout depends on — 2.14.1, auto-merged by the dependency bot because patch bumps merge without review — changes how decimal amounts serialize: amounts that used to serialize as exact decimal strings now serialize as floats, so $19.99 becomes 19.989999999999998 and the payments API rejects the malformed amounts, while whole-dollar orders still go through, so checkout fails only for orders with cents — which is nearly all of them — and it is distinct from the three neighbours it could be confused with: unlike `deploy-regression` our own code did not change, so the regression arrives inside a dependency instead of a deploy we shipped; unlike `container-registry-outage` the registry is up and pulls work fine, so the pulled artifact is the problem instead of nothing being deployable at all; and unlike `payment-processor-outage` the processor is up and accepting charges, so it is rejecting the amounts we send it instead of failing to answer — and there is no clean alert, because the deploy that pulled the new version was a routine dependency bump with no code change, the error rate climbs only on orders with cents, and the 500s look like a flaky processor at first, so nobody knows a library changed the wire format until support tickets pile up for failed checkouts and a diff of the lockfile shows the money library moved from 2.14.0 to 2.14.1, and the team has to pin the library back to 2.14.0, redeploy, and refund or retry the failed orders, because rolling back the whole deploy changes nothing — the deploy itself is fine, the dependency is the break — and waiting for the upstream maintainer to yank the release leaves another day of checkouts failing on cents; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (checkouts failing on cents to revenue stalling to refunds and retries piling up), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test checkout with a cents amount completes in every region: 5m in us-east, 9m in us-west and 14m in eu-west, where the EU checkout workers hold the cached library longest before they pick up the pinned version, so its checks land at 9m, 18m and 32m for a 28m total, 19m more than the 3m default, and the verified run scores 74/100 (mitigation 68m, 157.4% of the monthly error budget burned) where the default-cost run scored 83; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `webhook-retry-dedup-failure` costs do. Next: another new scenario for the library.
0.94.0 — New scenario `webhook-retry-dedup-failure`: a deploy to our own outbound webhook dispatcher changes the retry path so a failed delivery is retried without its idempotency key — the dedup-store lookup is skipped on retry — so when a big subscriber's endpoint starts timing out, every timed-out event is redelivered as a brand-new event and the subscriber processes each order-confirmed event two or three times, duplicate charges, duplicate shipments, duplicate receipts — and it is distinct from the three neighbours it could be confused with: unlike `webhook-outage` the provider is up and the queue drains fine, so deliveries succeed, too many times, instead of failing and queueing; unlike `retry-storm` the retries never flood or rate-limit the provider, so again deliveries succeed instead of stopping entirely; and unlike `etl-replay-double-count` the duplicates land live on subscribers, not as doubled rows in the warehouse — and there is no clean alert, because the delivery success rate is 100% and the queue is empty, so nobody knows subscribers are double-processing until partners report duplicate charges and a sample of delivered payloads shows the same event id three times, and the team has to stop the retry loop, restore the idempotency key on every retry and ask subscribers to dedup on the event id, because restarting the dispatcher alone just replays the same retries without their keys and waiting for the subscriber to recover leaves another day of duplicates landing; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (events delivered twice to duplicate charges and shipments to subscriber trust eroding), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test event is delivered exactly once in every region: 4m in us-east, 8m in us-west and 12m in eu-west, where the subscriber's EU endpoint takes longest to confirm an exactly-once delivery before it trusts the feed again, so its checks land at 8m, 16m and 28m for a 24m total, 15m more than the 3m default, and the verified run scores 79/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 86; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `dns-stale-record-migration` costs do. Next: another new scenario for the library.
0.93.0 — New scenario `dns-stale-record-migration`: a datacenter migration moves the storefront to a new origin and updates the DNS record — but the old record was published with a 24-hour TTL, so resolvers worldwide keep answering the old address and send shoppers to the decommissioned origin, which refuses the connection, while the new origin is healthy and DNS itself answers correctly — every lookup returns a valid record, just the stale one — and there is no clean alert, because the DNS health check queries the authoritative server, which serves the new record, and the origin health check probes the new origin, which is up, so nobody knows a slice of customers cannot reach the site until support tickets pile up from shoppers who see the site as down and a lookup from a public resolver shows the old IP, and the team has to re-announce the old IP from the new origin and get the big public resolvers to flush, because waiting out the 24-hour TTL leaves a day of shoppers hitting a dead origin and flushing caches alone only helps the resolvers that honour the request; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (shoppers hitting the dead origin to support queue fills to traffic split by resolver), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a lookup from a cold public resolver returns the new address in every region: 5m in us-east, 9m in us-west and 13m in eu-west, where the big ISP resolvers hold the old record longest before it expires, so its checks land at 9m, 18m and 31m for a 27m total, 18m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `grpc-deadline-cascade` costs do. Next: another new scenario for the library.
0.92.0 — New scenario `grpc-deadline-cascade`: the checkout gateway propagates the caller's remaining deadline to every downstream gRPC hop, so one slow inventory lookup eats the whole budget and every checkout call in the chain fails with DEADLINE_EXCEEDED while each service on its own looks healthy — checkouts time out for customers, the gateway retries the timed-out calls and the retries eat the remaining budget too, and the failures back up into the mobile app — and there is no clean alert, because every service reports healthy latency on its own and the deadline errors look like an overloaded inventory service at first, so nobody knows the deadline is being spent before the call reaches the slow hop until a trace shows the budget gone on arrival, and the team has to give each hop its own timeout budget, stop propagating the caller's deadline verbatim and shed the retries, because raising the deadline alone just moves the failure later and restarting the slow service alone leaves the next slow hop eating the budget; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 76.4% of the monthly error budget — with the impact growing across all three stages (checkouts timing out to retries amplifying to cascade spreading), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a canary checkout completes inside its deadline in every region: 6m in us-east, 9m in us-west and 14m in eu-west, where the slowest downstream hop takes longest to re-tune before a probe confirms the call completes inside its deadline, so its checks land at 9m, 18m and 32m for a 29m total, 20m more than the 3m default, and the verified run scores 77/100 (mitigation 62m, 143.5% of the monthly error budget burned) where the default-cost run scored 87; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `replica-lag-stale-reads` costs do. Next: another new scenario for the library.
0.91.0 — New scenario `replica-lag-stale-reads`: a long-running analytics query blocks replication apply on the orders read replica, so the replica falls further and further behind the primary while still answering every read — customers who just paid see their order stuck on processing, support sees the payment but not the order, and the dashboards that read from the replica show yesterday's numbers — and there is no clean alert, because the lag metric is a five-minute average and the replica still answers queries, so the lag looks like normal jitter until the support queue fills with customers saying they paid but their order never arrived, and the team has to kill the blocking analytics query, let the replica catch up and temporarily route reads to the primary, because restarting the replica alone just replays the same blocking query and waiting for the next analytics window leaves another hour of stale reads; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (orders look stuck to support queue fills to data diverging), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a canary write on the primary is confirmed readable on the replica in every region: 5m in us-east, 8m in us-west and 12m in eu-west, where the replica takes longest to drain its apply queue before a read confirms the write is visible, so its checks land at 9m, 17m and 29m for a 25m total, 16m more than the 3m default, and the verified run scores 76/100 (mitigation 64m, 148.1% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `bgp-route-leak` costs do. Next: another new scenario for the library.
0.90.0 — New scenario `bgp-route-leak`: a peering change announces a more-specific prefix for the checkout prefix from a small point of presence with no checkout capacity, so internet traffic for checkout is pulled toward that PoP and dropped while the checkout service itself stays healthy, because the health check probes from inside the datacenter and never traverses the public internet — and there is no clean alert, because the failed checkouts look like a payment-provider problem at first, so nobody knows the route is wrong until customer reports pile up and a traceroute from outside the network shows the traffic landing in the wrong region, and the team has to withdraw the bad announcement, re-announce the correct prefix and wait for the withdrawal to propagate, because re-announcing without withdrawing leaves both prefixes live and the more-specific one keeps winning and waiting for the next peering session leaves another hour of checkout traffic dropped; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 86/100 while burning 199.1% of the monthly error budget — with the impact growing across all three stages (checkouts failing to traffic misrouted to revenue draining), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once traffic is confirmed landing on the right PoP in every region: 4m in us-east, 7m in us-west and 11m in eu-west, where the withdrawn prefix takes longest to age out of the transit providers before a probe confirms the route is back, so its checks land at 7m, 14m and 25m for a 22m total, 13m more than the 3m default, and the verified run scores 75/100 (mitigation 65m, 300.9% of the monthly error budget burned) where the default-cost run scored 82; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `object-storage-lifecycle-purge` costs do. Next: another new scenario for the library.
0.89.0 — New scenario `object-storage-lifecycle-purge`: a lifecycle rule meant to expire 90-day-old staging objects gets its prefix edited from staging/tmp/ to prod/ during a cleanup ticket, so the bucket's lifecycle engine starts deleting live production objects — user uploads, signed report PDFs and invoice attachments — on its nightly sweep, while the storage API keeps answering 200, because the deletes are legitimate API calls — and there is no clean alert, because the delete rate looks like a normal retention sweep at first, so nobody knows live data is being purged until support tickets pile up for missing files, and the team has to disable the lifecycle rule, restore the deleted versions from bucket versioning and re-verify the objects exist, because re-enabling the rule with the same prefix just deletes the restored objects again and waiting for the next nightly sweep leaves another day of live data gone; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (live objects deleted to files missing to data loss spreading), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a restored object is confirmed downloadable in every region: 5m in us-east, 9m in us-west and 13m in eu-west, where the versioned restore queue is longest before a HEAD request confirms the object is back, so its checks land at 9m, 18m and 31m for a 27m total, 18m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `etl-watermark-stuck-late-drop` costs do. Next: another new scenario for the library.
0.88.0 — New scenario `etl-watermark-stuck-late-drop`: a stalled source partition freezes the streaming ETL job's event-time watermark, so every event arriving after the frozen watermark is treated as too late and silently dropped, and the warehouse stops receiving new rows for that stream while the job stays green and exits 0, because its rows-processed metric only counts rows it accepted, not the ones it discarded as late — and there is no clean alert, because the job's health check watches the exit code and the row counts it does report, so nobody knows the stream went stale until the morning dashboards show yesterday's numbers, and the team has to unstick the stalled partition, reset the watermark and backfill the dropped window, because re-running the job against the same frozen watermark just drops the same events again and waiting for the next window leaves another day of events missing from the warehouse; the primary acks on time in 5m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 93/100 while burning 69.4% of the monthly error budget — with the impact growing across all three stages (events dropped as late to dashboards stale to warehouse diverging), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a fresh row is confirmed landed in every region: 6m in us-east, 9m in us-west and 12m in eu-west, where the warehouse replica takes longest to refresh before a row count confirms the landing, so its checks land at 11m, 20m and 32m for a 27m total, 18m more than the 3m default, and the verified run scores 79/100 (mitigation 57m, 131.9% of the monthly error budget burned) where the default-cost run scored 88; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `etl-replay-double-count` costs do. Next: another new scenario for the library.
0.87.0 — New scenario `etl-replay-double-count`: a broker rebalance resets the warehouse load job's consumer-group offset twelve hours back, so the job replays a day of order events it already loaded — and the load has no dedup key, so every replayed event lands a second time and order counts and revenue double while the job itself stays green, exits 0 and reports success, because its rows-loaded metric counts every row it wrote, duplicates included — and there is no clean alert, because the job's health check watches the exit code and the row counts it does report, so nobody knows the warehouse doubled until finance notices revenue doubled overnight, and the team has to stop the load, delete the duplicated rows and re-run from the correct offset with dedup on the event id, because re-running the job from the reset offset just replays the same events again and waiting for the next night's run leaves a day of doubled revenue in every report; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (events double-counted to revenue doubled to reports unreliable), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a reconciliation query shows exactly-once counts in every region: 4m in us-east, 7m in us-west and 10m in eu-west, where the warehouse replica takes longest to refresh before a row count confirms the dedup, so its checks land at 7m, 14m and 24m for a 21m total, 12m more than the 3m default, and the verified run scores 78/100 (mitigation 59m, 136.6% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `etl-schema-drift-silent-drop` costs do. Next: another new scenario for the library.
0.86.0 — New scenario `etl-schema-drift-silent-drop`: a source service renames a field — `user_id` becomes `account_id` — and the nightly ETL job's strict schema filter drops every event carrying the renamed field, so the warehouse stops receiving new rows for that stream while the job stays green and exits 0, because its rows-processed metric only counts rows that passed the filter — and there is no clean alert, because the job's health check watches the exit code and the row counts it does report, so nobody knows the stream went stale until the morning dashboards show yesterday's numbers, and the team has to relax the filter to accept the renamed field and backfill the dropped window, because re-running the job against the same filter just drops the same events again and waiting for the next night's run leaves another day of events missing from the warehouse; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (events dropping to dashboards stale to warehouse diverging), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a fresh row is confirmed landed in every region: 5m in us-east, 8m in us-west and 11m in eu-west, where the warehouse replica takes longest to refresh before a row count confirms the landing, so its checks land at 9m, 17m and 28m for a 24m total, 15m more than the 3m default, and the verified run scores 79/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 86; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `billing-cron-silent-failure` costs do. Next: another new scenario for the library.
0.85.0 — New scenario `billing-cron-silent-failure`: the nightly billing cron runs, exits 0, and issues zero invoices — a config change pointed it at a read replica that holds no due invoices, so the run finds nothing to bill and reports success — and there is no clean alert, because the scheduler only checks the exit code and a job that exits 0 looks healthy, so nobody knows billing stopped until finance notices no invoices went out the next morning, and the team has to re-point the cron at the primary billing database and re-run it for the missed window, because re-running it against the replica just issues zero invoices again and waiting for the next night's run leaves a day of subscriptions uncharged; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 94/100 while burning 64.8% of the monthly error budget — with the impact growing across all three stages (invoices missing to charges queueing to billing stalled), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once an invoice is confirmed issued in every region: 3m in us-east, 6m in us-west and 9m in eu-west, where the ledger takes longest to reconcile before it confirms a charge, so its checks land at 6m, 12m and 21m for an 18m total, 9m more than the 3m default, and the verified run scores 85/100 (mitigation 46m, 106.5% of the monthly error budget burned) where the default-cost run scored 89; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cloud-region-outage` costs do. Next: another new scenario for the library.
0.84.0 — New scenario `cloud-region-outage`: the cloud provider's us-east region goes dark — a power and control-plane event takes every service hosted there down at once, the checkout API, the orders database primary and the queue, so traffic in that region has nowhere to go and orders stop — and there is no clean alert, because the paging path rides the same region that just died, so the primary's page never arrives and the chain moves on after the timeout, and the secondary has to fail traffic over to the surviving region, promote the standby database and re-point DNS, because a failover that still points at a database that is not taking writes leaves checkout reading stale data and waiting for the region to come back leaves checkout down for the whole provider outage; the primary misses the page and the secondary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 69/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (checkout down in us-east to failover queueing to checkout failing everywhere), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test checkout completes through the failover in every surviving region: 4m in us-west, 7m in eu-west and 10m in ap-southeast, where the standby database takes longest to catch up on replication before it can take a write, so its checks land at 13m, 20m and 30m for a 21m total, 12m more than the 3m default, and the verified run scores 59/100 (mitigation 60m, 138.9% of the monthly error budget burned) where the default-cost run scored 65; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `rate-limiter-misfire` costs do. Next: another new scenario for the library.
0.83.0 — New scenario `rate-limiter-misfire`: a config change to the API gateway's rate limiter drops the global checkout limit from 1000 requests a minute per client to 10, so every checkout request past the tenth answers 429 and no order can complete, and there is no clean alert, because the 429s look like clients retrying too hard at first, so the team has to raise the limit back and drain the queue of throttled requests, because raising the limit without draining the backlog just lets the queued retries re-trigger the limiter and waiting for the limit to refill leaves checkout throttled; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 95/100 while burning 57.9% of the monthly error budget — with the impact growing across all three stages (checkout throttling to orders queueing to checkout failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test checkout clears in every region: 3m in us-east, 5m in us-west and 8m in eu-west, where the limiter's distributed counters take longest to converge, so its checks land at 6m, 11m and 19m for a 16m total, 7m more than the 3m default, and the verified run scores 87/100 (mitigation 41m, 94.9% of the monthly error budget burned) where the default-cost run scored 91; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `session-store-outage` costs do. Next: another new scenario for the library.
0.82.0 — New scenario `session-store-outage`: the session store's primary node dies and the replica that takes over is hours behind on replication, so every session created since the lag point is gone — all users are logged out at once, and the stampede of everyone re-logging in hammers the recovering store and keeps logins failing — and there is no clean alert, because the store's health check only probes the replica, which still answers, so the team has to fail over to the replica, shed the login storm with a queue and force a clean re-login, because failing over without shedding the stampede just lets the login flood knock the store down again and waiting for the sessions to come back leaves every user locked out; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 94/100 while burning 64.8% of the monthly error budget — with the impact growing across all three stages (logins failing to users locked out to sessions expiring), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test login succeeds and the session survives a refresh in every region: 3m in us-east, 4m in us-west and 8m in eu-west, where sessions must re-validate against the EU directory and take longest to confirm, so its checks land at 7m, 11m and 19m for a 15m total, 6m more than the 3m default, and the verified run scores 86/100 (mitigation 43m, 99.5% of the monthly error budget burned) where the default-cost run scored 89; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `third-party-api-quota-outage` costs do. Next: another new scenario for the library.
0.81.0 — New scenario `third-party-api-quota-outage`: the month's tax-API quota is gone — a bulk import job burned most of it overnight, and a retry loop in the new deploy spent the rest hammering the vendor on every failure — so every tax lookup answers 429 and no order can complete, and there is no clean alert, because the 429s look like the vendor having a bad day at first, so the team has to fail over to the in-house fallback tax table and ask the vendor for an emergency quota increase, because waiting for the vendor to raise the quota leaves checkout down for the whole negotiation and retrying the vendor just spends quota that is not there; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 93/100 while burning 67.1% of the monthly error budget — with the impact growing across all three stages (checkout stalling to orders queueing to checkout failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test order prices tax correctly in every region: 3m in us-east, 5m in us-west and 9m in eu-west, where the VAT rates come from the vendor's rate card and take longest to re-fetch, so its checks land at 6m, 11m and 20m for a 17m total, 8m more than the 3m default, and the verified run scores 85/100 (mitigation 46m, 106.5% of the monthly error budget burned) where the default-cost run scored 89; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `runaway-autoscaler` costs do. Next: another new scenario for the library.
0.80.0 — New scenario `runaway-autoscaler`: a bad deploy puts a hot loop in the checkout request path, so every pod burns CPU from the moment it starts — and the autoscaler scales on CPU, so each new replica spikes CPU and triggers more scaling, a feedback loop that grows the fleet from 12 pods to over 400, exhausts the nodes, leaves new pods pending with nowhere to land, and checkout requests time out while the cluster is full of replicas doing nothing useful — and there is no clean alert, because the replica count climbing looks like the autoscaler doing its job against real demand, so the team has to freeze the autoscaler, pin the replica count and roll the hot-loop deploy back, because scaling the excess replicas down without suspending the autoscaler just lets it scale them straight back up; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 92/100 while burning 71.8% of the monthly error budget — with the impact growing across all three stages (checkout slowing to nodes saturating to checkout failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once the replica count has stabilised in every region: 4m in us-east, 7m in us-west and 10m in eu-west, where the largest fleet takes longest to settle, so its checks land at 7m, 14m and 24m for a 21m total, 12m more than the 3m default, and the verified run scores 82/100 (mitigation 52m, 120.4% of the monthly error budget burned) where the default-cost run scored 88; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cold-cache-stampede` costs do. Next: another new scenario for the library.
0.79.0 — New scenario `cold-cache-stampede`: a cache fleet restart after a deploy leaves every cache node cold at once — every request misses and hits the origin database at the same time, so the thundering herd saturates the origin, requests time out before they can repopulate the cache, and the cache never warms while the origin stays saturated — and there is no clean alert, because the hit-rate dip looks like a normal post-deploy dip at first, so the team has to shed load, enable request coalescing and warm the cache gradually, because restarting the cache again just recreates the cold fleet and the stampede repeats; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 76.4% of the monthly error budget — with the impact growing across all three stages (catalog requests timing out to the origin saturating to catalog failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once the hit rate has recovered in every region: 3m in us-east, 6m in us-west and 9m in eu-west, where the largest catalog takes longest to warm, so its checks land at 6m, 12m and 21m for an 18m total, 9m more than the 3m default, and the verified run scores 82/100 (mitigation 51m, 118.1% of the monthly error budget burned) where the default-cost run scored 87; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `memory-leak` costs do. Next: another new scenario for the library.
0.78.0 — New scenario `memory-leak`: a new recommendations deploy leaks memory on every request — an unbounded in-memory cache of user profiles never evicts, so pods climb toward their memory limit, get OOM-killed, restart, and climb again — and there is no clean alert, because restarts look healthy at first, the pod comes back up, so nobody knows the fleet is leaking until the OOM kills cascade — and the team has to roll the deploy back and cap the cache, because restarting the pods alone just lets the leak climb again and the OOM loop repeats; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 94/100 while burning 64.8% of the monthly error budget — with the impact growing across all three stages (recommendations timing out to OOM kills cascading to recommendations failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once memory stays flat in every region: 4m in us-east, 6m in us-west and 10m in eu-west, where the largest fleet takes longest to settle, so its checks land at 7m, 13m and 23m for a 20m total, 11m more than the 3m default, and the verified run scores 84/100 (mitigation 48m, 111.1% of the monthly error budget burned) where the default-cost run scored 89; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `connection-pool-exhaustion` costs do. Next: another new scenario for the library.
0.77.0 — New scenario `connection-pool-exhaustion`: a slow reporting query from a new dashboard holds checkout's database connections open, and the pool drains until new checkouts queue and time out — the pool dashboard shows connections in use but not why they are held, so nobody knows the pool is full of one long-running query until the checkouts start failing — and the team has to kill the long-running query, raise the pool limit and add a statement timeout, because raising the limit alone just lets the slow query hold more connections and the pool drains again; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (checkouts timing out to the pool draining dry to queued checkouts failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike. The fix is only real once a test checkout completes in every region: 3m in us-east, 5m in us-west and 9m in eu-west, where the replica pool drains slowest, so its checks land at 7m, 12m and 21m for a 17m total, 8m more than the 3m default, and the verified run scores 82/100 (mitigation 51m, 118.1% of the monthly error budget burned) where the default-cost run scored 86; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `backup-restore-failure` costs do. Next: another new scenario for the library.
0.76.0 — New scenario `backup-restore-failure`: the nightly backup job has been silently failing for six days — the backup health check only probes the scheduler, which still answers, so nobody knew the backups had stopped until the restore console showed no recent snapshots — and a bad deploy corrupts the orders database, so the team has to restore from a six-day-old snapshot and replay six days of write-ahead log, because a restore from the snapshot alone loses six days of orders and the orders that never reached the WAL archive cannot be replayed at all; the primary acks 1m late against the standard policy's 5m window, so the late ack keeps only 80% of the score and the incident scores 67/100 while burning 106.5% of the monthly error budget — the first built-in run exercising a 1m-late ack by the primary, with the impact growing across all three stages (backups failing silently to restore from a stale snapshot to orders lost from the gap), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it. The fix is only real once a restored order reads back in every region: 4m in us-east, 7m in us-west and 10m in eu-west, where the replica restore lags the primary longest, so its checks land at 10m, 17m and 27m for a 21m total, 12m more than the 3m default, and the verified run scores 58/100 (mitigation 67m, 155.1% of the monthly error budget burned) where the default-cost run scored 63; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `observability-outage` costs do, and a shift that schedules it first skips the incidents after it — the shift runs only the incident itself and ends exhausted at 106.5% of the budget. Next: another new scenario for the library.

0.75.0 — New scenario `observability-outage`: the metrics, logs and traces pipeline goes down — a bad deploy to the ingestion collectors corrupts the queue's routing state, so telemetry stops flowing, dashboards go blank and alerts stop firing, because the alerting that would have paged the team rides the same pipeline that just died — and there is no clean alert, because nothing fires at all, so the team only finds out from a customer reporting that the status page is stale and an engineer noticing the dashboards are empty, and has to fail over ingestion to the standby pipeline and replay the buffered telemetry, because a failover without the replay loses every metric and log from the outage window and leaves gaps that make the incident unreconstructable; the primary's page never arrives, so the chain moves on after the timeout, and the secondary notices the blank dashboards and acks 1m late against the standard policy's 5m window, so the late ack keeps only 80% of the score and the incident scores 51/100 while burning 106.5% of the monthly error budget — the first built-in run exercising a miss by the first level with a 1m-late ack by the second level that keeps four fifths of the score, with the impact growing across all three stages (dashboards going blank to alerts going silent to the team flying blind), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it. The fix is only real once a test metric actually lands in every region: 3m in us-east, 6m in us-west and 10m in eu-west, where the standby ingesters have to drain the deepest backlog before a fresh metric is accepted, so its checks land at 14m, 20m and 30m for a 19m total, 10m more than the 3m default, and the verified run scores 43/100 (mitigation 65m, 150.5% of the monthly error budget burned) where the default-cost run scored 47; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cicd-pipeline-outage` costs do, and a shift that schedules it first skips the incidents after it — the shift runs only the incident itself and ends exhausted at 106.5% of the budget. Next: another new scenario for the library.

0.74.0 — Per-region verification costs for `sso-outage`: the failover is confirmed region by region at the price each region's backup IdP charges — a test login clears in 3m in us-east, where the backup IdP's primary region is, 5m in us-west and 8m in eu-west, where sessions must re-validate against the EU directory and take longest to confirm — so its checks land at 5m, 10m and 18m for a 16m total, 7m more than the 3m default, and the verified drill scores 84/100 (mitigation 48m, 222.2% of the monthly error budget burned) where the default-cost drill scored 87; a `run` never reaches the checks — nobody acks, so it still ends unacked at 0/100 — so the costs are exercised through `drill`, and they travel through `drill` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `queue-backlog` costs do. Next: per-region verification costs now cover every built-in scenario — the next increment is a new scenario for the library.

0.73.0 — Per-region verification costs for `queue-backlog`: the drain is confirmed region by region at the price each region's downstream charges — a test order clears the queue in 3m in us-east, where the downstream is healthiest and the backlog is shallowest, 6m in us-west and 9m in eu-west, where the downstream is slowest and the backlog is deepest, so the lag takes longest to confirm falling — so its checks land at 7m, 13m and 22m for an 18m total, 9m more than the 3m default, and the verified run scores 84/100 (mitigation 47m, 21.8% of the monthly error budget burned) where the default-cost run scored 89; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `deploy-regression` costs do. Next: per-region verification costs for `sso-outage`, the last built-in scenario that still has no regions.

0.72.0 — Per-region verification costs for `deploy-regression`: the rollback is confirmed region by region at the price each region's search fleet charges — a canary search query on the rolled-back version returns good results in 3m in us-east, where the search fleet is smallest and the rollback lands fastest, 5m in us-west and 8m in eu-west, where the search nodes hold the bad version longest before they pick up the rollback — so its checks land at 19m, 24m and 32m for a 16m total, 7m more than the 3m default, and the verified run scores 28/100 (mitigation 77m, 178.2% of the monthly error budget burned) where the default-cost run scored 32; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cert-expiry` costs do. Next: per-region verification costs for `queue-backlog`, the next built-in scenario that still has no regions.

0.71.0 — Per-region verification costs for `cert-expiry`: the renewal is confirmed region by region at the price each region's edge PoPs charge — a TLS handshake confirms the new cert in 2m in us-east, where the edge PoPs pull the renewed cert fastest, 4m in us-west and 7m in eu-west, where the PoPs hold the old cert longest before they pick up the replacement — so its checks land at 4m, 8m and 15m for a 13m total, 4m more than the 3m default, and the verified run scores 96/100 (mitigation 23m, 53.2% of the monthly error budget burned) where the default-cost run scored 98; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `latency-spike` costs do. Next: per-region verification costs for `deploy-regression`, the next built-in scenario that still has no regions.

0.70.0 — Per-region verification costs for `latency-spike`: the fix is confirmed region by region at the price each region's canary checkout charges — a canary checkout has to complete inside the p99 threshold in 3m in us-east, where the checkout fleet is smallest and the canary clears fastest, 6m in us-west and 10m in eu-west, where the slow downstream dependency takes longest to drain its backlog before a clean checkout can be measured — so its checks land at 12m, 18m and 28m for a 19m total, 10m more than the 3m default, and the verified run scores 57/100 (mitigation 63m, 291.7% of the monthly error budget burned) where the default-cost run scored 62; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `payments-outage` costs do. Next: per-region verification costs for `cert-expiry`, the next built-in scenario that still has no regions.

0.69.0 — Per-region verification costs for `payments-outage`: the failover is confirmed region by region at the price each region's standby payments cluster charges — a test payment clears in 4m in us-east, where the standby cluster is already warm, 7m in us-west, where the standby has to re-register its payment-provider credentials before it can take a test charge, and 11m in eu-west, where the provider's European gateway re-authenticates every queued payment before it clears a fresh one — so its checks land at 18m, 25m and 36m for a 22m total, 13m more than the 3m default, and the verified run scores 26/100 (mitigation 86m, 199.1% of the monthly error budget burned) where the default-cost run scored 32; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cicd-pipeline-outage` costs do. Next: per-region verification costs for `latency-spike`, the next built-in scenario that still has no regions.

0.68.0 — New scenario `cicd-pipeline-outage`: a bad runner-fleet upgrade takes the CI/CD runners offline and corrupts the job queue's scheduler state, so builds queue and never start, deploys block at the pipeline step and rollbacks are unavailable because the rollback path runs through the same pipeline, while the services already running stay healthy — production looks fine while the team quietly loses the ability to ship anything, which is what makes the incident sneaky: there is no clean alert, because the pipeline dashboard shows jobs queued, not failed, so the team only finds out from a climb in queued builds and engineers reporting that deploys are stuck, and has to fail over to the standby runner fleet and drain the queued jobs through it, because a failover without the drain leaves every queued build and deploy stranded, and the manual deploy path is the only way to ship a hotfix while the queue drains; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the sixth built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 88/100 while burning 90.3% of the monthly error budget. The fix is only real once a test pipeline runs green in every region: 4m in us-east, 6m in us-west and 10m in eu-west, where the standby fleet has to rebuild its image cache before a build can run, so its checks land at 7m, 13m and 23m for a 20m total, 11m more than the 3m default, and the verified run scores 78/100 (mitigation 59m, 136.6% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `load-balancer-ingress-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 143.5% of the budget, so the shift ends exhausted.

0.67.0 — New scenario `load-balancer-ingress-outage`: a bad ingress config deploy pushes a routing rule that sends all external traffic to a decommissioned backend pool, so every request 502s or times out at the edge while the services behind the load balancer stay healthy — internal health checks pass and the dashboards stay green, which is what makes the incident sneaky: the platform looks fine while no customer can reach it — and there is no clean alert, because the load balancer's health check only probes the control plane, which still answers, so the team only finds out from a climb in 5xx errors at the edge and customer reports that the site will not load, and has to fail over to the standby ingress and roll the bad config back, because a failover without the rollback leaves the standby serving the same bad routing rule; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the fifth built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 89/100 while burning 85.6% of the monthly error budget. The fix is only real once a staged test request through the load balancer succeeds in every region: 3m in us-east, 7m in us-west and 11m in eu-west, where the standby ingress has to drain the bad config from its cache and re-register its backends, so its checks land at 6m, 13m and 24m for a 21m total, 12m more than the 3m default, and the verified run scores 79/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 85; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `kubernetes-control-plane-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 138.9% of the budget, so the shift ends exhausted.

0.66.0 — New scenario `kubernetes-control-plane-outage`: the Kubernetes control plane goes down — a bad control-plane upgrade and a disk fault on two etcd members take the API servers offline, so kubectl commands fail, rollouts stick and no new pods can be scheduled, while running workloads keep serving until they need a restart or a new replica, which is what makes the incident sneaky: the platform looks healthy while the fleet quietly loses the ability to change — and there is no clean alert, because the kubelets keep the running pods alive and their health checks pass, so the team only finds out from a climb in failed kubectl commands and stuck rollouts, and has to fail over to the standby control plane and restore etcd from snapshot, because a failover without the restore loses every deployment, service and config the cluster held since the last snapshot; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the fourth built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 87/100 while burning 94.9% of the monthly error budget. The fix is only real once a test deploy rolls out and scales in every region: 3m in us-east, 6m in us-west and 10m in eu-west, where the standby control plane is coldest and the etcd snapshot takes longest to restore, so its checks land at 6m, 12m and 22m for a 19m total, 10m more than the 3m default, and the verified run scores 78/100 (mitigation 60m, 138.9% of the monthly error budget burned) where the default-cost run scored 83; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `kafka-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 148.1% of the budget, so the shift ends exhausted.

0.65.0 — New scenario `kafka-outage`: the message broker cluster loses quorum — a bad broker deploy and a disk fault on two brokers take the cluster down, so producers cannot publish and consumers stall, and order events stop flowing, while orders are still placed but fulfilment, email and inventory never hear about them, so placed orders sit invisible downstream — and there is no clean alert, because the producers buffer and retry silently and consumer lag climbs slowly, so the team only finds out from customers asking where their order confirmation is, and has to fail over producers and consumers to the standby cluster and replay from the last committed offsets, because a failover without the replay loses every event from the outage window and replaying from the start double-processes orders; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the third built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 91/100 while burning 76.4% of the monthly error budget. The fix is only real once a test event publishes and is consumed in every region: 2m in us-east, 5m in us-west and 9m in eu-west, where the consumers lag longest and take longest to catch up, so its checks land at 5m, 10m and 19m for a 16m total, 7m more than the 3m default, and the verified run scores 83/100 (mitigation 49m, 113.4% of the monthly error budget burned) where the default-cost run scored 87; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `container-registry-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 129.6% of the budget, so the shift ends exhausted.

0.64.0 — New scenario `container-registry-outage`: the container registry stops serving image pulls — the registry is unreachable, and when it does answer it serves stale or corrupt manifests, so new deploys fail at the pull step, rollbacks are blocked for the same reason, and any node that restarts cannot pull its image and stays down, while running workloads are unaffected until they restart, which is what makes the incident sneaky: the service looks healthy while the fleet quietly loses the ability to change — and there is no clean alert, because the registry's health check only probes the load balancer, which still answers, so the team only finds out from a climb in failed deploys and image-pull errors, and has to fail over pulls to the mirrored registry and promote the cached images, because a failover without the promotion leaves every node pulling from a mirror that never held the images it needs; the primary acks in 4m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the second built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 88/100 while burning 90.3% of the monthly error budget. The fix is only real once a known image pulls and starts in every region: 3m in us-east, 6m in us-west and 11m in eu-west, where the mirror is coldest and the largest base images take longest to re-pull, so its checks land at 7m, 13m and 24m for a 20m total, 11m more than the 3m default, and the verified run scores 78/100 (mitigation 59m, 136.6% of the monthly error budget burned) where the default-cost run scored 84; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `object-storage-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 143.5% of the budget, so the shift ends exhausted.

0.63.0 — New scenario `object-storage-outage`: a bad deploy to the storage gateway corrupts the metadata index the object store uses to address its objects, so the bytes are still on disk but reads cannot find them — product images 404, uploads return 500s and receipts cannot be fetched — and there is no clean alert, because the store's health check only probes the gateway, which still answers, so the team only finds out from broken-image reports and failed uploads, and has to fail over reads to the secondary region's replicated bucket and replay the queued uploads, because a failover without the replay leaves every upload from the outage window lost; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the first built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 86/100 while burning 99.5% of the monthly error budget, just under the whole budget. The fix is only real once a sample of known objects returns the right bytes in every region: 4m in us-east, 6m in us-west and 9m in eu-west, where the replica lags the primary longest and takes longest to catch up, so its checks land at 7m, 13m and 22m for a 19m total, 10m more than the 3m default, and the verified run scores 77/100 (mitigation 62m, 143.5% of the monthly error budget burned) where the default-cost run scored 82; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `search-index-corruption` costs do, and a shift that schedules it first still runs the next incident — the two together burn 152.8% of the budget, so the shift ends exhausted.

0.62.0 — New scenario `search-index-corruption`: a bad deploy ships a new analyzer that tokenizes product names wrong, and a disk fault on one shard host corrupts the segments it holds, so queries return stale listings for products that changed days ago, new products never appear in results at all, and some searches return products that have nothing to do with the query — and there is no clean alert, because the queries succeed, they just return the wrong answers, so the team only finds out from user reports and a slow climb in zero-result searches, and has to freeze writes to the index and rebuild it from the source of truth instead of the corrupted segments; the on-call's page is buried under a storm of zero-result-search alerts, so they miss, and the senior is chasing a checkout discrepancy and acks 2m late against the sev1 policy's 5m window, so the late ack keeps 60% of the score and the incident scores 36/100 while burning 127.3% of the monthly error budget — with the impact growing across all three stages (results going stale to results coming back wrong to search becoming unusable). The fix is only real once a sample of known queries returns the right results in every region: 5m in us-east, 7m in us-west and 10m in eu-west, where the index shard is largest and takes longest to rebuild, so its checks land at 15m, 22m and 32m for a 22m total, 13m more than the 3m default, and the verified run scores 29/100 (mitigation 77m, 178.2% of the monthly error budget burned) where the default-cost run scored 34; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `clock-skew` costs do, and a shift that schedules it first ends early — it burns the whole monthly budget on its own, so the incidents after it are skipped.

0.61.0 — New scenario `clock-skew`: a bad config push kills the NTP daemon on part of the fleet, so the affected hosts drift minutes apart — leases expire early and idempotency locks are released while requests are still in flight, so duplicate charges appear; events are timestamped out of order, so checkout state disagrees across regions; and leader election flaps, because nodes that disagree about the time disagree about who holds the lock — and the team has to freeze the election, restart NTP and force a step resync on the drifted hosts, because a slow slew would take hours to close a minutes-wide gap; the on-call's page is buried under a storm of duplicate-charge alerts, so they miss, and the senior is chasing a payments discrepancy and acks 4m late against the sev1 policy's 5m window, so the late ack keeps only 20% of the score and the incident scores 12/100 while burning 120.4% of the monthly error budget — the first built-in run exercising a miss with a late ack by the second level that keeps just a fifth of the score, with the impact growing across all three stages (leases expiring early to ordering breaking to leader election flapping). The fix is only real once every region's clocks agree within tolerance: 4m in us-east, 6m in us-west and 9m in eu-west, where the hosts drifted furthest and take longest to resync, so its checks land at 16m, 22m and 31m for a 19m total, 16m more than the 3m default, and the verified run scores 10/100 (mitigation 71m, 164.4% of the monthly error budget burned) where the default-cost run scored 11; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `email-provider-outage` costs do, and a shift that schedules it first ends early — it burns the whole monthly budget on its own, so the incidents after it are skipped.

0.60.0 — New scenario `email-provider-outage`: the transactional email provider goes down, so password resets, order confirmations and receipts never send — the provider accepts the messages and drops them, so the queue grows while nothing reaches a customer — and the team has to fail over to the backup provider and replay the queued mail, because a failover without the replay leaves every customer who already asked for a reset locked out; the on-call's page is buried under a storm of delivery-failure alerts, so they miss, the senior is on the vendor status call and misses too, and the incident commander is in an exec review, phone on silent, and acks 3m late against the sev1 policy's 10m window, so the late ack keeps only 70% of the score and the incident scores 22/100 while burning 141.2% of the monthly error budget — the first built-in run exercising two misses with a late ack by the third level on the sev1 policy, with the impact growing across all three stages (password resets failing to order confirmations not sending to transactional email fully down). The fix is only real once a test email actually delivers in every region: 3m in us-east, 5m in us-west and 8m in eu-west, where the relay re-authenticates every queued message before it sends, so its checks land at 24m, 29m and 37m for a 16m total, 7m more than the 3m default, and the verified run scores 16/100 (mitigation 77m, 178.2% of the monthly error budget burned) where the default-cost run scored 19; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `schema-migration` costs do, and a shift that schedules it first ends early — it burns the whole monthly budget on its own, so the incidents after it are skipped.

0.59.0 — New scenario `schema-migration`: a deploy runs a schema migration that adds a NOT NULL column with no default, and the ALTER TABLE takes an exclusive lock on the orders table, so every write queues behind the migration and times out and orders stop being placed — the team has to kill the migration and roll it back, because no write gets through while the lock is held; the primary's page is buried under a storm of slow-query alerts, so they miss, and the senior is mid-deploy-review and acks 2m late against the sev1 policy's 5m window, so the late ack keeps only 60% of the score and the incident scores 38/100 while burning 115.7% of the monthly error budget — the first built-in run exercising a miss with a late ack by the second level on the sev1 policy, with the impact growing across both stages (writes queueing to orders failing). The fix is only real once a test order actually writes in every region: 3m in us-east, 6m in us-west and 8m in eu-west, where the replica applies the rollback slowest, so its checks land at 13m, 19m and 27m for a 17m total, 8m more than the 3m default, and the verified run scores 32/100 (mitigation 67m, 155.1% of the monthly error budget burned) where the default-cost run scored 35; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `vault-outage` costs do, and a shift that schedules it first ends early — it burns the whole monthly budget on its own, so the incidents after it are skipped.

0.58.0 — New scenario `vault-outage`: the secrets manager loses quorum on its storage backend, so every secret fetch errors, any service that restarts crash-loops on startup and no deploy can ship — the team has to fail over to the secondary vault cluster and freeze restarts until it is up, because a restart while Vault is down turns a running service into a crash-looping one; the primary's page is buried under a storm of crash-loop alerts, so they miss, the secondary is in the storage-backend review and misses too, and the manager is in an incident-review meeting, phone on silent, and acks 3m late against the fast policy's 5m window, so the late ack keeps only 40% of the score and the incident scores 20/100 while burning 97.2% of the monthly error budget — the first built-in run exercising two misses with a late ack on the fast policy, with the impact growing across all three stages (secret fetches failing to services restarting without secrets to vault failover in progress). The fix is only real once a test secret actually fetches in every region: 2m in us-east, 5m in us-west and 9m in eu-west, where the replica lags the primary longest, so its checks land at 14m, 19m and 28m for a 16m total, 7m more than the 3m default, and the verified run scores 17/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 18; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `payment-processor-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 150.5% of the budget, so the shift ends exhausted.

0.57.0 — New scenario `payment-processor-outage`: the third-party card processor goes down, so every card authorization errors and checkout cannot take payments at all — the team has to decide whether to wait for the vendor to recover, fail over to the secondary processor (cards only, no wallets, a degraded path) or shed load by queueing checkouts; the primary's page is buried under a storm of checkout-error alerts, so they miss, and the secondary acks 2m late, so the late ack keeps only 60% of the score and the incident scores 40/100 while burning 92.6% of the monthly error budget — with the impact growing across both stages (card payments failing to checkouts queueing). The fix is only real once a test charge actually clears in every region: 3m in us-east, 6m in us-west and 9m in eu-west, where the secondary processor's EU endpoint settles slowest, so its checks land at 15m, 21m and 30m for an 18m total, 9m more than the 3m default, and the verified run scores 34/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 37; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `feature-flag-misfire` costs do, and a shift that schedules it first still runs the next incident — the two together burn 145.8% of the budget, so the shift ends exhausted.

0.56.0 — New scenario `feature-flag-misfire`: a feature-flag rollout meant for 5% of users instead enables the unfinished checkout for everyone, because the flag evaluation service misreads the rollout percentage after a bad deploy — every shopper lands on the unfinished checkout, which errors on payment and drops carts; the primary's page is buried under a storm of flag-evaluation error alerts, so they miss, and the secondary acks in 4m, on time, so the full ack credit is kept and the incident scores 69/100 while burning 90.3% of the monthly error budget — with the impact growing across both stages (shoppers hitting the unfinished checkout to checkout down for everyone). The fix is only real once the flag is confirmed off in every region: the flag evaluation cache holds the bad value on its TTL, so a test checkout clears in 3m in us-east, 5m in us-west, 7m in eu-west and 10m in ap-southeast, where the cache holds the flag longest before it re-evaluates, so its checks land at 12m, 17m, 24m and 34m for a 25m total, 13m more than the 3m default, and the verified run scores 57/100 (mitigation 64m, 148.1% of the monthly error budget burned) where the default-cost run scored 63; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `webhook-outage` costs do, and a shift that schedules it first still runs the next incident — the two together burn 143.5% of the budget, so the shift ends exhausted.

0.55.0 — New scenario `webhook-outage`: the third-party webhook provider goes down, so outbound event deliveries fail and queue up — order confirmations, shipping updates and payment receipts never reach the customers who subscribed to them — while the retries back off and the queue grows; the primary's page is buried under a storm of delivery-failure alerts, so they miss, and the secondary acks 1m late, so the late ack keeps 80% of the score and the incident scores 51/100 while burning 106.5% of the monthly error budget — with the impact growing across both stages (deliveries failing to customers missing events). The fix is only real once a test webhook actually delivers in every region: 3m in us-east, where the provider's gateway recovers first and the queue is shallowest, 5m in us-west, where the backlog of queued events has to drain before a fresh test delivery is accepted, and 8m in eu-west, where the provider's EU endpoint comes back last and each queued payload has to be re-signed, so its checks land at 14m, 19m and 27m for a 16m total, 7m more than the 3m default, and the verified run scores 45/100 (mitigation 62m, 143.5% of the monthly error budget burned) where the default-cost run scored 47; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cache-poisoning` costs do, and a shift that schedules it first ends early — it burns the whole monthly budget on its own, so the incidents after it are skipped.

0.54.0 — New scenario `cache-poisoning`: a deploy to the pricing service starts writing cache entries with a key format that drops the tenant segment, so entries collide across stores and shoppers see another store's prices and cart contents; the primary's page is buried under a storm of cache-eviction alerts, so they miss, and the secondary acks 2m late — the first scenario exercising a miss with a late ack by the secondary, so the late ack keeps only 60% of the score and the incident scores 39/100 while burning 97.2% of the monthly error budget — with the impact growing across both stages (stale prices served to checkout charging wrong prices). The fix is only real once a test request returns fresh prices in every region: 4m in us-east, 6m in us-west and 9m in eu-west, where edge caches hold the poisoned entries longest on their TTLs, so its checks land at 16m, 22m and 31m for a 19m total, 10m more than the 3m default, and the verified run scores 33/100 (mitigation 61m, 141.2% of the monthly error budget burned) where the default-cost run scored 36; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `dns-outage` costs do.

0.53.0 — Per-region verification costs for `dns-outage`: the failover is confirmed region by region at the price each region's DNS propagation charges — a test lookup resolves in 2m in us-east, where the backup provider's nameservers answer fastest, 5m in us-west and 8m in eu-west, where resolvers hold the old SERVFAIL longest on their TTLs — so its checks land at 10m, 15m and 23m for a 15m total, 6m more than the 3m default, and the verified run scores 58/100 (mitigation 63m, 1458.3% of the monthly error budget burned) where the default-cost run scored 61; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `poison-pill` costs do. the failover is confirmed region by region at the price each region's partition charges — a test checkout completes in 2m in us-east, where traffic already routes, 6m in us-west, across the healed link, and 9m in eu-west, where the partition spans the most AZs — so `network-partition`'s checks land at 20m, 26m and 35m for a 17m total, 8m more than the 3m default, and the verified run scores 25/100 (mitigation 80m, 185.2% of the monthly error budget burned) where the default-cost run scored 29; and the dead-lettered queue is confirmed draining region by region at the price each region's rollout charges — a test billing event processes cleanly in 2m in us-east, 4m in us-west and 8m in eu-west, where the bad deploy rolled out widest — so `poison-pill`'s checks land at 11m, 15m and 23m for a 14m total, 5m more than the 3m default, and the verified run scores 52/100 (mitigation 73m, 33.8% of the monthly error budget burned) where the default-cost run scored 55; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `db-failover` costs do.

0.51.0 — Per-region verification costs for `db-failover`: the failover is confirmed region by region at the price each region's fleet charges — the storage team confirms the reclaimed volume in 3m in us-east, where the fleet is smallest, 5m in us-west and 9m in eu-west, where the fleet is largest and the team confirms each host's volume before signing off — so its `verified` timeline events land at 25m, 30m and 39m for a 17m total, 8m more than the 3m default, and the verified run scores 17/100 (mitigation 79m, 365.7% of the monthly error budget burned) where the default-cost run scored 20; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `disk-full` costs do.

0.50.0 — Per-region verification costs for `disk-full`: the reclaimed space is confirmed region by region at the price each region's fleet charges — the storage team confirms the volume in 3m in us-east, where the fleet is smallest, 5m in us-west and 9m in eu-west, where the fleet is largest and the team confirms each host's volume before signing off — so its `verified` timeline events land at 6m, 11m and 20m for a 17m total, 8m more than the 3m default, and the verified run scores 88/100 (mitigation 40m, 92.6% of the monthly error budget burned) where the default-cost run scored 92; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `config-push` costs do.

0.49.0 — Per-region verification costs for `config-push`: the rollback is confirmed region by region at the price each region's config propagation charges — the edge-config agents pull the new config in 2m in us-east, where the config service lives, 4m in us-west and 7m in eu-west, where the agents poll on a slower schedule and hold the bad traffic split in cache longest — so its `verified` timeline events land at 15m, 19m and 26m for a 13m total, 4m more than the 3m default, and the verified run scores 23/100 (mitigation 56m, 129.6% of the monthly error budget burned) where the default-cost run scored 24; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `retry-storm` costs do.

0.48.0 — Per-region verification costs for `retry-storm`: the fix is confirmed region by region at the price each region's push gateway charges — a test push clears in 2m in us-east, 5m in us-west and 8m in eu-west, where the provider's European gateway is still draining the retry backlog before it accepts a fresh test push — so its `verified` timeline events land at 5m, 10m and 18m for a 15m total, 6m more than the 3m default, and the verified run on the fast policy scores 43/100 (mitigation 43m, 199.1% of the monthly error budget burned) where the default-cost run scored 44; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cdn-purge-failure` costs do.

0.47.0 — Per-region verification costs for `cdn-purge-failure`: the purge is confirmed from a cold edge node in every region at the price each region's distance charges — a cold edge node fetches the new asset in 2m in us-east, 4m in us-west, 6m in eu-west and 8m in ap-southeast, where the cold edge node has to pull the new asset across the Pacific before the check can confirm it — so its `verified` timeline events land at 10m, 14m, 20m and 28m for a 20m total, 8m more than the 3m default, and the verified run scores 30/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 32; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `key-rotation` costs do, and the `--verify-purge` help text no longer claims a four-region purge costs 12m, since the only four-region scenario now costs 20m.

0.46.0 — Per-region verification costs for `key-rotation`: the KMS key rollback is confirmed region by region at the price each region's key propagation charges — a saved-card test payment decrypts in 2m in us-east, 4m in us-west and 8m in eu-west, where workers cache the key version longest — so its `verified` timeline events land at 7m, 11m and 19m for a 14m total, 5m more than the 3m default, and the verified run on the sev1 policy scores 27/100 (mitigation 54m, 250.0% of the monthly error budget burned) where the default-cost run scored 28; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `fraud-rules-misfire` costs do.

0.45.0 — New scenario `waf-rules-block`: a WAF rules update shipped to the edge WAF starts blocking legitimate checkout requests as suspected bots, so checkout itself is up but real customers cannot pay; the primary acks in 2m, on time, and the rollback itself takes 13m, so without verification the incident mitigates in 15m — exactly inside the 15m grace — and scores 100 (grade A). But the rollback is only real once it is confirmed in every region, and the far region is slow: the ap-southeast edge PoP only pulls WAF rules every 15 minutes, so checking the fix there takes 14m, for a 22m total, and the verified run mitigates in 37m and scores 89 (grade B) — the slow far region costs a whole grade.

0.44.0 — Per-region verification costs vary by region: a scenario can give each region its own verification cost with `verify_delay_min_by_region` — a far or slow region costs more to confirm than a near one — and a region with no cost of its own costs the 3m default, so existing behaviour is unchanged where no costs are given. `fraud-rules-misfire` is the example: a test payment clears in 2m in us-east and us-west but takes 5m in eu-west (3-D Secure with a European issuer), so its `verified` timeline events land at 9m, 11m and 16m for a 9m total, and `run` and the postmortem name each region's cost when they differ. The costs travel with the run: `run --json` records them in top-level `verify_delay_min_by_region`, scenario files can set them (validated — a cost for a region the scenario does not list is rejected), `template` prints them, and a `what-if` replay re-verifies at the base run's costs instead of falling back to the default, while a run saved before 0.44.0 replays at the 3m default. `drill` verifies at the same per-region costs as `run`, so a drill that makes the same decisions scores the same.

0.43.0 — Per-region purge verification as a what-if dimension: scenarios can carry `regions` (`cdn-purge-failure` has four — us-east, us-west, eu-west, ap-southeast — and `fraud-rules-misfire` and `key-rotation` have three each), and `run` / `drill` / `shift` take `--verify-purge per-region` to confirm the fix from a cold edge node in each region before the incident is declared mitigated, at 3m per region, recorded as one `verified` timeline event per region and as `score.verify_delay_min` in `run --json`; `what-if --verify-purge per-region|off` replays a saved run with verification on or off, so `cdn-purge-failure` replays from 34/100 unverified to 32/100 verified (mitigation 38m → 50m, burn 88.0% → 115.7%), and `debrief`, `compare`, `stats`, `postmortem` and `bundle` all carry the verification — a verified run is credited with confirming every region, an unverified run of a regional scenario gets an action to verify per region, `compare` diffs the verify delay, `stats` counts verified runs, and the manifest records the mode and delay. Verification on a scenario with no regions fails with exit code 2, and a seeded run's verification time is never jittered.

0.42.0 — New scenario `retry-storm`: a bad deploy to the push notification service drops the backoff between delivery retries, so every failed push is retried immediately and the retry loop floods the push provider, which rate-limits the account and stops all push notifications; the primary is in the deploy review, assumes the page is noise from the deploy's own alerts, and acks 1m late against the `fast` policy's 2m window — the first scenario exercising a late ack on the `fast` policy, with no miss and no escalation, so the late ack keeps only half the score (47/100, 129.6% of the monthly error budget burned) and the run's chain records the first impact stage, with the stages spelling out the retry flood spreading (retries flooding the provider to rate-limiting to notifications fully down).

0.41.0 — New scenario `key-rotation`: a scheduled KMS key rotation retires the old data key before the new one has propagated to every payments worker, so stored card tokens can no longer be decrypted and saved-card checkouts fail; the on-call is mid-handover on another incident bridge and acks 2m late against the `sev1` policy's 3m window — the first scenario exercising a late ack on the `sev1` policy, with no miss and no escalation, so the late ack keeps only a third of the score (29/100, 185.2% of the monthly error budget burned) and the run's chain records the first impact stage, with the stages spelling out the token failure spreading (saved-card checkouts failing to checkout failing to payments blocked).

0.40.0 — New scenario `fraud-rules-misfire`: a fraud-rules update shipped to the payments fraud service starts declining every legitimate card payment as suspected fraud — checkout itself is up, but no payment goes through, so revenue stops; the primary is in the rules-deploy review with their phone on silent and misses the page, and the secondary acks in 2m, inside the fast policy's 2m window, then rolls back the rules update — the first scenario designed for the `fast` policy, so the chain fires after just 2m and the incident is acked in 4m with the full credit kept (76/100, 157.4% of the monthly error budget burned), and the impact grows across both stages (payments declining to checkout blocked).

0.39.0 — New scenario `cdn-purge-failure`: a bad deploy ships new asset references and the CDN purge that should clear the old ones silently fails — the purge API returns 200 and the dashboard says purged, but nothing is invalidated, so users see mixed old and new content and support tickets spike; the primary does not believe the page at first and acks 3m late — the first scenario exercising a late ack by the primary, with no miss and no escalation, so the late ack keeps only 40% of the score (34/100, 88.0% of the monthly error budget burned) and the run's chain records the first impact stage, with the stages spelling out the stale-content spread (mixed old/new content to stale checkout assets to widespread stale content).

0.38.0 — New scenario `poison-pill`: a single malformed billing event keeps crashing every consumer that reads it, so the queue depth grows while throughput is zero; the alert storm buries the primary's page, so the primary misses and the secondary acks on time in 4m, then dead-letters the bad message and restarts the consumers — the first scenario exercising a single miss with an on-time ack on a high-severity (not critical) service with a 99.5% SLO, with the impact growing across both stages (messages backing up to billing events stuck) and the full ack credit kept (59/100, 27.3% of the monthly error budget burned).

0.37.0 — New scenario `network-partition`: the link between the us-east and us-west datacenters drops, cutting the services on each side off from each other; the pages go to responders whose paging tooling and bastion sit on the unreachable side, so the primary and the secondary both miss and the manager picks it up on time and fails traffic over to one datacenter — the first scenario exercising two misses with an on-time ack, with the impact growing across all three stages (cross-region timeouts to orders stuck to a split-brain risk) and the full ack credit kept (33/100, 145.8% of the monthly error budget burned).

0.36.0 — New scenario `db-failover`: the primary database goes down and the automatic failover does not fire; the primary and the secondary both miss the page and the manager acks 2m late, then starts the manual failover to the replica, which completes partway through mitigation — the first scenario exercising two misses and a late ack together, with the impact growing across all three stages (24/100, 287.0% of the monthly error budget burned).

0.35.0 — New scenario `config-push`: a bad config push (not a code deploy) flips the checkout traffic split to a decommissioned pool; the primary misses the page and the secondary acks 3m late, so the run exercises a miss and a late ack together — the impact grows from checkout errors rising to checkout down in every region, and the late ack keeps only 40% of the score (25/100, 99.5% of the monthly error budget burned).

0.34.0 — New scenario `sso-outage`: the identity provider fails
every login, but the pages go to a stale on-call rotation, so every
level misses and the incident ends unacked with a score of 0 — the
first built-in scenario where nobody acks, so the library now
exercises the unacked path (whole chain missed, impact growing from
logins failing to sessions expiring, debrief naming every missed
responder and adding a fallback-page action) with a real scenario
instead of only through scenario files.

0.33.0 — Postmortem and bundle support for shifts: `postmortem
<saved-shift.json>` renders the shift postmortem — the shift
summary, one row per incident that ran and one per skipped incident,
the shift-level findings and action items, then one section per
incident that ran with that incident's own debrief findings — as
HTML or PDF, and `bundle <saved-shift.json>` packages the shift JSON
with that HTML postmortem and a manifest carrying the shift's score,
total burn and the incidents that ran and were skipped, validated the
same way a run bundle is (the shift re-loads, the hashes match, and
the postmortem covers every incident in the shift).

0.32.0 — Multi-incident shift with a shared error budget: `shift
<scenario>...` runs several incidents back-to-back against one shared
budget from a single SLO (`--slo`, or the first scenario's SLO by
default) — burn accumulates across incidents, and when the cumulative
burn reaches 100% the shift ends early, the remaining incidents are
skipped and score 0, so the shift score (mean points over every
scheduled incident) scores down for a spent budget. The shift JSON
records the shared SLO, budget minutes, total burn, shift points and
per-incident burn/cumulative burn, and `replay`, `debrief`, `compare`
and `stats` all accept saved shift files.

0.31.0 — On-call rota: `run` / `drill` take `--rota-file PATH` (a
JSON file mapping each role to a weekly rotation list of responder
names, see `examples/rota.json`) and `--rota-week N`, and page
whoever is on call for that week — the name at position `N %
len(names)` in each role's list, wrapping around, so the pager
moves to the next person each week. With no `--rota-week` the run
uses the current ISO calendar week. A role the rota does not cover
keeps the policy's responder; only names change, never roles, order
or ack timeouts, so a rota run scores like the same run without one.
The week is printed in the human-readable output and recorded in
`run --json` output (top-level `rota_week`, `null` without a rota
file), `replay` re-prints it, and a `what-if` replay keeps it when
it keeps the original policy and drops it when the policy is swapped.

0.30.0 — PDF postmortem export: `postmortem <saved-run.json>
--format pdf --out file.pdf` renders the same postmortem the HTML
export carries (score and grade, timeline, per-responder timings
from the escalation chain, hints used with what each one cost,
findings and action items with owners, plus the what-if provenance
box for a saved `what-if --json` file) as a readable multi-page PDF.
The writer is hand-rolled and standard library only — Letter pages,
Helvetica and Helvetica-Bold, no embedded fonts, no new dependency
— with text wrapped to the page width and flowed across pages, each
page footered with the generator and the page number; `--out` is
required, since a PDF cannot be printed as text. Text outside
Latin-1 is folded to ASCII lookalikes and parentheses and
backslashes are escaped, so scenario text can never break the file.

0.29.0 — Shareable postmortem bundle: `bundle <saved-run.json>`
packages a saved run into one zip — `run.json` (the saved run,
verbatim), `postmortem.html` (the HTML postmortem) and `manifest.json`
(incident-lab version, incident and score, seed and difficulty, and
the what-if overrides and points delta when the source is a what-if
replay, plus a SHA-256 hash and size for every other member). A
what-if file bundles its replay as `run.json` and its base run as
`base-run.json`, so the comparison stays replayable. The bundle is
validated as it is created (the written zip is re-opened, every hash
is re-checked, `run.json` is loaded back through `replay` to prove it
re-imports) and a failing bundle is deleted, never left behind;
`bundle --check <bundle.zip>` runs the same validation on a bundle
someone shared. After unzipping, the run is a plain saved run, so
`replay`, `debrief` and `postmortem` all work on it.

0.28.0 — HTML postmortem export: `postmortem <saved-run.json>` renders
the debrief as a self-contained HTML page (inline CSS, no JavaScript,
no external resources) with the score and grade, the timeline, a
per-responder timings table from the escalation chain, the hints used
with what each one cost, findings and action items with owners; a saved
`what-if --json` file renders its replay with a provenance box (the
overrides, the points delta and the base run's score), `--out PATH`
writes the page to a file instead of printing it, and every string from
the run is escaped.

0.27.0 — error-budget burn: every scenario carries an SLO target
(`slo_percent`, for example 99.9% for `payments-db`), and the run
reports the downtime (declaration to mitigated) as a percentage of
the monthly error budget that SLO allows in a 30-day month — over
100% means one incident spent the whole month's budget (`disk-full`
burns 53.2%, `payments-outage` on the `sev1` policy burns 143.5%).
The run output shows the downtime and the burn, `run --json` carries
`slo_percent`, `downtime_min` and `error_budget_burn_pct` on the
score, `debrief` flags a burn over 100% with an action to review the
SLO and the response, `compare` diffs the burn between two runs,
`stats` reports the mean burn, `what-if` recomputes it from the
replayed delays, and drills record it too. Scenario files can set
their own `slo_percent` (90 up to but not including 100); `template`
prints it, and a scenario without one reports no burn.

0.26.0 — SEV-1 scenario with a multi-level escalation chain:
`payments-outage` (payments API fully down, on-call and senior miss,
incident commander acks in 4m) with a new `sev1` policy (on-call 3m,
senior 5m, incident commander 10m), and the escalation chain recorded
in `run --json` (one step per level walked: responder, ack timeout,
acked or missed, impact in effect when paged) — scenarios can carry
`impact_stages`, so the impact grows with every missed level and the
escalation event says so (`impact now: ...`); `replay` re-prints the
chain, `debrief` adds a finding and an action when the impact grew,
`compare` diffs the two runs' chains, `stats` records the impact each
run ended at and counts the runs whose impact grew, `what-if` keeps
the original run's impact stages, and a drill records the chain the
same way `run` does.

0.25.0 — per-operator drill history: `drill --operator NAME` records
the drill (finished or abandoned) in a history file
(`~/.incident-lab/history.json` by default, `--history-file PATH` to
point elsewhere), and `history --operator NAME` shows that operator's
runs in order with their scores, grades and response times, plus a
summary — runs, mean and best score, first score vs latest, and a
trend (improving / declining / steady, from the second half of their
runs against the first); plain `history` summarises every operator,
one line each, and `--json` prints either view as JSON. A drill
without `--operator` records nothing; only drills are recorded, never
`run`, because `run` plays fixed behaviour, not an operator's
decisions.

0.24.0 — interactive `hint` during a drill: type `hint` at any drill
prompt to ask for the scenario's next known-good action when stuck,
drawn in order and continuing after any hints asked for up front
with `drill --hints N`, each costing 5 points off the final score
exactly like `run --hints`; the hint is printed on stderr with the
milestone that is next and what the scoring rewards at this point,
and recorded in the drill's JSON like an up-front hint, so `replay`,
`debrief`, `compare` and `stats` all see it — a drill that asks for
a hint scores the same as a `run` that asked for the same hint.
When the scenario's hints run out, `hint` says so and costs nothing;
a scenario with no hints offers no `hint` command.

0.23.0 — interactive drill mode: `incident-lab drill <scenario>`
plays an incident step by step with the operator deciding when to
ack, mitigate and resolve (`ack N` / `wait`, `mitigate N`,
`resolve N`, `quit`), with the same timeouts, late-ack credit and
scoring as `run` — a drill making the same decisions as a `run`
scores the same; scripted input via `--input PATH` or piped stdin,
prompts on stderr so `drill --json` stays parseable, `--out PATH`
writes the result as JSON, and quit/EOF ends the drill cleanly with
a partial run (timeline plus an `abandoned` event, scored on the
milestones reached) in the same JSON shape as `run`, so `replay`,
`debrief`, `compare` and `stats` all work on drill runs, and a
debrief of a partial drill says the incident was never mitigated or
resolved instead of claiming nobody acked.

## Roadmap

- [x] Escalation policies and timeline replay (0.1.0)
- [x] `run --json` prints the full result as JSON (0.2.0)
- [x] Named policies: `--policy fast` with tighter ack timeouts (0.3.0)
- [x] Custom policies from a JSON file (`--policy-file`) (0.4.0)
- [x] More scenarios (queue backlog, DNS outage) (0.5.0)
- [x] `replay` command: re-print a timeline from a saved `--json` run (0.6.0)
- [x] Per-level ack timeouts on the command line (0.7.0)
- [x] Late-ack partial credit: linear decay to zero at 2x the timeout (0.8.0)
- [x] `--seed N` for randomized ack delays: reproducible runs (0.9.0)
- [x] `--jitter LO-HI` for a configurable seeded ack-delay jitter range (0.10.0)
- [x] Seeded jitter for mitigate and resolve delays, recorded in JSON, replay round-trips (0.11.0)
- [x] Multi-seed batch mode: `--seeds 1,2,3` or `--seeds 1-5` runs the same scenario per seed and reports the score distribution (mean/min/max/median, per-seed scores) in human output and `--json` (0.12.0)
- [x] Debrief/postmortem report generator: `debrief <saved-run.json>` writes a structured postmortem (summary with score and grade, timeline, what went well / badly, action items with owners) as Markdown or `--json`, every finding derived from the run (0.13.0)
- [x] Shareable incident templates: `template <scenario>` prints a scenario as JSON, `run --scenario-file` loads named scenarios from a JSON file (file wins over built-in names), validated like `--policy-file` (0.14.0)
- [x] Difficulty ladder: `run --difficulty easy|normal|hard` (or 1/2/3) scales ack timeouts (×1.5 / ×1.0 / ×0.6), scoring targets (ack grace 8/5/3m, mitigate grace 20/15/10m) and the default seeded jitter (0-0 / 0-1 / 0-3), records the difficulty in `run --json`, and `replay`/`debrief` show it (0.15.0)
- [x] Run comparison: `compare <run-a.json> <run-b.json>` diffs two saved runs side by side (score deltas per metric, timeline diff of shared-event time shifts plus events only one run has), human form or `--json`, flags different scenarios/policies, unreached milestones show as `-` (0.16.0)
- [x] Hints: `run --hints N` asks for N hints during a run, drawn in order from the scenario's known-good next actions (each built-in scenario carries 2-3, scenario files can add their own, `template` prints them); each hint costs 5 points off the final score and is recorded in `run --json` and shown again by `replay` (0.17.0)
- [x] Stats: `stats <run.json>...` aggregates saved runs (score spread, mean response times, acked/resolved counts, escalations, hints used, grade counts, per-scenario means), human form or `--json`, flags mixed scenarios (0.18.0)
- [x] What-if replay: `what-if <saved-run.json> --ack-timeout N | --ack-timeouts ... | --difficulty X` re-simulates a saved run with overridden parameters and shows how the score and grade would have changed (human form or `--json`); the incident's behaviour is rebuilt from the saved run's own recorded delays, a seeded run's jitter is not drawn again, hints are kept, and the original run file is never modified (0.19.0)
- [x] What-if replay against a different named policy: `what-if <saved-run.json> --policy <name>` (built-in, or from `--policy-file`) re-simulates the saved run under that policy and shows how the score and grade would have changed; the new policy's timeouts are scaled to the original run's difficulty unless `--difficulty` is also given, an unknown policy name fails with exit code 2, and the original run file is never modified (0.20.0)
- [x] Compare and stats accept what-if replay outputs: `compare` and `stats` take saved `what-if --json` files alongside normal runs, compare what-if replays against each other and against their base runs, and aggregate what-if runs in stats, flagging them as what-if with their overrides and points delta recorded; a what-if file whose points delta does not match its runs' scores is rejected (0.21.0)
- [x] Policy template command: `policy-template [name]` prints a built-in policy as a starter JSON policy file (or writes it with `--out PATH`), ready to edit and pass back with `--policy-file`; the template is validated through the policy loader so it always loads cleanly (0.22.0)
- [x] Interactive drill mode: `drill <scenario>` plays an incident step by step with the operator deciding when to ack, mitigate and resolve (`ack N` / `wait`, `mitigate N`, `resolve N`, `quit`), same timeouts, late-ack credit and scoring as `run`; scripted input via `--input PATH` or piped stdin, prompts on stderr so `drill --json` stays parseable, `--out PATH` writes the JSON result, and quit/EOF ends the drill cleanly with a partial run (timeline plus an `abandoned` event, scored on the milestones reached) in the same JSON shape as `run`, so `replay`, `debrief`, `compare` and `stats` all work on drill runs (0.23.0)
- [x] Interactive `hint` during a drill: type `hint` at any drill prompt to ask for the scenario's next known-good action when stuck (costs 5 points, like `run --hints`), drawn in order and continuing after any up-front `--hints`, printed with the next milestone and what the scoring rewards at that point, and recorded in the drill's JSON exactly like an up-front hint, so `replay`, `debrief`, `compare` and `stats` all work on drill runs with mid-drill hints (0.24.0)
- [x] Per-operator drill history: `drill --operator NAME` records the drill (finished or abandoned) in a history file (`~/.incident-lab/history.json` by default, `--history-file PATH` to point elsewhere), and `history --operator NAME` shows that operator's runs in order with scores, grades and response times plus a summary (runs, mean and best score, first vs latest, trend from the second half of runs against the first); plain `history` summarises every operator, `--json` prints either view as JSON, and a drill without `--operator` records nothing (0.25.0)
- [x] SEV-1 scenario with a multi-level escalation chain: `payments-outage` with a `sev1` policy (on-call 3m, senior 5m, incident commander 10m), impact stages that grow with every missed level, and the escalation chain recorded in `run --json` and shown by `replay`, `debrief`, `compare` and `stats`; `what-if` keeps the original run's impact stages and drills record the chain too (0.26.0)
- [x] Error-budget burn: every scenario carries an SLO target (`slo_percent`), and the run reports the downtime (declaration to mitigated) as a percentage of the monthly error budget that SLO allows in a 30-day month — over 100% means one incident spent the whole month's budget; shown in `run` output and `run --json`, flagged by `debrief` when over 100%, diffed by `compare`, averaged by `stats`, recomputed by `what-if`, recorded by drills, and settable per scenario in scenario files (0.27.0)
- [x] HTML postmortem export: `postmortem <saved-run.json>` renders the debrief as a self-contained HTML page (inline CSS, no JavaScript, no external resources) with the score and grade, the timeline, a per-responder timings table from the escalation chain, the hints used with what each one cost, findings and action items with owners; a saved `what-if --json` file renders its replay with a provenance box (the overrides, the points delta and the base run's score), `--out PATH` writes the page to a file, and every string from the run is escaped (0.28.0)
- [x] Shareable postmortem bundle: `bundle <saved-run.json>` packages the run JSON (verbatim), the HTML postmortem and a manifest with provenance (incident-lab version, incident and score, seed and difficulty, what-if overrides and points delta when the source is a what-if replay) and a SHA-256 hash of every other member into one zip, validated as it is created (hashes re-checked, `run.json` loaded back through `replay` to prove it re-imports, a failing bundle deleted); a what-if file bundles its replay as `run.json` and its base run as `base-run.json`; `bundle --check <bundle.zip>` validates a shared bundle, and the unzipped run works with `replay`, `debrief` and `postmortem` (0.29.0)
- [x] PDF postmortem export: `postmortem <saved-run.json> --format pdf --out file.pdf` renders the same postmortem as the HTML export (score and grade, timeline, per-responder timings, hints with cost, findings and action items, what-if provenance) as a readable multi-page PDF, hand-rolled and standard library only (Letter pages, Helvetica, no embedded fonts, no new dependency), text wrapped and flowed across pages with a footer on each; `--out` is required, non-Latin-1 text folds to ASCII lookalikes, and parentheses and backslashes are escaped (0.30.0)
- [x] On-call rota: `run` / `drill` take `--rota-file PATH` (a JSON file mapping each role to a weekly rotation list of responder names) and `--rota-week N`, and page whoever is on call for that week — the name at position `N % len(names)` per role, wrapping around; with no `--rota-week` the run uses the current ISO calendar week; a role the rota does not cover keeps the policy's responder, only names change, never roles, order or timeouts; the week is printed in the human-readable output and recorded in `run --json` (top-level `rota_week`), `replay` re-prints it, and a `what-if` replay keeps it when it keeps the original policy and drops it when the policy is swapped (0.31.0)
- [x] Multi-incident shift with a shared error budget: `shift <scenario>...` runs several incidents back-to-back against one shared budget from a single SLO (`--slo`, or the first scenario's SLO by default) — burn accumulates across incidents in the shift, and when the cumulative burn reaches 100% the shift ends early, the remaining incidents are skipped and score 0, so the shift score (mean points over every scheduled incident) scores down for a spent budget; the shift JSON records the shared SLO, budget minutes, total burn, shift points and per-incident burn/cumulative burn, each incident's run is an ordinary single-run result, and `replay`, `debrief`, `compare` and `stats` all accept saved shift files (debrief writes a shift postmortem, compare diffs two shifts at shift level, stats counts each incident in a shift as a run) (0.32.0)
- [x] Unacked-incident scenario: `sso-outage` — the identity provider fails every login while the pages go to a stale on-call rotation, so every level misses, the impact grows from logins failing to sessions expiring, and the incident ends unacked with a score of 0; the first built-in scenario where nobody acks, so the unacked path (whole chain missed, debrief naming every missed responder plus a fallback-page action) is exercised by a real scenario, with hints and an SLO like the rest of the library (0.34.0)
- [x] Late-ack scenario: `config-push` — a bad config push (not a code deploy) flips the checkout traffic split to a decommissioned pool; the primary misses the page and the secondary acks 3m late, so the run exercises a miss and a late ack together — the impact grows from checkout errors rising to checkout down in every region, the debrief names the 3m lateness and the 40% credit kept, and the incident scores 25/100 while burning 99.5% of the monthly error budget; with hints and an SLO like the rest of the library (0.35.0)
- [x] DB-failover scenario: `db-failover` — the primary database goes down and the automatic failover does not fire; the primary and the secondary both miss the page and the manager acks 2m late, then starts the manual failover to the replica, which completes partway through mitigation — the first scenario exercising two misses and a late ack together, with the impact growing across all three stages (writes failing to orders down to failover in progress), and the late ack keeps 80% of the score, so the incident scores 24/100 while burning 287.0% of the monthly error budget; with hints and an SLO like the rest of the library (0.36.0)
- [x] On-time-ack-after-misses scenario: `network-partition` — the datacenter link drops and the pages go to responders whose paging tooling sits on the unreachable side, so the primary and the secondary both miss and the manager acks on time and fails traffic over to one datacenter; the first built-in scenario exercising two misses with an on-time ack, so the impact grows across all three stages (cross-region timeouts to orders stuck to a split-brain risk) while the full ack credit is kept, and the incident scores 33/100 while burning 145.8% of the monthly error budget; with hints and an SLO like the rest of the library (0.37.0)
- [x] Single-miss scenario: `poison-pill` — one malformed billing event crash-loops the consumers, so the queue depth grows while throughput is zero; the alert storm buries the primary's page, so the primary misses and the secondary acks on time in 4m, then dead-letters the bad message and restarts the consumers; the first built-in scenario exercising a single miss with an on-time ack on a high-severity service with a 99.5% SLO, so the impact grows across both stages (messages backing up to billing events stuck) while the full ack credit is kept, and the incident scores 59/100 while burning 27.3% of the monthly error budget; with hints and an SLO like the rest of the library (0.38.0)
- [x] Fast-policy scenario: `fraud-rules-misfire` — a fraud-rules update declines every legitimate card payment, so revenue stops while checkout itself is up; the primary misses the page (phone on silent in the rules-deploy review) and the secondary acks in 2m, inside the fast policy's 2m window, then rolls back the rules update; the first built-in scenario designed for the `fast` policy, so the chain fires after just 2m and the incident is acked in 4m with the full ack credit kept, and the impact grows across both stages (payments declining to checkout blocked), and the incident scores 76/100 while burning 157.4% of the monthly error budget; with hints and an SLO like the rest of the library (0.40.0)
- [x] SEV-1 late-ack scenario: `key-rotation` — a scheduled KMS key rotation retires the old data key before the new one has propagated to every payments worker, so stored card tokens can no longer be decrypted and saved-card checkouts fail; the on-call is mid-handover on another incident bridge and acks 2m late against the sev1 policy's 3m window, then rolls the rotation back; the first built-in scenario exercising a late ack on the `sev1` policy, with no miss and no escalation, so the late ack keeps only a third of the score and the incident scores 29/100 while burning 185.2% of the monthly error budget, and the impact stages spell out the token failure spreading (saved-card checkouts failing to checkout failing to payments blocked); with hints and an SLO like the rest of the library (0.41.0)
- [x] Fast-policy late-ack scenario: `retry-storm` — a bad deploy to the push notification service drops the backoff between delivery retries, so every failed push is retried immediately and the retry loop floods the push provider, which rate-limits the account and stops all push notifications; the primary is in the deploy review, assumes the page is noise from the deploy's own alerts, and acks 1m late against the fast policy's 2m window, then kills the retry loop and drains the queue; the first built-in scenario exercising a late ack on the `fast` policy, with no miss and no escalation, so the late ack keeps only half the score and the incident scores 47/100 while burning 129.6% of the monthly error budget, and the impact stages spell out the retry flood spreading (retries flooding the provider to rate-limiting to notifications fully down); with hints and an SLO like the rest of the library (0.42.0)
- [x] Primary-late-ack scenario: `cdn-purge-failure` — a bad deploy ships new asset references and the CDN purge silently fails, so users see mixed old and new content and support tickets spike; the purge dashboard says purged, so the primary does not believe the page at first and acks 3m late, then forces a full invalidation and ships versioned asset URLs; the first built-in scenario exercising a late ack by the primary, with no miss and no escalation, so the late ack keeps only 40% of the score and the incident scores 34/100 while burning 88.0% of the monthly error budget, and the impact stages spell out the stale-content spread (mixed old/new content to stale checkout assets to widespread stale content); with hints and an SLO like the rest of the library (0.39.0)
- [x] Per-region verification costs for `cdn-purge-failure`: the purge is confirmed from a cold edge node in every region at the price each region's distance charges — a cold edge node fetches the new asset in 2m in us-east, 4m in us-west, 6m in eu-west and 8m in ap-southeast, where the cold edge node has to pull the new asset across the Pacific before the check can confirm it — so its checks land at 10m, 14m, 20m and 28m for a 20m total, 8m more than the 3m default, and the verified run scores 30/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 32; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `key-rotation` costs do (0.47.0)
- [x] Per-region verification costs for `disk-full`: the reclaimed space is confirmed region by region at the price each region's fleet charges — the storage team confirms the volume in 3m in us-east, where the fleet is smallest, 5m in us-west and 9m in eu-west, where the fleet is largest and the team confirms each host's volume before signing off — so its checks land at 6m, 11m and 20m for a 17m total, 8m more than the 3m default, and the verified run scores 88/100 (mitigation 40m, 92.6% of the monthly error budget burned) where the default-cost run scored 92; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `config-push` costs do (0.50.0)
- [x] New scenario `cache-poisoning`: a bad deploy writes cache entries with a key format that drops the tenant segment, so entries collide across stores and shoppers see another store's prices and cart contents; the primary misses the page (buried under cache-eviction alerts) and the secondary acks 2m late, so the late ack keeps only 60% of the score and the incident scores 39/100 while burning 97.2% of the monthly error budget, and the impact grows across both stages (stale prices served to checkout charging wrong prices); verifying fresh prices costs 4m/6m/9m by region for a 19m total, 10m more than the 3m default, and the verified run scores 33/100 (mitigation 61m, 141.2% of the monthly error budget burned) where the default-cost run scored 36; with hints and an SLO like the rest of the library (0.54.0)
- [x] New scenario `vault-outage`: the secrets manager loses quorum on its storage backend, so every secret fetch errors, any service that restarts crash-loops on startup and no deploy can ship; the primary misses the page (buried under crash-loop alerts) and the secondary misses too (in the storage-backend review), and the manager acks 3m late against the fast policy's 5m window, so the late ack keeps only 40% of the score and the incident scores 20/100 while burning 97.2% of the monthly error budget — the first built-in run exercising two misses with a late ack on the fast policy, with the impact growing across all three stages (secret fetches failing to services restarting without secrets to vault failover in progress); verifying a test secret fetches costs 2m/5m/9m by region for a 16m total, 7m more than the 3m default, and the verified run scores 17/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 18; with hints and an SLO like the rest of the library (0.58.0)
- [x] New scenario `payment-processor-outage`: the third-party card processor goes down, so every card authorization errors and checkout cannot take payments at all — the team has to decide whether to wait for the vendor to recover, fail over to the secondary processor (cards only, no wallets, a degraded path) or shed load by queueing checkouts; the primary misses the page (buried under checkout-error alerts) and the secondary acks 2m late, so the late ack keeps only 60% of the score and the incident scores 40/100 while burning 92.6% of the monthly error budget — and the impact grows across both stages (card payments failing to checkouts queueing); verifying a test charge clears costs 3m/6m/9m by region for an 18m total, 9m more than the 3m default, and the verified run scores 34/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 37; with hints and an SLO like the rest of the library (0.57.0)
- [x] New scenario `feature-flag-misfire`: a feature-flag rollout meant for 5% of users instead enables the unfinished checkout for everyone, because the flag evaluation service misreads the rollout percentage after a bad deploy; the primary misses the page (buried under flag-evaluation error alerts) and the secondary acks in 4m, on time, so the full ack credit is kept and the incident scores 69/100 while burning 90.3% of the monthly error budget — and the impact grows across both stages (shoppers hitting the unfinished checkout to checkout down for everyone); verifying the flag is off costs 3m/5m/7m/10m by region for a 25m total, 13m more than the 3m default, and the verified run scores 57/100 (mitigation 64m, 148.1% of the monthly error budget burned) where the default-cost run scored 63; with hints and an SLO like the rest of the library (0.56.0)
- [x] New scenario `webhook-outage`: the third-party webhook provider goes down, so outbound event deliveries fail and queue up while the retries back off; the primary misses the page (buried under delivery-failure alerts) and the secondary acks 1m late, so the late ack keeps 80% of the score and the incident scores 51/100 while burning 106.5% of the monthly error budget — enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it — and the impact grows across both stages (deliveries failing to customers missing events); verifying a test delivery costs 3m/5m/8m by region for a 16m total, 7m more than the 3m default, and the verified run scores 45/100 (mitigation 62m, 143.5% of the monthly error budget burned) where the default-cost run scored 47; with hints and an SLO like the rest of the library (0.55.0)
- [x] Per-region verification costs for `dns-outage`: the failover is confirmed region by region at the price each region's DNS propagation charges — a test lookup resolves in 2m in us-east, where the backup provider's nameservers answer fastest, 5m in us-west and 8m in eu-west, where resolvers hold the old SERVFAIL longest on their TTLs — so its checks land at 10m, 15m and 23m for a 15m total, 6m more than the 3m default, and the verified run scores 58/100 (mitigation 63m, 1458.3% of the monthly error budget burned) where the default-cost run scored 61; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `poison-pill` costs do (0.53.0)
- [x] Per-region verification costs for `network-partition` and `poison-pill`: the failover is confirmed region by region at the price each region's partition charges — a test checkout completes in 2m in us-east, where traffic already routes, 6m in us-west, across the healed link, and 9m in eu-west, where the partition spans the most AZs — so `network-partition`'s checks land at 20m, 26m and 35m for a 17m total, 8m more than the 3m default, and the verified run scores 25/100 (mitigation 80m, 185.2% of the monthly error budget burned) where the default-cost run scored 29; and the dead-lettered queue is confirmed draining region by region at the price each region's rollout charges — a test billing event processes cleanly in 2m in us-east, 4m in us-west and 8m in eu-west, where the bad deploy rolled out widest — so `poison-pill`'s checks land at 11m, 15m and 23m for a 14m total, 5m more than the 3m default, and the verified run scores 52/100 (mitigation 73m, 33.8% of the monthly error budget burned) where the default-cost run scored 55; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `db-failover` costs do (0.52.0)
- [x] Per-region verification costs for `db-failover`: the failover is confirmed region by region at the price each region's fleet charges — the storage team confirms the reclaimed volume in 3m in us-east, where the fleet is smallest, 5m in us-west and 9m in eu-west, where the fleet is largest and the team confirms each host's volume before signing off — so its checks land at 25m, 30m and 39m for a 17m total, 8m more than the 3m default, and the verified run scores 17/100 (mitigation 79m, 365.7% of the monthly error budget burned) where the default-cost run scored 20; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `disk-full` costs do (0.51.0)
- [x] Per-region verification costs for `config-push`: the rollback is confirmed region by region at the price each region's config propagation charges — the edge-config agents pull the new config in 2m in us-east, where the config service lives, 4m in us-west and 7m in eu-west, where the agents poll on a slower schedule and hold the bad traffic split in cache longest — so its checks land at 15m, 19m and 26m for a 13m total, 4m more than the 3m default, and the verified run scores 23/100 (mitigation 56m, 129.6% of the monthly error budget burned) where the default-cost run scored 24; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `retry-storm` costs do (0.49.0)
- [x] Per-region verification costs for `retry-storm`: the fix is confirmed region by region at the price each region's push gateway charges — a test push clears in 2m in us-east, 5m in us-west and 8m in eu-west, where the provider's European gateway is still draining the retry backlog before it accepts a fresh test push — so its checks land at 5m, 10m and 18m for a 15m total, 6m more than the 3m default, and the verified run on the fast policy scores 43/100 (mitigation 43m, 199.1% of the monthly error budget burned) where the default-cost run scored 44; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cdn-purge-failure` costs do (0.48.0)
- [x] Per-region verification costs for `key-rotation`: the KMS key rollback is confirmed region by region at the price each region's key propagation charges — a saved-card test payment decrypts in 2m in us-east, 4m in us-west and 8m in eu-west, where workers cache the key version longest — so its checks land at 7m, 11m and 19m for a 14m total, 5m more than the 3m default, and the verified run on the sev1 policy scores 27/100 (mitigation 54m, 250.0% of the monthly error budget burned) where the default-cost run scored 28; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `fraud-rules-misfire` costs do (0.46.0)
- [x] Slow-far-region scenario: `waf-rules-block` — a WAF rules update blocks legitimate checkout traffic, the primary acks in 2m on time and the rollback itself takes 13m, so without verification the incident mitigates in 15m, exactly inside the 15m grace, and scores 100/100 (grade A); but the rollback is only real once it is confirmed in every region, and the ap-southeast edge PoP only pulls WAF rules every 15 minutes, so checking the fix there takes 14m, for a 22m total, and the verified run mitigates in 37m and scores 89/100 (grade B) — the slow far region costs a whole grade (0.45.0)
- [x] Per-region verification costs vary by region: scenarios can give each region its own verification cost with `verify_delay_min_by_region` (a region with no cost of its own costs the 3m default, so existing behaviour is unchanged where no costs are given), and `fraud-rules-misfire` prices its regions that way — a test payment clears in 2m in us-east and us-west but takes 5m in eu-west, so its checks land at 9m, 11m and 16m for a 9m total; `run --json` records the costs in top-level `verify_delay_min_by_region`, scenario files can set them (validated, and `template` prints them), a `what-if` replay re-verifies at the base run's costs, `drill` verifies at the same per-region costs as `run`, and `run` and the postmortem name each region's cost when they differ, while `compare`, `stats` and `bundle` keep carrying the total verify delay — and a run saved before 0.44.0 replays at the 3m default (0.44.0)
- [x] Per-region purge verification as a what-if dimension: scenarios carry `regions` (`cdn-purge-failure` four, `fraud-rules-misfire` and `key-rotation` three each), and `run` / `drill` / `shift` take `--verify-purge per-region` to confirm the fix in every region before the incident is declared mitigated (3m per region, one `verified` timeline event each, recorded as `score.verify_delay_min`); `what-if --verify-purge per-region|off` replays a saved run with verification on or off — `cdn-purge-failure` goes from 34/100 unverified to 32/100 verified, mitigation 38m → 50m, burn 88.0% → 115.7% — and `debrief`, `compare`, `stats`, `postmortem` and `bundle` all carry the verification; verification on a scenario with no regions fails with exit code 2, and a seeded run's verification time is never jittered (0.43.0)
- [x] New scenario `schema-migration`: a deploy runs a schema migration that adds a NOT NULL column with no default, and the ALTER TABLE takes an exclusive lock on the orders table, so every write queues behind the migration and times out and orders stop being placed; the primary misses the page (buried under slow-query alerts) and the senior acks 2m late against the sev1 policy's 5m window, so the late ack keeps only 60% of the score and the incident scores 38/100 while burning 115.7% of the monthly error budget — the first built-in run exercising a miss with a late ack by the second level on the sev1 policy, with the impact growing across both stages (writes queueing to orders failing), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it; verifying a test order writes costs 3m/6m/8m by region for a 17m total, 8m more than the 3m default, and the verified run scores 32/100 (mitigation 67m, 155.1% of the monthly error budget burned) where the default-cost run scored 35; with hints and an SLO like the rest of the library (0.59.0)
- [x] New scenario `email-provider-outage`: the transactional email provider goes down, so password resets, order confirmations and receipts never send, and the team has to fail over to the backup provider and replay the queued mail; the on-call misses the page (buried under delivery-failure alerts) and the senior misses too (on the vendor status call), and the incident commander acks 3m late against the sev1 policy's 10m window, so the late ack keeps only 70% of the score and the incident scores 22/100 while burning 141.2% of the monthly error budget — the first built-in run exercising two misses with a late ack by the third level on the sev1 policy, with the impact growing across all three stages (password resets failing to order confirmations not sending to transactional email fully down), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it; verifying a test email delivers costs 3m/5m/8m by region for a 16m total, 7m more than the 3m default, and the verified run scores 16/100 (mitigation 77m, 178.2% of the monthly error budget burned) where the default-cost run scored 19; with hints and an SLO like the rest of the library (0.60.0)
- [x] New scenario `search-index-corruption`: a bad deploy ships a new analyzer that tokenizes product names wrong, and a disk fault on one shard host corrupts the segments it holds, so queries return stale listings for products that changed days ago, new products never appear in results at all, and some searches return products that have nothing to do with the query — and there is no clean alert, because the queries succeed, they just return the wrong answers, so the team only finds out from user reports and a slow climb in zero-result searches; the on-call misses the page (buried under zero-result-search alerts) and the senior acks 2m late against the sev1 policy's 5m window, so the late ack keeps 60% of the score and the incident scores 36/100 while burning 127.3% of the monthly error budget — with the impact growing across all three stages (results going stale to results coming back wrong to search becoming unusable), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it; verifying a sample of known queries returns the right results costs 5m/7m/10m by region for a 22m total, 13m more than the 3m default, and the verified run scores 29/100 (mitigation 77m, 178.2% of the monthly error budget burned) where the default-cost run scored 34; with hints and an SLO like the rest of the library (0.62.0)
- [x] New scenario `object-storage-outage`: a bad deploy to the storage gateway corrupts the metadata index the object store uses to address its objects, so the bytes are still on disk but reads cannot find them — product images 404, uploads return 500s and receipts cannot be fetched — and there is no clean alert, because the store's health check only probes the gateway, which still answers, so the team only finds out from broken-image reports and failed uploads, and has to fail over reads to the secondary region's replicated bucket and replay the queued uploads, because a failover without the replay leaves every upload from the outage window lost; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the first built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 86/100 while burning 99.5% of the monthly error budget, just under the whole budget; verifying a sample of known objects returns the right bytes costs 4m/6m/9m by region for a 19m total, 10m more than the 3m default, and the verified run scores 77/100 (mitigation 62m, 143.5% of the monthly error budget burned) where the default-cost run scored 82; with hints and an SLO like the rest of the library (0.63.0)
- [x] Per-region verification costs for `payments-outage`: the failover is confirmed region by region at the price each region's standby payments cluster charges — a test payment clears in 4m in us-east, where the standby cluster is already warm, 7m in us-west, where the standby has to re-register its payment-provider credentials before it can take a test charge, and 11m in eu-west, where the provider's European gateway re-authenticates every queued payment before it clears a fresh one — so its checks land at 18m, 25m and 36m for a 22m total, 13m more than the 3m default, and the verified run scores 26/100 (mitigation 86m, 199.1% of the monthly error budget burned) where the default-cost run scored 32; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cicd-pipeline-outage` costs do (0.69.0)
- [x] Per-region verification costs for `latency-spike`: the fix is confirmed region by region at the price each region's canary checkout charges — a canary checkout has to complete inside the p99 threshold in 3m in us-east, where the checkout fleet is smallest and the canary clears fastest, 6m in us-west and 10m in eu-west, where the slow downstream dependency takes longest to drain its backlog before a clean checkout can be measured — so its checks land at 12m, 18m and 28m for a 19m total, 10m more than the 3m default, and the verified run scores 57/100 (mitigation 63m, 291.7% of the monthly error budget burned) where the default-cost run scored 62; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `payments-outage` costs do (0.70.0)
- [x] Per-region verification costs for `cert-expiry`: the renewal is confirmed region by region at the price each region's edge PoPs charge — a TLS handshake confirms the new cert in 2m in us-east, where the edge PoPs pull the renewed cert fastest, 4m in us-west and 7m in eu-west, where the PoPs hold the old cert longest before they pick up the replacement — so its checks land at 4m, 8m and 15m for a 13m total, 4m more than the 3m default, and the verified run scores 96/100 (mitigation 23m, 53.2% of the monthly error budget burned) where the default-cost run scored 98; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `latency-spike` costs do (0.71.0)
- [x] Per-region verification costs for `deploy-regression`: the rollback is confirmed region by region at the price each region's search fleet charges — a canary search query on the rolled-back version returns good results in 3m in us-east, where the search fleet is smallest and the rollback lands fastest, 5m in us-west and 8m in eu-west, where the search nodes hold the bad version longest before they pick up the rollback — so its checks land at 19m, 24m and 32m for a 16m total, 7m more than the 3m default, and the verified run scores 28/100 (mitigation 77m, 178.2% of the monthly error budget burned) where the default-cost run scored 32; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `cert-expiry` costs do (0.72.0)
- [x] Per-region verification costs for `queue-backlog`: the drain is confirmed region by region at the price each region's downstream charges — a test order clears the queue in 3m in us-east, where the downstream is healthiest and the backlog is shallowest, 6m in us-west and 9m in eu-west, where the downstream is slowest and the backlog is deepest, so the lag takes longest to confirm falling — so its checks land at 7m, 13m and 22m for an 18m total, 9m more than the 3m default, and the verified run scores 84/100 (mitigation 47m, 21.8% of the monthly error budget burned) where the default-cost run scored 89; the costs travel through `run` / `drill` / `shift` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `deploy-regression` costs do (0.73.0)
- [x] Per-region verification costs for `sso-outage`: the failover is confirmed region by region at the price each region's backup IdP charges — a test login clears in 3m in us-east, where the backup IdP's primary region is, 5m in us-west and 8m in eu-west, where sessions must re-validate against the EU directory and take longest to confirm — so its checks land at 5m, 10m and 18m for a 16m total, 7m more than the 3m default, and the verified drill scores 84/100 (mitigation 48m, 222.2% of the monthly error budget burned) where the default-cost drill scored 87; a `run` never reaches the checks — nobody acks, so it still ends unacked at 0/100 — so the costs are exercised through `drill`, and they travel through `drill` / `what-if` / `replay` / `debrief` / `postmortem` / `compare` / `stats` / `bundle` exactly as the `queue-backlog` costs do (0.74.0)
- [x] New scenario `cicd-pipeline-outage`: a bad runner-fleet upgrade takes the CI/CD runners offline and corrupts the job queue's scheduler state, so builds queue and never start, deploys block at the pipeline step and rollbacks are unavailable because the rollback path runs through the same pipeline, while the services already running stay healthy — production looks fine while the team quietly loses the ability to ship anything, which is what makes the incident sneaky: there is no clean alert, because the pipeline dashboard shows jobs queued, not failed, so the team only finds out from a climb in queued builds and engineers reporting that deploys are stuck, and has to fail over to the standby runner fleet and drain the queued jobs through it, because a failover without the drain leaves every queued build and deploy stranded, and the manual deploy path is the only way to ship a hotfix while the queue drains; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the sixth built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 88/100 while burning 90.3% of the monthly error budget; verifying a test pipeline runs green costs 4m/6m/10m by region for a 20m total, 11m more than the 3m default, and the verified run scores 78/100 (mitigation 59m, 136.6% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.68.0)
- [x] New scenario `load-balancer-ingress-outage`: a bad ingress config deploy pushes a routing rule that sends all external traffic to a decommissioned backend pool, so every request 502s or times out at the edge while the services behind the load balancer stay healthy — internal health checks pass and the dashboards stay green, which is what makes the incident sneaky: the platform looks fine while no customer can reach it — and there is no clean alert, because the load balancer's health check only probes the control plane, which still answers, so the team only finds out from a climb in 5xx errors at the edge and customer reports that the site will not load, and has to fail over to the standby ingress and roll the bad config back, because a failover without the rollback leaves the standby serving the same bad routing rule; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the fifth built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 89/100 while burning 85.6% of the monthly error budget; verifying a staged test request through the load balancer succeeds costs 3m/7m/11m by region for a 21m total, 12m more than the 3m default, and the verified run scores 79/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 85; with hints and an SLO like the rest of the library (0.67.0)
- [x] New scenario `kubernetes-control-plane-outage`: the Kubernetes control plane goes down — a bad control-plane upgrade and a disk fault on two etcd members take the API servers offline, so kubectl commands fail, rollouts stick and no new pods can be scheduled, while running workloads keep serving until they need a restart or a new replica, which is what makes the incident sneaky: the platform looks healthy while the fleet quietly loses the ability to change — and there is no clean alert, because the kubelets keep the running pods alive and their health checks pass, so the team only finds out from a climb in failed kubectl commands and stuck rollouts, and has to fail over to the standby control plane and restore etcd from snapshot, because a failover without the restore loses every deployment, service and config the cluster held since the last snapshot; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the fourth built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 87/100 while burning 94.9% of the monthly error budget; verifying a test deploy rolls out and scales costs 3m/6m/10m by region for a 19m total, 10m more than the 3m default, and the verified run scores 78/100 (mitigation 60m, 138.9% of the monthly error budget burned) where the default-cost run scored 83; with hints and an SLO like the rest of the library (0.66.0)
- [x] New scenario `kafka-outage`: the message broker cluster loses quorum — a bad broker deploy and a disk fault on two brokers take the cluster down, so producers cannot publish and consumers stall, and order events stop flowing, while orders are still placed but fulfilment, email and inventory never hear about them, so placed orders sit invisible downstream — and there is no clean alert, because the producers buffer and retry silently and consumer lag climbs slowly, so the team only finds out from customers asking where their order confirmation is, and has to fail over producers and consumers to the standby cluster and replay from the last committed offsets, because a failover without the replay loses every event from the outage window and replaying from the start double-processes orders; the primary acks in 3m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the third built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 91/100 while burning 76.4% of the monthly error budget; verifying a test event publishes and is consumed costs 2m/5m/9m by region for a 16m total, 7m more than the 3m default, and the verified run scores 83/100 (mitigation 49m, 113.4% of the monthly error budget burned) where the default-cost run scored 87; with hints and an SLO like the rest of the library (0.65.0)
- [x] New scenario `container-registry-outage`: the container registry stops serving image pulls — the registry is unreachable, and when it does answer it serves stale or corrupt manifests, so new deploys fail at the pull step, rollbacks are blocked for the same reason, and any node that restarts cannot pull its image and stays down, while running workloads are unaffected until they restart, which is what makes the incident sneaky: the service looks healthy while the fleet quietly loses the ability to change — and there is no clean alert, because the registry's health check only probes the load balancer, which still answers, so the team only finds out from a climb in failed deploys and image-pull errors, and has to fail over pulls to the mirrored registry and promote the cached images, because a failover without the promotion leaves every node pulling from a mirror that never held the images it needs; the primary acks in 4m, on time against the standard policy's 5m window, so there is no miss and no escalation and the full ack credit is kept — the second built-in run whose score is driven by a long mitigation rather than by ack trouble — and the incident scores 88/100 while burning 90.3% of the monthly error budget; verifying a known image pulls and starts costs 3m/6m/11m by region for a 20m total, 11m more than the 3m default, and the verified run scores 78/100 (mitigation 59m, 136.6% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.64.0)
- [x] New scenario `clock-skew`: a bad config push kills the NTP daemon on part of the fleet, so the hosts drift minutes apart — leases expire early and idempotency locks are released while requests are still in flight, so duplicate charges appear; events are timestamped out of order, so checkout state disagrees across regions; and leader election flaps, because nodes that disagree about the time disagree about who holds the lock — and the team has to freeze the election, restart NTP and force a step resync on the drifted hosts, because a slow slew would take hours to close a minutes-wide gap; the on-call misses the page (buried under duplicate-charge alerts) and the senior acks 4m late against the sev1 policy's 5m window, so the late ack keeps only 20% of the score and the incident scores 12/100 while burning 120.4% of the monthly error budget — the first built-in run exercising a miss with a late ack by the second level that keeps just a fifth of the score, with the impact growing across all three stages (leases expiring early to ordering breaking to leader election flapping), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it; verifying every region's clocks agree costs 4m/6m/9m by region for a 19m total, 16m more than the 3m default, and the verified run scores 10/100 (mitigation 71m, 164.4% of the monthly error budget burned) where the default-cost run scored 11; with hints and an SLO like the rest of the library (0.61.0)
- [x] New scenario `backup-restore-failure`: the nightly backup job has been silently failing for six days — the backup health check only probes the scheduler, which still answers, so nobody knew the backups had stopped until the restore console showed no recent snapshots — and a bad deploy corrupts the orders database, so the team has to restore from a six-day-old snapshot and replay six days of write-ahead log, because a restore from the snapshot alone loses six days of orders and the orders that never reached the WAL archive cannot be replayed at all; the primary acks 1m late against the standard policy's 5m window, so the late ack keeps only 80% of the score and the incident scores 67/100 while burning 106.5% of the monthly error budget — the first built-in run exercising a 1m-late ack by the primary, with the impact growing across all three stages (backups failing silently to restore from a stale snapshot to orders lost from the gap), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it; verifying a restored order reads back costs 4m/7m/10m by region for a 21m total, 12m more than the 3m default, and the verified run scores 58/100 (mitigation 67m, 155.1% of the monthly error budget burned) where the default-cost run scored 63; with hints and an SLO like the rest of the library (0.76.0)
- [x] New scenario `rate-limiter-misfire`: a config change to the API gateway's rate limiter drops the global checkout limit from 1000 requests a minute per client to 10, so every checkout request past the tenth answers 429 and no order can complete — and there is no clean alert, because the 429s look like clients retrying too hard at first, so the team has to raise the limit back and drain the queue of throttled requests, because raising the limit without draining the backlog just lets the queued retries re-trigger the limiter and waiting for the limit to refill leaves checkout throttled; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 95/100 while burning 57.9% of the monthly error budget — with the impact growing across all three stages (checkout throttling to orders queueing to checkout failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test checkout clears costs 3m/5m/8m by region for a 16m total, 7m more than the 3m default, and the verified run scores 87/100 (mitigation 41m, 94.9% of the monthly error budget burned) where the default-cost run scored 91; with hints and an SLO like the rest of the library (0.83.0)
- [x] New scenario `cloud-region-outage`: the cloud provider's us-east region goes dark — a power and control-plane event takes every service hosted there down at once, the checkout API, the orders database primary and the queue, so traffic in that region has nowhere to go and orders stop — and there is no clean alert, because the paging path rides the same region that just died, so the primary's page never arrives and the chain moves on after the timeout, and the secondary has to fail traffic over to the surviving region, promote the standby database and re-point DNS, because a failover that still points at a database that is not taking writes leaves checkout reading stale data and waiting for the region to come back leaves checkout down for the whole provider outage; the primary misses the page and the secondary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 69/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (checkout down in us-east to failover queueing to checkout failing everywhere), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test checkout completes through the failover costs 4m/7m/10m by region for a 21m total, 12m more than the 3m default, and the verified run scores 59/100 (mitigation 60m, 138.9% of the monthly error budget burned) where the default-cost run scored 65; with hints and an SLO like the rest of the library (0.84.0)
- [x] New scenario `model-serving-drift`: a retrained recommendations model ships with a training/serving skew — a feature normalised one way in training is normalised another way in serving — so the model scores every shopper wrong and serves recommendations that look plausible, real products at real prices with no errors, but are irrelevant to the shopper, and click-through and conversion quietly slide while the service stays up, fast and green on every dashboard — and it is distinct from the three neighbours it could be confused with: unlike `memory-leak`, which runs on the same service but OOM-kills the pods until nothing answers, while here the pods are healthy and answering fast and only the output is wrong; unlike `deploy-regression` a code change spikes the error rate, while here no code changed, a model artifact changed, and there are no errors at all, only silently wrong output; and unlike `search-index-corruption` the index data is broken and queries return stale or missing results, while here the catalog data is fine and every recommendation is a real product, the ranking model is what scores them wrong — and there is no clean alert, because latency, error rate and pod health are all normal and the model serves 200s for every request, so nobody knows the recommendations went bad until merchandising notices conversion drifting down for days and a sample of served recommendations shows running shoes offered to a shopper buying a crib, and the team has to roll the model back to the previous version and re-validate the feature pipeline, because restarting the service changes nothing — the same skewed model loads again — and waiting for the next weekly retrain leaves another week of shoppers seeing recommendations that do not convert; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 87/100 while burning 97.2% of the monthly error budget — with the impact growing across all three stages (recommendations going irrelevant while the service stays green to conversion drifting down for days to revenue quietly leaking from every product page), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a probe shopper gets relevant recommendations costs 6m/11m/16m by region for a 33m total, 24m more than the 3m default, and the verified run scores 70/100 (mitigation 75m, 173.6% of the monthly error budget burned) where the default-cost run scored 82; with hints and an SLO like the rest of the library (0.98.0)
- [x] New scenario `idempotency-key-collision`: a deploy to the checkout service changed how idempotency keys are generated — the key is now derived from the shopper and the cart total instead of from the order — so two distinct orders from the same shopper for the same amount share one key, and the payment processor treats the second charge as a retry of the first and returns the first order's charge instead of charging the second order, so the second order ships with no payment taken and the first order's receipt is attached to both — and it is distinct from the three neighbours it could be confused with: unlike `dependency-release-breakage` the payments API rejects malformed amounts with loud errors, while here every request succeeds and the processor returns 200 for every charge; unlike `payment-processor-outage` the processor is down and nothing charges, while here the processor is up and charging, it is charging the wrong order; and unlike `webhook-retry-dedup-failure` subscribers process the same event twice, while here no event is duplicated, a second order is never charged at all — and there is no clean alert, because checkout returns 200, the processor returns 200 and no error rate moves, so nobody knows orders are shipping unpaid until finance reconciles the day's shipments against the day's charges and finds orders with no matching payment, and a probe shows two orders sharing one idempotency key, and the team has to restore per-order key generation, redeploy, and reconcile every shipped-but-unpaid order, because restarting the service changes nothing — the same key derivation loads again — and waiting for the next deploy leaves another day of orders shipping without payment; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (orders shipping with no payment taken to finance finding a pile of shipped-but-unpaid orders to revenue leaking from every repeat order at the same amount), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a probe order's charge lands as its own charge costs 4m/8m/13m by region for a 25m total, 16m more than the 3m default, and the verified run scores 75/100 (mitigation 65m, 150.5% of the monthly error budget burned) where the default-cost run scored 83; with hints and an SLO like the rest of the library (0.99.0)
- [x] New scenario `mtls-ca-bundle-lag`: a rotation ships new mTLS client certificates signed by a new CA, but the CA bundle deployed to the service-mesh sidecars lags behind and still trusts only the old CA, so every service that presents the new certificate fails its mutual TLS handshake with a certificate-unknown error — checkout's calls to payments fail and internal traffic answers 503 while each service's own health check stays green and the public edge answers fine — and it is distinct from the three neighbours it could be confused with: unlike `cert-expiry` the public TLS certificate lapses and external clients cannot connect at all, while here the edge certificate is valid and shoppers reach checkout, only the services cannot talk to each other; unlike `key-rotation` saved-card decryption breaks because data was encrypted under a retired key, while here nothing is encrypted or decrypted wrongly, the services reject each other's identity before any request is sent; and unlike `network-partition` the datacenter link drops and traffic physically cannot reach the other side, while here the network is fine and the packets flow, the handshake fails on trust, not on reachability — and there is no clean alert, because every service reports healthy and the failures surface as downstream 503s that each team reads as the other service being down, so nobody knows the mesh itself is broken until someone reads a handshake error in a sidecar log and a probe shows the new certificate being rejected by a peer that still trusts only the old CA, and the team has to push the updated CA bundle to every sidecar and reload it, because restarting a service changes nothing — the same stale bundle loads again — and waiting for the next rotation leaves another day of internal calls failing; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 87/100 while burning 94.9% of the monthly error budget — with the impact growing across all three stages (service-to-service calls failing at the handshake to internal traffic answering 503 across the mesh to orders failing at checkout while the edge stays up), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a probe call between checkout and payments succeeds costs 5m/9m/14m by region for a 28m total, 19m more than the 3m default, and the verified run scores 73/100 (mitigation 69m, 159.7% of the monthly error budget burned) where the default-cost run scored 83; with hints and an SLO like the rest of the library (0.100.0)
- [x] New scenario `db-lock-contention`: a runaway analytics query took an exclusive lock on the orders table, so every checkout write queues behind the lock while reads keep answering fast — the database is up, connections are plentiful and the product pages load, but no order can be placed — and it is distinct from the three neighbours it could be confused with: unlike `connection-pool-exhaustion` connections run out and everything fails, reads included, while here connections are free and reads are fine and only writes wait; unlike `db-failover` the database is down and nothing answers, while here the primary is healthy and serving reads; and unlike `schema-migration` a schema change breaks the table, while here the schema never changed and a query is holding the lock — and there is no clean alert, because the database health checks run reads and pass, CPU and disk look normal, and the checkout error rate climbs only on writes, so nobody knows a lock is the cause until support tickets pile up from shoppers whose checkouts hang and the lock monitor shows one session blocking hundreds of writers, and the team has to kill the runaway query and let the queued writes drain, because adding connections changes nothing — the writes are waiting on a lock, not a connection — and waiting for the query to finish leaves another hour of checkouts queued behind it; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (checkouts hanging while the site looks fine to the support queue filling to revenue stalling while the storefront looks healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test write lands costs 5m/9m/14m by region for a 28m total, 19m more than the 3m default, and the verified run scores 74/100 (mitigation 68m, 157.4% of the monthly error budget burned) where the default-cost run scored 83; with hints and an SLO like the rest of the library (0.97.0)
- [x] New scenario `dnssec-signature-expiry`: the zone signer stopped re-signing the storefront zone — a key rotation left the signing service pointing at a retired key, so no fresh signatures were published and the RRSIG validity windows lapsed one by one — so DNSSEC-validating resolvers return SERVFAIL for the storefront while non-validating resolvers answer fine and the site itself is healthy, so some customers see the store as down and others load it normally, split by which resolver their ISP runs — and it is distinct from the three neighbours it could be confused with: unlike `dns-outage` DNS returns SERVFAIL for every domain and nothing resolves anywhere, while here only validating resolvers fail; unlike `dns-stale-record-migration` lookups return a valid record that points at a dead origin, while here the record is right and current and the signatures proving it are what expired; and unlike `cert-expiry` TLS fails after the name resolves, while here the name never resolves for validating resolvers, so TLS is never reached — and there is no clean alert, because the internal health checks query the company's own non-validating resolvers and pass, the origin is up, and the failure rate climbs only for customers behind validating ISP resolvers, so nobody knows the signatures lapsed until support tickets pile up from shoppers who see the site as down and a lookup through a validating resolver returns SERVFAIL while the same lookup through a public resolver answers fine, and the team has to point the signer at the current key, re-sign the zone and publish fresh RRSIGs, because re-publishing the zone without fresh signatures changes nothing — the records were never wrong, the proof was stale — and waiting for the next scheduled signing run leaves another day of validating resolvers rejecting the storefront; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (shoppers behind validating resolvers seeing the store as down to contradictory support reports to revenue draining from the validating slice), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a lookup through a validating resolver succeeds costs 6m/10m/15m by region for a 31m total, 22m more than the 3m default, and the verified run scores 73/100 (mitigation 69m, 159.7% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.96.0)
- [x] New scenario `dependency-release-breakage`: a patch release of the shared money library checkout depends on — 2.14.1, auto-merged by the dependency bot because patch bumps merge without review — changes how decimal amounts serialize: amounts that used to serialize as exact decimal strings now serialize as floats, so $19.99 becomes 19.989999999999998 and the payments API rejects the malformed amounts, while whole-dollar orders still go through, so checkout fails only for orders with cents — which is nearly all of them — and it is distinct from the three neighbours it could be confused with: unlike `deploy-regression` our own code did not change, so the regression arrives inside a dependency instead of a deploy we shipped; unlike `container-registry-outage` the registry is up and pulls work fine, so the pulled artifact is the problem instead of nothing being deployable at all; and unlike `payment-processor-outage` the processor is up and accepting charges, so it is rejecting the amounts we send it instead of failing to answer — and there is no clean alert, because the deploy that pulled the new version was a routine dependency bump with no code change, the error rate climbs only on orders with cents, and the 500s look like a flaky processor at first, so nobody knows a library changed the wire format until support tickets pile up for failed checkouts and a diff of the lockfile shows the money library moved from 2.14.0 to 2.14.1, and the team has to pin the library back to 2.14.0, redeploy, and refund or retry the failed orders, because rolling back the whole deploy changes nothing — the deploy itself is fine, the dependency is the break — and waiting for the upstream maintainer to yank the release leaves another day of checkouts failing on cents; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (checkouts failing on cents to revenue stalling to refunds and retries piling up), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test checkout with a cents amount completes costs 5m/9m/14m by region for a 28m total, 19m more than the 3m default, and the verified run scores 74/100 (mitigation 68m, 157.4% of the monthly error budget burned) where the default-cost run scored 83; with hints and an SLO like the rest of the library (0.95.0)
- [x] New scenario `webhook-retry-dedup-failure`: a deploy to our own outbound webhook dispatcher changes the retry path so a failed delivery is retried without its idempotency key — the dedup-store lookup is skipped on retry — so when a big subscriber's endpoint starts timing out, every timed-out event is redelivered as a brand-new event and the subscriber processes each order-confirmed event two or three times, duplicate charges, duplicate shipments, duplicate receipts — and it is distinct from the three neighbours it could be confused with: unlike `webhook-outage` the provider is up and the queue drains fine, so deliveries succeed, too many times, instead of failing and queueing; unlike `retry-storm` the retries never flood or rate-limit the provider, so again deliveries succeed instead of stopping entirely; and unlike `etl-replay-double-count` the duplicates land live on subscribers, not as doubled rows in the warehouse — and there is no clean alert, because the delivery success rate is 100% and the queue is empty, so nobody knows subscribers are double-processing until partners report duplicate charges and a sample of delivered payloads shows the same event id three times, and the team has to stop the retry loop, restore the idempotency key on every retry and ask subscribers to dedup on the event id, because restarting the dispatcher alone just replays the same retries without their keys and waiting for the subscriber to recover leaves another day of duplicates landing; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (events delivered twice to duplicate charges and shipments to subscriber trust eroding), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test event is delivered exactly once costs 4m/8m/12m by region for a 24m total, 15m more than the 3m default, and the verified run scores 79/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 86; with hints and an SLO like the rest of the library (0.94.0)
- [x] New scenario `dns-stale-record-migration`: a datacenter migration moves the storefront to a new origin and updates the DNS record — but the old record was published with a 24-hour TTL, so resolvers worldwide keep answering the old address and send shoppers to the decommissioned origin, which refuses the connection, while the new origin is healthy and DNS itself answers correctly — every lookup returns a valid record, just the stale one — and there is no clean alert, because the DNS health check queries the authoritative server, which serves the new record, and the origin health check probes the new origin, which is up, so nobody knows a slice of customers cannot reach the site until support tickets pile up from shoppers who see the site as down and a lookup from a public resolver shows the old IP, and the team has to re-announce the old IP from the new origin and get the big public resolvers to flush, because waiting out the 24-hour TTL leaves a day of shoppers hitting a dead origin and flushing caches alone only helps the resolvers that honour the request; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (shoppers hitting the dead origin to support queue fills to traffic split by resolver), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a lookup from a cold public resolver returns the new address costs 5m/9m/13m by region for a 27m total, 18m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.93.0)
- [x] New scenario `grpc-deadline-cascade`: the checkout gateway propagates the caller's remaining deadline to every downstream gRPC hop, so one slow inventory lookup eats the whole budget and every checkout call in the chain fails with DEADLINE_EXCEEDED while each service on its own looks healthy — checkouts time out for customers, the gateway retries the timed-out calls and the retries eat the remaining budget too, and the failures back up into the mobile app — and there is no clean alert, because every service reports healthy latency on its own and the deadline errors look like an overloaded inventory service at first, so nobody knows the deadline is being spent before the call reaches the slow hop until a trace shows the budget gone on arrival, and the team has to give each hop its own timeout budget, stop propagating the caller's deadline verbatim and shed the retries, because raising the deadline alone just moves the failure later and restarting the slow service alone leaves the next slow hop eating the budget; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 76.4% of the monthly error budget — with the impact growing across all three stages (checkouts timing out to retries amplifying to cascade spreading), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a canary checkout completes inside its deadline costs 6m/9m/14m by region for a 29m total, 20m more than the 3m default, and the verified run scores 77/100 (mitigation 62m, 143.5% of the monthly error budget burned) where the default-cost run scored 87; with hints and an SLO like the rest of the library (0.92.0)
- [x] New scenario `replica-lag-stale-reads`: a long-running analytics query blocks replication apply on the orders read replica, so the replica falls further behind the primary while still answering every read — customers who just paid see their order stuck on processing, support sees the payment but not the order, and the dashboards that read from the replica show yesterday's numbers — and there is no clean alert, because the lag metric is a five-minute average and the replica still answers queries, so the lag looks like normal jitter until the support queue fills with customers saying they paid but their order never arrived, and the team has to kill the blocking analytics query, let the replica catch up and temporarily route reads to the primary, because restarting the replica alone just replays the same blocking query and waiting for the next analytics window leaves another hour of stale reads; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (orders look stuck to support queue fills to data diverging), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a canary write is readable on the replica costs 5m/8m/12m by region for a 25m total, 16m more than the 3m default, and the verified run scores 76/100 (mitigation 64m, 148.1% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.91.0)
- [x] New scenario `bgp-route-leak`: a peering change announces a more-specific prefix for the checkout prefix from a small point of presence with no checkout capacity, so internet traffic for checkout is pulled toward that PoP and dropped while the checkout service itself stays healthy, because the health check probes from inside the datacenter and never traverses the public internet — and there is no clean alert, because the failed checkouts look like a payment-provider problem at first, so nobody knows the route is wrong until customer reports pile up and a traceroute from outside the network shows the traffic landing in the wrong region, and the team has to withdraw the bad announcement, re-announce the correct prefix and wait for the withdrawal to propagate, because re-announcing without withdrawing leaves both prefixes live and the more-specific one keeps winning and waiting for the next peering session leaves another hour of checkout traffic dropped; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 86/100 while burning 199.1% of the monthly error budget — with the impact growing across all three stages (checkouts failing to traffic misrouted to revenue draining), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming traffic lands on the right PoP costs 4m/7m/11m by region for a 22m total, 13m more than the 3m default, and the verified run scores 75/100 (mitigation 65m, 300.9% of the monthly error budget burned) where the default-cost run scored 82; with hints and an SLO like the rest of the library (0.90.0)
- [x] New scenario `object-storage-lifecycle-purge`: a lifecycle rule meant to expire 90-day-old staging objects gets its prefix edited from staging/tmp/ to prod/ during a cleanup ticket, so the bucket's lifecycle engine starts deleting live production objects — user uploads, signed report PDFs and invoice attachments — on its nightly sweep, while the storage API keeps answering 200, because the deletes are legitimate API calls — and there is no clean alert, because the delete rate looks like a normal retention sweep at first, so nobody knows live data is being purged until support tickets pile up for missing files, and the team has to disable the lifecycle rule, restore the deleted versions from bucket versioning and re-verify the objects exist, because re-enabling the rule with the same prefix just deletes the restored objects again and waiting for the next nightly sweep leaves another day of live data gone; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (live objects deleted to files missing to data loss spreading), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a restored object downloads costs 5m/9m/13m by region for a 27m total, 18m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.89.0)
- [x] New scenario `etl-watermark-stuck-late-drop`: a stalled source partition freezes the streaming ETL job's event-time watermark, so every event arriving after the frozen watermark is treated as too late and silently dropped, and the warehouse stops receiving new rows for that stream while the job stays green and exits 0, because its rows-processed metric only counts rows it accepted, not the ones it discarded as late — and there is no clean alert, because the job's health check watches the exit code and the row counts it does report, so nobody knows the stream went stale until the morning dashboards show yesterday's numbers, and the team has to unstick the stalled partition, reset the watermark and backfill the dropped window, because re-running the job against the same frozen watermark just drops the same events again and waiting for the next window leaves another day of events missing from the warehouse; the primary acks on time in 5m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 93/100 while burning 69.4% of the monthly error budget — with the impact growing across all three stages (events dropped as late to dashboards stale to warehouse diverging), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a fresh row has landed costs 6m/9m/12m by region for a 27m total, 18m more than the 3m default, and the verified run scores 79/100 (mitigation 57m, 131.9% of the monthly error budget burned) where the default-cost run scored 88; with hints and an SLO like the rest of the library (0.88.0)
- [x] New scenario `etl-replay-double-count`: a broker rebalance resets the warehouse load job's consumer-group offset twelve hours back, so the job replays a day of order events it already loaded — and the load has no dedup key, so every replayed event lands a second time and order counts and revenue double while the job itself stays green, exits 0 and reports success, because its rows-loaded metric counts every row it wrote, duplicates included — and there is no clean alert, because the job's health check watches the exit code and the row counts it does report, so nobody knows the warehouse doubled until finance notices revenue doubled overnight, and the team has to stop the load, delete the duplicated rows and re-run from the correct offset with dedup on the event id, because re-running the job from the reset offset just replays the same events again and waiting for the next night's run leaves a day of doubled revenue in every report; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (events double-counted to revenue doubled to reports unreliable), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming exactly-once counts costs 4m/7m/10m by region for a 21m total, 12m more than the 3m default, and the verified run scores 78/100 (mitigation 59m, 136.6% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.87.0)
- [x] New scenario `etl-schema-drift-silent-drop`: a source service renames a field — `user_id` becomes `account_id` — and the nightly ETL job's strict schema filter drops every event carrying the renamed field, so the warehouse stops receiving new rows for that stream while the job stays green and exits 0, because its rows-processed metric only counts rows that passed the filter — and there is no clean alert, because the job's health check watches the exit code and the row counts it does report, so nobody knows the stream went stale until the morning dashboards show yesterday's numbers, and the team has to relax the filter to accept the renamed field and backfill the dropped window, because re-running the job against the same filter just drops the same events again and waiting for the next night's run leaves another day of events missing from the warehouse; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (events dropping to dashboards stale to warehouse diverging), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a fresh row has landed costs 5m/8m/11m by region for a 24m total, 15m more than the 3m default, and the verified run scores 79/100 (mitigation 58m, 134.3% of the monthly error budget burned) where the default-cost run scored 86; with hints and an SLO like the rest of the library (0.86.0)
- [x] New scenario `billing-cron-silent-failure`: the nightly billing cron runs, exits 0, and issues zero invoices — a config change pointed it at a read replica that holds no due invoices, so the run finds nothing to bill and reports success — and there is no clean alert, because the scheduler only checks the exit code and a job that exits 0 looks healthy, so nobody knows billing stopped until finance notices no invoices went out the next morning, and the team has to re-point the cron at the primary billing database and re-run it for the missed window, because re-running it against the replica just issues zero invoices again and waiting for the next night's run leaves a day of subscriptions uncharged; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 94/100 while burning 64.8% of the monthly error budget — with the impact growing across all three stages (invoices missing to charges queueing to billing stalled), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming an invoice is issued costs 3m/6m/9m by region for an 18m total, 9m more than the 3m default, and the verified run scores 85/100 (mitigation 46m, 106.5% of the monthly error budget burned) where the default-cost run scored 89; with hints and an SLO like the rest of the library (0.85.0)
- [x] New scenario `session-store-outage`: the session store's primary node dies and the replica that takes over is hours behind on replication, so every session created since the lag point is gone — all users are logged out at once, and the stampede of everyone re-logging in hammers the recovering store and keeps logins failing — and there is no clean alert, because the store's health check only probes the replica, which still answers, so the team has to fail over to the replica, shed the login storm with a queue and force a clean re-login, because failing over without shedding the stampede just lets the login flood knock the store down again and waiting for the sessions to come back leaves every user locked out; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 94/100 while burning 64.8% of the monthly error budget — with the impact growing across all three stages (logins failing to users locked out to sessions expiring), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test login succeeds and the session survives a refresh costs 3m/4m/8m by region for a 15m total, 6m more than the 3m default, and the verified run scores 86/100 (mitigation 43m, 99.5% of the monthly error budget burned) where the default-cost run scored 89; with hints and an SLO like the rest of the library (0.82.0)
- [x] New scenario `third-party-api-quota-outage`: the month's tax-API quota is gone — a bulk import job burned most of it overnight, and a retry loop in the new deploy spent the rest hammering the vendor on every failure — so every tax lookup answers 429 and no order can complete, and there is no clean alert, because the 429s look like the vendor having a bad day at first, so the team has to fail over to the in-house fallback tax table and ask the vendor for an emergency quota increase, because waiting for the vendor to raise the quota leaves checkout down for the whole negotiation and retrying the vendor just spends quota that is not there; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 93/100 while burning 67.1% of the monthly error budget — with the impact growing across all three stages (checkout stalling to orders queueing to checkout failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test order prices tax correctly costs 3m/5m/9m by region for a 17m total, 8m more than the 3m default, and the verified run scores 85/100 (mitigation 46m, 106.5% of the monthly error budget burned) where the default-cost run scored 89; with hints and an SLO like the rest of the library (0.81.0)
- [x] New scenario `runaway-autoscaler`: a bad deploy puts a hot loop in the checkout request path, so every pod burns CPU from the moment it starts — and the autoscaler scales on CPU, so each new replica spikes CPU and triggers more scaling, a feedback loop that grows the fleet from 12 pods to over 400, exhausts the nodes, leaves new pods pending with nowhere to land, and checkout requests time out while the cluster is full of replicas doing nothing useful — and there is no clean alert, because the replica count climbing looks like the autoscaler doing its job against real demand, so the team has to freeze the autoscaler, pin the replica count and roll the hot-loop deploy back, because scaling the excess replicas down without suspending the autoscaler just lets it scale them straight back up; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 92/100 while burning 71.8% of the monthly error budget — with the impact growing across all three stages (checkout slowing to nodes saturating to checkout failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming the replica count has stabilised costs 4m/7m/10m by region for a 21m total, 12m more than the 3m default, and the verified run scores 82/100 (mitigation 52m, 120.4% of the monthly error budget burned) where the default-cost run scored 88; with hints and an SLO like the rest of the library (0.80.0)
- [x] New scenario `cold-cache-stampede`: a cache fleet restart after a deploy leaves every cache node cold at once — every request misses and hits the origin database at the same time, so the thundering herd saturates the origin, requests time out before they can repopulate the cache, and the cache never warms while the origin stays saturated — and there is no clean alert, because the hit-rate dip looks like a normal post-deploy dip at first, so the team has to shed load, enable request coalescing and warm the cache gradually, because restarting the cache again just recreates the cold fleet and the stampede repeats; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 76.4% of the monthly error budget — with the impact growing across all three stages (catalog requests timing out to the origin saturating to catalog failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming the hit rate has recovered costs 3m/6m/9m by region for an 18m total, 9m more than the 3m default, and the verified run scores 82/100 (mitigation 51m, 118.1% of the monthly error budget burned) where the default-cost run scored 87; with hints and an SLO like the rest of the library (0.79.0)
- [x] New scenario `memory-leak`: a new recommendations deploy leaks memory on every request — an unbounded in-memory cache of user profiles never evicts, so pods climb toward their memory limit, get OOM-killed, restart, and climb again — and there is no clean alert, because restarts look healthy at first, the pod comes back up, so nobody knows the fleet is leaking until the OOM kills cascade — and the team has to roll the deploy back and cap the cache, because restarting the pods alone just lets the leak climb again and the OOM loop repeats; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 94/100 while burning 64.8% of the monthly error budget — with the impact growing across all three stages (recommendations timing out to OOM kills cascading to recommendations failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; watching memory stay flat costs 4m/6m/10m by region for a 20m total, 11m more than the 3m default, and the verified run scores 84/100 (mitigation 48m, 111.1% of the monthly error budget burned) where the default-cost run scored 89; with hints and an SLO like the rest of the library (0.78.0)
- [x] New scenario `connection-pool-exhaustion`: a slow reporting query from a new dashboard holds checkout's database connections open, and the pool drains until new checkouts queue and time out — the pool dashboard shows connections in use but not why they are held, so nobody knows the pool is full of one long-running query until the checkouts start failing — and the team has to kill the long-running query, raise the pool limit and add a statement timeout, because raising the limit alone just lets the slow query hold more connections and the pool drains again; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (checkouts timing out to the pool draining dry to queued checkouts failing), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; verifying a test checkout completes costs 3m/5m/9m by region for a 17m total, 8m more than the 3m default, and the verified run scores 82/100 (mitigation 51m, 118.1% of the monthly error budget burned) where the default-cost run scored 86; with hints and an SLO like the rest of the library (0.77.0)
- [x] New scenario `observability-outage`: the metrics, logs and traces pipeline goes down — a bad deploy to the ingestion collectors corrupts the queue's routing state, so telemetry stops flowing, dashboards go blank and alerts stop firing, because the alerting that would have paged the team rides the same pipeline that just died — and there is no clean alert, because nothing fires at all, so the team only finds out from a customer reporting that the status page is stale and an engineer noticing the dashboards are empty, and has to fail over ingestion to the standby pipeline and replay the buffered telemetry, because a failover without the replay loses every metric and log from the outage window and leaves gaps that make the incident unreconstructable; the primary's page never arrives, so the chain moves on after the timeout, and the secondary notices the blank dashboards and acks 1m late against the standard policy's 5m window, so the late ack keeps only 80% of the score and the incident scores 51/100 while burning 106.5% of the monthly error budget — the first built-in run exercising a miss by the first level with a 1m-late ack by the second level that keeps four fifths of the score, with the impact growing across all three stages (dashboards going blank to alerts going silent to the team flying blind), and enough to exhaust a shift's budget on its own, so a shift that schedules it first skips the incidents after it; verifying a test metric actually lands costs 3m/6m/10m by region for a 19m total, 10m more than the 3m default, and the verified run scores 43/100 (mitigation 65m, 150.5% of the monthly error budget burned) where the default-cost run scored 47; with hints and an SLO like the rest of the library (0.75.0)
- [x] New scenario `order-id-sequence-exhaustion`: a retry loop that calls nextval on every attempt burns through the orders table's 32-bit order-id sequence until it hits the top of the range, so the next order has no ID left to take and every insert fails — checkout fails at the final step, after the payment is authorised, while the storefront loads, reads answer fast and the database reports healthy — and it is distinct from the three neighbours it could be confused with: unlike `db-lock-contention` writes queue behind an exclusive lock, while here no lock is held and nothing is waiting, the writes fail outright because the sequence is exhausted; unlike `connection-pool-exhaustion` connections run out and everything fails, while here connections are free and reads are fine, only inserts fail; and unlike `schema-migration` a schema change breaks the table, while here the schema never changed, the ID space ran out — and there is no clean alert, because the database health checks run reads and pass, the connection pool looks normal, and the checkout error rate climbs only on order placement, so nobody knows the IDs ran out until support tickets pile up from shoppers whose payments went through but whose orders never placed and the insert errors show the sequence has no values left, and the team has to alter the sequence and the order-id column to bigint and let the queued checkouts retry, because restarting the service changes nothing — the same exhausted sequence loads again — and waiting for the next deploy leaves another day of paid orders with nowhere to land; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (new orders failing at the final insert to checkout errors climbing while the database reports healthy to revenue stalling while paid orders have nowhere to land), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test order inserts and its ID reads back costs 5m/9m/14m by region for a 28m total, 19m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.101.0)
- [x] New scenario `spot-instance-reclamation`: a spot-price spike reclaims the render fleet's spot instances, so the workers vanish faster than they can be replaced and queued render jobs stall — the API stays up, the region stays up and on-demand capacity is untouched, but there are no workers left to run the queue — and it is distinct from the three neighbours it could be confused with: unlike `cloud-region-outage` the provider takes every service in the region down at once, while here the region is fine and the API answers, only the spot capacity is gone; unlike `runaway-autoscaler` the autoscaler adds capacity it should not, while here it does nothing wrong, capacity is taken away from underneath it, and the replacements it requests are spot again and get reclaimed too; and unlike `queue-backlog` workers run but cannot keep up, while here the queue grows because the workers are gone, not because they are slow — and there is no clean alert, because the fleet health checks run against the on-demand nodes and pass, the API is up, and the queue depth climbs slowly enough at first to look like a busy afternoon, so nobody knows the workers are gone until the queue age passes the render SLA and a look at the fleet shows spot terminations outpacing replacements, and the team has to flip the fleet to on-demand capacity and drain the queue, because restarting the autoscaler changes nothing — it just requests more spot that gets reclaimed again — and waiting for spot prices to fall leaves another day of renders unstarted; the primary acks on time in 3m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 92.6% of the monthly error budget — with the impact growing across all three stages (queued renders stalling while the API stays up to queue age passing the render SLA while the fleet health checks keep passing to renders unstarted for a day while every dashboard shows the region healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming render throughput has recovered costs 6m/10m/16m by region for a 32m total, 23m more than the 3m default, and the verified run scores 72/100 (mitigation 72m, 166.7% of the monthly error budget burned) where the default-cost run scored 83; with hints and an SLO like the rest of the library (0.102.0)
- [x] New scenario `metrics-cardinality-explosion`: a deploy adds a user_id label to a checkout metric, so every shopper becomes a new series and the series count explodes from thousands to millions — the TSDB cannot ingest the new series fast enough, writes queue and time out, and fresh metrics stop landing while the dashboards keep showing the last good values and every health check stays green — and it is distinct from the three neighbours it could be confused with: unlike `observability-outage` the metrics and logs pipeline is down and nothing is collected at all, while here the pipeline is up and collecting, it is choking on the series it is being asked to store; unlike `memory-leak` a deploy leaks memory on every request until the pods OOM-kill and loop through restarts, while here the pods are healthy and answering fast, the store is what grows without bound, one new series per shopper; and unlike `etl-watermark-stuck-late-drop` a frozen watermark discards events as too late, while here nothing is discarded as late, the metrics never land because the TSDB cannot ingest them, and the dashboards go stale because the queries time out across millions of series — and there is no clean alert, because the alerts are built on the same metrics that stopped landing, so nothing fires, the dashboards show the last good values, and the ingestion lag looks like a slow afternoon until someone notices the alerts have been silent for hours and a look at the TSDB shows the series count climbing without stopping, and the team has to roll back the label, drop the runaway series and let ingestion catch up, because restarting the TSDB changes nothing — the same millions of series reload again — and waiting for the series to age out leaves another day with no alerts; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 89/100 while burning 88.0% of the monthly error budget — with the impact growing across all three stages (fresh metrics stopping landing while the dashboards keep showing the last good values to alerts staying silent for hours while the series count climbs without stopping to a day with no alerts while every dashboard shows the service healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a canary metric lands and is queryable costs 5m/8m/13m by region for a 26m total, 17m more than the 3m default, and the verified run scores 76/100 (mitigation 64m, 148.1% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.103.0)
- [x] New scenario `webhook-signature-failure`: the payments provider rotates its webhook signing secret and publishes the new one, but the checkout service's verifier still holds the cached old secret, so every inbound payment webhook fails its HMAC signature check and is dropped — the payments go through at the processor, but the orders never move to confirmed, because the confirmation never lands — and it is distinct from the three neighbours it could be confused with: unlike `webhook-outage` the provider is down and deliveries fail and queue, while here the provider is up and delivering every webhook on time, it is our side that rejects them; unlike `key-rotation` a KMS key retires before it propagates and saved-card decryption breaks, while here nothing is encrypted or decrypted, the HMAC is computed over a secret that no longer matches; and unlike `idempotency-key-collision` two distinct orders share one idempotency key and the processor returns the first order's charge for the second, while here every charge is its own charge, the payment is fine, only the confirmation webhook is dropped — and there is no clean alert, because the handler logs the mismatch as a warning and returns 200 so the provider never retries, the provider reports every delivery successful, and checkout keeps returning 200, so nobody knows the confirmations stopped landing until support tickets pile up from shoppers whose payments went through but whose orders never confirmed and a look at the verifier logs shows every inbound webhook failing its signature check since the rotation, and the team has to publish the provider's new signing secret and restart the verifier, because restarting the service changes nothing — the same cached old secret loads again — and waiting for the next rotation leaves another day of paid orders with no confirmations; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 91/100 while burning 78.7% of the monthly error budget — with the impact growing across all three stages (paid orders stopping confirming while the provider reports every webhook delivered to unconfirmed orders piling up while checkout keeps returning 200 to a day of paid orders with no confirmations while every dashboard shows the provider healthy), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a test webhook verifies costs 4m/7m/12m by region for a 23m total, 14m more than the 3m default, and the verified run scores 79/100 (mitigation 57m, 131.9% of the monthly error budget burned) where the default-cost run scored 86; with hints and an SLO like the rest of the library (0.104.0)
- [x] New scenario `db-split-brain`: the primary database stops answering the health checker for ninety seconds — a garbage-collection pause, not a crash — so the failover controller declares it dead and promotes the replica, but the old primary never actually died: it comes back from the pause still believing it is primary and keeps accepting writes, while the promoted replica also accepts writes as the new primary, so the same order IDs land on both sides with different contents and the two databases diverge — and it is distinct from the three neighbours it could be confused with: unlike `db-failover` the primary is down and the replica takes over alone, while here the old primary is alive and writing too; unlike `network-partition` the datacenter link drops and traffic fails over to one side, while here the network is fine, both primaries are reachable and both accept writes; and unlike `replica-lag-stale-reads` a replica falls behind and serves old data, while here the replica is ahead as a second primary and the writes diverge, not the reads lagging — and there is no clean alert, because both primaries report healthy, replication shows no lag because there is no replication between two primaries, and the write error rate stays low — each side accepts its own writes — so nobody knows the data split until a customer sees an order with the wrong items and a look at both primaries shows the same order IDs with different contents, and the team has to fence the old primary so it stops accepting writes, pick the side with the freshest writes and reconcile the divergent orders, because restarting the old primary changes nothing — it comes back believing it is primary again — and waiting for the next failover leaves another day of orders landing on both sides; the primary acks on time in 4m against the standard policy's 5m window, so the ack keeps the full score and the incident scores 88/100 while burning 90.3% of the monthly error budget — with the impact growing across all three stages (orders landing on both sides to same order IDs with different contents to a day of split orders), and a shift that schedules it first still runs disk-full after it before the budget runs out and only skips latency-spike; confirming a canary write on the surviving primary is readable costs 5m/9m/13m by region for a 27m total, 18m more than the 3m default, and the verified run scores 75/100 (mitigation 66m, 152.8% of the monthly error budget burned) where the default-cost run scored 84; with hints and an SLO like the rest of the library (0.105.0)
