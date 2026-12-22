# Advisory review placement

This page covers only the `review_profile.py` experiment. Live reviews in
Claude cloud follow [claude-cloud.md](claude-cloud.md#reviews).

No remote integration is enabled. Run `python3 -I tools/dispatch/review_profile.py`
from a trusted framework checkout with one UTF-8 JSON object on stdin (4096
bytes maximum). The generator reads the local verdict schema and emits JSON.
It cannot verify attestations, enforce a sandbox, send data or grant launch
authority. Never run the generator from the candidate PR checkout.

Use only routine SMALL single reviews of public github.com PRs. Before entering
metadata verify the repository, PR number, public visibility of both revisions
and current full base and head directly with the trusted host. Exclude private
forks, sensitive changes, security work, production and pins that prevent
independent evaluation. Never include private data, secrets, prompts, diffs,
paths, links, provider IDs, tokens or local configuration. Stop on uncertainty.

| Required field | Value |
|---|---|
| repository | Canonical public owner/name |
| pr | Positive integer up to nine digits |
| base, head | Distinct full lowercase 40-hex commit IDs |
| public_verified, small | Both true |
| safe_to_export | Boolean indicating separate data clearance for all public inputs |
| local, cloud | Each a complete object of boolean checks below |

Mark each check true only on current evidence for that environment and exact task.
Treat missing evidence as false.

- `access` means verified access to both immutable revisions, public criteria
  and sanitized evidence without exposing credentials.
- `read_only` means no writes, commands, external tools or network access.
- `permissions_equivalent` and `guards_equivalent` mean the host enforces every
  applicable permission restriction and guard, including provider blocks and pins.
- `isolated` requires a clean disposable environment. Keep tests outside the
  reviewer in separately isolated CI without secrets or shared writable caches.
- `fresh_independent` requires fresh context, no author or peer conclusions
  and independently verified non-author attribution.
- `completion_reporting` requires a trusted return channel binding actual
  reviewer, job ID, repository, PR, both pins and terminal outcome.

A verified local environment wins. When cloud is eligible, the result also
includes a portable brief, pins and pinned verdict schema for offline comparison. Invalid input or
no eligible environment yields blocked (exit 1). All outcomes have
`launch_authorized=false`. Never reroute a queue or refusal, change a target,
or pass output to a launcher. Follow normal allocation and review independently.

## Ten-case feasibility protocol (unrun)

Obtain separate authorization before any evaluation. Freeze ten consecutive
eligible public cases, both pins, criteria, evidence, completion deadline and
independent adjudicator in advance. Log exclusions separately. Keep the required
local review intact. Pair each with a fresh independent shadow review under
the same restrictions only if both environments and export clearance are
verified and each launch independently authorized. Keep reviewers blind to
one another. The advisory tool always prefers local when both qualify. Do
not falsify attestations to get a cloud recommendation.

For each case record actual attribution and independence, elapsed time,
completion or timeout, schema validation, exact pins, criterion coverage,
evidence quality, confirmed findings, misses and false positives. Compare
against independent adjudication after both returns. Reject stale or incomplete
reports. Count failures in the original ten without replacement. Stop immediately
on isolation, data, permission or attribution failures. Require ten timely,
valid, fully evidenced returns and no missed blocking findings before considering
a larger study. Report all disagreements and paired timings. No automatic
promotion, routing, merge credit or change to panel requirements.

## Local resource admission and rollback

Ship through normal framework deployment after tests. Existing resource
admission opt-in governs the local changes. No background process is needed.
Use `tools/dispatch/allocate resources` for read-only inspection. The band
describes the live sample. `recovery_s` reports the remaining hold from the
last admission observing warning or critical pressure or CPU or effective
RAM at least 90%. Each such observation restarts a 15-second hold.
Otherwise admissible starts queue with `resource-recovery` during that
interval. Expiry still requires a good reading and passing projections.
Preserve existing wake and retry limits.

For each role, after five valid isolated starts use the greater of the
existing floored EWMA and nearest-rank p90 per resource over the latest
20 valid deltas within one hour. Retain the existing observation window,
caps, overlap exclusions, soft margin and strict 90% ceiling. Global
deltas include unrelated system noise. Track queue reasons and monitor
whether pressure repeats after recovery.

To roll back stop using the profile and restore the previous framework
revision through normal deployment. Keep admission enabled where required.
The prior gate ignores the two additive SQLite tables and continues using
the same EWMA and reservations. Do not delete the lease store.
