"""Built-in incident scenarios.

A scenario fixes the service, severity and responder behaviour: how long
each responder takes to ack (minutes), or None if they never ack, plus the
mitigation and resolution delays once someone acks. The simulator walks the
escalation chain in order, so the behaviour list lines up with the policy
levels: index 0 is the primary, 1 the secondary, 2 the manager.

All times are simulated minutes. Nothing here pages a real person.

A scenario may also carry ``impact_stages``: the impact in effect at
each escalation count — stage 0 when the incident is declared, stage 1
after the first missed level, and so on. When a level misses its page
the impact grows to the next stage, so a SEV-1 that nobody acks
quickly gets worse while the chain walks. Scenarios without stages
have no impact progression; the chain records an empty impact for
them.

A scenario may also carry ``slo_percent``: the service's SLO target
(99.9, say). The incident's downtime — declaration to mitigated —
is reported against the monthly error budget that SLO allows, as
error-budget burn in percent; a scenario without an SLO reports no
burn.

A scenario may also carry ``verify_delay_min_by_region``: the
minutes verifying the fix costs in one region, by region. A region
listed there costs what it says instead of the 3m default — a far
or slow region costs more to confirm than a near one — and a region
left out costs the default, so a scenario that gives no costs at
all verifies at 3m per region, exactly as before.
"""

from dataclasses import dataclass, field
import json

from .incident import SEVERITIES


# Minutes to verify a remediation in one region when the scenario
# gives no per-region cost for it: fetch the asset (or run the
# check) from a cold edge node there and confirm the fix actually
# landed, instead of trusting the dashboard. A scenario can give a
# region its own cost with ``verify_delay_min_by_region`` — a far or
# slow region costs more to check than a near one.
DEFAULT_VERIFY_MIN_PER_REGION = 3


@dataclass(frozen=True)
class Scenario:
    name: str
    service: str
    title: str
    severity: str
    description: str
    # Per escalation level: minutes until that responder acks, or None.
    ack_delay_min: tuple
    # Minutes from ack to mitigated, and from mitigated to resolved.
    mitigate_delay_min: int
    resolve_delay_min: int
    # Known-good next actions for this incident, in the order they help:
    # what an operator who is stuck should check or do first. Asked for
    # with `run --hints N`; each hint costs score, so they are guidance,
    # not a free answer.
    hints: tuple = ()
    # Impact in effect at each escalation count: index 0 when the
    # incident is declared, index 1 after the first missed level, and
    # so on. Empty means the scenario has no impact progression.
    impact_stages: tuple = ()
    # The service's SLO target in percent (99.9, say), or None when the
    # scenario carries no SLO. The monthly error budget is
    # (100 - SLO)% of a 30-day month; the incident's downtime is
    # reported against it as error-budget burn.
    slo_percent: object = None
    # The regions the remediation must reach: with per-region purge
    # verification the fix is confirmed from a cold edge node in each
    # one before the incident is declared mitigated. Empty means the
    # scenario has no regions and per-region verification does not
    # apply to it.
    regions: tuple = ()
    # Minutes to verify the fix in one region, by region: a region
    # listed here costs that many minutes to check instead of the
    # default (``DEFAULT_VERIFY_MIN_PER_REGION``) — a far or slow
    # region costs more to confirm than a near one. A region not
    # listed here costs the default, so a scenario that gives no
    # costs at all verifies at 3m per region, exactly as before.
    verify_delay_min_by_region: dict = field(default_factory=dict)

    def verify_delay_min_for(self, region: str) -> int:
        """Minutes to verify the fix in ``region``: the scenario's own
        per-region cost when it gives one, else the default."""
        return self.verify_delay_min_by_region.get(
            region, DEFAULT_VERIFY_MIN_PER_REGION)

    def verify_delay_min_total(self) -> int:
        """Minutes to verify the fix in every region, in order: the
        sum of each region's own cost (or the default where the
        scenario gives none)."""
        return sum(self.verify_delay_min_for(region)
                   for region in self.regions)


SCENARIOS = {
    "disk-full": Scenario(
        name="disk-full",
        service="payments-db",
        title="Disk 97% full on payments-db",
        severity="high",
        description=(
            "The primary database disk is 97% full and growing. "
            "WAL archiving stalled after a bad deploy. The reclaimed "
            "space is only real once the storage team confirms it in "
            "every region: the volume check takes 3m in us-east, "
            "where the fleet is smallest, 5m in us-west and 9m in "
            "eu-west, where the fleet is largest and the team "
            "confirms each host's volume before signing off."
        ),
        ack_delay_min=(3, None, None),
        mitigate_delay_min=20,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: the
        # storage team confirms the reclaimed volume in 3m in
        # us-east, 5m in us-west and 9m in eu-west, where the fleet
        # is largest and each host's volume is checked before the
        # team signs off. The total is 17m, 8m more than the 3m
        # default, so the verified run scores 88/100 where the
        # default-cost run scored 92.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 9,
        },
        hints=(
            "Check WAL archiving: a stalled archiver is the usual cause "
            "of disk growth after a deploy.",
            "Free space now by rotating old WAL segments, then confirm "
            "the bad deploy is rolled back before adding disk.",
            "Watch the disk-free metric for 10m after the fix; if it "
            "keeps falling, the leak is still running.",
        ),
    ),
    "latency-spike": Scenario(
        name="latency-spike",
        service="checkout-api",
        title="p99 latency over 2s on checkout-api",
        severity="critical",
        description=(
            "Checkout p99 latency jumped from 180ms to over 2s. "
            "The primary is in a meeting and misses the page."
        ),
        ack_delay_min=(None, 4, None),
        mitigate_delay_min=35,
        resolve_delay_min=20,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # canary checkout has to complete inside the p99 threshold
        # in every region before the incident counts as mitigated
        # — 3m in us-east, where the checkout fleet is smallest
        # and the canary clears fastest, 6m in us-west and 10m in
        # eu-west, where the slow downstream dependency takes
        # longest to drain its backlog before a clean checkout can
        # be measured. The total is 19m, 10m more than the 3m
        # default, so the verified run scores 57/100 where the
        # default-cost run scored 62.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 10,
        },
        hints=(
            "Check the downstream dependency first: a latency spike "
            "with no deploys is usually a slow database or queue.",
            "Compare p99 by endpoint: if only checkout is slow, the "
            "problem is in checkout, not the shared stack.",
            "Shed load before tuning: enable the circuit breaker or "
            "rate-limit non-critical traffic while you dig.",
        ),
    ),
    "cert-expiry": Scenario(
        name="cert-expiry",
        service="edge-tls",
        title="TLS certificate expires in 6 hours",
        severity="high",
        description=(
            "The edge TLS certificate expires in 6 hours and the renewal "
            "job has been failing silently for a week. The renewal is "
            "only real once the new certificate is actually serving in "
            "every region: a TLS handshake check confirms the renewed "
            "cert in 2m in us-east, where the edge PoPs pull the new "
            "cert fastest, 4m in us-west and 7m in eu-west, where the "
            "PoPs hold the old cert longest before they pick up the "
            "replacement."
        ),
        ack_delay_min=(2, None, None),
        mitigate_delay_min=8,
        resolve_delay_min=5,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the renewal is not the same price everywhere: a
        # TLS handshake confirms the new cert in 2m in us-east, 4m
        # in us-west and 7m in eu-west, where the edge PoPs hold the
        # old cert longest before picking up the replacement. The
        # total is 13m, 4m more than the 3m default, so the verified
        # run scores 96/100 where the default-cost run scored 98.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 4, "eu-west": 7,
        },
        hints=(
            "Renew the certificate by hand first; fix the silent renewal "
            "job after the incident is over.",
            "Check the renewal job's logs: a week of silent failures "
            "means its alerting is broken too.",
            "Verify the new certificate is actually serving in every "
            "region before declaring the incident mitigated; edge PoPs "
            "in eu-west hold the old cert longest.",
        ),
    ),
    "deploy-regression": Scenario(
        name="deploy-regression",
        service="search-api",
        title="Error rate 18% after deploy",
        severity="critical",
        description=(
            "Error rate jumped to 18% right after a deploy. Both on-call "
            "engineers miss the page; the manager picks it up. The "
            "rollback is only real once the old version is actually "
            "serving in every region: a canary search query on the "
            "rolled-back version returns good results in 3m in us-east, "
            "where the search fleet is smallest and the rollback lands "
            "fastest, 5m in us-west and 8m in eu-west, where the search "
            "nodes hold the bad version longest before they pick up the "
            "rollback."
        ),
        ack_delay_min=(None, None, 6),
        mitigate_delay_min=45,
        resolve_delay_min=30,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the rollback is not the same price everywhere: a
        # canary search query on the rolled-back version returns good
        # results in 3m in us-east, 5m in us-west and 8m in eu-west,
        # where the search nodes hold the bad version longest before
        # picking up the rollback. The total is 16m, 7m more than the
        # 3m default, so the verified run scores 28/100 where the
        # default-cost run scored 32.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Roll back the deploy first: an 18% error rate starting "
            "right after a deploy is the deploy until proven otherwise.",
            "Compare the error rate by version: if only the new version "
            "errors, the rollback will confirm it.",
            "Freeze further deploys until the bad one is out; a second "
            "deploy on top of a regression hides the cause.",
            "Verify the rollback actually took in every region before "
            "declaring the incident mitigated; eu-west search nodes "
            "hold the bad version longest.",
        ),
    ),
    "queue-backlog": Scenario(
        name="queue-backlog",
        service="orders-queue",
        title="Consumer lag over 2M messages on orders-queue",
        severity="high",
        description=(
            "Order processing is falling behind: consumer lag passed 2M "
            "messages after a downstream slowdown. The primary acks in "
            "4m and scales up consumers to drain the backlog. The drain "
            "is only real once the lag is actually falling in every "
            "region: a test order clears the queue in 3m in us-east, "
            "where the downstream is healthiest and the backlog is "
            "shallowest, 6m in us-west and 9m in eu-west, where the "
            "downstream is slowest and the backlog is deepest, so the "
            "lag takes longest to confirm falling."
        ),
        ack_delay_min=(4, None, None),
        mitigate_delay_min=25,
        resolve_delay_min=15,
        slo_percent=99.5,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the drain is not the same price everywhere: a
        # test order clears the queue in 3m in us-east, 6m in
        # us-west and 9m in eu-west, where the downstream is
        # slowest and the backlog deepest, so the lag takes
        # longest to confirm falling. The total is 18m, 9m more
        # than the 3m default, so the verified run scores 84/100
        # where the default-cost run scored 89.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Scale the consumers up before anything else: lag drains "
            "only as fast as consumption, and the backlog is the "
            "incident.",
            "Check the downstream first: a slow downstream caps how "
            "fast extra consumers can drain the queue.",
            "Confirm the lag is actually falling after scaling; if it "
            "is flat, the consumers are stuck, not short-handed.",
            "Verify the lag is actually falling in every region before "
            "declaring the incident mitigated; eu-west holds the "
            "deepest backlog and takes longest to confirm.",
        ),
    ),
    "dns-outage": Scenario(
        name="dns-outage",
        service="edge-dns",
        title="DNS resolution failing for edge-dns",
        severity="critical",
        description=(
            "Authoritative DNS is returning SERVFAIL for customer domains. "
            "The primary misses the page; the secondary acks in 3m and "
            "fails over to the backup DNS provider. The failover is only "
            "real once DNS resolves in every region: a test lookup clears "
            "in 2m in us-east, where the backup provider's nameservers "
            "answer fastest, 5m in us-west and 8m in eu-west, where "
            "resolvers hold the old SERVFAIL longest on their TTLs."
        ),
        ack_delay_min=(None, 3, None),
        mitigate_delay_min=40,
        resolve_delay_min=25,
        slo_percent=99.99,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the failover is not the same price everywhere:
        # a test lookup resolves in 2m in us-east, 5m in us-west
        # and 8m in eu-west, where resolvers hold the old SERVFAIL
        # longest on their TTLs. The total is 15m, 6m more than the
        # 3m default, so the verified run scores 58/100 where the
        # default-cost run scored 61.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Fail over to the backup DNS provider first; DNS is "
            "foundational, and every minute down blocks everything "
            "else.",
            "Check whether the SERVFAIL is everywhere or one region: "
            "a regional failure points at one nameserver, not the "
            "whole provider.",
            "Verify the failover actually resolves in every region "
            "before declaring the incident mitigated; a bad failover "
            "looks fixed until the TTLs expire, and the resolvers in "
            "eu-west hold the old SERVFAIL longest.",
        ),
    ),
    "payments-outage": Scenario(
        name="payments-outage",
        service="payments-api",
        title="Payments API fully down — SEV-1",
        severity="critical",
        description=(
            "The payments API is returning 500s on every request and "
            "checkout is down. The on-call and the senior both miss "
            "the page; the incident commander picks it up. While the "
            "page goes unanswered the impact grows: degraded checkout, "
            "then checkout down, then payments fully down."
        ),
        ack_delay_min=(None, None, 4),
        mitigate_delay_min=50,
        resolve_delay_min=30,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test payment clears region by region at the price each
        # region's standby payments cluster charges — 4m in
        # us-east, where the standby cluster is already warm, 7m
        # in us-west, where the standby has to re-register its
        # payment-provider credentials before it can take a test
        # charge, and 11m in eu-west, where the provider's
        # European gateway re-authenticates every queued payment
        # before it clears a fresh one. The total is 22m, 13m
        # more than the 3m default, so the verified run scores
        # 26/100 where the default-cost run scored 32.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "Fail over to the standby payments cluster first; "
            "checkout is down and every minute costs revenue.",
            "Check the payment provider's status page: a full outage "
            "with no deploys is usually the provider, not us.",
            "Freeze refunds until checkout is back; a second failure "
            "mode on top of the outage hides the cause.",
        ),
        impact_stages=(
            "Checkout degraded: 5% of payments failing",
            "Checkout down: all payments failing, customers cannot "
            "check out",
            "Payments fully down: checkout and refunds failing, "
            "revenue impact growing",
        ),
    ),
    "sso-outage": Scenario(
        name="sso-outage",
        service="identity-sso",
        title="SSO logins failing, pages going unanswered",
        severity="critical",
        description=(
            "The identity provider is failing every login attempt. "
            "The alert fired, but the pages go to a stale on-call "
            "rotation: the three responders paged have all rotated "
            "off the team, so nobody answers while the impact grows. "
            "The failover to the backup provider is only real once a "
            "test login clears in every region: the backup IdP "
            "answers in 3m in us-east, where its primary region is, "
            "5m in us-west and 8m in eu-west, where sessions must "
            "re-validate against the EU directory and take longest "
            "to confirm."
        ),
        ack_delay_min=(None, None, None),
        mitigate_delay_min=30,
        resolve_delay_min=20,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the failover is not the same price everywhere:
        # a test login clears in 3m in us-east, 5m in us-west and
        # 8m in eu-west, where sessions must re-validate against
        # the EU directory and take longest to confirm. The total
        # is 16m, 7m more than the 3m default. A `run` never
        # reaches the checks — nobody acks, so the incident ends
        # unacked — so the costs are exercised through a drill,
        # where the operator acks and mitigates: ack 2m, mitigate
        # 30m, the checks land at 5m, 10m and 18m, and the
        # verified drill scores 84/100 (mitigation 48m, 222.2%
        # of the monthly error budget burned) where the
        # default-cost drill scored 87.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Fail over to the backup identity provider first; logins "
            "are down and every minute locks out more users.",
            "Check the pager rotation: pages to a stale group explain "
            "why nobody acked, so fix the rotation before the next "
            "incident.",
            "Force a session refresh once the failover is up; sessions "
            "that expired during the outage will not recover on "
            "their own.",
            "Verify a test login clears in every region before "
            "declaring the incident mitigated; eu-west re-validates "
            "sessions against its own directory and takes longest "
            "to confirm.",
        ),
        impact_stages=(
            "Logins failing: new sign-ins erroring, existing sessions "
            "still work",
            "Logins down: no new sign-ins, support queue growing",
            "Sessions expiring: existing sessions timing out, users "
            "locked out entirely",
        ),
    ),
    "config-push": Scenario(
        name="config-push",
        service="edge-config",
        title="Bad config push routes checkout to a dead pool",
        severity="critical",
        description=(
            "A config push, not a code deploy, flipped the checkout "
            "traffic split to a decommissioned pool. The primary "
            "misses the page; the secondary acks 3m late and rolls "
            "the config back, while the impact grows from checkout "
            "errors rising to checkout down in every region. The "
            "rollback is only real once it is confirmed in every "
            "region: the edge-config agents pull the new config at "
            "different speeds, so the rollback lands in 2m in "
            "us-east, where the config service lives, 4m in us-west "
            "and 7m in eu-west, where the agents poll on a slower "
            "schedule and hold the bad traffic split in cache "
            "longest."
        ),
        ack_delay_min=(None, 8, None),
        mitigate_delay_min=30,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the rollback is not the same price everywhere:
        # the edge-config agents pull the new config in 2m in
        # us-east, 4m in us-west and 7m in eu-west, where the agents
        # poll on a slower schedule and hold the bad split longest.
        # The total is 13m, 4m more than the 3m default, so the
        # verified run scores 23/100 where the default-cost run
        # scored 24.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 4, "eu-west": 7,
        },
        hints=(
            "Check the last config change before the code deploys: "
            "a bad config push looks exactly like a bad deploy but "
            "rolls back differently.",
            "Roll back the config push first: push the previous "
            "known-good config, then verify the traffic split is "
            "back before declaring the incident mitigated.",
            "Verify the config actually propagated to every region; "
            "a rollback that only reached one region leaves the "
            "others broken.",
        ),
        impact_stages=(
            "Checkout errors rising: 15% of checkouts failing",
            "Checkout down in all regions: orders failing, customers "
            "cannot pay",
        ),
    ),
    "db-failover": Scenario(
        name="db-failover",
        service="orders-db",
        title="Primary database down, failing over to replica",
        severity="critical",
        description=(
            "The primary database stopped accepting writes and the "
            "automatic failover did not fire. The primary and the "
            "secondary both miss the page; the manager picks it up "
            "2m late and starts the manual failover to the replica, "
            "which completes partway through mitigation while the "
            "impact grows from writes failing to orders down. The "
            "failover is only real once the storage team confirms "
            "the reclaimed volume in every region: the volume check "
            "takes 3m in us-east, where the fleet is smallest, 5m "
            "in us-west and 9m in eu-west, where the fleet is "
            "largest and the team confirms each host's volume "
            "before signing off."
        ),
        ack_delay_min=(None, None, 12),
        mitigate_delay_min=40,
        resolve_delay_min=25,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the failover is not the same price everywhere:
        # the storage team confirms the reclaimed volume in 3m in
        # us-east, 5m in us-west and 9m in eu-west, where the fleet
        # is largest and each host's volume is checked before the
        # team signs off. The total is 17m, 8m more than the 3m
        # default, so the verified run scores 17/100 where the
        # default-cost run scored 20.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 9,
        },
        hints=(
            "Promote the replica first: writes are down until the "
            "failover completes, and every minute costs orders.",
            "Check the replica's replication lag before promoting: "
            "a replica hours behind will lose orders when it "
            "becomes the primary.",
            "Verify writes are landing on the new primary before "
            "declaring the incident mitigated; a failover that only "
            "half-completed looks fixed until the next write.",
        ),
        impact_stages=(
            "Writes failing: primary down, reads still serving "
            "from cache",
            "Orders failing: replica promotion started, cache "
            "expiring",
            "Failover in progress: replica catching up, reads "
            "degrading as the cache drains",
        ),
    ),
    "network-partition": Scenario(
        name="network-partition",
        service="checkout-mesh",
        title="Network partition between datacenters",
        severity="critical",
        description=(
            "The link between the us-east and us-west datacenters "
            "dropped, cutting the services on each side off from "
            "each other. The pages go to responders whose paging "
            "tooling and bastion sit on the unreachable side, so "
            "the primary and the secondary both miss; the manager "
            "picks it up on time and fails traffic over to one "
            "datacenter while the impact grows from cross-region "
            "timeouts to orders stuck to a split-brain risk. The "
            "failover is only real once a test checkout completes "
            "in every region: the check takes 2m in us-east, where "
            "traffic already routes, 6m in us-west, across the "
            "healed link, and 9m in eu-west, where the partition "
            "spans the most AZs and a clean checkout takes longest "
            "to confirm."
        ),
        ack_delay_min=(None, None, 8),
        mitigate_delay_min=45,
        resolve_delay_min=25,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the failover is not the same price everywhere:
        # a test checkout completes in 2m in us-east, 6m in
        # us-west and 9m in eu-west, where the partition spans the
        # most AZs. The total is 17m, 8m more than the 3m default,
        # so the verified run scores 25/100 where the default-cost
        # run scored 29.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Check the inter-datacenter link first: a partition "
            "looks like a service outage on each side, but the "
            "services are fine — the network between them is not.",
            "Fail traffic over to one side before repairing the "
            "link: pick the datacenter with the freshest writes "
            "and route everything there, then fix the link.",
            "Check for split-brain writes before declaring the "
            "incident resolved: both sides accepting writes will "
            "need reconciliation once the partition heals.",
        ),
        impact_stages=(
            "Cross-datacenter traffic failing: us-east cannot "
            "reach us-west, requests timing out",
            "Orders stuck: writes cannot reach the primary "
            "datacenter, checkout queue growing",
            "Split-brain risk: both sides still serving reads, "
            "reconciliation needed once the link returns",
        ),
    ),
    "poison-pill": Scenario(
        name="poison-pill",
        service="billing-queue",
        title="Poison pill message crashing consumers",
        severity="high",
        description=(
            "A single malformed billing event keeps crashing every "
            "consumer that reads it; each crash redelivers the same "
            "message, so the queue depth grows while throughput is "
            "zero. The alert storm buries the primary's page, so the "
            "primary misses; the secondary sees the queue depth "
            "climbing and acks in 4m, then finds the bad offset, "
            "moves it to the dead-letter queue and restarts the "
            "consumers while the impact grows from messages backing "
            "up to billing events stuck. The fix is only real once "
            "the queue is confirmed draining in every region: the "
            "check takes 2m in us-east, 4m in us-west and 8m in "
            "eu-west, where the bad deploy rolled out widest and "
            "the most consumers have to be confirmed clear of the "
            "bad offset."
        ),
        ack_delay_min=(None, 4),
        mitigate_delay_min=50,
        resolve_delay_min=20,
        slo_percent=99.5,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test billing event processes cleanly in 2m in us-east,
        # 4m in us-west and 8m in eu-west, where the bad deploy
        # rolled out widest. The total is 14m, 5m more than the 3m
        # default, so the verified run scores 52/100 where the
        # default-cost run scored 55.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 4, "eu-west": 8,
        },
        hints=(
            "Check the consumer logs for the same message offset "
            "crashing on every retry: a poison pill looks like a "
            "traffic spike, but the queue depth grows while "
            "throughput is zero.",
            "Move the bad message to the dead-letter queue before "
            "restarting the consumers: restarting without removing "
            "it just crashes them again on the same offset.",
            "Add a max-delivery-count guard so one bad message can "
            "never block the queue again, and alert on dead-letter "
            "arrivals.",
        ),
        impact_stages=(
            "Messages backing up: consumers crashing on the same "
            "offset, queue depth rising",
            "Billing events stuck: orders placed but not billed, "
            "invoices delayed",
        ),
    ),
    "cdn-purge-failure": Scenario(
        name="cdn-purge-failure",
        service="edge-cdn",
        title="CDN purge silently fails, stale assets keep serving",
        severity="high",
        description=(
            "A bad deploy shipped new asset references, and the CDN "
            "purge that was supposed to clear the old ones silently "
            "failed: the purge API returned 200 and the dashboard "
            "says purged, but nothing was actually invalidated, so "
            "users see mixed old and new content and support tickets "
            "spike. The primary does not believe the page at first — "
            "the dashboard says the purge worked — and acks 3m late, "
            "then forces a full invalidation and ships versioned "
            "asset URLs while the stale content spreads. Confirming "
            "the fix costs more the farther the region: a cold edge "
            "node in us-east fetches the new asset in 2m, us-west in "
            "4m, eu-west in 6m, and ap-southeast — where the cold "
            "edge node has to pull the new asset across the Pacific "
            "before the check can confirm it — in 8m."
        ),
        ack_delay_min=(8, None, None),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west", "ap-southeast"),
        # Verifying the fix is not the same price everywhere: a
        # cold edge node fetches the new asset in 2m in us-east,
        # 4m in us-west and 6m in eu-west, but 8m in ap-southeast,
        # where the cold edge node has to pull the new asset across
        # the Pacific before the check can confirm it. The total is
        # 20m, 8m more than the 3m default, so the verified run
        # scores 30/100 where the default-cost run scored 32.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 4, "eu-west": 6, "ap-southeast": 8,
        },
        hints=(
            "Check the purge by fetching the asset yourself, not by "
            "trusting the purge dashboard: a purge API that returns "
            "200 without purging is the classic silent failure.",
            "Force a full invalidation and ship versioned asset "
            "URLs: purging the same paths again will fail the same "
            "silent way, and versioned URLs stop the old bundle "
            "from being served at all.",
            "Verify the fix from a cold edge node in every region: "
            "a purge that reached one region leaves the others "
            "serving stale assets.",
        ),
        impact_stages=(
            "Some users seeing stale assets: mixed old and new "
            "content after the deploy",
            "Stale checkout assets: users on the old checkout flow, "
            "support tickets spiking",
            "Widespread stale content: most users on the old "
            "bundle, checkout errors rising",
        ),
    ),
    "fraud-rules-misfire": Scenario(
        name="fraud-rules-misfire",
        service="payments-fraud",
        title="Fraud rules update declining every legitimate payment",
        severity="critical",
        description=(
            "A fraud-rules update shipped to the payments fraud service "
            "starts declining every legitimate card payment as suspected "
            "fraud. Checkout itself is up, but no payment goes through, "
            "so revenue stops. The primary is in the rules-deploy review "
            "with their phone on silent and misses the page; the secondary "
            "sees payments being declined and acks in 2m — inside the "
            "fast policy's 2m window — then rolls back the rules update "
            "while the impact grows from payments declining to checkout "
            "blocked."
        ),
        ack_delay_min=(None, 2),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the rollback is not the same price everywhere:
        # a test payment clears fast in the two US regions (2m each),
        # but eu-west takes 5m — the test card must clear 3-D Secure
        # with a European issuer before the rollback is confirmed.
        # The total is 9m, the same as the 3m default, so the score
        # is unchanged; only the checks land at different times.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 2, "eu-west": 5,
        },
        hints=(
            "Check the fraud-rules deploy first: payments declining "
            "right after a rules update is the rules until proven "
            "otherwise.",
            "Roll back the rules update before digging into the decline "
            "codes: a rollback is fast, and every minute of declines "
            "costs revenue.",
            "Verify a test payment goes through after the rollback "
            "before declaring the incident mitigated; a rollback that "
            "only reached one region leaves the others declining.",
        ),
        impact_stages=(
            "Payments declining: legitimate cards flagged as fraud, "
            "checkout success rate falling",
            "Checkout blocked: most payments declined, orders failing, "
            "revenue stopped",
        ),
    ),
    "key-rotation": Scenario(
        name="key-rotation",
        service="payments-tokens",
        title="Key rotation breaks saved-card decryption",
        severity="critical",
        description=(
            "A scheduled KMS key rotation retired the old data key "
            "before the new one had propagated to every payments "
            "worker, so stored card tokens can no longer be decrypted "
            "and saved-card checkouts fail. The on-call is mid-handover "
            "on another incident bridge and acks 2m late against the "
            "sev1 policy's 3m window, then rolls the rotation back "
            "while the impact grows from saved-card checkouts failing "
            "to payments blocked. Confirming the rollback costs more "
            "the farther the region: workers in us-east pick up the "
            "restored key in 2m, us-west in 4m, and eu-west — where "
            "workers cache the key version longest — in 8m, so the "
            "last saved-card test payment only decrypts once the key "
            "has crossed the Atlantic."
        ),
        ack_delay_min=(5,),
        mitigate_delay_min=35,
        resolve_delay_min=20,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the rollback is not the same price everywhere:
        # a saved-card test payment decrypts in 2m in us-east, where
        # workers pick up the restored key almost at once, in 4m in
        # us-west, and in 8m in eu-west, where workers cache the key
        # version longest. The total is 14m, 5m more than the 3m
        # default, so the verified run scores 27/100 where the
        # default-cost run scored 28.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 4, "eu-west": 8,
        },
        hints=(
            "Roll back the key rotation first: the old key still "
            "decrypts the stored tokens, and a rollback is faster "
            "than re-encrypting every token with the new key.",
            "Check which workers got the new key: a rotation that "
            "only reached some workers looks like a partial outage, "
            "not a key problem, until you compare the key versions.",
            "Verify a saved-card test payment decrypts after the "
            "rollback before declaring the incident mitigated; "
            "tokens that still fail will keep checkout down.",
        ),
        impact_stages=(
            "Saved-card checkouts failing: stored tokens cannot be "
            "decrypted, new cards still work",
            "Checkout failing: token cache expiring, saved cards and "
            "one-click checkout down",
            "Payments blocked: tokens unusable everywhere, customers "
            "cannot pay at all",
        ),
    ),
    "retry-storm": Scenario(
        name="retry-storm",
        service="notifications-push",
        title="Retry storm rate-limits the push provider",
        severity="critical",
        description=(
            "A bad deploy to the push notification service dropped the "
            "backoff between delivery retries, so every failed push is "
            "retried immediately; the retry loop floods the push "
            "provider, which rate-limits the account, and no push "
            "notifications go out at all. The primary is in the deploy "
            "review and assumes the page is noise from the deploy's "
            "own alerts, so they ack 1m late against the fast "
            "policy's 2m window, then kill the retry loop and drain "
            "the queue while the impact grows from retries flooding "
            "the provider to notifications fully down. The fix only "
            "counts once a test push actually delivers in every "
            "region: the provider's regional gateways drain the "
            "retry backlog at different speeds, so a test push "
            "clears in 2m in us-east, 5m in us-west, and 8m in "
            "eu-west — where the provider's European gateway is "
            "still draining the backlog of retries before it "
            "accepts a fresh test push."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=15,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test push clears in 2m in us-east, 5m in us-west, and 8m
        # in eu-west, where the provider's European gateway is
        # still draining the retry backlog before it accepts a
        # fresh test push. The total is 15m, 6m more than the 3m
        # default, so the verified run scores 43/100 where the
        # default-cost run scored 44.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Kill the retry loop first: retries without backoff are "
            "the flood, and every retry costs provider quota while "
            "the loop runs.",
            "Check the push provider's rate-limit status: a 429 storm "
            "right after a deploy is the deploy, not the provider.",
            "Drain the retry queue before re-enabling delivery: "
            "re-enabling with a full queue just restarts the flood, "
            "and verify a test push delivers in every region before "
            "declaring the incident mitigated — a gateway still "
            "draining its backlog will drop it.",
        ),
        impact_stages=(
            "Retries flooding the provider: delivery attempts spiking, "
            "push latency climbing",
            "Provider rate-limiting the account: pushes throttled, "
            "notifications delayed",
            "Notifications fully down: no pushes going out, users "
            "missing alerts",
        ),
    ),
    "waf-rules-block": Scenario(
        name="waf-rules-block",
        service="edge-waf",
        title="WAF rules update blocking legitimate checkout traffic",
        severity="critical",
        description=(
            "A WAF rules update shipped to the edge WAF starts blocking "
            "legitimate checkout requests as suspected bots: checkout "
            "itself is up, but real customers cannot pay, so revenue "
            "stops. The primary sees the block rate spike and acks in "
            "2m — on time — then rolls the rules update back while the "
            "impact grows from checkout requests blocked to checkout "
            "down. The rollback is only real once it is confirmed in "
            "every region, and the far region is slow to confirm: the "
            "ap-southeast edge PoP only pulls WAF rules every 15 "
            "minutes, so checking the fix there waits out the poll."
        ),
        ack_delay_min=(2, None, None),
        mitigate_delay_min=13,
        resolve_delay_min=10,
        slo_percent=99.9,
        regions=("us-east", "eu-west", "ap-southeast"),
        # Verifying the rollback is not the same price everywhere:
        # a test request clears in 3m in us-east and 5m in eu-west,
        # but ap-southeast takes 14m — the edge PoP there only pulls
        # WAF rules every 15 minutes, so the check waits out the
        # poll. The total is 22m, and that is the point: without
        # verification the incident mitigates in 15m, inside the
        # grace, and scores 100 (grade A); verified in every region
        # it mitigates in 37m and scores 89 (grade B) — the slow far
        # region costs a whole grade.
        verify_delay_min_by_region={
            "us-east": 3, "eu-west": 5, "ap-southeast": 14,
        },
        hints=(
            "Check the WAF rules deploy first: legitimate checkouts "
            "blocked right after a rules update is the rules until "
            "proven otherwise.",
            "Roll back the rules update before digging into the block "
            "reasons: a rollback is fast, and every minute of blocks "
            "costs revenue.",
            "Verify a test checkout goes through after the rollback "
            "before declaring the incident mitigated; a rollback that "
            "only reached one region leaves the others blocking.",
        ),
        impact_stages=(
            "Checkout requests blocked: legitimate customers flagged "
            "as bots, checkout success rate falling",
            "Checkout down: most checkouts blocked, orders failing, "
            "revenue stopped",
        ),
    ),
    "cache-poisoning": Scenario(
        name="cache-poisoning",
        service="storefront-cache",
        title="Cache poisoning serves stale prices across stores",
        severity="critical",
        description=(
            "A deploy to the pricing service starts writing cache "
            "entries with a key format that drops the tenant segment, "
            "so entries collide across stores: shoppers see another "
            "store's prices and cart contents. The primary's page is "
            "buried under a storm of cache-eviction alerts, so they "
            "miss; the secondary acks 2m late, then flushes the "
            "poisoned keyspace and re-warms the cache while the impact "
            "grows from stale prices to wrong charges at checkout. "
            "The fix is only real once a test request returns fresh "
            "prices in every region: the flush propagates in 4m in "
            "us-east, 6m in us-west and 9m in eu-west, where edge "
            "caches hold the poisoned entries longest on their TTLs."
        ),
        ack_delay_min=(None, 7),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test request returns fresh prices in 4m in us-east, 6m
        # in us-west and 9m in eu-west, where edge caches hold the
        # poisoned entries longest on their TTLs. The total is 19m,
        # 10m more than the 3m default, so the verified run scores
        # 33/100 where the default-cost run scored 36.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Check the cache keys first: entries written after the "
            "deploy that are missing the tenant segment are the "
            "poison — a key collision looks like stale data, not a "
            "cache outage.",
            "Flush the poisoned keyspace before re-warming: "
            "re-warming over poisoned entries just re-serves them, "
            "and flush the whole prefix, not one key.",
            "Verify a test request returns fresh prices in every "
            "region before declaring the incident mitigated; edge "
            "caches in eu-west hold the poisoned entries longest on "
            "their TTLs.",
        ),
        impact_stages=(
            "Stale prices served: product pages showing pre-change "
            "prices, customers seeing the wrong amounts",
            "Checkout charging wrong prices: carts priced from "
            "poisoned entries, orders placed at the wrong amount",
        ),
    ),
    "webhook-outage": Scenario(
        name="webhook-outage",
        service="webhooks-outbound",
        title="Webhook provider down, outbound event deliveries failing",
        severity="critical",
        description=(
            "The third-party webhook provider went down, so outbound "
            "event deliveries are failing and queueing up: order "
            "confirmations, shipping updates and payment receipts "
            "never reach the customers who subscribed to them, and "
            "the retries back off while the queue grows. The "
            "primary's page is buried under a storm of "
            "delivery-failure alerts, so they miss; the secondary "
            "acks 1m late, then fails over to the backup provider "
            "and drains the queued events while the impact grows "
            "from deliveries failing to customers missing events. "
            "The fix is only real once a test webhook actually "
            "delivers in every region: the provider's gateway "
            "recovers first in us-east, where the queue is "
            "shallowest, in 3m; us-west takes 5m, where the backlog "
            "of queued events has to drain before a fresh test "
            "delivery is accepted; and eu-west takes 8m, where the "
            "provider's EU endpoint comes back last and each queued "
            "payload has to be re-signed before it can be delivered."
        ),
        ack_delay_min=(None, 6),
        mitigate_delay_min=35,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test webhook delivers in 3m in us-east, where the
        # provider's gateway recovers first and the queue is
        # shallowest, in 5m in us-west, where the backlog of queued
        # events has to drain before a fresh test delivery is
        # accepted, and in 8m in eu-west, where the provider's EU
        # endpoint comes back last and each queued payload has to
        # be re-signed before it can be delivered. The total is
        # 16m, 7m more than the 3m default, so the verified run
        # scores 45/100 where the default-cost run scored 47.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Check the webhook provider's status first: deliveries "
            "failing everywhere at once is the provider, not your "
            "queue — and fail over to the backup provider before "
            "digging into the retries.",
            "Drain the queued events after the failover: the queue "
            "holds deliveries customers are still waiting on, and "
            "re-enabling delivery with a full queue just restarts "
            "the backlog.",
            "Verify a test webhook actually delivers in every region "
            "before declaring the incident mitigated; a gateway "
            "still draining its backlog will drop it, and eu-west "
            "re-signs every queued payload before delivery.",
        ),
        impact_stages=(
            "Deliveries failing: outbound webhooks erroring, events "
            "queueing up instead of reaching subscribers",
            "Customers missing events: order confirmations and "
            "shipping updates never delivered, support tickets "
            "rising",
        ),
    ),
    "feature-flag-misfire": Scenario(
        name="feature-flag-misfire",
        service="checkout-flags",
        title="Feature flag misfire enables unfinished checkout for everyone",
        severity="critical",
        description=(
            "A feature-flag rollout meant to enable the new checkout "
            "for 5% of users instead enables it for everyone: the "
            "flag evaluation service misreads the rollout percentage "
            "after a bad deploy, so every shopper lands on the "
            "unfinished checkout, which errors on payment and drops "
            "carts. The primary's page is buried under a storm of "
            "flag-evaluation error alerts, so they miss; the "
            "secondary acks in 4m, on time, then kills the flag and "
            "rolls the evaluation service back while the impact "
            "grows from shoppers hitting the unfinished checkout to "
            "carts being dropped. The fix is only real once the flag "
            "is confirmed off in every region: the flag evaluation "
            "cache holds the bad value on its TTL, so a test checkout "
            "clears in 3m in us-east, 5m in us-west, 7m in eu-west "
            "and 10m in ap-southeast, where the cache holds the "
            "flag longest before it re-evaluates."
        ),
        ack_delay_min=(None, 4),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west", "ap-southeast"),
        # Verifying the fix is not the same price everywhere: the
        # flag evaluation cache holds the bad value on its TTL, so
        # a test checkout clears in 3m in us-east, 5m in us-west,
        # 7m in eu-west and 10m in ap-southeast, where the cache
        # holds the flag longest before it re-evaluates. The total
        # is 25m, 13m more than the 3m default, so the verified run
        # scores 57/100 where the default-cost run scored 63.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 7, "ap-southeast": 10,
        },
        hints=(
            "Check the flag evaluation service first: an unfinished "
            "checkout appearing for everyone right after a flag "
            "rollout is the flag, not the checkout code.",
            "Kill the flag before rolling anything back: turning "
            "the flag off stops the bleeding in seconds, and the "
            "evaluation-service rollback can follow.",
            "Verify a test checkout goes through the old flow in "
            "every region before declaring the incident mitigated; "
            "the flag cache in ap-southeast holds the bad value "
            "longest on its TTL.",
        ),
        impact_stages=(
            "Shoppers hitting the unfinished checkout: the new "
            "flow erroring on payment, carts being dropped",
            "Checkout down for everyone: the unfinished flow is "
            "the only flow, orders failing, revenue stopped",
        ),
    ),
    "payment-processor-outage": Scenario(
        name="payment-processor-outage",
        service="checkout-payments",
        title="Card processor down, checkout cannot take payments",
        severity="critical",
        description=(
            "The third-party card processor is down: every card "
            "authorization errors, so checkout cannot take payments "
            "at all. The team has to decide whether to wait for the "
            "vendor to recover, fail over to the secondary processor "
            "— cards only, no wallets, a degraded path — or shed "
            "load by queueing checkouts until payments work again. "
            "The primary's page is buried under a storm of "
            "checkout-error alerts, so they miss; the secondary "
            "acks 2m late, then fails over to the secondary "
            "processor and starts queueing checkouts while the "
            "impact grows from card payments failing to checkouts "
            "queueing up. The fix is only real once a test charge "
            "actually clears in every region: the secondary "
            "processor settles in 3m in us-east, 6m in us-west and "
            "9m in eu-west, where its EU endpoint settles slowest."
        ),
        ack_delay_min=(None, 7),
        mitigate_delay_min=28,
        resolve_delay_min=18,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test charge clears in 3m in us-east, 6m in us-west and
        # 9m in eu-west, where the secondary processor's EU
        # endpoint settles slowest. The total is 18m, 9m more
        # than the 3m default, so the verified run scores 34/100
        # where the default-cost run scored 37.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Check the processor's status page first: card "
            "failures everywhere at once with no deploy is the "
            "vendor, not checkout — and start the failover to the "
            "secondary processor instead of waiting on the vendor.",
            "Shed load while the failover runs: queue checkouts "
            "instead of letting them fail, so a customer retries "
            "once instead of hammering a dead processor.",
            "Verify a test charge actually clears in every region "
            "before declaring the incident mitigated; the "
            "secondary processor's EU endpoint settles slowest.",
        ),
        impact_stages=(
            "Card payments failing: authorizations erroring, "
            "customers retrying and failing",
            "Checkouts queueing: card payments down everywhere, "
            "orders backing up while the team fails over",
        ),
    ),
    "vault-outage": Scenario(
        name="vault-outage",
        service="secrets-vault",
        title="Secrets manager down, services cannot fetch secrets",
        severity="critical",
        description=(
            "The secrets manager is down after its storage backend "
            "lost quorum: every secret fetch errors, so any service "
            "that restarts crash-loops on startup and no deploy can "
            "ship. The team has to fail over to the secondary vault "
            "cluster — and stop restarting services until it is up, "
            "because a restart while Vault is down turns a running "
            "service into a crash-looping one. The primary's page is "
            "buried under a storm of crash-loop alerts, so they "
            "miss; the secondary is in the storage-backend review "
            "and misses too; the manager is in an incident-review "
            "meeting, phone on silent, and acks 3m late against the "
            "fast policy's 5m window, then starts the failover while "
            "the impact grows from secret fetches failing to "
            "services restarting without secrets. The fix is only "
            "real once a test secret actually fetches in every "
            "region: the replica lags in 2m in us-east, 5m in "
            "us-west and 9m in eu-west, where it lags the primary "
            "longest."
        ),
        ack_delay_min=(None, None, 8),
        mitigate_delay_min=30,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test secret fetches in 2m in us-east, 5m in us-west and
        # 9m in eu-west, where the replica lags the primary
        # longest. The total is 16m, 7m more than the 3m default,
        # so the verified run scores 17/100 where the
        # default-cost run scored 18.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 5, "eu-west": 9,
        },
        hints=(
            "Fail over to the secondary vault cluster first: "
            "nothing can start until secret fetches work again, "
            "and every restart without secrets crash-loops.",
            "Stop the deploy pipeline and freeze restarts while "
            "Vault is down: a restart turns a running service "
            "into a crash-looping one.",
            "Verify a test secret actually fetches in every region "
            "before declaring the incident mitigated; the eu-west "
            "replica lags the primary longest.",
        ),
        impact_stages=(
            "Secret fetches failing: new pods crash-looping on "
            "startup, deploys blocked",
            "Services restarting without secrets: checkout and "
            "payments shedding traffic",
            "Vault failover in progress: secondary cluster "
            "catching up, leases expiring",
        ),
    ),
    "schema-migration": Scenario(
        name="schema-migration",
        service="orders-api",
        title="Schema migration locks the orders table",
        severity="critical",
        description=(
            "A deploy runs a schema migration that adds a NOT NULL "
            "column with no default, and the ALTER TABLE takes an "
            "exclusive lock on the orders table: every write queues "
            "behind the migration and times out, so orders stop "
            "being placed. The primary's page is buried under a "
            "storm of slow-query alerts, so they miss; the senior "
            "is mid-deploy-review and acks 2m late against the "
            "sev1 policy's 5m window, then kills the migration "
            "and rolls it back while the impact grows from writes "
            "queueing to orders failing. The fix is only real once "
            "a test order actually writes in every region: the "
            "rollback has to reach each region's replica, so the "
            "check takes 3m in us-east, 6m in us-west and 8m in "
            "eu-west, where the replica applies the rollback "
            "slowest."
        ),
        ack_delay_min=(None, 7),
        mitigate_delay_min=40,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test order writes in 3m in us-east, 6m in us-west and
        # 8m in eu-west, where the replica applies the rollback
        # slowest. The total is 17m, 8m more than the 3m default,
        # so the verified run scores 32/100 where the
        # default-cost run scored 35.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 8,
        },
        hints=(
            "Kill the migration first: the ALTER TABLE holds an "
            "exclusive lock, and no write gets through until it "
            "is gone — the lock is the incident, not the slow "
            "queries.",
            "Roll the migration back before re-running it: a "
            "migration that adds a NOT NULL column with no default "
            "will lock the table the same way a second time.",
            "Verify a test order actually writes in every region "
            "before declaring the incident mitigated; the eu-west "
            "replica applies the rollback slowest, and a region "
            "still locked keeps failing writes.",
        ),
        impact_stages=(
            "Writes queueing: inserts timing out behind the "
            "migration lock, orders backing up",
            "Orders failing: the write queue full, checkouts "
            "timing out, orders lost",
        ),
    ),
    "email-provider-outage": Scenario(
        name="email-provider-outage",
        service="comms-email",
        title="Transactional email provider down, mail never sends",
        severity="critical",
        description=(
            "The transactional email provider is down: password "
            "resets, order confirmations and receipts never send — "
            "the provider accepts the messages and drops them, so "
            "the queue grows while nothing reaches a customer. The "
            "team has to fail over to the backup provider and replay "
            "the queued mail, because a failover without the replay "
            "leaves every customer who already asked for a reset "
            "locked out. The primary's page is buried under a storm "
            "of delivery-failure alerts, so they miss; the senior "
            "is on the vendor status call and misses too; the "
            "incident commander is in an exec review, phone on "
            "silent, and acks 3m late against the sev1 policy's "
            "10m window, then starts the failover while the impact "
            "grows from password resets failing to order "
            "confirmations not sending to transactional email fully "
            "down. The fix is only real once a test email actually "
            "delivers in every region: the backup provider's "
            "regional relays clear the queue at different speeds, "
            "so the check takes 3m in us-east, 5m in us-west and "
            "8m in eu-west, where the relay re-authenticates every "
            "queued message before it sends."
        ),
        ack_delay_min=(None, None, 13),
        mitigate_delay_min=40,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test email delivers in 3m in us-east, 5m in us-west and
        # 8m in eu-west, where the relay re-authenticates every
        # queued message before it sends. The total is 16m, 7m
        # more than the 3m default, so the verified run scores
        # 16/100 where the default-cost run scored 19.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Fail over to the backup email provider first: "
            "transactional mail is down and every minute leaves "
            "more customers locked out of their accounts.",
            "Replay the queued mail after the failover: the queue "
            "holds password resets customers are still waiting on, "
            "and skipping the replay leaves them locked out even "
            "after the provider is back.",
            "Verify a test email actually delivers in every region "
            "before declaring the incident mitigated; the eu-west "
            "relay re-authenticates every queued message before it "
            "sends, and a region still queueing keeps customers "
            "waiting.",
        ),
        impact_stages=(
            "Password resets failing: reset emails never arriving, "
            "customers locked out of their accounts",
            "Order confirmations not sending: receipts and shipping "
            "updates queued, support tickets rising",
            "Transactional email fully down: no resets, "
            "confirmations or receipts going out, accounts "
            "unrecoverable",
        ),
    ),
    "clock-skew": Scenario(
        name="clock-skew",
        service="checkout-api",
        title="Clock skew breaks leases and ordering across regions",
        severity="critical",
        description=(
            "A bad config push kills the NTP daemon on part of the "
            "fleet, and the affected hosts drift minutes apart: "
            "leases expire early, so idempotency locks are released "
            "while requests are still in flight and duplicate "
            "charges appear; events are timestamped out of order, "
            "so checkout state disagrees across regions; and "
            "leader election flaps, because nodes that disagree "
            "about the time disagree about who holds the lock. The "
            "team has to freeze the election, restart NTP and force "
            "a step resync on the drifted hosts — a slow slew would "
            "take hours to close a minutes-wide gap — and then "
            "verify the clocks agree before trusting any lease "
            "again. The primary's page is buried under a storm of "
            "duplicate-charge alerts, so they miss; the senior is "
            "chasing a payments discrepancy and acks 4m late "
            "against the sev1 policy's 5m window, then freezes the "
            "election while the impact grows from leases expiring "
            "early to ordering breaking to leader election "
            "flapping. The fix is only real once every region's "
            "clocks agree within tolerance: the check takes 4m in "
            "us-east, 6m in us-west and 9m in eu-west, where the "
            "hosts drifted furthest and take longest to resync."
        ),
        ack_delay_min=(None, 9),
        mitigate_delay_min=40,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: the
        # clocks are checked region by region at the price each
        # region's drift charges — 4m in us-east, 6m in us-west
        # and 9m in eu-west, where the hosts drifted furthest.
        # The total is 19m, 16m more than the 3m default, so the
        # verified run scores 10/100 where the default-cost run
        # scored 11.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Freeze the leader election first: no decision made on "
            "a skewed clock can be trusted, and every election "
            "held while the clocks disagree makes the flapping "
            "worse.",
            "Restart NTP and force a step resync on the drifted "
            "hosts: a slow slew takes hours to close a "
            "minutes-wide gap, and the leases stay broken until "
            "the clocks agree.",
            "Verify every region's clocks agree within tolerance "
            "before declaring the incident mitigated; the eu-west "
            "hosts drifted furthest and take longest to resync, "
            "and a region still skewed keeps expiring leases "
            "early.",
        ),
        impact_stages=(
            "Leases expiring early: idempotency locks released "
            "while requests are still in flight, duplicate charges "
            "appearing",
            "Ordering broken: events timestamped out of order, "
            "checkout state disagreeing across regions",
            "Leader election flapping: nodes disagreeing about who "
            "holds the lock, writes failing",
        ),
    ),
    "search-index-corruption": Scenario(
        name="search-index-corruption",
        service="search-index",
        title="Search index corrupted after a bad deploy",
        severity="critical",
        description=(
            "A bad deploy ships a new analyzer that tokenizes "
            "product names wrong, and a disk fault on one shard "
            "host corrupts the segments it holds: queries return "
            "stale listings for products that changed days ago, "
            "new products never appear in results at all, and "
            "some searches return products that have nothing to "
            "do with the query. There is no clean alert — the "
            "search error rate stays flat, because the queries "
            "succeed, they just return the wrong answers — so the "
            "team only finds out from user reports and a slow "
            "climb in zero-result searches, and then has to freeze "
            "writes to the index, rebuild it from the source of "
            "truth instead of the corrupted segments, and verify "
            "a sample of known queries returns the right results "
            "before trusting search again. The primary's page is "
            "buried under a storm of zero-result-search alerts, "
            "so they miss; the senior is chasing a checkout "
            "discrepancy and acks 2m late against the sev1 "
            "policy's 5m window, then freezes index writes while "
            "the impact grows from results going stale to results "
            "coming back wrong to search becoming unusable. The "
            "fix is only real once a sample of known queries "
            "returns the right results in every region: the check "
            "takes 5m in us-east, 7m in us-west and 10m in "
            "eu-west, where the index shard is largest and takes "
            "longest to rebuild."
        ),
        ack_delay_min=(None, 7),
        mitigate_delay_min=45,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # sample of known queries is checked region by region at
        # the price each region's rebuild charges — 5m in
        # us-east, 7m in us-west and 10m in eu-west, where the
        # index shard is largest and takes longest to rebuild.
        # The total is 22m, 13m more than the 3m default, so the
        # verified run scores 29/100 where the default-cost run
        # scored 34.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 7, "eu-west": 10,
        },
        hints=(
            "Freeze writes to the index first: every document "
            "indexed against the corrupted postings makes the "
            "rebuild harder to verify.",
            "Rebuild the index from the source of truth, not from "
            "the corrupted segments: reindexing bad data just "
            "reproduces the corruption.",
            "Verify a sample of known queries returns the right "
            "results in every region before declaring the incident "
            "mitigated; the eu-west shard is largest and takes "
            "longest to rebuild, and a region still serving stale "
            "results keeps customers from finding what they "
            "searched for.",
        ),
        impact_stages=(
            "Search results stale: listings days out of date, new "
            "products missing from results",
            "Search results wrong: corrupted postings returning "
            "unrelated products, conversion dropping",
            "Search unusable: index rebuild in progress, queries "
            "timing out or returning nothing",
        ),
    ),
    "object-storage-outage": Scenario(
        name="object-storage-outage",
        service="media-store",
        title="Object storage outage breaks uploads and images",
        severity="critical",
        description=(
            "A bad deploy to the storage gateway corrupts the "
            "metadata index the object store uses to address its "
            "objects: the bytes are still on disk, but reads cannot "
            "find them, so product images 404, uploads return 500s, "
            "and receipts cannot be fetched. There is no clean "
            "alert — the store's health check only probes the "
            "gateway, which still answers, so the team only finds "
            "out from a climb in broken-image reports and failed "
            "uploads, and then has to fail over reads to the "
            "secondary region's replicated bucket and replay the "
            "queued uploads, because a failover without the replay "
            "leaves every upload from the outage window lost. The "
            "primary acks in 3m, on time against the standard "
            "policy's 5m window, then fails over reads while the "
            "impact grows from uploads failing to images breaking "
            "to the store becoming unusable. The fix is only real "
            "once a sample of known objects returns the right bytes "
            "in every region: the check takes 4m in us-east, 6m in "
            "us-west and 9m in eu-west, where the replica lags the "
            "primary longest and takes longest to catch up."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=40,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # sample of known objects is checked region by region at
        # the price each region's replica charges — 4m in us-east,
        # 6m in us-west and 9m in eu-west, where the replica lags
        # the primary longest and takes longest to catch up.
        # The total is 19m, 10m more than the 3m default, so the
        # verified run scores 77/100 where the default-cost run
        # scored 82.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Fail over reads to the secondary region's replicated "
            "bucket first: the objects are still on disk there, and "
            "reads recover while the primary index is repaired.",
            "Replay the queued uploads after the failover: a "
            "failover without the replay leaves every upload from "
            "the outage window lost.",
            "Verify a sample of known objects — an upload, a "
            "product image and a receipt — returns the right bytes "
            "in every region before declaring the incident "
            "mitigated; the eu-west replica lags longest, and a "
            "region still serving 404s keeps customers from seeing "
            "what they bought.",
        ),
        impact_stages=(
            "Uploads failing: new images and receipts cannot be "
            "stored, uploads returning 500s",
            "Images breaking: product pages serving broken images "
            "as cached copies expire",
            "Store unusable: reads failing across regions, uploads "
            "queued, receipts unreachable",
        ),
    ),
    "container-registry-outage": Scenario(
        name="container-registry-outage",
        service="image-registry",
        title="Container registry outage blocks deploys and image pulls",
        severity="critical",
        description=(
            "The container registry stops serving image pulls: the "
            "registry is unreachable, and when it does answer it "
            "serves stale or corrupt manifests, so new deploys fail "
            "at the pull step, rollbacks are blocked for the same "
            "reason, and any node that restarts cannot pull its "
            "image and stays down. Running workloads are unaffected "
            "until they restart, which is what makes the incident "
            "sneaky: the service looks healthy while the fleet "
            "quietly loses the ability to change. There is no clean "
            "alert — the registry's health check probes the load "
            "balancer, which still answers, so the team only finds "
            "out from a climb in failed deploys and image-pull "
            "errors, and then has to fail over pulls to the mirrored "
            "registry and promote the cached images, because a "
            "failover without the promotion leaves every node "
            "pulling from a mirror that never held the images it "
            "needs. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then fails over pulls "
            "while the impact grows from deploys failing to nodes "
            "unable to restart to rollbacks blocked. The fix is "
            "only real once a known image pulls and starts in every "
            "region: the check takes 3m in us-east, 6m in us-west "
            "and 11m in eu-west, where the mirror is coldest and "
            "the largest base images take longest to re-pull."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=35,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # known image is pulled and started region by region at
        # the price each region's mirror charges — 3m in us-east,
        # 6m in us-west and 11m in eu-west, where the mirror is
        # coldest and the largest base images take longest to
        # re-pull. The total is 20m, 11m more than the 3m
        # default, so the verified run scores 78/100 where the
        # default-cost run scored 84.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 11,
        },
        hints=(
            "Fail over pulls to the mirrored registry first: the "
            "images are still cached there, and deploys recover "
            "while the primary registry is repaired.",
            "Promote the cached images after the failover, and pin "
            "deploys to image digests: a failover without the "
            "promotion leaves nodes pulling from a mirror that "
            "never held the images they need, and the latest tag "
            "cannot be trusted while the registry serves stale "
            "manifests.",
            "Verify a known image pulls and starts in every region "
            "before declaring the incident mitigated; the eu-west "
            "mirror is coldest and takes longest to warm, and a "
            "region still failing pulls keeps its nodes from "
            "restarting.",
        ),
        impact_stages=(
            "Deploys failing: new deploys failing at the image "
            "pull step, rollbacks blocked for the same reason",
            "Nodes unable to restart: restarted nodes cannot pull "
            "their image and stay down, fleet slowly shrinking",
            "Fleet frozen: no deploy, no rollback and no restart "
            "can pull an image anywhere",
        ),
    ),
    "kafka-outage": Scenario(
        name="kafka-outage",
        service="orders-events",
        title="Message broker outage stalls order events",
        severity="critical",
        description=(
            "The message broker cluster loses quorum: a bad broker "
            "deploy and a disk fault on two brokers take the "
            "cluster down, so producers cannot publish and "
            "consumers stall, and order events stop flowing — "
            "orders are still placed, but fulfilment, email and "
            "inventory never hear about them, so placed orders "
            "sit invisible downstream. There is no clean alert — "
            "the producers buffer and retry silently, and consumer "
            "lag climbs slowly, so the team only finds out from "
            "customers asking where their order confirmation is, "
            "and then has to fail over producers and consumers to "
            "the standby cluster and replay from the last "
            "committed offsets, because a failover without the "
            "replay loses every event from the outage window, and "
            "replaying from the start double-processes orders. "
            "The primary acks in 3m, on time against the standard "
            "policy's 5m window, then fails over to the standby "
            "cluster while the impact grows from events stalling "
            "to consumers lagging to orders stuck. The fix is only "
            "real once a test event publishes and is consumed in "
            "every region: the check takes 2m in us-east, 5m in "
            "us-west and 9m in eu-west, where the consumers lag "
            "longest and take longest to catch up."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=30,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test event is published and consumed region by region
        # at the price each region's consumers charge — 2m in
        # us-east, 5m in us-west and 9m in eu-west, where the
        # consumers lag longest and take longest to catch up.
        # The total is 16m, 7m more than the 3m default, so the
        # verified run scores 83/100 where the default-cost run
        # scored 87.
        verify_delay_min_by_region={
            "us-east": 2, "us-west": 5, "eu-west": 9,
        },
        hints=(
            "Fail over producers and consumers to the standby "
            "cluster first: events flow again while the primary "
            "brokers are repaired.",
            "Replay from the last committed offsets after the "
            "failover: a failover without the replay loses every "
            "event from the outage window, and replaying from the "
            "start double-processes orders.",
            "Verify a test event publishes and is consumed in "
            "every region before declaring the incident mitigated; "
            "the eu-west consumers lag longest and take longest "
            "to catch up, and a region still not consuming keeps "
            "its orders stuck.",
        ),
        impact_stages=(
            "Events stalling: producers buffering and retrying, "
            "order events not reaching fulfilment or email",
            "Consumers lagging: consumer lag climbing across "
            "topics, downstream services working from stale state",
            "Orders stuck: placed orders invisible to fulfilment, "
            "inventory and shipping",
        ),
    ),
    "kubernetes-control-plane-outage": Scenario(
        name="kubernetes-control-plane-outage",
        service="kubernetes-control-plane",
        title="Kubernetes control plane outage blocks deploys and scaling",
        severity="critical",
        description=(
            "The Kubernetes control plane goes down: a bad "
            "control-plane upgrade and a disk fault on two etcd "
            "members take the API servers offline, so kubectl "
            "commands fail, rollouts stick and no new pods can be "
            "scheduled — deploys and scaling are blocked, while "
            "running workloads keep serving until they need a "
            "restart or a new replica, which is what makes the "
            "incident sneaky: the platform looks healthy while "
            "the fleet quietly loses the ability to change. There "
            "is no clean alert — the kubelets keep the running "
            "pods alive and their health checks pass, so the team "
            "only finds out from a climb in failed kubectl "
            "commands and stuck rollouts, and then has to fail "
            "over to the standby control plane and restore etcd "
            "from snapshot, because a failover without the "
            "restore loses every deployment, service and config "
            "the cluster held since the last snapshot. The "
            "primary acks in 3m, on time against the standard "
            "policy's 5m window, then fails over to the standby "
            "control plane while the impact grows from deploys "
            "blocked to scaling frozen to cluster state at risk. "
            "The fix is only real once a test deploy rolls out "
            "and scales in every region: the check takes 3m in "
            "us-east, 6m in us-west and 10m in eu-west, where the "
            "standby control plane is coldest and the etcd "
            "snapshot takes longest to restore."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=38,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test deploy is rolled out and scaled region by region
        # at the price each region's standby control plane
        # charges — 3m in us-east, 6m in us-west and 10m in
        # eu-west, where the standby is coldest and the etcd
        # snapshot takes longest to restore. The total is 19m,
        # 10m more than the 3m default, so the verified run
        # scores 78/100 where the default-cost run scored 83.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 10,
        },
        hints=(
            "Fail over to the standby control plane first: "
            "deploys and scaling recover while the primary "
            "control plane is repaired.",
            "Restore etcd from snapshot after the failover: a "
            "failover without the restore loses every deployment, "
            "service and config the cluster held since the last "
            "snapshot, and a stale snapshot rolls the cluster "
            "back further than the outage.",
            "Verify a test deploy rolls out and scales in every "
            "region before declaring the incident mitigated; the "
            "eu-west standby is coldest and takes longest to "
            "restore, and a region still unable to schedule "
            "keeps its workloads frozen.",
        ),
        impact_stages=(
            "Deploys blocked: kubectl commands failing, rollouts "
            "stuck, new pods unschedulable",
            "Scaling frozen: autoscalers unable to act, traffic "
            "growth with nowhere to go, nodes unable to be "
            "replaced",
            "Cluster state at risk: etcd quorum lost, deployments "
            "and services exist only in the snapshot",
        ),
    ),
    "load-balancer-ingress-outage": Scenario(
        name="load-balancer-ingress-outage",
        service="edge-ingress",
        title="Load balancer / ingress outage drops external traffic",
        severity="critical",
        description=(
            "A bad ingress config deploy pushes a routing rule that "
            "sends all external traffic to a decommissioned backend "
            "pool: the load balancer still answers, but every "
            "request 502s or times out at the edge, while the "
            "services behind it stay healthy — internal health "
            "checks pass and the dashboards stay green, which is "
            "what makes the incident sneaky: the platform looks "
            "fine while no customer can reach it. There is no "
            "clean alert — the load balancer's health check probes "
            "the control plane, which still answers, so the team "
            "only finds out from a climb in 5xx errors at the edge "
            "and customer reports that the site will not load, and "
            "then has to fail over to the standby ingress and roll "
            "the bad config back, because a failover without the "
            "rollback leaves the standby serving the same bad "
            "routing rule. The primary acks in 3m, on time against "
            "the standard policy's 5m window, then fails over to "
            "the standby ingress while the impact grows from "
            "external traffic erroring to checkout unreachable to "
            "the site fully down. The fix is only real once a "
            "staged test request through the load balancer succeeds "
            "in every region: the check takes 3m in us-east, where "
            "the standby ingress is already warm, 7m in us-west, "
            "where the new config has to propagate across the load "
            "balancer control plane, and 11m in eu-west, where the "
            "standby has to drain the bad config from its cache "
            "and re-register its backends."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=34,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # staged test request through the load balancer succeeds
        # region by region at the price each region's standby
        # ingress charges — 3m in us-east, 7m in us-west and 11m
        # in eu-west, where the standby has to drain the bad
        # config from its cache and re-register its backends.
        # The total is 21m, 12m more than the 3m default, so the
        # verified run scores 79/100 where the default-cost run
        # scored 85.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "Check the ingress config deploy first: 5xx errors at "
            "the edge with healthy services behind it is the load "
            "balancer's routing, not the services — compare the "
            "edge 5xx rate with the internal success rate before "
            "digging into any one service.",
            "Fail over to the standby ingress before rolling the "
            "config back: traffic recovers while the bad config "
            "is unwound, and roll the config back too — a failover "
            "without the rollback leaves the standby serving the "
            "same bad routing rule.",
            "Verify a staged test request through the load balancer "
            "succeeds in every region before declaring the incident "
            "mitigated; the eu-west standby drains the bad config "
            "from its cache slowest, and a region still serving "
            "502s keeps its customers locked out.",
        ),
        impact_stages=(
            "External traffic erroring: 5xx errors at the edge, "
            "customers seeing errors while the services behind the "
            "load balancer stay healthy",
            "Checkout unreachable: external requests timing out, "
            "orders failing at the edge",
            "Site fully down: no external traffic reaching any "
            "service, customers cannot load the site",
        ),
    ),
    "cicd-pipeline-outage": Scenario(
        name="cicd-pipeline-outage",
        service="ci-cd-pipeline",
        title="CI/CD pipeline outage blocks builds and deploys",
        severity="critical",
        description=(
            "A bad runner-fleet upgrade takes the CI/CD runners "
            "offline and corrupts the job queue's scheduler state: "
            "builds queue and never start, deploys block at the "
            "pipeline step, and rollbacks are unavailable because "
            "the rollback path runs through the same pipeline, "
            "while the services already running stay healthy — "
            "production looks fine while the team quietly loses "
            "the ability to ship anything, which is what makes "
            "the incident sneaky. There is no clean alert — the "
            "pipeline dashboard shows jobs queued, not failed, so "
            "the team only finds out from a climb in queued builds "
            "and engineers reporting that deploys are stuck, and "
            "then has to fail over to the standby runner fleet "
            "and drain the queued jobs through it, because a "
            "failover without the drain leaves every queued build "
            "and deploy stranded, and the manual deploy path is "
            "the only way to ship a hotfix while the queue drains. "
            "The primary acks in 3m, on time against the standard "
            "policy's 5m window, then fails over to the standby "
            "runners while the impact grows from builds queueing "
            "to deploys blocked to delivery fully stalled. The fix "
            "is only real once a test pipeline runs green in every "
            "region: the check takes 4m in us-east, where the "
            "standby fleet is already warm, 6m in us-west, where "
            "the new runners have to register before they can take "
            "jobs, and 10m in eu-west, where the standby fleet has "
            "to rebuild its image cache before a build can run."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=36,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test pipeline runs green region by region at the price
        # each region's standby runner fleet charges — 4m in
        # us-east, 6m in us-west and 10m in eu-west, where the
        # standby fleet has to rebuild its image cache before a
        # build can run. The total is 20m, 11m more than the 3m
        # default, so the verified run scores 78/100 where the
        # default-cost run scored 84.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 6, "eu-west": 10,
        },
        hints=(
            "Check the runner fleet first: builds queueing with no "
            "failures is the pipeline, not the code — compare the "
            "queued-build count with the runner heartbeat before "
            "digging into any one repo's failing tests.",
            "Fail over to the standby runner fleet before draining "
            "the queue: jobs start moving while the bad scheduler "
            "state is unwound, and drain the queue too — a failover "
            "without the drain leaves every queued build and "
            "deploy stranded.",
            "Verify a test pipeline runs green in every region "
            "before declaring the incident mitigated; the eu-west "
            "standby fleet rebuilds its image cache slowest, and "
            "a region still queueing builds keeps its deploys "
            "blocked.",
        ),
        impact_stages=(
            "Builds queueing: jobs piling up in the queue, no "
            "builds starting, engineers waiting on CI",
            "Deploys blocked: no release can ship, rollbacks "
            "unavailable, hotfixes stuck in the queue",
            "Delivery fully stalled: the pipeline cannot run "
            "anything, the team cannot ship or roll back",
        ),
    ),
    "observability-outage": Scenario(
        name="observability-outage",
        service="telemetry-pipeline",
        title="Metrics and logs pipeline down, on-call flying blind",
        severity="critical",
        description=(
            "The metrics, logs and traces pipeline is down: a bad "
            "deploy to the ingestion collectors corrupts the "
            "queue's routing state, so telemetry stops flowing — "
            "dashboards go blank, alerts stop firing, and the team "
            "is flying blind, because the alerting that would have "
            "paged them rides the same pipeline that just died. "
            "There is no clean alert — nothing fires at all — so "
            "the team only finds out from a customer reporting "
            "that the status page is stale and an engineer "
            "noticing the dashboards are empty, and then has to "
            "fail over ingestion to the standby pipeline and "
            "replay the buffered telemetry, because a failover "
            "without the replay loses every metric and log from "
            "the outage window and leaves gaps that make the "
            "incident unreconstructable. The primary's page never "
            "arrives — the alerting rides the dead pipeline — so "
            "the chain moves on after the timeout; the secondary "
            "notices the blank dashboards and acks 1m late "
            "against the standard policy's 5m window, then fails "
            "over ingestion while the impact grows from dashboards "
            "going blank to alerts going silent to the team flying "
            "blind. The fix is only real once a test metric "
            "actually lands in every region: the standby "
            "pipeline's regional ingestion clears the backlog at "
            "different speeds, so the check takes 3m in us-east, "
            "6m in us-west and 10m in eu-west, where the standby "
            "ingesters have to drain the deepest backlog before a "
            "fresh metric is accepted."
        ),
        ack_delay_min=(None, 6),
        mitigate_delay_min=35,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test metric lands region by region at the price each
        # region's standby ingestion charges — 3m in us-east,
        # 6m in us-west and 10m in eu-west, where the standby
        # ingesters have to drain the deepest backlog before a
        # fresh metric is accepted. The total is 19m, 10m more
        # than the 3m default, so the verified run scores 43/100
        # where the default-cost run scored 47.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 10,
        },
        hints=(
            "Check the ingestion pipeline before the dashboards: "
            "blank dashboards with no alerts is the telemetry "
            "pipeline, not the services — compare the ingestion "
            "queue depth with the alert history before digging "
            "into any one service.",
            "Fail over ingestion to the standby pipeline before "
            "replaying the backlog: telemetry flows again while "
            "the bad routing state is unwound, and replay the "
            "buffered telemetry too — a failover without the "
            "replay loses every metric and log from the outage "
            "window.",
            "Verify a test metric actually lands in every region "
            "before declaring the incident mitigated; the eu-west "
            "standby ingesters drain the deepest backlog, and a "
            "region still dropping telemetry keeps its dashboards "
            "blank.",
        ),
        impact_stages=(
            "Dashboards going blank: metrics and logs stop flowing, "
            "graphs flatline",
            "Alerts going silent: the alerting rides the dead "
            "pipeline, nothing fires",
            "Team flying blind: no telemetry anywhere, the incident "
            "cannot be reconstructed",
        ),
    ),
    "backup-restore-failure": Scenario(
        name="backup-restore-failure",
        service="data-backups",
        title="Backups silently failed, restore from a stale snapshot",
        severity="critical",
        description=(
            "A bad deploy corrupts the orders database and the team "
            "goes to restore from backup — and discovers the nightly "
            "backup job has been silently failing for six days, so "
            "the last good backup is six days old. There is no clean "
            "alert, because the backup health check only probes the "
            "scheduler, which still answers, so nobody knew the "
            "backups had stopped until the restore console showed "
            "no recent snapshots. The team has to restore from the "
            "stale snapshot and replay six days of write-ahead log, "
            "because a restore from the snapshot alone loses six "
            "days of orders, and the orders that never reached the "
            "WAL archive cannot be replayed at all. The primary "
            "acks 1m late against the standard policy's 5m window — "
            "the page arrives while they are staring at a restore "
            "console showing no recent backups, deciding whether "
            "the console is lying — then starts the restore while "
            "the impact grows from backups failing silently to the "
            "restore coming from a stale snapshot to orders lost "
            "from the gap. The fix is only real once a restored "
            "order reads back in every region: the replica "
            "restores clear at different speeds, so the check takes "
            "4m in us-east, 7m in us-west and 10m in eu-west, where "
            "the replica restore lags the primary longest."
        ),
        ack_delay_min=(6,),
        mitigate_delay_min=40,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # restored order reads back region by region at the price
        # each region's replica restore charges — 4m in us-east,
        # 7m in us-west and 10m in eu-west, where the replica
        # restore lags the primary longest. The total is 21m, 12m
        # more than the 3m default, so the verified run scores
        # 58/100 where the default-cost run scored 63.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 10,
        },
        hints=(
            "Check the backup job's last success before trusting "
            "the restore console: a restore list with no recent "
            "backups is the backup job failing, not the console "
            "lying — confirm the last good snapshot and how old "
            "it is before deciding what to restore from.",
            "Restore from the last good snapshot and replay the "
            "write-ahead log: the snapshot alone loses six days of "
            "orders, and the replay is what brings the database "
            "back to the outage, not just to last week.",
            "Verify a restored order reads back in every region "
            "before declaring the incident mitigated; the eu-west "
            "replica restores slowest, and a region still serving "
            "stale data keeps its orders wrong.",
        ),
        impact_stages=(
            "Backups failing silently: the nightly backup job "
            "errors for six days and nothing alerts",
            "Restore from a stale snapshot: the last good backup "
            "is six days old",
            "Orders lost from the gap: writes that never reached "
            "the WAL archive cannot be replayed",
        ),
    ),
    "connection-pool-exhaustion": Scenario(
        name="connection-pool-exhaustion",
        service="checkout-db",
        title="Checkout database connection pool exhausted",
        severity="critical",
        description=(
            "A slow reporting query from a new dashboard holds "
            "checkout's database connections open, and the "
            "connection pool drains until new checkouts queue and "
            "time out. There is no clean alert, because the pool "
            "dashboard shows connections in use but not why they "
            "are held, so the team has to kill the long-running "
            "query, raise the pool limit and add a statement "
            "timeout, because raising the limit alone just lets "
            "the slow query hold more connections and the pool "
            "drains again. The primary acks in 4m against the "
            "standard policy's 5m window, then kills the query "
            "while the impact grows from checkouts timing out to "
            "the pool draining dry to queued checkouts failing. "
            "The fix is only real once a test checkout completes "
            "in every region: the pool recovers at different "
            "speeds, so the check takes 3m in us-east, 5m in "
            "us-west and 9m in eu-west, where the replica pool "
            "drains slowest."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test checkout completes region by region at the price
        # each region's pool recovery charges — 3m in us-east,
        # 5m in us-west and 9m in eu-west, where the replica
        # pool drains slowest. The total is 17m, 8m more than
        # the 3m default, so the verified run scores 82/100
        # where the default-cost run scored 86.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 9,
        },
        hints=(
            "Check what is holding the connections before "
            "raising the pool limit: a pool full of idle "
            "connections is a leak, but a pool full of one "
            "long-running query is a query to kill — confirm "
            "the slowest query and how long it has held its "
            "connection before deciding what to change.",
            "Kill the long-running query and add a statement "
            "timeout as well as raising the pool limit: the "
            "limit alone lets the slow query hold more "
            "connections, and the timeout is what stops the "
            "next slow query draining the pool again.",
            "Verify a test checkout completes in every region "
            "before declaring the incident mitigated; the "
            "eu-west replica pool drains slowest, and a region "
            "still timing out keeps its checkouts failing.",
        ),
        impact_stages=(
            "Checkouts timing out: the pool fills and new "
            "checkouts queue instead of completing",
            "Pool drained dry: no connection is free for a new "
            "checkout at all",
            "Queued checkouts failing: the queued checkouts "
            "time out and fail instead of completing",
        ),
    ),
    "memory-leak": Scenario(
        name="memory-leak",
        service="recommendations-api",
        title="Memory leak OOM-kills recommendations-api pods",
        severity="critical",
        description=(
            "A new recommendations deploy leaks memory on every "
            "request: an unbounded in-memory cache of user "
            "profiles never evicts, so pods climb toward their "
            "memory limit, get OOM-killed, restart, and climb "
            "again. There is no clean alert, because restarts "
            "look healthy at first — the pod comes back up — so "
            "the team has to roll the deploy back and cap the "
            "cache, because restarting the pods alone just lets "
            "the leak climb again and the OOM loop repeats. The "
            "primary acks in 3m against the standard policy's 5m "
            "window, then rolls the deploy back while the impact "
            "grows from recommendations timing out to OOM kills "
            "cascading to recommendations failing. The fix is "
            "only real once memory stays flat in every region: "
            "the watch takes 4m in us-east, 6m in us-west and "
            "10m in eu-west, where the largest fleet takes "
            "longest to settle."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # memory has to be watched staying flat region by region
        # at the price each region's fleet charges — 4m in
        # us-east, 6m in us-west and 10m in eu-west, where the
        # largest fleet takes longest to settle. The total is
        # 20m, 11m more than the 3m default, so the verified run
        # scores 84/100 where the default-cost run scored 89.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 6, "eu-west": 10,
        },
        hints=(
            "Check memory per pod before restarting anything: "
            "RSS climbing steadily between restarts is a leak, "
            "but a flat RSS with a sudden spike is a traffic "
            "surge — confirm the slope and which deploy started "
            "it before deciding what to change.",
            "Roll the deploy back and cap the cache as well as "
            "restarting the pods: a restart alone lets the leak "
            "climb again, and the cap is what stops the next "
            "deploy leaking the fleet dry.",
            "Watch memory stay flat in every region before "
            "declaring the incident mitigated; the eu-west "
            "fleet is largest and takes longest to settle, and "
            "a region still climbing keeps its pods OOM-killing.",
        ),
        impact_stages=(
            "Recommendations timing out: pods climb toward "
            "their memory limit and restart",
            "OOM kills cascading: pods restart faster than they "
            "can warm up",
            "Recommendations failing: requests fail while pods "
            "loop through restarts",
        ),
    ),
    "cold-cache-stampede": Scenario(
        name="cold-cache-stampede",
        service="catalog-api",
        title="Cold cache stampede saturates catalog-api origin",
        severity="critical",
        description=(
            "A cache fleet restart after a deploy leaves every "
            "cache node cold at once: every request misses and "
            "hits the origin database at the same time, so the "
            "thundering herd saturates the origin, requests "
            "time out before they can repopulate the cache, and "
            "the cache never warms while the origin stays "
            "saturated. There is no clean alert, because the "
            "hit-rate dip looks like a normal post-deploy dip "
            "at first, so the team has to shed load, enable "
            "request coalescing and warm the cache gradually, "
            "because restarting the cache again just recreates "
            "the cold fleet and the stampede repeats. The "
            "primary acks in 3m against the standard policy's 5m "
            "window, then sheds load while the impact grows "
            "from catalog requests timing out to the origin "
            "saturating to catalog failing. The fix is only "
            "real once the hit rate has recovered in every "
            "region: the warm-up takes 3m in us-east, 6m in "
            "us-west and 9m in eu-west, where the largest "
            "catalog takes longest to warm."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # the hit rate has to recover region by region at the
        # price each region's catalog charges — 3m in us-east,
        # 6m in us-west and 9m in eu-west, where the largest
        # catalog takes longest to warm. The total is 18m, 9m
        # more than the 3m default, so the verified run scores
        # 82/100 where the default-cost run scored 87.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Check the cache hit rate against origin load "
            "before restarting anything: a hit rate near zero "
            "with the origin saturated is a stampede, but a "
            "healthy hit rate with a slow origin is a database "
            "problem — confirm which side is drowning before "
            "deciding what to change.",
            "Shed load, enable request coalescing and warm the "
            "cache gradually: a restart alone recreates the "
            "cold fleet, and warming without coalescing just "
            "lets the herd hit the origin again before any "
            "entry is stored.",
            "Confirm the hit rate has recovered in every region "
            "before declaring the incident mitigated; the "
            "eu-west catalog is largest and takes longest to "
            "warm, and a region still cold keeps its origin "
            "saturated.",
        ),
        impact_stages=(
            "Catalog requests timing out: every cache miss "
            "hits the origin at the same time",
            "Origin saturating: requests time out before they "
            "can repopulate the cache",
            "Catalog failing: the origin stays saturated and "
            "the cache never warms",
        ),
    ),
    "runaway-autoscaler": Scenario(
        name="runaway-autoscaler",
        service="checkout-api",
        title="Runaway autoscaler scales the checkout fleet out of control",
        severity="critical",
        description=(
            "A bad deploy puts a hot loop in the checkout request "
            "path, so every pod burns CPU from the moment it "
            "starts — and the autoscaler scales on CPU, so each "
            "new replica spikes CPU and triggers more scaling: a "
            "feedback loop that grows the fleet from 12 pods to "
            "over 400, exhausts the nodes, leaves new pods "
            "pending with nowhere to land, and checkout requests "
            "time out while the cluster is full of replicas "
            "doing nothing useful. There is no clean alert, "
            "because the replica count climbing looks like the "
            "autoscaler doing its job against real demand, so "
            "the team has to freeze the autoscaler, pin the "
            "replica count and roll the hot-loop deploy back, "
            "because scaling the excess replicas down without "
            "suspending the autoscaler just lets it scale them "
            "straight back up. The primary acks in 3m against "
            "the standard policy's 5m window, then freezes the "
            "autoscaler while the impact grows from checkout "
            "slowing to the nodes saturating to checkout "
            "failing. The fix is only real once the replica "
            "count has stabilised in every region: the "
            "settling takes 4m in us-east, 7m in us-west and "
            "10m in eu-west, where the largest fleet takes "
            "longest to settle."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=28,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # the replica count has to stabilise region by region
        # at the price each region's fleet charges — 4m in
        # us-east, 7m in us-west and 10m in eu-west, where the
        # largest fleet takes longest to settle. The total is
        # 21m, 12m more than the 3m default, so the verified
        # run scores 82/100 where the default-cost run scored
        # 88.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 10,
        },
        hints=(
            "Check the replica count against CPU and traffic "
            "before trusting the scale-up: replicas climbing "
            "while per-pod CPU stays high and traffic is flat "
            "is a feedback loop, not demand — confirm whether "
            "traffic actually rose before letting it scale "
            "further.",
            "Freeze the autoscaler and pin the replica count "
            "first: scaling the excess replicas down without "
            "suspending it just lets it scale them straight "
            "back up, and rolling back while it is still "
            "scaling fights the loop instead of stopping it.",
            "Confirm the replica count has stabilised in every "
            "region before declaring the incident mitigated; "
            "the eu-west fleet is largest and takes longest to "
            "settle, and a region still scaling keeps its "
            "nodes saturated.",
        ),
        impact_stages=(
            "Checkout slowing: the autoscaler adds replicas "
            "faster than traffic grows",
            "Nodes saturating: the fleet outgrows the cluster "
            "and new pods sit pending",
            "Checkout failing: no node capacity is left and "
            "requests time out",
        ),
    ),
    "third-party-api-quota-outage": Scenario(
        name="third-party-api-quota-outage",
        service="checkout-tax",
        title="Third-party tax API quota exhausted",
        severity="critical",
        description=(
            "Every checkout prices tax through a third-party "
            "tax API, and the month's quota is gone: a bulk "
            "import job burned most of it overnight, and a "
            "retry loop in the new deploy spent the rest "
            "hammering the vendor on every failure, so every "
            "tax lookup now answers 429 and no order can "
            "complete. There is no clean alert, because the "
            "429s look like the vendor having a bad day at "
            "first, so the team has to fail over to the "
            "in-house fallback tax table and ask the vendor "
            "for an emergency quota increase, because waiting "
            "for the vendor to raise the quota leaves "
            "checkout down for the whole negotiation, and "
            "retrying the vendor just spends quota that is "
            "not there. The primary acks in 3m against the "
            "standard policy's 5m window, then fails over to "
            "the fallback table while the impact grows from "
            "checkout stalling to orders queueing to checkout "
            "failing. The fix is only real once a test order "
            "prices tax correctly in every region: the check "
            "takes 3m in us-east, 5m in us-west and 9m in "
            "eu-west, where the VAT rates come from the "
            "vendor's rate card and take longest to re-fetch."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a test order has to price tax correctly region by
        # region at the price each region's rate source
        # charges — 3m in us-east, 5m in us-west and 9m in
        # eu-west, where the VAT rates come from the vendor's
        # rate card and take longest to re-fetch. The total
        # is 17m, 8m more than the 3m default, so the verified
        # run scores 85/100 where the default-cost run scored
        # 89.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 9,
        },
        hints=(
            "Check the vendor's quota dashboard before "
            "blaming the network: a 429 on every tax lookup "
            "with a flat error rate is an exhausted quota, "
            "not a flaky connection — confirm how much of "
            "the month's allowance is left before debugging "
            "the client.",
            "Fail over to the in-house fallback tax table "
            "first: cached rates let checkout complete while "
            "the vendor quota is renegotiated, and waiting "
            "for the vendor to raise the quota leaves "
            "checkout down for the whole negotiation.",
            "Confirm a test order prices tax correctly in "
            "every region before declaring the incident "
            "mitigated; the eu-west VAT rates come from the "
            "vendor's rate card and take longest to "
            "re-fetch, and a region still 429ing keeps its "
            "checkouts failing.",
        ),
        impact_stages=(
            "Checkout stalling: tax lookups 429 and orders "
            "cannot complete",
            "Orders queueing: the checkout queue backs up "
            "while tax stays down",
            "Checkout failing: queued orders time out and "
            "customers abandon their carts",
        ),
    ),
    "session-store-outage": Scenario(
        name="session-store-outage",
        service="auth-sessions",
        title="Session store down, all users logged out",
        severity="critical",
        description=(
            "The shared session store backing every login loses "
            "its primary node, and the replica that takes over "
            "is hours behind on replication, so every session "
            "created since the lag point is gone: all users are "
            "logged out at once, and the stampede of everyone "
            "re-logging in hammers the recovering store and "
            "keeps logins failing. There is no clean alert, "
            "because the store's health check only probes the "
            "replica, which still answers, so the team has to "
            "fail over to the replica, shed the login storm "
            "with a queue and force a clean re-login, because "
            "failing over without shedding the stampede just "
            "lets the login flood knock the store down again "
            "and waiting for the sessions to come back leaves "
            "every user locked out — the sessions are gone, "
            "not delayed. The primary acks in 4m against the "
            "standard policy's 5m window, then fails over "
            "while the impact grows from logins failing to "
            "users locked out to sessions expiring. The fix "
            "is only real once a test login succeeds and the "
            "session survives a refresh in every region: the "
            "check takes 3m in us-east, 4m in us-west and 8m "
            "in eu-west, where sessions must re-validate "
            "against the EU directory and take longest to "
            "confirm."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a test login has to succeed and the session has to
        # survive a refresh region by region at the price each
        # region's directory charges — 3m in us-east, 4m in
        # us-west and 8m in eu-west, where sessions must
        # re-validate against the EU directory and take longest
        # to confirm. The total is 15m, 6m more than the 3m
        # default, so the verified run scores 86/100 where the
        # default-cost run scored 89.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 4, "eu-west": 8,
        },
        hints=(
            "Check the session store's replication lag before "
            "blaming the login service: a replica hours behind "
            "means the sessions are gone, not delayed — confirm "
            "how far behind it is before debugging the client.",
            "Fail over to the replica and shed the login storm "
            "first: a queue in front of login lets the store "
            "recover while users re-log in gradually, and "
            "failing over without shedding the stampede just "
            "knocks the store down again.",
            "Confirm a test login succeeds and the session "
            "survives a refresh in every region before "
            "declaring the incident mitigated; the eu-west "
            "sessions must re-validate against the EU "
            "directory and take longest to confirm, and a "
            "region still failing logins keeps its users "
            "locked out.",
        ),
        impact_stages=(
            "Logins failing: the session store answers errors "
            "and nobody can sign in",
            "Users locked out: every active session is gone and "
            "the login queue backs up",
            "Sessions expiring: forced re-logins time out and "
            "users give up and leave",
        ),
    ),
    "rate-limiter-misfire": Scenario(
        name="rate-limiter-misfire",
        service="checkout-gateway",
        title="Rate limiter throttles all checkout traffic",
        severity="critical",
        description=(
            "A config change to the API gateway's rate limiter "
            "drops the global checkout limit from 1000 requests "
            "a minute per client to 10, so every checkout "
            "request past the tenth answers 429 and no order "
            "can complete. There is no clean alert, because the "
            "429s look like clients retrying too hard at first, "
            "so the team has to raise the limit back and drain "
            "the queue of throttled requests, because raising "
            "the limit without draining the backlog just lets "
            "the queued retries re-trigger the limiter and "
            "waiting for the limit to refill leaves checkout "
            "throttled — the bucket refills far slower than the "
            "backlog drains. The primary acks in 3m against the "
            "standard policy's 5m window, then raises the limit "
            "while the impact grows from checkout throttling to "
            "orders queueing to checkout failing. The fix is "
            "only real once a test checkout clears in every "
            "region: the check takes 3m in us-east, 5m in "
            "us-west and 8m in eu-west, where the limiter's "
            "distributed counters take longest to converge."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=22,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a test checkout has to clear region by region at the
        # price each region's limiter charges — 3m in us-east,
        # 5m in us-west and 8m in eu-west, where the limiter's
        # distributed counters take longest to converge. The
        # total is 16m, 7m more than the 3m default, so the
        # verified run scores 87/100 where the default-cost
        # run scored 91.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 5, "eu-west": 8,
        },
        hints=(
            "Check the gateway's rate-limit counters before "
            "blaming the clients: a limit dropped from 1000 to "
            "10 requests a minute means the 429s are the "
            "limiter, not abusive traffic — confirm the "
            "effective limit before tuning the clients.",
            "Raise the limit back and drain the throttled queue "
            "first: the queued retries re-trigger the limiter "
            "if the backlog is left standing, and raising the "
            "limit without draining it just lets the flood hit "
            "the new limit again.",
            "Confirm a test checkout clears in every region "
            "before declaring the incident mitigated; the "
            "eu-west limiter counters take longest to converge "
            "and a region still answering 429 keeps its orders "
            "throttled.",
        ),
        impact_stages=(
            "Checkout throttled: requests past the limit answer "
            "429 and orders stall",
            "Orders queueing: throttled checkouts pile up and "
            "retries re-trigger the limiter",
            "Checkout failing: the backlog drains the bucket "
            "faster than it refills and orders give up",
        ),
    ),
    "cloud-region-outage": Scenario(
        name="cloud-region-outage",
        service="checkout-platform",
        title="Cloud region goes dark",
        severity="critical",
        description=(
            "The cloud provider's us-east region goes dark: a "
            "power and control-plane event takes every service "
            "hosted there down at once — the checkout API, the "
            "orders database primary and the queue — so traffic "
            "in that region has nowhere to go and orders stop. "
            "There is no clean alert, because the paging path "
            "rides the same region that just died, so the "
            "primary's page never arrives and the chain moves on "
            "after the timeout; the secondary has to fail traffic "
            "over to the surviving region, promote the standby "
            "database and re-point DNS, because a failover that "
            "still points at a database that is not taking writes "
            "leaves checkout reading stale data and waiting for "
            "the region to come back leaves checkout down for "
            "the whole provider outage. The fix is only real once "
            "a test checkout completes through the failover in "
            "every surviving region: the check takes 4m in "
            "us-west, 7m in eu-west and 10m in ap-southeast, "
            "where the standby database takes longest to catch "
            "up on replication before it can take a write."
        ),
        ack_delay_min=(None, 4),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-west", "eu-west", "ap-southeast"),
        # Verifying the fix is not the same price everywhere:
        # a test checkout has to complete through the failover
        # region by region at the price each surviving region
        # charges — 4m in us-west, 7m in eu-west and 10m in
        # ap-southeast, where the standby database takes longest
        # to catch up on replication before it can take a write.
        # The total is 21m, 12m more than the 3m default, so the
        # verified run scores 59/100 where the default-cost
        # run scored 65.
        verify_delay_min_by_region={
            "us-west": 4, "eu-west": 7, "ap-southeast": 10,
        },
        hints=(
            "Check the provider's status page before blaming "
            "your own deploy: a whole region going dark at once "
            "means the cloud, not your code — confirm the region "
            "is down before rolling anything back.",
            "Fail traffic over and promote the standby database "
            "together: a failover that still points at a "
            "database that is not taking writes leaves checkout "
            "reading stale data, and promoting the standby "
            "without moving traffic leaves the writes with "
            "nowhere to go.",
            "Confirm a test checkout completes through the "
            "failover in every surviving region before declaring "
            "the incident mitigated; the ap-southeast standby "
            "takes longest to catch up on replication and a "
            "region still failing keeps its orders down.",
        ),
        impact_stages=(
            "Checkout down in us-east: traffic in the region "
            "answers 5xx and orders stop",
            "Failover queueing: orders pile up while traffic is "
            "re-routed to the surviving region",
            "Checkout failing everywhere: the surviving region "
            "saturates under the redirected load and orders "
            "give up",
        ),
    ),
    "billing-cron-silent-failure": Scenario(
        name="billing-cron-silent-failure",
        service="billing-platform",
        title="Nightly billing cron issues zero invoices",
        severity="high",
        description=(
            "The nightly billing cron runs, exits 0, and issues "
            "zero invoices: a config change pointed it at a read "
            "replica that holds no due invoices, so the run finds "
            "nothing to bill and reports success. There is no "
            "clean alert, because the scheduler only checks the "
            "exit code and a job that exits 0 looks healthy, so "
            "nobody knows billing stopped until finance notices "
            "no invoices went out the next morning; the team has "
            "to re-point the cron at the primary billing database "
            "and re-run it for the missed window, because "
            "re-running it against the replica just issues zero "
            "invoices again and waiting for the next night's run "
            "leaves a day of subscriptions uncharged. The fix is "
            "only real once an invoice is confirmed issued in "
            "every region: the check takes 3m in us-east, 6m in "
            "us-west and 9m in eu-west, where the ledger takes "
            "longest to reconcile before it confirms a charge."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=10,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: an
        # invoice has to be confirmed issued region by region at
        # the price each region's ledger charges — 3m in us-east,
        # 6m in us-west and 9m in eu-west, where the ledger takes
        # longest to reconcile before it confirms a charge. The
        # total is 18m, 9m more than the 3m default, so the
        # verified run scores 85/100 where the default-cost
        # run scored 89.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 9,
        },
        hints=(
            "Check the cron's output, not its exit code: a job "
            "that exits 0 with zero invoices issued is the "
            "silent failure — look at what it produced, not "
            "whether it ran.",
            "Re-point the cron at the primary billing database: "
            "the read replica it was pointed at holds no due "
            "invoices, so the run finds nothing to bill.",
            "Re-run the billing job for the missed window and "
            "confirm an invoice is issued in every region "
            "before declaring the incident mitigated; the "
            "eu-west ledger takes longest to reconcile.",
        ),
        impact_stages=(
            "Invoices missing: the nightly billing run issued "
            "zero invoices and no charges went out",
            "Charges queueing: a day of subscriptions sits "
            "uncharged while finance chases the missing "
            "invoices",
            "Billing stalled: the next cycle starts with a day "
            "of uncharged subscriptions and customers disputing "
            "the gap",
        ),
    ),
    "etl-schema-drift-silent-drop": Scenario(
        name="etl-schema-drift-silent-drop",
        service="data-platform",
        title="ETL silently drops events after a source schema change",
        severity="high",
        description=(
            "A source service renames a field — ``user_id`` becomes "
            "``account_id`` — and the nightly ETL job's transform "
            "keeps its strict schema filter, so every event "
            "carrying the renamed field fails the filter and is "
            "dropped: the warehouse stops receiving new rows for "
            "that stream while the job itself stays green, exits 0 "
            "and reports success, because its rows-processed "
            "metric only counts rows that passed the filter. "
            "There is no clean alert, because the job's health "
            "check watches the exit code and the row counts it "
            "does report, so nobody knows the stream went stale "
            "until the morning dashboards show yesterday's "
            "numbers; the team has to relax the filter to accept "
            "the renamed field and backfill the dropped window, "
            "because re-running the job against the same filter "
            "just drops the same events again and waiting for the "
            "next night's run leaves another day of events "
            "missing from the warehouse. The fix is only real "
            "once a fresh row is confirmed landed in every "
            "region: the check takes 5m in us-east, 8m in "
            "us-west and 11m in eu-west, where the warehouse "
            "replica takes longest to refresh before a row count "
            "confirms the landing."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # fresh row has to be confirmed landed region by region
        # at the price each region's warehouse charges — 5m in
        # us-east, 8m in us-west and 11m in eu-west, where the
        # warehouse replica takes longest to refresh before a
        # row count confirms the landing. The total is 24m, 15m
        # more than the 3m default, so the verified run scores
        # 79/100 where the default-cost run scored 86.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 11,
        },
        hints=(
            "Check the row counts, not the exit code: a job that "
            "exits 0 while its destination stops growing is the "
            "silent failure — compare what landed against what "
            "the source produced.",
            "Look at what the transform's schema filter rejects: "
            "the source renamed a field, so every event carrying "
            "the new name fails the strict filter and is dropped.",
            "Relax the filter to accept the renamed field, then "
            "backfill the dropped window and confirm a fresh row "
            "has landed in every region before declaring the "
            "incident mitigated; the eu-west warehouse replica "
            "takes longest to refresh.",
        ),
        impact_stages=(
            "Events dropping: the ETL job's filter rejects every "
            "event carrying the renamed field and the warehouse "
            "stops receiving new rows",
            "Dashboards stale: the morning reports still show "
            "yesterday's numbers while the source keeps "
            "producing events that never land",
            "Warehouse diverging: downstream teams act on stale "
            "data and the dropped window grows past a full day "
            "of events",
        ),
    ),
    "etl-replay-double-count": Scenario(
        name="etl-replay-double-count",
        service="data-platform",
        title="ETL replays a day of events and double-counts revenue",
        severity="high",
        description=(
            "A broker rebalance resets the warehouse load job's "
            "consumer-group offset twelve hours back, so the job "
            "replays a day of order events it already loaded — "
            "and the load has no dedup key, so every replayed "
            "event lands a second time and order counts and "
            "revenue double while the job itself stays green, "
            "exits 0 and reports success, because its "
            "rows-loaded metric counts every row it wrote, "
            "duplicates included. There is no clean alert, "
            "because the job's health check watches the exit "
            "code and the row counts it does report, so nobody "
            "knows the warehouse doubled until finance notices "
            "revenue doubled overnight; the team has to stop the "
            "load, delete the duplicated rows and re-run from "
            "the correct offset with dedup on the event id, "
            "because re-running the job from the reset offset "
            "just replays the same events again and waiting for "
            "the next night's run leaves a day of doubled "
            "revenue in every report. The fix is only real once "
            "a reconciliation query shows exactly-once counts "
            "in every region: the check takes 4m in us-east, 7m "
            "in us-west and 10m in eu-west, where the warehouse "
            "replica takes longest to refresh before a row count "
            "confirms the dedup."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=35,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # reconciliation query has to show exactly-once counts
        # region by region at the price each region's warehouse
        # charges — 4m in us-east, 7m in us-west and 10m in
        # eu-west, where the warehouse replica takes longest to
        # refresh before a row count confirms the dedup. The
        # total is 21m, 12m more than the 3m default, so the
        # verified run scores 78/100 where the default-cost
        # run scored 84.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 10,
        },
        hints=(
            "Check the row counts against the source, not the "
            "exit code: a job that exits 0 while the warehouse "
            "grows twice as fast as the source produced is the "
            "silent failure — compare what landed against what "
            "the source sent.",
            "Look at the consumer offset, not the load: a "
            "rebalance reset the consumer group to an old "
            "offset, so twelve hours of already-loaded events "
            "replayed into a job with no dedup key.",
            "Stop the load, delete the duplicated rows and "
            "re-run from the correct offset with dedup on the "
            "event id, then confirm a reconciliation query "
            "shows exactly-once counts in every region before "
            "declaring the incident mitigated; the eu-west "
            "warehouse replica takes longest to refresh.",
        ),
        impact_stages=(
            "Events double-counted: the replayed events land a "
            "second time and order counts start doubling in the "
            "warehouse",
            "Revenue doubled: finance sees a day of revenue "
            "counted twice while the dashboards report inflated "
            "numbers",
            "Reports unreliable: downstream teams act on doubled "
            "figures and every report from the window has to be "
            "restated",
        ),
    ),
    "etl-watermark-stuck-late-drop": Scenario(
        name="etl-watermark-stuck-late-drop",
        service="data-platform",
        title="Streaming ETL watermark freezes and late events are dropped",
        severity="high",
        description=(
            "A source partition stalls and the streaming ETL "
            "job's event-time watermark stops advancing, so "
            "every event arriving after the frozen watermark is "
            "treated as too late and silently dropped: the "
            "warehouse stops receiving new rows for that stream "
            "while the job itself stays green, exits 0 and "
            "reports success, because its rows-processed metric "
            "only counts rows it accepted, not the ones it "
            "discarded as late. There is no clean alert, because "
            "the job's health check watches the exit code and "
            "the row counts it does report, so nobody knows the "
            "stream went stale until the morning dashboards show "
            "yesterday's numbers; the team has to unstick the "
            "stalled partition, reset the watermark and backfill "
            "the dropped window, because re-running the job "
            "against the same frozen watermark just drops the "
            "same events again and waiting for the next window "
            "leaves another day of events missing from the "
            "warehouse. The fix is only real once a fresh row is "
            "confirmed landed in every region: the check takes "
            "6m in us-east, 9m in us-west and 12m in eu-west, "
            "where the warehouse replica takes longest to "
            "refresh before a row count confirms the landing."
        ),
        ack_delay_min=(5,),
        mitigate_delay_min=25,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # fresh row has to be confirmed landed region by region
        # at the price each region's warehouse charges — 6m in
        # us-east, 9m in us-west and 12m in eu-west, where the
        # warehouse replica takes longest to refresh before a
        # row count confirms the landing. The total is 27m, 18m
        # more than the 3m default, so the verified run scores
        # 79/100 where the default-cost run scored 88.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 9, "eu-west": 12,
        },
        hints=(
            "Check the row counts, not the exit code: a job that "
            "exits 0 while its destination stops growing is the "
            "silent failure — compare what landed against what "
            "the source produced.",
            "Look at the watermark, not the load: a stalled "
            "source partition froze the event-time watermark, so "
            "every event after it is treated as too late and "
            "dropped.",
            "Unstick the stalled partition, reset the watermark "
            "and backfill the dropped window, then confirm a "
            "fresh row has landed in every region before "
            "declaring the incident mitigated; the eu-west "
            "warehouse replica takes longest to refresh.",
        ),
        impact_stages=(
            "Events dropped as late: the frozen watermark "
            "discards every event arriving after it and the "
            "warehouse stops receiving new rows",
            "Dashboards stale: the morning reports still show "
            "yesterday's numbers while the source keeps "
            "producing events that never land",
            "Warehouse diverging: downstream teams act on stale "
            "data and the dropped window grows past a full day "
            "of events",
        ),
    ),
    "object-storage-lifecycle-purge": Scenario(
        name="object-storage-lifecycle-purge",
        service="object-storage",
        title="Lifecycle rule deletes live production objects",
        severity="high",
        description=(
            "A lifecycle rule meant to expire 90-day-old "
            "staging objects gets its prefix edited from "
            "staging/tmp/ to prod/ during a cleanup ticket, so "
            "the bucket's lifecycle engine starts deleting live "
            "production objects — user uploads, signed report "
            "PDFs and invoice attachments — on its nightly "
            "sweep: the deletes are legitimate API calls, so "
            "nothing errors and the storage API keeps answering "
            "200, and the app only notices when downloads start "
            "returning 404 for files that existed yesterday, "
            "because the health check probes the gateway, which "
            "is fine, and the object count it reports only "
            "counts what is left, not what was deleted. There "
            "is no clean alert, because the delete rate looks "
            "like a normal retention sweep at first, so nobody "
            "knows live data is being purged until support "
            "tickets pile up for missing files; the team has to "
            "disable the lifecycle rule, restore the deleted "
            "versions from bucket versioning and re-verify the "
            "objects exist, because re-enabling the rule with "
            "the same prefix just deletes the restored objects "
            "again and waiting for the next nightly sweep leaves "
            "another day of live data gone. The fix is only "
            "real once a restored object is confirmed "
            "downloadable in every region: the check takes 5m "
            "in us-east, 9m in us-west and 13m in eu-west, "
            "where the versioned restore queue is longest "
            "before a HEAD request confirms the object is back."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=35,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # restored object has to be confirmed downloadable
        # region by region at the price each region's restore
        # queue charges — 5m in us-east, 9m in us-west and 13m
        # in eu-west, where the versioned restore queue is
        # longest before a HEAD request confirms the object is
        # back. The total is 27m, 18m more than the 3m default,
        # so the verified run scores 75/100 where the
        # default-cost run scored 84.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "Check what was deleted, not whether the gateway is "
            "up: a storage API answering 200 while downloads "
            "404 is the silent failure — compare the object "
            "listing against yesterday's inventory.",
            "Look at the lifecycle rule, not the app: a prefix "
            "edit turned a staging retention sweep into a purge "
            "of live production objects.",
            "Disable the lifecycle rule, restore the deleted "
            "versions from bucket versioning and re-verify a "
            "restored object downloads in every region before "
            "declaring the incident mitigated; the eu-west "
            "restore queue is longest.",
        ),
        impact_stages=(
            "Live objects deleted: the lifecycle sweep deletes "
            "production uploads and attachments and downloads "
            "start returning 404",
            "Files missing: support tickets pile up for files "
            "that existed yesterday while the delete rate looks "
            "like normal retention",
            "Data loss spreading: every nightly sweep deletes "
            "another day of live objects and the restores lag "
            "behind the purge",
        ),
    ),
    "bgp-route-leak": Scenario(
        name="bgp-route-leak",
        service="edge-routing",
        title="Bad BGP announcement pulls checkout traffic away",
        severity="critical",
        description=(
            "A peering change announces a more-specific prefix "
            "for the checkout prefix from a small point of "
            "presence that has no checkout capacity, so internet "
            "traffic for checkout is pulled toward that PoP and "
            "dropped: checkouts fail for customers while the "
            "checkout service itself is healthy, because the "
            "health check probes from inside the datacenter and "
            "never traverses the public internet, and the "
            "dashboards it reports only count what reaches the "
            "service, not the traffic that never arrives. There "
            "is no clean alert, because the failed checkouts "
            "look like a payment-provider problem at first, so "
            "nobody knows the route is wrong until customer "
            "reports pile up and a traceroute from outside the "
            "network shows the traffic landing in the wrong "
            "region; the team has to withdraw the bad "
            "announcement, re-announce the correct prefix and "
            "wait for the withdrawal to propagate, because "
            "re-announcing without withdrawing leaves both "
            "prefixes live and the more-specific one keeps "
            "winning, and waiting for the next peering session "
            "leaves another hour of checkout traffic dropped. "
            "The fix is only real once traffic is confirmed "
            "landing on the right PoP in every region: the check "
            "takes 4m in us-east, 7m in us-west and 11m in "
            "eu-west, where the withdrawn prefix takes longest "
            "to age out of the transit providers before a probe "
            "confirms the route is back."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=40,
        resolve_delay_min=20,
        slo_percent=99.95,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # probe has to confirm traffic lands on the right PoP
        # region by region at the price each region's BGP
        # propagation charges — 4m in us-east, 7m in us-west
        # and 11m in eu-west, where the withdrawn prefix takes
        # longest to age out of the transit providers before a
        # probe confirms the route is back. The total is 22m,
        # 13m more than the 3m default, so the verified run
        # scores 75/100 where the default-cost run scored 82.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "Check where the traffic goes, not whether checkout "
            "is up: a healthy service with failing checkouts is "
            "a routing problem — traceroute from outside the "
            "network and compare it against the expected PoP.",
            "Look at the BGP announcements, not the app: a "
            "more-specific prefix from a small PoP pulls "
            "checkout traffic to a region with no capacity.",
            "Withdraw the bad announcement, re-announce the "
            "correct prefix and re-verify a probe lands on the "
            "right PoP in every region before declaring the "
            "incident mitigated; the eu-west transit providers "
            "take longest to age the bad prefix out.",
        ),
        impact_stages=(
            "Checkouts failing: the bad prefix pulls checkout "
            "traffic to a PoP with no capacity and orders stop "
            "completing",
            "Traffic misrouted: customer reports pile up while "
            "the failed checkouts look like a payment problem",
            "Revenue draining: every minute of bad routing drops "
            "another minute of checkout traffic that never "
            "reaches the service",
        ),
    ),
    "replica-lag-stale-reads": Scenario(
        name="replica-lag-stale-reads",
        service="orders-db-replica",
        title="Read replica lag grows and serves stale order status",
        severity="high",
        description=(
            "A long-running analytics query blocks replication "
            "apply on the orders read replica, so the replica "
            "falls further and further behind the primary while "
            "still answering every read: customers who just "
            "paid see their order stuck on processing, support "
            "sees the payment but not the order, and the "
            "dashboards that read from the replica show "
            "yesterday's numbers. There is no clean alert, "
            "because the lag metric is a five-minute average "
            "and the replica still answers queries, so the lag "
            "looks like normal jitter until the support queue "
            "fills with customers saying they paid but their "
            "order never arrived; the team has to kill the "
            "blocking analytics query, let the replica catch "
            "up and temporarily route reads to the primary, "
            "because restarting the replica alone just replays "
            "the same blocking query and waiting for the next "
            "analytics window leaves another hour of stale "
            "reads. The fix is only real once a canary write "
            "on the primary is confirmed readable on the "
            "replica in every region: the check takes 5m in "
            "us-east, 8m in us-west and 12m in eu-west, where "
            "the replica takes longest to drain its apply "
            "queue before a read confirms the write is visible."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=35,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # canary write has to be confirmed readable on the
        # replica region by region at the price each region's
        # apply queue charges — 5m in us-east, 8m in us-west
        # and 12m in eu-west, where the replica takes longest
        # to drain its apply queue before a read confirms the
        # write is visible. The total is 25m, 16m more than
        # the 3m default, so the verified run scores 76/100
        # where the default-cost run scored 84.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "Check the data, not the database: a healthy "
            "replica that answers every query can still be "
            "hours behind — compare the newest order the "
            "replica returns against the primary.",
            "Look at replication apply, not the lag number: "
            "a long-running analytics query blocking the "
            "apply thread is what freezes the replica, and "
            "the averaged lag metric hides it.",
            "Kill the blocking query, let the replica catch "
            "up and route reads to the primary meanwhile, "
            "then re-verify a canary write is readable on "
            "the replica in every region before declaring "
            "the incident mitigated; the eu-west replica "
            "takes longest to drain its apply queue.",
        ),
        impact_stages=(
            "Orders look stuck: customers who just paid see "
            "their order stuck on processing while the "
            "replica keeps answering reads",
            "Support queue fills: tickets pile up for paid "
            "orders that never arrived while the lag looks "
            "like normal jitter",
            "Data diverging: the replica falls further behind "
            "the primary and every read shows an older "
            "picture of the business",
        ),
    ),
    "grpc-deadline-cascade": Scenario(
        name="grpc-deadline-cascade",
        service="checkout-grpc",
        title="gRPC deadline propagation starves checkout calls",
        severity="high",
        description=(
            "A new release makes the checkout gateway propagate "
            "the caller's remaining deadline to every downstream "
            "gRPC hop, so one slow inventory lookup eats the "
            "whole budget and every checkout call in the chain "
            "fails with DEADLINE_EXCEEDED while each service on "
            "its own looks healthy: checkouts time out for "
            "customers, the gateway retries the timed-out calls "
            "and the retries eat the remaining budget too, and "
            "the failures back up into the mobile app. There is "
            "no clean alert, because every service reports "
            "healthy latency on its own and the deadline errors "
            "look like an overloaded inventory service at first, "
            "so nobody knows the deadline is being spent before "
            "the call reaches the slow hop until a trace shows "
            "the budget gone on arrival; the team has to give "
            "each hop its own timeout budget, stop propagating "
            "the caller's deadline verbatim and shed the "
            "retries, because raising the deadline alone just "
            "moves the failure later and restarting the slow "
            "service alone leaves the next slow hop eating the "
            "budget. The fix is only real once a canary "
            "checkout completes inside its deadline in every "
            "region: the check takes 6m in us-east, 9m in "
            "us-west and 14m in eu-west, where the slowest "
            "downstream hop takes longest to re-tune before a "
            "probe confirms the call completes inside its "
            "deadline."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=30,
        resolve_delay_min=25,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # canary checkout has to complete inside its deadline
        # region by region at the price each region's slowest
        # hop charges — 6m in us-east, 9m in us-west and 14m
        # in eu-west, where the slowest downstream hop takes
        # longest to re-tune before a probe confirms the call
        # completes inside its deadline. The total is 29m, 20m
        # more than the 3m default, so the verified run scores
        # 77/100 where the default-cost run scored 87.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "Read the error, not the latency: DEADLINE_EXCEEDED "
            "on every hop means the deadline is being spent "
            "before the call reaches the slow service — trace "
            "one call and watch where its budget goes.",
            "Look at the deadline, not the service: the gateway "
            "propagates the caller's remaining deadline to every "
            "downstream hop, so one slow hop consumes the whole "
            "budget for the entire chain.",
            "Give each hop its own budget, stop propagating the "
            "caller's deadline verbatim and shed the retries, "
            "then re-verify a canary checkout completes inside "
            "its deadline in every region before declaring the "
            "incident mitigated; the eu-west hop takes longest "
            "to re-tune.",
        ),
        impact_stages=(
            "Checkouts timing out: every checkout call fails "
            "with DEADLINE_EXCEEDED while each service looks "
            "healthy on its own",
            "Retries amplifying: the gateway retries the "
            "timed-out calls and the retries eat the remaining "
            "deadline budget too",
            "Cascade spreading: the deadline failures back up "
            "into the mobile app and the queue of stuck "
            "checkouts grows",
        ),
    ),
    "dns-stale-record-migration": Scenario(
        name="dns-stale-record-migration",
        service="storefront-dns",
        title="Stale DNS record sends traffic to the decommissioned origin after migration",
        severity="high",
        description=(
            "A datacenter migration moves the storefront to a new "
            "origin and updates the DNS record — but the old record "
            "was published with a 24-hour TTL, so resolvers "
            "worldwide keep answering the old address and send "
            "shoppers to the decommissioned origin, which refuses "
            "the connection, while the new origin is healthy and "
            "DNS itself answers correctly: every lookup returns a "
            "valid record, just the stale one. There is no clean "
            "alert, because the DNS health check queries the "
            "authoritative server, which serves the new record, "
            "and the origin health check probes the new origin, "
            "which is up, so nobody knows a slice of customers "
            "cannot reach the site until support tickets pile up "
            "from shoppers who see the site as down and a lookup "
            "from a public resolver shows the old IP; the team has "
            "to re-announce the old IP from the new origin and get "
            "the big public resolvers to flush, because waiting "
            "out the 24-hour TTL leaves a day of shoppers hitting "
            "a dead origin and flushing caches alone only helps "
            "the resolvers that honour the request. The fix is "
            "only real once a lookup from a cold public resolver "
            "returns the new address in every region: the check "
            "takes 5m in us-east, 9m in us-west and 13m in "
            "eu-west, where the big ISP resolvers hold the old "
            "record longest before it expires."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=35,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # lookup from a cold public resolver has to return the
        # new address region by region at the price each
        # region's resolvers charge — 5m in us-east, 9m in
        # us-west and 13m in eu-west, where the big ISP
        # resolvers hold the old record longest before it
        # expires. The total is 27m, 18m more than the 3m
        # default, so the verified run scores 75/100 where the
        # default-cost run scored 84.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "Check the answer, not the server: DNS is answering "
            "and the new origin is healthy — query a public "
            "resolver and compare the IP it returns against the "
            "new origin's address.",
            "Look at the TTL, not the record: the old record was "
            "published with a 24-hour TTL, so resolvers keep "
            "serving the stale address until it expires — the "
            "migration moved the service but not the cached "
            "answers.",
            "Re-announce the old IP from the new origin and get "
            "the big public resolvers to flush, then confirm a "
            "lookup from a cold public resolver returns the new "
            "address in every region before declaring the "
            "incident mitigated; the eu-west ISP resolvers hold "
            "the old record longest.",
        ),
        impact_stages=(
            "Shoppers hitting the dead origin: resolvers return "
            "the old address and connections are refused while "
            "the new origin stays healthy",
            "Support queue fills: customers report the site as "
            "down while the dashboards stay green",
            "Traffic split by resolver: some regions reach the "
            "new origin and some still hit the dead one, and the "
            "split shifts as TTLs expire at different times",
        ),
    ),
    "webhook-retry-dedup-failure": Scenario(
        name="webhook-retry-dedup-failure",
        service="webhooks-dispatch",
        title="Webhook dispatcher retries without a dedup key, so subscribers get every event twice",
        severity="high",
        description=(
            "A deploy to our own outbound webhook dispatcher "
            "changes the retry path so a failed delivery is "
            "retried without its idempotency key — the dedup-store "
            "lookup is skipped on retry — so when a big "
            "subscriber's endpoint starts timing out, every "
            "timed-out event is redelivered as a brand-new event "
            "and the subscriber processes each order-confirmed "
            "event two or three times: duplicate charges, "
            "duplicate shipments, duplicate receipts. The provider "
            "is up and the queue drains fine, so this is not the "
            "provider outage of webhook-outage, where nothing "
            "delivers at all; and it is not the retry flood of "
            "retry-storm, where the retries rate-limit the "
            "provider and again nothing delivers; and the "
            "duplicates land live on subscribers, not as doubled "
            "rows in the warehouse the way etl-replay-double-count "
            "replays them. There is no clean alert, because the "
            "delivery success rate is 100% and the queue is empty, "
            "so nobody knows subscribers are double-processing "
            "until partners report duplicate charges and a sample "
            "of delivered payloads shows the same event id three "
            "times; the team has to stop the retry loop, restore "
            "the idempotency key on every retry and ask subscribers "
            "to dedup on the event id, because restarting the "
            "dispatcher alone just replays the same retries without "
            "their keys and waiting for the subscriber to recover "
            "leaves another day of duplicates landing. The fix is "
            "only real once a test event is delivered exactly once "
            "in every region: the check takes 4m in us-east, 8m in "
            "us-west and 12m in eu-west, where the subscriber's EU "
            "endpoint takes longest to confirm an exactly-once "
            "delivery before it trusts the feed again."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=30,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test event has to be delivered exactly once region by
        # region at the price each region's subscriber endpoint
        # charges — 4m in us-east, 8m in us-west and 12m in
        # eu-west, where the subscriber's EU endpoint takes
        # longest to confirm an exactly-once delivery before it
        # trusts the feed again. The total is 24m, 15m more than
        # the 3m default, so the verified run scores 79/100 where
        # the default-cost run scored 86.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "Check the duplicate rate, not the delivery rate: "
            "deliveries are succeeding at 100% and the queue is "
            "empty — the same event id is landing two or three "
            "times, so look at what subscribers received, not "
            "what the queue sent.",
            "Look at the retry path, not the provider: the deploy "
            "changed retries to skip the dedup-store lookup, so "
            "every retried event goes out as a brand-new delivery "
            "— stop the retry loop before draining anything.",
            "Restore the idempotency key on every retry and "
            "confirm a test event is delivered exactly once in "
            "every region before declaring the incident mitigated; "
            "the eu-west subscriber endpoint takes longest to "
            "confirm an exactly-once delivery.",
        ),
        impact_stages=(
            "Events delivered twice: timed-out webhooks retried "
            "without their dedup key, subscribers processing the "
            "same order-confirmed event again",
            "Duplicate charges and shipments: subscribers act on "
            "each copy, customers charged twice for one order",
            "Subscriber trust eroding: partners throttle or block "
            "the webhook feed while duplicates keep arriving",
        ),
    ),
    "dependency-release-breakage": Scenario(
        name="dependency-release-breakage",
        service="checkout-deps",
        title="A patch release of the money library changes how amounts serialize, so checkouts with cents fail",
        severity="high",
        description=(
            "A patch release of the shared money library checkout "
            "depends on — 2.14.1, auto-merged by the dependency "
            "bot because patch bumps merge without review — "
            "changes how decimal amounts serialize: amounts that "
            "used to serialize as exact decimal strings now "
            "serialize as floats, so $19.99 becomes "
            "19.989999999999998 and the payments API rejects the "
            "malformed amounts, while whole-dollar orders still "
            "go through, so checkout fails only for orders with "
            "cents — which is nearly all of them. Our own code did "
            "not change, so this is not the own-code regression of "
            "deploy-regression, where a deploy we shipped broke "
            "search; and the registry is up and pulls work fine, "
            "so this is not the pull failure of "
            "container-registry-outage, where nothing can be "
            "deployed at all; and the payment processor is up and "
            "accepting charges, so this is not the provider outage "
            "of payment-processor-outage — the processor is "
            "rejecting the amounts we send it, not failing to "
            "answer. There is no clean alert, because the deploy "
            "that pulled the new version was a routine dependency "
            "bump with no code change, the error rate climbs only "
            "on orders with cents, and the 500s look like a flaky "
            "processor at first, so nobody knows a library changed "
            "the wire format until support tickets pile up for "
            "failed checkouts and a diff of the lockfile shows the "
            "money library moved from 2.14.0 to 2.14.1; the team "
            "has to pin the library back to 2.14.0, redeploy, and "
            "refund or retry the failed orders, because rolling "
            "back the whole deploy changes nothing — the deploy "
            "itself is fine, the dependency is the break — and "
            "waiting for the upstream maintainer to yank the "
            "release leaves another day of checkouts failing on "
            "cents. The fix is only real once a test checkout "
            "with a cents amount completes in every region: the "
            "check takes 5m in us-east, 9m in us-west and 14m in "
            "eu-west, where the EU checkout workers hold the "
            "cached library longest before they pick up the pinned "
            "version."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=36,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test checkout with a cents amount has to complete region
        # by region at the price each region's checkout fleet
        # charges — 5m in us-east, 9m in us-west and 14m in
        # eu-west, where the EU checkout workers hold the cached
        # library longest before they pick up the pinned version.
        # The total is 28m, 19m more than the 3m default, so the
        # verified run scores 74/100 where the default-cost run
        # scored 83.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "Check the lockfile, not the deploy: no code changed "
            "in the last deploy, but the money library moved from "
            "2.14.0 to 2.14.1 on an auto-merged patch bump — diff "
            "the dependency versions before rolling anything back.",
            "Look at which orders fail, not how many: whole-dollar "
            "orders go through and orders with cents fail, so the "
            "wire format changed — the amounts are serializing as "
            "floats, not exact decimals.",
            "Pin the library back to 2.14.0 and redeploy, then "
            "confirm a test checkout with a cents amount completes "
            "in every region before declaring the incident "
            "mitigated; the eu-west workers take longest to pick "
            "up the pinned version.",
        ),
        impact_stages=(
            "Checkouts failing on cents: orders with non-whole "
            "amounts rejected, whole-dollar orders still going "
            "through",
            "Revenue stalling: nearly every order carries cents, "
            "so the checkout error rate climbs and carts abandon",
            "Refunds and retries piling up: failed orders need "
            "refunding or retrying while customers retry on their "
            "own and risk double charges",
        ),
    ),
    "dnssec-signature-expiry": Scenario(
        name="dnssec-signature-expiry",
        service="storefront-dns",
        title="DNSSEC signatures expired, so validating resolvers reject the storefront while the site loads fine for everyone else",
        severity="high",
        description=(
            "The zone signer stopped re-signing the storefront "
            "zone — a key rotation left the signing service "
            "pointing at a retired key, so no fresh signatures "
            "were published and the RRSIG validity windows lapsed "
            "one by one — so DNSSEC-validating resolvers now "
            "return SERVFAIL for the storefront while "
            "non-validating resolvers answer fine and the site "
            "itself is healthy, so some customers see the store "
            "as down and others load it normally, split by which "
            "resolver their ISP runs. This is not the "
            "authoritative outage of dns-outage, where DNS "
            "returns SERVFAIL for every domain and nothing "
            "resolves anywhere; and it is not the stale record "
            "of dns-stale-record-migration, where lookups return "
            "a valid record that points at a dead origin — here "
            "the record is right and current, the signatures "
            "proving it are what expired; and it is not the "
            "expired certificate of cert-expiry, where TLS fails "
            "after the name resolves — here the name never "
            "resolves for validating resolvers, so TLS is never "
            "reached. There is no clean alert, because the "
            "internal health checks query the company's own "
            "non-validating resolvers and pass, the origin is up, "
            "and the failure rate climbs only for customers "
            "behind validating ISP resolvers, so nobody knows the "
            "signatures lapsed until support tickets pile up from "
            "shoppers who see the site as down and a lookup "
            "through a validating resolver returns SERVFAIL while "
            "the same lookup through a public resolver answers "
            "fine; the team has to point the signer at the "
            "current key, re-sign the zone and publish fresh "
            "RRSIGs, because re-publishing the zone without fresh "
            "signatures changes nothing — the records were never "
            "wrong, the proof was stale — and waiting for the "
            "next scheduled signing run leaves another day of "
            "validating resolvers rejecting the storefront. The "
            "fix is only real once a lookup through a validating "
            "resolver succeeds in every region: the check takes "
            "6m in us-east, 10m in us-west and 15m in eu-west, "
            "where the big ISP resolvers hold the expired "
            "signatures longest before they accept the fresh ones."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=34,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # lookup through a validating resolver has to succeed
        # region by region at the price each region's ISP
        # resolvers charge — 6m in us-east, 10m in us-west and
        # 15m in eu-west, where the big ISP resolvers hold the
        # expired signatures longest before they accept the fresh
        # ones. The total is 31m, 22m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 10, "eu-west": 15,
        },
        hints=(
            "Check which resolvers fail, not whether the site is "
            "up: the origin is healthy and non-validating "
            "resolvers answer fine — only DNSSEC-validating "
            "resolvers return SERVFAIL, so compare a lookup "
            "through a validating resolver against one through a "
            "public resolver.",
            "Look at the signatures, not the records: the A "
            "record is right and current, but the RRSIG validity "
            "windows lapsed after the key rotation left the "
            "signer pointing at a retired key — check when the "
            "zone was last re-signed.",
            "Re-sign the zone with the current key and publish "
            "fresh RRSIGs, then confirm a lookup through a "
            "validating resolver succeeds in every region before "
            "declaring the incident mitigated; the eu-west ISP "
            "resolvers take longest to accept the fresh "
            "signatures.",
        ),
        impact_stages=(
            "Shoppers behind validating resolvers see the store "
            "as down: SERVFAIL from their ISP's resolver while "
            "the site loads fine for everyone else",
            "Support queue fills with contradictory reports: "
            "half the customers insist the site is down and the "
            "other half insist it is fine",
            "Revenue draining from the validating slice: the "
            "customers who cannot resolve never reach checkout, "
            "and the split makes the outage look smaller than "
            "it is",
        ),
    ),
    "db-lock-contention": Scenario(
        name="db-lock-contention",
        service="checkout-db",
        title="A runaway analytics query holds an exclusive lock on the orders table, so checkout writes queue while reads stay fast",
        severity="high",
        description=(
            "A nightly analytics query that normally finishes in "
            "seconds started a full scan of the orders table and "
            "took an exclusive lock on it, so every checkout "
            "write now queues behind the lock while reads keep "
            "answering fast from the same table — the database "
            "is up, connections are plentiful and the product "
            "pages load, but no order can be placed, because "
            "each write waits on a lock that is not going to "
            "clear on its own. This is not the exhausted pool "
            "of connection-pool-exhaustion, where connections "
            "run out and everything fails, reads included — "
            "here connections are free and reads are fine, only "
            "writes wait; and it is not the failed primary of "
            "db-failover, where the database is down and "
            "nothing answers — here the primary is healthy and "
            "serving reads; and it is not the broken DDL of "
            "schema-migration, where a schema change breaks "
            "the table — here the schema never changed, a "
            "query is holding the lock. There is no clean "
            "alert, because the database health checks run "
            "reads and pass, CPU and disk look normal, and the "
            "checkout error rate climbs only on writes, so "
            "nobody knows a lock is the cause until support "
            "tickets pile up from shoppers whose checkouts hang "
            "and the lock monitor shows one session blocking "
            "hundreds of writers; the team has to kill the "
            "runaway query and let the queued writes drain, "
            "because adding connections changes nothing — the "
            "writes are waiting on a lock, not a connection — "
            "and waiting for the query to finish leaves another "
            "hour of checkouts queued behind it. The fix is "
            "only real once a test write lands on the orders "
            "table in every region: the check takes 5m in "
            "us-east, 9m in us-west and 14m in eu-west, where "
            "the queued writers take longest to drain before "
            "a fresh write commits."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=36,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test write has to land on the orders table region by
        # region at the price each region's queued writers
        # charge — 5m in us-east, 9m in us-west and 14m in
        # eu-west, where the queued writers take longest to
        # drain before a fresh write commits. The total is 28m,
        # 19m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "Check the lock monitor, not the connection pool: "
            "connections are free and reads are fast — one "
            "session is blocking hundreds of writers on the "
            "orders table, so look for who holds the lock, not "
            "who is out of connections.",
            "Look at the long-running queries, not the schema: "
            "nothing was migrated and nothing was deployed — a "
            "nightly analytics query took an exclusive lock on "
            "the orders table, so check what has been running "
            "longest.",
            "Kill the runaway query and let the queued writes "
            "drain, then confirm a test write lands on the "
            "orders table in every region before declaring the "
            "incident mitigated; the eu-west writers take "
            "longest to drain.",
        ),
        impact_stages=(
            "Checkouts hang while the site looks fine: writes "
            "queue behind the lock on the orders table while "
            "reads answer fast",
            "Support queue fills with shoppers whose orders "
            "never confirm, and the queued writers keep growing "
            "behind the one blocked session",
            "Revenue stalling while the storefront looks "
            "healthy: no order can be placed until the lock "
            "clears and the queue drains",
        ),
    ),
    "model-serving-drift": Scenario(
        name="model-serving-drift",
        service="recommendations-api",
        title="A retrained recommendations model ships with a training/serving skew, so it serves plausible but irrelevant recommendations while every health check stays green",
        severity="high",
        description=(
            "The weekly retrain of the recommendations model "
            "shipped with a training/serving skew: a feature "
            "that was normalised one way in training is "
            "normalised another way in serving, so the model "
            "scores every shopper wrong and serves "
            "recommendations that look plausible — real "
            "products, real prices, no errors — but are "
            "irrelevant to the shopper, and click-through and "
            "conversion quietly slide while the service stays "
            "up, fast and green on every dashboard. This is "
            "not the memory leak of memory-leak, which runs "
            "on the same service but OOM-kills the pods until "
            "nothing answers — here the pods are healthy and "
            "answering fast, only the output is wrong; and it "
            "is not the code regression of deploy-regression, "
            "where a deploy we shipped spikes the error rate — "
            "here no code changed, a model artifact changed, "
            "and there are no errors at all, only silently "
            "wrong output; and it is not the corrupted data "
            "of search-index-corruption, where the index "
            "itself is broken and queries return stale or "
            "missing results — here the catalog data is fine "
            "and every recommendation is a real product, the "
            "ranking model is what scores them wrong. There "
            "is no clean alert, because latency, error rate "
            "and pod health are all normal and the model "
            "serves 200s for every request, so nobody knows "
            "the recommendations went bad until merchandising "
            "notices conversion drifting down for days and a "
            "sample of served recommendations shows running "
            "shoes offered to a shopper buying a crib; the "
            "team has to roll the model back to the previous "
            "version and re-validate the feature pipeline, "
            "because restarting the service changes nothing — "
            "the same skewed model loads again — and waiting "
            "for the next weekly retrain leaves another week "
            "of shoppers seeing recommendations that do not "
            "convert. The fix is only real once a probe "
            "shopper gets relevant recommendations in every "
            "region: the check takes 6m in us-east, 11m in "
            "us-west and 16m in eu-west, where the model "
            "artifact propagates slowest and the probe has to "
            "wait for the rolled-back version to land before "
            "a relevance check means anything."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=38,
        resolve_delay_min=16,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # probe shopper has to get relevant recommendations
        # region by region at the price each region's model
        # rollout charges — 6m in us-east, 11m in us-west and
        # 16m in eu-west, where the model artifact propagates
        # slowest before a relevance check means anything. The
        # total is 33m, 24m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 11, "eu-west": 16,
        },
        hints=(
            "Check relevance, not health: latency, error rate "
            "and pod health are all normal — sample the "
            "recommendations actually being served and ask "
            "whether they match the shopper, because a model "
            "can serve 200s and still be wrong.",
            "Look at the model, not the code: nothing was "
            "deployed and no service is down — the weekly "
            "retrain shipped a model with a training/serving "
            "skew, so compare the feature pipeline in serving "
            "against the one in training.",
            "Roll the model back to the previous version and "
            "re-validate the feature pipeline, then confirm a "
            "probe shopper gets relevant recommendations in "
            "every region before declaring the incident "
            "mitigated; the eu-west model artifact propagates "
            "slowest.",
        ),
        impact_stages=(
            "Recommendations go irrelevant while the service "
            "stays green: click-through slides and nobody "
            "knows why",
            "Conversion drifts down for days while every "
            "dashboard reports the service healthy",
            "Revenue quietly leaking from every product page "
            "while the recommendations look plausible",
        ),
    ),
    "idempotency-key-collision": Scenario(
        name="idempotency-key-collision",
        service="payments-idempotency",
        title="A deploy changes how idempotency keys are generated, so distinct orders share a key and the processor returns the first order's charge for the second",
        severity="high",
        description=(
            "A deploy to the checkout service changed how "
            "idempotency keys are generated: the key is now "
            "derived from the shopper and the cart total instead "
            "of from the order, so two distinct orders from the "
            "same shopper for the same amount share one key, and "
            "the payment processor treats the second charge as a "
            "retry of the first and returns the first order's "
            "charge instead of charging the second order — so "
            "the second order ships with no payment taken and "
            "the first order's receipt is attached to both. This "
            "is not the rejected amounts of "
            "dependency-release-breakage, where the payments API "
            "rejects malformed amounts with loud errors — here "
            "every request succeeds and the processor returns "
            "200 for every charge; and it is not the dead "
            "processor of payment-processor-outage, where "
            "nothing charges at all — here the processor is up "
            "and charging, it is charging the wrong order; and "
            "it is not the duplicate deliveries of "
            "webhook-retry-dedup-failure, where subscribers "
            "process the same event twice — here no event is "
            "duplicated, a second order is never charged at "
            "all. There is no clean alert, because checkout "
            "returns 200, the processor returns 200 and no "
            "error rate moves, so nobody knows orders are "
            "shipping unpaid until finance reconciles the day's "
            "shipments against the day's charges and finds "
            "orders with no matching payment, and a probe shows "
            "two orders sharing one idempotency key; the team "
            "has to restore per-order key generation, redeploy, "
            "and reconcile every shipped-but-unpaid order, "
            "because restarting the service changes nothing — "
            "the same key derivation loads again — and waiting "
            "for the next deploy leaves another day of orders "
            "shipping without payment. The fix is only real "
            "once a probe order's charge lands as its own "
            "charge in every region: the check takes 4m in "
            "us-east, 8m in us-west and 13m in eu-west, where "
            "the EU checkout workers hold the cached key "
            "derivation longest before they pick up the fix."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=36,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # probe order's charge has to land as its own charge
        # region by region at the price each region's key cache
        # charges — 4m in us-east, 8m in us-west and 13m in
        # eu-west, where the EU workers hold the cached key
        # derivation longest before they pick up the fix. The
        # total is 25m, 16m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "Check the charges, not the errors: checkout and "
            "the processor both return 200 — reconcile the "
            "day's shipped orders against the day's charges and "
            "look for orders with no matching payment.",
            "Look at the idempotency keys, not the amounts: the "
            "amounts are right and the processor is up — two "
            "distinct orders from one shopper share a key "
            "because the deploy derives it from shopper and "
            "total instead of from the order.",
            "Restore per-order key generation and redeploy, "
            "then confirm a probe order's charge lands as its "
            "own charge in every region before declaring the "
            "incident mitigated; the eu-west workers hold the "
            "cached key derivation longest.",
        ),
        impact_stages=(
            "Orders ship with no payment taken: the second "
            "order reuses the first order's charge while "
            "checkout reports success",
            "Finance reconciliation finds a growing pile of "
            "shipped-but-unpaid orders, each one sharing a key "
            "with an earlier order",
            "Revenue leaking from every repeat order at the "
            "same amount while checkout and the processor both "
            "look healthy",
        ),
    ),
    "mtls-ca-bundle-lag": Scenario(
        name="mtls-ca-bundle-lag",
        service="service-mesh",
        title="A certificate rotation ships new mTLS client certificates, but the CA bundle on the sidecars still trusts only the old CA, so every service-to-service handshake fails",
        severity="high",
        description=(
            "A rotation ships new mTLS client certificates "
            "signed by a new CA, but the CA bundle deployed to "
            "the service-mesh sidecars lags behind and still "
            "trusts only the old CA, so every service that "
            "presents the new certificate fails its mutual TLS "
            "handshake with a certificate-unknown error — "
            "checkout's calls to payments fail, payments' calls "
            "to the ledger fail, and internal traffic answers "
            "503 while each service's own health check stays "
            "green and the public edge answers fine. This is "
            "not the expired edge certificate of cert-expiry, "
            "where the public TLS certificate lapses and "
            "external clients cannot connect at all — here the "
            "edge certificate is valid and shoppers reach "
            "checkout, only the services cannot talk to each "
            "other; and it is not the retired KMS key of "
            "key-rotation, where saved-card decryption breaks "
            "because data was encrypted under a key that is "
            "gone — here nothing is encrypted or decrypted "
            "wrongly, the services reject each other's identity "
            "before any request is sent; and it is not the "
            "dropped link of network-partition, where traffic "
            "physically cannot reach the other datacenter — "
            "here the network is fine and the packets flow, the "
            "handshake fails on trust, not on reachability. "
            "There is no clean alert, because every service "
            "reports healthy and the failures surface as "
            "downstream 503s that each team reads as the other "
            "service being down, so nobody knows the mesh "
            "itself is broken until someone reads a handshake "
            "error in a sidecar log and a probe shows the new "
            "certificate being rejected by a peer that still "
            "trusts only the old CA; the team has to push the "
            "updated CA bundle to every sidecar and reload it, "
            "because restarting a service changes nothing — the "
            "same stale bundle loads again — and waiting for "
            "the next rotation leaves another day of internal "
            "calls failing. The fix is only real once a probe "
            "call between checkout and payments succeeds in "
            "every region: the check takes 5m in us-east, 9m "
            "in us-west and 14m in eu-west, where the sidecars "
            "pick up the new bundle slowest before a probe "
            "call means anything."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=37,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # probe call between checkout and payments has to
        # succeed region by region at the price each region's
        # sidecars charge — 5m in us-east, 9m in us-west and
        # 14m in eu-west, where the sidecars pick up the new CA
        # bundle slowest before a probe call means anything.
        # The total is 28m, 19m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "Check the handshake, not the service: every "
            "service reports healthy and the edge answers fine "
            "— read the sidecar logs for certificate-unknown "
            "errors, because the mesh can reject a peer's "
            "identity while both services are up.",
            "Look at the CA bundle, not the certificate: the "
            "new client certificate is valid and signed by the "
            "new CA — the peers still trust only the old CA "
            "because the bundle on the sidecars lags the "
            "rotation.",
            "Push the updated CA bundle to every sidecar and "
            "reload it, then confirm a probe call between "
            "checkout and payments succeeds in every region "
            "before declaring the incident mitigated; the "
            "eu-west sidecars pick up the new bundle slowest.",
        ),
        impact_stages=(
            "Service-to-service calls fail at the handshake: "
            "checkout cannot reach payments while every "
            "service reports healthy",
            "Internal traffic answers 503 across the mesh while "
            "each team reads the failures as the other service "
            "being down",
            "Orders failing at checkout while the public edge "
            "stays up and every dashboard reports the services "
            "green",
        ),
    ),
    "order-id-sequence-exhaustion": Scenario(
        name="order-id-sequence-exhaustion",
        service="orders-db",
        title="A retry loop burns the orders table's 32-bit order-id sequence to the top of its range, so new orders cannot be inserted",
        severity="high",
        description=(
            "A retry loop that calls nextval on every attempt "
            "burns through the orders table's 32-bit order-id "
            "sequence until it hits the top of the range, so the "
            "next order has no ID left to take and every insert "
            "fails — checkout fails at the final step, after the "
            "payment is authorised, while the storefront loads, "
            "reads answer fast and the database reports healthy. "
            "This is not the exclusive lock of "
            "db-lock-contention, where writes queue behind one "
            "runaway query — here no lock is held and nothing is "
            "waiting, the writes fail outright because the "
            "sequence is exhausted; and it is not the drained "
            "pool of connection-pool-exhaustion, where "
            "connections run out and everything fails — here "
            "connections are free and reads are fine, only "
            "inserts fail; and it is not the broken table of "
            "schema-migration, where a schema change takes a "
            "lock and writes time out — here the schema never "
            "changed, the ID space ran out. There is no clean "
            "alert, because the database health checks run reads "
            "and pass, the connection pool looks normal, and the "
            "checkout error rate climbs only on order placement, "
            "so nobody knows the IDs ran out until support "
            "tickets pile up from shoppers whose payments went "
            "through but whose orders never placed and the "
            "insert errors show the sequence has no values left; "
            "the team has to alter the sequence and the "
            "order-id column to bigint and let the queued "
            "checkouts retry, because restarting the service "
            "changes nothing — the same exhausted sequence loads "
            "again — and waiting for the next deploy leaves "
            "another day of paid orders with nowhere to land. "
            "The fix is only real once a test order inserts and "
            "its ID reads back in every region: the check takes "
            "5m in us-east, 9m in us-west and 14m in eu-west, "
            "where the replica applies the bigint migration "
            "slowest before a fresh insert means anything."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=34,
        resolve_delay_min=18,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test order has to insert and read back region by
        # region at the price each region's replica charges —
        # 5m in us-east, 9m in us-west and 14m in eu-west,
        # where the replica applies the bigint migration
        # slowest before a fresh insert means anything.
        # The total is 28m, 19m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "Check the insert, not the connection: reads are "
            "fast and connections are free — look at what the "
            "failing checkout writes return, because a sequence "
            "that has run out fails the insert while the "
            "database stays healthy.",
            "Look at the sequence, not the table: the orders "
            "table is fine and the schema never changed — the "
            "order-id sequence has hit the top of its 32-bit "
            "range and there are no IDs left to hand out.",
            "Alter the sequence and the order-id column to "
            "bigint and let the queued checkouts retry, then "
            "confirm a test order inserts and its ID reads back "
            "in every region before declaring the incident "
            "mitigated; the eu-west replica applies the "
            "migration slowest.",
        ),
        impact_stages=(
            "New orders fail at the final insert while the "
            "storefront and product pages stay up",
            "Checkout errors climb on order placement while the "
            "database reports healthy and reads stay fast",
            "Revenue stalling while every dashboard shows the "
            "database green and paid orders have nowhere to land",
        ),
    ),
    "spot-instance-reclamation": Scenario(
        name="spot-instance-reclamation",
        service="render-fleet",
        title="A spot-price spike reclaims the render fleet's spot instances, so queued jobs stall while the API and the region stay up",
        severity="high",
        description=(
            "A spot-price spike reclaims the render fleet's spot "
            "instances, so the workers vanish faster than they "
            "can be replaced and queued render jobs stall — the "
            "API stays up, the region stays up and on-demand "
            "capacity is untouched, but there are no workers "
            "left to run the queue. This is not the dark region "
            "of cloud-region-outage, where the provider takes "
            "every service in the region down at once — here the "
            "region is fine and the API answers, only the spot "
            "capacity is gone; and it is not the runaway scaling "
            "of runaway-autoscaler, where the autoscaler adds "
            "capacity it should not — here the autoscaler does "
            "nothing wrong, capacity is taken away from "
            "underneath it, and the replacements it requests "
            "are spot again and get reclaimed too; and it is "
            "not the slow consumers of queue-backlog, where "
            "workers run but cannot keep up — here the queue "
            "grows because the workers are gone, not because "
            "they are slow. There is no clean alert, because "
            "the fleet health checks run against the on-demand "
            "nodes and pass, the API is up, and the queue depth "
            "climbs slowly enough at first to look like a busy "
            "afternoon, so nobody knows the workers are gone "
            "until the queue age passes the render SLA and a "
            "look at the fleet shows spot terminations "
            "outpacing replacements; the team has to flip the "
            "fleet to on-demand capacity and drain the queue, "
            "because restarting the autoscaler changes nothing "
            "— it just requests more spot that gets reclaimed "
            "again — and waiting for spot prices to fall leaves "
            "another day of renders unstarted. The fix is only "
            "real once render throughput recovers in every "
            "region: the check takes 6m in us-east, 10m in "
            "us-west and 16m in eu-west, where the on-demand "
            "pool fills slowest before a throughput reading "
            "means anything."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=37,
        resolve_delay_min=20,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # throughput reading has to recover region by region at
        # the price each region's on-demand pool charges — 6m
        # in us-east, 10m in us-west and 16m in eu-west, where
        # the on-demand pool fills slowest before a reading
        # means anything. The total is 32m, 23m more than the
        # 3m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 10, "eu-west": 16,
        },
        hints=(
            "Check the fleet, not the API: the API is up and "
            "the region is up — look at how many render "
            "workers are actually running, because a queue "
            "that grows while the workers vanish is spot "
            "reclamation, not slow consumers.",
            "Look at the terminations, not the scaling: the "
            "autoscaler is doing its job — the spot "
            "terminations are outpacing the replacements, and "
            "every replacement it requests is spot again.",
            "Flip the fleet to on-demand capacity and drain "
            "the queue, then confirm render throughput has "
            "recovered in every region before declaring the "
            "incident mitigated; the eu-west on-demand pool "
            "fills slowest.",
        ),
        impact_stages=(
            "Queued renders stall while the API stays up and "
            "the region reports green",
            "Queue age passes the render SLA while the fleet "
            "health checks keep passing",
            "Renders unstarted for a day while every dashboard "
            "shows the region healthy",
        ),
    ),
    "metrics-cardinality-explosion": Scenario(
        name="metrics-cardinality-explosion",
        service="telemetry-metrics",
        title="A deploy adds a user_id label to a checkout metric, so the series count explodes and the TSDB stops ingesting while every dashboard stays green",
        severity="high",
        description=(
            "A deploy adds a user_id label to a checkout "
            "metric, so every shopper becomes a new series "
            "and the series count explodes from thousands to "
            "millions — the TSDB cannot ingest the new "
            "series fast enough, writes queue and time out, "
            "and fresh metrics stop landing while the "
            "dashboards keep showing the last good values "
            "and every health check stays green. This is not "
            "the dead pipeline of observability-outage, "
            "where the metrics and logs pipeline is down and "
            "nothing is collected at all — here the pipeline "
            "is up and collecting, it is choking on the "
            "series it is being asked to store; and it is "
            "not the per-request leak of memory-leak, where "
            "a deploy leaks memory on every request until "
            "the pods OOM-kill and loop through restarts — "
            "here the pods are healthy and answering fast, "
            "the store is what grows without bound, one new "
            "series per shopper; and it is not the late "
            "drops of etl-watermark-stuck-late-drop, where a "
            "frozen watermark discards events as too late — "
            "here nothing is discarded as late, the metrics "
            "never land because the TSDB cannot ingest them, "
            "and the dashboards go stale because the queries "
            "time out across millions of series. There is no "
            "clean alert, because the alerts are built on "
            "the same metrics that stopped landing, so "
            "nothing fires, the dashboards show the last "
            "good values, and the ingestion lag looks like a "
            "slow afternoon until someone notices the "
            "alerts have been silent for hours and a look at "
            "the TSDB shows the series count climbing "
            "without stopping; the team has to roll back the "
            "label, drop the runaway series and let "
            "ingestion catch up, because restarting the TSDB "
            "changes nothing — the same millions of series "
            "reload again — and waiting for the series to "
            "age out leaves another day with no alerts. The "
            "fix is only real once a canary metric lands and "
            "is queryable in every region: the check takes "
            "5m in us-east, 8m in us-west and 13m in eu-west, "
            "where the TSDB holds the most series before a "
            "query returns anything."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=34,
        resolve_delay_min=18,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # canary metric has to land and be queryable region by
        # region at the price each region's TSDB charges — 5m
        # in us-east, 8m in us-west and 13m in eu-west, where
        # the TSDB holds the most series before a query returns
        # anything. The total is 26m, 17m more than the
        # 3m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "Check the alerts, not the dashboards: the "
            "dashboards show the last good values — the "
            "alerts have been silent for hours because they "
            "are built on the same metrics that stopped "
            "landing.",
            "Look at the series count, not the pods: the "
            "pods are healthy and answering fast — the TSDB "
            "series count is climbing without stopping, one "
            "new series per shopper.",
            "Roll back the user_id label and drop the runaway "
            "series, then confirm a canary metric lands and "
            "is queryable in every region before declaring "
            "the incident mitigated; the eu-west TSDB holds "
            "the most series.",
        ),
        impact_stages=(
            "Fresh metrics stop landing while the dashboards "
            "keep showing the last good values",
            "Alerts stay silent for hours while the series "
            "count climbs without stopping",
            "A day with no alerts while every dashboard "
            "shows the service healthy",
        ),
    ),
    "webhook-signature-failure": Scenario(
        name="webhook-signature-failure",
        service="payments-webhooks",
        title="The payments provider rotates its webhook signing secret, so every inbound payment webhook fails verification and paid orders never confirm",
        severity="high",
        description=(
            "The payments provider rotates its webhook signing "
            "secret and publishes the new one, but the checkout "
            "service's verifier still holds the cached old "
            "secret, so every inbound payment webhook fails "
            "its HMAC signature check and is dropped — the "
            "payments go through at the processor, but the "
            "orders never move to confirmed, because the "
            "confirmation never lands. This is not the "
            "provider outage of webhook-outage, where the "
            "provider is down and deliveries fail and queue — "
            "here the provider is up and delivering every "
            "webhook on time, it is our side that rejects "
            "them; and it is not the key retirement of "
            "key-rotation, where a KMS key retires before it "
            "propagates and saved-card decryption breaks — "
            "here nothing is encrypted or decrypted, the HMAC "
            "is computed over a secret that no longer "
            "matches; and it is not the shared key of "
            "idempotency-key-collision, where two distinct "
            "orders share one idempotency key and the "
            "processor returns the first order's charge for "
            "the second — here every charge is its own "
            "charge, the payment is fine, only the "
            "confirmation webhook is dropped. There is no "
            "clean alert, because the handler logs the "
            "mismatch as a warning and returns 200 so the "
            "provider never retries, the provider reports "
            "every delivery successful, and checkout keeps "
            "returning 200, so nobody knows the "
            "confirmations stopped landing until support "
            "tickets pile up from shoppers whose payments "
            "went through but whose orders never confirmed "
            "and a look at the verifier logs shows every "
            "inbound webhook failing its signature check "
            "since the rotation; the team has to publish the "
            "provider's new signing secret and restart the "
            "verifier, because restarting the service changes "
            "nothing — the same cached old secret loads again "
            "— and waiting for the next rotation leaves "
            "another day of paid orders with no "
            "confirmations. The fix is only real once a test "
            "webhook verifies in every region: the check "
            "takes 4m in us-east, 7m in us-west and 12m in "
            "eu-west, where the verifier caches the old "
            "secret longest before a test webhook verifies."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=30,
        resolve_delay_min=16,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test webhook has to verify region by region at the
        # price each region's verifier charges — 4m in
        # us-east, 7m in us-west and 12m in eu-west, where the
        # verifier caches the old secret longest before a test
        # webhook verifies. The total is 23m, 14m more than the
        # 3m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "Check the orders, not the provider: the provider "
            "reports every webhook delivered — look at how "
            "many paid orders never moved to confirmed, "
            "because a signature that fails verification is "
            "dropped, not retried.",
            "Look at the verifier logs, not the delivery logs: "
            "the handler logs every inbound webhook as a "
            "signature mismatch and returns 200, so the "
            "provider thinks the delivery succeeded.",
            "Publish the provider's new signing secret and "
            "restart the verifier, then confirm a test "
            "webhook verifies in every region before "
            "declaring the incident mitigated; the eu-west "
            "verifier caches the old secret longest.",
        ),
        impact_stages=(
            "Paid orders stop confirming while the provider "
            "reports every webhook delivered",
            "Unconfirmed orders pile up while checkout keeps "
            "returning 200",
            "A day of paid orders with no confirmations while "
            "every dashboard shows the provider healthy",
        ),
    ),
    "db-split-brain": Scenario(
        name="db-split-brain",
        service="orders-db",
        title="A failed failover promotes a stale replica while the old primary keeps accepting writes, so two primaries diverge and orders land on both sides",
        severity="critical",
        description=(
            "The primary database stops answering the health "
            "checker for ninety seconds — a garbage-collection "
            "pause, not a crash — so the failover controller "
            "declares it dead and promotes the replica. But "
            "the old primary never actually died: it comes "
            "back from the pause still believing it is "
            "primary and keeps accepting writes, while the "
            "promoted replica also accepts writes as the new "
            "primary, so the same order IDs land on both "
            "sides with different contents and the two "
            "databases diverge. This is not the clean "
            "cutover of db-failover, where the primary is "
            "down and the replica takes over alone — here "
            "the old primary is alive and writing too; and "
            "it is not the partition of network-partition, "
            "where the datacenter link drops and traffic "
            "fails over to one side — here the network is "
            "fine, both primaries are reachable and both "
            "accept writes; and it is not the stale reads "
            "of replica-lag-stale-reads, where a replica "
            "falls behind and serves old data — here the "
            "replica is ahead as a second primary and the "
            "writes diverge, not the reads lagging. There "
            "is no clean alert, because both primaries "
            "report healthy, replication shows no lag "
            "because there is no replication between two "
            "primaries, and the write error rate stays low "
            "— each side accepts its own writes — so "
            "nobody knows the data split until a customer "
            "sees an order with the wrong items and a look "
            "at both primaries shows the same order IDs "
            "with different contents; the team has to "
            "fence the old primary so it stops accepting "
            "writes, pick the side with the freshest "
            "writes and reconcile the divergent orders, "
            "because restarting the old primary changes "
            "nothing — it comes back believing it is "
            "primary again — and waiting for the next "
            "failover leaves another day of orders "
            "landing on both sides. The fix is only real "
            "once a canary write on the surviving primary "
            "is confirmed readable in every region: the "
            "check takes 5m in us-east, 9m in us-west and "
            "13m in eu-west, where the fence has to "
            "propagate furthest before a read confirms the "
            "old primary stopped accepting writes."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=35,
        resolve_delay_min=18,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # canary write on the surviving primary has to be
        # confirmed readable region by region at the price each
        # region's fence charges — 5m in us-east, 9m in us-west
        # and 13m in eu-west, where the fence has to propagate
        # furthest before a read confirms the old primary
        # stopped accepting writes. The total is 27m, 18m more
        # than the 3m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "Check the data on both primaries, not the health "
            "checks: both report healthy — compare the same "
            "order IDs on each side, because two primaries "
            "accepting writes diverge silently.",
            "Look at the failover controller's decision, not "
            "the database: it promoted the replica on a "
            "missed heartbeat while the old primary was only "
            "paused, so the promotion was never a clean "
            "cutover.",
            "Fence the old primary before reconciling, then "
            "confirm a canary write on the surviving primary "
            "reads back in every region before declaring the "
            "incident mitigated; the eu-west fence propagates "
            "slowest.",
        ),
        impact_stages=(
            "Orders landing on both sides: the old primary "
            "and the promoted replica both accept writes "
            "while each reports healthy",
            "Same order IDs, different contents: the two "
            "primaries diverge while the write error rate "
            "stays low",
            "A day of split orders while every health check "
            "shows the database healthy",
        ),
    ),
    "kafka-consumer-rebalance-storm": Scenario(
        name="kafka-consumer-rebalance-storm",
        service="orders-events",
        title="Consumers rebalance so often they never finish a batch, so order-event lag climbs while the brokers stay healthy",
        severity="high",
        description=(
            "A deploy cuts max.poll.interval.ms and raises "
            "max.poll.records on the order-events consumers, "
            "so a batch now takes longer to process than the "
            "poll interval allows: the broker expels the "
            "consumer mid-batch, the group rebalances, the "
            "partitions move to a new owner that restarts "
            "the same batch, and that owner is expelled too "
            "before it can commit offsets — the group spends "
            "its life reassigning partitions and never "
            "finishes one, while producers keep publishing "
            "and lag climbs. This is not kafka-outage, where "
            "the broker cluster loses quorum and producers "
            "cannot publish — here the brokers are healthy "
            "and publishing works, only consumption makes "
            "no progress; it is not queue-backlog, where a "
            "downstream slowdown leaves consumers behind "
            "but steadily draining and scaling them up "
            "helps — here adding consumers triggers yet "
            "another rebalance and makes it worse; and it "
            "is not poison-pill, where one malformed message "
            "crash-loops whoever reads it — here no message "
            "is bad and no consumer crashes, the group "
            "membership itself churns. There is no clean "
            "alert, because broker health, producer success "
            "and consumer CPU all look normal and each "
            "rebalance completes successfully, so nobody "
            "knows the group is thrashing until fulfilment "
            "notices orders arriving hours late and the "
            "group log shows a rebalance every few minutes "
            "with offsets never advancing; the team has to "
            "freeze the autoscaler so membership stops "
            "changing, restore a poll interval longer than "
            "a batch takes (or shrink the batch), and move "
            "to cooperative-sticky assignment with static "
            "membership, because restarting the consumers "
            "only triggers the next rebalance and scaling "
            "out feeds the storm. The primary acks in 3m, "
            "on time against the standard policy's 5m "
            "window, then freezes membership and retunes "
            "the poll settings while the impact grows from "
            "rebalances repeating to offsets frozen to "
            "fulfilment working hours behind. The fix is "
            "only real once a test order event is consumed "
            "and its offset committed with no rebalance in "
            "between in every region: the check takes 4m "
            "in us-east, 8m in us-west and 12m in eu-west, "
            "where the largest consumer group takes longest "
            "to settle into a stable assignment before a "
            "committed offset proves the storm is over."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=32,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test order event has to be consumed and its offset
        # committed with no rebalance in between, region by
        # region at the price each region's group charges —
        # 4m in us-east, 8m in us-west and 12m in eu-west,
        # where the largest consumer group takes longest to
        # settle into a stable assignment. The total is 24m,
        # 15m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "Read the group log before the broker dashboard: "
            "a rebalance every few minutes with offsets never "
            "advancing is a membership storm, not a broker "
            "outage — the brokers are healthy and producers "
            "are publishing fine.",
            "Freeze the autoscaler and stop restarting "
            "consumers first: every membership change "
            "triggers another rebalance, so scaling out or "
            "restarting feeds the storm instead of draining "
            "the lag.",
            "Compare max.poll.interval.ms with how long a "
            "batch actually takes, then confirm a test event "
            "is consumed and its offset committed with no "
            "rebalance in between in every region before "
            "declaring the incident mitigated; the eu-west "
            "group is largest and settles slowest.",
        ),
        impact_stages=(
            "Rebalances repeating: partitions reassigned "
            "every few minutes while brokers and producers "
            "stay healthy",
            "Offsets frozen: batches restart on each new "
            "owner and never commit, so lag climbs while "
            "consumer CPU looks normal",
            "Fulfilment hours behind: orders placed on "
            "time but picked, emailed and shipped hours "
            "late",
        ),
    ),
    "third-party-api-version-sunset": Scenario(
        name="third-party-api-version-sunset",
        service="checkout-shipping-rates",
        title="Shipping-rate vendor removes API v2 on its sunset date, so every checkout quote answers 410 Gone while vendor v3 stays healthy",
        severity="critical",
        description=(
            "The shipping-rate vendor announced twelve months "
            "ago that API v2 would be removed today, sent "
            "deprecation warnings in every v2 response, and "
            "the migration ticket kept slipping because v2 "
            "still worked: at midnight the vendor deletes "
            "the v2 endpoints, so the checkout client pinned "
            "to /v2/rates gets 410 Gone on every shipping "
            "quote and no order can price delivery, while "
            "the vendor's v3 API is healthy and answering "
            "normally for everyone who migrated. This is "
            "not third-party-api-quota-outage, where the "
            "vendor API still exists and an emergency quota "
            "increase or a fallback table restores it — "
            "here there is no quota to raise and no v2 left "
            "to call; it is not dependency-release-breakage, "
            "where a library we pulled changed under us and "
            "pinning it back restores the old behaviour — "
            "here nothing on our side changed and rolling "
            "back only restores a client for an endpoint "
            "that no longer exists; and it is not "
            "cert-expiry, where our own credential lapses "
            "and renewing it restores service — here the "
            "contract itself expired and cannot be renewed, "
            "only migrated forward to v3, whose OAuth "
            "credentials, nested parcel object and "
            "minor-unit amounts all differ from v2. There "
            "is no clean alert, because the vendor status "
            "page is green, we shipped no deploy, and the "
            "410s look like client errors rather than a "
            "vendor outage, so nobody connects the failed "
            "quotes to the sunset date until support "
            "reports checkout cannot price delivery and a "
            "curl of /v2/rates returns the vendor's sunset "
            "notice; the team has to stop retrying the dead "
            "endpoint, turn on the flat-rate shipping "
            "fallback so orders can complete, and ship the "
            "emergency v3 adapter — new credentials, field "
            "mapping and amount conversion — because waiting "
            "for the vendor to restore v2 is waiting for a "
            "version they announced they would never bring "
            "back. The primary acks in 4m, on time against "
            "the standard policy's 5m window, then enables "
            "the fallback and ships the v3 adapter while "
            "the impact grows from quotes answering 410 to "
            "checkout unable to price delivery to orders "
            "abandoned at the shipping step. The fix is "
            "only real once a test checkout gets a live v3 "
            "shipping quote whose total matches the carrier "
            "rate card in every region: the check takes 5m "
            "in us-east, 9m in us-west and 14m in eu-west, "
            "where the EU carrier rate cards and address "
            "formats have to be revalidated against v3 "
            "before a quote proves the migration is right."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=34,
        resolve_delay_min=15,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere: a
        # test checkout has to get a live v3 shipping quote
        # matching the carrier rate card, region by region at
        # the price each region's rate card charges — 5m in
        # us-east, 9m in us-west and 14m in eu-west, where the
        # EU carrier rate cards and address formats revalidate
        # slowest against v3. The total is 28m, 19m more than
        # the 3m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "Read the status code before the vendor status "
            "page: 410 Gone from a pinned /v2/ endpoint on "
            "the announced sunset date is a removed version, "
            "not a vendor outage — v3 is healthy and v2 is "
            "never coming back.",
            "Stop retrying the dead endpoint and turn on "
            "the flat-rate shipping fallback first, so "
            "orders can complete while the v3 adapter is "
            "built; rolling back our client only restores "
            "calls to an endpoint that no longer exists.",
            "Migrate forward, not back: v3 needs OAuth "
            "credentials, a nested parcel object and "
            "minor-unit amounts, then confirm a test "
            "checkout's live v3 quote matches the carrier "
            "rate card in every region before declaring "
            "the incident mitigated; eu-west rate cards "
            "revalidate slowest.",
        ),
        impact_stages=(
            "Quotes answering 410: the vendor deletes API "
            "v2 on schedule while its status page and v3 "
            "stay green",
            "Checkout cannot price delivery: every shipping "
            "quote fails and the cached rates expire",
            "Orders abandoned at the shipping step while "
            "the team ships an emergency v3 migration",
        ),
    ),
    "oauth-refresh-token-reuse-detection": Scenario(
        name="oauth-refresh-token-reuse-detection",
        service="identity-oauth",
        title="Strict refresh-token reuse detection with zero leeway revokes whole token families when clients race a refresh, logging users out while login stays healthy",
        severity="high",
        description=(
            "A security rollout turns on strict OAuth "
            "refresh-token rotation with reuse detection "
            "and zero leeway: every refresh mints a "
            "successor and retires its predecessor, and "
            "presenting a retired token again is treated "
            "as theft, revoking the entire token family. "
            "But real clients race refreshes all the "
            "time — the mobile app and its widget, two "
            "browser tabs, a retry after a dropped "
            "response — so the second caller presents "
            "the predecessor milliseconds after the first "
            "rotated it, and the server revokes the "
            "family including the successor it just "
            "issued; access tokens keep working until "
            "they expire, then refresh fails with "
            "invalid_grant and the user is logged out. "
            "This is not sso-outage, where the identity "
            "provider itself is down and nobody can log "
            "in — here fresh login works fine and only "
            "existing families are being revoked; it is "
            "not session-store-outage, where the store "
            "cannot validate sessions at all — here the "
            "store is healthy and deliberately revoking "
            "exactly as configured; and it is not "
            "key-rotation, where tokens fail signature "
            "verification after a key is retired — here "
            "every token is validly signed and the "
            "family state, not the cryptography, is "
            "what kills the session. There is no clean "
            "alert, because invalid_grant looks like the "
            "security control working and the reuse "
            "alerts are first triaged as an attack, "
            "until someone notices the replays arrive "
            "milliseconds after rotation from the same "
            "device, IP and user agent as the legitimate "
            "refresh. The team must not simply disable "
            "reuse detection — that reopens the stolen-"
            "token hole it was built to close — but add "
            "a short predecessor grace window in which "
            "replaying the just-retired token returns "
            "the same successor idempotently, ship "
            "single-flight refresh in the clients so "
            "they stop racing, and audit the revoked "
            "families for the minority whose replay came "
            "from a different network or device, which "
            "still look like real theft and need forced "
            "re-authentication; families already revoked "
            "cannot be un-revoked, so those users have "
            "to log in again. The primary acks in 3m, on "
            "time against the standard policy's 5m "
            "window, then ships the grace window while "
            "the impact grows from reuse alerts spiking "
            "to access tokens expiring into failed "
            "refreshes to a mass logout support cannot "
            "explain as an outage. The fix is only real "
            "once a test account proves both halves in "
            "every region: two concurrent refreshes of "
            "one token return the same successor without "
            "revoking the family, and replaying the "
            "predecessor after the grace window still "
            "revokes it — the check takes 3m in us-east, "
            "7m in us-west and 11m in eu-west, where "
            "revocation has to propagate across the "
            "data-residency shards before the post-grace "
            "replay proves the control still bites."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a test account has to race two refreshes, confirm
        # both return the same successor with the family
        # intact, then replay the predecessor after the grace
        # window and confirm the family is revoked — 3m in
        # us-east, 7m in us-west and 11m in eu-west, where
        # revocation propagates across data-residency shards
        # slowest. The total is 21m, 12m more than the 3m
        # default.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "Correlate before you call it an attack: "
            "replays arriving milliseconds after "
            "rotation from the same device, IP and user "
            "agent are clients racing a refresh, not a "
            "thief — fresh login working while existing "
            "sessions die is the tell.",
            "Do not disable reuse detection to stop the "
            "logouts; that reopens the stolen-token "
            "hole. Add a short predecessor grace window "
            "that returns the same successor "
            "idempotently, and single-flight the client "
            "refresh so app and widget stop racing.",
            "Audit the revoked families: replays from a "
            "different network or device still look "
            "like real theft and need forced "
            "re-authentication, and already-revoked "
            "families cannot be un-revoked — then prove "
            "both halves per region, race tolerated and "
            "post-grace replay still revoking; eu-west "
            "revocation propagates slowest.",
        ),
        impact_stages=(
            "Reuse alerts spike: strict detection with "
            "zero leeway treats raced refreshes as theft",
            "Access tokens expire into invalid_grant: "
            "revoked families cannot refresh",
            "Mass logout while login stays healthy, and "
            "support cannot call it an outage",
        ),
    ),
    "kubernetes-pdb-stuck-drain": Scenario(
        name="kubernetes-pdb-stuck-drain",
        service="kubernetes-nodes",
        title="A PodDisruptionBudget set to minAvailable 100% allows zero voluntary disruptions, so a node drain can never evict the checkout pods and the node-pool upgrade stalls",
        severity="high",
        description=(
            "A platform template sets checkout's "
            "PodDisruptionBudget to minAvailable: 100% "
            "intending to protect it during voluntary "
            "disruptions, but with three desired replicas "
            "and three healthy pods that arithmetic leaves "
            "disruptionsAllowed at zero forever. When the "
            "node-pool upgrade cordons a node and drains "
            "it, the eviction API correctly answers 429 "
            "TooManyRequests for every checkout pod on "
            "that node, the drain retries without "
            "progress, the old node cannot terminate and "
            "the upgrade stalls with one node's capacity "
            "cordoned off, so rollout and autoscaling pods "
            "start pending while the running checkout "
            "pods stay healthy. This is not "
            "kubernetes-control-plane-outage, where "
            "kubectl and the scheduler themselves are "
            "down — here the API server is healthy and "
            "rejecting evictions exactly as the PDB "
            "instructs; it is not spot-instance-"
            "reclamation, where involuntary termination "
            "takes the node away and PDBs do not apply — "
            "here the node is still present and only "
            "voluntary eviction is blocked; and it is "
            "not runaway-autoscaler, where the replica "
            "count itself is out of control — here the "
            "count is correct and the disruption budget "
            "forbids moving any of it. The team must not "
            "force-delete the pods or delete the PDB to "
            "unblock the drain, because that can drop "
            "checkout below safe capacity with no "
            "replacement ready; instead scale checkout "
            "up first, wait for the extra replica to be "
            "ready on another node so the budget allows "
            "one disruption, let the drain evict and "
            "replace pods one at a time, then restore "
            "the replica count and fix the template to "
            "maxUnavailable: 1, and audit every other PDB "
            "whose minAvailable meets or exceeds its "
            "replica count or whose selector matches a "
            "single-replica workload. The primary acks "
            "in 4m, on time against the standard "
            "policy's 5m window, then scales checkout "
            "up and drains while the impact grows from "
            "evictions refused to the upgrade stalled "
            "with capacity cordoned off to new pods "
            "pending for want of a node. The fix is only "
            "real once a canary drain in every region "
            "proves both halves: a test pod is evicted "
            "only after its replacement is ready "
            "elsewhere, and the restored PDB still "
            "refuses a second simultaneous disruption — "
            "the check takes 4m in us-east, 8m in "
            "us-west and 13m in eu-west, where the node "
            "pool is smallest and the replacement pod's "
            "image pull and readiness checks take "
            "longest before the drain can proceed."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=34,
        resolve_delay_min=16,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a canary drain has to evict a test pod only after
        # its replacement is ready elsewhere, then confirm
        # the restored PDB still refuses a second simultaneous
        # disruption — 4m in us-east, 8m in us-west and 13m
        # in eu-west, where the node pool is smallest and
        # image pull plus readiness take longest. The total
        # is 25m, 16m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "Read disruptionsAllowed before blaming the "
            "drain: minAvailable: 100% with every replica "
            "healthy allows zero voluntary disruptions, so "
            "the eviction API's 429s are the PDB working "
            "as configured, not a control-plane failure.",
            "Do not force-delete pods or delete the PDB; "
            "scale checkout up first and wait for the "
            "extra replica to be ready on another node, "
            "so the budget permits one eviction at a "
            "time with a replacement already serving.",
            "Fix the template to maxUnavailable: 1 and "
            "audit every PDB whose minAvailable meets or "
            "exceeds its replica count, then prove both "
            "halves per region — a canary drain moves a "
            "pod only after its replacement is ready, "
            "and a second simultaneous disruption is "
            "still refused; eu-west replacement readiness "
            "is slowest.",
        ),
        impact_stages=(
            "Evictions refused: minAvailable 100% leaves "
            "disruptionsAllowed at zero and the drain "
            "retries without progress",
            "Node-pool upgrade stalled with one node's "
            "capacity cordoned off",
            "Rollout and autoscaling pods pending while "
            "running checkout pods stay healthy",
        ),
    ),
    "inode-exhaustion": Scenario(
        name="inode-exhaustion",
        service="thumbnail-cache",
        title="Millions of tiny thumbnail marker files exhaust every inode on the cache volume, so creating any new file fails with ENOSPC while df still shows most bytes free",
        severity="high",
        description=(
            "The thumbnail worker writes one tiny marker "
            "file per image variant into a single spool "
            "directory, and its cleanup job only runs "
            "when the directory passes a size threshold "
            "that millions of near-empty files never "
            "reach. The volume runs out of inodes while "
            "df still shows 58% of its bytes free, so "
            "creating any new file fails with ENOSPC: "
            "new thumbnails cannot be written, uploads "
            "that need a temp file fail, and even "
            "touching a lockfile errors, while reads and "
            "appends to existing log files keep working "
            "and the disk-usage dashboard stays green "
            "because nobody alerted on df -i. This is "
            "not disk-full, where the bytes themselves "
            "are gone and freeing WAL segments restores "
            "writes — here the bytes were never the "
            "constraint and deleting a few large files "
            "frees almost no inodes; it is not "
            "connection-pool-exhaustion, where a process "
            "runs out of pooled connections or file "
            "descriptors — here every process on the "
            "host fails to create files, including a "
            "shell; and it is not memory-leak, where RAM "
            "fills and the OOM killer fires — here "
            "memory is healthy and the filesystem "
            "metadata table is what filled. The team "
            "must not rm -rf the spool directory in "
            "place, because unlinking millions of files "
            "from one huge directory can stall on "
            "directory locks and delete markers for "
            "in-flight work; instead stop the marker "
            "writer, rename the spool directory aside "
            "so new work starts in a fresh one, delete "
            "the renamed tree in throttled batches, and "
            "fix the cause — pack markers into a single "
            "manifest store, expire by file count and "
            "age rather than bytes, shard any remaining "
            "spool by prefix, and alert on inode use "
            "alongside byte use. The primary acks in "
            "3m, on time against the standard policy's "
            "5m window, then renames and drains the "
            "spool while the impact grows from new-file "
            "creation failing to uploads failing to "
            "every service on the host unable to create "
            "temp or lock files. The fix is only real "
            "once a probe in every region creates, "
            "reads back and deletes a new thumbnail "
            "marker and confirms inode use is back "
            "below threshold with cleanup keeping pace "
            "— the check takes 4m in us-east, 7m in "
            "us-west and 12m in eu-west, where the "
            "backlog of tiny files is largest and "
            "sampling the renamed tree to confirm the "
            "batched deletion is keeping up takes "
            "longest."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=28,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to create, read back and delete a new
        # thumbnail marker, then confirm inode use is below
        # threshold and cleanup is keeping pace — 4m in
        # us-east, 7m in us-west and 12m in eu-west, where
        # the tiny-file backlog is largest. The total is
        # 23m, 14m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "Run df -i before trusting df: ENOSPC with "
            "bytes free means inodes, and millions of "
            "tiny files can exhaust them while the "
            "disk-usage dashboard stays green.",
            "Do not rm -rf the spool in place; stop the "
            "marker writer, rename the directory aside "
            "so new work starts fresh, then delete the "
            "renamed tree in throttled batches.",
            "Pack markers into one manifest store, "
            "expire by count and age not bytes, alert "
            "on inode use, then prove it per region — "
            "a probe creates, reads and deletes a new "
            "marker with inode use below threshold; "
            "eu-west's backlog is largest.",
        ),
        impact_stages=(
            "New-file creation fails with ENOSPC while "
            "df shows 58% of bytes free and df -i is "
            "at 100%",
            "Uploads needing temp files fail and new "
            "thumbnails cannot be written",
            "Every service on the host fails to create "
            "temp or lock files while reads and log "
            "appends keep working",
        ),
    ),
    "log-rotation-failure": Scenario(
        name="log-rotation-failure",
        service="checkout-api",
        title="Log rotation renames checkout-api's log but the process never reopens it, so it keeps writing to a deleted inode while the new log stays empty and the disk fills invisibly",
        severity="high",
        description=(
            "A hardening change rewrites checkout-api's "
            "logrotate rule from copytruncate to the "
            "rename-and-create pattern, but drops the "
            "postrotate hook that signalled the process "
            "to reopen its log file. At midnight "
            "logrotate renames app.log, creates a fresh "
            "empty one, and on the next cycle compresses "
            "and deletes the renamed file — while "
            "checkout-api still holds the old inode open "
            "and keeps writing every request line into "
            "it. The new app.log stays empty, so the log "
            "shipper tails nothing and dashboards go "
            "quiet as if traffic stopped, while the "
            "deleted-but-open inode grows without bound: "
            "df climbs toward full but du cannot find "
            "the bytes, because no directory entry "
            "points at them any more. This is not "
            "disk-full, where WAL segments visibly "
            "consume the bytes and freeing them restores "
            "writes — here the space is held by an "
            "unlinked file only the process can release; "
            "it is not inode-exhaustion, where millions "
            "of tiny files exhaust metadata while bytes "
            "stay free — here one huge deleted file "
            "consumes the bytes; and it is not "
            "observability-outage, where the pipeline "
            "itself is down — here the shipper is healthy "
            "and faithfully tailing an empty file while "
            "the real lines go to an inode nobody can "
            "see. The team must not truncate or delete "
            "files blindly or kill -9 the process to "
            "free space, because that drops in-flight "
            "checkouts and destroys the only copy of the "
            "missing logs; instead confirm with lsof +L1 "
            "and /proc/<pid>/fd which deleted inode each "
            "instance holds, copy it out through the fd "
            "if the logs are needed, signal a graceful "
            "reopen (or rolling-restart one instance at "
            "a time where no reopen signal exists), "
            "restore a correct postrotate hook or "
            "copytruncate, and alert on deleted-open "
            "bytes, df-versus-du divergence and log "
            "freshness, not just disk percent. The "
            "primary acks in 4m, on time against the "
            "standard policy's 5m window, then reopens "
            "logs instance by instance while the impact "
            "grows from an empty new log and silent "
            "dashboards to df climbing with no visible "
            "file to blame to writes failing as the "
            "volume fills. The fix is only real once a "
            "forced rotation in every region proves both "
            "halves — new request lines land in the fresh "
            "app.log and reach the shipper, and "
            "deleted-open bytes fall to zero with df and "
            "du agreeing again — the check takes 3m in "
            "us-east, 6m in us-west and 10m in eu-west, "
            "where the deleted-open backlog is largest "
            "and draining instances one at a time takes "
            "longest."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=26,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a forced rotation has to prove new lines land in the
        # fresh app.log and reach the shipper while
        # deleted-open bytes fall to zero — 3m in us-east, 6m
        # in us-west and 10m in eu-west, where the
        # deleted-open backlog is largest. The total is 19m,
        # 10m more than the 3m default.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 10,
        },
        hints=(
            "When df climbs but du cannot find the "
            "bytes, run lsof +L1: a deleted-but-open "
            "log inode is invisible to directory "
            "listings and only the holding process "
            "can release it.",
            "Do not kill -9 or truncate blindly to "
            "free space; copy the deleted inode out "
            "through /proc/<pid>/fd if the logs "
            "matter, then signal a graceful reopen "
            "or rolling-restart one instance at a "
            "time.",
            "Restore the postrotate reopen hook or "
            "copytruncate, alert on deleted-open "
            "bytes and log freshness, then prove it "
            "per region — a forced rotation puts new "
            "lines in the fresh log, the shipper "
            "ingests them, and df and du agree; "
            "eu-west's backlog is largest.",
        ),
        impact_stages=(
            "Rotation renames the log but checkout-api "
            "keeps writing to the deleted inode; the "
            "new app.log stays empty and dashboards "
            "go quiet",
            "df climbs toward full while du cannot "
            "find the bytes held by the unlinked file",
            "Writes start failing as the volume fills, "
            "with the only copy of recent logs inside "
            "a deleted inode",
        ),
    ),
    "connection-drain-failure": Scenario(
        name="connection-drain-failure",
        service="checkout-api",
        title="Rolling deploys reset in-flight checkouts because terminating checkout-api instances exit on SIGTERM without draining established keep-alive connections",
        severity="high",
        description=(
            "A platform change shortens checkout-api's "
            "termination grace period and removes the "
            "preStop delay to make rolling deploys "
            "faster, while the server itself still "
            "exits immediately on SIGTERM: it never "
            "stops accepting new work first, never "
            "sends Connection: close or an HTTP/2 "
            "GOAWAY, and never waits for requests "
            "already running on established keep-alive "
            "connections. Endpoint removal only steers "
            "new connections to fresh instances, so "
            "every rollout wave and every scale-in "
            "resets the checkouts pinned to the old "
            "instances mid-request, even though the "
            "new version is healthy. This is not "
            "kubernetes-pdb-stuck-drain, where eviction "
            "is refused and pods keep serving — here "
            "eviction succeeds too abruptly and "
            "traffic is dropped; it is not "
            "load-balancer-ingress-outage, where new "
            "traffic is routed to a dead pool — here "
            "new connections land on healthy instances "
            "and only established connections to "
            "terminating ones reset; and it is not "
            "deploy-regression, where the new code "
            "errors continuously — here error spikes "
            "line up exactly with termination "
            "timestamps and a rollback would drop "
            "in-flight work the same way. The team "
            "must not simply raise the grace period "
            "and hope, because a process that exits "
            "on SIGTERM ignores it, nor force-delete "
            "stuck instances to finish the rollout; "
            "instead pause rollouts and scale-in, "
            "restore a preStop delay long enough for "
            "endpoint removal to propagate, make "
            "shutdown stop accepting, signal close on "
            "existing connections and drain in-flight "
            "requests within a grace period longer "
            "than the drain, and alert on resets "
            "correlated with terminations. The "
            "primary acks in 4m, on time against the "
            "standard policy's 5m window, then pauses "
            "the rollout while the impact grows from "
            "resets at each wave to client retries "
            "amplifying load and leaving some orders "
            "in an unknown state to deploys and "
            "scale-in frozen because no instance can "
            "be retired safely. The fix is only real "
            "once a canary drain in every region "
            "proves all three halves — a long "
            "in-flight request on an established "
            "connection completes, no new request is "
            "routed to the draining instance, and "
            "the connection then closes cleanly with "
            "no resets in the load balancer logs — "
            "the check takes 3m in us-east, 7m in "
            "us-west and 12m in eu-west, where the "
            "fleet is largest and the longest-lived "
            "connections take longest to drain."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=22,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a canary drain has to prove an in-flight request on
        # an established connection completes, no new request
        # routes to the draining instance, and the connection
        # closes cleanly with no resets — 3m in us-east, 7m
        # in us-west and 12m in eu-west, where the fleet is
        # largest. The total is 22m, 13m more than the 3m
        # default.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If 502s and resets line up exactly with "
            "instance termination timestamps while new "
            "instances stay healthy, suspect draining, "
            "not the new code: endpoint removal only "
            "steers new connections.",
            "Do not just raise the grace period for a "
            "process that exits on SIGTERM, and do not "
            "force-delete instances to finish a "
            "rollout; pause rollouts and scale-in "
            "until shutdown actually drains.",
            "Restore the preStop propagation delay, "
            "stop accepting, send Connection: close "
            "or GOAWAY and drain in-flight requests, "
            "then prove it per region with a canary "
            "drain — in-flight completes, no new "
            "requests route there, zero resets; "
            "eu-west's fleet is largest.",
        ),
        impact_stages=(
            "Each rollout wave resets checkouts on "
            "established connections to terminating "
            "instances while fresh instances serve "
            "new requests normally",
            "Client retries amplify load and some "
            "orders are left in an unknown state "
            "after their connection reset mid-request",
            "Deploys and scale-in are frozen because "
            "no instance can be retired without "
            "dropping in-flight checkouts",
        ),
    ),
    "thread-pool-starvation": Scenario(
        name="thread-pool-starvation",
        service="checkout-api",
        title="A slow address-verification vendor pins every checkout-api request thread, so even cheap endpoints queue behind blocked workers while CPU and the database stay idle",
        severity="high",
        description=(
            "A deploy moves checkout-api's "
            "address-verification call inline onto the "
            "same bounded request thread pool that "
            "serves every other endpoint, with no "
            "separate bulkhead, an effectively "
            "unbounded queue in front of the pool and "
            "a 30s client timeout on the vendor. When "
            "the vendor's latency climbs from 200ms "
            "to 20s without erroring, each checkout "
            "holds a worker thread for the whole "
            "wait, the pool pins at its maximum, and "
            "new requests — including cart reads and "
            "other endpoints that never call the "
            "vendor — sit in the queue until their "
            "own deadlines expire, while CPU is low, "
            "the database connection pool is mostly "
            "idle and the autoscaler, watching CPU, "
            "sees nothing to scale. This is not "
            "connection-pool-exhaustion, where threads "
            "wait for a database connection and the "
            "pool is the scarce resource — here "
            "database connections sit idle and the "
            "scarce resource is worker threads blocked "
            "on a socket; it is not latency-spike, "
            "where requests are slow but still "
            "progress through the service — here "
            "concurrency collapses, queue wait "
            "dominates service time and throughput "
            "falls toward zero at low CPU; and it is "
            "not db-lock-contention, where writes "
            "queue behind one lock while reads stay "
            "fast — here every endpoint sharing the "
            "pool stalls together, including ones "
            "that never touch the database, and lock "
            "metrics are clean. The team must not "
            "simply enlarge the thread pool, because "
            "more threads only pile more concurrent "
            "calls onto the slow vendor and deepen "
            "the queue behind them, nor restart the "
            "whole fleet at once and replay the "
            "queued backlog into fresh pools; instead "
            "trip the circuit breaker on the vendor "
            "call and fall back to accepting the "
            "address unverified for later review, "
            "shed non-critical traffic, then give "
            "the vendor call its own small bulkhead "
            "pool with a bounded queue, a short "
            "timeout inside the request deadline and "
            "a concurrency limit, and alert on active "
            "threads pinned at maximum, queue depth "
            "and queue wait, not just CPU and error "
            "rate. The primary acks in 4m, on time "
            "against the standard policy's 5m window, "
            "then trips the breaker while the impact "
            "grows from checkouts queueing behind "
            "blocked threads to every endpoint on the "
            "shared pool timing out to client retries "
            "refilling the queue faster than the "
            "vendor lets threads go. The fix is only "
            "real once a saturation probe in every "
            "region proves both halves — with the "
            "vendor artificially delayed, a canary "
            "checkout still completes through the "
            "fallback and a cheap cart read answers "
            "inside its deadline, while active "
            "request threads stay below the pool "
            "maximum and the request queue drains to "
            "zero — the check takes 3m in us-east, "
            "6m in us-west and 11m in eu-west, where "
            "the vendor endpoint is slowest and the "
            "queued backlog takes longest to drain."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a saturation probe with the vendor artificially
        # delayed has to prove a canary checkout completes
        # through the fallback and a cheap cart read answers
        # inside its deadline while active threads stay below
        # the pool maximum and the queue drains to zero — 3m
        # in us-east, 6m in us-west and 11m in eu-west, where
        # the vendor endpoint is slowest and the queued
        # backlog largest. The total is 20m, 11m more than
        # the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 6, "eu-west": 11,
        },
        hints=(
            "If throughput collapses at low CPU with "
            "active threads pinned at the pool "
            "maximum and queue wait dominating, "
            "suspect blocked workers, not load: "
            "check thread dumps for threads parked "
            "on the same downstream socket.",
            "Do not just enlarge the thread pool — "
            "more threads pile more calls onto the "
            "slow dependency; trip its circuit "
            "breaker, fall back, and shed "
            "non-critical traffic first.",
            "Give the slow call its own bulkhead "
            "pool with a bounded queue, a short "
            "timeout and a concurrency limit, alert "
            "on queue depth and wait, then prove it "
            "per region with the vendor delayed — "
            "checkout completes via fallback, cheap "
            "endpoints answer, queue drains to "
            "zero; eu-west is slowest.",
        ),
        impact_stages=(
            "Checkouts queue behind worker threads "
            "blocked on the slow address-verification "
            "vendor while CPU and the database stay "
            "idle",
            "Every endpoint sharing the request pool, "
            "including cart reads that never call "
            "the vendor, times out waiting for a "
            "free thread",
            "Client retries refill the unbounded "
            "request queue faster than the vendor "
            "releases threads, so the backlog grows "
            "even as arrivals are shed",
        ),
    ),
    "file-descriptor-exhaustion": Scenario(
        name="file-descriptor-exhaustion",
        service="checkout-api",
        title="A leaked socket on checkout-api's error path exhausts its file-descriptor limit, so accept() and every new file or connection fail with EMFILE while CPU, memory and disk stay healthy",
        severity="high",
        description=(
            "A deploy adds a per-checkout audit "
            "export that opens a fresh upstream "
            "socket for every order and only closes "
            "it on the success path; when the audit "
            "endpoint returns an error or times "
            "out, the exception path returns "
            "without closing, so each failed export "
            "leaks one descriptor into CLOSE_WAIT. "
            "Over hours the process walks up to its "
            "RLIMIT_NOFILE of 1024 and then every "
            "operation that needs a descriptor "
            "fails at once with EMFILE, 'Too many "
            "open files': accept() cannot take new "
            "connections, new database and cache "
            "connections cannot open, DNS lookups "
            "and log writes fail, and health "
            "checks that open a fresh connection "
            "flap — while CPU and memory are low, "
            "the disk and its inodes are mostly "
            "free, established connections keep "
            "working and other processes on the "
            "same host are unaffected, so host "
            "dashboards stay green and only the "
            "process's open-descriptor count, "
            "climbing toward the limit in "
            "/proc/<pid>/fd and lsof, tells the "
            "story. This is not "
            "thread-pool-starvation, where worker "
            "threads pin blocked on a slow "
            "dependency and requests queue behind "
            "them — here threads are idle and free "
            "but cannot accept or open anything; "
            "it is not connection-pool-exhaustion, "
            "where threads wait for one of a "
            "bounded set of pooled database "
            "connections while the process can "
            "still open files and sockets — here "
            "the database pool has idle "
            "connections and the scarce resource "
            "is the process-wide descriptor table "
            "itself, so even a log file cannot "
            "open; and it is not "
            "inode-exhaustion, where the "
            "filesystem runs out of inodes and "
            "every process on the host fails to "
            "create files with ENOSPC — here "
            "inodes and bytes are plentiful, other "
            "processes create files fine, and only "
            "this process has hit its own "
            "per-process limit. The team must not "
            "simply raise RLIMIT_NOFILE and move "
            "on, because a leak refills any limit "
            "and the bigger table only buys a "
            "later, larger outage, nor restart "
            "the whole fleet at once and drop "
            "every established connection; "
            "instead roll the fleet one instance "
            "at a time to recycle descriptors, "
            "close the socket on every path with "
            "a context manager or finally block, "
            "reuse a pooled connection with "
            "timeouts instead of opening one per "
            "order, and alert on open descriptors "
            "as a percentage of the limit and on "
            "CLOSE_WAIT count, not just CPU, "
            "memory and disk. The primary acks in "
            "4m, on time against the standard "
            "policy's 5m window, then rolls the "
            "fleet while the impact grows from "
            "audit exports failing and descriptors "
            "leaking to accept() failing with "
            "EMFILE to health checks flapping and "
            "the load balancer draining instances "
            "that then leak again on return. The "
            "fix is only real once a probe in "
            "every region proves both halves — a "
            "canary checkout completes, a forced "
            "audit-endpoint error is driven "
            "repeatedly and the process's open-"
            "descriptor and CLOSE_WAIT counts "
            "return to baseline instead of "
            "climbing, and a fresh connection and "
            "a new log file both open with no "
            "EMFILE — the check takes 4m in "
            "us-east, 7m in us-west and 12m in "
            "eu-west, where the audit endpoint "
            "errors most and the leaked-socket "
            "backlog is largest."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=22,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to complete a canary checkout, drive the
        # audit endpoint's error path repeatedly and watch the
        # open-descriptor and CLOSE_WAIT counts return to
        # baseline, and open a fresh connection and log file
        # with no EMFILE — 4m in us-east, 7m in us-west and
        # 12m in eu-west, where the audit endpoint errors most
        # and the leaked-socket backlog is largest. The total
        # is 23m, 14m more than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If accept() and file opens fail with "
            "EMFILE at low CPU and memory while "
            "other processes are fine, check the "
            "process, not the host: count "
            "/proc/<pid>/fd against RLIMIT_NOFILE "
            "and look in lsof for sockets stuck "
            "in CLOSE_WAIT.",
            "Do not just raise the descriptor "
            "limit — a leak refills any limit; "
            "roll instances one at a time to "
            "recycle descriptors, then close on "
            "every path, especially the error "
            "and timeout paths.",
            "Reuse a pooled connection with "
            "timeouts, alert on descriptors as a "
            "percentage of the limit and on "
            "CLOSE_WAIT, then prove it per region "
            "by forcing the error path repeatedly "
            "— counts return to baseline and new "
            "connections and files open; eu-west "
            "is slowest.",
        ),
        impact_stages=(
            "Audit exports error and leak one "
            "socket each into CLOSE_WAIT, so "
            "checkout-api's open-descriptor count "
            "climbs steadily toward its limit "
            "while host dashboards stay green",
            "The process hits RLIMIT_NOFILE and "
            "accept(), new database connections, "
            "DNS lookups and log writes all fail "
            "with EMFILE while established "
            "connections keep working",
            "Health checks that open fresh "
            "connections flap, the load balancer "
            "drains instances, and returned "
            "instances leak again until the "
            "error path is fixed",
        ),
    ),
    "ephemeral-port-exhaustion": Scenario(
        name="ephemeral-port-exhaustion",
        service="checkout-egress",
        title="Disabling keep-alive makes every checkout open a fresh connection through one NAT gateway to a single inventory endpoint, exhausting its ephemeral ports so new outbound connections fail with EADDRNOTAVAIL while inbound traffic and other destinations stay healthy",
        severity="high",
        description=(
            "A deploy turns off HTTP keep-alive "
            "and builds a fresh client for every "
            "inventory check, so each checkout "
            "opens a brand-new TCP connection "
            "instead of reusing a pooled one. "
            "Every instance in the region egresses "
            "through a single NAT gateway with "
            "one public IP, and the inventory "
            "vendor answers on a single IP at "
            "port 443, so every connection shares "
            "the same destination tuple and the "
            "gateway has only its 65536 ephemeral "
            "source ports to hand out for that "
            "tuple. At a peak of roughly 600 new "
            "connections a second, with each "
            "closed mapping held for about 120s "
            "before its port can be reused, the "
            "gateway needs more ports than exist: "
            "new connections start failing with "
            "EADDRNOTAVAIL, 'Cannot assign "
            "requested address', and NAT "
            "port-allocation errors climb, while "
            "inbound traffic, established "
            "connections, connections to every "
            "other destination, CPU, memory and "
            "the vendor itself all stay healthy — "
            "the vendor simply sees its inbound "
            "traffic fall away, and each client "
            "retry opens yet another connection "
            "attempt against the same exhausted "
            "tuple. This is not "
            "file-descriptor-exhaustion, where a "
            "process leaks descriptors to its "
            "RLIMIT_NOFILE and accept() and file "
            "opens fail with EMFILE — here "
            "sockets are closed properly, "
            "descriptor counts are low, accept() "
            "and files work fine, and the scarce "
            "resource is source-port space for "
            "one destination tuple at the NAT "
            "gateway; it is not "
            "connection-pool-exhaustion, where "
            "threads queue waiting for one of a "
            "bounded set of pooled database "
            "connections — here there is no pool "
            "to wait for, threads are free, and "
            "the kernel and gateway cannot assign "
            "a source port at all; and it is not "
            "connection-drain-failure, where "
            "terminating instances reset "
            "established keep-alive connections "
            "mid-request — here established "
            "connections survive untouched and "
            "only creating new outbound "
            "connections to the one vendor "
            "endpoint fails. The team must not "
            "simply widen the host ephemeral "
            "range or shorten TIME_WAIT and move "
            "on, because the bottleneck is the "
            "single NAT IP's port space per "
            "destination, nor restart the fleet "
            "or replace the gateway and drop "
            "every established mapping only for "
            "the same connection churn to refill "
            "it; instead restore keep-alive with "
            "a pooled client and a bounded "
            "connection count, add NAT gateway "
            "IPs (one gateway per availability "
            "zone) to spread source addresses, "
            "spread traffic across the vendor's "
            "endpoint addresses where it offers "
            "more than one, back retries off "
            "with jitter behind a circuit "
            "breaker, and alert on NAT "
            "port-allocation errors, active "
            "mappings per destination and new "
            "connections per second, not just "
            "CPU and error rate. The primary "
            "acks in 3m, on time against the "
            "standard policy's 5m window, then "
            "rolls the keep-alive fix while the "
            "impact grows from intermittent "
            "EADDRNOTAVAIL on inventory checks "
            "to every new connection to the "
            "vendor failing to retries "
            "multiplying connection attempts "
            "against the exhausted tuple. The "
            "fix is only real once a probe in "
            "every region proves both halves — a "
            "canary checkout completes, a "
            "sustained peak-rate run of "
            "inventory checks reuses pooled "
            "connections instead of opening one "
            "per check, the gateway's active "
            "mappings for the vendor tuple fall "
            "back to baseline, and fresh "
            "connections to the vendor and to "
            "another destination both succeed "
            "with no EADDRNOTAVAIL or "
            "port-allocation errors — the check "
            "takes 5m in us-east, 8m in us-west "
            "and 13m in eu-west, where checkout "
            "volume through the single gateway "
            "is highest and the held-mapping "
            "backlog takes longest to age out."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to complete a canary checkout, sustain
        # peak-rate inventory checks and watch pooled
        # connections get reused while the gateway's active
        # mappings for the vendor tuple fall to baseline, and
        # open fresh connections to the vendor and another
        # destination with no EADDRNOTAVAIL — 5m in us-east,
        # 8m in us-west and 13m in eu-west, where checkout
        # volume through the single gateway is highest and
        # the held-mapping backlog largest. The total is 26m,
        # 17m more than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If new outbound connections to one "
            "destination fail with EADDRNOTAVAIL "
            "while inbound, established "
            "connections and other destinations "
            "are fine, suspect source ports, not "
            "the downstream: check NAT "
            "port-allocation errors, active "
            "mappings per destination tuple and "
            "new connections per second.",
            "Do not just widen the ephemeral "
            "range or shorten TIME_WAIT — the "
            "bottleneck is one NAT IP's port "
            "space per destination; restore "
            "keep-alive and connection pooling "
            "so checkouts stop opening a "
            "connection each, and back retries "
            "off with jitter.",
            "Add NAT gateway IPs, one per "
            "availability zone, spread vendor "
            "endpoint addresses, alert on "
            "port-allocation errors and mappings "
            "per destination, then prove it per "
            "region at peak rate — pooled "
            "connections are reused, mappings "
            "fall to baseline and fresh "
            "connections succeed; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "Inventory checks intermittently "
            "fail with EADDRNOTAVAIL as the NAT "
            "gateway's ephemeral ports for the "
            "vendor's single endpoint run out, "
            "while inbound traffic and other "
            "destinations stay healthy",
            "Every new connection to the vendor "
            "fails to get a source port, so "
            "checkouts cannot confirm inventory "
            "even though the vendor is up and "
            "established connections keep "
            "working",
            "Client retries multiply fresh "
            "connection attempts against the "
            "same exhausted destination tuple, "
            "keeping the gateway's port space "
            "saturated after peak volume passes",
        ),
    ),
    "dns-cache-poisoning": Scenario(
        name="dns-cache-poisoning",
        service="checkout-dns-resolver",
        title="Forged replies poison checkout's recursive resolver cache with an attacker address for the payment processor's hostname, so DNS answers successfully but wrongly and payment calls fail TLS validation while authoritative DNS stays correct",
        severity="critical",
        description=(
            "An attacker floods the checkout fleet's "
            "recursive resolver with forged replies for "
            "the payment processor's hostname while a "
            "legitimate lookup is outstanding. The "
            "resolver was rebuilt without DNSSEC "
            "validation, source-port randomisation or "
            "0x20 case randomisation, and it accepts "
            "out-of-bailiwick glue, so one forged reply "
            "wins the race: a poisoned A record "
            "pointing at an attacker-controlled address "
            "is cached with a 24-hour TTL. DNS now "
            "answers quickly and successfully, but "
            "wrongly — checkout's payment calls land on "
            "a lookalike server, TLS certificate "
            "validation fails for most calls, and any "
            "client that skips verification would send "
            "payment traffic to the attacker, while the "
            "authoritative zone, the processor itself "
            "and every other hostname stay healthy and "
            "a query sent straight to the authoritative "
            "servers returns the correct address. This "
            "is not dns-outage, where lookups fail with "
            "SERVFAIL or time out and failing over to a "
            "backup provider restores resolution — here "
            "resolution succeeds and failover changes "
            "nothing until the poisoned cache entry is "
            "purged; it is not "
            "dns-stale-record-migration, where the "
            "cached answer was once correct and merely "
            "outlived a migration on its long TTL — "
            "here the answer was never correct and was "
            "planted by a third party; it is not "
            "dnssec-signature-expiry, where validating "
            "resolvers reject a zone whose signatures "
            "lapsed — here nobody validates at all, "
            "which is exactly why the forgery is "
            "believed; it is not cache-poisoning, where "
            "application cache entries collide across "
            "stores and shoppers see another store's "
            "prices — here no application cache is "
            "involved and the poison sits in the "
            "resolver, below every application; and it "
            "is not bgp-route-leak, where DNS answers "
            "correctly and routing pulls traffic to the "
            "wrong point of presence — here routing is "
            "fine and the address itself is a lie. The "
            "team must not simply restart checkout or "
            "wait for the TTL, because the poisoned "
            "entry survives restarts of everything "
            "except the resolver and has 24 hours to "
            "run, nor flush the cache and declare "
            "victory while the resolver still accepts "
            "forged replies, because the attacker can "
            "re-poison it on the next lookup; instead "
            "purge the poisoned entry from every "
            "resolver, block the attacker address at "
            "egress, turn DNSSEC validation back on, "
            "restore source-port and 0x20 "
            "randomisation, reject out-of-bailiwick "
            "glue, pin or allowlist the processor's "
            "address range as a stopgap, audit whether "
            "any payment call completed against the "
            "attacker address, and alert on resolver "
            "answers that disagree with the "
            "authoritative zone. The primary acks in "
            "4m, on time against the standard policy's "
            "5m window, then purges and hardens the "
            "resolvers while the impact grows from "
            "intermittent TLS failures on payment calls "
            "to every payment call resolving to the "
            "attacker to retries and re-poisoning "
            "attempts keeping the bad answer alive. The "
            "fix is only real once a probe in every "
            "region proves both halves — the resolver's "
            "answer matches the authoritative answer, a "
            "canary payment call completes with the "
            "processor's real certificate, and a "
            "deliberately forged reply is rejected "
            "instead of cached — the check takes 4m in "
            "us-east, 7m in us-west and 12m in eu-west, "
            "where the resolver fleet is largest and "
            "the poisoned entry was replicated to the "
            "most caches."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=28,
        resolve_delay_min=16,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to compare the resolver's answer with
        # the authoritative answer, complete a canary payment
        # call against the processor's real certificate, and
        # confirm a forged reply is rejected instead of
        # cached — 4m in us-east, 7m in us-west and 12m in
        # eu-west, where the resolver fleet is largest and
        # the poisoned entry reached the most caches. The
        # total is 23m, 14m more than the 9m default-cost
        # total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(

            "If DNS answers fast and successfully but "
            "TLS validation fails and the address "
            "disagrees with a direct authoritative "
            "query, suspect a poisoned resolver cache, "
            "not an outage: compare resolver and "
            "authoritative answers and check the cached "
            "TTL.",
            "Do not just flush the cache or restart "
            "checkout — the entry has a 24-hour TTL and "
            "an unhardened resolver can be re-poisoned "
            "on the next lookup; purge every resolver, "
            "block the attacker address, and restore "
            "DNSSEC validation, source-port and 0x20 "
            "randomisation and bailiwick checking.",
            "Audit whether any payment call completed "
            "against the attacker address, alert on "
            "resolver answers that disagree with the "
            "authoritative zone, then prove it per "
            "region — resolver matches authoritative, a "
            "canary payment call sees the real "
            "certificate and a forged reply is "
            "rejected; eu-west is slowest.",
        ),
        impact_stages=(

            "Payment calls intermittently fail TLS "
            "validation as checkout's resolver starts "
            "returning a poisoned address for the "
            "processor's hostname, while authoritative "
            "DNS stays correct",
            "Every payment call resolves to the "
            "attacker-controlled address cached with a "
            "24-hour TTL, so checkout cannot reach the "
            "real processor even though DNS answers "
            "successfully",
            "Retries keep hitting the poisoned entry "
            "and the attacker re-poisons any resolver "
            "that is flushed without hardening, keeping "
            "the bad answer alive",
        ),
    ),
    "tls-session-ticket-key-staleness": Scenario(
        name="tls-session-ticket-key-staleness",
        service="checkout-edge-tls",
        title="TLS session ticket key rotation silently failed ninety days ago, so every checkout edge node still encrypts resumption tickets with one stale shared key that a retired node's image may have exposed, while certificates and handshakes stay healthy",
        severity="high",
        description=(
            "The job that rotates the checkout edge fleet's TLS "
            "session ticket encryption key (STEK) has silently "
            "failed since a config migration ninety days ago, so "
            "every edge node in every region still encrypts "
            "session tickets with the same long-lived key, and a "
            "disk image from a retired edge node turning up in a "
            "broadly readable backup bucket means that key can no "
            "longer be assumed secret. Nothing looks broken: the "
            "leaf certificate is valid, full handshakes succeed, "
            "and session resumption works seamlessly — that is "
            "the problem, because anyone holding the stale key "
            "can decrypt captured tickets, recover the resumption "
            "secrets inside them and decrypt recorded resumed "
            "sessions, so resumption has quietly lost forward "
            "secrecy for ninety days of traffic. This is not "
            "cert-expiry, where the leaf certificate lapses and "
            "handshakes fail loudly for everyone — here the "
            "certificate is fine and no handshake fails; it is "
            "not key-rotation, where a KMS key is retired before "
            "it propagates and saved-card decryption breaks — "
            "here the failure is the exact opposite, the old key "
            "was never retired and nothing broke; it is not "
            "mtls-ca-bundle-lag, where a stale CA bundle makes "
            "service-to-service handshakes fail — here a stale "
            "ticket-encryption key on the public edge makes "
            "handshakes succeed too well; and it is not "
            "session-store-outage, where users are logged out en "
            "masse — here sessions resume without a hiccup, which "
            "is precisely what has to stop until the key is "
            "replaced. The team must not simply restart or "
            "redeploy the edge fleet, because every node reloads "
            "the same stale key, nor rotate the leaf certificate "
            "and declare victory, because tickets are encrypted "
            "with the STEK, not the certificate, nor leave the "
            "old key in the decrypt set for a graceful overlap "
            "once it may have been exposed; instead generate a "
            "fresh STEK, distribute it as the only current key, "
            "remove the stale key from every node's decrypt set "
            "so all outstanding tickets are invalidated and "
            "clients fall back to full handshakes, purge the old "
            "key from images, backups and config, audit who could "
            "read the retired image, restore frequent automatic "
            "rotation with short-lived overlapping keys and a "
            "short ticket lifetime, and alert on key age and on "
            "any node still reporting an old key id. The primary "
            "acks in 3m, on time against the standard policy's 5m "
            "window, then rotates and invalidates while the "
            "impact grows from an audit finding a ninety-day-old "
            "shared key to a possibly exposed key that can "
            "decrypt recorded resumed sessions to a forced "
            "full-handshake surge as every outstanding ticket is "
            "rejected at once. The fix is only real once a probe "
            "in every region proves both halves — a ticket issued "
            "under the stale key is rejected and falls back to a "
            "full handshake, a fresh ticket resumes on a "
            "different node, and no node still reports the old "
            "key id — the check takes 4m in us-east, 8m in "
            "us-west and 13m in eu-west, where the edge fleet is "
            "largest and the retired image's backups have to be "
            "swept from the most buckets."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show a ticket issued under the stale
        # key is rejected and falls back to a full handshake,
        # a fresh ticket resumes on a different node, and no
        # node still reports the old key id — 4m in us-east,
        # 8m in us-west and 13m in eu-west, where the edge
        # fleet is largest and the retired image's backups
        # span the most buckets. The total is 25m, 16m more
        # than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 13,
        },
        hints=(

            "If resumption works perfectly but the session ticket "
            "key id has not changed in weeks and a retired node's "
            "image may have exposed it, suspect STEK staleness, "
            "not a certificate problem: check key age, key id per "
            "node and when rotation last succeeded.",
            "Do not just restart the fleet or rotate the leaf "
            "certificate — nodes reload the same stale STEK and "
            "tickets are encrypted with it, not the cert; "
            "generate a fresh key and remove the old one from "
            "every decrypt set so outstanding tickets die, even "
            "though clients fall back to full handshakes.",
            "Purge the old key from images, backups and config, "
            "audit access to the retired image, restore frequent "
            "rotation with short ticket lifetimes and key-age "
            "alerts, then prove it per region — old tickets "
            "rejected, fresh tickets resume cross-node, no node "
            "reports the old key id; eu-west is slowest.",
        ),
        impact_stages=(

            "An audit finds every checkout edge node still "
            "encrypting TLS session tickets with the same "
            "ninety-day-old key, while certificates and "
            "handshakes stay healthy",
            "A retired edge node's disk image in a broadly "
            "readable backup bucket means the stale key may be "
            "exposed, so captured tickets could be decrypted and "
            "recorded resumed sessions read",
            "Invalidating the stale key rejects every outstanding "
            "ticket at once, and clients fall back to full "
            "handshakes in a surge the edge fleet has to absorb",
        ),
    ),
    "tls-client-hello-fingerprint-block": Scenario(
        name="tls-client-hello-fingerprint-block",
        service="checkout-edge",
        title="A bot-defense rule hard-blocks one TLS ClientHello fingerprint that the updated checkout app now shares with a credential-stuffing tool, so legitimate app users are reset during the handshake before any HTTP request exists, while desktop browsers and synthetic checks stay healthy",
        severity="critical",
        description=(
            "Security adds a hard block at the checkout edge for "
            "the JA3/JA4 ClientHello fingerprint of a "
            "credential-stuffing tool, and it works — until the "
            "checkout mobile app ships a TLS library update whose "
            "default cipher, extension and supported-group lists "
            "produce the same fingerprint, because a fingerprint "
            "describes a TLS stack's defaults, not an identity, "
            "and unrelated clients built on the same stack "
            "collide. Now every updated app user is reset during "
            "the TLS handshake, before any HTTP request, header, "
            "cookie or WAF rule exists to inspect, so the WAF and "
            "application logs simply show app traffic vanishing "
            "while desktop browsers, whose fingerprints differ, "
            "check out normally and the synthetic checks, which "
            "run a desktop browser fingerprint, stay green. "
            "This is not waf-rules-block, where a WAF rule "
            "rejects legitimate HTTP requests that reached the "
            "edge and are visible in its logs — here no request "
            "ever exists to allowlist; it is not cert-expiry, "
            "where the leaf certificate lapses and every client "
            "fails validation — here the certificate is valid "
            "and only one fingerprint is refused; it is not "
            "mtls-ca-bundle-lag, where service-to-service "
            "handshakes fail on a stale trust bundle — here "
            "public app handshakes fail on a deliberate block; "
            "and it is not tls-session-ticket-key-staleness, "
            "where handshakes succeed too well — here they are "
            "killed too early. The team must not add a WAF or "
            "path exception, because blocked clients never send "
            "HTTP, nor allowlist source IPs, because app users "
            "sit behind carrier NAT shared with the bots, nor "
            "disable bot defense entirely and reopen credential "
            "stuffing; instead demote the fingerprint from a "
            "hard block to one signal in a composite decision "
            "(app attestation, account and device history, "
            "HTTP/2 and header behaviour, request velocity), "
            "challenge or step up only the sessions the other "
            "signals condemn, put new fingerprint blocks in "
            "log-only mode first with an alert on the share of "
            "known app versions they would hit, and track "
            "handshake resets by fingerprint and app version so "
            "a collision pages before users do. The primary "
            "acks in 4m, on time against the standard policy's "
            "5m window, then demotes the block while the impact "
            "grows from updated-app handshakes being reset to "
            "app checkout traffic vanishing from HTTP logs while "
            "desktop stays green to support reports clustering "
            "on the new app version as the update rolls out. "
            "The fix is only real once a probe in every region "
            "proves both halves — the updated app's fingerprint "
            "completes a handshake and a canary checkout, a "
            "known bot sample with the same fingerprint but no "
            "attestation is still challenged, and desktop "
            "checkout is unaffected — the check takes 3m in "
            "us-east, 7m in us-west and 12m in eu-west, where "
            "the app-version mix behind carrier NAT takes "
            "longest to sample representatively."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show the updated app's fingerprint
        # completes a handshake and a canary checkout, a bot
        # sample sharing it is still challenged, and desktop
        # checkout is unaffected — 3m in us-east, 7m in
        # us-west and 12m in eu-west, where the app-version
        # mix behind carrier NAT takes longest to sample.
        # The total is 22m, 13m more than the 9m
        # default-cost total.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If app traffic vanishes from HTTP logs while "
            "desktop and synthetics stay green, look below "
            "HTTP: check handshake resets by ClientHello "
            "fingerprint and app version — a blocked "
            "fingerprint leaves no request to inspect.",
            "Do not add a WAF exception or allowlist IPs — "
            "blocked clients never send HTTP and app users "
            "share carrier NAT with bots; demote the "
            "fingerprint to one signal and challenge on "
            "attestation, device and behaviour instead.",
            "Put new fingerprint blocks in log-only mode "
            "first and alert on known app versions they "
            "would hit, then prove it per region — updated "
            "app checks out, unattested bot sample still "
            "challenged, desktop unaffected; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "Updated checkout app users are reset during the "
            "TLS handshake because their new ClientHello "
            "fingerprint matches a blocked bot fingerprint",
            "App checkout traffic vanishes from HTTP and WAF "
            "logs while desktop browsers and synthetic checks "
            "stay green, hiding the failure from dashboards",
            "Support reports cluster on the new app version "
            "as the update rolls out and more legitimate "
            "users collide with the fingerprint block",
        ),
    ),
    "http2-rapid-reset-mitigation": Scenario(
        name="http2-rapid-reset-mitigation",
        service="checkout-edge",
        title="Attackers open HTTP/2 streams and immediately cancel them with RST_STREAM, so the checkout edge burns CPU allocating stream state for requests that never complete while legitimate multiplexed checkouts queue behind the churn",
        severity="critical",
        description=(
            "Attackers exploit HTTP/2 stream cancellation at "
            "the checkout edge: each connection opens streams "
            "as fast as the negotiated concurrency limit "
            "allows and immediately sends RST_STREAM for "
            "every one, so the edge repeatedly allocates "
            "stream state, decodes HPACK header blocks and "
            "schedules work for requests the client has "
            "already abandoned, then frees a slot for the "
            "next stream on the same connection. Because "
            "cancellation is a legitimate part of HTTP/2 — "
            "browsers cancel streams when shoppers navigate "
            "away or a page stops needing an asset — the "
            "traffic looks protocol-valid, request logs fill "
            "with resets instead of completed checkouts, "
            "edge CPU saturates on churn rather than on "
            "useful work, and legitimate multiplexed "
            "checkouts sharing the fleet queue behind it "
            "while the origin and database stay idle. This "
            "is not retry-storm, where our own client "
            "retries completed requests too aggressively — "
            "here hostile clients cancel before completion "
            "on purpose; it is not rate-limiter-misfire, "
            "where a limit set too low rejects legitimate "
            "requests — here the missing limit is on resets "
            "per connection, not requests per minute; it is "
            "not waf-rules-block, where a rule rejects "
            "visible HTTP requests — here each stream is "
            "individually valid and only the reset ratio "
            "condemns the connection; and it is not "
            "connection-drain-failure, where deploys reset "
            "in-flight work — here clients reset their own "
            "streams to exhaust the server. The team must "
            "not block RST_STREAM outright, because "
            "legitimate cancellation would break, nor raise "
            "the concurrent-stream limit, because that "
            "gives each connection more churn to burn, nor "
            "rate-limit by source IP alone, because the "
            "attack is distributed and shoppers share "
            "carrier NAT, nor disable HTTP/2 everywhere as "
            "the permanent answer; instead patch the edge "
            "to cap resets per connection over a sliding "
            "window and answer abusive connections with "
            "GOAWAY, lower the concurrent-stream limit "
            "while under attack, count reset ratio and "
            "stream churn per connection as first-class "
            "signals, shed connections whose completed-to-"
            "reset ratio collapses, and protect capacity "
            "for connections that finish requests. The "
            "primary acks in 3m, on time against the "
            "standard policy's 5m window, then caps resets "
            "while the impact grows from edge CPU burning "
            "on cancelled streams to legitimate checkouts "
            "queueing behind connection churn to autoscaling "
            "adding edge nodes that the reset flood simply "
            "spreads across. The fix is only real once a "
            "probe in every region proves both halves — a "
            "rapid-reset generator is throttled and sent "
            "GOAWAY without saturating the edge, a "
            "legitimate multiplexed checkout that cancels "
            "an occasional stream still completes, and "
            "HTTP/1.1 checkout is unaffected — the check "
            "takes 4m in us-east, 6m in us-west and 11m in "
            "eu-west, where the edge fleet carries the most "
            "long-lived HTTP/2 connections to sample."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=22,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show a rapid-reset generator is
        # throttled and sent GOAWAY, a legitimate multiplexed
        # checkout with an occasional cancellation still
        # completes, and HTTP/1.1 is unaffected — 4m in
        # us-east, 6m in us-west and 11m in eu-west, where
        # the fleet carries the most long-lived HTTP/2
        # connections to sample. The total is 21m, 12m more
        # than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 6, "eu-west": 11,
        },
        hints=(
            "If edge CPU saturates while the origin idles "
            "and logs fill with resets instead of completed "
            "requests, measure streams opened, completed "
            "and reset per connection — a collapsing "
            "completed-to-reset ratio is rapid reset, not "
            "ordinary load.",
            "Do not block RST_STREAM or raise the "
            "concurrent-stream limit — cancellation is "
            "legitimate and more concurrency means more "
            "churn; cap resets per connection over a "
            "window, GOAWAY abusive connections and lower "
            "concurrency while under attack.",
            "Shed by reset ratio rather than source IP, "
            "then prove it per region — a rapid-reset "
            "generator is throttled, a legitimate "
            "multiplexed checkout with occasional "
            "cancellations completes, HTTP/1.1 is "
            "unaffected; eu-west is slowest.",
        ),
        impact_stages=(
            "Attackers open HTTP/2 streams and immediately "
            "cancel them with RST_STREAM, so the checkout "
            "edge burns CPU allocating state for requests "
            "that never complete",
            "Legitimate multiplexed checkouts queue behind "
            "the stream churn while the origin and database "
            "stay idle and request logs fill with resets",
            "Autoscaling adds edge nodes and the reset "
            "flood spreads across them, so added capacity "
            "is consumed by cancelled streams instead of "
            "completed checkouts",
        ),
    ),
    "tls-alpn-negotiation-mismatch": Scenario(
        name="tls-alpn-negotiation-mismatch",
        service="checkout-edge",
        title="An edge template sets ALPN to h2 only, so http/1.1-only checkout clients fail the TLS handshake with no_application_protocol before any HTTP request while browsers negotiate h2 and stay healthy",
        severity="critical",
        description=(
            "A checkout-edge template intended to prefer "
            "HTTP/2 sets the TLS ALPN protocol list to "
            "h2 only instead of h2,http/1.1. ALPN is a "
            "negotiation: the server may only select a "
            "protocol the client offered, and this "
            "listener requires ALPN, so partner point-"
            "of-sale terminals, embedded payment "
            "devices and older API clients that offer "
            "only http/1.1 have no protocol in common "
            "with the server and the handshake dies "
            "with the fatal no_application_protocol "
            "alert (120) before any HTTP request, "
            "header, cookie or WAF rule exists. "
            "Browsers and the synthetic checks offer h2 "
            "first, negotiate it and check out normally, "
            "so dashboards stay green while a whole "
            "client cohort vanishes from HTTP logs and "
            "support hears only that terminals cannot "
            "connect. This is not "
            "tls-client-hello-fingerprint-block, where "
            "a deliberate bot-defense rule refuses one "
            "fingerprint — here no rule fires, the two "
            "sides simply share no application "
            "protocol; it is not cert-expiry, where "
            "clients reject the leaf certificate — here "
            "the certificate is valid and never "
            "reached as the deciding factor; it is not "
            "mtls-ca-bundle-lag, where service-to-"
            "service handshakes fail on a stale trust "
            "bundle — here public clients fail on "
            "protocol selection, not trust; and it is "
            "not http2-rapid-reset-mitigation, where "
            "negotiated HTTP/2 streams are cancelled "
            "to burn edge CPU — here the affected "
            "clients never get a connection at all. "
            "The team must not tell terminal owners to "
            "upgrade mid-incident, add a WAF or path "
            "exception for requests that never exist, "
            "disable ALPN or TLS, or force every "
            "client onto h2; instead restore the "
            "server list to h2,http/1.1 with server "
            "preference so h2-capable clients still "
            "negotiate h2 and http/1.1-only clients "
            "negotiate http/1.1, audit every listener "
            "and region for the same template, add a "
            "config test asserting both protocols are "
            "offered on public listeners, and alert on "
            "no_application_protocol alerts and on the "
            "negotiated-ALPN mix by client cohort so a "
            "vanishing cohort pages before partners "
            "do. The primary acks in 2m, on time "
            "against the standard policy's 5m window, "
            "then restores the list while the impact "
            "grows from http/1.1-only handshakes "
            "failing to that cohort vanishing from "
            "HTTP logs while browsers stay green to "
            "partner terminals queueing failed sales "
            "at tills. The fix is only real once a "
            "probe in every region proves both halves "
            "— an http/1.1-only client completes the "
            "handshake negotiated as http/1.1 and a "
            "canary checkout, an h2 client still "
            "negotiates h2 rather than being "
            "downgraded, and a probe offering neither "
            "protocol still fails cleanly with "
            "no_application_protocol instead of "
            "hanging — the check takes 5m in us-east, "
            "7m in us-west and 12m in eu-west, where "
            "the partner terminal estate is largest "
            "and its client cohorts take longest to "
            "sample representatively."
        ),
        ack_delay_min=(2,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show an http/1.1-only client
        # negotiates http/1.1 and checks out, an h2 client
        # still negotiates h2, and a probe offering neither
        # fails cleanly — 5m in us-east, 7m in us-west and
        # 12m in eu-west, where the partner terminal estate
        # is largest. The total is 24m, 15m more than the
        # 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If one client cohort vanishes from HTTP "
            "logs while browsers and synthetics stay "
            "green, look below HTTP: count TLS alerts "
            "by type — a spike in "
            "no_application_protocol (120) means the "
            "ALPN lists share no protocol, not that "
            "clients stopped trying.",
            "Do not force h2, disable ALPN or add a "
            "WAF exception for requests that never "
            "exist — restore h2,http/1.1 with server "
            "preference so each client negotiates the "
            "best protocol it actually offered.",
            "Prove both halves per region — an "
            "http/1.1-only client negotiates http/1.1 "
            "and checks out, an h2 client still "
            "negotiates h2, and a probe offering "
            "neither fails cleanly; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "An edge template sets ALPN to h2 only, "
            "so http/1.1-only checkout clients fail "
            "the TLS handshake with "
            "no_application_protocol before any HTTP "
            "request exists",
            "That cohort vanishes from HTTP and WAF "
            "logs while browsers negotiate h2 and "
            "synthetic checks stay green, hiding the "
            "failure from dashboards",
            "Partner point-of-sale terminals queue "
            "failed sales at tills and support "
            "reports cluster on terminal estates "
            "that cannot connect at all",
        ),
    ),
    "http3-quic-connection-migration-failure": Scenario(
        name="http3-quic-connection-migration-failure",
        service="checkout-edge",
        title="The checkout edge load-balances HTTP/3 by UDP source address instead of QUIC connection ID, so mobile clients that switch networks mid-checkout land on a node without their connection state and stall until timeout while stationary clients stay healthy",
        severity="critical",
        description=(
            "A checkout-edge template change load-balances "
            "HTTP/3 by hashing the UDP source IP and port "
            "instead of routing on the QUIC destination "
            "connection ID. QUIC connections are identified "
            "by connection IDs precisely so they can "
            "survive a path change: when a phone moves "
            "from Wi-Fi to cellular, or a carrier NAT "
            "rebinds its port, the client keeps the same "
            "connection ID, the server validates the new "
            "path, and streams continue without a new "
            "handshake. With address hashing, the migrated "
            "packets hash to a different edge node that "
            "holds none of the connection's keys or stream "
            "state, so that node drops them or answers "
            "with a stateless reset, the checkout stalls "
            "until the idle timeout, and the app finally "
            "re-handshakes with the in-flight request lost. "
            "Stationary desktop clients and the synthetic "
            "checks, which never change address, negotiate "
            "h3 and check out normally, so dashboards stay "
            "green while mobile failures cluster on "
            "handovers and support hears that the app "
            "freezes when shoppers leave the house or "
            "board a train. This is not "
            "load-balancer-ingress-outage, where ingress "
            "fails for everyone — here only clients whose "
            "address changes mid-connection are dropped; "
            "it is not network-partition, where regions "
            "lose connectivity to each other — here every "
            "node is reachable and the packets simply "
            "arrive at the wrong one; it is not "
            "connection-drain-failure, where deploys reset "
            "in-flight work — here no deploy touches the "
            "connection, the client's own path change "
            "does; and it is not "
            "tls-alpn-negotiation-mismatch, where affected "
            "clients never finish the handshake — here "
            "the handshake succeeds and an established "
            "connection dies on migration. The team must "
            "not pin clients by source IP, because the "
            "address changing is the whole point, nor "
            "raise the QUIC idle timeout, because that "
            "only makes shoppers stall longer, nor blame "
            "carriers or tell shoppers to stay on Wi-Fi, "
            "nor treat permanently disabling HTTP/3 as "
            "the fix, although withdrawing the Alt-Svc h3 "
            "advertisement is a legitimate temporary "
            "mitigation that drops clients back to h2; "
            "instead route UDP on the destination "
            "connection ID with a QUIC-aware load "
            "balancer, encode the owning node in the "
            "connection IDs each node issues so any node "
            "can forward a migrated packet to its owner, "
            "add a staging test that rebinds the source "
            "port mid-connection, and alert on migration "
            "success rate and stateless resets by client "
            "cohort so a handover-only failure pages "
            "before support reports do. The primary acks "
            "in 3m, on time against the standard "
            "policy's 5m window, then restores "
            "connection-ID routing while the impact grows "
            "from migrated packets landing on the wrong "
            "node to mobile checkouts stalling at every "
            "handover while stationary synthetics stay "
            "green to abandoned carts clustering on "
            "commute routes. The fix is only real once a "
            "probe in every region proves both halves — "
            "an h3 client that changes source address "
            "mid-connection keeps the same connection ID "
            "and completes a canary checkout without a "
            "new handshake, a stationary h3 client is "
            "unaffected, and a packet bearing an unknown "
            "connection ID is dropped or statelessly "
            "reset rather than creating state on a "
            "random node — the check takes 4m in "
            "us-east, 8m in us-west and 13m in eu-west, "
            "where carrier NAT rebinding is most frequent "
            "and handover cohorts take longest to sample "
            "representatively."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show an h3 client that changes
        # source address mid-connection keeps its connection
        # ID and checks out without a new handshake, a
        # stationary h3 client is unaffected, and an unknown
        # connection ID creates no state — 4m in us-east,
        # 8m in us-west and 13m in eu-west, where carrier
        # NAT rebinding is most frequent. The total is 25m,
        # 16m more than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If mobile checkouts stall at network "
            "handovers while stationary clients and "
            "synthetics stay green, look below HTTP: "
            "count QUIC stateless resets and migration "
            "attempts by cohort — established h3 "
            "connections dying exactly when the source "
            "address changes means packets are reaching "
            "a node without the connection state.",
            "Do not pin by source IP or raise the idle "
            "timeout — the address changing is what "
            "connection IDs exist for, and a longer "
            "timeout only stalls shoppers longer; route "
            "UDP on the destination connection ID and "
            "encode the owning node in issued IDs.",
            "Prove both halves per region — a client "
            "that changes source address mid-connection "
            "keeps its connection ID and checks out "
            "without a new handshake, stationary h3 is "
            "unaffected, and an unknown connection ID "
            "creates no state; eu-west is slowest.",
        ),
        impact_stages=(
            "The edge hashes HTTP/3 by UDP source "
            "address instead of QUIC connection ID, so "
            "packets from a client that switches "
            "networks land on a node without its "
            "connection state",
            "Mobile checkouts stall until the QUIC idle "
            "timeout at every Wi-Fi to cellular handover "
            "or NAT rebinding while stationary clients "
            "and synthetic checks stay green",
            "Abandoned carts and support reports cluster "
            "on commute routes and shoppers leaving "
            "Wi-Fi, with in-flight requests lost when "
            "the app finally re-handshakes",
        ),
    ),
    "tls-early-data-replay": Scenario(
        name="tls-early-data-replay",
        service="checkout-edge",
        title="TLS 1.3 0-RTT early data is accepted for non-idempotent checkout POSTs with no shared anti-replay cache across edge nodes, so a captured early-data request replayed to another node or region creates a duplicate order and charge while ordinary handshakes stay healthy",
        severity="critical",
        description=(
            "A checkout-edge performance change enables "
            "TLS 1.3 0-RTT early data so returning clients "
            "can send their first HTTP request in the "
            "ClientHello flight, before the handshake "
            "completes. Early data is not replay-protected "
            "by TLS itself: anyone who captures that flight "
            "can resend it, and the server cannot tell the "
            "replay from the original unless it enforces "
            "its own anti-replay checks. Here the edge "
            "accepts early data for every method, including "
            "non-idempotent POST /checkout, forwards it to "
            "the origin without an Early-Data signal the "
            "origin acts on, and keeps no shared strike "
            "register or single-use ticket check across "
            "nodes — so the same captured flight replayed "
            "to a different node, or another region, is "
            "decrypted and executed again, creating a "
            "second order and a second charge for a "
            "shopper who clicked once. Ordinary 1-RTT "
            "handshakes, certificates and synthetic "
            "checkouts, which never send early data, stay "
            "healthy, and each duplicate looks like a "
            "legitimate authenticated request, so the "
            "first signal is shoppers and support reporting "
            "double charges with two order numbers. This "
            "is not idempotency-key-collision, where two "
            "distinct orders share one key and the second "
            "is suppressed — here one genuine request is "
            "executed twice because the transport replay "
            "was never detected; it is not "
            "oauth-refresh-token-reuse-detection, where a "
            "retired token presented again revokes a "
            "family and logs users out — here nothing is "
            "revoked and the replay succeeds; it is not "
            "tls-session-ticket-key-staleness, where "
            "resumption tickets are encrypted under a "
            "stale exposed key — here tickets and keys are "
            "current, the accepted early data is the hole; "
            "and it is not webhook-retry-dedup-failure, "
            "where our own dispatcher retries without a "
            "dedup key — here an outside party replays a "
            "captured flight we chose to accept early. The "
            "team must not disable TLS 1.3 or session "
            "resumption wholesale, because 1-RTT resumption "
            "is not the problem, nor trust a client-supplied "
            "nonce or timestamp in early data, because a "
            "replay copies those too, nor treat refunding "
            "duplicates as the fix while the replay path "
            "stays open; instead reject or defer early data "
            "for non-idempotent requests — only safe, "
            "idempotent requests may ride 0-RTT, and the "
            "origin answers 425 Too Early for anything "
            "else forwarded with Early-Data — enforce a "
            "shared anti-replay strike register and "
            "single-use tickets with a tight ticket-age "
            "window across every node and region, require "
            "server-checked idempotency keys on checkout "
            "POSTs as defence in depth, and audit and "
            "refund the duplicate orders already created. "
            "The primary acks in 4m, on time against the "
            "standard policy's 5m window, then turns off "
            "early data for non-idempotent checkout while "
            "the impact grows from a captured 0-RTT "
            "checkout flight being replayable to duplicate "
            "orders landing on other nodes and regions to "
            "double charges reaching shoppers and support. "
            "The fix is only real once a probe in every "
            "region proves both halves — the same captured "
            "early-data checkout flight replayed to a "
            "different node is rejected or answered 425 "
            "and creates no second order, a safe idempotent "
            "request may still use early data or fall back "
            "cleanly to 1-RTT, and an ordinary 1-RTT "
            "checkout still completes exactly once — the "
            "check takes 5m in us-east, 9m in us-west and "
            "14m in eu-west, where the strike register has "
            "to be proven shared across the data-residency "
            "shards before a cross-region replay can be "
            "trusted to fail."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to replay a captured early-data
        # checkout flight at a different node and show no
        # second order, show a safe request still works,
        # and show an ordinary 1-RTT checkout completes
        # exactly once — 5m in us-east, 9m in us-west and
        # 14m in eu-west, where the strike register must
        # be proven shared across data-residency shards.
        # The total is 28m, 19m more than the 9m
        # default-cost total.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 14,
        },
        hints=(
            "If shoppers report double charges with two "
            "order numbers while handshakes and synthetics "
            "stay green, check what rode 0-RTT: count "
            "accepted early data by method — non-idempotent "
            "POSTs accepted in the ClientHello flight can "
            "be replayed verbatim to another node.",
            "Do not disable TLS 1.3 or resumption wholesale "
            "and do not trust a client nonce copied by the "
            "replay — reject or 425 early data for "
            "non-idempotent requests, share a strike "
            "register and single-use tickets across nodes, "
            "and keep server-checked idempotency keys.",
            "Prove both halves per region — a captured "
            "early-data checkout replayed to a different "
            "node creates no second order, a safe request "
            "still works, and an ordinary 1-RTT checkout "
            "completes exactly once; eu-west is slowest.",
        ),
        impact_stages=(
            "The edge accepts TLS 1.3 0-RTT early data "
            "for non-idempotent checkout POSTs with no "
            "shared anti-replay cache, so a captured "
            "ClientHello flight can be replayed",
            "Replays landing on a different node or "
            "region decrypt and execute again, creating "
            "duplicate orders while ordinary handshakes "
            "and synthetic checkouts stay healthy",
            "Double charges reach shoppers who clicked "
            "once, and support reports pair two order "
            "numbers with a single genuine checkout",
        ),
    ),
    "dns-over-https-resolver-fallback": Scenario(
        name="dns-over-https-resolver-fallback",
        service="checkout-dns-resolver",
        title="Checkout's DNS-over-HTTPS resolver is configured strict with a single provider endpoint and no fallback, so when that endpoint becomes unreachable every fresh lookup fails even though the trusted system resolver and authoritative DNS stay healthy",
        severity="critical",
        description=(
            "A checkout egress change moves dependency lookups "
            "to DNS-over-HTTPS (DoH) for privacy, but "
            "configures it in strict mode against one provider "
            "endpoint with fallback disabled, on the theory "
            "that silently downgrading to plaintext DNS would "
            "leak query names. When a provider anycast incident "
            "— compounded by an egress firewall rule that only "
            "allows TCP 443 to that one endpoint — makes the "
            "DoH endpoint unreachable, the stub resolver does "
            "not fall back at all: every fresh lookup for the "
            "payment processor, inventory and fraud-check "
            "hostnames times out or returns SERVFAIL, so new "
            "checkout connections cannot even start. "
            "Connections already open and answers still in "
            "cache keep working, IP-literal health checks stay "
            "green, and both the trusted system resolver and "
            "authoritative DNS answer correctly when queried "
            "directly, so dashboards that probe DNS the old way "
            "insist name resolution is fine while shoppers "
            "cannot check out. This is not dns-outage, where "
            "resolution itself is failing — here a healthy "
            "trusted resolver sits unused behind a strict-mode "
            "client; it is not dns-cache-poisoning, where "
            "answers come back successfully but wrong — here no "
            "answer comes back at all; it is not "
            "dnssec-signature-expiry, where validating resolvers "
            "reject signed answers — here no query reaches a "
            "validating resolver; and it is not "
            "dns-stale-record-migration, where a stale record points at a "
            "decommissioned origin — here the records are "
            "current and unreachable. The team must not fix "
            "this by hardcoding dependency IP addresses, which "
            "breaks rotation and TLS name checking, nor by "
            "falling back to an arbitrary public plaintext "
            "resolver, which leaks query names and bypasses "
            "split-horizon internal names, nor by disabling DoH "
            "permanently and losing the privacy it was added "
            "for; instead configure a second DoH endpoint from "
            "an independent provider, allow bounded fallback to "
            "the trusted system resolver only when both DoH "
            "endpoints fail (with the downgrade logged and "
            "alerted, never silent), shorten the DoH timeout so "
            "fallback happens inside the checkout deadline, and "
            "allowlist both endpoints in the egress firewall. "
            "The primary acks in 3m, on time against the "
            "standard policy's 5m window, then enables the "
            "bounded trusted fallback while the impact grows "
            "from fresh lookups failing at the strict DoH "
            "client to new checkout connections failing to "
            "start to shoppers unable to pay while cached "
            "connections mask the outage. The fix is only real "
            "once a probe in every region proves both halves — "
            "with the primary DoH endpoint blocked, a fresh "
            "lookup still resolves the payment hostname through "
            "the second endpoint or the logged trusted fallback "
            "and a checkout completes, a split-horizon internal "
            "name still resolves to its private answer rather "
            "than a public one, and with DoH restored, queries "
            "use DoH again instead of staying downgraded — the "
            "check takes 4m in us-east, 7m in us-west and 12m "
            "in eu-west, where the egress allowlist change has "
            "to be proven on the data-residency firewall pair "
            "before fallback can be trusted."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=23,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to block the primary DoH endpoint and
        # show a fresh payment lookup and checkout succeed
        # via the second endpoint or logged trusted fallback,
        # show split-horizon names stay private, and show
        # queries return to DoH once it is restored — 4m in
        # us-east, 7m in us-west and 12m in eu-west, where
        # the egress allowlist must be proven on the
        # data-residency firewall pair. The total is 23m,
        # 14m more than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If fresh lookups SERVFAIL while direct queries to "
            "the system resolver and authoritative DNS answer "
            "correctly, check the stub's mode: strict DoH "
            "against one unreachable endpoint fails closed with "
            "no fallback, while cached answers and open "
            "connections mask it.",
            "Do not hardcode dependency IPs or fall back to an "
            "arbitrary public plaintext resolver — add a second "
            "independent DoH endpoint, allow bounded, logged "
            "fallback to the trusted system resolver only, and "
            "shorten the DoH timeout inside the checkout "
            "deadline.",
            "Prove both halves per region — with the primary "
            "DoH endpoint blocked a fresh payment lookup and "
            "checkout still succeed and split-horizon names "
            "stay private, and with DoH restored queries use "
            "DoH again; eu-west is slowest.",
        ),
        impact_stages=(
            "Checkout's stub resolver is strict-mode "
            "DNS-over-HTTPS against a single provider endpoint with "
            "fallback disabled, so an unreachable endpoint "
            "fails every fresh lookup closed",
            "New connections to payment, inventory and "
            "fraud-check hostnames cannot start while cached answers, "
            "open connections and IP-literal health checks stay "
            "green",
            "Shoppers cannot check out even though the trusted "
            "system resolver and authoritative DNS answer "
            "correctly when queried directly",
        ),
    ),
    "tls-ocsp-stapling-failure": Scenario(
        name="tls-ocsp-stapling-failure",
        service="checkout-edge",
        title="Checkout's renewed certificate carries the OCSP Must-Staple extension but the edge staple cache is keyed by hostname, so it staples the previous certificate's expired OCSP response and strict clients reject the handshake while soft-fail browsers and synthetics stay green",
        severity="critical",
        description=(
            "Checkout's leaf certificate is renewed on "
            "schedule and carries the OCSP Must-Staple "
            "extension, which tells clients a valid stapled "
            "OCSP response is mandatory, not optional. The "
            "edge's staple fetcher caches responses by "
            "hostname rather than by certificate serial, so "
            "after the renewal every node keeps stapling the "
            "previous certificate's OCSP response: its "
            "certID serial no longer matches the leaf being "
            "served, and its nextUpdate has passed. Clients "
            "that enforce Must-Staple — the checkout app and "
            "partner terminals — hard-fail the handshake "
            "before any HTTP request exists, while browsers "
            "that soft-fail revocation checking, existing "
            "connections and synthetic checks that never "
            "send a status_request extension all stay green, "
            "so the edge looks healthy while a growing share "
            "of shoppers cannot connect at all. This is not "
            "cert-expiry, where the leaf itself has expired "
            "— here the leaf is fresh and valid and only the "
            "stapled proof of non-revocation is stale and "
            "for the wrong serial; it is not "
            "mtls-ca-bundle-lag, where service-to-service "
            "client certificates fail trust — here public "
            "clients reject the server's handshake; and it "
            "is not dnssec-signature-expiry, where signed "
            "DNS answers are rejected — here DNS resolves "
            "fine and the TLS handshake dies. The team must "
            "not tell users to bypass certificate warnings, "
            "nor keep serving the stale staple hoping every "
            "client soft-fails, nor strip Must-Staple from "
            "future certificates and give up the revocation "
            "guarantee it was added for; instead key the "
            "staple cache by issuer and certificate serial, "
            "fetch a fresh response for the renewed leaf "
            "from the responder named in its AIA extension, "
            "refresh at half the response's validity rather "
            "than at nextUpdate, and alert on staple age and "
            "fetch failures well before expiry. The primary "
            "acks in 3m, on time against the standard "
            "policy's 5m window, then flushes the "
            "hostname-keyed staple cache and refetches per "
            "serial while the impact grows from strict "
            "clients rejecting the mismatched staple to "
            "app and partner checkouts failing at the "
            "handshake to shoppers unable to pay while "
            "soft-fail traffic masks the outage. The fix is "
            "only real once a probe in every region proves "
            "both halves — a Must-Staple-enforcing client "
            "completes a checkout and the stapled response "
            "it receives matches the served leaf's serial "
            "with a nextUpdate safely in the future, and a "
            "deliberately stale or serial-mismatched staple "
            "in staging is still rejected rather than "
            "waved through — the check takes 4m in us-east, "
            "8m in us-west and 13m in eu-west, where the "
            "staple has to be proven fresh on every "
            "data-residency edge pool before strict clients "
            "can be trusted to connect."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to complete a checkout as a
        # Must-Staple-enforcing client, show the stapled
        # OCSP response matches the leaf serial with a
        # fresh nextUpdate, and show a stale or mismatched
        # staple is still rejected — 4m in us-east, 8m in
        # us-west and 13m in eu-west, where every
        # data-residency edge pool must be proven. The
        # total is 25m, 16m more than the 9m default-cost
        # total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If strict clients hard-fail the handshake while "
            "soft-fail browsers and synthetics stay green, "
            "inspect the stapled OCSP response itself: "
            "check its certID serial against the served "
            "leaf and its nextUpdate against the clock.",
            "Do not serve the stale staple or strip "
            "Must-Staple — key the staple cache by issuer "
            "and serial, fetch fresh from the leaf's AIA "
            "responder, refresh at half validity and alert "
            "on staple age.",
            "Prove both halves per region — a "
            "Must-Staple-enforcing client checks out with a "
            "serial-matching fresh staple, and a stale or "
            "mismatched staple is still rejected; eu-west "
            "is slowest.",
        ),
        impact_stages=(
            "The edge staples the previous certificate's "
            "expired OCSP response to a Must-Staple leaf, "
            "so strict clients reject the handshake",
            "Checkout app and partner terminal connections "
            "fail before any HTTP request while soft-fail "
            "browsers, existing connections and synthetics "
            "stay green",
            "Shoppers on enforcing clients cannot pay even "
            "though the leaf certificate is fresh and the "
            "origin is healthy",
        ),
    ),
    "dns-https-svcb-record-mismatch": Scenario(
        name="dns-https-svcb-record-mismatch",
        service="checkout-edge-dns",
        title="Checkout's A and AAAA records point at the new edge, but its HTTPS (SVCB) record still advertises the drained pre-migration pool with alpn=h3 on port 8443 and stale address hints, so SVCB-aware clients are diverted to a dead endpoint while A-only clients and synthetics stay green",
        severity="critical",
        description=(
            "An edge migration moves checkout to a new pool "
            "and updates the A and AAAA records correctly: "
            "the new edge serves HTTP/2 and HTTP/3 on port "
            "443 and answers every direct check. The HTTPS "
            "record (the SVCB ServiceMode record modern "
            "clients query alongside A/AAAA) is generated "
            "from a separate pre-migration template and is "
            "never updated, so it still advertises the old, "
            "now-drained pool as its targetName, alpn=\"h3\" "
            "on port 8443, and ipv4hint/ipv6hint values for "
            "the old addresses. Clients that honour the "
            "HTTPS record — current browsers and the "
            "checkout app — prefer those parameters and try "
            "QUIC to the dead target on the wrong port, "
            "stalling until timeout or failing before any "
            "fallback to the correct A/AAAA answer happens "
            "inside the checkout deadline. Older clients "
            "that ignore SVCB, and synthetic checks that "
            "only resolve A records, connect to the new "
            "edge and stay green, so DNS dashboards insist "
            "resolution is healthy while a growing, "
            "client-dependent share of shoppers cannot "
            "connect at all. This is not "
            "dns-stale-record-migration, where the A record "
            "itself points at a decommissioned origin — "
            "here A/AAAA are current and only the HTTPS "
            "record's parameters are stale; it is not "
            "dns-over-https-resolver-fallback, where no "
            "answer returns at all — here every answer "
            "returns and one of them diverts the client; "
            "it is not dns-cache-poisoning, where answers "
            "come back wrong from a poisoned cache — here "
            "the authoritative zone itself publishes the "
            "mismatch; and it is not "
            "tls-alpn-negotiation-mismatch, where client "
            "and server disagree during the handshake — "
            "here the advertised alpn and port send the "
            "client to an endpoint that no longer exists, "
            "so no handshake with the real edge ever "
            "starts. The team must not re-push the already "
            "correct A/AAAA records and declare DNS fixed, "
            "nor tell shoppers to switch resolvers or "
            "disable HTTP/3, nor delete the HTTPS record "
            "permanently and give up the protocol and ECH "
            "discovery it exists for; instead withdraw or "
            "correct the record as the immediate mitigation "
            "(a short TTL while it propagates), regenerate "
            "it from the same source of truth as the A/AAAA "
            "records and the edge listener config, validate "
            "targetName, alpn, port and address hints "
            "against the live endpoint before publishing, "
            "and alert when the HTTPS record diverges from "
            "what the edge actually serves. The primary "
            "acks in 3m, on time against the standard "
            "policy's 5m window, then corrects the record "
            "while the impact grows from SVCB-aware clients "
            "diverted to the drained pool to app and "
            "browser checkouts stalling before fallback to "
            "shoppers unable to pay while A-only synthetics "
            "mask the outage. The fix is only real once a "
            "probe in every region proves both halves — an "
            "SVCB-aware client follows the corrected HTTPS "
            "record, negotiates the advertised alpn on the "
            "advertised port and target, and completes a "
            "checkout, an A-only client still checks out "
            "through the plain records, and a deliberately "
            "mismatched record in staging is caught by the "
            "pre-publish validator rather than published — "
            "the check takes 5m in us-east, 8m in us-west "
            "and 14m in eu-west, where resolvers hold the "
            "old HTTPS record longest on its TTL before a "
            "probe can prove the corrected parameters are "
            "what clients actually receive."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to follow the corrected HTTPS record
        # as an SVCB-aware client and check out over the
        # advertised alpn, port and target, show an A-only
        # client still checks out, and show a mismatched
        # record is caught before publishing — 5m in
        # us-east, 8m in us-west and 14m in eu-west, where
        # resolvers hold the old record longest on its TTL.
        # The total is 27m, 18m more than the 9m
        # default-cost total.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 14,
        },
        hints=(
            "If failures split by client capability while "
            "A-only synthetics stay green, compare the "
            "records: query the HTTPS (SVCB) record as "
            "well as A/AAAA and check its targetName, alpn, "
            "port and address hints against the endpoint "
            "that actually serves checkout.",
            "Do not re-push correct A/AAAA records or "
            "delete the HTTPS record for good — withdraw "
            "or correct it now, regenerate it from the "
            "same source of truth as A/AAAA and the edge "
            "listener, and validate its parameters against "
            "the live endpoint before publishing.",
            "Prove both halves per region — an SVCB-aware "
            "client follows the corrected record and "
            "checks out over the advertised alpn and port, "
            "an A-only client still checks out, and a "
            "mismatched record is caught in staging; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "Checkout's HTTPS (SVCB) record advertises the "
            "drained pre-migration pool with alpn=h3 on "
            "port 8443 and stale address hints while A/AAAA "
            "point at the healthy new edge",
            "SVCB-aware browsers and the checkout app are "
            "diverted to the dead target and stall or fail "
            "before fallback, while A-only clients and "
            "synthetics stay green",
            "Shoppers on modern clients cannot pay even "
            "though DNS resolves, the certificate is valid "
            "and the new edge is healthy",
        ),
    ),
    "tls-certificate-transparency-sct-failure": Scenario(
        name="tls-certificate-transparency-sct-failure",
        service="checkout-edge",
        title="Checkout's renewed certificate is valid but carries only one embedded Signed Certificate Timestamp after the second CT log submission timed out, so Chrome's Certificate Transparency policy rejects the handshake while curl synthetics and non-enforcing clients stay green",
        severity="critical",
        description=(
            "Checkout's leaf certificate is renewed on "
            "schedule and the chain, validity dates, "
            "hostname and OCSP status are all correct. "
            "During issuance the precertificate is "
            "submitted to two Certificate Transparency "
            "logs, but the submission to the second log "
            "times out and the renewal automation treats "
            "the missing Signed Certificate Timestamp "
            "(SCT) as a warning instead of a failure, so "
            "the deployed certificate carries only one "
            "embedded SCT. Chrome's CT policy requires "
            "qualifying SCTs from more than one qualified "
            "log operator for a publicly trusted "
            "certificate, so Chrome and Chromium-based "
            "checkout WebViews reject the handshake with "
            "a certificate-transparency error before any "
            "HTTP request exists. Curl and OpenSSL "
            "synthetic checks, which validate the chain "
            "but do not enforce CT, clients without CT "
            "enforcement and existing connections all "
            "stay green, so certificate dashboards insist "
            "the renewal succeeded while a growing share "
            "of shoppers cannot connect at all. This is "
            "not cert-expiry, where the leaf itself has "
            "expired — here the leaf is fresh and valid "
            "and only the transparency proof is "
            "insufficient; it is not "
            "tls-ocsp-stapling-failure, where the stapled "
            "proof of non-revocation is stale and for "
            "the wrong serial — here revocation status "
            "is fine and the SCT count is short; and it "
            "is not mtls-ca-bundle-lag, where "
            "service-to-service client certificates fail "
            "trust — here public browsers reject the "
            "server's certificate. The team must not "
            "tell users to bypass certificate warnings, "
            "nor disable CT enforcement in the checkout "
            "app, nor roll back to the previous "
            "certificate and ride it into expiry; "
            "instead reissue the certificate with "
            "embedded SCTs from at least two qualified "
            "logs run by distinct operators, make the "
            "renewal pipeline fail closed when any "
            "required log submission fails, validate "
            "SCT count, log qualification, signatures "
            "and timestamps before deployment, and "
            "alert when a served certificate's SCTs stop "
            "meeting policy. The primary acks in 3m, on "
            "time against the standard policy's 5m "
            "window, then reissues and redeploys while "
            "the impact grows from Chrome rejecting the "
            "single-SCT certificate to browser and "
            "WebView checkouts failing at the handshake "
            "to shoppers unable to pay while synthetics "
            "mask the outage. The fix is only real once "
            "a probe in every region proves both halves "
            "— a CT-enforcing Chrome client completes a "
            "checkout and the certificate it receives "
            "carries qualifying SCTs from at least two "
            "distinct qualified log operators, and a "
            "deliberately single-SCT certificate in "
            "staging is still rejected rather than "
            "waved through — the check takes 4m in "
            "us-east, 7m in us-west and 13m in eu-west, "
            "where the reissued certificate has to be "
            "proven on every data-residency edge pool "
            "before enforcing clients can be trusted to "
            "connect."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to complete a checkout as a
        # CT-enforcing Chrome client, show the served
        # certificate carries qualifying SCTs from at
        # least two distinct qualified log operators, and
        # show a single-SCT certificate is still rejected
        # — 4m in us-east, 7m in us-west and 13m in
        # eu-west, where every data-residency edge pool
        # must be proven. The total is 24m, 15m more
        # than the 9m default-cost total.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 13,
        },
        hints=(
            "If Chrome rejects the handshake while curl "
            "synthetics stay green, inspect the SCTs "
            "themselves: count the embedded Signed "
            "Certificate Timestamps and check which "
            "qualified log operators issued them, not "
            "just the chain and expiry.",
            "Do not disable CT enforcement or ride the "
            "old certificate into expiry — reissue with "
            "embedded SCTs from at least two qualified "
            "logs run by distinct operators, and make "
            "renewal fail closed when a required log "
            "submission fails.",
            "Prove both halves per region — a "
            "CT-enforcing Chrome client checks out with "
            "qualifying SCTs from distinct operators, "
            "and a single-SCT certificate is still "
            "rejected; eu-west is slowest.",
        ),
        impact_stages=(
            "Checkout's renewed certificate carries only "
            "one embedded SCT, so Chrome's Certificate "
            "Transparency policy rejects the handshake",
            "Browser and WebView checkouts fail before "
            "any HTTP request while curl synthetics, "
            "non-enforcing clients and existing "
            "connections stay green",
            "Shoppers on enforcing clients cannot pay "
            "even though the leaf certificate is valid "
            "and the origin is healthy",
        ),
    ),
    "dns-caa-issuance-block": Scenario(
        name="dns-caa-issuance-block",
        service="checkout-edge-dns",
        title="Checkout certificate renewal is refused because the DNS CAA record authorizes only the previous CA, so the new CA cannot issue while the current certificate runs into expiry and synthetics on the old certificate stay green",
        severity="critical",
        description=(
            "Checkout's certificate renewal has been "
            "moved to a new certificate authority, but "
            "the DNS CAA records inherited from the "
            "parent zone still carry an issue property "
            "naming only the previous CA's issuer "
            "domain, and an issuewild property that "
            "does not name the new CA either. Before "
            "issuing, a CA must check CAA by climbing "
            "from the requested hostname toward the "
            "zone apex, and because a relevant issue "
            "record exists that does not authorize it, "
            "the new CA correctly refuses to issue the "
            "renewal. The automation retries the same "
            "order and reports a generic issuance "
            "failure, while the currently deployed "
            "certificate keeps serving, so DNS checks, "
            "TLS synthetics and checkout probes stay "
            "green until the eu-west pool's shorter-"
            "lived certificate reaches expiry and "
            "shoppers there start failing the "
            "handshake. This is not cert-expiry, where "
            "nobody renewed in time — here renewal ran "
            "on schedule and was refused by policy in "
            "DNS; it is not "
            "tls-certificate-transparency-sct-failure, "
            "where a certificate was issued but its "
            "transparency proof was short — here no "
            "certificate is issued at all; and it is "
            "not dnssec-signature-expiry, where "
            "validating resolvers reject signed "
            "answers — here the CAA answer validates "
            "fine and says no. The team must not "
            "delete every CAA record permanently and "
            "give up the mis-issuance protection CAA "
            "exists for, nor tell shoppers to bypass "
            "certificate warnings once expiry lands, "
            "nor frantically move every hostname back "
            "to the old CA without checking which "
            "other renewals depend on the record; "
            "instead add the new CA's exact issuer "
            "domain to issue (and issuewild, because "
            "the regional pools use a wildcard), keep "
            "the previous CA authorized during the "
            "transition, confirm the change on the "
            "authoritative servers and through public "
            "resolvers, re-run issuance, and add a "
            "preflight that compares the CAA records "
            "against the CA's published issuer domain "
            "and alerts on renewal failure weeks "
            "before expiry rather than hours. The "
            "primary acks in 3m, on time against the "
            "standard policy's 5m window, then corrects "
            "CAA and reissues while the impact grows "
            "from renewal being refused to the eu-west "
            "certificate expiring to shoppers there "
            "unable to pay while other regions mask "
            "the outage. The fix is only real once a "
            "probe in every region proves both halves "
            "— the CAA answer authorizes the new CA "
            "for both issue and issuewild, a test "
            "issuance for a staging hostname succeeds "
            "and a checkout completes on the new "
            "certificate, and an unauthorized CA is "
            "still refused rather than waved through "
            "— the check takes 5m in us-east, 7m in "
            "us-west and 13m in eu-west, where the "
            "parent-zone change has to be proven "
            "through the resolvers holding the old "
            "CAA answer longest on its TTL."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to read the CAA answer, show issue and
        # issuewild authorize the new CA, complete a staging
        # issuance and a checkout on the new certificate, and
        # show an unauthorized CA is still refused — 5m in
        # us-east, 7m in us-west and 13m in eu-west, where
        # resolvers hold the old CAA answer longest. The
        # total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 7, "eu-west": 13,
        },
        hints=(
            "If a CA refuses issuance while DNS and "
            "the old certificate look healthy, read "
            "the CAA records the CA reads: climb from "
            "the hostname to the apex and check issue "
            "and issuewild against the CA's exact "
            "issuer domain, not its brand name.",
            "Do not delete CAA wholesale — add the "
            "new CA alongside the previous one during "
            "the transition, confirm the answer on "
            "authoritative servers and public "
            "resolvers, then re-run issuance.",
            "Prove both halves per region — the new "
            "CA can issue and checkout completes on "
            "the new certificate, and an unauthorized "
            "CA is still refused; eu-west is slowest.",
        ),
        impact_stages=(
            "The new CA refuses checkout certificate "
            "renewal because the inherited CAA issue "
            "and issuewild records authorize only the "
            "previous CA",
            "Retries keep failing while the deployed "
            "certificate still serves, so DNS and TLS "
            "synthetics stay green as expiry closes in",
            "The eu-west pool's certificate expires "
            "and shoppers there cannot complete the "
            "handshake while other regions still check "
            "out",
        ),
    ),
    "dns-ds-record-mismatch": Scenario(
        name="dns-ds-record-mismatch",
        service="checkout-edge-dns",
        title="Checkout's KSK rollover removes the old key before the parent zone's DS record is updated, so validating resolvers mark the zone bogus and return SERVFAIL while non-validating clients and authoritative checks stay green",
        severity="critical",
        description=(
            "A key-signing-key rollover for checkout's "
            "DNS zone publishes the new KSK in the "
            "child zone's DNSKEY set and removes the "
            "old KSK, but the DS record in the parent "
            "zone still holds only the digest of the "
            "old KSK — the registrar update that "
            "should have added a DS record matching "
            "the new key's key tag, algorithm and "
            "digest was never submitted. A validating "
            "resolver follows the chain of trust from "
            "the root through the parent, finds a DS "
            "record that matches no DNSKEY the child "
            "serves, and correctly marks every answer "
            "bogus, returning SERVFAIL before any "
            "connection is attempted. The authoritative "
            "servers answer every query, the records "
            "and signatures in the zone are valid, and "
            "non-validating resolvers and synthetics "
            "that query the authoritative servers "
            "directly stay green, so checkout fails "
            "only for shoppers whose resolvers "
            "validate. This is not "
            "dnssec-signature-expiry, where the "
            "zone's RRSIGs lapse and signatures no "
            "longer verify — here every signature is "
            "fresh and the parent's pointer to the "
            "key is what is stale; it is not "
            "dns-caa-issuance-block, where DNS policy "
            "refuses a certificate — here no "
            "certificate is involved and resolution "
            "itself fails; and it is not dns-outage, "
            "where lookups fail for everyone — here "
            "only validating resolvers fail, which is "
            "what masks the outage. The team must not "
            "delete the DS record or disable DNSSEC "
            "permanently and downgrade the zone to an "
            "insecure delegation to make the errors "
            "stop, nor tell shoppers to switch to a "
            "non-validating resolver, nor just flush "
            "caches while the parent still points at "
            "a key the child no longer serves; "
            "instead restore the old KSK alongside "
            "the new one as the immediate mitigation "
            "or submit the DS record for the new KSK "
            "to the parent, keep both keys and both "
            "DS records published through the overlap "
            "until the old DS and DNSKEY TTLs expire, "
            "verify the full chain of trust from the "
            "root, and gate future rollovers on the "
            "parent DS answer matching a served "
            "DNSKEY before the old key is retired, "
            "with alerts on bogus-validation rates "
            "from public validating resolvers. The "
            "primary acks in 3m, on time against the "
            "standard policy's 5m window, then "
            "restores the chain of trust while the "
            "impact grows from validating resolvers "
            "returning SERVFAIL to shoppers behind "
            "them unable to reach checkout at all "
            "while non-validating traffic masks the "
            "outage. The fix is only real once a "
            "probe in every region proves both halves "
            "— a validating resolver returns the "
            "checkout answer with the AD bit set and "
            "a checkout completes through it, the "
            "parent DS digest matches a DNSKEY the "
            "child serves, and a deliberately bogus "
            "test name is still rejected with "
            "SERVFAIL rather than waved through — "
            "the check takes 4m in us-east, 8m in "
            "us-west and 14m in eu-west, where "
            "resolvers hold the parent zone's old DS "
            "answer longest on its TTL."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=27,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to resolve checkout through a validating
        # resolver, show the AD bit and a completed checkout,
        # match the parent DS digest against a served DNSKEY,
        # and show a deliberately bogus name is still rejected
        # — 4m in us-east, 8m in us-west and 14m in eu-west,
        # where resolvers hold the old DS answer longest. The
        # total is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 14,
        },
        hints=(
            "If only some shoppers get SERVFAIL while "
            "the authoritative zone answers fine, "
            "resolve through a validating resolver "
            "and compare the parent zone's DS digest, "
            "key tag and algorithm against the "
            "DNSKEY set the child actually serves.",
            "Do not delete the DS record or disable "
            "DNSSEC to stop the errors — restore the "
            "old KSK alongside the new one or submit "
            "the new DS to the parent, and keep both "
            "published until the old TTLs expire.",
            "Prove both halves per region — a "
            "validating resolver returns checkout "
            "with the AD bit and a checkout "
            "completes, and a deliberately bogus "
            "name is still rejected; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "Checkout's KSK rollover removes the old "
            "key while the parent zone's DS record "
            "still points only at it, so validating "
            "resolvers mark the zone bogus",
            "Shoppers behind validating resolvers "
            "get SERVFAIL before any connection "
            "while non-validating clients and "
            "authoritative synthetics stay green",
            "Checkout is unreachable for a growing "
            "share of shoppers even though the zone, "
            "its signatures and the origin are all "
            "healthy",
        ),
    ),
    "tls-session-ticket-key-rotation-failure": Scenario(
        name="tls-session-ticket-key-rotation-failure",
        service="checkout-edge-tls",
        title="Checkout's session ticket key rotation drops the old key fleet-wide before outstanding tickets expire and leaves eu-west encrypting with a different key, so session resumption collapses into a full-handshake storm that saturates edge CPU while fresh-connection synthetics stay green",
        severity="critical",
        description=(
            "The scheduled rotation of checkout's TLS "
            "session ticket encryption key (STEK) "
            "publishes the new key to us-east and "
            "us-west, but the eu-west config push "
            "fails partway and leaves that fleet "
            "encrypting tickets with a key no other "
            "region holds, and the rotation job then "
            "removes the old key everywhere instead "
            "of keeping it for decryption until the "
            "tickets it issued reach their lifetime. "
            "Returning shoppers present tickets the "
            "edge can no longer decrypt — every "
            "pre-rotation ticket, plus any ticket "
            "issued in one region and presented in "
            "another — so resumption silently falls "
            "back to a full TLS handshake with its "
            "asymmetric cryptography on every "
            "connection. The certificate, DNS and "
            "origin are healthy and synthetics that "
            "open fresh connections stay green, but "
            "edge CPU saturates under the handshake "
            "storm, handshake latency climbs, and "
            "mobile clients on lossy networks start "
            "timing out before checkout loads. This "
            "is not tls-session-ticket-key-staleness, "
            "where rotation silently never ran and "
            "one long-lived key kept working — here "
            "rotation ran, split the fleet across "
            "keys and retired the old key early; it "
            "is not cert-expiry or "
            "tls-ocsp-stapling-failure, where clients "
            "reject the certificate — here every "
            "handshake that completes is valid, "
            "there are just far too many full ones; "
            "and it is not tls-early-data-replay, "
            "where resumption works too well — here "
            "resumption barely works at all. The "
            "team must not disable session tickets "
            "permanently and pay full handshakes "
            "forever, nor pin the fleet back to the "
            "old key alone and abandon rotation, "
            "nor just add edge capacity while the "
            "fleet disagrees on keys; instead "
            "restore the old key as decrypt-only "
            "alongside the new key on every node, "
            "push one identical key set to eu-west "
            "and confirm every region reports the "
            "same key identifiers, keep the old key "
            "until the longest ticket lifetime has "
            "passed, and gate future rotations on "
            "fleet-wide key-set agreement and a "
            "resumption-rate alarm before the old "
            "key is retired. The primary acks in "
            "3m, on time against the standard "
            "policy's 5m window, then restores the "
            "shared key set while the impact grows "
            "from resumption misses to a "
            "full-handshake storm saturating edge "
            "CPU to checkout timing out for "
            "returning shoppers. The fix is only "
            "real once a probe in every region "
            "proves both halves — a ticket issued "
            "in that region and a ticket issued in "
            "another region both resume, a "
            "pre-rotation ticket still resumes "
            "during the overlap, the resumption "
            "rate and handshake latency are back to "
            "normal and a checkout completes, and a "
            "forged or expired ticket is still "
            "refused resumption and falls back "
            "safely rather than being accepted — "
            "the check takes 3m in us-east, 7m in "
            "us-west and 12m in eu-west, where the "
            "failed config push has to be replayed "
            "and every node's key set confirmed."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to resume with a locally issued ticket,
        # a cross-region ticket and a pre-rotation ticket,
        # show the resumption rate and handshake latency back
        # to normal with a completed checkout, and show a
        # forged or expired ticket is still refused — 3m in
        # us-east, 7m in us-west and 12m in eu-west, where the
        # failed config push is replayed node by node. The
        # total is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If fresh connections are green but "
            "edge CPU and handshake latency spike "
            "after a key rotation, check the "
            "session resumption rate and compare "
            "the ticket key identifiers every "
            "region reports — a split key set "
            "turns resumption into full "
            "handshakes.",
            "Do not disable session tickets or "
            "pin the old key alone — restore the "
            "old key as decrypt-only beside the "
            "new one everywhere, push one "
            "identical key set to eu-west, and "
            "keep the overlap until outstanding "
            "tickets expire.",
            "Prove both halves per region — "
            "local, cross-region and pre-rotation "
            "tickets resume and checkout "
            "completes, and a forged or expired "
            "ticket is still refused resumption; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "The ticket key rotation drops the "
            "old key before outstanding tickets "
            "expire and leaves eu-west on a "
            "different key, so resumption misses "
            "climb across the fleet",
            "Returning shoppers fall back to "
            "full TLS handshakes on every "
            "connection and the handshake storm "
            "saturates edge CPU while "
            "fresh-connection synthetics stay "
            "green",
            "Handshake latency times out mobile "
            "and returning shoppers before "
            "checkout loads even though the "
            "certificate, DNS and origin are all "
            "healthy",
        ),
    ),
    "dns-nsec3-iteration-mismatch": Scenario(
        name="dns-nsec3-iteration-mismatch",
        service="checkout-edge-dns",
        title="A partial NSEC3 re-sign leaves checkout's zone with two iteration counts, so validating resolvers cannot prove wildcard merchant hostnames and return SERVFAIL while exact names and non-validating clients stay green",
        severity="critical",
        description=(
            "Per-merchant checkout hostnames are answered "
            "by a wildcard record in checkout's "
            "DNSSEC-signed zone, so a validating resolver "
            "also needs the NSEC3 proof that the exact "
            "merchant name does not exist before it can "
            "accept the wildcard answer: a matching NSEC3 "
            "for the closest encloser, a covering NSEC3 for "
            "the next closer name, and a matching NSEC3 for "
            "the wildcard itself, all hashed with the same "
            "algorithm, salt and iteration count. A "
            "hardening change raises the zone's NSEC3 "
            "iteration count from 0 to 10, but the signer "
            "runs incrementally and only rehashes the names "
            "that changed, leaving most NSEC3 records — "
            "including records the wildcard proof needs — "
            "hashed at the old count of 0 while the changed "
            "names carry records hashed at 10. No single "
            "parameter set now has a complete chain, so a "
            "validating resolver cannot assemble the proof, "
            "marks the answer bogus and returns SERVFAIL "
            "for merchant checkout hostnames, and likewise "
            "for authenticated NXDOMAIN and NODATA answers, "
            "while exact names such as the apex and www "
            "still validate on their signatures alone, "
            "non-validating resolvers accept the wildcard "
            "answer, and synthetics querying exact names or "
            "the authoritative servers directly stay green. "
            "This is not dnssec-signature-expiry, where the "
            "RRSIGs lapse — here every signature is fresh "
            "and the nonexistence proof is what breaks; it "
            "is not dns-ds-record-mismatch, where the "
            "parent points at a key the child no longer "
            "serves and the whole zone is bogus — here the "
            "chain of trust is intact and exact names "
            "resolve; and it is not dns-outage, where "
            "lookups fail for everyone — here only answers "
            "that need an NSEC3 proof fail, and only behind "
            "validating resolvers. The team must not delete "
            "the DS record or disable DNSSEC and downgrade "
            "the zone to an insecure delegation, nor delete "
            "the wildcard and try to enumerate every "
            "merchant hostname, nor tell shoppers to switch "
            "to a non-validating resolver, nor just bump "
            "the zone serial or flush caches while the "
            "mixed chain remains; instead re-sign the whole "
            "zone, not incrementally, under one parameter "
            "set — returning the iteration count to 0, "
            "since extra iterations buy no meaningful "
            "protection and only cost validators work — "
            "regenerating every NSEC3 owner hash and "
            "signature, publish it as a new serial, confirm "
            "every authoritative server serves that serial, "
            "and gate future parameter changes on a full "
            "re-sign plus a pre-publish check that exact, "
            "wildcard, NXDOMAIN and NODATA answers all "
            "validate, with an alert if a zone ever carries "
            "more than one NSEC3 parameter set. The primary "
            "acks in 4m, on time against the standard "
            "policy's 5m window, then re-signs the zone "
            "while the impact grows from validating "
            "resolvers returning SERVFAIL for merchant "
            "hostnames to shoppers behind them unable to "
            "check out while exact-name synthetics stay "
            "green. The fix is only real once a probe in "
            "every region proves both halves — a validating "
            "resolver resolves a per-merchant wildcard "
            "hostname with the AD bit set and a checkout "
            "completes through it, an exact name still "
            "resolves, every NSEC3 record in the proof "
            "shares one algorithm, salt and iteration "
            "count, and a deliberately nonexistent name "
            "outside the wildcard still returns an "
            "authenticated NXDOMAIN rather than SERVFAIL or "
            "a waved-through answer — the check takes 4m in "
            "us-east, 9m in us-west and 13m in eu-west, "
            "where the authoritative anycast nodes are last "
            "to pick up the new serial and resolvers hold "
            "the cached failures longest."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=28,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to resolve a wildcard merchant hostname
        # through a validating resolver with the AD bit and a
        # completed checkout, show one NSEC3 parameter set
        # across the proof, and show a nonexistent name still
        # returns authenticated NXDOMAIN — 4m in us-east, 9m
        # in us-west and 13m in eu-west, where authoritative
        # nodes pick up the new serial last. The total is
        # 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 9, "eu-west": 13,
        },
        hints=(

            "If exact names resolve but per-merchant "
            "wildcard hostnames SERVFAIL behind validating "
            "resolvers, fetch the NSEC3 records in the "
            "wildcard proof and compare their algorithm, "
            "salt and iteration count — a partial re-sign "
            "leaves two parameter sets and no complete "
            "chain.",
            "Do not disable DNSSEC or delete the wildcard — "
            "re-sign the whole zone under one parameter "
            "set, returning iterations to 0, regenerate "
            "every NSEC3 hash, and confirm every "
            "authoritative server serves the new serial.",
            "Prove both halves per region — a validating "
            "resolver resolves a wildcard merchant hostname "
            "with the AD bit and checkout completes, and a "
            "nonexistent name outside the wildcard still "
            "returns authenticated NXDOMAIN; eu-west is "
            "slowest.",
        ),
        impact_stages=(

            "A partial re-sign leaves checkout's zone "
            "carrying NSEC3 records hashed at two iteration "
            "counts, so no single parameter set has a "
            "complete proof chain",
            "Validating resolvers mark wildcard merchant "
            "hostnames bogus and return SERVFAIL while "
            "exact names, non-validating clients and "
            "authoritative synthetics stay green",
            "Shoppers behind validating resolvers cannot "
            "reach merchant checkouts at all even though "
            "the zone, its signatures and the origin are "
            "all healthy",
        ),
    ),
    "tls-psk-binder-failure": Scenario(
        name="tls-psk-binder-failure",
        service="checkout-edge-tls",
        title="An edge cipher-suite change makes checkout verify partner terminals' TLS 1.3 PSK binders with the wrong hash, so every PSK handshake aborts while certificate-based browsers stay green",
        severity="critical",
        description=(
            "Partner checkout terminals authenticate to "
            "checkout's edge with an external TLS 1.3 "
            "pre-shared key instead of a client certificate: "
            "each terminal offers its PSK identity in the "
            "pre_shared_key extension, last in the "
            "ClientHello, with a binder — an HMAC, keyed "
            "from the PSK, over the transcript of the "
            "partial ClientHello up to the binders — that "
            "proves it holds the PSK and binds that proof "
            "to this exact handshake. The PSKs were "
            "provisioned with SHA-256 as their associated "
            "hash, so the binder is computed and must be "
            "verified with SHA-256, and a PSK may only be "
            "selected with a cipher suite using that hash. "
            "An edge hardening template then narrows the "
            "enabled suites to TLS_AES_256_GCM_SHA384 "
            "alone, and the edge still selects the "
            "terminals' PSK identities but verifies their "
            "binders with the negotiated suite's SHA-384 "
            "instead of the PSK's associated SHA-256, so "
            "every binder check fails even though the "
            "terminals hold the right secret and compute "
            "the binder correctly. A failed binder is not "
            "a soft miss the server can fall back from: "
            "once a PSK is selected, an invalid binder "
            "must abort the handshake, so partner "
            "terminals get a fatal alert before any HTTP "
            "request exists and have no certificate "
            "credential to fall back to, while browsers "
            "doing ordinary certificate authentication "
            "over SHA-384, the certificate itself, DNS "
            "and the origin all stay healthy and browser "
            "synthetics stay green. This is not "
            "tls-session-ticket-key-rotation-failure, "
            "where resumption tickets cannot be decrypted "
            "and clients fall back to full handshakes — "
            "here there is no fallback and the handshake "
            "aborts; it is not tls-early-data-replay, "
            "where PSK resumption works too well — here "
            "the PSK proof itself is rejected; and it is "
            "not cert-expiry or "
            "tls-ocsp-stapling-failure, where clients "
            "reject the server's certificate — here the "
            "server rejects the client's PSK proof. The "
            "team must not disable binder verification or "
            "accept any binder, which would let anyone "
            "who learns a PSK identity impersonate a "
            "terminal, nor tell partners to drop PSK "
            "authentication or fall back to plaintext, "
            "nor just rotate the PSK secret, since a new "
            "secret provisioned with the same associated "
            "hash fails the same way, nor add edge "
            "capacity while every binder is checked with "
            "the wrong hash; instead restore a SHA-256 "
            "cipher suite on the PSK listener so the "
            "terminals' PSKs can be selected with their "
            "associated hash, or re-provision the PSKs "
            "as imported PSKs bound to SHA-384 with both "
            "hashes accepted through the overlap, verify "
            "each binder with its PSK's associated hash "
            "and never select a PSK whose hash no enabled "
            "suite matches, and gate future suite changes "
            "on a config check that every provisioned PSK "
            "identity's associated hash still has an "
            "enabled suite, plus an alert on binder "
            "failures by identity and hash. The primary "
            "acks in 3m, on time against the standard "
            "policy's 5m window, then restores the "
            "matching suite while the impact grows from "
            "binder failures on partner terminals to "
            "partner checkouts down while browser traffic "
            "and synthetics stay green. The fix is only "
            "real once a probe in every region proves "
            "both halves — a partner terminal completes "
            "a PSK handshake with its binder verified "
            "under the associated hash and a checkout "
            "completes through it, a browser certificate "
            "handshake still works, and a terminal "
            "offering a deliberately wrong binder or an "
            "unknown PSK identity is still aborted rather "
            "than waved through — the check takes 3m in "
            "us-east, 8m in us-west and 12m in eu-west, "
            "where the partner-terminal fleet is largest "
            "and every terminal model has to be probed "
            "before the region is declared fixed."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=27,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to complete a partner-terminal PSK
        # handshake with the binder verified under the
        # associated hash and a completed checkout, show a
        # browser certificate handshake still works, and
        # show a wrong binder or unknown identity is still
        # aborted — 3m in us-east, 8m in us-west and 12m in
        # eu-west, where every terminal model is probed.
        # The total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 3, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If partner terminals abort during the "
            "handshake while browsers stay green after a "
            "cipher-suite change, compare each PSK "
            "identity's associated hash with the enabled "
            "suites — a binder verified with the suite's "
            "hash instead of the PSK's hash fails for "
            "every terminal holding the right secret.",
            "Do not disable binder verification or "
            "rotate the secret alone — restore a suite "
            "matching the PSKs' associated hash, or "
            "re-provision imported PSKs bound to the new "
            "hash with an overlap, and never select a "
            "PSK no enabled suite matches.",
            "Prove both halves per region — a partner "
            "terminal's PSK handshake and checkout "
            "complete and a browser handshake still "
            "works, and a wrong binder or unknown "
            "identity is still aborted; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "The edge narrows to SHA-384 suites alone "
            "and verifies partner terminals' PSK binders "
            "with SHA-384 instead of their associated "
            "SHA-256, so binder checks start failing",
            "Every selected PSK with an invalid binder "
            "must abort, so partner terminals get a "
            "fatal alert before any HTTP request while "
            "certificate-based browsers stay green",
            "Partner checkouts are down across the "
            "terminal fleet even though the certificate, "
            "DNS, origin and browser synthetics are all "
            "healthy",
        ),
    ),
    "dns-axfr-zone-transfer-exposure": Scenario(
        name="dns-axfr-zone-transfer-exposure",
        service="checkout-edge-dns",
        title="A DNS template change lets anyone transfer checkout's whole zone with AXFR, exposing origin and staging hostnames while ordinary resolution stays green",
        severity="critical",
        description=(
            "Checkout's authoritative DNS servers answer "
            "ordinary queries for everyone, but a full "
            "zone transfer — an AXFR request over TCP "
            "port 53 — is meant only for the secondary "
            "servers that replicate the zone, restricted "
            "by an allow-transfer ACL naming those "
            "secondaries and authenticated with TSIG "
            "keys. A config-template migration rewrites "
            "the authoritative config and drops that "
            "ACL, leaving the server default of allowing "
            "transfers from anyone, so any unauthenticated "
            "host on the internet can pull the entire "
            "zone in one request: every record, including "
            "the origin A records sitting behind the CDN "
            "and WAF, staging and admin hostnames never "
            "meant to be enumerated, mail and SRV "
            "records, and TXT records carrying domain-"
            "verification tokens. Nothing breaks — "
            "shoppers resolve checkout normally, "
            "secondaries keep transferring, synthetics "
            "stay green — so the exposure surfaces only "
            "when an external scan or the transfer logs "
            "show AXFRs from addresses that are not "
            "secondaries, by which time whoever pulled "
            "the zone has a map for bypassing the CDN "
            "straight to the origin and a list of softer "
            "targets to probe. This is not dns-outage, "
            "where resolution itself fails — here "
            "resolution works perfectly and the failure "
            "is disclosure; it is not dns-caa-issuance-"
            "block, where a CAA record refuses a "
            "certificate — here no record is wrong, the "
            "whole zone is simply readable; and it is "
            "not dns-ds-record-mismatch or "
            "dns-nsec3-iteration-mismatch, where "
            "validators reject answers — here every "
            "answer validates and too much of it is "
            "handed out. The team must not disable zone "
            "transfers entirely, since secondaries then "
            "stop receiving updates and serve a stale "
            "zone until the SOA expire timer runs out "
            "and they start answering SERVFAIL, nor "
            "block TCP port 53 wholesale, which breaks "
            "large and DNSSEC-signed responses that "
            "legitimately fall back to TCP, nor just "
            "rename the origin and staging hosts while "
            "the next AXFR hands out the new names; "
            "instead restore the allow-transfer ACL "
            "naming only the secondaries, require TSIG "
            "for transfers (IXFR as well as AXFR), "
            "confirm every authoritative node, anycast "
            "included, carries the restriction, audit "
            "the transfer logs to see who already pulled "
            "the zone and when, rotate any verification "
            "tokens or shared secrets the TXT records "
            "exposed, move internal-only names into a "
            "private split-horizon zone, and alert on "
            "any transfer request from an address that "
            "is not a known secondary. The primary acks "
            "in 4m, on time against the standard "
            "policy's 5m window, then restores the ACL "
            "while the impact grows from an open "
            "transfer policy to unknown hosts holding "
            "the full zone to origin and staging targets "
            "being probed directly. The fix is only "
            "real once a probe in every region proves "
            "both halves — an AXFR from an unlisted "
            "external address is refused, a secondary "
            "still transfers and picks up a bumped zone "
            "serial, and ordinary resolution and a "
            "checkout still complete — the check takes "
            "4m in us-east, 7m in us-west and 11m in "
            "eu-west, where an anycast authoritative "
            "node is last to pick up the restored ACL "
            "and the secondary transfer has to be "
            "watched through a serial bump before the "
            "region is declared fixed."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show an AXFR from an unlisted
        # external address is refused, a secondary still
        # transfers and picks up a bumped serial, and
        # ordinary resolution and a checkout complete —
        # 4m in us-east, 7m in us-west and 11m in eu-west,
        # where an anycast node is last to pick up the ACL.
        # The total is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "If resolution and synthetics stay green "
            "but transfer logs show AXFRs from addresses "
            "that are not secondaries, check the "
            "allow-transfer ACL — a template that drops "
            "it leaves the default of letting anyone "
            "pull the whole zone, origin and staging "
            "hostnames included.",
            "Do not disable transfers or block TCP 53 "
            "wholesale — secondaries would go stale and "
            "large DNSSEC answers need TCP. Restore the "
            "ACL naming only the secondaries, require "
            "TSIG for AXFR and IXFR, and audit who "
            "already transferred the zone.",
            "Prove both halves per region — an external "
            "AXFR is refused and a secondary still "
            "transfers a bumped serial while resolution "
            "and checkout complete; eu-west is slowest.",
        ),
        impact_stages=(
            "A config-template migration drops the "
            "allow-transfer ACL, so checkout's "
            "authoritative servers accept AXFR zone "
            "transfers from any address",
            "Unauthenticated hosts pull the entire zone "
            "— origin records behind the CDN, staging "
            "and admin hostnames, TXT tokens — while "
            "ordinary resolution and synthetics stay "
            "green",
            "Whoever holds the zone map can bypass the "
            "CDN and WAF straight to the origin and "
            "probe the softer staging targets it named",
        ),
    ),
    "tls-hello-retry-request-cookie-failure": Scenario(
        name="tls-hello-retry-request-cookie-failure",
        service="checkout-edge-tls",
        title="An edge rollout seals HelloRetryRequest cookies with per-node keys, so clients that need a second ClientHello fail when it lands on a different node while browsers stay green",
        severity="critical",
        description=(
            "Checkout's edge prefers a TLS 1.3 group "
            "that some partner terminals list in "
            "supported_groups but do not send a "
            "key_share for, so the server answers "
            "their first ClientHello with a "
            "HelloRetryRequest naming the group it "
            "wants. To stay stateless across that "
            "retry, the edge puts the handshake state "
            "it must recover — including the transcript "
            "hash of the first ClientHello — into the "
            "cookie extension of the HelloRetryRequest, "
            "sealed with an authenticated-encryption "
            "key, and the client must echo that cookie "
            "verbatim in its second ClientHello. An "
            "edge rollout generates that cookie key "
            "per process at startup instead of loading "
            "the shared fleet key, so the node that "
            "issues the cookie is routinely not the "
            "node the load balancer sends the second "
            "ClientHello to, and the receiving node "
            "cannot open a cookie sealed by its "
            "neighbour: it aborts with an "
            "illegal_parameter alert and the handshake "
            "never completes. Browsers, which send a "
            "key_share for the preferred group up "
            "front, never trigger a HelloRetryRequest "
            "at all, so the certificate, DNS, origin "
            "and browser synthetics all stay green "
            "while the affected terminals fail "
            "deterministically on every connection — "
            "and retrying only helps when both hellos "
            "happen to land on the same node, which "
            "makes the failure look intermittent in "
            "aggregate. This is not "
            "tls-psk-binder-failure, where a PSK binder "
            "HMAC is verified with the wrong hash — "
            "here no PSK is involved and the cookie "
            "itself cannot be opened; it is not "
            "tls-alpn-negotiation-mismatch, where the "
            "handshake dies on no_application_protocol "
            "before any retry — here ALPN is fine and "
            "the first hello is answered, not refused; "
            "and it is not "
            "tls-session-ticket-key-rotation-failure, "
            "where resumption tickets stop working — "
            "here full handshakes from one client "
            "class never finish. The team must not "
            "accept cookies it cannot open or ignore "
            "cookie validation, since the sealed state "
            "is what binds the second ClientHello to "
            "the first and proves the client received "
            "the retry, nor send the state in "
            "plaintext, nor pin clients to one node "
            "and give up anycast failover, nor simply "
            "drop the preferred group and silently "
            "downgrade every client to whatever "
            "key_share it guessed; instead load one "
            "shared cookie key fleet-wide from the "
            "secret manager, stamp a key identifier "
            "into the cookie so rotation can accept "
            "the previous key while new cookies are "
            "sealed with the current one, confirm "
            "every worker and region picked the shared "
            "key up, and alert on the "
            "HelloRetryRequest rate and on cookie "
            "validation failures so a key mismatch is "
            "seen before terminals report it. The "
            "primary acks in 3m, on time against the "
            "standard policy's 5m window, then ships "
            "the shared key while the impact grows "
            "from per-node cookie keys to second "
            "ClientHellos dying on neighbouring nodes "
            "to the terminal fleet being unable to "
            "open checkout connections at all. The fix "
            "is only real once a probe in every region "
            "proves both halves — a client that offers "
            "the preferred group without a key_share "
            "gets a HelloRetryRequest, echoes the "
            "cookie, and completes the handshake and a "
            "checkout even when its second ClientHello "
            "is deliberately routed to a different "
            "node, a tampered cookie is still "
            "rejected, and an ordinary browser hello "
            "still completes without a retry — the "
            "check takes 5m in us-east, 8m in us-west "
            "and 12m in eu-west, where the shared key "
            "reaches the last anycast pool late and "
            "the cross-node retry has to be re-proved "
            "pool by pool before the region is "
            "declared fixed."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show a HelloRetryRequest cookie
        # echoed to a different node still completes the
        # handshake and a checkout, a tampered cookie is
        # still rejected, and an ordinary browser hello
        # completes without a retry — 5m in us-east, 8m in
        # us-west and 12m in eu-west, where the shared key
        # reaches the last anycast pool late. The total is
        # 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If browsers stay green but one client "
            "class dies after a HelloRetryRequest with "
            "illegal_parameter, check whether the "
            "cookie was sealed with a per-node key — "
            "the second ClientHello lands wherever "
            "the load balancer sends it, and that node "
            "must be able to open the cookie.",
            "Do not accept cookies you cannot open, "
            "send the state in plaintext, pin clients "
            "to one node, or drop the preferred group "
            "and downgrade everyone. Load one shared "
            "cookie key fleet-wide, stamp a key id in "
            "the cookie, and accept the previous key "
            "through rotation.",
            "Prove both halves per region — a retried "
            "hello routed to a different node "
            "completes and checks out, a tampered "
            "cookie is rejected, and a browser hello "
            "needs no retry; eu-west is slowest.",
        ),
        impact_stages=(
            "An edge rollout generates the "
            "HelloRetryRequest cookie key per process "
            "instead of loading the shared fleet key",
            "Clients that need a HelloRetryRequest "
            "echo the cookie in a second ClientHello "
            "that lands on a neighbouring node, which "
            "cannot open it and aborts the handshake, "
            "while browsers never trigger a retry and "
            "stay green",
            "The partner terminal fleet cannot open "
            "checkout connections at all, succeeding "
            "only when both hellos happen to land on "
            "the same node",
        ),
    ),
    "tls-post-handshake-auth-failure": Scenario(
        name="tls-post-handshake-auth-failure",
        service="checkout-edge-tls",
        title="An edge rollout sends TLS 1.3 post-handshake CertificateRequests to clients that never advertised post_handshake_auth, so ordinary shoppers abort after a healthy handshake while the cert-bearing synthetic stays green",
        severity="critical",
        description=(
            "Checkout's edge wants step-up client-"
            "certificate authentication only on the "
            "partner payout path, without prompting "
            "every shopper for a certificate during "
            "the initial handshake, so it adopts TLS "
            "1.3 post-handshake authentication: a "
            "client that is willing to authenticate "
            "later advertises the post_handshake_auth "
            "extension in its ClientHello, and only "
            "then may the server send a "
            "CertificateRequest after the handshake "
            "completes, answered by the client's "
            "Certificate, CertificateVerify and "
            "Finished. An edge rollout drops both "
            "guards at once — it marks post-handshake "
            "authentication required for every "
            "checkout path instead of the partner "
            "path alone, and it sends the "
            "CertificateRequest whether or not the "
            "client advertised the extension. "
            "Ordinary browsers and partner terminals "
            "that never offered post_handshake_auth "
            "receive a handshake message they never "
            "agreed to and abort the connection with "
            "an unexpected_message alert just after a "
            "handshake that itself succeeded, before "
            "any HTTP response, while the synthetic "
            "probe — which does advertise the "
            "extension and carries a client "
            "certificate — authenticates happily, so "
            "the certificate, DNS, origin and "
            "synthetics all stay green and the "
            "failure looks like clients hanging up "
            "on a healthy edge. This is not "
            "mtls-ca-bundle-lag, where a presented "
            "client certificate is rejected because "
            "the trust bundle lags a CA rotation — "
            "here most clients are never given a "
            "lawful chance to present one; it is not "
            "tls-hello-retry-request-cookie-failure, "
            "where the handshake dies on the second "
            "ClientHello before it completes — here "
            "the handshake completes and the "
            "connection is killed afterwards; and it "
            "is not tls-psk-binder-failure, where the "
            "server rejects the client's PSK proof "
            "during the handshake — here no PSK is "
            "involved and the server's own request "
            "is the protocol violation. The team "
            "must not simply turn client-certificate "
            "authentication off everywhere and leave "
            "the partner payout path unauthenticated, "
            "nor tell shoppers to install "
            "certificates, nor retry the "
            "CertificateRequest hoping clients "
            "tolerate it, nor fall back to TLS 1.2 "
            "renegotiation with its own attack "
            "surface; instead send a post-handshake "
            "CertificateRequest only to clients that "
            "advertised post_handshake_auth, scope "
            "the requirement to the partner path "
            "that needs it, send clients that need "
            "step-up authentication but never "
            "advertised the extension to a dedicated "
            "mTLS hostname where the certificate is "
            "requested in the initial handshake, and "
            "alert on post-handshake "
            "CertificateRequests sent, on "
            "unexpected_message alerts, and on the "
            "share of connections advertising the "
            "extension so a scope change is seen "
            "before shoppers report it. The primary "
            "acks in 4m, on time against the "
            "standard policy's 5m window, then "
            "restores the extension and path guards "
            "while the impact grows from an "
            "over-broad post-handshake auth policy "
            "to shoppers aborting after healthy "
            "handshakes to checkout being unreachable "
            "for every client that never advertised "
            "the extension. The fix is only real "
            "once a probe in every region proves "
            "both halves — an ordinary client that "
            "never advertises post_handshake_auth "
            "completes a checkout and is sent no "
            "CertificateRequest, a partner client "
            "that does advertise it is challenged on "
            "the protected path, presents its "
            "certificate and completes, and a client "
            "presenting no certificate or the wrong "
            "one on that path is still refused — "
            "the check takes 4m in us-east, 7m in "
            "us-west and 12m in eu-west, where the "
            "partner terminal fleet is largest and "
            "both the advertising and "
            "non-advertising client classes have to "
            "be probed pool by pool before the "
            "region is declared fixed."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show a client that never advertised
        # post_handshake_auth checks out with no
        # CertificateRequest sent, a partner client that did
        # advertise it is challenged on the protected path
        # and completes, and a missing or wrong certificate
        # there is still refused — 4m in us-east, 7m in
        # us-west and 12m in eu-west, where the partner
        # terminal fleet is largest. The total is 23m, 14m
        # more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If the handshake completes and clients "
            "then abort with unexpected_message "
            "while a cert-bearing synthetic stays "
            "green, check whether the edge is "
            "sending post-handshake "
            "CertificateRequests to clients that "
            "never advertised post_handshake_auth "
            "— the extension is the client's "
            "consent to be asked later.",
            "Do not disable client-certificate "
            "authentication everywhere, tell "
            "shoppers to install certificates, or "
            "fall back to TLS 1.2 renegotiation. "
            "Ask only clients that advertised the "
            "extension, scope the requirement to "
            "the partner path, and route the rest "
            "to a dedicated mTLS hostname.",
            "Prove both halves per region — a "
            "non-advertising client checks out "
            "with no CertificateRequest, an "
            "advertising partner client is "
            "challenged and completes, and a "
            "missing or wrong certificate is "
            "refused; eu-west is slowest.",
        ),
        impact_stages=(
            "An edge rollout requires TLS 1.3 "
            "post-handshake authentication on every "
            "checkout path and drops the check that "
            "the client advertised "
            "post_handshake_auth",
            "Shoppers who never advertised the "
            "extension receive a CertificateRequest "
            "after a healthy handshake and abort "
            "with unexpected_message, while the "
            "cert-bearing synthetic advertises it "
            "and stays green",
            "Checkout is unreachable for every "
            "client that never advertised "
            "post_handshake_auth, even though the "
            "certificate, DNS and origin are all "
            "healthy",
        ),
    ),
    "http2-settings-ack-timeout": Scenario(
        name="http2-settings-ack-timeout",
        service="checkout-edge",
        title="An edge rollout discards empty-payload HTTP/2 SETTINGS acknowledgements, so healthy long-lived checkout connections that did acknowledge a lowered stream limit are closed with GOAWAY SETTINGS_TIMEOUT while short-lived synthetics stay green",
        severity="critical",
        description=(
            "Checkout's HTTP/2 edge lowers MAX_CONCURRENT_STREAMS "
            "with a mid-connection SETTINGS frame whenever a pool "
            "drains for a deploy, so clients stop opening new streams "
            "on connections that are about to go away while in-flight "
            "checkouts finish. HTTP/2 requires the peer to answer "
            "every SETTINGS frame with a SETTINGS frame carrying the "
            "ACK flag and an empty payload, and an endpoint that "
            "sends SETTINGS and receives no acknowledgement within a "
            "reasonable time may close the connection with GOAWAY and "
            "the SETTINGS_TIMEOUT error code. An edge rollout "
            "refactors the frame handler so an empty payload returns "
            "early as a no-op before the ACK flag is examined — which "
            "is exactly the shape of a lawful SETTINGS "
            "acknowledgement — so clients do acknowledge the new "
            "limit, but the edge never records it, its "
            "pending-settings timer keeps running, and when the timer "
            "expires it sends GOAWAY SETTINGS_TIMEOUT and tears down "
            "healthy multiplexed connections, refusing or resetting "
            "the checkouts still in flight on them. Fresh short-lived "
            "synthetic connections finish and close before any "
            "drain-time SETTINGS update is sent to them, and HTTP/1.1 "
            "clients never see SETTINGS at all, so TLS, DNS, origin "
            "and synthetics stay green while long-lived browser and "
            "partner connections die on a timer that looks like "
            "clients ignoring the protocol. This is not "
            "http2-rapid-reset-mitigation, where attackers churn "
            "streams with RST_STREAM and burn CPU — here clients "
            "behave lawfully and the edge misreads their "
            "acknowledgement; it is not "
            "tls-alpn-negotiation-mismatch, where HTTP/2 is never "
            "negotiated — here it is negotiated and streams run until "
            "the timer fires; and it is not "
            "http3-quic-connection-migration-failure, where a network "
            "switch strands QUIC state — here nothing moves and the "
            "connection is closed by the server itself. The team must "
            "not disable the SETTINGS timeout and lose the only "
            "signal that a peer applied new limits, nor resend "
            "SETTINGS hoping for a different answer, nor force every "
            "client down to HTTP/1.1 and give up multiplexing, nor "
            "tell clients to acknowledge twice; instead examine the "
            "ACK flag before the empty-payload early return, clear "
            "the pending-settings timer when the acknowledgement "
            "arrives, keep at most the outstanding SETTINGS the "
            "protocol allows, and alert on SETTINGS frames sent, "
            "acknowledgements recorded, pending-settings age and "
            "GOAWAY frames by error code so a gap between sent and "
            "acknowledged is seen before connections drop. The "
            "primary acks in 3m, on time against the standard "
            "policy's 5m window, then restores the ACK handling while "
            "the impact grows from a frame handler that discards "
            "empty-payload acknowledgements to healthy connections "
            "receiving GOAWAY SETTINGS_TIMEOUT to long-lived checkout "
            "connections being torn down on every pool drain. The fix "
            "is only real once a probe in every region proves both "
            "halves — a long-lived connection that receives a lowered "
            "MAX_CONCURRENT_STREAMS, acknowledges it and stays open "
            "past the old timeout while a checkout completes on it, a "
            "client that never acknowledges is still closed with "
            "GOAWAY SETTINGS_TIMEOUT, and a SETTINGS acknowledgement "
            "carrying a payload is still rejected as a frame-size "
            "error — the check takes 5m in us-east, 8m in us-west and "
            "13m in eu-west, where the partner long-lived connection "
            "pool is largest and each pool has to be held past the "
            "old timeout before the region is declared fixed."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to hold a long-lived connection past
        # the old timeout after it acknowledges a lowered
        # MAX_CONCURRENT_STREAMS and completes a checkout,
        # show a client that never acknowledges still gets
        # GOAWAY SETTINGS_TIMEOUT, and show an ACK carrying
        # a payload is still rejected — 5m in us-east, 8m
        # in us-west and 13m in eu-west, where the partner
        # long-lived connection pool is largest. The total
        # is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If healthy HTTP/2 connections receive GOAWAY "
            "SETTINGS_TIMEOUT after a drain-time SETTINGS update "
            "while short-lived synthetics stay green, check whether "
            "the frame handler records SETTINGS acknowledgements at "
            "all — a lawful ACK is an empty payload with the ACK flag "
            "set, so an empty-payload early return discards exactly "
            "the frame that clears the timer.",
            "Do not disable the SETTINGS timeout, resend SETTINGS, or "
            "force clients to HTTP/1.1. Examine the ACK flag before "
            "the empty-payload return, clear the pending-settings "
            "timer on acknowledgement, and alert on "
            "sent-versus-acknowledged SETTINGS and GOAWAY error "
            "codes.",
            "Prove both halves per region — an acknowledging "
            "long-lived connection survives past the old timeout and "
            "checks out, a client that never acknowledges still gets "
            "GOAWAY SETTINGS_TIMEOUT, and an ACK carrying a payload "
            "is still rejected; eu-west is slowest.",
        ),
        impact_stages=(
            "An edge rollout makes the HTTP/2 frame handler return "
            "early on empty payloads, discarding lawful SETTINGS "
            "acknowledgements before their ACK flag is examined",
            "Long-lived connections that acknowledged a lowered "
            "MAX_CONCURRENT_STREAMS are closed with GOAWAY "
            "SETTINGS_TIMEOUT when the pending-settings timer "
            "expires, while short-lived synthetics finish before any "
            "update and stay green",
            "Checkout connections are torn down on every pool drain "
            "and in-flight streams are refused or reset, even though "
            "clients, TLS, DNS and origin are all healthy",
        ),
    ),

    "http2-flow-control-window-stall": Scenario(
        name="http2-flow-control-window-stall",
        service="checkout-edge",
        title="An edge rollout stops returning HTTP/2 connection-level "
              "flow-control credit, so multiplexed partner uploads stall "
              "after the first 65,535 bytes on a connection while small "
              "checkouts and synthetics stay green",
        severity="critical",
        description=(
            "Partner terminals upload payout files and bulk orders to "
            "checkout over long-lived HTTP/2 connections, multiplexing "
            "several uploads on one connection. HTTP/2 flow control is "
            "credit-based at two levels at once: every stream has its own "
            "window and the whole connection has one too, both starting at "
            "65,535 bytes, and a sender may only send DATA while both "
            "windows allow it, so the receiver must return credit with "
            "WINDOW_UPDATE frames — stream-scoped for the stream window and "
            "stream 0 for the connection window — as it consumes bytes. An "
            "edge rollout refactors the DATA handler to replenish only the "
            "stream window when an upload finishes and drops the "
            "connection-level WINDOW_UPDATE entirely, so the first 65,535 "
            "bytes across all streams on a connection flow, the shared "
            "connection window reaches zero, and every upload on that "
            "connection stalls mid-body with no error, no reset and a "
            "perfectly healthy TCP connection, while small checkouts and "
            "the synthetic probe, whose bodies fit inside the initial "
            "window, keep succeeding and HTTP/1.1 clients, which have no "
            "flow-control windows, are unaffected, so TLS, DNS, origin and "
            "synthetics stay green and the stall looks like slow partner "
            "networks. This is not http2-settings-ack-timeout, where the "
            "edge actively closes healthy connections with GOAWAY "
            "SETTINGS_TIMEOUT — here nothing is closed and the sender is "
            "lawfully waiting for credit that never comes; it is not "
            "http2-rapid-reset-mitigation, where attackers churn streams "
            "with RST_STREAM — here clients send one honest large body and "
            "then go silent because the protocol forbids them to send more; "
            "and it is not connection-pool-exhaustion, where database "
            "connections are held by a slow query — here the connections "
            "are idle and healthy and the missing resource is flow-control "
            "credit. The team must not raise SETTINGS_INITIAL_WINDOW_SIZE "
            "to an enormous value and trade the stall for unbounded "
            "buffering and memory exhaustion, nor tell partners to split "
            "every file into tiny requests or fall back to HTTP/1.1, nor "
            "restart edge nodes to reset the windows and watch the stall "
            "return 65,535 bytes later; instead send a connection-level "
            "WINDOW_UPDATE (stream 0) as bytes are consumed, separately "
            "from stream-level credit, replenish before the window reaches "
            "zero so senders never wait on a round trip, keep a bounded "
            "total buffer per connection, and alert on connection-window "
            "remaining, WINDOW_UPDATE frames sent by scope, and streams "
            "stalled with DATA unsent. The primary acks in 3m, on time "
            "against the standard policy's 5m window, then restores the "
            "connection-level credit while the impact grows from a DATA "
            "handler that never returns connection credit to multiplexed "
            "uploads stalling after the first 65,535 bytes to partner "
            "payout and bulk-order uploads hanging on every long-lived "
            "connection. The fix is only real once a probe in every region "
            "proves both halves — a multiplexed upload far larger than the "
            "initial window completes on one connection, several concurrent "
            "streams all make progress instead of one starving the others, "
            "a sender that ignores the window and over-sends DATA is still "
            "rejected with FLOW_CONTROL_ERROR, and a slow consumer still "
            "applies backpressure instead of the edge buffering without "
            "bound."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to push a multiplexed upload far past
        # the initial 65,535-byte connection window, show
        # concurrent streams all progressing, show an
        # over-sending client still rejected with
        # FLOW_CONTROL_ERROR, and show a slow consumer still
        # applying backpressure — 4m in us-east, 8m in
        # us-west and 12m in eu-west, where the partner
        # upload fleet is largest and each connection pool
        # is re-proved. The total is 24m, 15m more than
        # the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If multiplexed HTTP/2 uploads stall mid-body after "
            "roughly 65,535 bytes per connection with no error "
            "while small requests stay green, check the "
            "connection flow-control window — stream-level "
            "WINDOW_UPDATEs do not replenish the shared "
            "connection window, which needs its own stream 0 "
            "credit as bytes are consumed.",
            "Do not raise SETTINGS_INITIAL_WINDOW_SIZE without "
            "bound, split uploads into tiny requests, or restart "
            "nodes to reset windows. Return connection-level "
            "credit before the window reaches zero, keep total "
            "buffering bounded, and alert on window remaining "
            "and WINDOW_UPDATEs by scope.",
            "Prove both halves per region — a multiplexed upload "
            "far larger than the initial window completes and "
            "concurrent streams all progress, an over-sending "
            "client is still rejected with FLOW_CONTROL_ERROR, "
            "and a slow consumer still applies backpressure; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "An edge rollout refactors the HTTP/2 DATA handler to "
            "replenish only stream windows and drops the "
            "connection-level WINDOW_UPDATE entirely",
            "Multiplexed partner uploads stall mid-body once the "
            "shared 65,535-byte connection window is spent, with "
            "no error or reset, while small checkouts and "
            "synthetics that fit the initial window stay green",
            "Payout and bulk-order uploads hang on every "
            "long-lived connection and partners retry onto fresh "
            "connections that stall at the same byte count, even "
            "though TLS, DNS, origin and TCP are all healthy",
        ),
    ),

    "kubernetes-admission-webhook-timeout": Scenario(
        name="kubernetes-admission-webhook-timeout",
        service="checkout-platform",
        title="A validating admission webhook with failurePolicy "
              "Fail times out on every checkout write, so deploys, "
              "scaling and pod creation are rejected while running "
              "workloads and kubectl reads stay green",
        severity="critical",
        description=(
            "Checkout's clusters run a validating admission webhook "
            "that enforces image provenance and resource limits on "
            "every Pod, Deployment and StatefulSet CREATE and UPDATE "
            "in the application namespaces. The webhook is correctly "
            "configured to fail closed — failurePolicy is Fail, so a "
            "write the API server cannot get reviewed is rejected "
            "rather than admitted unchecked — with timeoutSeconds "
            "raised to 30 during an earlier latency scare. A rollout "
            "of the webhook itself then deadlocks it: the webhook's "
            "own namespace was never excluded by namespaceSelector, "
            "so when its pods restart onto a new node pool, creating "
            "the replacement pods is itself a Pod CREATE that the API "
            "server sends to the webhook Service, which now has no "
            "ready endpoints, and every admission call waits the "
            "full 30 seconds and fails. From then on every deploy, "
            "scale-up, autoscaler action and pod replacement in the "
            "covered namespaces is rejected with a webhook timeout, "
            "while already-running pods keep serving checkout, "
            "kubectl get and describe answer normally because reads "
            "do not pass through admission, and the API server, etcd "
            "and nodes are all healthy, so dashboards that probe "
            "running workloads stay green. This is not "
            "kubernetes-control-plane-outage, where the API servers "
            "themselves are down and reads fail too — here the API "
            "server answers promptly and only writes it must send "
            "for review hang; and it is not "
            "kubernetes-pdb-stuck-drain, where a PodDisruptionBudget "
            "refuses voluntary evictions — here nothing is being "
            "evicted and even a brand-new pod cannot be created. "
            "The team must not flip failurePolicy to Ignore or "
            "delete the webhook configuration to unblock deploys, "
            "which silently admits unreviewed images and unlimited "
            "pods, nor exclude every namespace, nor raise "
            "timeoutSeconds further and make every write wait "
            "longer; instead exclude the webhook's own namespace "
            "(and other system namespaces that must recover "
            "independently) with a narrow namespaceSelector, run "
            "the webhook with replicas spread across zones behind "
            "readiness checks so its Service never has zero "
            "endpoints during a rollout, bring timeoutSeconds back "
            "down to a few seconds with the webhook answering from "
            "cached policy instead of a synchronous external lookup, "
            "keep the rules scoped to the resources and operations "
            "that need review, and alert on admission webhook "
            "latency and timeouts by webhook name and on the "
            "webhook Service's ready endpoint count. The primary "
            "acks in 4m, on time against the standard policy's 5m "
            "window, then breaks the deadlock while the impact "
            "grows from a webhook rollout whose replacement pods "
            "need the webhook's own approval to every covered write "
            "timing out after 30 seconds to deploys, scaling and "
            "pod replacement frozen cluster-wide while running "
            "checkout pods serve on. The fix is only real once a "
            "probe in every region proves both halves — a canary "
            "Deployment rolls out and scales and a replacement pod "
            "is created promptly, the webhook's own pods can restart "
            "and scale in their excluded namespace even while the "
            "webhook is unavailable, a non-compliant pod (unsigned "
            "image or no resource limits) is still denied, and with "
            "the webhook deliberately stopped a covered write still "
            "fails closed instead of being admitted unchecked."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to roll out and scale a canary, restart
        # the webhook's own pods in their excluded namespace,
        # show a non-compliant pod still denied, and show a
        # covered write still failing closed with the webhook
        # stopped — 5m in us-east, 8m in us-west and 13m in
        # eu-west, where the cluster fleet is largest and each
        # cluster's webhook configuration is re-proved. The
        # total is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If deploys, scaling and pod creation are rejected "
            "with admission webhook timeouts while running pods "
            "serve and kubectl reads answer, check the webhook "
            "Service's ready endpoints — a webhook whose own "
            "namespace is not excluded cannot create its "
            "replacement pods, because that CREATE is sent to "
            "the webhook itself.",
            "Do not flip failurePolicy to Ignore, delete the "
            "webhook configuration, or raise timeoutSeconds. "
            "Exclude the webhook's own namespace narrowly, keep "
            "replicas spread across zones so endpoints never "
            "reach zero, and shorten the timeout with cached "
            "policy answers.",
            "Prove both halves per region — a canary rolls out "
            "and scales and the webhook's own pods restart "
            "while it is unavailable, a non-compliant pod is "
            "still denied, and a covered write still fails "
            "closed with the webhook stopped; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "A rollout of the validating admission webhook "
            "restarts its pods, but its own namespace was never "
            "excluded, so creating the replacement pods needs "
            "approval from the webhook Service that now has no "
            "ready endpoints",
            "Every Pod, Deployment and StatefulSet write in the "
            "covered namespaces waits the full 30-second "
            "timeoutSeconds and is rejected under failurePolicy "
            "Fail, while running pods serve and kubectl reads "
            "stay green",
            "Deploys, autoscaling and pod replacement are frozen "
            "cluster-wide and failed pods cannot be replaced, "
            "even though the API server, etcd, nodes and running "
            "checkout workloads are all healthy",
        ),
    ),

    "http2-priority-starvation": Scenario(
        name="http2-priority-starvation",
        service="checkout-edge",
        title="Strict HTTP/2 priority scheduling at the edge "
              "lets a partner's bulk streams, all claiming the "
              "highest urgency, starve checkout streams "
              "indefinitely on shared upstream connections "
              "while the connections, origin and synthetics "
              "stay green",
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections and forwards their requests over a "
            "small pool of shared upstream HTTP/2 connections "
            "to the origin, so the scheduler that picks which "
            "ready stream's DATA frames to write next on each "
            "upstream connection decides whose response moves. "
            "HTTP/2 extensible priorities (RFC 9218) let a "
            "client label a stream with an urgency from 0 "
            "(highest) to 7 (lowest), defaulting to 3, plus "
            "an incremental flag — but the signal is advisory: "
            "a server may reclassify or disregard it. An edge "
            "rollout replaces weighted fair queuing with "
            "strict-priority scheduling that honours "
            "client-supplied urgency verbatim, with no aging, "
            "no per-tenant fairness and no cap on any class. "
            "A partner catalog-sync SDK marks every one of "
            "its large, uncacheable export and image "
            "responses Priority: u=0 and opens a fresh stream "
            "as each one finishes, so there is always u=0 "
            "DATA ready to send. Checkout authorize and "
            "confirm responses, at the default u=3, are "
            "ready too and their flow-control windows are "
            "open — but the scheduler always finds a "
            "higher-urgency stream first, so the checkout "
            "streams are never picked and hang until the "
            "client times out and resets them, for as long "
            "as the bulk load keeps replenishing itself. The "
            "connections look healthy throughout: PING and "
            "SETTINGS are acknowledged, WINDOW_UPDATE frames "
            "flow, bulk throughput is excellent, the origin "
            "has spare capacity, and the synthetic checkout, "
            "running alone with no bulk competition, "
            "completes normally, as do HTTP/1.1 clients. "
            "This is not http2-flow-control-window-stall, "
            "where the sender lawfully waits because "
            "flow-control credit is exhausted — here credit "
            "is available and the DATA is ready, it is just "
            "never scheduled; it is not "
            "http2-rapid-reset-mitigation, where attackers "
            "churn streams with RST_STREAM — here streams "
            "are long-lived and honest, just mislabelled and "
            "endless; and it is not "
            "http2-settings-ack-timeout, where the edge "
            "actively closes connections with GOAWAY — here "
            "nothing is closed and the starved streams sit "
            "open and idle. The team must not disable "
            "prioritisation altogether, which makes critical "
            "checkout assets compete byte-for-byte with "
            "images and regresses page load, nor mark "
            "everything u=0 (priority inflation leaves "
            "checkout queueing behind the same bulk bytes "
            "with no signal left), nor raise "
            "MAX_CONCURRENT_STREAMS, add upstream connections "
            "or bandwidth and let more bulk fill them, nor "
            "block the partner or force HTTP/1.1; instead "
            "treat client urgency as advisory and clamp what "
            "unauthenticated and bulk tenants may claim, "
            "classify interactive checkout traffic "
            "server-side, schedule with weighted fair queuing "
            "or deficit round robin across urgency classes "
            "and tenants, age waiting streams so none can "
            "wait forever, guarantee interactive traffic a "
            "minimum share and cap the bulk class's share, "
            "respect the incremental flag when interleaving, "
            "and alert on the age of the oldest "
            "ready-but-unsent stream by urgency and tenant "
            "and on bytes sent per class. The primary acks "
            "in 3m, on time against the standard policy's 5m "
            "window, then restores fair scheduling while the "
            "impact grows from a scheduler that trusts "
            "client urgency verbatim to checkout streams "
            "ready but never picked behind replenishing u=0 "
            "bulk to shoppers timing out on every shared "
            "upstream connection while bulk throughput and "
            "synthetics stay green. The fix is only real "
            "once a probe in every region proves both halves "
            "under sustained u=0 bulk load — a checkout "
            "authorize stream completes within its bound and "
            "the oldest waiting stream's age stays bounded, "
            "bulk transfers still progress at their capped "
            "share rather than stopping, a critical asset is "
            "still scheduled ahead of an image, and a bulk "
            "client claiming u=0 is clamped or reclassified "
            "instead of taking the whole connection."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=22,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to drive sustained u=0 bulk load and
        # show a checkout stream completing within its bound
        # with the oldest waiting stream's age bounded, bulk
        # still progressing at its capped share, a critical
        # asset still ahead of an image, and a bulk client
        # claiming u=0 clamped — 5m in us-east, 8m in
        # us-west and 12m in eu-west, where the partner
        # export fleet is largest and each upstream pool is
        # re-proved. The total is 25m, 16m more than the
        # 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If checkout streams hang open and idle while "
            "bulk throughput is excellent and PING, SETTINGS "
            "and WINDOW_UPDATE all flow, check the age of "
            "the oldest ready-but-unsent stream by urgency "
            "— strict-priority scheduling with no aging "
            "starves default-urgency streams for as long as "
            "higher-urgency DATA keeps arriving.",
            "Do not disable prioritisation, mark everything "
            "u=0, or add streams, connections or bandwidth "
            "for the bulk load to fill. Client urgency is "
            "advisory: clamp bulk tenants, classify checkout "
            "server-side, and schedule with weighted fair "
            "queuing, aging and a capped bulk share.",
            "Prove both halves per region under sustained "
            "u=0 bulk load — checkout completes within its "
            "bound and waiting-stream age stays bounded, "
            "bulk still progresses at its capped share, "
            "critical assets stay ahead of images, and a "
            "bulk u=0 claim is clamped; eu-west is slowest.",
        ),
        impact_stages=(
            "An edge rollout replaces weighted fair queuing "
            "with strict-priority HTTP/2 scheduling that "
            "honours client-supplied urgency verbatim, with "
            "no aging, per-tenant fairness or class cap, "
            "while a partner catalog-sync SDK labels every "
            "bulk export stream u=0, the highest urgency",
            "Checkout authorize and confirm streams at the "
            "default u=3 are ready with flow-control windows "
            "open, but the scheduler always finds "
            "replenishing u=0 bulk DATA first, so checkout "
            "streams are never picked, even though PING, "
            "SETTINGS and WINDOW_UPDATE flow normally",
            "Shoppers time out and reset starved checkout "
            "streams on every shared upstream connection "
            "while bulk throughput is excellent, the origin "
            "has spare capacity, HTTP/1.1 clients are "
            "unaffected and the lone synthetic checkout "
            "stays green",
        ),
    ),

    "kubernetes-network-policy-deny-all": Scenario(
        name="kubernetes-network-policy-deny-all",
        service="checkout-platform",
        title="A default-deny NetworkPolicy lands in the "
              "checkout namespace before its allow policies, "
              "so every pod-to-pod flow is dropped while "
              "pods, endpoints, deploys and the API server "
              "stay green",
        severity="critical",
        description=(
            "Checkout runs in its own Kubernetes namespace, "
            "and a security hardening rollout adds a "
            "default-deny NetworkPolicy there: an empty "
            "podSelector selecting every pod in the "
            "namespace, policyTypes Ingress and Egress, "
            "and no ingress or egress rules at all. That "
            "shape is a legitimate baseline — a pod no "
            "policy selects accepts traffic from anywhere, "
            "but once a policy selects it for a direction, "
            "only the flows some policy explicitly allows "
            "get through, and NetworkPolicies are purely "
            "additive, a union of allows with no explicit "
            "deny rules. The mistake is ordering and "
            "labels: GitOps applies the default-deny first, "
            "while the companion allow policies that were "
            "meant to land with it select the ingress "
            "controller and database namespaces by a "
            "team label those namespaces do not carry, so "
            "they match nothing. From that moment the CNI "
            "drops new connections in both directions: the "
            "ingress controller cannot reach checkout pods, "
            "and checkout pods cannot reach kube-dns on "
            "UDP or TCP 53, the orders database or the "
            "payment service, so name lookups and every "
            "downstream call time out. Everything else "
            "looks healthy — the pods run, exec liveness "
            "probes pass, Services still list ready "
            "endpoints, deploys and scaling succeed, and "
            "kubectl get, describe and apply all answer, "
            "because the API server, etcd, nodes and the "
            "workloads themselves are fine and only the "
            "data-plane flows between pods are refused. "
            "This is not "
            "kubernetes-admission-webhook-timeout, where "
            "writes sent for review hang and no new pod "
            "can be created — here pods are created and "
            "scheduled happily and then cannot talk to "
            "anything; it is not "
            "kubernetes-control-plane-outage, where the "
            "API servers themselves are down and reads "
            "fail too; and it is not "
            "kubernetes-pdb-stuck-drain, where a "
            "PodDisruptionBudget refuses voluntary "
            "evictions — here nothing is being evicted. "
            "The team must not delete the default-deny "
            "policy or add an allow-all rule for "
            "0.0.0.0/0, which silently reopens the "
            "namespace to every pod in the cluster and "
            "throws away the segmentation the rollout was "
            "for, nor disable NetworkPolicy enforcement "
            "in the CNI; instead land the allow policies "
            "with selectors that match reality — select "
            "the ingress and data namespaces by their "
            "kubernetes.io/metadata.name label or label "
            "them deliberately, allow ingress only from "
            "the ingress controller pods on the checkout "
            "port, allow egress only to kube-dns on 53 "
            "over both UDP and TCP and to the database "
            "and payment namespaces on their ports — "
            "apply allows before or atomically with the "
            "default-deny, rehearse the pair in staging "
            "with a synthetic pod-to-pod and DNS probe, "
            "and alert on dropped flows by policy and "
            "namespace. The primary acks in 4m, on time "
            "against the standard policy's 5m window, "
            "then ships the corrected allow policies "
            "while the impact grows from a default-deny "
            "landing ahead of its allows to ingress, DNS "
            "and downstream flows all dropped to checkout "
            "unreachable in every cluster while pods, "
            "endpoints and deploys stay green. The fix is "
            "only real once a probe in every region "
            "proves both halves — the ingress controller "
            "reaches checkout and checkout resolves names "
            "and reaches the database and payment service "
            "on their ports, while a pod in an unrelated "
            "namespace still cannot reach checkout, "
            "checkout still cannot reach arbitrary "
            "destinations, and the default-deny policy is "
            "still in place."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show the allowed flows working —
        # ingress to checkout, checkout to kube-dns on UDP
        # and TCP 53, to the database and to payments — and
        # the denied flows still denied, an unrelated
        # namespace's pod refused and arbitrary egress
        # refused with the default-deny still present — 6m
        # in us-east, 9m in us-west and 13m in eu-west,
        # where the cluster fleet is largest and each
        # cluster's policies are re-proved. The total is
        # 28m, 19m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "If pods are Running, endpoints are populated "
            "and deploys succeed but every new connection "
            "times out — ingress in, DNS and downstreams "
            "out — suspect the data plane, not the "
            "workloads: a default-deny NetworkPolicy "
            "selecting every pod drops all flows no allow "
            "policy matches.",
            "Do not delete the default-deny or allow "
            "0.0.0.0/0 to get checkout back; that reopens "
            "the namespace to the whole cluster. Fix the "
            "allow policies' selectors so they match the "
            "real ingress, DNS, database and payment "
            "namespaces and ports.",
            "Prove both halves per region — allowed "
            "ingress, DNS on UDP and TCP 53, database and "
            "payment flows work, an unrelated namespace "
            "is still refused, arbitrary egress is still "
            "refused, and the default-deny is still "
            "present; eu-west is slowest.",
        ),
        impact_stages=(
            "A default-deny NetworkPolicy with an empty "
            "podSelector and no rules lands in the "
            "checkout namespace ahead of its allow "
            "policies, whose namespace selectors match "
            "labels the ingress and data namespaces do "
            "not carry",
            "The CNI drops new connections in both "
            "directions: the ingress controller cannot "
            "reach checkout pods, and checkout pods cannot "
            "reach kube-dns, the orders database or the "
            "payment service, so lookups and downstream "
            "calls time out",
            "Checkout is unreachable in every cluster "
            "while the pods run, exec probes pass, "
            "Services list ready endpoints, deploys and "
            "scaling succeed and kubectl reads and writes "
            "answer normally",
        ),
    ),

    "http2-continuation-flood": Scenario(
        name="http2-continuation-flood",
        service="checkout-edge",
        title="Attackers open HTTP/2 header blocks and "
              "never finish them, flooding the edge with "
              "CONTINUATION frames it buffers without "
              "limit while legitimate checkouts queue and "
              "the origin stays idle",
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections. A request's headers arrive as a "
            "header block: a HEADERS frame, and when the "
            "block does not fit in one frame, CONTINUATION "
            "frames carrying the rest, with END_HEADERS "
            "set only on the last of them. Until "
            "END_HEADERS arrives the block is incomplete, "
            "no request exists yet, and the frames of one "
            "block must arrive contiguously, so nothing "
            "else on that connection can be processed "
            "meanwhile. Legitimate clients need a handful "
            "of CONTINUATION frames at most, for a large "
            "cookie jar. The edge, though, puts no bound "
            "on an unfinished block: no cap on "
            "CONTINUATION frames or buffered header bytes, "
            "no deadline for END_HEADERS to arrive, and "
            "the SETTINGS_MAX_HEADER_LIST_SIZE it "
            "advertises is never enforced. Attackers "
            "exploit exactly that: each opens a stream "
            "with HEADERS and no END_HEADERS, then sends "
            "CONTINUATION frames forever, so every edge "
            "worker sits buffering and HPACK-decoding a "
            "header block that never completes, memory "
            "and CPU climb, and the connections are "
            "pinned. Legitimate multiplexed checkouts "
            "queue behind exhausted workers and time out, "
            "while the origin is idle, no complete "
            "request ever reaches it, HTTP/1.1 clients "
            "are unaffected, and the synthetic checkout, "
            "with its small headers on a fresh connection, "
            "still succeeds whenever it lands on a worker "
            "that is not yet saturated. This is not "
            "http2-rapid-reset-mitigation, where attackers "
            "churn streams open and shut with RST_STREAM "
            "and the cost is stream turnover — here one "
            "stream per connection stays open and the "
            "cost is unbounded buffering of a single "
            "unfinished header block; it is not "
            "http2-flow-control-window-stall, where DATA "
            "waits lawfully for flow-control credit — "
            "header blocks are not flow-controlled at "
            "all, which is why the flood is not throttled "
            "by any window; and it is not "
            "http2-settings-ack-timeout, where the edge "
            "actively closes healthy connections — here "
            "it closes nothing, however long the block "
            "runs. The team must not disable HTTP/2 or "
            "force HTTP/1.1 and lose multiplexing for "
            "every shopper, nor ban CONTINUATION frames "
            "outright and break legitimate large header "
            "blocks, nor raise worker counts or memory "
            "for the flood to fill, nor block by source "
            "address while the sources rotate; instead "
            "bound every header block — cap its total "
            "bytes and CONTINUATION frame count, enforce "
            "the advertised MAX_HEADER_LIST_SIZE, set a "
            "deadline by which END_HEADERS must arrive, "
            "and past any bound fail the stream or close "
            "the connection with GOAWAY instead of "
            "buffering further — and alert on buffered "
            "header bytes, CONTINUATION frames per block "
            "and time spent with a header block open, by "
            "connection. The primary acks in 3m, on time "
            "against the standard policy's 5m window, "
            "then ships the bounds while the impact "
            "grows from an edge that buffers unfinished "
            "header blocks without limit to workers "
            "pinned decoding CONTINUATION floods to "
            "legitimate checkouts timing out on every "
            "edge node while the origin sits idle. The "
            "fix is only real once a probe in every "
            "region proves both halves — a CONTINUATION "
            "flood is cut off at the bound with the "
            "connection closed and buffered memory held "
            "flat, while a legitimate checkout whose "
            "large-but-legal header block spans several "
            "CONTINUATION frames still completes, and an "
            "ordinary checkout is unaffected."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=22,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves — a CONTINUATION
        # flood cut off at the bound with the connection
        # closed and buffered header memory held flat, and
        # a legitimate large-but-legal header block spanning
        # several CONTINUATION frames still completing —
        # 4m in us-east, 7m in us-west and 12m in eu-west,
        # where the edge fleet is largest and each node's
        # bounds are re-proved. The total is 23m, 14m more
        # than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If edge CPU and memory climb while the "
            "origin is idle and no complete request "
            "arrives, look at unfinished header blocks: "
            "HEADERS without END_HEADERS followed by "
            "endless CONTINUATION frames pins a worker "
            "buffering headers, and flow control does "
            "not throttle header blocks.",
            "Do not disable HTTP/2, ban CONTINUATION "
            "frames or add workers for the flood to "
            "fill; bound each header block's bytes, "
            "CONTINUATION count and time to END_HEADERS, "
            "enforce MAX_HEADER_LIST_SIZE, and close "
            "connections that pass the bound.",
            "Prove both halves per region — a flood is "
            "cut off at the bound with memory held flat, "
            "a legitimate large header block spanning "
            "several CONTINUATION frames still completes "
            "and an ordinary checkout is unaffected; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "The edge buffers unfinished HTTP/2 header "
            "blocks with no cap on CONTINUATION frames "
            "or header bytes, no END_HEADERS deadline "
            "and an unenforced MAX_HEADER_LIST_SIZE",
            "Attackers open streams with HEADERS and no "
            "END_HEADERS and send CONTINUATION frames "
            "forever, so edge workers sit buffering and "
            "decoding header blocks that never complete "
            "while memory and CPU climb",
            "Legitimate multiplexed checkouts queue "
            "behind exhausted edge workers and time out "
            "on every node while the origin sits idle, "
            "HTTP/1.1 clients are unaffected and the "
            "small-header synthetic still succeeds",
        ),
    ),

    "kubernetes-service-account-token-audience-mismatch": Scenario(
        name="kubernetes-service-account-token-audience-mismatch",
        service="checkout-platform",
        title="A projected service-account token is "
              "minted for the Kubernetes API server "
              "instead of the payments service, so "
              "every checkout pod's correctly signed "
              "token is rejected with 401 for the "
              "wrong audience while pods, network "
              "and RBAC all stay green",
        severity="critical",
        description=(
            "Checkout pods authenticate to the internal "
            "payments service with a bound, projected "
            "service-account token: a short-lived JWT "
            "the kubelet mounts and rotates, signed by "
            "the cluster, naming the checkout service "
            "account as its subject and payments-api "
            "as its audience, the one recipient the "
            "token is meant for. The payments service "
            "checks the signature, the expiry, the "
            "subject and that audience before it "
            "authorizes a payment, which is what stops "
            "a token minted for some other recipient "
            "being replayed against it. A security "
            "rollout regenerates the deployment "
            "template and fills the projected volume's "
            "audience field with the Kubernetes API "
            "server's own audience instead of "
            "payments-api. Every new pod therefore "
            "gets a token that is correctly signed, "
            "unexpired and for the right service "
            "account, but addressed to the wrong "
            "recipient, and the payments service "
            "rejects each one with 401 for an invalid "
            "audience. Old pods keep authorizing "
            "payments until the rollout replaces them, "
            "then no checkout can take a payment. "
            "Everything else looks healthy: the pods "
            "run and pass readiness, which never calls "
            "payments; DNS, TCP and TLS to the "
            "payments service all succeed, so this is "
            "an answered 401, not a dropped connection; "
            "RBAC is untouched and kubectl auth can-i "
            "still says yes, because authentication "
            "fails before authorization is ever "
            "reached; and the same token is accepted "
            "by the API server it was minted for, "
            "which masks the fault in every check that "
            "only talks to Kubernetes. This is not "
            "kubernetes-network-policy-deny-all, where "
            "the CNI drops the connection and nothing "
            "answers — here the payments service "
            "answers and refuses the credential; it "
            "is not kubernetes-admission-webhook-"
            "timeout, where no new pod can be created "
            "— here pods create, start and go Ready "
            "happily; and it is not kubernetes-"
            "control-plane-outage, where the API "
            "servers are down — here they are up and "
            "happily accept the very token payments "
            "rejects. The team must not widen the "
            "payments verifier to accept any audience, "
            "or the API server's audience in "
            "particular, which would let any token "
            "minted for Kubernetes itself be replayed "
            "against payments and throw away the "
            "audience binding the rollout was for, "
            "nor fall back to a long-lived shared "
            "secret, nor grant the service account "
            "broader RBAC for a failure that happens "
            "before authorization; instead set the "
            "projected volume's audience back to "
            "exactly payments-api, roll the pods so "
            "each remounts a token minted for the "
            "right recipient — rotation refreshes a "
            "token, it does not change the audience "
            "the volume asks for — canary one pod and "
            "decode its token's audience claim before "
            "the fleet follows, and alert on "
            "payments 401s by rejection reason and "
            "presented audience. The primary acks in "
            "4m, on time against the standard "
            "policy's 5m window, then ships the "
            "corrected template while the impact "
            "grows from a token minted for the wrong "
            "recipient to every replaced pod refused "
            "by payments to no checkout able to take "
            "a payment while pods, network and RBAC "
            "stay green. The fix is only real once a "
            "probe in every region proves both "
            "halves — a checkout pod's token carries "
            "the payments-api audience and a test "
            "payment authorizes, while a token minted "
            "for the API server's audience, an expired "
            "token and a token for another service "
            "account are each still rejected."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves — a checkout pod's
        # token carrying the payments-api audience with a
        # test payment authorizing, and a token minted for
        # the API server's audience, an expired token and
        # another service account's token each still
        # rejected — 5m in us-east, 8m in us-west and 13m
        # in eu-west, where the cluster fleet is largest
        # and each cluster's tokens are re-proved. The
        # total is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If checkout pods are Ready, DNS and TLS "
            "to payments succeed and RBAC checks pass "
            "but every payment call answers 401, "
            "decode the projected token's claims: a "
            "correct signature, subject and expiry "
            "with the API server's audience instead "
            "of payments-api is a token addressed to "
            "the wrong recipient.",
            "Do not widen the payments verifier to "
            "accept any audience or fall back to a "
            "long-lived secret; set the projected "
            "volume's audience to exactly "
            "payments-api and roll the pods, since "
            "rotation alone never changes the "
            "audience a volume asks for.",
            "Prove both halves per region — a "
            "payments-api-audience token authorizes "
            "a test payment, while an API-server-"
            "audience token, an expired token and "
            "another service account's token are "
            "still rejected; eu-west is slowest.",
        ),
        impact_stages=(
            "A regenerated deployment template sets "
            "the projected service-account token's "
            "audience to the Kubernetes API server "
            "instead of payments-api, so new checkout "
            "pods carry correctly signed tokens "
            "addressed to the wrong recipient",
            "The payments service rejects every new "
            "pod's token with 401 for an invalid "
            "audience while old pods keep authorizing "
            "payments until the rollout replaces them",
            "No checkout can take a payment in any "
            "cluster while the pods run Ready, DNS, "
            "TCP and TLS to payments succeed, RBAC "
            "checks pass and the API server accepts "
            "the very token payments rejects",
        ),
    ),

    "http2-ping-flood": Scenario(
        name="http2-ping-flood",
        service="checkout-edge",
        title="Attackers flood the edge with HTTP/2 "
              "PING frames it must acknowledge, and "
              "unbounded control-frame work crowds "
              "out legitimate checkouts while the "
              "origin stays idle",
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections. PING is a connection-level "
            "frame, sent on stream 0 with an 8-byte "
            "opaque payload: a client sends one at a low "
            "rate to measure round-trip time and prove "
            "an idle connection is still alive, and the "
            "receiver must answer promptly with a PING "
            "carrying the ACK flag and the same payload. "
            "A PING with the ACK flag set is itself that "
            "answer and must never be answered in turn. "
            "PING is not flow-controlled and needs no "
            "stream, header block or request, so nothing "
            "in the protocol paces it. The edge, though, "
            "puts no budget on that mandatory work: no "
            "per-connection or global PING rate limit, "
            "no bound on queued PING ACKs, and control "
            "frames are handled ahead of request frames "
            "on the same workers. Attackers exploit "
            "exactly that, opening a modest number of "
            "connections and sending PING frames as "
            "fast as they can while barely reading the "
            "ACKs. Each tiny frame still costs a parse, "
            "a queue entry and an ACK write, so edge "
            "CPU saturates on control traffic, ACK "
            "queues grow, and HEADERS and DATA for "
            "legitimate multiplexed checkouts wait "
            "behind work that carries no request at "
            "all, until shoppers time out. Bandwidth "
            "stays unremarkable, the origin is idle, "
            "almost no complete request reaches it, "
            "HTTP/1.1 clients are unaffected, and the "
            "synthetic checkout still succeeds whenever "
            "it lands on a worker the flood has not "
            "reached. This is not "
            "http2-continuation-flood, where one stream "
            "stays open and the cost is unbounded "
            "buffering of an unfinished header block — "
            "here no header block is ever opened and "
            "the cost is mandatory ACK work per frame; "
            "it is not http2-rapid-reset-mitigation, "
            "where attackers churn streams open and "
            "shut with RST_STREAM and the cost is stream "
            "turnover — here no stream is opened or "
            "reset at all; and it is not "
            "http2-flow-control-window-stall, where "
            "DATA waits lawfully for flow-control "
            "credit — PING is exempt from flow control, "
            "which is why no window throttles the "
            "flood. The team must not ignore PING or "
            "stop acknowledging it, which breaks "
            "round-trip measurement and liveness checks "
            "and makes healthy clients declare the "
            "connection dead, nor disable HTTP/2 or "
            "force HTTP/1.1 and lose multiplexing for "
            "every shopper, nor add workers or bandwidth "
            "for the flood to fill, nor block by source "
            "address while the sources rotate, nor rely "
            "on a connection cap when a few connections "
            "can saturate a worker; instead give PING "
            "a budget — a per-connection token bucket "
            "with a small allowance generous enough for "
            "keepalive and round-trip probes, a global "
            "control-frame budget, and a bounded queue "
            "of pending ACKs — schedule control work "
            "fairly against request frames so a flood "
            "cannot starve HEADERS and DATA, close a "
            "connection that keeps exceeding its budget "
            "with GOAWAY ENHANCE_YOUR_CALM instead of "
            "acknowledging without limit, and alert on "
            "PING rate, pending ACK queue depth and "
            "control-frame CPU share by connection. The "
            "primary acks in 3m, on time against the "
            "standard policy's 5m window, then ships "
            "the budgets while the impact grows from an "
            "edge that acknowledges PING without limit "
            "to workers saturated on control frames to "
            "legitimate checkouts timing out on every "
            "edge node while the origin sits idle. The "
            "fix is only real once a probe in every "
            "region proves both halves — a PING flood "
            "is cut off at its budget with the "
            "connection closed, the ACK queue held "
            "bounded and a legitimate checkout still "
            "completing under the flood, while a "
            "low-rate keepalive PING is still "
            "acknowledged promptly with the same opaque "
            "payload, a PING ACK elicits no response, "
            "and an ordinary checkout is unaffected."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves — a PING flood cut
        # off at its budget with the connection closed, the
        # ACK queue bounded and a checkout completing under
        # the flood, and a low-rate keepalive PING still
        # acknowledged with the same payload while a PING
        # ACK elicits no response — 4m in us-east, 7m in
        # us-west and 11m in eu-west, where the edge fleet
        # is largest and each node's budgets are re-proved.
        # The total is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "If edge CPU saturates while bandwidth is "
            "modest, the origin is idle and almost no "
            "request arrives, count frames by type: a "
            "flood of connection-level PING frames, "
            "each owed a prompt ACK and none of them "
            "flow-controlled, can crowd HEADERS and "
            "DATA off the workers without opening a "
            "single stream.",
            "Do not ignore PING or stop acknowledging "
            "it, and do not add workers for the flood "
            "to fill; give PING a per-connection and "
            "global budget, bound the pending ACK "
            "queue, schedule control work fairly "
            "against request frames, and close "
            "connections that keep exceeding the "
            "budget with GOAWAY ENHANCE_YOUR_CALM.",
            "Prove both halves per region — a flood "
            "is cut off at its budget with the ACK "
            "queue bounded and a checkout completing "
            "under it, a low-rate keepalive PING is "
            "acknowledged with the same payload, a "
            "PING ACK gets no response and an "
            "ordinary checkout is unaffected; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "The edge acknowledges HTTP/2 PING frames "
            "with no per-connection or global rate "
            "budget, no bound on queued ACKs and "
            "control frames handled ahead of request "
            "frames",
            "Attackers send PING frames as fast as a "
            "modest number of connections allows and "
            "barely read the ACKs, so edge workers "
            "saturate parsing and acknowledging "
            "control traffic while ACK queues grow",
            "Legitimate multiplexed checkouts wait "
            "behind control-frame work and time out "
            "on every edge node while bandwidth stays "
            "modest, the origin sits idle and "
            "HTTP/1.1 clients are unaffected",
        ),
    ),


    "kubernetes-hpa-flapping": Scenario(
        name="kubernetes-hpa-flapping",
        service="checkout-platform",
        title=(
            "The checkout HPA loses its scale-down stabilization and "
            "the replica count saws up and down, terminating pods "
            "mid-checkout at every trough while traffic is flat"
        ),
        severity="critical",
        description=(
            "Checkout runs on Kubernetes behind a "
            "HorizontalPodAutoscaler that targets 60% average CPU "
            "utilization: every sync period it compares the pods' "
            "measured CPU against their CPU requests, computes a "
            "desired replica count from the ratio, and scales the "
            "deployment toward it, with a scale-down stabilization "
            "window (five minutes by default) that remembers the "
            "highest recommendation in the window so a brief dip cannot "
            "shed pods the next spike needs, and a tolerance band so "
            "small wobbles around the target change nothing. A platform "
            "tuning rollout meant to make checkout scale faster removes "
            "both dampers: it sets the scale-down and scale-up "
            "stabilization windows to zero, allows 100% of replicas to "
            "be removed in a 15-second policy period, and checkout's "
            "traffic is bursty enough, and its new pods slow enough to "
            "warm caches and pass readiness, that the loop now "
            "oscillates instead of settling. A burst pushes average CPU "
            "over target and the HPA scales up; the new pods arrive "
            "after the burst, dilute the average far below target, and "
            "with no stabilization window the HPA immediately scales "
            "back down, terminating pods that are still draining "
            "checkout connections; the survivors inherit the load, "
            "their CPU spikes, and the HPA scales up again, so the "
            "replica count saws between its floor and several times "
            "that every few minutes. Each trough drops in-flight "
            "checkouts and queues requests on too few pods, each peak "
            "churns image pulls, cache warm-up and connection pools, "
            "node CPU and the metrics pipeline look busy, yet total "
            "shopper traffic never changed, no deploy is rolling, the "
            "pods that stay up are healthy, and the HPA's own events "
            "read as it doing its job in both directions. This is not "
            "runaway-autoscaler, where a hot loop makes every new pod "
            "burn CPU and the fleet grows monotonically toward the node "
            "ceiling - here the count oscillates around a sane mean and "
            "the damage is the churn and the troughs; it is not "
            "kubernetes-control-plane-outage, where the API servers are "
            "down and scaling is frozen - here the control plane is up "
            "and faithfully executing every recommendation; and it is "
            "not deploy-regression, where new code is faulty - the same "
            "image serves fine whenever the replica count holds still. "
            "The team must not delete the HPA and pin replicas by hand, "
            "which trades oscillation for no response to a real surge, "
            "nor raise maxReplicas or add nodes for the peaks to fill, "
            "nor lower the CPU target so the troughs sit higher while "
            "the sawtooth keeps sawing, nor restart the metrics server "
            "while its readings are accurate; instead restore the "
            "damping - a scale-down stabilization window of several "
            "minutes, a bounded scale-down rate per period, and the "
            "default tolerance - keep scale-up fast, fix the CPU "
            "requests if they understate steady-state use, and alert on "
            "replica-count direction changes per hour and on "
            "desired-versus-current churn, not just on replica count. "
            "The primary acks in 4m, on time against the standard "
            "policy's 5m window, then restores the stabilization while "
            "the impact grows from a replica count that will not settle "
            "to pods terminated mid-checkout at every trough to "
            "shoppers timing out in waves synced to the sawtooth while "
            "traffic itself is flat. The fix is only real once a probe "
            "in every region proves both halves - under bursty load the "
            "replica count settles and stays settled through a dip with "
            "no pod terminated while draining, while a sustained "
            "genuine surge still scales checkout up promptly and a "
            "sustained lull still scales it down once the stabilization "
            "window passes."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - bursty load
        # settling with no pod terminated while draining,
        # and a sustained surge still scaling up while a
        # sustained lull still scales down after the
        # stabilization window - 5m in us-east, 8m in
        # us-west and 12m in eu-west, where the fleet is
        # largest and each cluster's HPA is re-proved. The
        # total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If the replica count oscillates while shopper traffic is "
            "flat, read the HPA's behavior block before blaming the "
            "metric: zero stabilization windows and an unbounded "
            "scale-down rate let a burst's late-arriving pods dilute "
            "average CPU and trigger an immediate scale-down, whose "
            "survivors spike and trigger the next scale-up.",
            "Do not delete the HPA or pin replicas by hand, and do not "
            "raise maxReplicas for the peaks; restore a scale-down "
            "stabilization window of several minutes and a bounded "
            "scale-down rate, keep scale-up fast, and check the CPU "
            "requests against steady-state use.",
            "Prove both halves per region - bursty load settles with no "
            "pod terminated while draining, a sustained surge still "
            "scales up promptly and a sustained lull still scales down "
            "after the window; eu-west is slowest.",
        ),
        impact_stages=(
            "A tuning rollout zeroes the checkout HPA's stabilization "
            "windows and unbounds its scale-down rate, so nothing damps "
            "the loop between bursty CPU readings and replica count",
            "New pods arrive after each burst and dilute average CPU, "
            "the HPA scales straight back down and terminates pods "
            "still draining checkouts, and the survivors' CPU spike "
            "scales it up again",
            "The replica count saws every few minutes, shoppers time "
            "out in waves at every trough and churn burns node capacity "
            "at every peak, while total traffic is flat and the pods "
            "that stay up are healthy",
        ),
    ),

    "http2-window-update-flood": Scenario(
        name="http2-window-update-flood",
        service="checkout-edge",
        title=(
            "Attackers flood the edge with one-byte HTTP/2 "
            "WINDOW_UPDATE frames granting credit nobody needs, "
            "saturating workers on flow-control accounting while "
            "legitimate checkouts queue and the origin stays idle"
        ),
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections, and HTTP/2 flow control is credit-based: "
            "a sender may only send DATA while the stream window "
            "and the connection window allow it, both starting at "
            "65,535 bytes, and the receiver returns credit with "
            "WINDOW_UPDATE frames - on stream 0 for the whole "
            "connection or on a stream for that stream - each "
            "carrying a 31-bit increment, so a client downloading "
            "a large response sends WINDOW_UPDATEs as it consumes "
            "DATA and the server may keep sending. A legitimate "
            "client sends a handful of generous increments; "
            "nothing paces them, because flow-control frames are "
            "not themselves flow-controlled, and the edge puts no "
            "budget on processing them: no per-connection or "
            "global WINDOW_UPDATE rate limit, no accounting for "
            "whether the credit is usable, and control frames "
            "handled ahead of request frames. Attackers on a "
            "modest number of connections open a few streams and "
            "then send WINDOW_UPDATE frames with one-byte "
            "increments as fast as the connection allows, "
            "granting the edge credit to send response bytes "
            "nobody is waiting for, on windows that are already "
            "far larger than any pending response, stopping "
            "short of the 2^31-1 ceiling whose overflow would be "
            "a FLOW_CONTROL_ERROR. Every tiny frame costs a "
            "parse, a window update under lock, a scheduler "
            "wake-up check for writers that have nothing to "
            "write, and bookkeeping, so edge CPU saturates on "
            "flow-control accounting while bandwidth stays "
            "modest, almost no DATA moves in either direction, "
            "the origin sits idle, HTTP/1.1 clients are "
            "unaffected, and HEADERS and DATA for legitimate "
            "multiplexed checkouts wait behind control work that "
            "carries no request until shoppers time out. This is "
            "not http2-flow-control-window-stall, where the edge "
            "stops returning credit and uploads lawfully stall "
            "after the first window - here credit is returned "
            "endlessly and uselessly and nothing is waiting for "
            "it; it is not http2-ping-flood, where the cost is "
            "the mandatory ACK each PING is owed - here no reply "
            "is owed at all and the cost is window accounting "
            "and scheduler churn per frame; and it is not "
            "http2-rapid-reset-mitigation, where streams churn "
            "open and shut - here the streams stay open and "
            "quiet while only WINDOW_UPDATEs move. The team must "
            "not ignore WINDOW_UPDATE or stop honouring credit, "
            "which stalls every legitimate large download once "
            "its initial window is spent, nor shrink the "
            "initial window and call it a fix while the frame "
            "rate is untouched, nor disable HTTP/2, nor add "
            "workers for the flood to fill, nor block by source "
            "address while the sources rotate; instead give "
            "WINDOW_UPDATE a budget - a per-connection token "
            "bucket generous enough for a client replenishing a "
            "fast download, a global control-frame budget, and "
            "cheap coalescing or discarding of increments that "
            "arrive when the window already exceeds anything "
            "pending - schedule control work fairly against "
            "request frames, close a connection that keeps "
            "exceeding its budget with GOAWAY "
            "ENHANCE_YOUR_CALM, keep rejecting a zero increment "
            "as PROTOCOL_ERROR and an overflowing window as "
            "FLOW_CONTROL_ERROR, and alert on WINDOW_UPDATE "
            "rate, useless-credit ratio and control-frame CPU "
            "share by connection. The primary acks in 3m, on "
            "time against the standard policy's 5m window, then "
            "budgets the flood while the impact grows from an "
            "edge that processes WINDOW_UPDATE without limit to "
            "workers saturated on credit accounting to "
            "legitimate checkouts timing out on every edge node "
            "while the origin sits idle. The fix is only real "
            "once a probe in every region proves both halves - "
            "a one-byte WINDOW_UPDATE flood is cut off at its "
            "budget with the connection closed and a legitimate "
            "checkout still completing under the flood, while a "
            "client downloading a response far larger than the "
            "initial window replenishes credit with ordinary "
            "WINDOW_UPDATEs and completes, a zero increment is "
            "still rejected, and an ordinary checkout is "
            "unaffected."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a one-byte
        # WINDOW_UPDATE flood cut off at its budget with a
        # checkout completing under it, and a download far
        # larger than the initial window completing on
        # ordinary replenishing WINDOW_UPDATEs with a zero
        # increment still rejected - 4m in us-east, 8m in
        # us-west and 12m in eu-west, where the edge fleet
        # is largest and each node's budgets are re-proved.
        # The total is 24m, 15m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If edge CPU saturates while bandwidth is modest, "
            "the origin is idle and almost no DATA moves, count "
            "frames by type: a flood of one-byte WINDOW_UPDATE "
            "frames granting credit nobody needs, none of them "
            "flow-controlled, can crowd HEADERS and DATA off "
            "the workers without a single request completing.",
            "Do not ignore WINDOW_UPDATE or stop honouring "
            "credit, and do not add workers for the flood to "
            "fill; give WINDOW_UPDATE a per-connection and "
            "global budget, coalesce increments that exceed "
            "anything pending, schedule control work fairly "
            "against request frames, and close connections "
            "that keep exceeding the budget with GOAWAY "
            "ENHANCE_YOUR_CALM.",
            "Prove both halves per region - a flood is cut "
            "off at its budget with a checkout completing "
            "under it, a download far larger than the initial "
            "window completes on ordinary WINDOW_UPDATEs, a "
            "zero increment is still rejected and an ordinary "
            "checkout is unaffected; eu-west is slowest.",
        ),
        impact_stages=(
            "The edge processes HTTP/2 WINDOW_UPDATE frames "
            "with no per-connection or global rate budget and "
            "no check on whether the granted credit is usable, "
            "with control frames handled ahead of request "
            "frames",
            "Attackers send one-byte WINDOW_UPDATE increments "
            "as fast as a modest number of connections allows, "
            "so edge workers saturate on window accounting and "
            "scheduler wake-ups for writers with nothing to "
            "send",
            "Legitimate multiplexed checkouts wait behind "
            "control-frame work and time out on every edge "
            "node while bandwidth stays modest, almost no DATA "
            "moves, the origin sits idle and HTTP/1.1 clients "
            "are unaffected",
        ),
    ),

    "kubernetes-vpa-hpa-conflict": Scenario(
        name="kubernetes-vpa-hpa-conflict",
        service="checkout-platform",
        title=(
            "A VerticalPodAutoscaler in Auto mode keeps shrinking "
            "checkout's CPU requests while the HPA scales on CPU "
            "utilization against those same requests, so flat "
            "traffic drives eviction churn and a runaway replica "
            "count"
        ),
        severity="critical",
        description=(
            "Checkout runs on Kubernetes with two autoscalers "
            "pointed at the same resource. The "
            "HorizontalPodAutoscaler targets 60% average CPU "
            "utilization, and utilization is measured CPU divided "
            "by CPU requests, so the request is the denominator "
            "of every scaling decision it makes. A cost rollout "
            "then enables a VerticalPodAutoscaler in Auto mode "
            "for both CPU and memory: the VPA recommender watches "
            "historical usage, and its updater evicts pods so "
            "they restart with the recommended requests applied. "
            "After a quiet period the recommender decides "
            "checkout's 500m CPU request is oversized for the "
            "roughly 180m each pod actually uses and lowers it "
            "toward 200m; absolute usage never changed, but the "
            "same 180m is now 90% of request instead of 36%, so "
            "the HPA reads a fleet far over its 60% target and "
            "scales checkout out hard. The new pods dilute usage "
            "per pod, the recommender sees still less CPU per "
            "pod and lowers requests again, the updater evicts "
            "pods to apply the smaller requests, utilization "
            "snaps back over target, and the HPA adds yet more "
            "replicas - two controllers each faithfully "
            "correcting the other's output, with shopper traffic "
            "flat the whole time. Pods churn through VPA "
            "evictions with cold caches and draining connections, "
            "the replica count climbs toward maxReplicas and "
            "node capacity, scheduling and image pulls saturate, "
            "and checkouts time out in the churn, while every "
            "individual pod is healthy, no deploy is rolling, "
            "and both autoscalers' events read as them doing "
            "their jobs. This is not kubernetes-hpa-flapping, "
            "where the HPA's stabilization damping was removed "
            "and the count saws around a sane mean - here the "
            "damping is intact and the denominator itself keeps "
            "moving; it is not runaway-autoscaler, where a hot "
            "loop makes every new pod burn real CPU - here "
            "absolute CPU use is flat and only the request it is "
            "divided by shrinks; and it is not "
            "kubernetes-control-plane-outage, where scaling is "
            "frozen - here the control plane executes both "
            "controllers' decisions promptly. The team must not "
            "delete the HPA and pin replicas by hand, nor raise "
            "maxReplicas or add nodes for the inflated count to "
            "fill, nor raise the CPU target to mask a denominator "
            "that keeps shrinking, nor delete the VPA outright "
            "and lose its memory right-sizing; instead give each "
            "resource one owner - the HPA owns replica count on "
            "CPU, so take CPU out of the VPA's controlled "
            "resources and leave it memory-only (or "
            "recommendation-only), restore a sane fixed CPU "
            "request in the deployment template so the HPA's "
            "denominator holds still, keep a PodDisruptionBudget "
            "bounding memory-resize evictions, and alert on CPU "
            "request changes, VPA evictions, and utilization "
            "diverging from absolute usage. The primary acks in "
            "4m, on time against the standard policy's 5m window, "
            "then separates the controllers while the impact "
            "grows from a VPA shrinking the HPA's denominator to "
            "eviction churn and a climbing replica count to "
            "checkouts timing out at maxReplicas while traffic "
            "itself is flat. The fix is only real once a probe "
            "in every region proves both halves - under flat "
            "load CPU requests stay put, no pod is evicted for a "
            "CPU resize and the replica count settles, while a "
            "sustained genuine surge still scales checkout up "
            "through the HPA and the VPA's memory recommendation "
            "still updates without touching CPU requests."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=26,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - flat load with
        # CPU requests unmoved, no CPU-resize evictions and a
        # settled replica count, and a genuine surge still
        # scaling up through the HPA while the VPA's memory
        # recommendation updates without touching CPU - 5m in
        # us-east, 9m in us-west and 13m in eu-west, where the
        # fleet is largest and each cluster's two controllers
        # are re-proved. The total is 27m, 18m more than the
        # 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "If the replica count climbs while shopper traffic "
            "and absolute CPU use are flat, check whether "
            "something is moving the denominator: a VPA in Auto "
            "mode shrinking CPU requests raises utilization "
            "against the HPA's target without any pod using "
            "more CPU, and each scale-out dilutes per-pod usage "
            "so the recommender shrinks requests again.",
            "Do not delete the HPA, raise maxReplicas or raise "
            "the CPU target to mask it; give each resource one "
            "owner - take CPU out of the VPA's controlled "
            "resources, leave it memory-only or "
            "recommendation-only, and restore a fixed CPU "
            "request so the HPA's denominator holds still.",
            "Prove both halves per region - flat load leaves "
            "CPU requests unmoved with no CPU-resize evictions "
            "and a settled replica count, a genuine surge "
            "still scales up through the HPA, and the VPA's "
            "memory recommendation still updates; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "A cost rollout enables a VerticalPodAutoscaler in "
            "Auto mode for CPU and memory on checkout, whose HPA "
            "already scales on CPU utilization measured against "
            "CPU requests",
            "The VPA lowers CPU requests after a quiet period, "
            "the same absolute usage now reads far over the "
            "HPA's target, the HPA scales out, per-pod usage "
            "dilutes and the recommender lowers requests again, "
            "evicting pods to apply them",
            "The replica count climbs toward maxReplicas "
            "through constant VPA eviction churn, scheduling "
            "and image pulls saturate, and checkouts time out "
            "while traffic and absolute CPU use stay flat and "
            "every pod is healthy",
        ),
    ),

    "http2-max-concurrent-streams-churn": Scenario(
        name="http2-max-concurrent-streams-churn",
        service="checkout-edge",
        title=(
            "Attackers pin checkout's HTTP/2 edge at its "
            "advertised SETTINGS_MAX_CONCURRENT_STREAMS limit "
            "with half-open streams and refill every freed "
            "slot at once, so per-stream scheduling and stream "
            "state churn starve legitimate checkouts"
        ),
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections. SETTINGS_MAX_CONCURRENT_STREAMS is "
            "the limit an endpoint advertises for how many "
            "streams a peer may have open at once on one "
            "connection; browsers open a few dozen parallel "
            "streams for a page's assets and a sane server "
            "advertises around a hundred. A performance tuning "
            "change raises the edge's advertised limit to "
            "1,000 for asset-heavy pages, and nothing else "
            "bounds what that invites: no per-connection "
            "stream-open rate budget, no timeout for a stream "
            "that sends HEADERS without END_STREAM and then "
            "trickles or stalls, no cap on the stream state a "
            "connection may hold, and a scheduler that shares "
            "worker time per stream rather than per "
            "connection. Attackers on a modest number of "
            "connections open streams until each connection "
            "sits at the advertised cap, hold them half-open "
            "with incomplete request bodies, and the moment a "
            "stream times out, completes or is cancelled they "
            "open a replacement, so the stream tables stay "
            "pinned at the cap while stream state, header "
            "buffers, timers and scheduler entries churn "
            "through allocation and teardown. Because "
            "scheduling is per stream, one connection holding "
            "1,000 streams claims roughly a thousand times "
            "the worker share of a shopper's connection "
            "holding one checkout stream, and legitimate "
            "HEADERS and DATA wait behind bookkeeping for "
            "streams that carry no completable request until "
            "checkouts time out, while bandwidth stays modest, "
            "almost no complete request reaches the origin, "
            "the origin sits idle and HTTP/1.1 clients are "
            "unaffected. This is not "
            "http2-rapid-reset-mitigation, where streams are "
            "reset immediately after HEADERS and never "
            "accumulate - here concurrency is pinned at the "
            "cap for minutes and churn only replaces slots as "
            "they free; it is not http2-priority-starvation, "
            "where client urgency signals are honoured "
            "verbatim - here no priority is manipulated and "
            "sheer stream count wins the scheduler; and it is "
            "not http2-continuation-flood, where one stream's "
            "header block never completes - here every header "
            "block completes and the cost is the number of "
            "streams held open. The team must not advertise a "
            "limit of one and break the parallel asset "
            "loading multiplexing exists for, nor raise the "
            "limit further or add workers for the churn to "
            "fill, nor disable HTTP/2, nor block by source "
            "address while the sources rotate, nor kill every "
            "long-lived stream and break legitimate "
            "server-sent events and long polling; instead "
            "advertise a sane limit near what browsers use, "
            "budget stream opens per connection, time out "
            "half-open and idle streams, cap the stream state "
            "one connection may hold, schedule fairly per "
            "connection first and per stream within it, close "
            "a connection that keeps exceeding its churn "
            "budget with GOAWAY ENHANCE_YOUR_CALM, and alert "
            "on time-at-cap per connection, stream open and "
            "close rate, half-open stream age and scheduler "
            "share by connection. The primary acks in 3m, on "
            "time against the standard policy's 5m window, "
            "then bounds the limit and the churn while the "
            "impact grows from an edge advertising 1,000 "
            "concurrent streams with no churn budget to "
            "stream tables pinned at the cap to legitimate "
            "checkouts timing out behind per-stream "
            "scheduling while the origin sits idle. The fix "
            "is only real once a probe in every region proves "
            "both halves - a client pinning the cap with "
            "half-open streams and refilling freed slots is "
            "cut off at its budget with the connection closed "
            "and a legitimate checkout still completing under "
            "the churn, while a browser opening dozens of "
            "parallel asset streams completes them all, a "
            "long-lived stream stays open and a stream beyond "
            "the advertised limit is still refused."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=23,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a cap-pinning
        # churn client cut off at its budget with a checkout
        # completing under the churn, and dozens of parallel
        # asset streams completing with a long-lived stream
        # staying open and an over-limit stream refused - 4m
        # in us-east, 9m in us-west and 12m in eu-west, where
        # the edge fleet is largest and each node's limit and
        # budgets are re-proved. The total is 25m, 16m more
        # than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 9, "eu-west": 12,
        },
        hints=(
            "If checkouts queue while bandwidth is modest and "
            "the origin is idle, look at stream occupancy, not "
            "request rate: connections pinned at the "
            "advertised SETTINGS_MAX_CONCURRENT_STREAMS cap "
            "with half-open streams, refilled the moment a "
            "slot frees, win a per-stream scheduler by sheer "
            "count.",
            "Do not advertise a limit of one, raise the limit "
            "or add workers; advertise a sane limit near what "
            "browsers use, budget stream opens per connection, "
            "time out half-open and idle streams, and schedule "
            "fairly per connection before per stream.",
            "Prove both halves per region - a cap-pinning "
            "churn client is cut off with a checkout "
            "completing under the churn, while dozens of "
            "parallel asset streams complete, a long-lived "
            "stream stays open and an over-limit stream is "
            "refused; eu-west is slowest.",
        ),
        impact_stages=(
            "A tuning change raises the edge's advertised "
            "SETTINGS_MAX_CONCURRENT_STREAMS to 1,000 with no "
            "stream-open budget, no half-open stream timeout "
            "and per-stream scheduling",
            "Attackers pin each connection at the cap with "
            "half-open streams and refill every freed slot at "
            "once, churning stream state, timers and scheduler "
            "entries while carrying no completable request",
            "Per-stream scheduling gives cap-pinned "
            "connections a thousand times a shopper's share, "
            "legitimate checkouts time out behind stream "
            "bookkeeping on every edge node, and the origin "
            "sits idle",
        ),
    ),

    "kubernetes-topology-spread-skew": Scenario(
        name="kubernetes-topology-spread-skew",
        service="checkout-platform",
        title=(
            "A tainted, drained availability zone still counts "
            "as an empty topology domain, so checkout's "
            "maxSkew 1 DoNotSchedule spread constraint leaves "
            "replacement pods Pending while the surviving zones "
            "have spare capacity"
        ),
        severity="critical",
        description=(
            "Checkout runs twelve replicas on Kubernetes, spread "
            "four to an availability zone by a "
            "topologySpreadConstraints entry with maxSkew 1, "
            "topologyKey topology.kubernetes.io/zone and "
            "whenUnsatisfiable DoNotSchedule, so no zone may "
            "hold more than one pod more than the emptiest "
            "eligible zone. A node-pool upgrade then cordons and "
            "taints every node in one zone and drains it: the "
            "four checkout pods there are evicted cleanly and "
            "the deployment creates replacements, leaving a "
            "4/4/0 distribution. The surviving zones have spare "
            "capacity, but the replacements stay Pending. The "
            "constraint never sets nodeTaintsPolicy, which "
            "defaults to Ignore, so the scheduler still counts "
            "the tainted zone's nodes as an eligible topology "
            "domain when it calculates skew - an eligible domain "
            "holding zero matching pods, which makes the global "
            "minimum zero. Placing a replacement in either "
            "surviving zone would take that zone to five against "
            "a minimum of zero, a skew of five, far past "
            "maxSkew 1, so DoNotSchedule refuses every placement "
            "even though the only domain that could satisfy the "
            "constraint is the one no pod may land in. Checkout "
            "runs at eight of twelve replicas, the survivors "
            "saturate, and shoppers time out, while the "
            "deployment, the HPA and the scheduler all report "
            "doing exactly what they were told and the pending "
            "pods' FailedScheduling events blame the spread "
            "constraint. This is not kubernetes-pdb-stuck-drain, "
            "where a PodDisruptionBudget blocks the evictions "
            "and the pods never leave - here the drain succeeds "
            "and it is the replacements that cannot land; it is "
            "not kubernetes-control-plane-outage, where the API "
            "servers and scheduler are down - here the scheduler "
            "is healthy and faithfully enforcing the constraint "
            "as written; and it is not kubernetes-hpa-flapping "
            "or kubernetes-vpa-hpa-conflict, where the desired "
            "replica count itself is wrong - here twelve is the "
            "right number and the pods exist, they just cannot "
            "be placed. The team must not delete the spread "
            "constraint permanently and lose zone resilience, "
            "nor raise replicas or maxSkew sky-high and pile "
            "every pod into one zone, nor untaint the "
            "half-upgraded nodes or add a toleration so checkout "
            "lands back on nodes being drained, nor force-delete "
            "the pending pods to watch identical ones pend "
            "again; instead set nodeTaintsPolicy to Honor on the "
            "constraint, so domains whose nodes carry a taint "
            "the pod does not tolerate are excluded from the "
            "skew calculation and the empty drained zone stops "
            "pinning the global minimum at zero, keep maxSkew 1 "
            "and DoNotSchedule for the zones that can actually "
            "run pods, preflight future drains against the "
            "constraint, and alert on pending-pod age, "
            "FailedScheduling events naming topology spread, "
            "and per-zone replica counts. The primary acks in "
            "4m, on time against the standard policy's 5m "
            "window, then fixes the constraint while the impact "
            "grows from a drained zone still counted as an empty "
            "domain to replacements Pending beside spare "
            "capacity to checkout timing out at eight of twelve "
            "replicas. The fix is only real once a probe in "
            "every region proves both halves - with one zone "
            "tainted and drained, replacements schedule into "
            "the surviving zones and checkout completes at full "
            "replica count, while with all three zones "
            "schedulable the replicas return to an even 4/4/4 "
            "within maxSkew 1 and a placement that would break "
            "the skew against an untainted zone is still "
            "refused."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - replacements
        # scheduling into the surviving zones while one zone
        # is tainted and drained, with checkout completing at
        # full replica count, and an even 4/4/4 spread with
        # skew-breaking placements still refused once every
        # zone is schedulable - 5m in us-east, 9m in us-west
        # and 12m in eu-west, where the fleet is largest and
        # each cluster's spread constraint is re-proved zone
        # by zone. The total is 26m, 17m more than the 9m
        # default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 12,
        },
        hints=(
            "If replacement pods stay Pending beside spare "
            "capacity after a zone drain, read the "
            "FailedScheduling event before adding nodes: with "
            "maxSkew 1 and DoNotSchedule, a drained zone that "
            "still counts as an eligible domain holds zero pods "
            "and pins the global minimum at zero, so any "
            "placement in a surviving zone breaks the skew.",
            "Do not delete the spread constraint, raise "
            "replicas, or untaint half-upgraded nodes; set "
            "nodeTaintsPolicy to Honor so tainted domains the "
            "pod does not tolerate leave the skew calculation, "
            "and keep maxSkew 1 DoNotSchedule for zones that "
            "can actually run pods.",
            "Prove both halves per region - with one zone "
            "tainted and drained, replacements schedule into "
            "the surviving zones and checkout completes at full "
            "replica count, while with all zones schedulable "
            "replicas return to 4/4/4 and a skew-breaking "
            "placement is still refused; eu-west is slowest.",
        ),
        impact_stages=(
            "A node-pool upgrade cordons, taints and drains one "
            "availability zone, and checkout's maxSkew 1 "
            "DoNotSchedule zone spread constraint has no "
            "nodeTaintsPolicy, so it defaults to Ignore",
            "The drained zone still counts as an eligible "
            "topology domain holding zero pods, pinning the "
            "global minimum at zero, so every replacement pod "
            "would break maxSkew in a surviving zone and stays "
            "Pending beside spare capacity",
            "Checkout runs at eight of twelve replicas, the "
            "surviving pods saturate and shoppers time out "
            "while the deployment, HPA and scheduler all report "
            "doing exactly what they were told",
        ),
    ),

    "http2-goaway-last-stream-id": Scenario(
        name="http2-goaway-last-stream-id",
        service="checkout-edge",
        title=(
            "Checkout's edge drains connections for a deploy "
            "with GOAWAY last-stream-id 0 after already "
            "processing checkout POSTs, so clients correctly "
            "retry requests the server already ran and "
            "shoppers are charged twice"
        ),
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections, and GOAWAY is how an endpoint tells "
            "a peer it is going away: its last-stream-id is "
            "the highest stream identifier the sender "
            "processed or will process, so streams above it "
            "were not processed and may be retried safely on "
            "a new connection, even non-idempotent ones, "
            "while streams at or below it may already have "
            "run and must not be retried blindly. A new "
            "connection-draining path for rolling deploys "
            "initialises that field to 0 and never updates it "
            "from the streams actually dispatched to the "
            "origin, so every draining node announces "
            "last-stream-id 0 - in effect, 'I processed "
            "nothing' - while checkout POSTs on streams 37 "
            "and 41 have already created orders and taken "
            "payment and their responses have not reached "
            "the client. The connection closes, the client "
            "or its proxy does exactly what the protocol "
            "allows, treats every stream above 0 as "
            "unprocessed, and retries the POST on a fresh "
            "connection, and because checkout enforces no "
            "idempotency key the retry creates a second "
            "order and a second charge. Duplicate orders "
            "spike in step with each deploy wave, error "
            "rates stay low, every duplicate pair splits "
            "across a draining node and a fresh one, and the "
            "GOAWAY frames in the edge logs all read zero "
            "beside request logs full of high stream ids. "
            "This is not http2-rapid-reset-mitigation, where "
            "an attacker churns streams with resets - here "
            "no attacker is involved and the server's own "
            "drain lies about what it ran; it is not "
            "tls-early-data-replay, where captured 0-RTT "
            "data is replayed at the TLS layer - here each "
            "retry is a fresh, legitimate request the "
            "client was told was safe; and it is not "
            "http2-max-concurrent-streams-churn, where the "
            "stream table is pinned at its cap - here "
            "concurrency is ordinary and the harm is the "
            "processing boundary being misreported. The "
            "team must not stop draining and kill "
            "connections outright, which leaves every "
            "in-flight request in an unknown state, nor "
            "send last-stream-id 2^31-1 on the final GOAWAY "
            "and claim everything was processed, which "
            "silently drops requests that never ran, nor "
            "disable HTTP/2 or tell clients never to retry, "
            "which breaks the safe-retry contract GOAWAY "
            "exists to provide, nor refund duplicates by "
            "hand while each deploy wave makes more; "
            "instead track the highest stream id actually "
            "dispatched per connection and put that value "
            "in the final GOAWAY, use the two-step graceful "
            "shutdown - a first GOAWAY with the maximum id "
            "to stop new streams, a wait of about a round "
            "trip, then a second GOAWAY with the real last "
            "processed id - never dispatch a stream above "
            "the id the final GOAWAY announces, enforce an "
            "idempotency key on checkout POSTs as defence "
            "in depth, reconcile and refund the duplicates "
            "already made, and alert on GOAWAY "
            "last-stream-id values that disagree with the "
            "streams a connection dispatched and on "
            "duplicate-order rate during deploys. The "
            "primary acks in 2m, on time against the "
            "standard policy's 5m window, then fixes the "
            "drain while the impact grows from draining "
            "nodes announcing last-stream-id 0 to clients "
            "retrying POSTs the origin already ran to "
            "shoppers holding duplicate orders and double "
            "charges from every deploy wave. The fix is "
            "only real once a probe in every region proves "
            "both halves - a connection drained mid-checkout "
            "announces the real last processed stream id "
            "and the shopper ends with exactly one order, "
            "while a stream above that id is still retried "
            "safely on a new connection and completes "
            "exactly once."
        ),
        ack_delay_min=(2,),
        mitigate_delay_min=22,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a connection
        # drained mid-checkout announcing the real last
        # processed stream id with exactly one order
        # resulting, and a stream above that id still
        # retrying safely on a new connection and completing
        # exactly once - 4m in us-east, 7m in us-west and
        # 11m in eu-west, where the edge fleet is largest
        # and each node's drain path is re-proved. The total
        # is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            "If duplicate orders spike in step with deploy "
            "waves, read the GOAWAY frames before blaming "
            "client retries: last-stream-id 0 beside "
            "dispatched high stream ids tells clients "
            "nothing was processed, so retrying a checkout "
            "POST that already ran is protocol-correct.",
            "Do not kill connections outright, claim the "
            "maximum stream id on the final GOAWAY, or ban "
            "retries; track the highest dispatched stream "
            "id per connection, drain in two GOAWAY steps, "
            "never dispatch above the announced id, and "
            "enforce checkout idempotency keys.",
            "Prove both halves per region - a connection "
            "drained mid-checkout announces the real last "
            "processed id and yields exactly one order, "
            "while a stream above that id retries safely "
            "and completes exactly once; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "A rolling deploy drains checkout's edge nodes, "
            "and the new drain path sends GOAWAY with "
            "last-stream-id 0 on every connection regardless "
            "of the streams already dispatched",
            "Clients and proxies treat every stream above 0 "
            "as unprocessed, as the protocol allows, and "
            "retry checkout POSTs the origin already ran on "
            "fresh connections",
            "Shoppers hold duplicate orders and double "
            "charges from every deploy wave while error "
            "rates stay low and each duplicate pair splits "
            "across a draining node and a fresh one",
        ),
    ),


    "kubernetes-priority-preemption": Scenario(
        name="kubernetes-priority-preemption",
        service="checkout-platform",
        title=(
            "A platform PriorityClass marked globalDefault "
            "gives every pod without an explicit class a "
            "priority above checkout, so pending batch jobs "
            "preempt checkout replicas to schedule and the "
            "replacements cannot preempt them back"
        ),
        severity="critical",
        description=(
            "Checkout runs twelve replicas on Kubernetes with "
            "an explicit priorityClassName, checkout-critical, "
            "worth 10000, and a PodDisruptionBudget keeping "
            "most replicas available through voluntary "
            "disruptions. The platform team then creates a "
            "new PriorityClass, platform-critical, worth "
            "100000, for platform daemons that omit a class, "
            "and marks it globalDefault: true, intending it "
            "as a convenience for their own namespace. But "
            "globalDefault is cluster-wide, not per "
            "namespace: every pod created without a "
            "priorityClassName, in any namespace, inherits "
            "platform-critical and its priority of 100000 - "
            "including recommendation backfills, preview "
            "environments and cron batch jobs that never "
            "asked for a class at all, and whose effective "
            "priority now sits far above checkout's 10000. "
            "Nothing breaks while the cluster has spare "
            "capacity. During a sale, with the nodes full, "
            "a wave of backfill jobs is submitted and their "
            "pods stay Pending for want of room, so the "
            "scheduler does exactly what priority and "
            "preemption tell it to do: it preempts "
            "lower-priority pods on a node to make room, "
            "and the lower-priority pods it can remove are "
            "checkout replicas at 10000. The "
            "PodDisruptionBudget does not stop this, "
            "because preemption is an involuntary "
            "disruption, not a voluntary eviction through "
            "the eviction API the budget governs. Checkout "
            "replacements are created at 10000 and cannot "
            "preempt the batch pods now running at 100000, "
            "so they stay Pending, the next batch wave "
            "preempts more replicas, and checkout shrinks "
            "toward the budget floor and below it while "
            "batch work starts promptly, no deploy has "
            "happened, the HPA's desired count is right, "
            "and the only explanation in the events is "
            "Preempted beside the missing replicas. This "
            "is not kubernetes-pdb-stuck-drain, where a "
            "PodDisruptionBudget blocks voluntary evictions "
            "and pods never leave - here the budget is "
            "bypassed entirely and pods leave too easily; "
            "it is not kubernetes-topology-spread-skew, "
            "where replacements cannot land because a "
            "spread constraint refuses every placement - "
            "here placement rules are fine and the "
            "replacements simply lose on priority; and it "
            "is not kubernetes-hpa-flapping or "
            "kubernetes-vpa-hpa-conflict, where the desired "
            "replica count itself is wrong - here twelve "
            "is right and the scheduler is faithfully "
            "enforcing a priority nobody meant to grant. "
            "The team must not raise checkout into a "
            "priority arms race above the system classes, "
            "nor delete the PodDisruptionBudget that never "
            "caused this, nor disable preemption or stop "
            "the scheduler and lose the mechanism that "
            "protects genuinely critical pods, nor just "
            "delete the running batch pods while their "
            "controllers recreate them still inheriting "
            "100000; instead remove globalDefault from "
            "platform-critical so pods without a class "
            "fall back to the ordinary default priority, "
            "give batch workloads an explicit low "
            "PriorityClass with preemptionPolicy: Never so "
            "they wait rather than preempt but can still "
            "be preempted, recreate the already-running "
            "batch pods because a pod's priority is "
            "stamped at creation and editing or deleting "
            "the class does not change existing pods, keep "
            "checkout's explicit class, restrict who may "
            "create PriorityClasses or set globalDefault "
            "through admission policy and RBAC, since the "
            "resource is cluster-scoped, bound batch with "
            "namespace quotas and keep capacity headroom, "
            "and alert on Preempted events, on pods whose "
            "effective priority exceeds their namespace's "
            "ceiling, and on checkout ready replicas "
            "falling without a deploy. The primary acks "
            "in 3m, on time against the standard policy's "
            "5m window, then fixes the class while the "
            "impact grows from a globalDefault class "
            "silently outranking checkout to pending batch "
            "jobs preempting checkout replicas to checkout "
            "shrinking below its disruption budget while "
            "batch work starts on time. The fix is only "
            "real once a probe in every region proves "
            "both halves - on a capacity-constrained node "
            "a pending batch pod waits without preempting "
            "checkout and a pod with no class gets the "
            "ordinary default priority, while a pending "
            "checkout-critical pod can still preempt a "
            "running batch pod when it genuinely needs "
            "the room."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a pending batch
        # pod waiting on a full node without preempting
        # checkout, with a classless pod getting the ordinary
        # default priority, and a pending checkout-critical
        # pod still preempting a running batch pod when it
        # needs the room - 6m in us-east, 8m in us-west and
        # 13m in eu-west, where the fleet is largest and
        # each cluster's PriorityClasses and effective pod
        # priorities are re-audited namespace by namespace.
        # The total is 27m, 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If checkout replicas vanish without a deploy "
            "while batch jobs start on full nodes, read the "
            "events for Preempted and compare effective pod "
            "priorities before blaming the HPA: a "
            "globalDefault PriorityClass is cluster-wide, "
            "so classless batch pods may outrank checkout "
            "and the disruption budget cannot stop "
            "preemption.",
            "Do not start a priority arms race, delete the "
            "disruption budget, or just delete batch pods "
            "their controllers will recreate at the same "
            "inherited priority; remove globalDefault, put "
            "batch on an explicit low class with "
            "preemptionPolicy: Never, recreate the running "
            "batch pods, and gate PriorityClass creation.",
            "Prove both halves per region - a pending batch "
            "pod waits on a full node without preempting "
            "checkout and a classless pod gets the default "
            "priority, while a pending checkout-critical "
            "pod still preempts a running batch pod; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "A platform PriorityClass worth 100000 is marked "
            "globalDefault, so every pod created without a "
            "priorityClassName - batch, preview and cron "
            "work included - silently inherits a priority "
            "far above checkout's explicit 10000",
            "On full nodes during a sale, pending batch jobs "
            "preempt lower-priority checkout replicas to "
            "schedule, and the PodDisruptionBudget cannot "
            "stop an involuntary preemption",
            "Checkout replacements at 10000 cannot preempt "
            "the batch pods running at 100000 and stay "
            "Pending, so checkout shrinks below its "
            "disruption budget while batch work starts "
            "promptly and shoppers time out",
        ),
    ),


    "http2-hpack-dynamic-table-eviction": Scenario(
        name="http2-hpack-dynamic-table-eviction",
        service="checkout-edge",
        title=(
            "A unique per-request tracing header is sent with "
            "HPACK incremental indexing, so each insertion "
            "evicts nearly the whole 4KB dynamic table and "
            "stable checkout headers are re-sent in full on "
            "every stream"
        ),
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 "
            "connections and re-encodes requests to the origin "
            "over long-lived pooled HTTP/2 connections, where "
            "HPACK header compression is supposed to make "
            "repeated headers nearly free: the first request on "
            "a connection inserts stable fields such as "
            ":authority, cookie, user-agent and accept-language "
            "into the dynamic table, and later streams on the "
            "same connection reference them by index in a few "
            "bytes. An observability rollout then adds an "
            "x-checkout-context header to every origin request "
            "- roughly 3.5KB of JSON carrying experiment "
            "assignments, cart features and trace baggage, "
            "unique to that one request - and the encoder "
            "library is left at its index-everything default, "
            "so the header goes out as a literal with "
            "incremental indexing. But the origin advertised "
            "the default SETTINGS_HEADER_TABLE_SIZE of 4096 "
            "octets, and an HPACK entry costs name plus value "
            "plus 32 octets, so inserting one 3.5KB context "
            "entry evicts oldest entries until it fits - which "
            "is nearly the whole table, including the cookie "
            "and :authority inserted moments earlier in the "
            "same header block. The next stream on the "
            "connection therefore finds none of its stable "
            "headers indexed and sends them all as literals "
            "again, then its own unique context header is "
            "inserted and evicts them again, so the table "
            "thrashes on every request and compression never "
            "amortises: header bytes per request jump from a "
            "couple of hundred to over 4KB, HEADERS frames "
            "spill into CONTINUATION frames, edge and origin "
            "burn CPU encoding, decoding and evicting, and "
            "shoppers with large cookies cross the origin's "
            "header-list limit and get stream resets while the "
            "origin's handlers, the network and HTTP/1.1 "
            "clients all look healthy. Nothing is out of spec - "
            "eviction is exactly what HPACK defines - which is "
            "why dashboards blame payload size instead of "
            "indexing policy. This is not http2-continuation- "
            "flood, where an attacker sends CONTINUATION frames "
            "that never set END_HEADERS - here legitimate "
            "clients finish every header block, it is just "
            "enormous every time; it is not http2-flow-control- "
            "window-stall, because HEADERS frames are not flow- "
            "controlled and no window is exhausted; and it is "
            "not http2-max-concurrent-streams-churn, where the "
            "stream count is the weapon - here ordinary stream "
            "counts carry pathological header blocks. The team "
            "must not simply raise SETTINGS_HEADER_TABLE_SIZE "
            "until the thrashing stops, because a bigger table "
            "only delays eviction, costs decoder memory on "
            "every connection and widens the HPACK memory- "
            "exhaustion surface, nor disable HPACK or HTTP/2 "
            "entirely and lose compression for the headers that "
            "benefit, nor drop tracing or the cookie to make "
            "room; instead send volatile per-request headers as "
            "literals without indexing (never-indexed where the "
            "value is sensitive), index only an allowlist of "
            "stable fields, shrink the context header to "
            "identifiers the origin can resolve rather than a "
            "JSON blob, cap total header size at the edge, and "
            "alert on dynamic table evictions per request, "
            "indexed-field hit rate and header bytes per "
            "request so a future header cannot silently "
            "reintroduce the thrash. The primary acks in 4m, on "
            "time against the standard policy's 5m window, then "
            "fixes the indexing policy while the impact grows "
            "from a unique context header evicting the table to "
            "stable headers re-sent in full on every stream to "
            "large-cookie shoppers reset at the origin's "
            "header-list limit. The fix is only real once a "
            "probe in every region proves both halves - "
            "repeated requests on one connection reference the "
            "stable headers by index with the context header "
            "present but never indexed and header bytes back "
            "near the indexed baseline, while a genuinely "
            "oversized header list is still refused."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=26,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - repeated streams
        # on one connection referencing stable headers by
        # index with the context header present but never
        # indexed, and a genuinely oversized header list
        # still refused - 5m in us-east, 8m in us-west and
        # 12m in eu-west, where the edge fleet is largest
        # and each pool's encoder policy is re-audited.
        # The total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
            "If header bytes per request jump after an "
            "observability rollout while handlers and bandwidth "
            "look fine, check what the encoder indexes: a "
            "unique multi-KB header sent with incremental "
            "indexing evicts nearly the whole 4096-octet HPACK "
            "dynamic table on every request, so stable headers "
            "are never reused."
        ),
            (
            "Do not just raise SETTINGS_HEADER_TABLE_SIZE, "
            "disable HPACK, or drop tracing; send per-request "
            "headers without indexing, index only stable "
            "fields, shrink the context header to identifiers, "
            "and alert on evictions and indexed-field hit rate."
        ),
            (
            "Prove both halves per region - repeated streams on "
            "one connection reference stable headers by index "
            "with the context header present but unindexed, "
            "while a genuinely oversized header list is still "
            "refused; eu-west is slowest."
        ),
        ),
        impact_stages=(
            (
            "An observability rollout adds a unique roughly "
            "3.5KB x-checkout-context header to every origin "
            "request and the encoder indexes it incrementally, "
            "so each insertion evicts nearly the whole "
            "4096-octet HPACK dynamic table"
        ),
            (
            "Stable headers such as :authority and cookie are "
            "evicted before the next stream can reference them, "
            "so every request re-sends them as literals and "
            "header bytes per request jump from a couple of "
            "hundred to over 4KB"
        ),
            (
            "HEADERS spill into CONTINUATION frames, edge and "
            "origin burn CPU on encode, decode and eviction "
            "churn, and shoppers with large cookies cross the "
            "origin header-list limit and get stream resets "
            "while HTTP/1.1 stays healthy"
        ),
        ),
    ),


    "kubernetes-oomkill-memory-limit": Scenario(
        name="kubernetes-oomkill-memory-limit",
        service="checkout-platform",
        title=(
            "A cost-optimisation rollout sets checkout's memory limit below "
            "its peak working set, so healthy pods are OOMKilled at sale "
            "traffic while the nodes sit half empty"
        ),
        severity="critical",
        description=(
            "Checkout runs twelve replicas on Kubernetes with a memory "
            "request of 1Gi and a memory limit of 2Gi, and its measured "
            "working set - heap, off-heap buffers, the injected sidecar and "
            "page cache the kernel charges to the container's cgroup - "
            "peaks at about 1.4Gi during a sale. A cost-optimisation "
            "rollout then right-sizes from average rather than peak usage "
            "and sets request and limit both to 768Mi, reasoning that equal "
            "request and limit means Guaranteed QoS and therefore "
            "protection. But QoS class only orders eviction under node "
            "memory pressure; it does not raise the cgroup ceiling, and a "
            "memory limit is a hard cap, not a scheduling hint: when a "
            "container's usage crosses it the kernel OOM-kills a process in "
            "that cgroup even though the node has gigabytes free. Nothing "
            "breaks at ordinary traffic, where the working set sits near "
            "600Mi, but at sale peak the cart cache and TLS buffers push "
            "every pod toward its real 1.4Gi peak, each crosses 768Mi, and "
            "the kernel kills the checkout process - exit code 137, reason "
            "OOMKilled, restart count climbing - in the middle of "
            "checkouts. Restarted pods come back cold, readiness flaps, the "
            "survivors absorb the dead pods' traffic and cross the limit "
            "sooner, so the kills cascade across the fleet while node "
            "memory graphs stay half empty, no pod is evicted, the HPA sees "
            "unremarkable CPU, and the deployment itself rolled out cleanly "
            "days earlier. This is not memory-leak, where an unbounded "
            "cache climbs steadily until any limit is crossed and rolling "
            "back plus capping the cache is the fix - here memory is flat "
            "and bounded, the working set is legitimate, and only the "
            "ceiling moved below it; it is not "
            "kubernetes-priority-preemption, where the scheduler removes "
            "pods to place higher-priority work - here nothing is preempted "
            "and the kernel kills from inside the cgroup; and it is not "
            "kubernetes-vpa-hpa-conflict, where the replica count itself is "
            "wrong - here twelve replicas is right and each one dies at the "
            "same memory line. The team must not remove the memory limit or "
            "raise it to the size of a node, which trades a contained "
            "cgroup kill for node-level OOM and eviction of neighbours and "
            "destroys binpacking, nor only raise the request, which changes "
            "scheduling and QoS but leaves the 768Mi cap exactly where it "
            "kills, nor just add replicas or restart pods, since every "
            "replica still dies when its own working set crosses the line; "
            "instead set the limit above the measured peak working set with "
            "headroom - heap, off-heap, sidecar and charged page cache "
            "counted, not average RSS alone - keep the request near typical "
            "usage so scheduling stays honest, size the runtime heap "
            "against the cgroup limit rather than host memory, bound the "
            "cart cache and queues so the peak itself is predictable, "
            "load-test at sale peak before the next right-sizing, and alert "
            "on working set as a share of limit, OOMKilled events and "
            "restart rate so a limit drifting toward the working set pages "
            "before shoppers do. The primary acks in 3m, on time against "
            "the standard policy's 5m window, then restores a limit above "
            "the peak working set while the impact grows from a right-sized "
            "limit below the peak to pods OOMKilled mid-checkout to "
            "survivors absorbing traffic and crossing the limit in cascade. "
            "The fix is only real once a probe in every region proves both "
            "halves - sale-peak load completes checkouts with no OOMKill or "
            "restart and working-set headroom to spare, while a test "
            "container that genuinely exceeds its own limit is still "
            "OOMKilled, so the isolation the limit exists for still holds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - sale-peak load
        # completing checkouts with no OOMKill or restart and
        # headroom to spare, and a test container that
        # genuinely exceeds its limit still OOMKilled - 4m in
        # us-east, 7m in us-west and 12m in eu-west, where the
        # fleet is largest and each cluster's limits are
        # re-audited against peak working sets.
        # The total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            (
            "If pods die with exit code 137 and reason OOMKilled while node "
            "memory is half empty and nothing is evicted, suspect the "
            "container's own cgroup limit, not node pressure: compare "
            "working set at peak, sidecar and page cache included, against "
            "the limit that was just right-sized."
        ),
            (
            "Do not remove the limit, raise only the request, or just add "
            "replicas; set the limit above the measured peak working set "
            "with headroom, keep the request near typical usage, size the "
            "heap against the cgroup, and alert on working set as a share "
            "of limit."
        ),
            (
            "Prove both halves per region - sale-peak load completes "
            "checkouts with no OOMKill or restart and headroom to spare, "
            "while a test container that genuinely exceeds its limit is "
            "still OOMKilled; eu-west is slowest."
        ),
        ),
        impact_stages=(
            (
            "A cost-optimisation rollout sets checkout's memory request and "
            "limit both to 768Mi from average usage, below its roughly "
            "1.4Gi peak working set, mistaking Guaranteed QoS for "
            "protection against the cgroup cap"
        ),
            (
            "At sale peak the cart cache and TLS buffers push pods across "
            "768Mi and the kernel OOM-kills checkout processes mid-checkout "
            "- exit code 137, restart counts climbing - while the nodes sit "
            "half empty and nothing is evicted"
        ),
            (
            "Restarted pods come back cold, readiness flaps, and survivors "
            "absorb the dead pods' traffic and cross the limit sooner, so "
            "OOMKills cascade across the fleet and shoppers time out"
        ),
        ),
    ),


    "http2-header-list-size-limit": Scenario(
        name="http2-header-list-size-limit",
        service="checkout-edge",
        title=(
            "A header-hardening rollout drops the origin's HTTP/2 "
            "header-list limit to 8KB below loyal shoppers' cookie jars, "
            "so logged-in checkouts are refused while new shoppers and "
            "synthetics stay green"
        ),
        severity="critical",
        description=(
            "Checkout's edge terminates shoppers' HTTP/2 connections and "
            "forwards requests to the origin over pooled HTTP/2, "
            "advertising a SETTINGS_MAX_HEADER_LIST_SIZE of 65536 octets, "
            "and the origin historically accepted header lists up to "
            "32768 octets. That size is not the bytes on the wire: it is "
            "the decoded header list, each field counted as its name plus "
            "its value plus 32 octets of overhead, so HPACK compression "
            "does not shrink a list below the limit. A header-hardening "
            "rollout then lowers the origin's limit to 8192 octets to "
            "bound header memory, without measuring the lists real "
            "shoppers send or lowering what the edge advertises. "
            "Logged-in loyal shoppers carry years of accumulated cookies "
            "- session, consent choices, experiment assignments, loyalty "
            "and fraud signals, several scoped to the parent domain so "
            "they ride along on every checkout request - plus user-agent, "
            "accept and tracing baggage, and their decoded lists "
            "routinely measure 11KB to 14KB. New shoppers and the "
            "synthetic checks, with a cookie or two, sit near 1KB and "
            "stay green, so the rollout passes every dashboard while the "
            "origin refuses exactly the shoppers most likely to buy: each "
            "oversized list is rejected before any handler runs, with 431 "
            "Request Header Fields Too Large or a stream reset, retries "
            "resend the identical cookie jar and fail identically, and "
            "clearing cookies fixes it only by logging the shopper out "
            "and discarding their cart. Nothing is malformed, no single "
            "header is absurd, the origin is healthy and idle, and the "
            "failures correlate with account age and cookie-jar size "
            "rather than with any deploy to checkout itself. This is not "
            "http2-hpack-dynamic-table-eviction, where compression stops "
            "amortising and header blocks are large on the wire - here "
            "the blocks compress fine and the decoded list itself is over "
            "the cap; it is not http2-continuation-flood, where an "
            "attacker never finishes a header block - here every block is "
            "complete, legitimate and refused on size alone; and it is "
            "not waf-rules-block, where a rule inspects header content "
            "and blocks it - here no content is inspected and only the "
            "accounting total matters. The team must not raise the limit "
            "to unlimited and reopen the header-memory exhaustion the "
            "hardening meant to close, nor only raise what the edge "
            "advertises while the origin still refuses at 8192, nor tell "
            "shoppers to clear cookies, drop the session cookie, or "
            "disable HTTP/2; instead align the advertised and enforced "
            "limits, set the origin cap above the measured p99 decoded "
            "list with headroom (back toward 32768, not infinity), prune "
            "the cookie jar at the source by expiring stale experiment "
            "and consent cookies, moving state server-side and scoping "
            "cookies to the paths and hosts that need them, strip "
            "internal baggage at the edge before forwarding, add a "
            "synthetic carrying a realistic loyal-shopper cookie jar, and "
            "alert on 431 and stream-reset rate broken down by decoded "
            "header-list size so the next tightening is measured against "
            "real lists before it ships. The primary acks in 3m, on time "
            "against the standard policy's 5m window, then aligns the "
            "limits and prunes the jar while the impact grows from a "
            "hardened 8KB cap below real lists to loyal shoppers refused "
            "before any handler runs to retries resending the same jar "
            "and support telling shoppers to clear cookies. The fix is "
            "only real once a probe in every region proves both halves - "
            "a realistic 12KB logged-in cookie jar completes checkout, "
            "while a genuinely oversized header list is still refused, so "
            "the memory bound the limit exists for still holds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=27,
        resolve_delay_min=14,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a realistic 12KB
        # logged-in cookie jar completing checkout, and a
        # genuinely oversized header list still refused - 4m
        # in us-east, 8m in us-west and 11m in eu-west, where
        # consent-cookie variants make the jars largest and
        # each pool's limits are re-audited.
        # The total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 11,
        },
        hints=(
            (
            "If logged-in shoppers get 431 or stream resets while new "
            "shoppers and synthetics stay green, measure the decoded "
            "header list - name plus value plus 32 octets per field, "
            "cookies included - against the origin's limit; HPACK "
            "compression does not shrink that accounting."
        ),
            (
            "Do not raise the limit to unlimited, only raise what the "
            "edge advertises, or tell shoppers to clear cookies; align "
            "advertised and enforced limits above the measured p99 list, "
            "prune and rescope the cookie jar, and strip internal baggage "
            "at the edge."
        ),
            (
            "Prove both halves per region - a realistic 12KB logged-in "
            "cookie jar completes checkout, while a genuinely oversized "
            "header list is still refused; eu-west is slowest."
        ),
        ),
        impact_stages=(
            (
            "A header-hardening rollout lowers the origin's HTTP/2 "
            "header-list limit to 8192 octets without measuring real "
            "lists, while the edge still advertises 65536"
        ),
            (
            "Loyal shoppers' accumulated cookie jars push decoded lists "
            "to 11KB-14KB and the origin refuses each one with 431 or a "
            "stream reset before any handler runs, while new shoppers "
            "stay green"
        ),
            (
            "Retries resend the identical cookie jar and fail "
            "identically, clearing cookies logs shoppers out and discards "
            "carts, and support cannot explain why only the best "
            "customers fail"
        ),
        ),
    ),


    "kubernetes-cpu-throttling-cfs-quota": Scenario(
        name="kubernetes-cpu-throttling-cfs-quota",
        service="checkout-platform",
        title=(
            "A cost rollout cuts checkout's CPU limit to 500m from "
            "average usage, so its multithreaded pods exhaust the "
            "50ms CFS quota early in every 100ms period and stall "
            "throttled while node and average CPU look idle"
        ),
        severity="critical",
        description=(
            "Checkout runs twelve replicas on Kubernetes with a 500m "
            "CPU request and, until now, a 2000m CPU limit, and its "
            "measured average CPU use is only about 300m per pod. A "
            "CPU request is a scheduling and autoscaling input, but a "
            "CPU limit is enforced by the kernel's CFS bandwidth "
            "control as a quota per period: 500m means 50ms of CPU "
            "time in every 100ms period, shared by every thread in "
            "the container. A cost and fairness rollout, reasoning "
            "from that 300m average, cuts the limit from 2000m to "
            "500m so request equals limit. Checkout is not "
            "single-threaded, though: sixteen worker threads plus "
            "TLS, JSON encoding and garbage collection run in "
            "parallel, and at sale peak a burst of checkouts wakes "
            "many of them at once. Five threads running flat out burn "
            "the whole 50ms quota in about 10ms of wall time, after "
            "which the kernel throttles the entire container - every "
            "thread frozen, however urgent - until the next 100ms "
            "period begins. So average CPU still reads near 300m, "
            "well under the limit, the nodes sit half idle, no pod "
            "restarts and nothing is OOMKilled, yet p99 checkout "
            "latency jumps past 400ms in a sawtooth of stalls, "
            "shoppers time out and retry, and the retries arrive as "
            "fresh bursts that exhaust the next period's quota even "
            "earlier. Steady-state load tests and the CPU-utilisation "
            "dashboard both stay green because neither shows the "
            "within-period shape; only "
            "container_cpu_cfs_throttled_periods_total climbing "
            "against container_cpu_cfs_periods_total, and throttled "
            "seconds accumulating, name the mechanism. This is not "
            "kubernetes-oomkill-memory-limit, where a memory limit is "
            "a hard ceiling and crossing it kills the process with "
            "exit code 137 - here nothing dies and the CPU cap only "
            "ever delays; it is not kubernetes-hpa-flapping, where "
            "the replica count oscillates - here the count is steady "
            "and each pod stalls in place; and it is not "
            "kubernetes-vpa-hpa-conflict, where two autoscalers fight "
            "over the request that denominates utilisation - here no "
            "autoscaler moves and the limit's quota is the whole "
            "story. The team must not raise only the request, which "
            "changes scheduling and the HPA denominator but not the "
            "quota by a millisecond, nor just add replicas, which "
            "leaves every pod throttling on its own bursts at higher "
            "cost, nor strip the limit with no guardrail and let a "
            "runaway pod starve its neighbours; instead raise the "
            "limit back above the measured burst need with headroom "
            "(toward the old 2000m, not infinity), keep the request "
            "near typical usage, size the runtime's thread pool to "
            "the quota it actually has, alert on throttled-period "
            "ratio rather than average utilisation, and load-test "
            "with bursty, parallel traffic instead of a steady "
            "stream. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then raises the limit and "
            "right-sizes the thread pool while the impact grows from "
            "a 500m limit set from average usage to pods frozen for "
            "most of every period to retries deepening each burst. "
            "The fix is only real once a probe in every region proves "
            "both halves - bursty sale-peak load completes checkouts "
            "at normal p99 with the throttled-period ratio near zero, "
            "while a synthetic CPU hog in the same container is still "
            "capped at the raised limit, so the fairness bound the "
            "limit exists for still holds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - bursty sale-peak
        # load at normal p99 with throttled periods near
        # zero, and a synthetic CPU hog still capped at the
        # raised limit - 5m in us-east, 8m in us-west and
        # 12m in eu-west, where the sale-peak burst profile
        # is largest and the throttling ratio takes longest
        # to prove flat.
        # The total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
            "If p99 latency sawtooths while average CPU sits well "
            "under the limit and nodes are idle, check throttling, "
            "not utilisation: "
            "container_cpu_cfs_throttled_periods_total against "
            "periods total. A 500m limit is 50ms of CPU per 100ms "
            "period for all threads combined."
        ),
            (
            "Do not raise only the request or just add replicas; "
            "raise the limit above the measured burst need with "
            "headroom, keep the request near typical usage, and size "
            "the thread pool to the quota."
        ),
            (
            "Prove both halves per region - bursty sale-peak load at "
            "normal p99 with throttled periods near zero, while a "
            "synthetic CPU hog is still capped at the raised limit; "
            "eu-west is slowest."
        ),
        ),
        impact_stages=(
            (
            "A cost rollout cuts checkout's CPU limit from 2000m to "
            "500m from its 300m average usage, turning the limit into "
            "a 50ms CFS quota in every 100ms period"
        ),
            (
            "At sale peak sixteen worker threads burn the quota in "
            "about 10ms and the kernel throttles every thread for the "
            "rest of the period, so p99 latency passes 400ms while "
            "average CPU and the nodes look idle"
        ),
            (
            "Shoppers time out and retry, the retries land as fresh "
            "bursts that exhaust each period's quota earlier, and "
            "checkout stalls in a sawtooth no utilisation dashboard "
            "explains"
        ),
        ),
    ),


    "http3-qpack-blocked-streams": Scenario(
        name="http3-qpack-blocked-streams",
        service="checkout-edge",
        title=(
            "An HTTP/3 rollout lets the edge encoder reference "
            "QPACK dynamic-table entries before their inserts are "
            "acknowledged, so request streams block waiting for "
            "the encoder stream while the QUIC connection itself "
            "stays healthy"
        ),
        severity="critical",
        description=(
            "Checkout's edge re-encodes shopper requests to the "
            "origin over pooled HTTP/3 connections, where QPACK "
            "compresses headers with a dynamic table shared across "
            "streams: the encoder inserts entries on its dedicated "
            "unidirectional encoder stream, the decoder acknowledges "
            "them on the decoder stream, and a request stream's "
            "header block names a Required Insert Count - the "
            "dynamic entries it references must have been received "
            "before it can be decoded. QUIC streams are independent, "
            "so a request stream can arrive before the encoder-stream "
            "data it depends on; the decoder then blocks that stream, "
            "buffering its header block until the inserts land, and "
            "SETTINGS_QPACK_BLOCKED_STREAMS is the decoder's promise "
            "of how many streams it will buffer that way - the encoder "
            "must never risk blocking more than that. The origin "
            "advertises a 4096-octet table and 16 blocked streams. "
            "An HTTP/3 rollout that turns on aggressive indexing of "
            "per-shopper headers - session, consent and experiment "
            "fields - starts referencing freshly inserted entries on "
            "dozens of concurrent request streams immediately, before "
            "any Insert Count Increment comes back, and treats the "
            "blocked-streams limit as a buffering hint rather than a "
            "hard encoder-side cap. While the encoder stream keeps "
            "up nothing looks wrong, but when its packets are lost or "
            "reordered the inserts lag, request streams arrive "
            "referencing a Required Insert Count the origin has not "
            "received, and they block - first sixteen, then far "
            "beyond the advertised limit, header blocks buffered and "
            "undecodable, checkouts hanging with no error and no "
            "reset. The QUIC connection is healthy, loss recovery is "
            "working, small requests and synthetics whose headers "
            "come from the static table decode instantly, and "
            "HTTP/2 fallback is unaffected, so transport dashboards "
            "stay green while head-of-line blocking - the thing "
            "QUIC stream independence was supposed to remove - "
            "returns at the header layer; shopper retries open fresh "
            "streams that reference the same unacknowledged entries "
            "and block behind the same missing inserts. This is not "
            "http2-hpack-dynamic-table-eviction, where header blocks "
            "are large but always decodable because HPACK inserts "
            "travel in order on the one connection - here the blocks "
            "are small and simply cannot be decoded yet; it is not "
            "http2-flow-control-window-stall, where a sender waits "
            "for DATA credit - here the bytes arrived and the "
            "decoder is waiting for inserts; and it is not "
            "http3-quic-connection-migration-failure, where the "
            "path itself breaks - here the path and connection are "
            "fine and only the header dependency stalls. The team "
            "must not raise SETTINGS_QPACK_BLOCKED_STREAMS to buffer "
            "more blocked streams, which trades the stall for "
            "unbounded header memory and worse tail latency, nor "
            "grow the dynamic table, nor disable QPACK or HTTP/3 "
            "for good; instead cap the streams that can block well "
            "under the peer's advertised limit, reference a dynamic "
            "entry only once its insert is acknowledged (or send "
            "volatile per-shopper fields as literals until it is), "
            "prioritise the encoder stream so inserts are never the "
            "slowest bytes on the connection, and alert on blocked-"
            "stream count and duration, Required Insert Count lag "
            "against known received count, and unacknowledged "
            "encoder-stream bytes. The primary acks in 3m, on time "
            "against the standard policy's 5m window, then caps "
            "blockable streams and waits for insert acknowledgements "
            "while the impact grows from an encoder referencing "
            "unacknowledged entries to request streams blocked past "
            "the advertised limit to retries blocking behind the "
            "same missing inserts. The fix is only real once a "
            "probe in every region proves both halves - concurrent "
            "checkouts with dynamic headers complete even while the "
            "encoder stream is deliberately delayed, with blocked "
            "streams staying under the cap, while a synthetic stream "
            "referencing an insert count that never arrives is "
            "cancelled at the bound rather than buffered forever, "
            "so the memory bound the limit exists for still holds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - concurrent
        # checkouts with dynamic headers completing while
        # the encoder stream is delayed, blocked streams
        # under the cap, and a stream referencing inserts
        # that never arrive cancelled at the bound - 4m in
        # us-east, 7m in us-west and 12m in eu-west, where
        # consent variants make per-shopper headers most
        # varied and the dynamic table churns fastest.
        # The total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If HTTP/3 checkouts hang with a healthy QUIC "
            "connection and static-header synthetics stay green, "
            "check QPACK blocking: blocked-stream count, Required "
            "Insert Count against known received count, and "
            "unacknowledged encoder-stream bytes.",
            "Do not raise SETTINGS_QPACK_BLOCKED_STREAMS or grow "
            "the table; cap blockable streams under the peer's "
            "advertised limit and reference dynamic entries only "
            "once their inserts are acknowledged.",
            "Prove both halves per region - concurrent dynamic-"
            "header checkouts complete with the encoder stream "
            "delayed and blocked streams under the cap, while a "
            "stream referencing inserts that never arrive is "
            "cancelled at the bound; eu-west is slowest.",
        ),
        impact_stages=(
            "An HTTP/3 rollout indexes per-shopper headers and "
            "references fresh QPACK dynamic entries on concurrent "
            "streams before their inserts are acknowledged",
            "Encoder-stream packets lag and request streams arrive "
            "referencing a Required Insert Count the origin has "
            "not received, blocking far past the advertised 16 "
            "while the QUIC connection stays healthy",
            "Shoppers retry on fresh streams that reference the "
            "same unacknowledged entries and block behind the "
            "same missing inserts, so checkout hangs with no "
            "error any transport dashboard explains",
        ),
    ),


    "kubernetes-cpu-manager-static-policy": Scenario(
        name="kubernetes-cpu-manager-static-policy",
        service="checkout-platform",
        title=(
            "A kubelet CPU Manager static-policy rollout pins "
            "Guaranteed batch pods to exclusive CPUs and shrinks "
            "the shared pool, while Burstable checkout - the "
            "workload it was meant to pin - stays in that pool "
            "and contends for what is left"
        ),
        severity="critical",
        description=(
            "Checkout runs twelve replicas on 16-vCPU nodes and "
            "suffers p99 jitter whenever batch work lands beside "
            "it, so the platform team enables the kubelet CPU "
            "Manager static policy (--cpu-manager-policy=static, "
            "--reserved-cpus=0-1 for kubelet and system work) "
            "expecting checkout to be pinned to exclusive CPUs. "
            "Static policy only grants exclusive CPUs to a "
            "container in a Guaranteed QoS pod whose CPU request "
            "is a whole number - every container in the pod, "
            "sidecars included, must set CPU and memory requests "
            "equal to their limits for Guaranteed, and the "
            "container to be pinned must request an integer "
            "number of CPUs. Checkout meets none of that: its "
            "main container requests 1500m CPU with a 3000m "
            "limit and 1Gi memory with a 2Gi limit, and its "
            "logging sidecar requests 200m with a 500m limit, "
            "so the pod is Burstable and fractional, and it "
            "stays in the shared CPU pool exactly as before - "
            "enabling the policy pins nothing the team cares "
            "about. What it does pin is the batch fleet: "
            "recommendation and image-resize pods happen to set "
            "CPU request and limit both to 4 and memory request "
            "equal to limit, so they are Guaranteed with integer "
            "requests and each claims four exclusive CPUs. "
            "Exclusive CPUs are removed from the shared pool, so "
            "with two CPUs reserved and two batch pods on a node "
            "the shared pool checkout and every other Burstable "
            "and BestEffort pod must run in shrinks from fourteen "
            "CPUs to six, while the scheduler's accounting is "
            "unchanged - requests and allocatable look the same, "
            "so checkout replicas and batch pods keep scheduling "
            "onto nodes whose usable shared pool has quietly "
            "halved. Checkout threads now queue and migrate "
            "inside six CPUs shared with every sidecar and "
            "daemonset on the node, p99 latency jitters and "
            "checkouts time out, yet average CPU per pod is "
            "unchanged, CFS throttling is flat because no quota "
            "is the binding constraint, nothing is OOMKilled, "
            "preempted or Pending, and every replica stays Ready "
            "- only the cpuset in /proc/self/status or "
            "cpuset.cpus, the kubelet cpu_manager_state "
            "checkpoint, and each pod's QoS class show that "
            "checkout was never pinned and the pool it shares "
            "shrank. Shopper retries and the HPA then add "
            "replicas onto the same nodes, since the scheduler "
            "still sees request capacity, and the extra Burstable "
            "pods contend for the same six shared CPUs. This is "
            "not kubernetes-cpu-throttling-cfs-quota, where a "
            "limit's quota freezes every thread for part of each "
            "period - here no quota binds and the runnable "
            "threads simply have too few CPUs they are allowed "
            "to run on; it is not "
            "kubernetes-priority-preemption, where pending pods "
            "evict running ones - here nothing is evicted or "
            "Pending and every pod runs, just on a smaller pool "
            "than anyone modelled; and it is not "
            "kubernetes-topology-spread-skew, where replacements "
            "cannot schedule - here scheduling succeeds and that "
            "is part of the problem. The team must not just "
            "round checkout's request up to 2000m while leaving "
            "request below limit or the sidecar unequal, which "
            "keeps the pod Burstable and still unpinned, nor "
            "raise limits or add replicas into the shrunken "
            "pool, nor edit the kubelet flags in place and "
            "restart pods expecting assignments to change - "
            "changing CPU Manager policy or reserved CPUs means "
            "draining the node, removing the cpu_manager_state "
            "checkpoint and restarting the kubelet, rolled node "
            "by node. Instead decide which workloads actually "
            "need pinning, keep static policy only on a tainted "
            "node pool for them, make checkout genuinely "
            "eligible there (main container CPU request and "
            "limit both 2 and memory request equal to limit, "
            "sidecar requests equal to limits so the pod is "
            "Guaranteed), keep batch on the general pool, cap "
            "how much of a node exclusive assignments may claim, "
            "and alert on shared-pool size, exclusive CPUs "
            "assigned per node and eligible pods that received "
            "no assignment. The primary acks in 4m, on time "
            "against the standard policy's 5m window, then "
            "moves batch off the static pool and rolls checkout "
            "onto it in eligible form while the impact grows "
            "from a policy that pins nothing it was meant to, to "
            "Guaranteed batch pods shrinking the shared pool, to "
            "retries and extra replicas contending for the CPUs "
            "that remain. The fix is only real once a probe in "
            "every region proves both halves - checkout's main "
            "container runs only on its assigned exclusive CPUs, "
            "cpuset matching cpu_manager_state, at normal p99 "
            "under batch load, while a Burstable test pod stays "
            "confined to the shared pool and cannot run on "
            "exclusive or reserved CPUs, so the isolation the "
            "policy exists for still holds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=27,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout's main
        # container confined to its assigned exclusive CPUs at
        # normal p99 under batch load, and a Burstable test pod
        # confined to the shared pool, off exclusive and
        # reserved CPUs - 5m in us-east, 9m in us-west and
        # 13m in eu-west, where the static pool is largest and
        # the most nodes must be checked for stale
        # cpu_manager_state assignments.
        # The total is 27m, 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "If p99 jitters after a CPU Manager rollout while "
            "average CPU, throttling and replica health stay "
            "green, check eligibility and cpusets, not usage: "
            "static policy pins only Guaranteed pods with "
            "integer CPU requests, so read each pod's QoS class, "
            "cpuset.cpus and the kubelet cpu_manager_state.",
            "Do not just round the request up or add replicas; "
            "make every container's requests equal its limits "
            "with an integer CPU request for the pinned "
            "container, keep static policy on a tainted pool, "
            "and remember policy changes need a drain, a "
            "removed cpu_manager_state checkpoint and a kubelet "
            "restart.",
            "Prove both halves per region - checkout confined "
            "to its assigned exclusive CPUs at normal p99 under "
            "batch load, while a Burstable test pod stays in "
            "the shared pool off exclusive and reserved CPUs; "
            "eu-west is slowest.",
        ),
        impact_stages=(
            "The kubelet CPU Manager static policy is enabled "
            "to pin checkout, but checkout is Burstable with a "
            "1500m request under a 3000m limit, so it stays in "
            "the shared CPU pool unpinned",
            "Guaranteed batch pods with integer 4-CPU requests "
            "claim exclusive CPUs that leave the shared pool, "
            "shrinking it from fourteen CPUs to six on a "
            "16-vCPU node while scheduler accounting is "
            "unchanged",
            "Checkout threads queue inside the shrunken shared "
            "pool, shoppers retry, and the HPA adds replicas "
            "onto the same nodes to contend for the same six "
            "CPUs while every dashboard but cpuset stays green",
        ),
    ),
    "http3-datagram-mtu-blackhole": Scenario(
        name="http3-datagram-mtu-blackhole",
        service="checkout-edge",
        title=(
            "An HTTP/3 rollout packs checkout updates into "
            "near-1500-byte datagrams and skips path-MTU probing, so "
            "shoppers behind tunnels with a smaller MTU and filtered "
            "ICMP lose every large datagram silently while handshakes "
            "and small streams stay green"
        ),
        severity="critical",
        description=(
            "Checkout's edge sends latency-sensitive order-state "
            "updates - inventory-hold countdowns, fraud-check progress "
            "and the final bank-challenge state - as HTTP Datagrams "
            "(RFC 9297) over QUIC DATAGRAM frames (RFC 9221), because "
            "each update supersedes the last and a lost one should not "
            "head-of-line block the next. A rollout batches several "
            "updates plus a signed context blob into one roughly "
            "1,380-byte datagram payload, making a QUIC packet of about "
            "1,452 bytes, pins the maximum UDP payload from the edge "
            "hosts' 1,500-byte Ethernet MTU, and leaves "
            "packetization-layer path-MTU discovery (DPLPMTUD, RFC "
            "8899) off, reasoning that ICMP Packet Too Big will report "
            "any smaller path. That reasoning fails for a large slice "
            "of shoppers: corporate VPNs, carrier tunnels, PPPoE and "
            "IPv6 transition paths commonly carry an MTU of 1,280 to "
            "1,400 bytes, and their firewalls filter the ICMP Packet "
            "Too Big / Fragmentation Needed messages that would name "
            "it. A router on such a path silently drops every oversized "
            "packet - the classic PMTU blackhole - and nothing tells "
            "the edge. QUIC does not IP-fragment its way out, and "
            "DATAGRAM frames are unreliable by design: the frame is "
            "never retransmitted, no stream errors, and the connection "
            "itself stays healthy because ACKs, PINGs and small stream "
            "packets all fit. The handshake even succeeds, since "
            "Initial packets are padded to 1,200 bytes, under the "
            "1,280-byte IPv6 minimum MTU, and small checkout POSTs on "
            "streams go through, so the order is placed but its "
            "confirmation updates never arrive: the page spins on a "
            "stale hold countdown until the fallback poll fires half a "
            "minute later, by which time holds have expired and "
            "shoppers retry - with retries batched to the same 1,452 "
            "bytes and dropped the same way. Synthetics run from "
            "datacenters on 1,500- or 9,000-byte paths and stay green, "
            "aggregate loss looks unremarkable, and only loss bucketed "
            "by packet size tells the story: packets up to about 1,200 "
            "bytes are acknowledged, packets over the path MTU are lost "
            "one hundred percent of the time, and the affected shoppers "
            "cluster on VPN and carrier networks rather than on any "
            "edge node. This is not "
            "http3-quic-connection-migration-failure, where a client's "
            "address changes mid-connection and packets land on a node "
            "without its state - here the address never changes and "
            "small packets on the same connection flow fine; it is not "
            "http3-qpack-blocked-streams, where header blocks arrive "
            "but cannot be decoded until encoder inserts land - here "
            "the bytes never arrive at all; and it is not "
            "http2-flow-control-window-stall, where a sender waits for "
            "DATA credit - here the sender has credit and congestion "
            "window to spare and the path discards what it sends. The "
            "team must not raise socket buffers or the congestion "
            "window, which only sends more oversized packets into the "
            "blackhole, nor disable HTTP/3 or datagrams for everyone, "
            "nor tell shoppers to drop their VPN, nor shrink the batch "
            "to 1,400 bytes and call it safe when 1,280-byte paths "
            "still blackhole it, nor rely on ICMP alone; instead cap "
            "the whole UDP packet at 1,200 bytes - splitting the batch "
            "across datagrams - until DPLPMTUD probes prove the path "
            "carries more, treat the peer's max_datagram_frame_size as "
            "a receiver limit rather than a path guarantee, put the "
            "must-deliver final state on a reliable stream or keep the "
            "poll fallback fast, and alert on acknowledged-versus-lost "
            "packets bucketed by size and on datagram delivery ratio by "
            "network type. The primary acks in 3m, on time against the "
            "standard policy's 5m window, then caps packet size and "
            "enables DPLPMTUD while the impact grows from a rollout "
            "assuming a 1,500-byte path, to large datagrams blackholed "
            "on tunnel paths, to retries and expired holds piling up "
            "behind a healthy-looking connection. The fix is only real "
            "once a probe in every region proves both halves - through "
            "a 1,280-byte-MTU tunnel with ICMP Packet Too Big blocked, "
            "checkout updates arrive and the order confirms without the "
            "fallback poll, while on a clean 1,500-byte path DPLPMTUD "
            "still proves the larger size and full-size datagrams flow, "
            "so the efficiency the batching exists for still holds and "
            "an oversized synthetic datagram is split rather than "
            "silently sent into a blackhole."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout updates
        # arriving through a 1,280-byte-MTU tunnel with ICMP
        # Packet Too Big blocked, and a clean 1,500-byte path
        # still earning full-size datagrams through DPLPMTUD -
        # 4m in us-east, 8m in us-west and 13m in eu-west,
        # where the most carrier and VPN tunnel profiles have
        # to be reproduced.
        # The total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If HTTP/3 connections and small requests are healthy but "
            "large datagram updates vanish for VPN and carrier "
            "shoppers, bucket packet loss by size: loss that is zero "
            "near 1,200 bytes and total above the path MTU, with ICMP "
            "Packet Too Big filtered, is a PMTU blackhole, not "
            "congestion.",
            "Do not raise buffers or the congestion window, and do not "
            "shrink only to 1,400 bytes; cap the whole UDP packet at "
            "1,200 bytes, split the batch, and let DPLPMTUD probes "
            "prove a larger path MTU before sending full-size datagrams "
            "again.",
            "Prove both halves per region - updates arrive and checkout "
            "confirms through a 1,280-byte tunnel with ICMP blocked, "
            "while a clean 1,500-byte path still earns full-size "
            "datagrams through DPLPMTUD; eu-west is slowest.",
        ),
        impact_stages=(
            "An HTTP/3 rollout batches checkout updates into roughly "
            "1,452-byte QUIC packets from the edge's 1,500-byte "
            "Ethernet MTU and leaves DPLPMTUD off, trusting ICMP Packet "
            "Too Big to report smaller paths",
            "Shoppers behind VPN, carrier and PPPoE paths with a "
            "1,280-to-1,400-byte MTU and filtered ICMP lose every large "
            "datagram silently, while 1,200-byte handshakes, ACKs and "
            "small stream POSTs keep the connection looking healthy",
            "Confirmation updates never arrive, inventory holds expire "
            "behind the fallback poll, and retries batched to the same "
            "size are blackholed the same way while datacenter "
            "synthetics on large-MTU paths stay green",
        ),
    ),
    "kubernetes-topology-manager-numa-alignment": Scenario(
        name="kubernetes-topology-manager-numa-alignment",
        service="checkout-platform",
        title=(
            "Best-effort Topology Manager admits checkout with "
            "exclusive CPUs on one NUMA node and its SR-IOV "
            "device on the other, so packet DMA crosses the "
            "interconnect and p99 doubles while the pod runs "
            "Ready and every resource dashboard stays green"
        ),
        severity="critical",
        description=(
            "Checkout runs twelve Guaranteed replicas on "
            "dual-socket nodes, sixteen vCPUs on each of two "
            "NUMA nodes, with the main container requesting "
            "and limited to exactly 4 CPUs and 8Gi and an "
            "SR-IOV virtual function from the device plugin "
            "for its payment-network traffic, so the kubelet "
            "CPU Manager static policy grants it exclusive "
            "CPUs. To stop those CPUs, the device and memory "
            "landing on different NUMA nodes, the platform "
            "team enables the kubelet Topology Manager with "
            "--topology-manager-policy=best-effort, reasoning "
            "that alignment will now be handled. Best-effort "
            "only tries: it merges the CPU Manager's and "
            "Device Manager's topology hints and admits the "
            "pod even when no single NUMA node can satisfy "
            "them all. On busy nodes that is exactly what "
            "happens - the exclusive CPUs still free are on "
            "NUMA node 0 because earlier pods claimed node "
            "1's, while the only free SR-IOV virtual "
            "functions sit on a physical function attached "
            "to NUMA node 1, so checkout is admitted with "
            "CPUs on node 0 and its network device on node "
            "1, and with no Memory Manager static policy "
            "and no per-NUMA reserved memory nothing "
            "guarantees its pages are local either. Every "
            "packet the device DMAs into checkout's buffers "
            "now crosses the socket interconnect, interrupt "
            "and softirq work lands away from the threads "
            "that consume it, and remote NUMA accesses "
            "climb: p99 checkout latency roughly doubles on "
            "the misaligned replicas while average CPU, CFS "
            "throttling, restarts, readiness and node "
            "utilisation all stay green, because nothing is "
            "short of resources - the resources are simply "
            "in the wrong place relative to each other. "
            "Replicas that happened to land aligned on the "
            "same node type run at normal p99, so the "
            "latency follows placement, not traffic, and "
            "only comparing cpuset.cpus and cpuset.mems "
            "against the virtual function's PCI numa_node, "
            "with numastat remote-access counters, names "
            "it. Adding replicas makes it worse, since each "
            "new pod fragments the remaining exclusive CPUs "
            "and virtual functions further and more of them "
            "are admitted misaligned. This is not "
            "kubernetes-cpu-manager-static-policy, where "
            "checkout was never pinned at all and shared a "
            "shrunken pool - here it is pinned to exclusive "
            "CPUs, just on the opposite NUMA node from its "
            "device; it is not kubernetes-topology-spread-"
            "skew, where zone-level spread constraints leave "
            "replacements Pending - here the scheduler and "
            "kubelet both admit the pod and it runs Ready; "
            "and it is not kubernetes-cpu-throttling-cfs-"
            "quota, where a quota freezes runnable threads - "
            "here no quota binds and throttled periods stay "
            "near zero. The team must not switch the whole "
            "cluster to single-numa-node overnight, which "
            "would turn fragmentation into admission "
            "failures for ordinary device and Guaranteed "
            "pods the scheduler placed without NUMA "
            "knowledge, nor just set "
            "--topology-manager-scope=pod while best-effort "
            "still admits a misaligned pod, nor add "
            "replicas or raise limits into the fragmentation, "
            "nor hand-tune IRQ affinity pod by pod; instead "
            "keep alignment on a tainted dual-socket pool "
            "for workloads that need it, run that pool with "
            "--topology-manager-policy=single-numa-node and "
            "scope pod so main container, sidecar and "
            "device share one NUMA node or the pod is "
            "refused admission and rescheduled, pair it "
            "with CPU Manager static and Memory Manager "
            "static plus per-NUMA reserved memory, cap how "
            "many aligned pods each NUMA node carries so "
            "fragmentation cannot strand a replica, drain "
            "nodes and clear the cpu_manager_state and "
            "memory_manager_state checkpoints before "
            "restarting kubelets with the new policies, and "
            "alert on TopologyAffinityError admissions, "
            "cpuset-versus-device NUMA mismatches and "
            "remote NUMA access ratio. The primary acks in "
            "4m, on time against the standard policy's 5m "
            "window, then drains the misaligned replicas "
            "onto the aligned pool while the impact grows "
            "from best-effort admission on fragmented nodes, "
            "to cross-NUMA DMA doubling p99 on the "
            "misaligned replicas, to extra replicas "
            "fragmenting the pool further behind green "
            "dashboards. The fix is only real once a probe "
            "in every region proves both halves - checkout's "
            "cpuset.cpus, cpuset.mems and its virtual "
            "function's PCI numa_node all name the same "
            "NUMA node and p99 is normal under load, while "
            "a synthetic pod that could only get CPUs on "
            "one node and a virtual function on the other "
            "is refused admission with TopologyAffinityError "
            "instead of running misaligned, and an ordinary "
            "Burstable pod still runs on the general pool."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=26,
        resolve_delay_min=13,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout's CPUs,
        # memory and SR-IOV virtual function on one NUMA
        # node at normal p99, and a pod that cannot align
        # refused admission instead of running misaligned -
        # 5m in us-east, 8m in us-west and 14m in eu-west,
        # where the dual-socket pool is largest and the most
        # virtual-function profiles have to be checked.
        # The total is 27m, 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 14,
        },
        hints=(
            "If exclusive-CPU replicas split into fast and "
            "slow halves by placement with throttling near "
            "zero, compare cpuset.cpus and cpuset.mems "
            "against the SR-IOV virtual function's PCI "
            "numa_node: CPUs and device on opposite NUMA "
            "nodes under a best-effort Topology Manager is "
            "silent misalignment, not a capacity problem.",
            "Do not flip the whole cluster to "
            "single-numa-node or add replicas into the "
            "fragmentation; use a tainted aligned pool with "
            "single-numa-node and scope pod, CPU and Memory "
            "Manager static, per-NUMA reserved memory and a "
            "cap on aligned pods per NUMA node.",
            "Prove both halves per region - checkout's CPUs, "
            "memory and virtual function share one NUMA node "
            "at normal p99, while a pod that cannot align is "
            "refused with TopologyAffinityError and a "
            "Burstable pod still runs; eu-west is slowest.",
        ),
        impact_stages=(
            "Best-effort Topology Manager is enabled to align "
            "checkout's exclusive CPUs, SR-IOV device and "
            "memory, but it admits the pod even when no single "
            "NUMA node can satisfy every hint",
            "On fragmented nodes checkout runs with exclusive "
            "CPUs on NUMA node 0 and its virtual function on "
            "node 1, so packet DMA crosses the interconnect "
            "and p99 roughly doubles while readiness, average "
            "CPU and throttling stay green",
            "Extra replicas fragment the remaining exclusive "
            "CPUs and virtual functions further, more pods are "
            "admitted misaligned, and latency follows "
            "placement rather than traffic",
        ),
    ),
    "quic-version-negotiation-grease": Scenario(
        name="quic-version-negotiation-grease",
        service="checkout-edge",
        title=(
            "A mobile checkout SDK treats the reserved QUIC "
            "grease version in a Version Negotiation packet as "
            "the newest real version and retries it forever, so "
            "shoppers sent to v1-only edge nodes never finish "
            "the handshake while browsers downgrade to v1 and "
            "stay green"
        ),
        severity="critical",
        description=(
            "Checkout's edge is partway through a QUIC v2 "
            "rollout: some nodes speak QUIC v2 (version "
            "0x6b3343cf, RFC 9369) as well as v1 (0x00000001), "
            "the rest still speak v1 only, but the fleet-wide "
            "Alt-Svc and DNS HTTPS records already advertise "
            "HTTP/3 everywhere and a new mobile checkout SDK "
            "tries v2 first. That is supposed to be safe. When "
            "a v2 Initial reaches a v1-only node, the node "
            "answers with a Version Negotiation packet - long "
            "header, version field zero - listing the versions "
            "it does support, and, deliberately, a reserved "
            "grease version such as 0xfafafafa from the "
            "0x?a?a?a?a pattern RFC 9000 reserves so version "
            "negotiation is exercised in the wild and never "
            "ossifies. A reserved version is not a real "
            "version and will never be assigned; a client is "
            "meant to ignore it, intersect the list with the "
            "versions it actually speaks, and restart once "
            "with v1. The new SDK instead sorts the advertised "
            "list numerically, treats the largest value as the "
            "newest version, and picks 0xfafafafa over "
            "0x00000001. It sends a fresh Initial carrying the "
            "reserved version, the node quite correctly answers "
            "Version Negotiation again with the same list, the "
            "SDK picks the grease again, and the two loop. "
            "Every Version Negotiation packet counts as "
            "progress in the SDK, so its connection timer and "
            "its fallback to TCP and HTTP/2 keep resetting: "
            "checkout spins, no TLS handshake completes, no "
            "HTTP request is ever sent, and the edge sees no "
            "5xx to alert on - only a rising rate of Initial "
            "and Version Negotiation packets from the same "
            "clients, alternating v2 and reserved version "
            "fields in the long header, with no Handshake or "
            "1-RTT packets behind them. The blast radius "
            "follows the rollout, not the traffic: shoppers "
            "whose connections land on upgraded nodes negotiate "
            "v2 and check out, browsers and the old SDK "
            "intersect the list properly, ignore the grease "
            "and downgrade to v1, and synthetics pinned to v1 "
            "or running a browser stay green, so the failure "
            "looks like an app-version complaint from some "
            "regions rather than an edge outage, and shopper "
            "retries multiply the packet loop. This is not "
            "http3-quic-connection-migration-failure, where an "
            "established connection breaks when the client's "
            "address changes - here no connection is ever "
            "established and the address never changes; it is "
            "not http3-datagram-mtu-blackhole, where large "
            "packets vanish on a healthy connection - here "
            "every packet arrives and is answered, the answer "
            "is just misread; and it is not "
            "tls-alpn-negotiation-mismatch, where the TLS "
            "handshake runs and disagrees on the application "
            "protocol - here negotiation fails one layer "
            "below, at the QUIC version, before TLS starts. "
            "The team must not strip the reserved version from "
            "Version Negotiation packets, which defeats the "
            "anti-ossification grease and hides exactly this "
            "client bug until a real future version trips it, "
            "nor disable HTTP/3 or v2 for everyone, nor pin "
            "the SDK to v1 forever, nor block reserved-version "
            "Initials at the edge as a scan, nor raise "
            "timeouts and retries into the loop; instead fix "
            "the SDK to intersect the advertised list with the "
            "versions it speaks in its own preference order - "
            "v2, then v1 - explicitly ignoring the reserved "
            "0x?a?a?a?a pattern and any other unknown version, "
            "validate that a Version Negotiation packet "
            "answers its own Initial (the destination "
            "connection ID echoes the source connection ID it "
            "sent) before acting on it, allow at most one "
            "version-negotiation restart per connection "
            "attempt, stop resetting the fallback timer on "
            "Version Negotiation so a list with no mutual "
            "version fails QUIC fast and falls back to TCP "
            "and HTTP/2, advertise v2 only where the fleet "
            "behind the record speaks it until the rollout "
            "finishes, and alert on Version Negotiation "
            "packets per connection attempt and on Initials "
            "carrying reserved versions. The primary acks in "
            "3m, on time against the standard policy's 5m "
            "window, then ships the corrected version picker "
            "while the impact grows from a fleet-wide v2 "
            "advertisement ahead of the nodes, to the SDK "
            "looping on the grease version against v1-only "
            "nodes, to retries multiplying the loop behind "
            "green synthetics and no HTTP errors. The fix is "
            "only real once a probe in every region proves "
            "both halves - against a v1-only endpoint whose "
            "Version Negotiation lists v1 and a reserved "
            "version, the SDK restarts exactly once with v1 "
            "and checkout completes, while a v2 endpoint still "
            "negotiates v2, an endpoint offering only reserved "
            "or unknown versions makes the SDK abandon QUIC "
            "promptly and check out over HTTP/2 instead of "
            "looping, and a spoofed Version Negotiation "
            "packet with the wrong connection ID is ignored."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=22,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - one restart to
        # v1 past the grease version against a v1-only
        # endpoint, and v2 still negotiated where offered,
        # with a grease-only list falling back to HTTP/2 -
        # 4m in us-east, 7m in us-west and 12m in eu-west,
        # where the most edge nodes are still v1-only and
        # the most SDK builds have to be checked.
        # The total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If one app version hangs before any HTTP request "
            "while browsers check out, look at the QUIC long "
            "header: alternating v2 and reserved 0x?a?a?a?a "
            "Initials answered by Version Negotiation, with no "
            "Handshake packets, is a client picking the grease "
            "version, not an edge outage.",
            "Do not strip the grease or disable HTTP/3; fix "
            "the client to intersect the advertised versions "
            "with the ones it speaks, ignore reserved and "
            "unknown versions, allow one negotiation restart, "
            "and fall back to HTTP/2 when nothing mutual is "
            "offered.",
            "Prove both halves per region - a v1-only "
            "endpoint listing v1 plus grease gets exactly one "
            "v1 restart and checkout completes, while v2 is "
            "still negotiated where offered and a grease-only "
            "list falls back to HTTP/2; eu-west is slowest.",
        ),
        impact_stages=(
            "HTTP/3 is advertised fleet-wide and the new "
            "mobile SDK tries QUIC v2 first, while part of "
            "the edge fleet still speaks v1 only and answers "
            "v2 Initials with Version Negotiation listing v1 "
            "plus a reserved grease version",
            "The SDK sorts the advertised versions "
            "numerically, picks the reserved 0xfafafafa as "
            "the newest, retries it, and loops on Version "
            "Negotiation with its fallback timer resetting, "
            "so checkout spins with no handshake and no HTTP "
            "request",
            "Shopper retries multiply the Initial and "
            "Version Negotiation loop against v1-only nodes "
            "while upgraded nodes, browsers and v1-pinned "
            "synthetics stay green and the edge records no "
            "HTTP errors",
        ),
    ),
    "kubernetes-pod-security-standards-restricted": Scenario(
        name="kubernetes-pod-security-standards-restricted",
        service="checkout-platform",
        title=(
            "Enforcing the restricted Pod Security Standard on the "
            "checkout namespace rejects every replacement pod for "
            "missing securityContext fields, so a routine rollout "
            "drains capacity that admission will not let back while "
            "the already-running replicas keep serving and look "
            "healthy"
        ),
        severity="critical",
        description=(
            "The platform team finishes a Pod Security Admission "
            "rollout by relabelling the checkout namespace from "
            "pod-security.kubernetes.io/warn=restricted and "
            "audit=restricted to "
            "pod-security.kubernetes.io/enforce=restricted, with "
            "enforce-version=latest, ahead of the workload actually "
            "complying. Nothing happens at first, which is the trap: "
            "Pod Security Admission evaluates pods when they are "
            "created or updated, it does not evict or re-check pods "
            "that are already running, so the twelve existing "
            "checkout replicas keep serving and every dashboard stays "
            "green. The bill arrives with the next routine change - a "
            "rolling deploy, an HPA scale-out for a sale, or a node "
            "drain. The Deployment object itself is admitted, because "
            "admission is checking pods, not the Deployment, so "
            "kubectl apply reports success; then the ReplicaSet tries "
            "to create each replacement pod and the API server "
            "forbids it, naming the restricted violations the warn "
            "and audit labels had been reporting unheeded for weeks: "
            "containers with no securityContext at all, so "
            "runAsNonRoot is unset rather than true, "
            "allowPrivilegeEscalation is unset and therefore defaults "
            "to true, no seccompProfile of type RuntimeDefault or "
            "Localhost is set, and capabilities are not dropped to "
            "ALL - and the same checks apply to the init container "
            "and the logging sidecar, not just the main container, so "
            "fixing one container still leaves the pod rejected. "
            "There is no Pending pod to describe, because the pod was "
            "never created; the only evidence is FailedCreate events "
            "on the ReplicaSet and a desired-versus-available replica "
            "gap that widens as old pods terminate on schedule and no "
            "replacements are admitted, until checkout is running on "
            "a fraction of its capacity, queues, and times out - "
            "while the image is fine, the nodes have room, RBAC "
            "allows the deploy, and namespaces still on warn or "
            "baseline deploy normally, so the failure follows the "
            "namespace label, not the release. This is not "
            "kubernetes-admission-webhook-timeout, where a validating "
            "webhook is unreachable and failurePolicy Fail rejects "
            "writes indiscriminately - here the built-in admission "
            "controller is healthy and is rejecting exactly the pods "
            "the policy says to reject; it is not "
            "kubernetes-network-policy-deny-all, where pods run Ready "
            "and their traffic is dropped - here no new pod exists to "
            "send traffic; and it is not "
            "kubernetes-topology-spread-skew or "
            "kubernetes-priority-preemption, where pods are created "
            "and sit Pending unscheduled beside spare capacity - here "
            "creation itself is forbidden, so there is nothing for "
            "the scheduler to place. The team must not relabel the "
            "namespace enforce=privileged or exempt checkout and "
            "leave it there, which restores capacity by abandoning "
            "the standard the rollout was for, nor delete the labels, "
            "nor run the pods in a different, unlabelled namespace, "
            "nor set runAsNonRoot=true alone on an image whose USER "
            "is root, which merely trades an admission rejection for "
            "a kubelet CreateContainerConfigError; instead make every "
            "container in the pod spec - main, init and sidecar - "
            "actually restricted-compliant: runAsNonRoot=true with a "
            "non-zero runAsUser and an image that can run as that "
            "user, allowPrivilegeEscalation=false, seccompProfile "
            "type RuntimeDefault, and capabilities drop ALL, adding "
            "back only NET_BIND_SERVICE if the process truly must "
            "bind a low port rather than moving it to an unprivileged "
            "port, then roll the namespace back through warn and "
            "audit with the violations treated as release-blocking, "
            "pin enforce-version to the version the manifests were "
            "tested against instead of latest drifting under them, "
            "gate manifests in CI with a server-side dry-run against "
            "a restricted namespace so a non-compliant pod spec fails "
            "the pipeline instead of the rollout, and alert on "
            "ReplicaSet FailedCreate events and "
            "desired-versus-available replica gaps, not just on pod "
            "health. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then ships the compliant "
            "pod spec while the impact grows from the enforce label "
            "landing silently on running pods, to replacement pods "
            "forbidden at creation during the rollout, to capacity "
            "draining away behind a successful kubectl apply. The fix "
            "is only real once a probe in every region proves both "
            "halves - a fresh checkout rollout and scale-out under "
            "enforce=restricted create pods that go Ready and "
            "complete checkout, while a synthetic non-compliant pod "
            "in the same namespace, privileged or missing the "
            "restricted fields, is still forbidden at creation and a "
            "compliant synthetic pod is admitted."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a fresh rollout
        # and scale-out admitted Ready under
        # enforce=restricted, and a synthetic non-compliant
        # pod in the same namespace still forbidden - 5m in
        # us-east, 8m in us-west and 13m in eu-west, where
        # the most namespaces and sidecar variants have to
        # be checked. The total is 26m, 17m more than the
        # 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            "If kubectl apply succeeds but no replacement pods "
            "appear, read the ReplicaSet's FailedCreate events before "
            "the scheduler: a forbidden pod creation naming "
            "restricted violations is Pod Security Admission "
            "enforcing on the namespace, and already-running pods are "
            "never re-checked, so the gap only opens when something "
            "replaces them.",
            "Do not relabel the namespace privileged or exempt "
            "checkout to get capacity back; make every container - "
            "main, init and sidecar - restricted-compliant: "
            "runAsNonRoot with a non-zero user the image can run as, "
            "allowPrivilegeEscalation=false, seccompProfile "
            "RuntimeDefault, capabilities drop ALL.",
            "Prove both halves per region - a fresh rollout and "
            "scale-out under enforce=restricted go Ready and complete "
            "checkout, while a synthetic non-compliant pod in the "
            "same namespace is still forbidden and a compliant one is "
            "admitted; eu-west is slowest.",
        ),
        impact_stages=(
            "The checkout namespace is relabelled enforce=restricted "
            "with enforce-version=latest before the workload "
            "complies, but Pod Security Admission only checks pods at "
            "creation, so the running replicas keep serving and "
            "nothing looks wrong",
            "A routine rollout, scale-out or node drain asks the "
            "ReplicaSet for replacement pods and the API server "
            "forbids each creation for missing runAsNonRoot, "
            "allowPrivilegeEscalation, seccompProfile and "
            "capabilities drop ALL, across main, init and sidecar "
            "containers",
            "Old pods terminate on schedule with no replacements "
            "admitted, desired-versus-available replicas diverge, and "
            "checkout queues and times out on a fraction of its "
            "capacity behind a successful kubectl apply",
        ),
    ),
    "quic-retry-token-validation-failure": Scenario(
        name="quic-retry-token-validation-failure",
        service="checkout-edge",
        title=(
            "A QUIC Retry token validator compares the token's "
            "original destination connection ID with the retry "
            "Initial's destination connection ID, which must "
            "differ, so every address-validation token the edge "
            "issues is rejected as invalid and new HTTP/3 "
            "checkouts loop before TLS while established "
            "connections stay healthy"
        ),
        severity="critical",
        description=(
            "During a spoofed-source UDP flood the checkout edge "
            "turns on QUIC Retry for clients whose address has "
            "not yet been validated, exactly what Retry is for: "
            "instead of committing handshake state to a possibly "
            "spoofed source, the server answers the first Initial "
            "with a Retry packet carrying an opaque, "
            "integrity-protected token and a fresh source "
            "connection ID, and the client proves it can receive "
            "at its address by sending a new Initial that echoes "
            "the token and uses that Retry source connection ID "
            "as its destination connection ID. The token itself "
            "is sound - sealed with the fleet key, unexpired, "
            "bound to the client address, the original "
            "destination connection ID from the first Initial "
            "and the Retry source connection ID - but a "
            "validator refactor reuses a generic connection-ID "
            "check and compares the original destination "
            "connection ID recovered from the token against the "
            "destination connection ID in the second Initial's "
            "header. Those two values must differ: the first is "
            "the client-chosen ID from before the Retry, the "
            "second is the server-chosen Retry source connection "
            "ID the client was told to switch to, so the check "
            "fails for every correctly behaving client and the "
            "edge closes each retried Initial with "
            "INVALID_TOKEN. The client, having no token the "
            "server will accept, starts again from an "
            "unvalidated address, is sent another Retry, echoes "
            "that token correctly and is rejected again, so new "
            "HTTP/3 checkouts spin through Initial, Retry, "
            "Initial, INVALID_TOKEN without ever reaching TLS, "
            "an HTTP request or a 5xx, and the HTTP/2 fallback "
            "is delayed because each attempt looks like "
            "progress. Established connections never see it, "
            "clients presenting a valid NEW_TOKEN from an "
            "earlier connection skip Retry and connect, and the "
            "synthetic checks reuse a validated address, so "
            "dashboards built on live connections and TCP stay "
            "green while first-time and returning-after-expiry "
            "shoppers cannot check out - and the unit tests "
            "missed it because their fixture used the same "
            "connection ID for the original destination and the "
            "Retry source, the one case where the wrong "
            "comparison passes. This is not "
            "quic-version-negotiation-grease, where the client "
            "misreads the version list before any Retry; it is "
            "not http3-quic-connection-migration-failure, where "
            "an established connection changes source address "
            "and lands on a node without its state - here no "
            "connection is ever established and the token is "
            "stateless by design; and it is not "
            "tls-hello-retry-request-cookie-failure, the "
            "analogous TLS cookie sealed with per-node keys - "
            "here the fleet key opens the token fine and the "
            "failure is the connection-ID comparison after it "
            "opens. The team must not turn Retry off under a "
            "spoofed-source flood, which commits state to "
            "unvalidated addresses and gives up the "
            "anti-amplification protection that limits the "
            "server to three times the bytes received before "
            "validation, nor accept any token that merely "
            "decrypts, nor pin clients to the issuing node to "
            "make stateful tokens work; instead fix the "
            "validator to check what the token actually binds - "
            "its integrity and expiry, the client address it "
            "was issued to, and that the second Initial's "
            "destination connection ID equals the Retry source "
            "connection ID sealed in the token - and recover "
            "the original destination connection ID from the "
            "token for the transport parameters rather than "
            "expecting it in the header, add an interop test "
            "whose original and Retry connection IDs differ as "
            "they do on the wire, and alert on INVALID_TOKEN "
            "closes and on the Retry-to-accepted-Initial "
            "conversion rate, not just on handshake completions. "
            "The primary acks in 3m, on time against the "
            "standard policy's 5m window, then ships the "
            "corrected validator while the impact grows from "
            "Retry being enabled for unvalidated addresses, to "
            "every correctly echoed token rejected as invalid, "
            "to new checkouts looping through Retry and "
            "INVALID_TOKEN with no TLS handshake. The fix is "
            "only real once a probe in every region proves both "
            "halves - a client from an unvalidated address "
            "echoes its Retry token with the Retry source "
            "connection ID as destination and completes "
            "checkout, while a tampered, expired or "
            "wrong-address token is still rejected with "
            "INVALID_TOKEN, creates no handshake state and "
            "draws no response larger than the "
            "anti-amplification limit allows."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=23,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a correctly
        # echoed Retry token accepted through to checkout,
        # and a tampered, expired or wrong-address token
        # still rejected without state or amplification -
        # 4m in us-east, 8m in us-west and 12m in eu-west,
        # where the most anycast nodes must be sampled from
        # unvalidated addresses. The total is 24m, 15m more
        # than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If new HTTP/3 clients loop Initial, Retry, "
            "Initial, INVALID_TOKEN while established "
            "connections stay green, compare the connection "
            "IDs: the token binds the original destination "
            "connection ID, but the retried Initial's "
            "destination must be the Retry source connection "
            "ID, so a validator expecting them to match "
            "rejects every correct client.",
            "Do not turn Retry off under a spoofed-source "
            "flood or accept any token that decrypts; check "
            "integrity, expiry and client address, require "
            "the header destination to equal the Retry source "
            "connection ID sealed in the token, and recover "
            "the original destination ID from the token.",
            "Prove both halves per region - an unvalidated "
            "client echoing its token completes checkout, "
            "while a tampered, expired or wrong-address token "
            "is still INVALID_TOKEN with no state created and "
            "no amplification past three times the bytes "
            "received; eu-west is slowest.",
        ),
        impact_stages=(
            "Retry is enabled for unvalidated client addresses "
            "during a spoofed-source UDP flood, and the edge "
            "issues sound, fleet-sealed tokens bound to the "
            "client address, the original destination "
            "connection ID and the Retry source connection ID",
            "The validator compares the token's original "
            "destination connection ID with the retried "
            "Initial's destination connection ID, which must "
            "be the different, server-chosen Retry source ID, "
            "so every correctly echoed token is closed as "
            "INVALID_TOKEN",
            "New HTTP/3 checkouts loop through Initial, Retry "
            "and INVALID_TOKEN without reaching TLS while "
            "established connections, NEW_TOKEN clients and "
            "validated synthetics stay green, so only "
            "first-time shoppers are locked out",
        ),
    ),
    "kubernetes-image-pull-secret-rotation": Scenario(
        name="kubernetes-image-pull-secret-rotation",
        service="checkout-platform",
        title=(
            "A registry credential rotation revokes the old image-pull "
            "token and writes the new secret into the platform namespace, "
            "but imagePullSecrets are namespace-scoped, so checkout's own "
            "copy still holds the revoked token and replacement pods fail "
            "with ImagePullBackOff while running pods and cached nodes stay "
            "healthy"
        ),
        severity="critical",
        description=(
            "The platform team rotates the robot account token checkout "
            "uses to pull its private image from the container registry, on "
            "schedule and for the right reason: the old token is a year "
            "old. The rotation job creates a fresh token, writes it as a "
            "kubernetes.io/dockerconfigjson Secret named registry-pull, "
            "verifies a pull succeeds, and then revokes the old token at "
            "the registry - but it writes the Secret into the platform "
            "namespace, where the job itself runs, and imagePullSecrets are "
            "namespace-scoped: a Secret only exists in one namespace, and "
            "the kubelet can only use pull secrets from the pod's own "
            "namespace. Checkout runs in the checkout namespace, whose "
            "service account references its own registry-pull Secret - a "
            "separate object with the same name, still holding the revoked "
            "token. Nothing breaks at first, because running pods never "
            "re-pull their image and the secret's contents are only read at "
            "pull time, so the twelve existing replicas keep serving and "
            "the rotation dashboard goes green. The bill arrives with the "
            "next rolling deploy, HPA scale-out or node drain: replacement "
            "pods scheduled onto nodes that already have the image cached "
            "start fine under imagePullPolicy IfNotPresent, which masks the "
            "fault as flaky capacity, while pods landing on fresh or "
            "drained nodes must pull, present the revoked token, get 401 "
            "Unauthorized from a perfectly healthy registry and sit in "
            "ErrImagePull, then ImagePullBackOff with exponentially growing "
            "retry delays, so desired-versus-available replicas diverge and "
            "checkout queues on shrinking capacity. The registry is up, the "
            "image digest exists, DNS and nodes are fine, namespaces the "
            "job did update pull normally, and kubectl describe names the "
            "real cause - failed to pull image, unauthorized - for anyone "
            "who reads the pod events instead of the rotation job's success "
            "log. This is not container-registry-outage, where the registry "
            "itself is down and every namespace fails to pull; it is not "
            "vault-outage, where services cannot fetch secrets at runtime - "
            "here the Secret object is present and readable, it just holds "
            "a dead credential; and it is not "
            "kubernetes-service-account-token-audience-mismatch, where a "
            "projected token is rejected by the payments service - here the "
            "service account is fine and it is the registry rejecting the "
            "pull credential the service account points at. The team must "
            "not make the registry repository public to get pulls working, "
            "nor bake the new token into the image, the manifests or git, "
            "nor un-revoke the old token and leave a year-old credential "
            "alive indefinitely, nor pin pods to nodes with the image "
            "cached and set imagePullPolicy to Never, nor hand-copy the "
            "Secret into checkout once and call the rotation fixed; instead "
            "distribute the pull secret to every namespace and cluster that "
            "runs the image - external-secrets, sealed secrets or GitOps, "
            "not a job writing into its own namespace - rotate with "
            "overlap, creating the new credential, distributing it "
            "everywhere and proving a pull from a node with no cached image "
            "in each namespace before revoking the old one, keep the "
            "reference on the service account's imagePullSecrets so every "
            "pod inherits it, and alert on ErrImagePull and "
            "ImagePullBackOff events and on pull secrets whose age passes "
            "the rotation interval, not just on the rotation job "
            "succeeding. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then ships the corrected "
            "distribution while the impact grows from the rotation landing "
            "silently on running pods, to replacement pods failing to pull "
            "on uncached nodes, to capacity draining behind a green "
            "rotation dashboard. The fix is only real once a probe in every "
            "region proves both halves - a fresh checkout pod on a node "
            "without the image cached pulls with the rotated secret, goes "
            "Ready and completes checkout, while a pod presenting the "
            "revoked token, or in a namespace with no pull secret, is still "
            "refused with 401 and the private image stays private."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=12,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a fresh pod on
        # a node without the image cached pulls with the
        # rotated secret and completes checkout, and the
        # revoked token (or a namespace with no pull
        # secret) is still refused 401 - 5m in us-east, 9m
        # in us-west and 13m in eu-west, where the most
        # namespaces and clusters must be checked. The
        # total is 27m, 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            "If replacement pods sit in ImagePullBackOff with 401 "
            "Unauthorized while running pods serve and the registry is "
            "healthy, check which namespace the rotation job wrote the new "
            "pull secret into: imagePullSecrets are namespace-scoped, so "
            "checkout's own copy can still hold the revoked token.",
            "Do not make the repository public, bake the token into the "
            "image or manifests, or un-revoke the old credential; "
            "distribute the secret to every namespace and cluster that "
            "pulls the image, rotate with overlap, and revoke the old token "
            "only after a pull from an uncached node succeeds everywhere.",
            "Prove both halves per region - a fresh pod on a node without "
            "the image cached pulls with the rotated secret and completes "
            "checkout, while the revoked token and a namespace with no pull "
            "secret are still refused 401; eu-west is slowest.",
        ),
        impact_stages=(
            "The registry robot token is rotated and the old token revoked, "
            "but the new dockerconfigjson Secret lands in the platform "
            "namespace while checkout's namespace-scoped copy still holds "
            "the revoked token, and running pods never re-pull, so nothing "
            "looks wrong",
            "A rollout, scale-out or node drain asks for replacement pods; "
            "those landing on nodes with the image cached start under "
            "IfNotPresent, while those on fresh nodes present the revoked "
            "token, get 401 Unauthorized and sit in ErrImagePull, then "
            "ImagePullBackOff",
            "Old pods terminate on schedule, uncached replacement pods "
            "never become Ready, desired-versus-available replicas diverge, "
            "and checkout queues and times out on shrinking capacity behind "
            "a green rotation dashboard",
        ),
    ),
    "http3-extended-connect-websocket-failure": Scenario(
        name="http3-extended-connect-websocket-failure",
        service="checkout-edge",
        title=(
            "The edge advertises HTTP/3 Extended CONNECT for WebSockets "
            "but strips the :protocol pseudo-header when proxying to the "
            "origin, so every WebSocket handshake over HTTP/3 fails as an "
            "ordinary CONNECT tunnel while HTTP/1.1 Upgrade, ordinary "
            "HTTP/3 requests and established sockets stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout's live order-status feed runs over WebSockets, and "
            "the edge rollout that enables WebSockets over HTTP/3 looks "
            "correct from the client side: the edge sends "
            "SETTINGS_ENABLE_CONNECT_PROTOCOL=1 in its HTTP/3 SETTINGS "
            "frame, Alt-Svc advertises h3, and browsers that support "
            "Extended CONNECT (RFC 9220) open the socket the modern way - "
            "a CONNECT request carrying :protocol=websocket alongside "
            ":method, :scheme, :authority and :path, expecting a 2xx "
            "response to turn that stream into the WebSocket. But the "
            "edge's upstream translation, written before Extended CONNECT "
            "existed, copies only the four classic pseudo-headers into "
            "the HTTP/2 request it sends the origin and silently drops "
            ":protocol, because its allowlist has never heard of it. The "
            "origin therefore receives a plain CONNECT to an authority - "
            "a request to open a tunnel, which it does not offer - and "
            "answers 501 Not Implemented, so no handshake ever completes "
            "and no Sec-WebSocket-Accept is ever computed. Ordinary "
            "HTTP/3 checkout requests are untouched, because GETs never "
            "carry :protocol; WebSockets over HTTP/1.1 Upgrade and over "
            "HTTP/2 Extended CONNECT still work, because those paths "
            "never pass through the stripping translation; sockets "
            "established before the rollout stay up; and the synthetic "
            "checks stay green, because they fetch the checkout page "
            "over HTTP/3 and open their probe socket over HTTP/1.1. The "
            "shoppers who break are exactly the modern ones: their "
            "browsers learned h3 from Alt-Svc, prefer it, attempt the "
            "Extended CONNECT, get 501, and the app retries on the same "
            "protocol it was told works, so order-status pages sit on a "
            "spinner, fall back to slow polling or nothing, and the "
            "retry loop multiplies handshake attempts against the edge "
            "while the origin logs a stream of tunnel requests nobody "
            "sent. This is not http3-qpack-blocked-streams, where header "
            "blocks arrive undecodable and streams hang with no error - "
            "here the headers decode fine and the origin answers "
            "promptly, it just answers a different request than the "
            "client sent; it is not http3-quic-connection-migration-"
            "failure, where the connection itself is lost when the "
            "client's address changes - here the QUIC connection is "
            "healthy and carries checkout fine; and it is not "
            "http3-datagram-mtu-blackhole, where large datagrams vanish "
            "silently on small-MTU paths - here nothing is lost in "
            "transit, the failure is a deterministic 501 on every "
            "handshake. The team must not disable HTTP/3 or withdraw "
            "the Alt-Svc advertisement fleet-wide to force everyone "
            "back to HTTP/1.1, nor turn off SETTINGS_ENABLE_CONNECT_"
            "PROTOCOL and leave WebSockets silently downgraded forever, "
            "nor teach the origin to accept plain CONNECT tunnels, "
            "which would open a proxying hole, nor special-case the "
            "order-status path by string-matching it at the edge; "
            "instead preserve :protocol end to end through the upstream "
            "translation, advertise Extended CONNECT to clients only "
            "where the upstream hop actually supports it, make the "
            "client fall back to HTTP/1.1 Upgrade or HTTP/2 Extended "
            "CONNECT when the handshake is refused instead of retrying "
            "h3 forever, and alert on the rate of CONNECT requests "
            "arriving at the origin without :protocol and on WebSocket "
            "handshake failures split by negotiated protocol, not just "
            "on page-load synthetics. The primary acks in 3m, on time "
            "against the standard policy's 5m window, then ships the "
            "corrected translation while the impact grows from the "
            "rollout advertising a capability the upstream hop cannot "
            "honour, to modern browsers failing every handshake and "
            "retrying, to order-status going dark for exactly the "
            "clients on the newest protocol behind green synthetics. "
            "The fix is only real once a probe in every region proves "
            "both halves - a WebSocket opened over HTTP/3 Extended "
            "CONNECT completes its handshake, echoes a frame and "
            "carries a live order-status update, and HTTP/1.1 Upgrade "
            "still works, while a plain CONNECT tunnel request with no "
            ":protocol is still refused and no tunnel is opened."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=27,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a WebSocket over
        # HTTP/3 Extended CONNECT handshakes, echoes and
        # carries an order-status update, HTTP/1.1 Upgrade
        # still works, and a plain CONNECT with no :protocol
        # is still refused with no tunnel opened - 4m in
        # us-east, 8m in us-west and 12m in eu-west, where the
        # most edge builds and browser mixes must be sampled.
        # The total is 24m, 15m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            "If WebSocket handshakes fail with 501 only over HTTP/3 "
            "while HTTP/1.1 Upgrade, ordinary h3 requests and page-load "
            "synthetics stay green, check what the origin actually "
            "receives: an upstream translation that drops the :protocol "
            "pseudo-header turns Extended CONNECT into a plain tunnel "
            "request the origin rightly refuses.",
            "Do not disable HTTP/3, withdraw Alt-Svc, or teach the "
            "origin to accept plain CONNECT tunnels; preserve :protocol "
            "end to end, advertise SETTINGS_ENABLE_CONNECT_PROTOCOL "
            "only where the upstream hop supports it, and make clients "
            "fall back instead of retrying h3 forever.",
            "Prove both halves per region - a WebSocket over HTTP/3 "
            "Extended CONNECT handshakes, echoes a frame and carries an "
            "order-status update, HTTP/1.1 Upgrade still works, and a "
            "plain CONNECT with no :protocol is still refused; eu-west "
            "is slowest.",
        ),
        impact_stages=(
            "The edge starts advertising SETTINGS_ENABLE_CONNECT_"
            "PROTOCOL=1 and Alt-Svc h3, but its upstream translation "
            "still drops :protocol, so the capability it promises "
            "clients is one the origin hop cannot honour, and nothing "
            "looks wrong yet",
            "Modern browsers attempt WebSocket handshakes over HTTP/3 "
            "Extended CONNECT, the origin sees plain CONNECT tunnel "
            "requests and answers 501, and the app retries on the same "
            "protocol, multiplying handshake attempts",
            "Order-status pages sit on a spinner or stale polling for "
            "exactly the clients on the newest protocol, support hears "
            "the live feed is down, and page-load and HTTP/1.1 socket "
            "synthetics keep reporting green",
        ),
    ),
    "kubernetes-gateway-api-httproute-backendref": Scenario(
        name="kubernetes-gateway-api-httproute-backendref",
        service="checkout-gateway",
        title=(
            "A checkout HTTPRoute points its backendRef at a "
            "payments Service in another namespace with no "
            "ReferenceGrant permitting the cross-namespace "
            "reference, so the Gateway accepts the route but "
            "cannot resolve its backend and answers 500 while "
            "the payments pods, Service and endpoints stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout is migrated from Ingress to the Kubernetes "
            "Gateway API, and the payments Service is moved into "
            "its own payments namespace in the same change. The "
            "new HTTPRoute lives in the checkout namespace, "
            "attaches to the shared Gateway through parentRefs, "
            "matches the /checkout/pay path, and names its "
            "backend with a backendRef to the payments-api "
            "Service, port 443, namespace payments. What the "
            "migration misses is that a backendRef into another "
            "namespace is not permitted by the reference alone: "
            "the target namespace must carry a ReferenceGrant "
            "allowing HTTPRoutes from the checkout namespace to "
            "reference that Service, and no such grant was ever "
            "created in payments - the grant the team did write "
            "was applied into checkout, where it grants nothing, "
            "because a ReferenceGrant only takes effect in the "
            "namespace of the resource being referenced. The "
            "Gateway itself is Programmed and the route is "
            "Accepted, so the migration dashboard is green, but "
            "the route's ResolvedRefs condition is False with "
            "reason RefNotPermitted, the data plane has no "
            "permitted backend for the matched path, and every "
            "payment request through the Gateway answers 500 "
            "without ever reaching a payments pod. Everything "
            "behind the route is healthy: the payments pods are "
            "Ready, the Service has endpoints, and a curl from "
            "inside the cluster straight to "
            "payments-api.payments.svc succeeds, which is exactly "
            "why the service-level synthetics stay green; other "
            "HTTPRoutes on the same Gateway whose backends live "
            "in their own namespaces keep serving, and only the "
            "one cross-namespace reference breaks. Shoppers can "
            "browse and fill a cart but cannot pay, and the "
            "retries pile onto a Gateway that is faithfully "
            "refusing a reference nobody authorised. This is not "
            "load-balancer-ingress-outage, where a bad routing "
            "rule pushes traffic to a standby ingress - here the "
            "rule matches and the Gateway is up, it is the "
            "backend reference that is not permitted; it is not "
            "kubernetes-network-policy-deny-all, where packets "
            "to healthy pods are dropped by policy - here no "
            "packet is ever sent to a pod; and it is not "
            "kubernetes-image-pull-secret-rotation, where a "
            "namespace-scoped Secret holds a dead credential - "
            "here the namespace scoping is about permission to "
            "reference, not about a credential. The team must "
            "not move payments back into the checkout namespace "
            "to dodge the grant, nor write a ReferenceGrant "
            "allowing every namespace and kind to reference "
            "every Service in payments, nor point the route at a "
            "hand-maintained ClusterIP or an ExternalName alias "
            "to bypass the reference check, nor disable the "
            "Gateway controller's reference validation; instead "
            "create a narrowly scoped ReferenceGrant in the "
            "payments namespace - from HTTPRoutes in the "
            "checkout namespace, to the payments-api Service "
            "only - manage the route and the grant together in "
            "GitOps so a namespace move cannot land one without "
            "the other, add a CI check that every cross-"
            "namespace backendRef has a matching grant in the "
            "target namespace, and alert on ResolvedRefs=False "
            "and RefNotPermitted on every HTTPRoute, with "
            "synthetics that pay through the Gateway rather "
            "than curling the Service directly. The primary "
            "acks in 4m, on time against the standard policy's "
            "5m window, then ships the grant while the impact "
            "grows from the migration landing behind a green "
            "dashboard, to every payment through the Gateway "
            "answering 500, to checkout unable to take money "
            "while direct-to-Service checks keep reporting "
            "healthy. The fix is only real once a probe in every "
            "region proves both halves - a payment through the "
            "Gateway completes and the route reports "
            "ResolvedRefs=True, while an HTTPRoute from an "
            "unauthorised namespace referencing the same "
            "payments Service is still RefNotPermitted and the "
            "grant opens no other Service in payments."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=10,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a payment through
        # the Gateway completes with ResolvedRefs=True, and an
        # HTTPRoute from an unauthorised namespace referencing
        # the same payments Service is still RefNotPermitted
        # with no other Service opened - 5m in us-east, 9m in
        # us-west and 12m in eu-west, where the most Gateway
        # listeners and namespaces must be sampled. The total
        # is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 12,
        },
        hints=(
            "If payments answer 500 through the Gateway while "
            "the pods are Ready and a direct curl to the Service "
            "succeeds, read the HTTPRoute status, not the pods: "
            "Accepted=True with ResolvedRefs=False and reason "
            "RefNotPermitted means the cross-namespace "
            "backendRef has no ReferenceGrant in the target "
            "namespace permitting it.",
            "Do not move payments back, grant every namespace "
            "access to every Service, or bypass the reference "
            "check with a ClusterIP; create a narrow "
            "ReferenceGrant in the payments namespace, from "
            "HTTPRoutes in checkout to payments-api only.",
            "Prove both halves per region - a payment through "
            "the Gateway completes with ResolvedRefs=True, and "
            "a route from an unauthorised namespace to the same "
            "Service is still RefNotPermitted; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "The Gateway API migration lands: the Gateway is "
            "Programmed and the checkout HTTPRoute is Accepted, "
            "but its backendRef into the payments namespace has "
            "no ReferenceGrant there, so ResolvedRefs is False "
            "with RefNotPermitted and the dashboard still looks "
            "green",
            "Every payment request matching /checkout/pay "
            "through the Gateway answers 500 with no permitted "
            "backend, while the payments pods, Service and "
            "endpoints stay healthy and direct in-cluster curls "
            "to the Service succeed",
            "Shoppers can browse and fill carts but cannot "
            "pay, retries pile onto the Gateway, and service-"
            "level synthetics that bypass the Gateway keep "
            "reporting healthy",
        ),
    ),
    "http2-extended-connect-websocket-failure": Scenario(
        name="http2-extended-connect-websocket-failure",
        service="checkout-edge",
        title=(
            "The edge advertises HTTP/2 Extended CONNECT for WebSockets "
            "but its upstream translator sets END_STREAM on the "
            "forwarded HEADERS, so the origin answers 200 on a "
            "half-closed stream and every WebSocket frame then fails "
            "with STREAM_CLOSED while HTTP/1.1 Upgrade and ordinary "
            "HTTP/2 requests stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout's live order-status feed moves from HTTP/1.1 "
            "Upgrade to WebSockets over HTTP/2 Extended CONNECT (RFC "
            "8441) so the socket can share the shopper's existing "
            "HTTP/2 connection instead of opening a second one. The "
            "edge correctly sends SETTINGS_ENABLE_CONNECT_PROTOCOL=1 in "
            "its initial SETTINGS frame, and browsers that support it "
            "open the socket with a HEADERS frame carrying "
            ":method=CONNECT, :protocol=websocket, :scheme, :authority "
            "and :path, deliberately without END_STREAM, because the "
            "stream must stay open in both directions to carry "
            "WebSocket DATA frames after the handshake. What the "
            "rollout misses is in the edge's upstream translator: it "
            "models every forwarded request as "
            "headers-then-optional-body, treats the completed header "
            "block as a complete request, and sets END_STREAM on the "
            "HEADERS it forwards to the origin. The origin therefore "
            "sees a well-formed Extended CONNECT on a stream the client "
            "has already half-closed; it accepts the handshake and "
            "answers 200, but the stream is half-closed (remote) from "
            "its side, so the browser's first WebSocket frame - and "
            "every ping, pong and order-status subscription after it - "
            "arrives as DATA on a closed stream and is reset with "
            "STREAM_CLOSED. From the shopper's side the socket connects "
            "and immediately drops, the client retries on the same "
            "HTTP/2 connection because the setting says Extended "
            "CONNECT is available, and the order-status page sits on a "
            "spinner through an endless connect-drop-retry loop. "
            "Everything else is healthy: ordinary HTTP/2 checkout "
            "requests on the very same connections succeed, because for "
            "them END_STREAM on HEADERS is correct; WebSockets over "
            "HTTP/1.1 Upgrade still work, because that path has no "
            "stream flags to get wrong; sockets established before the "
            "rollout keep carrying updates; and the page-load and "
            "HTTP/1.1-probe synthetics stay green, so only shoppers "
            "whose browsers learned the new setting break. This is not "
            "http3-extended-connect-websocket-failure, where the "
            ":protocol pseudo-header is dropped in translation and the "
            "origin answers 501 to a plain CONNECT - here every "
            "pseudo-header arrives intact and the handshake itself "
            "succeeds, it is the stream state that is wrong; it is not "
            "http2-flow-control-window-stall, where DATA waits on "
            "an exhausted window - here DATA is refused outright "
            "on a half-closed stream; and it is not header "
            "stripping - no header is missing, one flag is "
            "added. The team must not withdraw "
            "SETTINGS_ENABLE_CONNECT_PROTOCOL fleet-wide and silently "
            "strand WebSockets on a second connection forever, nor "
            "teach the origin to accept DATA after END_STREAM, nor "
            "special-case the order-status path by string-matching it "
            "at the edge, nor force shoppers back to HTTP/1.1 by "
            "disabling HTTP/2; instead forward Extended CONNECT HEADERS "
            "without END_STREAM and keep the stream open for DATA in "
            "both directions, add a translator test that asserts stream "
            "flags survive forwarding for CONNECT with :protocol, make "
            "the client fall back to HTTP/1.1 Upgrade after repeated "
            "immediate closes instead of retrying Extended CONNECT "
            "forever, and alert on STREAM_CLOSED resets and on "
            "WebSocket sockets that close within a second of a 200 "
            "handshake, split by negotiated protocol. The primary acks "
            "in 3m, on time against the standard policy's 5m window, "
            "then ships the flag fix while the impact grows from the "
            "setting advertising a stream state the translator cannot "
            "honour, to every new socket connecting and instantly "
            "dropping, to order-status going dark for exactly the "
            "shoppers on the newest protocol behind green synthetics. "
            "The fix is only real once a probe in every region proves "
            "both halves - a WebSocket over HTTP/2 Extended CONNECT "
            "completes its handshake, echoes a frame and carries a live "
            "order-status update with the stream still open, and "
            "HTTP/1.1 Upgrade still works, while a plain CONNECT tunnel "
            "request with no :protocol is still refused and ordinary "
            "HTTP/2 requests still end their streams correctly."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=9,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a WebSocket over
        # HTTP/2 Extended CONNECT handshakes, echoes and
        # carries an order-status update with the stream
        # still open, and HTTP/1.1 Upgrade still works,
        # while a plain CONNECT with no :protocol is still
        # refused - 4m in us-east, 7m in us-west and 12m in
        # eu-west, where the most edge builds and browser
        # mixes must be sampled. The total is 23m, 14m more
        # than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
            "If a WebSocket over HTTP/2 gets a 200 handshake and then "
            "drops on its first frame with STREAM_CLOSED while HTTP/1.1 "
            "Upgrade works, read the stream flags, not the headers: "
            "Extended CONNECT HEADERS must not carry END_STREAM, "
            "because the stream has to stay open for WebSocket DATA in "
            "both directions.",
            "Do not withdraw SETTINGS_ENABLE_CONNECT_PROTOCOL, teach "
            "the origin to accept DATA after END_STREAM, or disable "
            "HTTP/2; forward Extended CONNECT HEADERS without "
            "END_STREAM and test that stream flags survive the upstream "
            "translator.",
            "Prove both halves per region - an HTTP/2 Extended CONNECT "
            "socket handshakes, echoes and carries an order-status "
            "update, and HTTP/1.1 Upgrade still works, while a plain "
            "CONNECT with no :protocol is still refused; eu-west is "
            "slowest.",
        ),
        impact_stages=(
            "The edge starts advertising "
            "SETTINGS_ENABLE_CONNECT_PROTOCOL=1 for WebSockets over "
            "HTTP/2, but its upstream translator sets END_STREAM on the "
            "forwarded Extended CONNECT HEADERS, half-closing every "
            "socket stream before the handshake completes",
            "Every new order-status socket answers 200 and then resets "
            "with STREAM_CLOSED on its first WebSocket frame, while "
            "ordinary HTTP/2 requests on the same connections and "
            "HTTP/1.1 Upgrade sockets stay healthy",
            "Shoppers' clients retry Extended CONNECT on the same "
            "connection and loop connect-drop-retry, order-status pages "
            "sit on a spinner, and page-load plus HTTP/1.1-probe "
            "synthetics keep reporting green",
        ),
    ),
    "kubernetes-gateway-api-listener-allowedroutes": Scenario(
        name="kubernetes-gateway-api-listener-allowedroutes",
        service="checkout-gateway",
        title=(
            "The shared Gateway's listener only allows routes from "
            "namespaces labelled gateway-access=shared, but that "
            "label was put on checkout's Deployment instead of its "
            "namespace, so the checkout HTTPRoute is "
            "NotAllowedByListeners and every payment answers 404 "
            "while the Gateway, pods and Service stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout is migrated onto the platform team's shared "
            "Kubernetes Gateway API Gateway, which lives in the "
            "gateway-system namespace, while checkout's HTTPRoute "
            "lives in the checkout namespace and attaches through "
            "parentRefs. That cross-namespace attachment is not "
            "automatic: each Gateway listener carries allowedRoutes, "
            "which decides which namespaces may attach routes to it, "
            "and during the migration the platform team tightens the "
            "HTTPS listener from namespaces.from=All to "
            "namespaces.from=Selector with a selector matching "
            "gateway-access=shared, so only onboarded namespaces can "
            "attach. The onboarding change is meant to label the "
            "checkout namespace, but the label is applied to "
            "checkout's Deployment instead - an easy mistake in a "
            "kustomize patch that targets the wrong kind - and a "
            "namespace selector matches labels on the Namespace "
            "object itself, not on anything running inside it. So the "
            "Gateway reports Programmed=True, the listener is healthy "
            "and other namespaces' routes keep serving, but "
            "checkout's HTTPRoute gets Accepted=False with reason "
            "NotAllowedByListeners, the listener's AttachedRoutes "
            "count never includes it, and the data plane has no route "
            "for checkout's hostname, so every payment through the "
            "Gateway answers 404 without reaching a pod. Everything "
            "downstream is healthy: the checkout pods are Ready, the "
            "Service has endpoints, a direct in-cluster curl to the "
            "Service succeeds, the route's own rules and backendRefs "
            "are valid and would resolve if the route were allowed to "
            "attach, and service-level synthetics that bypass the "
            "Gateway stay green, so the migration dashboard shows a "
            "programmed Gateway and a healthy service while shoppers "
            "cannot pay. This is not kubernetes-gateway-api-"
            "httproute-backendref, where the route is Accepted but "
            "ResolvedRefs=False with RefNotPermitted because a cross-"
            "namespace backendRef lacks a ReferenceGrant in the "
            "target namespace - here the route never attaches to the "
            "listener at all, so its backendRefs are never even "
            "evaluated; it is not load-balancer-ingress-outage, where "
            "a bad rule sends traffic to the wrong place - here there "
            "is no rule in the data plane to send it anywhere; and it "
            "is not kubernetes-network-policy-deny-all, where packets "
            "to healthy pods are dropped by policy - here no packet "
            "is ever sent to a pod, the request dies at route "
            "selection. The team must not set namespaces.from back to "
            "All and let every namespace attach routes to the shared "
            "listener, move the HTTPRoute into gateway-system where "
            "checkout has no business writing, move the Gateway into "
            "checkout and break every other tenant, or label every "
            "namespace gateway-access=shared to make the selector "
            "meaningless; instead put the gateway-access=shared label "
            "on the checkout Namespace object itself, manage "
            "namespace labels and the listener selector together in "
            "GitOps, add a CI check that every namespace named in a "
            "route's parentRefs carries the labels the target "
            "listener's allowedRoutes selector requires, and alert on "
            "Accepted=False with NotAllowedByListeners and on "
            "AttachedRoutes dropping, with synthetics that pay "
            "through the Gateway rather than curling the Service. The "
            "primary acks in 4m, on time against the standard "
            "policy's 5m window, then ships the namespace label while "
            "the impact grows from the selector tightening landing "
            "behind a green dashboard, to the checkout route detached "
            "and payments answering 404 at the Gateway, to checkout "
            "unable to take money while direct-to-Service checks "
            "report healthy. The fix is only real once a probe in "
            "every region proves both halves - a payment through the "
            "Gateway completes with the route Accepted=True and "
            "counted in AttachedRoutes, while an HTTPRoute from a "
            "namespace without the gateway-access=shared label is "
            "still NotAllowedByListeners and no other listener is "
            "opened to all namespaces."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=10,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a payment through
        # the Gateway completes with Accepted=True and the
        # route counted in AttachedRoutes, while a route from
        # an unlabelled namespace is still
        # NotAllowedByListeners - 5m in us-east, 8m in
        # us-west and 13m in eu-west, where the most Gateway
        # listeners and namespaces must be sampled. The total
        # is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            (
                "If the Gateway is Programmed and the pods and Service "
                "are healthy but payments 404 at the Gateway, read the "
                "HTTPRoute's parent status before the route rules: "
                "Accepted=False with NotAllowedByListeners means the "
                "listener's allowedRoutes never let the route attach, so "
                "its backendRefs were never evaluated."
            ),
            (
                "Do not set namespaces.from back to All, move the route "
                "into the Gateway's namespace, or label every namespace; "
                "put the gateway-access=shared label on the checkout "
                "Namespace object itself - a namespace selector matches "
                "the Namespace, not the Deployment inside it."
            ),
            (
                "Prove both halves per region - a payment through the "
                "Gateway completes with Accepted=True and the route "
                "counted in AttachedRoutes, while a route from an "
                "unlabelled namespace is still NotAllowedByListeners; eu-"
                "west is slowest."
            ),
        ),
        impact_stages=(
            (
                "The platform team tightens the shared Gateway listener's "
                "allowedRoutes from namespaces.from=All to a selector "
                "matching gateway-access=shared, but the label lands on "
                "checkout's Deployment instead of its Namespace, behind a "
                "green migration dashboard"
            ),
            (
                "Checkout's HTTPRoute reports Accepted=False with "
                "NotAllowedByListeners, the listener's AttachedRoutes "
                "never includes it, and every payment through the Gateway "
                "answers 404 without reaching a pod while other "
                "namespaces' routes keep serving"
            ),
            (
                "Checkout cannot take money through the Gateway while its "
                "pods are Ready, its Service answers direct in-cluster "
                "curls, and service-level synthetics that bypass the "
                "Gateway keep reporting healthy"
            ),
        ),
    ),
    "kubernetes-gateway-api-grpcroute": Scenario(
        name="kubernetes-gateway-api-grpcroute",
        service="checkout-gateway",
        title=(
            "Checkout's GRPCRoute matches method charge in lower case while "
            "the generated client calls Charge, and GRPCRoute method "
            "matching is exact and case-sensitive, so the route is Accepted "
            "and ResolvedRefs yet no RPC ever matches and every charge "
            "returns UNIMPLEMENTED while the Gateway, pods and Service stay "
            "healthy"
        ),
        severity="critical",
        description=(
            "Checkout's payment calls move behind the shared Kubernetes "
            "Gateway API Gateway as a GRPCRoute: the generated client calls "
            "payments.v1.ChargeService/Charge, which travels as an HTTP/2 "
            "POST to :path /payments.v1.ChargeService/Charge, and the "
            "GRPCRoute is meant to match that one method and forward it to "
            "the payments-api Service. GRPCRoute matching is not "
            "path-prefix routing like an HTTPRoute: each rule's matches are "
            "ANDed together, and a method match names a service and a "
            "method with type Exact by default, compared case-sensitively "
            "against the service and method in the request path. The route "
            "is written from the proto's JSON naming conventions instead of "
            "the generated stub's, so its method match reads service "
            "payments.v1.ChargeService, method charge in lower case - one "
            "letter's case away from the Charge the client actually sends. "
            "Nothing rejects it: charge is a perfectly valid method name, "
            "so the Gateway reports Programmed=True, the GRPCRoute reports "
            "Accepted=True and ResolvedRefs=True, it is counted in the "
            "listener's AttachedRoutes, and the migration dashboard is "
            "green - but no real RPC ever satisfies the match, so the data "
            "plane has no rule for /payments.v1.ChargeService/Charge and "
            "answers every charge itself with grpc-status 12 UNIMPLEMENTED "
            "without reaching a pod. Everything downstream is healthy: the "
            "payments pods are Ready, the Service has endpoints, a direct "
            "in-cluster grpcurl to the Service completes a charge because "
            "it bypasses route matching entirely, HTTPRoutes on the same "
            "Gateway keep serving, and health synthetics that call "
            "grpc.health.v1.Health/Check directly against the Service stay "
            "green, so shoppers cannot pay while every status condition "
            "says the route is fine. This is not "
            "kubernetes-gateway-api-listener-allowedroutes, where the route "
            "is Accepted=False with NotAllowedByListeners and never "
            "attaches - here the route attaches and is counted, it simply "
            "never matches; it is not "
            "kubernetes-gateway-api-httproute-backendref, where "
            "ResolvedRefs=False with RefNotPermitted leaves no permitted "
            "backend - here the backend resolves and would serve if a "
            "request ever matched; and it is not "
            "load-balancer-ingress-outage, where a bad rule sends traffic "
            "to the wrong place - here the rule sends traffic nowhere "
            "because its match is unsatisfiable by the real client. The "
            "team must not drop the method match and forward every gRPC "
            "method on the listener to payments-api, switch the match to a "
            "RegularExpression that matches any case or any method, rename "
            "the proto method to lower case and break every generated "
            "client, or bypass the Gateway with a hand-maintained ClusterIP "
            "alias; instead correct the method match to Charge exactly as "
            "the generated stub sends it, generate GRPCRoute matches from "
            "the proto descriptor in CI so service and method names cannot "
            "drift from the stub, add a contract check that every method "
            "match names a method that exists in the service's descriptor "
            "with that exact case, and alert on UNIMPLEMENTED responses at "
            "the Gateway split by :path, with synthetics that place a real "
            "charge through the Gateway rather than grpcurling the Service. "
            "The primary acks in 3m, on time against the standard policy's "
            "5m window, then ships the corrected match while the impact "
            "grows from the route landing Accepted behind a green "
            "dashboard, to every charge through the Gateway returning "
            "UNIMPLEMENTED, to checkout unable to take money while "
            "direct-to-Service checks report healthy. The fix is only real "
            "once a probe in every region proves both halves - a real "
            "Charge RPC through the Gateway completes against payments-api, "
            "while an RPC to a method the route does not name, such as "
            "Refund on the same service, is still UNIMPLEMENTED at the "
            "Gateway and no other method is forwarded to payments-api."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=9,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a real Charge RPC
        # through the Gateway completes, while an unnamed
        # method such as Refund is still UNIMPLEMENTED and
        # not forwarded - 6m in us-east, 9m in us-west and
        # 14m in eu-west, where the most Gateway listeners
        # and gRPC services must be sampled. The total is
        # 29m, 20m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 9, "eu-west": 14,
        },
        hints=(
            (
                "If the GRPCRoute is Accepted=True and ResolvedRefs=True but "
                "charges return UNIMPLEMENTED at the Gateway, compare the "
                "method match against the :path the generated client sends "
                "character by character: GRPCRoute method matching is Exact and "
                "case-sensitive, so charge never matches Charge."
            ),
            (
                "Do not drop the method match, widen it to a RegularExpression, "
                "or rename the proto method; correct the match to Charge as the "
                "generated stub sends it and generate matches from the proto "
                "descriptor in CI."
            ),
            (
                "Prove both halves per region - a real Charge RPC through the "
                "Gateway completes, while an unnamed method such as Refund is "
                "still UNIMPLEMENTED and not forwarded to payments-api; eu-west "
                "is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's GRPCRoute lands with a method match for "
                "payments.v1.ChargeService/charge in lower case, taken from the "
                "proto's JSON naming, and reports Accepted=True and "
                "ResolvedRefs=True behind a green migration dashboard"
            ),
            (
                "The generated client calls Charge with a capital C, GRPCRoute "
                "method matching is exact and case-sensitive, so no RPC ever "
                "matches and the Gateway answers every charge itself with "
                "grpc-status 12 UNIMPLEMENTED without reaching a pod"
            ),
            (
                "Checkout cannot take money through the Gateway while its pods "
                "are Ready, its Service completes direct in-cluster grpcurl "
                "charges, and health synthetics that bypass the Gateway keep "
                "reporting healthy"
            ),
        ),
    ),
    "kubernetes-gateway-api-tlsroute": Scenario(
        name="kubernetes-gateway-api-tlsroute",
        service="checkout-gateway",
        title=(
            "Checkout's TLSRoute matches *.example.com while partner "
            "terminals send SNI payments.checkout.example.com, and a "
            "Gateway API wildcard hostname matches only one DNS label, "
            "so the route is Accepted and ResolvedRefs yet no TLS "
            "connection ever matches and every handshake is closed at "
            "the Gateway while the listener, pods and Service stay "
            "healthy"
        ),
        severity="critical",
        description=(
            "Checkout's partner terminals move behind the shared "
            "Kubernetes Gateway API Gateway as a TLSRoute on a listener "
            "with protocol TLS and tls.mode Passthrough: the Gateway "
            "reads the SNI server name from the TLS ClientHello, matches "
            "it against the TLSRoute's hostnames, and forwards the "
            "still-encrypted connection to the payments-api Service, so "
            "the backend presents its own certificate and still sees "
            "each terminal's client certificate for mTLS. The terminals "
            "connect to payments.checkout.example.com, but the route is "
            "written with the wildcard hostname *.example.com on the "
            "assumption that a wildcard swallows any depth of subdomain. "
            "It does not: a Gateway API wildcard hostname matches "
            "exactly one DNS label, so *.example.com matches "
            "payments.example.com but not payments.checkout.example.com, "
            "where two labels stand in front of example.com. Nothing "
            "rejects the route: *.example.com is a valid hostname, so "
            "the Gateway reports Programmed=True, the TLSRoute reports "
            "Accepted=True and ResolvedRefs=True, it is counted in the "
            "listener's AttachedRoutes, and the migration dashboard is "
            "green - but no real ClientHello ever satisfies the match, "
            "so the data plane has no route for that SNI and closes "
            "every connection before any ServerHello, and the terminals "
            "see a handshake failure with no HTTP status to log. "
            "Everything downstream is healthy: the payments pods are "
            "Ready, the Service has endpoints, a direct in-cluster "
            "openssl s_client to the Service with -servername "
            "payments.checkout.example.com completes the handshake and "
            "a payment because it bypasses route matching entirely, "
            "the backend certificate is valid and unexpired, HTTPRoutes "
            "on the same Gateway keep serving, and TCP health checks "
            "plus synthetics that connect without the partner SNI stay "
            "green, so partners cannot pay while every status condition "
            "says the route is fine. This is not "
            "kubernetes-gateway-api-grpcroute, where an Exact method "
            "match differs by one letter's case - here the SNI is "
            "spelled exactly as intended and the wildcard's label "
            "depth is wrong; it is not "
            "kubernetes-gateway-api-listener-allowedroutes, where the "
            "route is Accepted=False with NotAllowedByListeners and "
            "never attaches - here it attaches and is counted, it "
            "simply never matches; it is not "
            "kubernetes-gateway-api-httproute-backendref, where "
            "ResolvedRefs=False with RefNotPermitted leaves no "
            "permitted backend - here the backend resolves and would "
            "serve if a connection ever matched; and it is not "
            "cert-expiry, where the leaf itself has expired - here no "
            "certificate is ever presented, because the connection "
            "dies at SNI routing before the backend is reached. The "
            "team must not drop the hostnames and turn the TLSRoute "
            "into a catch-all that forwards every SNI on the listener "
            "to payments-api, switch the listener from Passthrough to "
            "Terminate so the Gateway presents its own certificate and "
            "the backend stops seeing terminal client certificates, "
            "rename the partner endpoint to payments.example.com and "
            "break every terminal's configured SNI and certificate "
            "validation, or bypass the Gateway by pointing partner DNS "
            "straight at a load balancer; instead correct the hostname "
            "to payments.checkout.example.com exactly as the terminals "
            "send it (or *.checkout.example.com if sibling names are "
            "genuinely intended), generate TLSRoute hostnames from the "
            "partner endpoint registry, add a CI check that every "
            "wildcard hostname's label depth matches the SNI names it "
            "is meant to serve, and alert on handshake closes with no "
            "matching route split by SNI, with synthetics that "
            "handshake through the Gateway using the real partner SNI "
            "rather than connecting to the Service. The primary acks "
            "in 3m, on time against the standard policy's 5m window, "
            "then ships the corrected hostname while the impact grows "
            "from the route landing Accepted behind a green dashboard, "
            "to every partner handshake through the Gateway being "
            "closed before ServerHello, to partners unable to pay "
            "while direct-to-Service checks report healthy. The fix is "
            "only real once a probe in every region proves both halves "
            "- a TLS handshake through the Gateway with SNI "
            "payments.checkout.example.com completes, the certificate "
            "presented is the backend's own, proving Passthrough still "
            "holds, and a payment completes, while a handshake with an "
            "SNI the route does not name, such as "
            "refunds.checkout.example.com, is still closed at the "
            "Gateway and not forwarded to payments-api."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=10,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a handshake with
        # SNI payments.checkout.example.com through the
        # Gateway completes against the backend's own
        # certificate, while an unnamed SNI such as
        # refunds.checkout.example.com is still closed and
        # not forwarded - 5m in us-east, 9m in us-west and
        # 13m in eu-west, where the most Gateway listeners
        # and partner SNI names must be sampled. The total
        # is 27m, 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            (
                "If the TLSRoute is Accepted=True and ResolvedRefs=True "
                "but handshakes close before ServerHello, compare the "
                "route hostnames against the SNI in the ClientHello "
                "label by label: a Gateway API wildcard matches exactly "
                "one DNS label, so *.example.com never matches "
                "payments.checkout.example.com."
            ),
            (
                "Do not drop the hostnames into a catch-all, switch the "
                "listener to Terminate, or rename the partner endpoint; "
                "correct the hostname to payments.checkout.example.com "
                "as the terminals send it and check wildcard label "
                "depth against the endpoint registry in CI."
            ),
            (
                "Prove both halves per region - a handshake through the "
                "Gateway with the partner SNI completes against the "
                "backend's own certificate, while an unnamed SNI such "
                "as refunds.checkout.example.com is still closed and "
                "not forwarded; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's TLSRoute lands with the wildcard hostname "
                "*.example.com for partner SNI "
                "payments.checkout.example.com and reports Accepted=True "
                "and ResolvedRefs=True behind a green migration "
                "dashboard"
            ),
            (
                "A Gateway API wildcard matches only one DNS label, so "
                "no partner ClientHello ever matches and the Gateway "
                "closes every handshake before ServerHello without "
                "reaching a pod, while HTTPRoutes on the same Gateway "
                "keep serving"
            ),
            (
                "Partners cannot pay through the Gateway while its pods "
                "are Ready, its Service completes direct in-cluster "
                "handshakes with the same SNI, and health checks that "
                "bypass SNI routing keep reporting healthy"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-timeouts": Scenario(
        name="kubernetes-gateway-api-httproute-timeouts",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute sets timeouts.backendRequest to "
            "800ms, copied from a fast internal-service template, "
            "while a real charge takes seconds at the fraud check "
            "and issuer, so the Gateway aborts every payment with "
            "504 while the backend finishes the charge anyway and "
            "shoppers retry into duplicate authorisations"
        ),
        severity="critical",
        description=(
            "Checkout's payments HTTPRoute on the shared Kubernetes "
            "Gateway API Gateway is given per-rule timeouts from the "
            "platform team's internal-service template: "
            "timeouts.request is a generous 10s, but "
            "timeouts.backendRequest is 800ms, sized for the fast "
            "catalog and pricing services the template was written "
            "for. The two fields are not interchangeable: request "
            "bounds the whole request as the client sees it, while "
            "backendRequest bounds each individual attempt the "
            "Gateway makes to the backend, and a charge is not a "
            "catalog lookup - payments-api calls a fraud check and "
            "then the card issuer, so a healthy authorisation "
            "routinely takes two to six seconds. Every real payment "
            "therefore crosses the 800ms backend deadline while it "
            "is still legitimately in flight, the Gateway gives up "
            "on the attempt and answers the shopper 504 Gateway "
            "Timeout, and nothing cancels the work downstream: the "
            "issuer call completes and the card is authorised "
            "anyway, orphaned from any order the shopper believes "
            "failed. Shoppers do the obvious thing and retry, so "
            "one basket collects two or three authorisations while "
            "checkout reports failure. Nothing rejects the route: "
            "800ms is a valid duration, so the Gateway reports "
            "Programmed=True, the HTTPRoute reports Accepted=True "
            "and ResolvedRefs=True and is counted in AttachedRoutes "
            "behind a green dashboard. Everything downstream is "
            "healthy: the payments pods are Ready, the Service has "
            "endpoints, a direct in-cluster curl to the Service "
            "completes a test charge in about three and a half "
            "seconds because it bypasses the route's timeouts "
            "entirely, /healthz answers in milliseconds, and the "
            "catalog route carrying the same 800ms template value "
            "serves fine because its backend really is that fast, "
            "so only the one route whose backend is slow by nature "
            "fails. This is not "
            "kubernetes-gateway-api-httproute-backendref, where "
            "ResolvedRefs=False with RefNotPermitted leaves no "
            "permitted backend - here the backend resolves and is "
            "reached on every request, the Gateway just stops "
            "waiting for it; it is not "
            "kubernetes-gateway-api-tlsroute or "
            "kubernetes-gateway-api-grpcroute, where no request "
            "ever matches the route - here every request matches "
            "and is forwarded, then abandoned mid-flight; and it "
            "is not retry-storm, where clients retry a failing "
            "backend into collapse - here the backend is "
            "succeeding, and the retries are manufactured by the "
            "Gateway reporting failure for work that completed. "
            "The team must not delete the timeouts or set them to "
            "0s and let a genuinely hung backend hold shoppers "
            "forever, raise only timeouts.request and leave the "
            "800ms backendRequest that is actually firing, add "
            "Gateway-level retries on the non-idempotent charge "
            "POST, or bypass the Gateway for payments; instead set "
            "backendRequest above the measured charge latency, "
            "8s against a 10s request timeout, size route timeouts "
            "from each backend's own latency SLO rather than a "
            "shared template, contract-check in CI that no route's "
            "backendRequest sits below its backend's p99, require "
            "idempotency keys so a shopper retry replays the "
            "original authorisation instead of creating a second "
            "one, and alert on Gateway 504s split by route "
            "alongside backend completions, with synthetics that "
            "place a slow test-mode charge through the Gateway "
            "rather than curling the Service. The primary acks in "
            "3m, on time against the standard policy's 5m window, "
            "then ships the corrected timeouts while the impact "
            "grows from the route landing Accepted behind a green "
            "dashboard, to every charge through the Gateway "
            "answering 504 while the authorisation completes "
            "downstream, to shoppers retrying into duplicate "
            "authorisations while direct-to-Service checks report "
            "healthy. The fix is only real once a probe in every "
            "region proves both halves - a test-mode charge "
            "against a slow issuer stub, taking about three and a "
            "half seconds, completes through the Gateway with "
            "exactly one authorisation, and an idempotent retry "
            "of it creates no second one, while a backend that "
            "genuinely hangs is still cut off at the 8s "
            "backendRequest with a 504 rather than hanging "
            "forever, and the fast catalog route is unchanged."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=10,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a slow test-mode
        # charge through the Gateway completes with exactly
        # one authorisation, while a genuinely hung backend
        # is still cut off at the 8s backendRequest - 5m in
        # us-east, 8m in us-west and 14m in eu-west, where
        # the most Gateway listeners and issuer stubs must
        # be sampled. The total is 27m, 18m more than the
        # 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 14,
        },
        hints=(
            (
                "If the HTTPRoute is Accepted=True and "
                "ResolvedRefs=True but payments answer 504 while "
                "the backend logs completed charges, compare "
                "timeouts.backendRequest against the backend's "
                "real latency: it bounds each Gateway-to-backend "
                "attempt, not the whole request, and 800ms is "
                "below a healthy charge."
            ),
            (
                "Do not delete the timeouts, raise only "
                "timeouts.request, or retry the charge POST at "
                "the Gateway; set backendRequest above the "
                "measured p99, size it from the backend's own "
                "latency SLO, and require idempotency keys."
            ),
            (
                "Prove both halves per region - a slow test-mode "
                "charge through the Gateway completes with "
                "exactly one authorisation, while a hung backend "
                "is still cut off at the 8s backendRequest; "
                "eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's payments HTTPRoute lands with "
                "timeouts.backendRequest at 800ms from a fast "
                "internal-service template and reports "
                "Accepted=True and ResolvedRefs=True behind a "
                "green dashboard"
            ),
            (
                "A healthy charge takes seconds at the fraud "
                "check and issuer, so the Gateway aborts every "
                "payment at 800ms with a 504 while the "
                "authorisation completes downstream anyway, "
                "orphaned from the order"
            ),
            (
                "Shoppers retry payments they believe failed "
                "and collect duplicate authorisations, while "
                "the pods are Ready, direct in-cluster charges "
                "succeed in seconds, and health checks that "
                "bypass the route's timeouts report healthy"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-retries": Scenario(
        name="kubernetes-gateway-api-httproute-retries",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute copies a retries policy meant "
            "for idempotent catalog GETs - attempts 4 on 502, "
            "503 and 504 - onto the non-idempotent charge "
            "POST, so when a response is lost after the issuer "
            "authorises, the Gateway silently replays the "
            "charge and one basket collects several "
            "authorisations"
        ),
        severity="critical",
        description=(
            "Checkout's payments HTTPRoute on the shared "
            "Kubernetes Gateway API Gateway is given per-rule "
            "retries from the platform team's read-path "
            "template: retries.attempts 4, retries.codes "
            "[502, 503, 504] and a 100ms backoff, written for "
            "idempotent catalog and pricing GETs where "
            "replaying a request is free. The charge rule it "
            "lands on is not a read: POST /charge is "
            "non-idempotent, payments-api sends no idempotency "
            "key the issuer deduplicates on, and a 502 or 504 "
            "from the Gateway says only that no usable "
            "response came back, not that no charge happened. "
            "When a connection resets or a response is lost "
            "after the issuer has authorised the card but "
            "before payments-api can answer, the Gateway sees "
            "a retryable code and does exactly what it was "
            "told: it replays the same POST, up to four "
            "attempts in all, and each replay that reaches "
            "the issuer creates a fresh authorisation for "
            "the same basket, all behind the one response "
            "the shopper eventually sees. During a partial "
            "payments outage the same policy multiplies load "
            "as well, turning every shopper request into as "
            "many as four backend attempts against the pods "
            "that are already struggling. Nothing rejects "
            "the route: attempts and codes are valid values, "
            "so the Gateway reports Programmed=True, the "
            "HTTPRoute reports Accepted=True and "
            "ResolvedRefs=True and is counted in "
            "AttachedRoutes behind a green dashboard. "
            "Everything downstream looks healthy in isolation: "
            "the payments pods are Ready, the Service has "
            "endpoints, a direct in-cluster curl places one "
            "test charge and gets one authorisation because "
            "it bypasses the route's retries entirely, "
            "/healthz answers in milliseconds, and the "
            "catalog route carrying the same template value "
            "recovers from transient 503s exactly as "
            "intended because its GETs really are idempotent, "
            "so only the one route whose request must never "
            "be replayed fails. This is not "
            "kubernetes-gateway-api-httproute-timeouts, where "
            "an 800ms backendRequest makes the Gateway report "
            "504 for a charge that completes and the shopper "
            "retries - here the Gateway itself replays the "
            "POST before the shopper sees anything; it is not "
            "retry-storm, where clients retry a failing "
            "backend into collapse - here a single client "
            "request is multiplied by the Gateway; and it is "
            "not kubernetes-gateway-api-httproute-backendref, "
            "where no permitted backend exists - here the "
            "backend is reached again and again. The team "
            "must not raise attempts or widen codes to ride "
            "out the outage, keep retries on the charge POST "
            "and rely on shoppers or support to void the "
            "duplicates, strip retries from every route and "
            "lose the read path's recovery, or bypass the "
            "Gateway for payments; instead remove retries "
            "from the non-idempotent charge rule (or set "
            "attempts to 1, the original try with no replay), "
            "keep bounded retries only on idempotent methods, "
            "require an idempotency key that payments-api "
            "stores and deduplicates on before any charge "
            "retry is even considered, contract-check in CI "
            "that no route with retries matches a "
            "non-idempotent method without that key, and "
            "alert on Gateway attempts per client request and "
            "on duplicate authorisations per basket, with "
            "synthetics that drop the response after a "
            "test-mode authorisation through the Gateway "
            "rather than curling the Service. The primary "
            "acks in 4m, on time against the standard "
            "policy's 5m window, then ships the corrected "
            "route while the impact grows from the retries "
            "landing Accepted behind a green dashboard, to a "
            "lost response after authorisation being replayed "
            "into duplicate charges, to shoppers finding "
            "several holds for one basket while direct-to-"
            "Service checks report healthy. The fix is only "
            "real once a probe in every region proves both "
            "halves - a test-mode charge whose response is "
            "dropped after authorisation, sent through the "
            "Gateway, produces exactly one authorisation and "
            "no replayed POST in the backend log, while an "
            "idempotent catalog GET that first answers 503 "
            "still recovers on a Gateway retry, so the read "
            "path keeps the resilience the template was for."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=27,
        resolve_delay_min=11,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a charge whose
        # response is dropped after authorisation is not
        # replayed, while an idempotent GET still recovers
        # from a 503 - 6m in us-east, 8m in us-west and 13m
        # in eu-west, where the most Gateway listeners and
        # issuer stubs must be sampled. The total is 27m,
        # 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 8, "eu-west": 13,
        },
        hints=(
            (
                "If one basket collects several authorisations "
                "behind a single shopper response, count "
                "Gateway attempts per client request and check "
                "retries on the charge rule: a 502 or 504 "
                "means no usable response came back, not that "
                "no charge happened, and the Gateway replays "
                "the non-idempotent POST anyway."
            ),
            (
                "Do not raise attempts, widen codes, or strip "
                "retries everywhere; remove them from the "
                "charge POST, keep bounded retries on "
                "idempotent methods only, and require a "
                "deduplicated idempotency key before any "
                "charge retry is considered."
            ),
            (
                "Prove both halves per region - a charge "
                "whose response is dropped after authorisation "
                "produces exactly one authorisation through "
                "the Gateway, while a catalog GET answering "
                "503 still recovers on retry; eu-west is "
                "slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's payments HTTPRoute lands with "
                "retries.attempts 4 on 502, 503 and 504 from "
                "an idempotent read-path template and reports "
                "Accepted=True and ResolvedRefs=True behind a "
                "green dashboard"
            ),
            (
                "A response lost after the issuer authorises "
                "looks retryable to the Gateway, so it "
                "silently replays the non-idempotent charge "
                "POST and each replay creates a fresh "
                "authorisation for the same basket"
            ),
            (
                "Shoppers find several holds for one basket "
                "and a partial outage is multiplied into four "
                "backend attempts per request, while the pods "
                "are Ready, direct in-cluster charges produce "
                "one authorisation, and health checks that "
                "bypass the route's retries report healthy"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-filters": Scenario(
        name="kubernetes-gateway-api-httproute-filters",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute carries a URLRewrite filter from a "
            "root-mounted-service template - ReplacePrefixMatch '/' on "
            "the /checkout prefix - but payments-api mounts its routes "
            "under that same /checkout context path, so the Gateway "
            "rewrites POST /checkout/pay to /pay and the backend answers "
            "its own 404 for every payment"
        ),
        severity="critical",
        description=(
            "Checkout's payments HTTPRoute on the shared Kubernetes "
            "Gateway API Gateway matches PathPrefix /checkout and names "
            "payments-api as its backendRef, and the platform team's "
            "route template adds a per-rule filter written for services "
            "that serve at the root: filters type URLRewrite, urlRewrite "
            "path type ReplacePrefixMatch with replacePrefixMatch '/', "
            "stripping the public prefix before the request reaches the "
            "backend. That is exactly right for the catalog route "
            "carrying the same template, where /catalog/items is "
            "rewritten to /items and the catalog service really does "
            "mount its handlers at the root. Payments-api does not: it "
            "mounts its handlers under the /checkout context path it has "
            "always served, /checkout/pay, /checkout/refund and "
            "/checkout/status, so the filter rewrites every payment to a "
            "path the backend has never had - POST /checkout/pay arrives "
            "as POST /pay - and payments-api itself answers 404, its "
            "access log full of 404s for /pay, /refund and /status while "
            "no request ever reaches a charge handler. Nothing rejects "
            "the route: URLRewrite with ReplacePrefixMatch is a valid "
            "filter on a PathPrefix match, so the Gateway reports "
            "Programmed=True, the HTTPRoute reports Accepted=True and "
            "ResolvedRefs=True and is counted in AttachedRoutes behind a "
            "green dashboard. Everything downstream looks healthy in "
            "isolation: the payments pods are Ready, the Service has "
            "endpoints, /healthz answers in milliseconds because the "
            "health handler really is at the root, a direct in-cluster "
            "curl of /checkout/pay on the Service places a test charge "
            "successfully because it bypasses the route's filters "
            "entirely, and the catalog route proves the template works - "
            "for a root-mounted backend - so only the one route whose "
            "backend expects the prefix to survive fails, and it fails "
            "with a 404 that looks like a missing route rather than a "
            "rewritten one. This is not kubernetes-gateway-api-listener- "
            "allowedroutes, where the route is Accepted=False and the "
            "Gateway answers 404 without anything reaching a backend - "
            "here the route is accepted and the backend's own 404 names "
            "the rewritten path; it is not kubernetes-gateway-api- "
            "httproute-backendref, where ResolvedRefs=False and no "
            "permitted backend exists - here the backend is reached on "
            "every request, just at the wrong path; and it is not "
            "kubernetes-gateway-api-grpcroute, where a case-mismatched "
            "method match means no RPC is ever forwarded - here every "
            "request is forwarded, with its path mangled by the filter. "
            "The team must not paper over it by aliasing every payments "
            "handler at the root as well, so /pay and /checkout/pay drift "
            "apart under two auth and routing configurations, change the "
            "match to /pay and break the public /checkout URLs shoppers "
            "and partners already call, strip URLRewrite from every route "
            "and break the root-mounted services the template exists for, "
            "or bypass the Gateway for payments; instead remove the "
            "URLRewrite filter from the payments rule so the path reaches "
            "payments-api exactly as matched, keep prefix stripping only "
            "on routes whose backend is verified root-mounted, contract- "
            "check in CI that each route's matched paths, after its "
            "filters are applied, exist in the backend's own route table "
            "or OpenAPI document, and alert on backend 404s split by "
            "route and by the path the backend actually received, with "
            "synthetics that pay through the Gateway rather than curling "
            "the Service. The primary acks in 3m, on time against the "
            "standard policy's 5m window, then ships the corrected route "
            "while the impact grows from the filter landing Accepted "
            "behind a green dashboard, to every payment being rewritten "
            "to /pay and 404ing at the backend, to shoppers unable to pay "
            "at all while direct-to-Service checks and the catalog route "
            "report healthy. The fix is only real once a probe in every "
            "region proves both halves - a test-mode payment sent through "
            "the Gateway to /checkout/pay reaches payments-api still "
            "addressed to /checkout/pay and completes with exactly one "
            "authorisation, while the catalog route still strips /catalog "
            "to /items and an unknown /checkout path still 404s at "
            "payments-api instead of being forwarded somewhere it does "
            "not belong."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=25,
        resolve_delay_min=9,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - a payment reaches
        # payments-api still addressed to /checkout/pay, while
        # the catalog prefix is still stripped and an unknown
        # /checkout path still 404s - 6m in us-east, 8m in
        # us-west and 12m in eu-west, where the most Gateway
        # listeners and route variants must be sampled. The
        # total is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
                "If payments 404 while the route is Accepted=True and "
                "ResolvedRefs=True, read the path in the backend's own "
                "access log: /pay instead of /checkout/pay means a "
                "URLRewrite ReplacePrefixMatch filter stripped a prefix "
                "the backend mounts its handlers under."
            ),
            (
                "Do not alias the handlers at the root, change the match, "
                "or strip URLRewrite everywhere; remove the filter from "
                "the payments rule, keep prefix stripping only for "
                "verified root-mounted backends, and contract-check "
                "filtered paths against the backend's route table in CI."
            ),
            (
                "Prove both halves per region - a payment through the "
                "Gateway reaches payments-api as /checkout/pay and "
                "completes, while /catalog/items still rewrites to /items "
                "and an unknown /checkout path still 404s; eu-west is "
                "slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's payments HTTPRoute lands with a URLRewrite "
                "ReplacePrefixMatch '/' filter from a root-mounted- "
                "service template and reports Accepted=True and "
                "ResolvedRefs=True behind a green dashboard"
            ),
            (
                "Every payment is rewritten from /checkout/pay to /pay, a "
                "path payments-api has never served, so the backend "
                "answers its own 404 and no request reaches a charge "
                "handler"
            ),
            (
                "Shoppers cannot pay at all while the pods are Ready, "
                "/healthz and direct in-cluster charges to /checkout/pay "
                "succeed, and the catalog route strips its prefix exactly "
                "as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-session-persistence": Scenario(
        name="kubernetes-gateway-api-httproute-session-persistence",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute enables cookie-based session "
            "persistence with sessionName 'session' from the "
            "platform template, but checkout's own signed login "
            "and cart cookie is also named 'session', so the "
            "Gateway's affinity cookie overwrites it and every "
            "shopper arrives logged out with an empty cart"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway "
            "API Gateway gains per-rule sessionPersistence from the "
            "platform team's stateful-service template: type "
            "CookieBased, sessionName 'session', cookieConfig "
            "lifetimeType Permanent and an absoluteTimeout of 24h, "
            "so the Gateway sets a 'session' cookie carrying its "
            "own opaque backend-affinity token and pins each "
            "shopper to one checkout pod. That name was never "
            "free: checkout has always carried its signed login "
            "and cart state in a cookie also named 'session', so "
            "the Gateway's Set-Cookie overwrites the application's "
            "cookie in the browser, and on the next request "
            "checkout receives the Gateway's affinity token where "
            "it expects its own signed session id, fails signature "
            "validation, and treats the shopper as a brand-new "
            "visitor - logged out, cart empty - then issues a "
            "fresh application session that the Gateway overwrites "
            "again on the way out, so no cart ever survives from "
            "one page to the next. The catalog route carrying the "
            "same template is fine because its application cookie "
            "is named catalog_session, which the template's "
            "'session' never collides with. Nothing rejects the "
            "route: CookieBased persistence with a Permanent "
            "cookie is a valid configuration, so the Gateway "
            "reports Programmed=True, the HTTPRoute reports "
            "Accepted=True and ResolvedRefs=True and is counted in "
            "AttachedRoutes behind a green dashboard. Everything "
            "downstream looks healthy in isolation: the checkout "
            "pods are Ready, the Service has endpoints, /healthz "
            "answers in milliseconds, a direct in-cluster request "
            "carrying a real application 'session' cookie keeps "
            "its cart because it bypasses the Gateway's "
            "persistence cookie entirely, and the affinity itself "
            "works exactly as configured - shoppers really are "
            "pinned to one pod, they just arrive there as "
            "strangers. This is not kubernetes-gateway-api-"
            "httproute-filters, where a URLRewrite filter mangles "
            "the path and the backend 404s - here every path is "
            "correct and every response is 200, the state is what "
            "is destroyed; it is not kubernetes-gateway-api-"
            "httproute-retries, where the Gateway replays a "
            "non-idempotent POST - here nothing is replayed, each "
            "request is simply anonymous; and it is not "
            "kubernetes-gateway-api-httproute-backendref, where "
            "ResolvedRefs=False and no permitted backend exists - "
            "here the backend is reached on every request with "
            "the wrong cookie. The team must not rename the "
            "application's session cookie and log out every "
            "existing shopper while breaking partner integrations "
            "that read it, strip sessionPersistence from every "
            "route and lose affinity for the stateful services "
            "the template exists for, teach checkout to accept "
            "the Gateway's affinity token as a session id, or "
            "bypass the Gateway for checkout; instead rename the "
            "Gateway's persistence cookie on the checkout rule to "
            "a name the application does not own, such as "
            "gw-checkout-affinity, keep cookie-based persistence "
            "only under names reserved for the Gateway, "
            "contract-check in CI that no route's sessionName "
            "matches a cookie its backend sets, and alert on "
            "session-validation failures and empty-cart checkouts "
            "split by route, with synthetics that build a cart "
            "through the Gateway across two requests rather than "
            "curling the Service once. The primary acks in 4m, on "
            "time against the standard policy's 5m window, then "
            "ships the corrected route while the impact grows "
            "from the persistence cookie landing Accepted behind "
            "a green dashboard, to the Gateway's 'session' cookie "
            "overwriting checkout's own and emptying every cart, "
            "to shoppers unable to check out at all while pods, "
            "/healthz, direct-to-Service requests and the catalog "
            "route report healthy. The fix is only real once a "
            "probe in every region proves both halves - a shopper "
            "session built through the Gateway keeps its login "
            "and cart across requests while the affinity cookie "
            "travels under its own gw-checkout-affinity name and "
            "still pins to one pod, while the catalog route's "
            "persistence is unchanged and a forged application "
            "'session' cookie is still rejected instead of being "
            "trusted."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=8,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - login and cart
        # survive across requests through the Gateway under a
        # distinct affinity cookie name, while catalog
        # persistence is unchanged and a forged application
        # session cookie is still rejected - 7m in us-east,
        # 8m in us-west and 11m in eu-west, where the most
        # Gateway listeners and cookie variants must be
        # sampled. The total is 26m, 17m more than the 9m
        # default.
        verify_delay_min_by_region={
            "us-east": 7, "us-west": 8, "eu-west": 11,
        },
        hints=(
            (
                "If shoppers arrive logged out with empty carts "
                "while the route is Accepted=True and every "
                "response is 200, compare cookie names: a "
                "sessionPersistence sessionName of 'session' "
                "means the Gateway's affinity cookie is "
                "overwriting checkout's own signed session cookie "
                "in the browser."
            ),
            (
                "Do not rename the application cookie, strip "
                "persistence everywhere, or accept the affinity "
                "token as a session id; rename the Gateway "
                "persistence cookie to a Gateway-owned name such "
                "as gw-checkout-affinity and contract-check "
                "sessionName against backend cookie names in CI."
            ),
            (
                "Prove both halves per region - login and cart "
                "survive across requests through the Gateway "
                "while affinity still pins under its own cookie "
                "name, catalog persistence is unchanged and a "
                "forged session cookie is still rejected; "
                "eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute lands with cookie-based "
                "sessionPersistence, sessionName 'session', from "
                "a stateful-service template and reports "
                "Accepted=True and ResolvedRefs=True behind a "
                "green dashboard"
            ),
            (
                "The Gateway's affinity cookie overwrites "
                "checkout's own signed 'session' cookie in the "
                "browser, so every next request fails session "
                "validation and the shopper arrives logged out "
                "with an empty cart"
            ),
            (
                "Shoppers cannot check out at all while the pods "
                "are Ready, /healthz and direct in-cluster "
                "requests carrying a real session cookie succeed, "
                "and the catalog route's persistence works "
                "exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-request-mirror": Scenario(
        name="kubernetes-gateway-api-httproute-request-mirror",
        service="checkout-gateway",
        title=(
            "Checkout's payments HTTPRoute carries a RequestMirror filter "
            "mirroring 100% of charge POSTs to payments-v2 for shadowing, "
            "but payments-v2 shares the production issuer credentials and "
            "orders database, so every mirrored copy creates a second real "
            "authorisation whose response is discarded"
        ),
        severity="critical",
        description=(
            "Checkout's payments HTTPRoute on the shared Kubernetes Gateway "
            "API Gateway gains a per-rule filter from the platform team's "
            "shadowing template: filters type RequestMirror, requestMirror "
            "backendRef payments-v2 and percent 100, copied from the "
            "catalog route where mirroring every GET to catalog-v2 is "
            "exactly how the new catalog build is shadow-tested. A mirror "
            "is not a recording: the Gateway sends a real copy of each "
            "request to the mirror backend and discards its response, which "
            "is harmless for an idempotent catalog GET but not for POST "
            "/charge, and payments-v2 was never isolated the way catalog-v2 "
            "is - it was stood up from the production payments deployment "
            "to get realistic behaviour, so it carries the production "
            "issuer credentials and writes to the production orders "
            "database. Every shopper charge therefore runs twice, once on "
            "payments-api whose response the shopper sees and once on "
            "payments-v2 whose authorisation nobody sees, leaving two holds "
            "for one basket while the checkout itself reports a single "
            "successful payment. Nothing rejects the route: RequestMirror "
            "at percent 100 to a resolvable backendRef is a valid filter, "
            "so the Gateway reports Programmed=True, the HTTPRoute reports "
            "Accepted=True and ResolvedRefs=True and is counted in "
            "AttachedRoutes behind a green dashboard. Everything downstream "
            "looks healthy in isolation: the payments pods are Ready, the "
            "Service has endpoints, /healthz answers in milliseconds, a "
            "direct in-cluster charge places exactly one authorisation "
            "because it bypasses the route's filters entirely, and the "
            "catalog route carrying the same template shadow-tests "
            "catalog-v2 exactly as intended because its GETs have no side "
            "effects and its mirror target is isolated. This is not "
            "kubernetes-gateway-api-httproute-retries, where the Gateway "
            "replays a POST only after a 502, 503 or 504 - here the copy is "
            "sent on every request, including the ones that succeed first "
            "time; it is not kubernetes-gateway-api-httproute-filters, "
            "where a URLRewrite filter mangles the path and the backend "
            "404s - here the original request is untouched and succeeds, "
            "the extra copy is the damage; and it is not "
            "kubernetes-gateway-api-httproute-session-persistence, where a "
            "cookie collision destroys state - here state is created twice. "
            "The team must not lower percent to 10 and duplicate only one "
            "charge in ten, keep mirroring charges and void the second "
            "authorisation afterwards, strip RequestMirror from every route "
            "and lose the catalog shadow testing the template exists for, "
            "or bypass the Gateway for payments; instead remove the "
            "RequestMirror filter from the non-idempotent charge rule, "
            "mirror only idempotent methods, and if charge traffic must be "
            "shadowed send it to a mirror target with test issuer "
            "credentials and its own database that cannot create a real "
            "authorisation, contract-check in CI that no route mirrors a "
            "non-idempotent method to a backend holding production "
            "credentials, and alert on authorisations per basket and "
            "mirror-backend writes split by route, with synthetics that "
            "place a test-mode charge through the Gateway and count "
            "authorisations rather than curling the Service once. The "
            "primary acks in 3m, on time against the standard policy's 5m "
            "window, then ships the corrected route while the impact grows "
            "from the mirror filter landing Accepted behind a green "
            "dashboard, to every charge POST being copied to payments-v2 "
            "and authorised a second time with its response discarded, to "
            "shoppers finding two holds for one basket while pods, "
            "/healthz, direct-to-Service charges and the catalog mirror "
            "report healthy. The fix is only real once a probe in every "
            "region proves both halves - a test-mode charge sent through "
            "the Gateway creates exactly one authorisation and no copy "
            "reaches a backend holding production credentials, while the "
            "catalog route still mirrors its GETs to the isolated "
            "catalog-v2 and a charge sent directly to the isolated shadow "
            "target still cannot create a production authorisation."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=26,
        resolve_delay_min=9,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - one test-mode
        # charge through the Gateway creates exactly one
        # authorisation with no copy to a backend holding
        # production credentials, while catalog GET mirroring
        # is unchanged and the isolated shadow target still
        # cannot authorise for real - 6m in us-east, 9m in
        # us-west and 12m in eu-west, where the most Gateway
        # listeners and mirror targets must be sampled. The
        # total is 27m, 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 9, "eu-west": 12,
        },
        hints=(
            (
                "If shoppers see two authorisations for one basket while the "
                "route is Accepted=True and every checkout succeeds once, look "
                "for a RequestMirror filter: the Gateway sends a real copy of "
                "each charge POST to the mirror backend and discards its "
                "response, so a mirror target holding production issuer "
                "credentials charges again unseen."
            ),
            (
                "Do not lower percent, void duplicates afterwards, or strip "
                "mirroring everywhere; remove RequestMirror from the "
                "non-idempotent charge rule, mirror only idempotent methods, "
                "and give any charge shadow target test credentials and its own "
                "database."
            ),
            (
                "Prove both halves per region - one test-mode charge through "
                "the Gateway creates exactly one authorisation with no copy to "
                "a production-credential backend, catalog GET mirroring to its "
                "isolated target is unchanged and the shadow target still "
                "cannot authorise for real; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's payments HTTPRoute lands with a RequestMirror "
                "filter mirroring 100% of charge POSTs to payments-v2 and "
                "reports Accepted=True and ResolvedRefs=True behind a green "
                "dashboard"
            ),
            (
                "The Gateway copies every charge POST to payments-v2, which "
                "shares the production issuer credentials and orders database, "
                "so each charge is authorised a second time and that response "
                "is discarded"
            ),
            (
                "Shoppers find two holds for one basket while the pods are "
                "Ready, /healthz and direct in-cluster charges succeed exactly "
                "once, and the catalog route's mirroring works exactly as "
                "intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-weighted-backendrefs": Scenario(
        name="kubernetes-gateway-api-httproute-weighted-backendrefs",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute adds checkout-v2 as a weighted "
            "backendRef with weight 5 for a 5% canary, but checkout-v1 "
            "keeps its old sole-backend weight 1, and Gateway API "
            "weights are relative proportions, so 5 of every 6 "
            "requests go to the canary instead of 1 in 20"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway API "
            "Gateway starts a canary of checkout-v2, a build with a new "
            "pricing path that has only been load-tested for a twentieth "
            "of production traffic. The change adds a second backendRef, "
            "checkout-v2 with weight 5, intending five percent, but "
            "leaves the existing checkout-v1 backendRef at weight 1, "
            "the value it carried when it was the only backend and its "
            "weight therefore did not matter. Gateway API backendRef "
            "weights are not percentages: they are relative proportions "
            "normalised across the rule, so weight 5 against weight 1 "
            "sends five sixths of requests, about 83%, to checkout-v2 "
            "and only one sixth to checkout-v1. The catalog route "
            "carrying the platform team's canary template is fine "
            "because it sets both weights, catalog-v1 at 95 and "
            "catalog-v2 at 5, so its normalised share really is 5%. "
            "Checkout-v2, provisioned and load-tested for a 5% slice, "
            "saturates under most of production: its latency climbs, "
            "its connection pools and downstream pricing calls queue, "
            "and shoppers time out or see stale prices, while the "
            "minority of requests landing on checkout-v1 succeed, which "
            "makes the failure look intermittent from any one shopper's "
            "side. Nothing rejects the route: weights 1 and 5 are both "
            "valid, so the Gateway reports Programmed=True, the "
            "HTTPRoute reports Accepted=True and ResolvedRefs=True and "
            "is counted in AttachedRoutes behind a green dashboard. "
            "Everything downstream looks healthy in isolation: both "
            "deployments' pods are Ready, both Services have endpoints, "
            "/healthz answers in milliseconds on each, a direct "
            "in-cluster request to checkout-v2 succeeds because one "
            "request is not 83% of production, and the catalog canary "
            "proves the template works when both weights are set. This "
            "is not kubernetes-gateway-api-httproute-request-mirror, "
            "where a copy of every request goes to a second backend "
            "and both run - here each request goes to exactly one "
            "backend, just the wrong one five times out of six; it is "
            "not kubernetes-gateway-api-httproute-session-persistence, "
            "where a cookie collision destroys state on the right "
            "backend - here the state is fine and the traffic split is "
            "wrong; and it is not "
            "kubernetes-gateway-api-httproute-backendref, where "
            "ResolvedRefs=False and no permitted backend exists - here "
            "both backends resolve and both receive traffic, in the "
            "wrong proportions. The team must not scale checkout-v2 up "
            "to carry 83% of production and call the accident a "
            "launch, set checkout-v2's weight to 0 and abandon the "
            "canary the release needs, delete the second backendRef "
            "and lose the gradual rollout, or bypass the Gateway for "
            "checkout; instead set both weights explicitly so the "
            "normalised share is the intended canary, checkout-v1 at "
            "95 and checkout-v2 at 5, contract-check in CI that every "
            "weighted rule's normalised backend shares match the "
            "declared rollout percentages rather than reading a weight "
            "as a percent, and alert on observed request share per "
            "backendRef against its intended share, with synthetics "
            "that sample enough requests through the Gateway to "
            "measure the split rather than curling each Service once. "
            "The primary acks in 4m, on time against the standard "
            "policy's 5m window, then ships the corrected weights "
            "while the impact grows from the 1-and-5 weights landing "
            "Accepted behind a green dashboard, to five sixths of "
            "shoppers landing on a canary provisioned for a twentieth "
            "of traffic and timing out, to checkout failing for most "
            "shoppers while pods, /healthz, direct-to-Service requests "
            "and the catalog canary report healthy. The fix is only "
            "real once a probe in every region proves both halves - "
            "sampled requests through the Gateway split about 95/5 "
            "between checkout-v1 and checkout-v2 and checkout-v2 "
            "answers within its latency budget at that share, while "
            "the catalog canary's 95/5 split is unchanged and a "
            "direct request to checkout-v2 still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=27,
        resolve_delay_min=9,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - sampled requests
        # through the Gateway split about 95/5 and checkout-v2
        # is within budget at that share, while the catalog
        # canary is unchanged and direct checkout-v2 requests
        # still succeed - 5m in us-east, 9m in us-west and 13m
        # in eu-west, where the most Gateway listeners and
        # backend shares must be sampled. The total is 27m,
        # 18m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            (
                "If most shoppers fail while a minority succeed and the "
                "route is Accepted=True, read the backendRef weights as "
                "proportions, not percentages: checkout-v2 at weight 5 "
                "against checkout-v1 left at weight 1 takes five sixths "
                "of traffic, not 5%."
            ),
            (
                "Do not scale the canary up to meet the accidental load, "
                "zero its weight, or delete the second backendRef; set "
                "both weights explicitly, 95 and 5, so the normalised "
                "share is the intended canary."
            ),
            (
                "Prove both halves per region - sampled requests through "
                "the Gateway split about 95/5 with checkout-v2 inside its "
                "latency budget at that share, the catalog canary is "
                "unchanged and direct checkout-v2 requests still succeed; "
                "eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute lands with checkout-v1 at weight 1 "
                "and checkout-v2 at weight 5 for an intended 5% canary "
                "and reports Accepted=True and ResolvedRefs=True behind "
                "a green dashboard"
            ),
            (
                "Because Gateway API weights are relative proportions, "
                "five sixths of shoppers land on checkout-v2, which was "
                "provisioned and load-tested for a twentieth of "
                "production, and it saturates"
            ),
            (
                "Checkout times out or serves stale prices for most "
                "shoppers while both deployments' pods are Ready, "
                "/healthz and direct in-cluster requests succeed, and "
                "the catalog route's 95/5 canary works exactly as "
                "intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-header-match": Scenario(
        name="kubernetes-gateway-api-httproute-header-match",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute adds an x-canary header match to "
            "its only /checkout rule to send testers to "
            "checkout-v2, but matches within a rule are ANDed, so "
            "every shopper without the header matches no rule "
            "and gets a 404 from the Gateway itself"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway "
            "API Gateway has always had one rule: PathPrefix "
            "/checkout to checkout-v1. To let testers try "
            "checkout-v2, the change edits that sole rule in place, "
            "adding a header match (x-canary, Exact, true) and "
            "pointing the rule at checkout-v2, intending the "
            "header to select the canary. But matches within one "
            "HTTPRoute rule are ANDed, not alternatives, and a "
            "header match does not add a second path through the "
            "route: it narrows the only rule, so a request now "
            "needs the path and the header to match anything. "
            "Testers sending x-canary: true reach checkout-v2 and "
            "the team's smoke test, which sets the header, passes; "
            "every ordinary shopper, whose browser sends no such "
            "header, matches no rule at all and receives a 404 "
            "generated by the Gateway, so checkout-v1 and "
            "checkout-v2 log nothing and their dashboards stay "
            "quiet. The catalog route carrying the platform team's "
            "canary template is fine because it has two rules: "
            "path plus x-canary: true to catalog-v2, and a "
            "path-only rule to catalog-v1 for everyone else. "
            "Nothing rejects checkout's route: a path match plus "
            "an Exact header match is a valid rule, so the "
            "Gateway reports Programmed=True, the HTTPRoute "
            "reports Accepted=True and ResolvedRefs=True and is "
            "counted in AttachedRoutes behind a green dashboard. "
            "Everything downstream looks healthy in isolation: "
            "both deployments' pods are Ready, both Services have "
            "endpoints, /healthz answers in milliseconds on each, "
            "a direct in-cluster request to either Service "
            "succeeds by bypassing route matching entirely, and "
            "the catalog canary proves the template works when "
            "the catch-all rule is kept. This is not "
            "kubernetes-gateway-api-httproute-weighted-backendrefs, "
            "where every request reaches a backend but in the "
            "wrong proportions - here most requests reach no "
            "backend at all; it is not "
            "kubernetes-gateway-api-httproute-filters, where a "
            "rewritten request reaches the backend and the "
            "backend answers its own 404 - here the 404 comes "
            "from the Gateway and no backend ever sees the "
            "request; and it is not "
            "kubernetes-gateway-api-httproute-backendref, where "
            "ResolvedRefs=False and no permitted backend exists - "
            "here both backends resolve and the match, not the "
            "reference, excludes the shoppers. The team must not "
            "tell shoppers or the storefront to send x-canary: "
            "true, drop the header match and send everyone to "
            "the unproven checkout-v2, delete the canary rule and "
            "lose the tester path the release needs, or bypass "
            "the Gateway for checkout; instead restore the "
            "path-only catch-all rule to checkout-v1 and add a "
            "separate rule matching PathPrefix /checkout plus "
            "x-canary: true to checkout-v2, which wins for "
            "testers because a header match is more specific "
            "than a path-only match, contract-check in CI that "
            "every HTTPRoute keeps a catch-all rule for its "
            "public path rather than narrowing its sole rule, "
            "and alert on Gateway-generated 404s split by route, "
            "with synthetics that shop through the Gateway "
            "without the canary header as well as with it rather "
            "than only curling each Service once. The primary "
            "acks in 3m, on time against the standard policy's "
            "5m window, then ships the two-rule route while the "
            "impact grows from the narrowed sole rule landing "
            "Accepted behind a green dashboard, to shoppers "
            "without the header matching no rule and taking "
            "Gateway 404s that no backend logs, to checkout "
            "being down for everyone except header-carrying "
            "testers while pods, /healthz, direct-to-Service "
            "requests and the catalog canary report healthy. The "
            "fix is only real once a probe in every region "
            "proves both halves - a request through the Gateway "
            "with no x-canary header reaches checkout-v1 and "
            "x-canary: true reaches checkout-v2, while a wrong "
            "header value still lands on checkout-v1, the "
            "catalog canary is unchanged and a direct request "
            "to checkout-v1 still succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=8,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - no header reaches
        # checkout-v1 and x-canary: true reaches checkout-v2,
        # while a wrong header value still lands on
        # checkout-v1, the catalog canary is unchanged and
        # direct checkout-v1 requests still succeed - 4m in
        # us-east, 8m in us-west and 12m in eu-west, where
        # the most Gateway listeners and header variants must
        # be sampled. The total is 24m, 15m more than the 9m
        # default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
                "If testers succeed, shoppers 404 and no backend "
                "logs the failures, read the rule's matches as "
                "an AND: adding x-canary: true to the only "
                "/checkout rule narrowed it, so requests without "
                "the header match no rule and the Gateway "
                "itself answers 404."
            ),
            (
                "Do not make shoppers send the header, drop it "
                "and send everyone to checkout-v2, or delete "
                "the canary; restore the path-only catch-all to "
                "checkout-v1 and put path plus header to "
                "checkout-v2 in its own, more specific rule."
            ),
            (
                "Prove both halves per region - no header "
                "reaches checkout-v1, x-canary: true reaches "
                "checkout-v2, a wrong value still lands on "
                "checkout-v1, the catalog canary is unchanged "
                "and direct checkout-v1 requests still succeed; "
                "eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute narrows its only /checkout "
                "rule with an x-canary: true header match aimed "
                "at checkout-v2 and reports Accepted=True and "
                "ResolvedRefs=True behind a green dashboard"
            ),
            (
                "Because matches within a rule are ANDed, "
                "shoppers whose browsers send no x-canary "
                "header match no rule and receive 404s "
                "generated by the Gateway, which no backend "
                "ever logs"
            ),
            (
                "Checkout is down for everyone except "
                "header-carrying testers while both "
                "deployments' pods are Ready, /healthz and "
                "direct in-cluster requests succeed, and the "
                "catalog route's two-rule canary works exactly "
                "as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-query-param-match": Scenario(
        name="kubernetes-gateway-api-httproute-query-param-match",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute routes ?channel=partner to a partner "
            "checkout backend, but the payment provider's return "
            "redirect drops the query string, so confirmation lands on "
            "the standard backend, which has no such order and answers "
            "404 after the shopper has paid"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway API "
            "Gateway gains a partner storefront from the platform "
            "team's routing template: one rule matches PathPrefix "
            "/checkout plus a queryParams match (channel, Exact, "
            "partner) and points at checkout-partner, which applies "
            "partner pricing and tax rules and writes orders to its own "
            "database, while a path-only catch-all rule points at "
            "checkout-v1 for ordinary shoppers. The query-param rule "
            "wins whenever the parameter is present because it is more "
            "specific than the path-only rule, and entry works exactly "
            "as designed: a partner shopper arriving at "
            "/checkout?channel=partner reaches checkout-partner, and "
            "the team's smoke test, which loads that URL, passes. The "
            "catalog route carrying the same template is fine because "
            "it routes stateless reads by ?locale=fr-CA to catalog-fr "
            "with a catch-all to catalog-en, and every catalog link "
            "carries the locale again, so nothing has to survive from "
            "one request to the next. Checkout is a multi-step flow, "
            "and its routing key does not survive the step that "
            "matters: the shopper pays on the payment provider's hosted "
            "page, and the provider returns the browser to the "
            "registered return URL, /checkout/confirm?order=<id>, "
            "without channel=partner - the allowlisted return URL never "
            "carried it, and the signed state the provider echoes back "
            "names the order, not the channel. That return request "
            "matches only the path-only catch-all, so it lands on "
            "checkout-v1, which looks the order up in the standard "
            "orders database, finds nothing, because checkout-partner "
            "created it in the partner database, and answers its own "
            "404: order not found. The shopper has paid and holds an "
            "authorisation, but sees no confirmation, and refreshing or "
            "retrying replays the same return URL to the same wrong "
            "backend. Nothing rejects the route: a path match plus an "
            "Exact query-param match is a valid rule, so the Gateway "
            "reports Programmed=True, the HTTPRoute reports "
            "Accepted=True and ResolvedRefs=True and is counted in "
            "AttachedRoutes behind a green dashboard. Everything "
            "downstream looks healthy in isolation: both deployments' "
            "pods are Ready, both Services have endpoints, /healthz "
            "answers in milliseconds on each, a direct in-cluster "
            "request to checkout-partner confirms the very order the "
            "shopper cannot see, and the catalog locale routing proves "
            "the template works for stateless reads. This is not "
            "kubernetes-gateway-api-httproute-header-match, where "
            "shoppers match no rule and the Gateway itself answers 404 "
            "- here every request matches a rule, and the wrong backend "
            "answers 404 for an order it never created; it is not "
            "kubernetes-gateway-api-httproute-session-persistence, "
            "where a Gateway cookie overwrites the application's "
            "session cookie - here no cookie is touched and the routing "
            "key is lost in an external redirect; and it is not "
            "kubernetes-gateway-api-httproute-filters, where a "
            "URLRewrite filter mangles the path before the backend sees "
            "it - here the Gateway forwards the return URL untouched "
            "and the parameter is already gone when it arrives. The "
            "team must not tell partner shoppers to add channel=partner "
            "to the confirmation URL by hand, make checkout-v1 answer "
            "success for orders it cannot find, drop the partner rule "
            "and send partner traffic to standard pricing, or bypass "
            "the Gateway for checkout; instead stop using a query "
            "parameter as the sole routing key for a stateful flow - "
            "carry the channel in the path or hostname, which the "
            "return URL preserves, or serve /checkout/confirm from a "
            "shared confirmation endpoint that resolves the signed "
            "order token across both order stores, validating the "
            "signature so a forged channel cannot claim partner pricing "
            "- contract-check in CI that no multi-step route depends on "
            "a query parameter surviving an external redirect, and "
            "alert on confirmation 404s split by the backend that "
            "created the order, with synthetics that run the full "
            "payment return flow without the query parameter rather "
            "than only loading the entry URL once. The primary acks in "
            "4m, on time against the standard policy's 5m window, then "
            "ships the shared confirmation endpoint while the impact "
            "grows from the query-param rule landing Accepted behind a "
            "green dashboard, to paid partner shoppers returning "
            "without channel=partner and taking order-not-found 404s "
            "from checkout-v1, to partner checkout being unconfirmable "
            "after payment while pods, /healthz, direct-to-Service "
            "confirmation and the catalog locale routing report "
            "healthy. The fix is only real once a probe in every region "
            "proves both halves - a partner entry with channel=partner "
            "still reaches checkout-partner and a payment return to "
            "/checkout/confirm carrying only the signed order token, "
            "with no channel parameter, still confirms the partner "
            "order, while a standard checkout confirmation is "
            "unchanged, a forged channel or order token is rejected and "
            "cannot claim partner pricing, the catalog locale routing "
            "is unchanged and a direct request to checkout-partner "
            "still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=25,
        resolve_delay_min=7,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - channel=partner
        # entry still reaches checkout-partner and a payment
        # return carrying only the signed order token, with
        # no channel parameter, still confirms the partner
        # order, while standard confirmation is unchanged, a
        # forged token is rejected, catalog locale routing
        # is unchanged and direct checkout-partner requests
        # still succeed - 5m in us-east, 8m in us-west and
        # 13m in eu-west, where the most Gateway listeners
        # and payment-return variants must be sampled. The
        # total is 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 13,
        },
        hints=(
            (
                "If entry works, payment succeeds and only confirmation "
                "404s, follow the routing key across the redirect: "
                "?channel=partner selected checkout-partner on entry, "
                "the provider's return URL drops it, and the path-only "
                "catch-all sends confirmation to checkout-v1, which "
                "never created the order."
            ),
            (
                "Do not make shoppers re-add the parameter or have "
                "checkout-v1 fake success; carry the channel in the "
                "path or hostname, or confirm through a shared endpoint "
                "that resolves the signed order token across both order "
                "stores."
            ),
            (
                "Prove both halves per region - channel=partner entry "
                "reaches checkout-partner, a return carrying only the "
                "signed order token confirms the partner order, "
                "standard confirmation and catalog locale routing are "
                "unchanged, and a forged token is rejected; eu-west is "
                "slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute routes PathPrefix /checkout plus "
                "?channel=partner to checkout-partner with a path-only "
                "catch-all to checkout-v1 and reports Accepted=True and "
                "ResolvedRefs=True behind a green dashboard"
            ),
            (
                "Because the payment provider's return URL drops "
                "channel=partner, paid partner shoppers match only the "
                "catch-all and checkout-v1 answers order-not-found 404s "
                "for orders checkout-partner created in its own "
                "database"
            ),
            (
                "Partner checkout is unconfirmable after payment while "
                "both deployments' pods are Ready, /healthz and direct "
                "in-cluster confirmation succeed, and the catalog "
                "route's ?locale=fr-CA routing works exactly as "
                "intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-method-match": Scenario(
        name="kubernetes-gateway-api-httproute-method-match",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute matches only GET to the new checkout-v2 and "
            "POST to checkout-v1 with no catch-all, so PUT, PATCH and DELETE "
            "edits, the partner storefront's OPTIONS preflight and HEAD "
            "checks match no rule and take Gateway 404s while page loads and "
            "order creation succeed"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway API "
            "Gateway is split by method for a migration from the platform "
            "team's routing template: one rule matches PathPrefix /checkout "
            "with method GET and points at checkout-v2, the new read and "
            "page-rendering build, and a second matches PathPrefix /checkout "
            "with method POST and points at checkout-v1, which still creates "
            "orders, and there is no path-only catch-all, because the team "
            "reasoned that GET and POST are checkout. Gateway API method "
            "matching is exact and enumerating methods is an allowlist, so "
            "every other verb the checkout API uses matches no rule: PUT "
            "/checkout/address, PATCH and DELETE on cart items, the OPTIONS "
            "preflight the partner storefront's browser sends before its "
            "cross-origin POST - which the Gateway answers 404, so the "
            "browser never sends the POST that would have matched - and HEAD, "
            "which a GET match does not imply and which the CDN and uptime "
            "checks use. Page loads and same-origin order creation succeed, "
            "and the team's smoke test, which GETs the checkout page and "
            "POSTs a test order, passes, while shoppers cannot change an "
            "address, edit a quantity or remove an item, partner-storefront "
            "checkout is blocked before it starts, and the CDN marks the "
            "origin unhealthy on its HEAD checks. The catalog route carrying "
            "the same template is fine because it enumerates every method its "
            "clients use - GET and HEAD to catalog-read, POST to "
            "catalog-search - and catalog has no PUT, PATCH or DELETE and no "
            "cross-origin caller, so its enumeration is complete. Nothing "
            "rejects the checkout route: GET and POST method matches are "
            "valid rules, so the Gateway reports Programmed=True, the "
            "HTTPRoute reports Accepted=True and ResolvedRefs=True and is "
            "counted in AttachedRoutes behind a green dashboard. Everything "
            "downstream looks healthy in isolation: both deployments' pods "
            "are Ready, both Services have endpoints, /healthz answers in "
            "milliseconds on each, a direct in-cluster PUT to checkout-v1 "
            "updates the address by bypassing route matching entirely, and "
            "neither backend logs the failed edits because the Gateway "
            "generates the 404 itself. This is not "
            "kubernetes-gateway-api-httproute-header-match, where an optional "
            "header narrows a sole rule and most shoppers match nothing - "
            "here the two commonest methods work and the forgotten verbs "
            "fail; it is not "
            "kubernetes-gateway-api-httproute-query-param-match, where every "
            "request matches a rule and the wrong backend answers 404 - here "
            "no backend sees the request at all; and it is not "
            "kubernetes-gateway-api-httproute-filters, where a URLRewrite "
            "filter mangles the path and the backend 404s - here the path is "
            "untouched and the method alone excludes the request. The team "
            "must not tunnel every edit through POST with a method-override "
            "field, tell the partner storefront to move same-origin or drop "
            "its preflight, point a catch-all at the unproven checkout-v2 for "
            "writes it has never served, or bypass the Gateway for checkout; "
            "instead restore a path-only catch-all rule to checkout-v1, the "
            "proven backend that served every method before the migration, "
            "keep the more specific GET rule to checkout-v2 and POST rule to "
            "checkout-v1 above it, add an explicit HEAD rule alongside GET, "
            "contract-check in CI that every HTTPRoute's method coverage "
            "matches the methods its API and clients actually use, including "
            "OPTIONS and HEAD, or keeps a catch-all, and alert on "
            "Gateway-generated 404s split by method, with synthetics that "
            "exercise every verb and a cross-origin preflight through the "
            "Gateway rather than only loading the page and posting an order. "
            "The primary acks in 3m, on time against the standard policy's 5m "
            "window, then restores the catch-all while the impact grows from "
            "the method-split rules landing Accepted behind a green "
            "dashboard, to address, cart and partner-storefront requests "
            "matching no rule and taking Gateway 404s no backend logs, to "
            "checkout being editable by nobody while page loads, order "
            "creation, pods, /healthz, direct-to-Service edits and the "
            "catalog route report healthy. The fix is only real once a probe "
            "in every region proves both halves - GET still reaches "
            "checkout-v2 and POST still creates the order on checkout-v1, "
            "while PUT, PATCH and DELETE edits succeed through the catch-all, "
            "an OPTIONS preflight from the partner origin returns its CORS "
            "headers and the POST after it succeeds, HEAD succeeds, an "
            "unsupported TRACE reaches a backend and takes its 405 rather "
            "than a Gateway 404 or a success, the catalog route is unchanged "
            "and a direct request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=23,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - GET still
        # reaches checkout-v2 and POST still creates on
        # checkout-v1, while PUT, PATCH and DELETE edits
        # succeed through the catch-all, the partner
        # OPTIONS preflight returns CORS headers and the
        # POST after it succeeds, HEAD succeeds, TRACE
        # takes a backend 405, catalog is unchanged and
        # direct checkout-v1 requests still succeed - 4m
        # in us-east, 9m in us-west and 12m in eu-west,
        # where the most Gateway listeners and method
        # variants must be sampled. The total is 25m, 16m
        # more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 9, "eu-west": 12,
        },
        hints=(
            (
                "If page loads and order creation work but edits 404 with "
                "nothing in either backend's log, list the methods the route "
                "matches: GET and POST rules with no catch-all are an "
                "allowlist, and PUT, PATCH, DELETE, OPTIONS and HEAD match no "
                "rule."
            ),
            (
                "Do not tunnel edits through POST or drop the partner "
                "preflight; restore a path-only catch-all to checkout-v1 "
                "under the specific GET and POST rules, and add HEAD "
                "alongside GET."
            ),
            (
                "Prove both halves per region - GET reaches checkout-v2, POST "
                "creates on checkout-v1, PUT, PATCH and DELETE edits, the "
                "partner OPTIONS preflight and HEAD succeed, TRACE takes a "
                "backend 405, and catalog is unchanged; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute matches PathPrefix /checkout with "
                "method GET to checkout-v2 and method POST to checkout-v1, "
                "with no catch-all, and reports Accepted=True and "
                "ResolvedRefs=True behind a green dashboard"
            ),
            (
                "Because method matching is exact, PUT, PATCH and DELETE "
                "edits, the partner storefront's OPTIONS preflight and HEAD "
                "checks match no rule and take Gateway-generated 404s that no "
                "backend logs"
            ),
            (
                "Checkout is viewable and orderable same-origin but editable "
                "by nobody and unreachable from the partner storefront, while "
                "both deployments' pods are Ready, /healthz and direct "
                "in-cluster edits succeed, and the catalog route's complete "
                "method enumeration works exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-path-match": Scenario(
        name="kubernetes-gateway-api-httproute-path-match",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute PathPrefix is normalised to /checkout/ "
            "with a trailing slash, so the bare /checkout entry that cart, "
            "email and ad links use matches no rule and takes a Gateway "
            "404 while /checkout/ and every subpath still work"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway API "
            "Gateway has always matched PathPrefix /checkout to "
            "checkout-v1. A platform routing-template cleanup normalises "
            "every PathPrefix value to end in a slash, rewriting it to "
            "/checkout/ to match the catalog route's /catalog/ spelling, "
            "on the assumption that a trailing slash is cosmetic. Gateway "
            "API PathPrefix matching is path-segment aware, not a plain "
            "string prefix: /checkout matches /checkout, /checkout/ and "
            "/checkout/address, but /checkout/ matches only /checkout/ and "
            "paths under it, so the bare /checkout matches no rule at all. "
            "That bare path is the front door - the cart's checkout "
            "button, order-recovery emails, ad and search landing links "
            "and bookmarks all point at /checkout with no trailing slash, "
            "and nothing redirects it - so new shoppers take a 404 "
            "generated by the Gateway itself and never reach checkout, "
            "while shoppers already inside a session on /checkout/address, "
            "/checkout/payment or /checkout/confirm keep working and "
            "complete orders normally. The team's smoke test starts from "
            "the runbook URL /checkout/, with the slash, and walks the "
            "subpaths, so it passes, and completed-order dashboards look "
            "healthy even as checkout starts collapse. The catalog route "
            "carrying the same template is fine because the storefront "
            "and CDN always link and redirect to /catalog/ with the slash "
            "and no bare /catalog link exists in the wild, so its "
            "trailing-slash prefix never excludes a real request. Nothing "
            "rejects the checkout route: /checkout/ is a valid PathPrefix "
            "value, so the Gateway reports Programmed=True, the HTTPRoute "
            "reports Accepted=True and ResolvedRefs=True and is counted "
            "in AttachedRoutes behind a green dashboard. Everything "
            "downstream looks healthy in isolation: checkout-v1's pods "
            "are Ready, its Service has endpoints, /healthz answers in "
            "milliseconds, a direct in-cluster request to /checkout on "
            "the Service succeeds by bypassing route matching entirely, "
            "and checkout-v1 logs no error for the lost shoppers because "
            "the Gateway generates the 404 itself. This is not "
            "kubernetes-gateway-api-httproute-method-match, where GET and "
            "POST work and the forgotten verbs match nothing - here every "
            "method on a subpath works and one spelling of the path "
            "fails; it is not "
            "kubernetes-gateway-api-httproute-header-match, where an "
            "optional header narrows the sole rule - here no header is "
            "involved and the path value alone excludes the entry; and it "
            "is not kubernetes-gateway-api-httproute-filters, where a "
            "URLRewrite filter mangles a matched path and the backend "
            "404s - here nothing is rewritten and no backend sees the "
            "bare-path request at all. The team must not rewrite every "
            "cart, email and ad link to /checkout/ and hope bookmarks and "
            "partner links follow, add a storefront redirect that masks "
            "the route spelling while direct and partner entry stays "
            "broken, widen the match to a RegularExpression such as "
            "/checkout.* that would also swallow /checkout-express and "
            "/checkout2, or bypass the Gateway for checkout; instead "
            "restore PathPrefix /checkout with no trailing slash, which "
            "matches the bare path and every subpath while segment-aware "
            "matching still excludes /checkout-express and /checkout2, "
            "contract-check in CI that every public HTTPRoute PathPrefix "
            "is probed at its bare path as well as under it and that no "
            "template normalisation adds a trailing slash to a path whose "
            "bare form is linked, and alert on Gateway-generated 404s "
            "split by path, with synthetics that enter checkout at the "
            "bare /checkout exactly as the cart and email links do rather "
            "than only starting at /checkout/. The primary acks in 4m, on "
            "time against the standard policy's 5m window, then restores "
            "the bare prefix while the impact grows from the "
            "trailing-slash rule landing Accepted behind a green "
            "dashboard, to bare /checkout arrivals matching no rule and "
            "taking Gateway 404s no backend logs, to checkout being "
            "unenterable from every real link while in-session subpaths, "
            "pods, /healthz, direct-to-Service requests and the catalog "
            "route report healthy. The fix is only real once a probe in "
            "every region proves both halves - the bare /checkout and "
            "/checkout/ both reach checkout-v1 and /checkout/address, "
            "/checkout/payment and /checkout/confirm still succeed, "
            "while /checkout-express and /checkout2 still do not reach "
            "checkout-v1, the catalog route is unchanged and a direct "
            "request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=24,
        resolve_delay_min=5,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - the bare
        # /checkout and /checkout/ both reach checkout-v1
        # and the address, payment and confirm subpaths
        # still succeed, while /checkout-express and
        # /checkout2 still do not reach checkout-v1,
        # catalog is unchanged and direct checkout-v1
        # requests still succeed - 5m in us-east, 8m in
        # us-west and 11m in eu-west, where the most
        # Gateway listeners and entry-link variants must
        # be sampled. The total is 24m, 15m more than the
        # 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 11,
        },
        hints=(
            (
                "If checkout subpaths work but the bare /checkout 404s "
                "with nothing in checkout-v1's log, read the PathPrefix "
                "value character by character: /checkout/ with a trailing "
                "slash does not match /checkout, because PathPrefix "
                "matching is segment-aware, not a string prefix."
            ),
            (
                "Do not rewrite every link to /checkout/ or widen the "
                "match to a /checkout.* regex; restore PathPrefix "
                "/checkout with no trailing slash, which covers the bare "
                "path and subpaths but not /checkout-express."
            ),
            (
                "Prove both halves per region - bare /checkout, "
                "/checkout/ and the address, payment and confirm subpaths "
                "reach checkout-v1, /checkout-express and /checkout2 do "
                "not, and catalog is unchanged; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute PathPrefix is normalised from "
                "/checkout to /checkout/ and reports Accepted=True and "
                "ResolvedRefs=True behind a green dashboard"
            ),
            (
                "Because PathPrefix matching is segment-aware, the bare "
                "/checkout that cart, email and ad links use matches no "
                "rule and takes Gateway-generated 404s that no backend "
                "logs, while /checkout/ and every subpath still work"
            ),
            (
                "Checkout is unenterable from every real link while "
                "in-session shoppers complete orders, checkout-v1's pods "
                "are Ready, /healthz and direct in-cluster requests "
                "succeed, and the catalog route's trailing-slash prefix "
                "works exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-hostnames": Scenario(
        name="kubernetes-gateway-api-httproute-hostnames",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute hostnames are collapsed to the wildcard "
            "*.shop.example.com, which matches www and partner subdomains "
            "but not the apex shop.example.com that every real checkout "
            "link uses, so apex shoppers take a Gateway 404 while www "
            "checkout still works"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway API "
            "Gateway has always listed two exact hostnames, "
            "shop.example.com and www.shop.example.com, matching PathPrefix "
            "/checkout to checkout-v1. A platform routing-template cleanup "
            "replaces the list with the single wildcard *.shop.example.com, "
            "to cover www today and partner storefronts such as "
            "partner.shop.example.com tomorrow, on the assumption that a "
            "wildcard also covers the name it is wildcarded under. It does "
            "not: in Gateway API hostname matching a wildcard matches "
            "exactly one DNS label in place of the star, so "
            "*.shop.example.com matches www.shop.example.com and "
            "partner.shop.example.com, but not shop.example.com itself and "
            "not eu.partner.shop.example.com, where two labels stand in "
            "place of the star. The apex is the canonical storefront - the "
            "cart's checkout button, order-recovery emails, ad and search "
            "landing links and bookmarks all point at "
            "shop.example.com/checkout - so new shoppers take a 404 "
            "generated by the Gateway itself and never reach checkout, "
            "while the legacy www alias, which the runbook smoke test still "
            "starts from, checks out normally and completed-order "
            "dashboards look healthy even as checkout starts collapse. The "
            "catalog route carrying the same template is fine because it "
            "kept its exact hostname shop.example.com, so catalog loads on "
            "the apex and proves DNS, TLS and the Gateway listener are all "
            "working; the certificate covers both shop.example.com and "
            "*.shop.example.com, so apex shoppers do not even see a "
            "certificate error, only the Gateway's 404. Nothing rejects the "
            "checkout route: *.shop.example.com is a valid hostname value "
            "and it intersects the shared https listener, so the Gateway "
            "reports Programmed=True, the HTTPRoute reports Accepted=True "
            "and ResolvedRefs=True and is counted in AttachedRoutes behind "
            "a green dashboard. Everything downstream looks healthy in "
            "isolation: checkout-v1's pods are Ready, its Service has "
            "endpoints, /healthz answers in milliseconds, a direct "
            "in-cluster request to /checkout on the Service succeeds by "
            "bypassing hostname matching entirely, and checkout-v1 logs no "
            "error for the lost shoppers because the Gateway generates the "
            "404 itself. This is not "
            "kubernetes-gateway-api-httproute-path-match, where one "
            "spelling of the path fails on every hostname - here /checkout "
            "is correct and the Host alone excludes the request; it is not "
            "kubernetes-gateway-api-httproute-header-match, where an "
            "optional header narrows the sole rule - here no header is "
            "involved; and it is not "
            "kubernetes-gateway-api-httproute-filters, where a URLRewrite "
            "filter mangles a matched path and the backend 404s - here "
            "nothing is rewritten and no backend sees the apex request at "
            "all. The team must not move the canonical storefront to www "
            "and hope email, ad and bookmark links follow, redirect the "
            "apex to www in a way that masks the route's hostname list "
            "while partner and direct apex entry stay broken, drop "
            "hostnames entirely so the route claims /checkout on every "
            "hostname the shared listener serves, or bypass the Gateway for "
            "checkout; instead list shop.example.com explicitly alongside "
            "*.shop.example.com, so the apex and single-label subdomains "
            "match while two-label names still do not, contract-check in CI "
            "that every public HTTPRoute hostname is probed at the apex as "
            "well as under the wildcard and that no template collapses an "
            "exact hostname into a wildcard that excludes it, and alert on "
            "Gateway-generated 404s split by Host, with synthetics that "
            "enter checkout at shop.example.com exactly as the cart and "
            "email links do rather than only starting at www. The primary "
            "acks in 3m, on time against the standard policy's 5m window, "
            "then restores the explicit apex hostname while the impact "
            "grows from the wildcard-only route landing Accepted behind a "
            "green dashboard, to apex shoppers matching no hostname and "
            "taking Gateway 404s no backend logs, to checkout being "
            "unenterable from every real link while www checkout, pods, "
            "/healthz, direct-to-Service requests and the catalog route "
            "report healthy. The fix is only real once a probe in every "
            "region proves both halves - shop.example.com, "
            "www.shop.example.com and partner.shop.example.com all reach "
            "checkout-v1 at /checkout, while eu.partner.shop.example.com "
            "and an unrelated hostname still do not, the catalog route is "
            "unchanged and a direct request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=22,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - the apex
        # shop.example.com, www and partner subdomains all
        # reach checkout-v1, while eu.partner.shop.example.com
        # and unrelated hostnames still do not, catalog is
        # unchanged and direct checkout-v1 requests still
        # succeed - 6m in us-east, 8m in us-west and 12m in
        # eu-west, where the most Gateway listeners and
        # hostname variants must be sampled. The total is
        # 26m, 17m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 6, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
                "If www checkout works but shop.example.com/checkout 404s with "
                "nothing in checkout-v1's log, read the hostnames list: "
                "*.shop.example.com matches one label such as www, never the "
                "apex shop.example.com itself."
            ),
            (
                "Do not move the canonical storefront to www or drop hostnames "
                "entirely; list shop.example.com explicitly alongside "
                "*.shop.example.com so the apex and single-label subdomains "
                "match."
            ),
            (
                "Prove both halves per region - apex, www and partner "
                "subdomains reach checkout-v1, eu.partner.shop.example.com and "
                "unrelated hosts do not, and catalog is unchanged; eu-west is "
                "slowest."
            ),
        ),
        impact_stages=(
            (
                "Checkout's HTTPRoute hostnames are collapsed from "
                "shop.example.com and www.shop.example.com to the wildcard "
                "*.shop.example.com and report Accepted=True and "
                "ResolvedRefs=True behind a green dashboard"
            ),
            (
                "Because a wildcard matches exactly one DNS label, the apex "
                "shop.example.com that cart, email and ad links use matches no "
                "hostname and takes Gateway-generated 404s that no backend "
                "logs, while www and partner subdomains still work"
            ),
            (
                "Checkout is unenterable from every real link while www "
                "shoppers complete orders, checkout-v1's pods are Ready, "
                "/healthz and direct in-cluster requests succeed, and the "
                "catalog route's exact apex hostname works exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-parentrefs": Scenario(
        name="kubernetes-gateway-api-httproute-parentrefs",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute parentRefs drop namespace: "
            "gateway-system in a template cleanup, so the name "
            "shared-gw resolves in the checkout namespace where no "
            "Gateway exists, the route reports Accepted=False with "
            "NoMatchingParent, and every checkout request takes a "
            "Gateway 404 while catalog still works"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute lives in the checkout namespace and "
            "has always attached to the shared Kubernetes Gateway API "
            "Gateway with an explicit parentRef - group "
            "gateway.networking.k8s.io, kind Gateway, name shared-gw, "
            "namespace gateway-system - matching "
            "shop.example.com/checkout to checkout-v1. A platform "
            "routing-template cleanup strips fields it calls "
            "redundant defaults from every route and deletes the "
            "namespace from checkout's parentRef, on the assumption "
            "that a Gateway name is looked up cluster-wide, or at "
            "least in the namespace where Gateways live. Neither is "
            "true: a parentRef with no namespace defaults to the "
            "namespace of the route itself, so the reference now "
            "resolves to a Gateway named shared-gw in the checkout "
            "namespace, where no Gateway exists. The route therefore "
            "attaches to nothing: its status.parents entry reports "
            "Accepted=False with reason NoMatchingParent, the shared "
            "Gateway's AttachedRoutes count drops by one, and every "
            "shopper following the cart's checkout button, "
            "order-recovery emails, ad and search landing links or "
            "bookmarks to shop.example.com/checkout takes a 404 "
            "generated by the Gateway itself and never reaches "
            "checkout. The catalog route carrying the same template "
            "is fine because its parentRef kept namespace: "
            "gateway-system, so catalog loads normally and proves "
            "DNS, TLS, the Gateway listener and its allowedRoutes are "
            "all working; a second team whose route and Gateway "
            "genuinely share a namespace is also unaffected, which "
            "makes the cleanup look safe in the canary. Nothing "
            "rejects the manifest: a parentRef without a namespace is "
            "valid, so kubectl apply succeeds and GitOps reports "
            "Synced, while the Gateway itself stays Programmed=True. "
            "Everything downstream looks healthy in isolation: "
            "checkout-v1's pods are Ready, its Service has endpoints, "
            "/healthz answers in milliseconds, a direct in-cluster "
            "request to /checkout on the Service succeeds by "
            "bypassing the Gateway entirely, and checkout-v1 logs no "
            "error for the lost shoppers because the Gateway "
            "generates the 404 itself. This is not "
            "kubernetes-gateway-api-listener-allowedroutes, where the "
            "parent Gateway exists and is found but its listener "
            "refuses routes from the checkout namespace with "
            "NotAllowedByListeners - here the listener would accept "
            "checkout and the reference simply points at a Gateway "
            "that does not exist; it is not "
            "kubernetes-gateway-api-httproute-backendref, where the "
            "route is Accepted and only ResolvedRefs fails on a "
            "cross-namespace backend - here attachment itself fails "
            "before any rule or backend is considered; and it is not "
            "kubernetes-gateway-api-httproute-hostnames, where the "
            "route attaches and is Accepted but one Host matches "
            "nothing - here no hostname can match, because the route "
            "is not attached at all. The team must not create a "
            "second Gateway named shared-gw in the checkout namespace "
            "to make the reference resolve, move the HTTPRoute into "
            "gateway-system where the platform team owns the "
            "namespace and checkout loses control of its own route, "
            "widen the listener's allowedRoutes in the hope of being "
            "found, or bypass the Gateway for checkout; instead "
            "restore namespace: gateway-system on checkout's "
            "parentRef so the reference names the Gateway that "
            "actually exists, contract-check in CI that every "
            "parentRef whose Gateway lives outside the route's "
            "namespace spells the namespace out and that no template "
            "strips it as a default, and alert on HTTPRoutes "
            "reporting Accepted=False with NoMatchingParent and on "
            "AttachedRoutes dropping after a template change, with "
            "synthetics that enter checkout through the Gateway "
            "exactly as the cart and email links do. The primary acks "
            "in 4m, on time against the standard policy's 5m window, "
            "then restores the explicit namespace while the impact "
            "grows from the namespace-less parentRef landing Synced "
            "behind a green GitOps dashboard, to the route reporting "
            "NoMatchingParent and every checkout request taking "
            "Gateway 404s no backend logs, to checkout being "
            "unenterable from every real link while catalog, pods, "
            "/healthz and direct-to-Service requests report healthy. "
            "The fix is only real once a probe in every region proves "
            "both halves - the checkout HTTPRoute reports "
            "Accepted=True for the shared-gw parent in gateway-system "
            "and shop.example.com/checkout reaches checkout-v1 "
            "through the Gateway, while a probe route whose parentRef "
            "still omits the namespace still reports "
            "NoMatchingParent, no Gateway named shared-gw has "
            "appeared in the checkout namespace, the catalog route is "
            "unchanged and a direct request to checkout-v1 still "
            "succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=23,
        resolve_delay_min=5,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout is
        # Accepted for shared-gw in gateway-system and
        # reaches checkout-v1 through the Gateway, while a
        # namespace-less probe still reports
        # NoMatchingParent, no Gateway named shared-gw has
        # appeared in checkout, catalog is unchanged and
        # direct checkout-v1 requests still succeed - 5m in
        # us-east, 9m in us-west and 13m in eu-west, where
        # the most Gateway listeners and route namespaces
        # must be sampled. The total is 27m, 18m more than
        # the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 9, "eu-west": 13,
        },
        hints=(
            (
                "If every checkout request 404s at the Gateway and "
                "checkout-v1 logs nothing, read status.parents before "
                "the rules: Accepted=False with NoMatchingParent "
                "means the parentRef resolves to no Gateway at all."
            ),
            (
                "Do not create a shared-gw Gateway in checkout or "
                "move the route into gateway-system; restore "
                "namespace: gateway-system on the parentRef, because "
                "an omitted namespace defaults to the route's own "
                "namespace."
            ),
            (
                "Prove both halves per region - checkout is Accepted "
                "for shared-gw in gateway-system and reaches "
                "checkout-v1, a namespace-less probe still reports "
                "NoMatchingParent, no checkout-namespace Gateway "
                "exists and catalog is unchanged; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A template cleanup strips namespace: gateway-system "
                "from checkout's HTTPRoute parentRef as a redundant "
                "default and lands Synced behind a green GitOps "
                "dashboard, while the shared Gateway stays "
                "Programmed=True"
            ),
            (
                "Because an omitted parentRef namespace defaults to "
                "the route's own namespace, shared-gw resolves in "
                "checkout where no Gateway exists, the route reports "
                "Accepted=False with NoMatchingParent, AttachedRoutes "
                "drops and every checkout request takes "
                "Gateway-generated 404s that no backend logs"
            ),
            (
                "Checkout is unenterable from every real link while "
                "the catalog route, whose parentRef kept its "
                "namespace, loads normally and checkout-v1's pods are "
                "Ready, /healthz and direct in-cluster requests "
                "succeed exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-listener-hostname-intersection": Scenario(
        name="kubernetes-gateway-api-listener-hostname-intersection",
        service="checkout-gateway",
        title=(
            "The shared Gateway's https listener, which carried no "
            "hostname, is scoped to *.shop.example.com in a "
            "template cleanup, so its intersection with checkout's "
            "HTTPRoute hostnames keeps only www.shop.example.com "
            "and silently drops the apex shop.example.com every "
            "real link uses, while the route stays Accepted"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute on the shared Kubernetes Gateway "
            "API Gateway lists two exact hostnames, shop.example.com "
            "and www.shop.example.com, matching PathPrefix "
            "/checkout to checkout-v1, and the Gateway's https "
            "listener has always carried no hostname at all, so "
            "each route's own hostnames decide what it serves. A "
            "platform routing-template cleanup scopes the listener "
            "to the tenant by setting its hostname to "
            "*.shop.example.com, on the assumption that a wildcard "
            "covers the name it is wildcarded under and everything "
            "beneath it. It does not: a Gateway API wildcard "
            "matches exactly one DNS label in place of the star, "
            "and where both listener and route specify hostnames "
            "the route serves only their intersection. "
            "www.shop.example.com intersects *.shop.example.com, "
            "but the apex shop.example.com does not, so the "
            "route's effective hostnames shrink to www alone. "
            "Because at least one hostname still intersects, the "
            "route reports Accepted=True and stays counted in "
            "AttachedRoutes - a partial intersection is accepted, "
            "not refused - and the Gateway stays Programmed=True "
            "behind a green dashboard. The apex is the canonical "
            "storefront: the cart's checkout button, "
            "order-recovery emails, ad and search landing links "
            "and bookmarks all point at shop.example.com/checkout, "
            "so new shoppers take a 404 generated by the Gateway "
            "itself and never reach checkout, while the legacy www "
            "alias the runbook smoke test starts from checks out "
            "normally and completed-order dashboards look healthy "
            "even as checkout starts collapse. The catalog route "
            "carrying the same template is fine because its "
            "hostname catalog.shop.example.com intersects the "
            "scoped listener exactly, so catalog loads and proves "
            "DNS, TLS, the listener and its allowedRoutes are all "
            "working; the certificate covers apex and wildcard, "
            "so apex shoppers do not even see a certificate "
            "error, only the Gateway's 404. Everything downstream "
            "looks healthy in isolation: checkout-v1's pods are "
            "Ready, its Service has endpoints, /healthz answers in "
            "milliseconds, a direct in-cluster request to "
            "/checkout on the Service succeeds by bypassing "
            "hostname intersection entirely, and checkout-v1 logs "
            "no error for the lost shoppers because the Gateway "
            "generates the 404 itself. This is not "
            "kubernetes-gateway-api-httproute-hostnames, where the "
            "route's own hostname list was collapsed to a wildcard "
            "and the listener was innocent - here the route's "
            "list is untouched and correct, and the listener's "
            "new hostname is what cuts the intersection down; it "
            "is not kubernetes-gateway-api-httproute-parentrefs, "
            "where the route attaches to no Gateway at all and "
            "reports NoMatchingParent - here the route attaches "
            "and is Accepted, which is exactly why nobody is "
            "alerted; and it is not "
            "kubernetes-gateway-api-listener-allowedroutes, where "
            "the listener refuses routes from the checkout "
            "namespace with NotAllowedByListeners - here "
            "allowedRoutes happily admits checkout and only the "
            "hostname intersection is partial. The team must not "
            "move the canonical storefront to www and hope email, "
            "ad and bookmark links follow, drop the route's "
            "hostnames so it inherits the listener's "
            "*.shop.example.com and the apex still matches "
            "nothing, widen the listener to *.example.com, which "
            "would keep the apex and break www and catalog "
            "instead, set the listener hostname to the exact "
            "shop.example.com, which breaks www and catalog the "
            "same way, or bypass the Gateway for checkout; "
            "instead keep the scoped *.shop.example.com listener "
            "and add a second listener on the same port and "
            "protocol with hostname shop.example.com, so "
            "checkout's parentRef, which names no sectionName, "
            "attaches to both and the union of the intersections "
            "is the apex and www again while catalog keeps "
            "intersecting the wildcard listener, contract-check "
            "in CI that every public route hostname intersects "
            "at least one listener hostname on its parent "
            "Gateway and that no template scopes a listener "
            "without intersecting it against every attached "
            "route, and alert on Gateway-generated 404s split by "
            "Host, with synthetics that enter checkout at "
            "shop.example.com exactly as the cart and email links "
            "do rather than only starting at www. The primary "
            "acks in 3m, on time against the standard policy's 5m "
            "window, then adds the apex listener while the impact "
            "grows from the scoped listener landing Accepted "
            "behind a green dashboard, to apex shoppers falling "
            "out of the hostname intersection and taking Gateway "
            "404s no backend logs, to checkout being unenterable "
            "from every real link while www checkout, catalog, "
            "pods, /healthz and direct-to-Service requests report "
            "healthy. The fix is only real once a probe in every "
            "region proves both halves - shop.example.com and "
            "www.shop.example.com both reach checkout-v1 at "
            "/checkout and catalog.shop.example.com still reaches "
            "catalog, while eu.partner.shop.example.com and "
            "api.example.com still do not reach checkout, a probe "
            "route whose only hostname intersects no listener "
            "still reports NoMatchingListenerHostname, and a "
            "direct request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=24,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - the apex and www
        # both reach checkout-v1 again and catalog still
        # reaches catalog, while eu.partner.shop.example.com
        # and api.example.com still do not reach checkout and
        # a probe route intersecting no listener still reports
        # NoMatchingListenerHostname - 4m in us-east, 8m in
        # us-west and 12m in eu-west, where the most Gateway
        # listeners and hostname variants must be sampled. The
        # total is 24m, 15m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
                "If the apex 404s at the Gateway while www works "
                "and the route is Accepted, intersect the "
                "listener hostname with the route hostnames: a "
                "partial intersection is accepted and silently "
                "drops the hostnames that do not intersect."
            ),
            (
                "Do not widen the listener to *.example.com or "
                "pin it to the exact apex - either breaks www "
                "and catalog; keep *.shop.example.com and add a "
                "second listener with hostname shop.example.com "
                "so the intersections union back to apex and www."
            ),
            (
                "Prove both halves per region - apex and www "
                "reach checkout-v1 and catalog still loads, "
                "while eu.partner.shop.example.com and "
                "api.example.com still do not reach checkout and "
                "a non-intersecting probe still reports "
                "NoMatchingListenerHostname; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A template cleanup scopes the shared Gateway's "
                "hostname-less https listener to "
                "*.shop.example.com and lands Programmed behind a "
                "green dashboard, with checkout's route still "
                "Accepted because www still intersects"
            ),
            (
                "The hostname intersection keeps only "
                "www.shop.example.com and drops the apex "
                "shop.example.com, so every cart, email, ad and "
                "bookmark link takes Gateway-generated 404s that "
                "no backend logs while www checkout succeeds"
            ),
            (
                "Checkout is unenterable from every real link "
                "while the catalog route, whose hostname "
                "intersects the scoped listener exactly, loads "
                "normally and checkout-v1's pods are Ready, "
                "/healthz and direct in-cluster requests succeed "
                "exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-parentrefs-sectionname": Scenario(
        name="kubernetes-gateway-api-httproute-parentrefs-sectionname",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute pins its parentRef to the shared "
            "Gateway's https listener by sectionName, a platform "
            "template rename of that listener to websecure leaves "
            "the sectionName matching no listener, and checkout "
            "detaches with NoMatchingParent while routes naming no "
            "section keep working"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute in the checkout namespace "
            "attaches to the shared Kubernetes Gateway API Gateway "
            "shared-gw in gateway-system with an explicit parentRef "
            "- group gateway.networking.k8s.io, kind Gateway, name "
            "shared-gw, namespace gateway-system, sectionName https "
            "- deliberately pinning checkout to the TLS listener "
            "alone, so the Gateway's plain http listener only ever "
            "redirects shoppers to https and never serves the "
            "checkout itself. A platform routing-template "
            "standardisation renames the Gateway's listeners to the "
            "house style, https becoming websecure and http "
            "becoming web, and updates the routes the platform team "
            "owns, on the assumption that a listener name is a "
            "label other objects merely display. It is not: a "
            "parentRef sectionName selects a listener by name, and "
            "when no listener on the parent Gateway carries that "
            "name the route attaches to nothing - checkout's per- "
            "parent status flips to Accepted=False with reason "
            "NoMatchingParent even though shared-gw exists, is "
            "Programmed=True, and its websecure listener is "
            "healthy. Every shopper following the cart, email and "
            "ad links to shop.example.com/checkout takes a 404 "
            "generated by the Gateway itself, while the catalog "
            "route, whose parentRef names no sectionName and so "
            "attaches to every listener its hostname and "
            "allowedRoutes admit, keeps loading and proves DNS, "
            "TLS, the renamed listeners and allowedRoutes are all "
            "working. Everything downstream looks healthy in "
            "isolation: checkout-v1's pods are Ready, its Service "
            "has endpoints, /healthz answers in milliseconds, a "
            "direct in-cluster request to /checkout on the Service "
            "succeeds by bypassing parentRef attachment entirely, "
            "and checkout-v1 logs no error for the lost shoppers "
            "because the Gateway generates the 404 itself. This is "
            "not kubernetes-gateway-api-httproute-parentrefs, where "
            "the parentRef namespace was stripped and shared-gw "
            "resolved in the wrong namespace - here name and "
            "namespace are untouched and correct and only the "
            "sectionName is stale; it is not kubernetes-gateway- "
            "api-listener-allowedroutes, where the listener refuses "
            "routes from the checkout namespace - here "
            "allowedRoutes happily admits checkout and no listener "
            "is ever selected to refuse it; and it is not "
            "kubernetes-gateway-api-listener-hostname-intersection, "
            "where the route attaches and stays Accepted with a "
            "partial hostname intersection - here nothing attaches "
            "at all, which the Accepted=False status says plainly "
            "to anyone who reads the route instead of the Gateway "
            "dashboard. The team must not drop sectionName so "
            "checkout attaches to every listener, which would serve "
            "checkout over the plain http web listener and undo the "
            "TLS-only pin, rename the listener back to https and "
            "break the platform routes already migrated to "
            "websecure, add a second https listener duplicating "
            "websecure and split TLS and allowedRoutes policy "
            "across two names, or bypass the Gateway for checkout; "
            "instead update checkout's parentRef sectionName from "
            "https to websecure so the pin follows the rename, "
            "contract-check in CI that every sectionName in every "
            "parentRef names a listener that exists on its parent "
            "Gateway and that no listener rename lands without the "
            "routes pinned to it, and alert on any route parent "
            "reporting Accepted=False, with synthetics that enter "
            "checkout over https exactly as the cart and email "
            "links do and confirm the http listener still only "
            "redirects. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then updates the "
            "sectionName while the impact grows from the listener "
            "rename landing Programmed behind a green dashboard, to "
            "checkout detaching with NoMatchingParent and every "
            "real link taking Gateway 404s no backend logs, to "
            "checkout being unenterable while catalog, pods, "
            "/healthz and direct-to-Service requests report "
            "healthy. The fix is only real once a probe in every "
            "region proves both halves - https "
            "shop.example.com/checkout reaches checkout-v1 and "
            "catalog still loads, while http still only redirects "
            "and never serves checkout, a probe route still pinned "
            "to the stale https sectionName still reports "
            "NoMatchingParent, and a direct request to checkout-v1 "
            "still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=22,
        resolve_delay_min=5,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - https checkout
        # reaches checkout-v1 again and catalog still loads,
        # while http still only redirects and never serves
        # checkout and a probe pinned to the stale https
        # sectionName still reports NoMatchingParent - 5m in
        # us-east, 7m in us-west and 11m in eu-west, where
        # the most renamed listeners and pinned routes must
        # be sampled. The total is 23m, 14m more than the 9m
        # default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 7, "eu-west": 11,
        },
        hints=(
            (
                "If checkout 404s at the Gateway while catalog "
                "loads and the Gateway is Programmed, read the "
                "route's per-parent status: Accepted=False "
                "NoMatchingParent with a correct name and namespace "
                "means the parentRef sectionName names no listener "
                "on that Gateway."
            ),
            (
                "Do not drop sectionName to reattach - that pins "
                "checkout to every listener and serves it over "
                "plain http; update sectionName from https to "
                "websecure so the TLS-only pin follows the listener "
                "rename."
            ),
            (
                "Prove both halves per region - https checkout "
                "reaches checkout-v1 and catalog still loads, while "
                "http only redirects, a probe pinned to the stale "
                "https sectionName still reports NoMatchingParent, "
                "and direct-to-Service still succeeds; eu-west is "
                "slowest."
            ),
        ),
        impact_stages=(
            (
                "A template standardisation renames the shared "
                "Gateway's https listener to websecure and lands "
                "Programmed behind a green dashboard, while "
                "checkout's parentRef still pins sectionName https"
            ),
            (
                "Checkout's sectionName matches no listener, so the "
                "route detaches with Accepted=False "
                "NoMatchingParent and every cart, email and ad link "
                "takes Gateway-generated 404s that no backend logs "
                "while catalog keeps loading"
            ),
            (
                "Checkout is unenterable from every real link while "
                "the catalog route, naming no sectionName, loads "
                "normally and checkout-v1's pods are Ready, "
                "/healthz and direct in-cluster requests succeed "
                "exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-httproute-backendref-port": Scenario(
        name="kubernetes-gateway-api-httproute-backendref-port",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute backendRef is rewritten from the "
            "checkout-v1 Service port 80 to the container targetPort "
            "8080, so the Gateway finds no such Service port, reports "
            "ResolvedRefs=False BackendNotFound and answers 500 while "
            "pods and direct Service requests stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute in the checkout namespace attaches to "
            "the shared Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, matches shop.example.com/checkout, and "
            "sends it to a backendRef naming the checkout-v1 Service on "
            "port 80. That 80 is the Service port: the Service exposes "
            "port 80, named http, and forwards to targetPort 8080, "
            "where the checkout container actually listens, so the "
            "Gateway hands traffic to the Service and the Service does "
            "the last hop to the pod. A platform routing-template "
            "standardisation rewrites every backendRef port from the "
            "workload's containerPort, on the assumption that the port "
            "in a backendRef is where the application listens and that "
            "naming 8080 talks to checkout more directly. It is not: "
            "for a Service backendRef the port is required and is the "
            "Service port number, not the target port, and checkout-v1 "
            "exposes no Service port 8080. The route still attaches and "
            "reports Accepted=True, because parentRefs, hostnames and "
            "the listener are untouched, but its per-parent status "
            "flips to ResolvedRefs=False with reason BackendNotFound "
            "and the Gateway, having no resolvable backend for the "
            "matched rule, answers every shopper following the cart, "
            "email and ad links to shop.example.com/checkout with a 500 "
            "it generates itself. The catalog route carrying the same "
            "template is fine because the catalog Service happens to "
            "expose port 8080 straight through to targetPort 8080, so "
            "catalog keeps loading and proves DNS, TLS, the listener, "
            "allowedRoutes and the template rollout itself are all "
            "working, which is exactly why the canary looked safe. "
            "Everything downstream looks healthy in isolation: "
            "checkout-v1's pods are Ready, its Service has endpoints, "
            "/healthz answers in milliseconds, a direct in-cluster "
            "request to checkout-v1 on port 80 succeeds because the "
            "Service still forwards 80 to 8080, a request straight to a "
            "pod IP on 8080 succeeds too, and checkout-v1 logs no error "
            "for the lost shoppers because no request ever reaches it. "
            "This is not kubernetes-gateway-api-httproute-backendref, "
            "where the backendRef crossed into the payments namespace "
            "with no ReferenceGrant and ResolvedRefs failed with "
            "RefNotPermitted - here route and Service share the "
            "checkout namespace, no grant is needed, and the reference "
            "is permitted but names a port the Service does not expose; "
            "it is not kubernetes-gateway-api-httproute-parentrefs- "
            "sectionname, where the route attached to no listener and "
            "reported Accepted=False NoMatchingParent with Gateway 404s "
            "- here attachment succeeds, Accepted stays True, and only "
            "backend resolution fails, with 500s; and it is not "
            "kubernetes-gateway-api-httproute-weighted-backendrefs, "
            "where traffic split across backends by weight - here there "
            "is one backend and no weight to get wrong, only its port. "
            "The team must not add a second Service port 8080 just to "
            "match the wrong reference and cement the confusion between "
            "Service and container ports, renumber the Service port "
            "from 80 to 8080 and break every in-cluster client already "
            "calling checkout-v1 on 80, drop the backendRef port, which "
            "a Service backendRef requires, point the route at a pod IP "
            "or a hand-maintained alias to bypass Service resolution, "
            "or bypass the Gateway for checkout; instead restore the "
            "backendRef port from 8080 to 80 so it names the Service "
            "port again and let the Service keep forwarding to "
            "targetPort 8080, contract-check in CI that every "
            "backendRef port is a port its Service actually exposes and "
            "that no template derives it from containerPort or "
            "targetPort, and alert on any route parent reporting "
            "ResolvedRefs=False, with synthetics that enter checkout "
            "through the Gateway exactly as the cart and email links do "
            "rather than curling the Service or a pod. The primary acks "
            "in 3m, on time against the standard policy's 5m window, "
            "then restores the Service port while the impact grows from "
            "the template rewrite landing Accepted behind a green "
            "dashboard, to checkout reporting BackendNotFound and every "
            "real link taking Gateway 500s no backend logs, to checkout "
            "being unenterable while catalog, pods, /healthz and "
            "direct-to-Service and direct-to-pod requests report "
            "healthy. The fix is only real once a probe in every region "
            "proves both halves - https shop.example.com/checkout "
            "reaches checkout-v1 through the Gateway with "
            "ResolvedRefs=True and catalog still loads, while a probe "
            "route whose backendRef still names port 8080 still reports "
            "BackendNotFound, the checkout-v1 Service still exposes "
            "only port 80, and direct requests to the Service on 80 and "
            "to a pod on 8080 still succeed."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=21,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - https checkout
        # reaches checkout-v1 with ResolvedRefs=True and
        # catalog still loads, while a probe backendRef on
        # 8080 still reports BackendNotFound and the Service
        # still exposes only port 80 - 4m in us-east, 8m in
        # us-west and 10m in eu-west, where the most Gateway
        # routes and Service ports must be sampled. The total
        # is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 10,
        },
        hints=(
            (
                "If checkout 500s at the Gateway while catalog loads, the "
                "route is Accepted and direct-to-Service requests succeed, "
                "read the route's per-parent status: ResolvedRefs=False "
                "BackendNotFound means the backendRef names a Service port "
                "that does not exist - check it against the Service's "
                "ports, not the container's."
            ),
            (
                "Do not add a Service port 8080, renumber the Service, or "
                "drop the backendRef port to make the reference resolve; "
                "restore backendRef port 80, the Service port, and let the "
                "Service forward to targetPort 8080."
            ),
            (
                "Prove both halves per region - https checkout reaches "
                "checkout-v1 with ResolvedRefs=True and catalog still "
                "loads, while a probe backendRef on 8080 still reports "
                "BackendNotFound, the Service still exposes only port 80, "
                "and direct-to-Service and direct-to-pod still succeed; eu- "
                "west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A template standardisation rewrites checkout's backendRef "
                "port from the Service port 80 to the container targetPort "
                "8080 and lands Accepted behind a green dashboard, while "
                "catalog, whose Service exposes 8080, keeps loading"
            ),
            (
                "Checkout's backendRef names a Service port that does not "
                "exist, so the route reports ResolvedRefs=False "
                "BackendNotFound and every cart, email and ad link takes "
                "Gateway-generated 500s that no backend logs while catalog "
                "keeps loading"
            ),
            (
                "Checkout is unenterable from every real link while the "
                "catalog route loads normally and checkout-v1's pods are "
                "Ready, /healthz and direct requests to the Service on 80 "
                "and to a pod on 8080 succeed exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-gatewayclass-parametersref": Scenario(
        name="kubernetes-gateway-api-gatewayclass-parametersref",
        service="checkout-gateway",
        title=(
            "The shared Gateway's GatewayClass loses the namespace on "
            "its parametersRef to the gateway-system ConfigMap, so the "
            "cluster-scoped class points at no referent, is rejected "
            "Accepted=False InvalidParameters, and checkout's Gateway "
            "is never programmed while backends stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared Kubernetes "
            "Gateway API Gateway shared-gw in gateway-system, whose "
            "gatewayClassName is shop-shared. That GatewayClass is "
            "cluster-scoped and names the controller in controllerName, "
            "and because this implementation needs configuration of its "
            "own it also carries a parametersRef - group "", kind "
            "ConfigMap, name shared-gw-params, namespace gateway-system "
            "- pointing at the ConfigMap that holds the proxy replica "
            "count, access-log format and TLS policy the controller "
            "builds every Gateway of the class from. A platform GitOps "
            "template cleanup strips namespace from every *Ref it "
            "renders, on the assumption that a cluster-scoped object's "
            "references are cluster-scoped too and that any namespace "
            "on one is redundant decoration. For a parametersRef that "
            "is exactly backwards: the namespace is required when the "
            "referent is namespace-scoped and must be unset only when "
            "the referent is cluster-scoped, and a GatewayClass has no "
            "namespace of its own for an omitted one to default to, so "
            "the stripped reference names a ConfigMap in no namespace "
            "at all and the referent cannot be found. kubectl apply and "
            "GitOps both report success, because namespace is optional "
            "in the schema - it has to be, for cluster-scoped referents "
            "- but the controller rejects the class: shop-shared flips "
            "to Accepted=False with reason InvalidParameters, and a "
            "Gateway whose class is not accepted is not programmed. "
            "That lands in the same window as the scheduled proxy "
            "rollout, so as shared-gw's proxy pods cycle their "
            "replacements are never built from the parameters the "
            "controller can no longer read, the Gateway's Programmed "
            "condition goes False, its listeners stop serving, and "
            "every shopper following the cart, email and ad links to "
            "shop.example.com/checkout gets a connection failure at the "
            "Gateway address before any HTTPRoute is even consulted. "
            "The catalog Gateway keeps loading because its class, "
            "catalog-shared, references a cluster-scoped parameters "
            "object that correctly carries no namespace, so the same "
            "template left it untouched - which proves DNS, the "
            "controller itself and the template rollout are all "
            "working, and is exactly why the canary looked safe. "
            "Everything downstream looks healthy in isolation: "
            "checkout's HTTPRoute still reports Accepted=True and "
            "ResolvedRefs=True against a Gateway that is not serving, "
            "checkout-v1's pods are Ready, its Service has endpoints, "
            "/healthz answers in milliseconds, a direct in-cluster "
            "request to /checkout succeeds by bypassing the Gateway "
            "entirely, the ConfigMap shared-gw-params still exists "
            "untouched in gateway-system, and checkout-v1 logs no error "
            "for the lost shoppers because no request ever reaches it. "
            "This is not kubernetes-gateway-api-httproute-parentrefs, "
            "where a stripped parentRef namespace defaulted to the "
            "route's own namespace and the route detached from a "
            "healthy, Programmed Gateway with NoMatchingParent - here "
            "there is no default namespace to fall back to, the route "
            "is fine, and it is the class, and therefore the Gateway "
            "itself, that is rejected; it is not "
            "kubernetes-gateway-api-httproute-backendref, where the "
            "route's backendRef crossed namespaces without a "
            "ReferenceGrant and failed RefNotPermitted on an otherwise "
            "serving Gateway - here no route reference is involved and "
            "nothing is serving to answer 500; and it is not "
            "kubernetes-gateway-api-listener-allowedroutes, where a "
            "Programmed Gateway's listener refused checkout's routes - "
            "here no listener is ever programmed to refuse anything. "
            "The team must not delete the parametersRef so the class is "
            "accepted with implementation defaults and silently loses "
            "the replica count, log format and TLS policy the ConfigMap "
            "carried, move or copy the ConfigMap into checkout or "
            "another namespace to meet a guessed default, convert the "
            "parameters to a cluster-scoped object just to make the "
            "stripped template valid, point shared-gw at catalog-shared "
            "and inherit catalog's parameters, or bypass the Gateway "
            "for checkout; instead restore namespace gateway-system on "
            "the parametersRef so it names the ConfigMap again, "
            "contract-check in CI that every parametersRef to a "
            "namespace-scoped kind carries a namespace and every one to "
            "a cluster-scoped kind carries none, and that no template "
            "strips namespace from a *Ref without knowing the "
            "referent's scope, and alert on any GatewayClass reporting "
            "Accepted=False and any Gateway reporting Programmed=False, "
            "with synthetics that enter checkout through the Gateway "
            "exactly as the cart and email links do rather than curling "
            "the Service. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then restores the namespace "
            "while the impact grows from the template cleanup applying "
            "cleanly behind a green GitOps dashboard, to the class "
            "being rejected InvalidParameters and the cycling proxies "
            "never being reprogrammed, to checkout being unenterable "
            "while catalog, the route's status, pods, /healthz and "
            "direct-to-Service requests report healthy. The fix is only "
            "real once a probe in every region proves both halves - "
            "https shop.example.com/checkout reaches checkout-v1 "
            "through a Programmed shared-gw whose class reports "
            "Accepted=True and catalog still loads, while a probe "
            "GatewayClass whose parametersRef still omits the namespace "
            "still reports InvalidParameters, a probe naming the "
            "ConfigMap in the wrong namespace is still rejected, and a "
            "direct request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=23,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - https checkout
        # reaches checkout-v1 through a Programmed shared-gw
        # with the class Accepted=True and catalog still
        # loads, while a probe class whose parametersRef
        # still omits the namespace still reports
        # InvalidParameters - 5m in us-east, 8m in us-west
        # and 12m in eu-west, where the most GatewayClasses
        # and parameters objects must be sampled. The total
        # is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
                "If checkout cannot connect at the Gateway while "
                "catalog loads, the route still reports Accepted and "
                "direct-to-Service requests succeed, read the "
                "GatewayClass status before the route: Accepted=False "
                "InvalidParameters means the controller cannot resolve "
                "the class's parametersRef, so no Gateway of that class "
                "is programmed."
            ),
            (
                "Do not delete parametersRef to get the class accepted "
                "on defaults, and do not move the ConfigMap to a "
                "guessed namespace; a GatewayClass is cluster-scoped, "
                "so an omitted namespace defaults nowhere - restore "
                "namespace gateway-system on the reference to the "
                "namespace-scoped ConfigMap."
            ),
            (
                "Prove both halves per region - https checkout reaches "
                "checkout-v1 through a Programmed shared-gw with the "
                "class Accepted=True and catalog still loads, while a "
                "probe class omitting the namespace still reports "
                "InvalidParameters and direct-to-Service still "
                "succeeds; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A GitOps template cleanup strips namespace from every "
                "rendered *Ref and applies cleanly behind a green "
                "dashboard, while shop-shared's parametersRef now names "
                "its gateway-system ConfigMap in no namespace at all"
            ),
            (
                "The controller rejects shop-shared with Accepted=False "
                "InvalidParameters, so as shared-gw's proxy pods cycle "
                "on the scheduled rollout their replacements are never "
                "programmed and every cart, email and ad link fails to "
                "connect at the Gateway while catalog, on a "
                "cluster-scoped parameters object, keeps loading"
            ),
            (
                "Checkout is unenterable from every real link while the "
                "catalog Gateway loads normally, checkout's HTTPRoute "
                "still reports Accepted=True, and checkout-v1's pods "
                "are Ready, /healthz and direct in-cluster requests "
                "succeed exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-referencegrant-namespace": Scenario(
        name="kubernetes-gateway-api-referencegrant-namespace",
        service="checkout-gateway",
        title=(
            "Checkout's cross-namespace backendRef is refused "
            "RefNotPermitted because the ReferenceGrant that "
            "authorizes it was moved into the route's namespace "
            "instead of living in the backend Service's "
            "namespace, so the Gateway answers 500 while the "
            "grant, route and backend all look present and "
            "healthy"
        ),
        severity="critical",
        description=(
            "Checkout's HTTPRoute lives in the checkout "
            "namespace and attaches to the shared Kubernetes "
            "Gateway API Gateway shared-gw, but its backendRef "
            "crosses a namespace boundary to the checkout-v1 "
            "Service in shop-prod, where the shared checkout "
            "workload runs. A cross-namespace reference like "
            "that is only permitted when the target namespace "
            "opts in: a ReferenceGrant in shop-prod must allow "
            "HTTPRoutes from checkout to reference Services "
            "there (or checkout-v1 by name). That grant existed "
            "and checkout worked. A GitOps ownership cleanup "
            "then moves the grant into the checkout namespace "
            "so it sits beside the route it authorizes, on the "
            "assumption that a grant belongs with the object "
            "asking for access. It is exactly backwards: a "
            "ReferenceGrant is the target namespace's consent, "
            "so the controller only looks for it in shop-prod, "
            "and a grant in checkout consents to references "
            "into checkout, which nobody is making. The move "
            "applies cleanly, kubectl get referencegrant still "
            "shows the grant with the right from and to, the "
            "route still reports Accepted=True, but "
            "ResolvedRefs flips to False with reason "
            "RefNotPermitted and the Gateway answers every "
            "shopper following the cart, email and ad links to "
            "shop.example.com/checkout with a 500 it generates "
            "itself, before any request reaches checkout-v1. "
            "Catalog keeps loading because its route and "
            "backend Service share a namespace, so no grant is "
            "needed there at all, which proves DNS, TLS, the "
            "Gateway and its listeners are fine. Everything "
            "downstream looks healthy in isolation: "
            "checkout-v1's pods in shop-prod are Ready, its "
            "Service has endpoints, /healthz answers in "
            "milliseconds, a direct in-cluster request to the "
            "Service succeeds by bypassing reference "
            "permission entirely, and checkout-v1 logs no "
            "error for the lost shoppers because the Gateway "
            "generates the 500 itself. This is not "
            "kubernetes-gateway-api-httproute-backendref, "
            "where no ReferenceGrant existed anywhere; here "
            "the grant exists and reads correctly, it is just "
            "in the one namespace where it grants nothing, "
            "which is why the first checks keep passing. It "
            "is not kubernetes-gateway-api-httproute-"
            "parentrefs, where the route attached to no "
            "Gateway; here the route attaches and is Accepted "
            "and only its backend reference is refused. And "
            "it is not kubernetes-gateway-api-listener-"
            "allowedroutes, where the listener refused the "
            "route itself; here the listener admits the route "
            "and the refusal is at reference resolution. The "
            "team must not widen the grant in checkout, move "
            "the route into shop-prod to make the reference "
            "same-namespace, copy the Service into checkout, "
            "or grant every namespace access to every Service "
            "in shop-prod to make the error go away; instead "
            "put the ReferenceGrant back in shop-prod, scoped "
            "to HTTPRoutes from checkout referencing "
            "checkout-v1, delete the useless copy in checkout "
            "so the next reader is not misled, contract-check "
            "in CI that every cross-namespace backendRef has "
            "a matching ReferenceGrant in the target "
            "namespace, and alert on any HTTPRoute reporting "
            "ResolvedRefs=False, with synthetics that enter "
            "checkout through the Gateway exactly as the cart "
            "and email links do. The primary acks in 3m, on "
            "time against the standard policy's 5m window, "
            "then restores the grant while the impact grows "
            "from the cleanup applying cleanly with the grant "
            "visibly present, to ResolvedRefs=False "
            "RefNotPermitted and Gateway-generated 500s for "
            "every real checkout link, to checkout being "
            "unenterable while catalog, the route's Accepted "
            "condition, pods, /healthz and direct-to-Service "
            "requests report healthy. The fix is only real "
            "once a probe in every region proves both halves "
            "- https shop.example.com/checkout reaches "
            "checkout-v1 through the Gateway with "
            "ResolvedRefs=True and catalog still loads, while "
            "a probe route whose grant sits only in its own "
            "namespace still reports RefNotPermitted and a "
            "direct request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=20,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - https checkout
        # reaches checkout-v1 through the Gateway with
        # ResolvedRefs=True and catalog still loads, while a
        # probe route whose grant sits only in its own
        # namespace still reports RefNotPermitted - 4m in
        # us-east, 7m in us-west and 11m in eu-west, where
        # the most namespaces and grants must be sampled.
        # The total is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            (
                "If checkout takes Gateway-generated 500s while "
                "catalog loads and direct-to-Service requests "
                "succeed, read the route's ResolvedRefs "
                "condition before the backend: RefNotPermitted "
                "on a cross-namespace backendRef means the "
                "target namespace has not consented, whatever "
                "grants exist elsewhere."
            ),
            (
                "Do not widen or move the route to dodge the "
                "check; a ReferenceGrant is the target "
                "namespace's consent and only counts where "
                "the backend lives - put it back in shop-prod, "
                "scoped to HTTPRoutes from checkout "
                "referencing checkout-v1, and delete the copy "
                "in checkout."
            ),
            (
                "Prove both halves per region - https checkout "
                "reaches checkout-v1 through the Gateway with "
                "ResolvedRefs=True and catalog still loads, "
                "while a probe route whose grant sits only in "
                "its own namespace still reports "
                "RefNotPermitted; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A GitOps ownership cleanup moves the "
                "ReferenceGrant into the checkout namespace "
                "beside the route it authorizes and applies "
                "cleanly, with the grant still visible and "
                "reading correctly"
            ),
            (
                "The controller looks for consent only in "
                "shop-prod, finds none, and flips the route "
                "to ResolvedRefs=False RefNotPermitted, so "
                "every cart, email and ad link takes a "
                "Gateway-generated 500 while catalog, whose "
                "backend shares its route's namespace, keeps "
                "loading"
            ),
            (
                "Checkout is unenterable from every real link "
                "while catalog loads normally, the route "
                "still reports Accepted=True, and "
                "checkout-v1's pods are Ready, /healthz and "
                "direct in-cluster requests succeed exactly "
                "as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-gatewayclass-controllername": Scenario(
        name="kubernetes-gateway-api-gatewayclass-controllername",
        service="checkout-gateway",
        title=(
            "Checkout's Gateway is never programmed because its "
            "GatewayClass controllerName was renamed to a value "
            "no installed controller claims, so no controller "
            "reconciles the class or Gateway while routes, pods "
            "and the catalog Gateway all look healthy"
        ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, whose gatewayClassName is "
            "shop-shared. That GatewayClass is cluster-scoped "
            "and its spec.controllerName is "
            "shop.example.com/gateway-controller, the exact "
            "string the installed gateway controller was "
            "started with: controllerName is how a controller "
            "knows a GatewayClass is its to reconcile, and a "
            "controller only ever acts on classes naming "
            "itself. A platform naming standardisation then "
            "rewrites controllerName to "
            "platform.example.com/gateway-controller-v2, on "
            "the assumption that it is a descriptive label "
            "recording who owns the class, like an annotation, "
            "and that tidying it to the new platform domain "
            "is cosmetic. It is not a label, it is an "
            "address: no running controller claims the new "
            "value, so shop-shared is reconciled by nobody. "
            "kubectl apply and GitOps report success, because "
            "the new value is a perfectly valid "
            "domain-prefixed name, but the class stops "
            "reporting fresh status and shared-gw is never "
            "programmed again. That lands in the same window "
            "as the scheduled proxy rollout, so as "
            "shared-gw's proxy pods cycle their replacements "
            "are never built, Programmed goes False, its "
            "listeners stop serving, and every shopper "
            "following the cart, email and ad links to "
            "shop.example.com/checkout gets a connection "
            "failure at the Gateway address before any "
            "HTTPRoute is consulted. Catalog keeps loading "
            "because its class catalog-shared still names "
            "shop.example.com/gateway-controller, so the "
            "same controller keeps programming it, which "
            "proves DNS, TLS and the controller itself are "
            "working and is exactly why the canary looked "
            "safe. Everything downstream looks healthy in "
            "isolation: checkout's HTTPRoute still reports "
            "Accepted=True and ResolvedRefs=True against a "
            "Gateway that is not serving, checkout-v1's pods "
            "are Ready, its Service has endpoints, /healthz "
            "answers in milliseconds, a direct in-cluster "
            "request to /checkout succeeds by bypassing the "
            "Gateway entirely, and checkout-v1 logs no error "
            "for the lost shoppers because no request ever "
            "reaches it. This is not "
            "kubernetes-gateway-api-gatewayclass-"
            "parametersref, where the class named the right "
            "controller but its parametersRef named a "
            "ConfigMap in no namespace and the controller "
            "actively rejected it Accepted=False "
            "InvalidParameters; here the parameters are "
            "untouched and no controller rejects anything, "
            "because no controller considers the class its "
            "own, so the failure is silence rather than a "
            "rejection. It is not kubernetes-gateway-api-"
            "httproute-parentrefs, where the route detached "
            "from a healthy Programmed Gateway; here the "
            "route is fine and the Gateway itself is never "
            "programmed. And it is not "
            "kubernetes-gateway-api-listener-allowedroutes, "
            "where a Programmed listener refused checkout's "
            "routes; here no listener is ever programmed to "
            "refuse anything. The team must not rename the "
            "controller's own identity to match the typo and "
            "orphan every other class it serves, point "
            "shared-gw at catalog-shared and inherit "
            "catalog's parameters and limits, install a "
            "second controller claiming the new name just "
            "to make the rename true, or bypass the Gateway "
            "for checkout; instead restore controllerName "
            "to shop.example.com/gateway-controller so the "
            "installed controller claims the class again, "
            "contract-check in CI that every GatewayClass "
            "controllerName exactly matches a controller "
            "actually installed in the cluster and that no "
            "template rewrites it as a label, and alert on "
            "any Gateway reporting Programmed=False and any "
            "GatewayClass whose status stops updating, with "
            "synthetics that enter checkout through the "
            "Gateway exactly as the cart and email links do "
            "rather than curling the Service. The primary "
            "acks in 4m, on time against the standard "
            "policy's 5m window, then restores the "
            "controllerName while the impact grows from the "
            "rename applying cleanly behind a green GitOps "
            "dashboard, to the class being claimed by no "
            "controller and the cycling proxies never being "
            "reprogrammed, to checkout being unenterable "
            "while catalog, the route's status, pods, "
            "/healthz and direct-to-Service requests report "
            "healthy. The fix is only real once a probe in "
            "every region proves both halves - https "
            "shop.example.com/checkout reaches checkout-v1 "
            "through a Programmed shared-gw whose class "
            "reports Accepted=True and catalog still loads, "
            "while a probe GatewayClass naming "
            "platform.example.com/gateway-controller-v2 "
            "still gets no status from any controller and "
            "a direct request to checkout-v1 still "
            "succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=22,
        resolve_delay_min=7,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - https checkout
        # reaches checkout-v1 through a Programmed shared-gw
        # with the class Accepted=True and catalog still
        # loads, while a probe class naming the renamed
        # controllerName still gets no status - 5m in
        # us-east, 8m in us-west and 12m in eu-west, where
        # the most GatewayClasses must be sampled.
        # The total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
            (
                "If checkout fails to connect at the Gateway "
                "while catalog loads and direct-to-Service "
                "requests succeed, read the GatewayClass "
                "before the routes: a class whose status has "
                "stopped updating and a Gateway stuck "
                "Programmed=False mean no controller is "
                "reconciling them."
            ),
            (
                "Do not rename the controller or point "
                "shared-gw at catalog-shared; controllerName "
                "is an address, not a label - restore it to "
                "the exact string the installed controller "
                "claims, shop.example.com/gateway-controller."
            ),
            (
                "Prove both halves per region - https "
                "checkout reaches checkout-v1 through a "
                "Programmed shared-gw with the class "
                "Accepted=True and catalog still loads, "
                "while a probe class naming the renamed "
                "controllerName still gets no status; "
                "eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A naming standardisation rewrites "
                "shop-shared's controllerName to "
                "platform.example.com/gateway-controller-v2 "
                "and applies cleanly behind a green GitOps "
                "dashboard, as if it were a label"
            ),
            (
                "No installed controller claims the new "
                "controllerName, so the class is reconciled "
                "by nobody, its status stops updating, and "
                "as shared-gw's proxies cycle on the "
                "scheduled rollout their replacements are "
                "never programmed while catalog, whose class "
                "still names the real controller, keeps "
                "loading"
            ),
            (
                "Checkout is unenterable from every real "
                "link while catalog loads normally, "
                "checkout's HTTPRoute still reports "
                "Accepted=True, and checkout-v1's pods are "
                "Ready, /healthz and direct in-cluster "
                "requests succeed exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-gatewayclass-description": Scenario(
        name="kubernetes-gateway-api-gatewayclass-description",
        service="checkout-gateway",
        title=(
            "Checkout's GatewayClass is deleted by orphan "
            "cleanup after a template strips its description, "
            "whose keep marker the cleanup automation treated "
            "as load-bearing, so shared-gw is never "
            "programmed while routes, pods and catalog look "
            "healthy"
        ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, whose gatewayClassName is "
            "shop-shared. That GatewayClass is cluster-scoped, "
            "its spec.controllerName correctly names "
            "shop.example.com/gateway-controller, and its "
            "spec.description reads 'owner: platform; keep: "
            "shared checkout gateway'. In the Gateway API "
            "itself description is optional, human-readable "
            "text that no controller acts on, so a GitOps "
            "template cleanup strips it from every rendered "
            "GatewayClass on the assumption that free text "
            "cannot matter. To the Gateway API that is true; "
            "to the platform's own orphan-cleanup automation "
            "it is not. That automation, written to reclaim "
            "abandoned test GatewayClasses, deletes any class "
            "whose description carries no 'keep:' marker, "
            "and with the marker stripped shop-shared reads "
            "as abandoned and is deleted. shared-gw now "
            "names a GatewayClass that does not exist, so "
            "the controller cannot program it again; as its "
            "proxy pods cycle on the scheduled rollout their "
            "replacements are never built, Programmed goes "
            "False, its listeners stop serving, and every "
            "shopper following the cart, email and ad links "
            "to shop.example.com/checkout gets a connection "
            "failure at the Gateway address before any "
            "HTTPRoute is consulted. Catalog keeps loading "
            "because catalog-shared is rendered by a "
            "different template that kept its description "
            "and its keep marker, so cleanup left it alone "
            "and the same controller keeps programming it, "
            "which proves DNS, TLS and the controller itself "
            "are working and is exactly why the canary "
            "looked safe. Everything downstream looks "
            "healthy in isolation: checkout's HTTPRoute "
            "still reports Accepted=True and "
            "ResolvedRefs=True against a Gateway that is "
            "not serving, checkout-v1's pods are Ready, its "
            "Service has endpoints, /healthz answers in "
            "milliseconds, a direct in-cluster request to "
            "/checkout succeeds by bypassing the Gateway "
            "entirely, and checkout-v1 logs no error for "
            "the lost shoppers because no request ever "
            "reaches it. This is not "
            "kubernetes-gateway-api-gatewayclass-"
            "controllername, where the class still existed "
            "but named a controller nobody runs, so it was "
            "reconciled by nobody; here controllerName was "
            "always correct and the class itself is gone, "
            "deleted by the platform's own automation. It "
            "is not kubernetes-gateway-api-gatewayclass-"
            "parametersref, where the right controller "
            "actively rejected an existing class "
            "Accepted=False InvalidParameters; here there "
            "is no class left to reject. And it is not "
            "kubernetes-gateway-api-httproute-parentrefs, "
            "where the route detached from a healthy "
            "Programmed Gateway; here the route is fine "
            "and the Gateway itself is never programmed. "
            "The team must not point shared-gw at "
            "catalog-shared and inherit catalog's "
            "parameters and limits, recreate shop-shared "
            "with a different controllerName or without "
            "its parametersRef, re-add the description "
            "and call it fixed while cleanup still keys "
            "off free text, or bypass the Gateway for "
            "checkout; instead recreate shop-shared "
            "exactly as it was - same controllerName, "
            "same parametersRef, description with its "
            "keep marker restored - pause the orphan "
            "cleanup, move the keep signal out of "
            "description into an explicit label the "
            "cleanup checks and templates cannot strip "
            "as cosmetic, deny the cleanup identity "
            "delete on GatewayClasses it did not create, "
            "and alert on any GatewayClass deletion and "
            "any Gateway reporting Programmed=False, "
            "with synthetics that enter checkout through "
            "the Gateway exactly as the cart and email "
            "links do rather than curling the Service. "
            "The primary acks in 3m, on time against the "
            "standard policy's 5m window, then recreates "
            "the class while the impact grows from the "
            "description stripping cleanly behind a "
            "green GitOps dashboard, to cleanup deleting "
            "shop-shared and the cycling proxies never "
            "being reprogrammed, to checkout being "
            "unenterable while catalog, the route's "
            "status, pods, /healthz and direct-to-Service "
            "requests report healthy. The fix is only "
            "real once a probe in every region proves "
            "both halves - https shop.example.com/checkout "
            "reaches checkout-v1 through a Programmed "
            "shared-gw whose recreated class reports "
            "Accepted=True and catalog still loads, "
            "while a probe GatewayClass with no keep "
            "label is still flagged by a cleanup dry run "
            "and a direct request to checkout-v1 still "
            "succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=19,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - https checkout
        # reaches checkout-v1 through a Programmed shared-gw
        # with the recreated class Accepted=True and catalog
        # still loads, while a probe class with no keep
        # label is still flagged by a cleanup dry run - 4m
        # in us-east, 7m in us-west and 11m in eu-west,
        # where the most GatewayClasses must be sampled.
        # The total is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            (
                "If checkout fails to connect at the Gateway "
                "while catalog loads and direct-to-Service "
                "requests succeed, check whether the "
                "GatewayClass still exists before reading "
                "the routes: a missing class and a Gateway "
                "stuck Programmed=False mean there is "
                "nothing left for the controller to "
                "program from."
            ),
            (
                "Do not point shared-gw at catalog-shared; "
                "description is cosmetic to the Gateway "
                "API but the orphan cleanup keyed off its "
                "keep marker - recreate shop-shared "
                "exactly, pause cleanup, and move the "
                "keep signal into a label."
            ),
            (
                "Prove both halves per region - https "
                "checkout reaches checkout-v1 through a "
                "Programmed shared-gw with the recreated "
                "class Accepted=True and catalog still "
                "loads, while a probe class with no keep "
                "label is still flagged by a cleanup dry "
                "run; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A template cleanup strips shop-shared's "
                "description, keep marker and all, and "
                "applies cleanly behind a green GitOps "
                "dashboard, as if free text could not "
                "matter"
            ),
            (
                "The orphan-cleanup automation reads the "
                "missing keep marker as abandoned and "
                "deletes shop-shared, so shared-gw names "
                "a GatewayClass that does not exist and "
                "as its proxies cycle on the scheduled "
                "rollout their replacements are never "
                "programmed while catalog, whose class "
                "kept its marker, keeps loading"
            ),
            (
                "Checkout is unenterable from every real "
                "link while catalog loads normally, "
                "checkout's HTTPRoute still reports "
                "Accepted=True, and checkout-v1's pods are "
                "Ready, /healthz and direct in-cluster "
                "requests succeed exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-gateway-listeners-tls": Scenario(
        name="kubernetes-gateway-api-gateway-listeners-tls",
        service="checkout-gateway",
        title=(
            "Checkout's https listener names its TLS Secret "
            "in a dedicated secrets namespace with no "
            "ReferenceGrant permitting the cross-namespace "
            "certificateRef, so the listener is never "
            "programmed and every handshake fails while the "
            "route, pods and catalog look healthy"
        ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system. Its https listener on port 443 "
            "for shop.example.com sets tls.mode Terminate "
            "and one certificateRef naming the Secret "
            "shop-tls, which used to live beside the "
            "Gateway in gateway-system. A secrets-hardening "
            "change moves shop-tls into a dedicated "
            "secrets-system namespace, where only the "
            "platform team holds write access, and updates "
            "the certificateRef to carry namespace "
            "secrets-system on the assumption that naming "
            "the namespace is all a cross-namespace "
            "reference needs. It is not: a Secret is "
            "namespace-scoped, and a Gateway may only "
            "reference one in another namespace when a "
            "ReferenceGrant in that target namespace "
            "permits Gateways from gateway-system to "
            "reference Secrets there. No grant was created, "
            "because the change looked like a pure move. "
            "Apply and GitOps report success - the ref is "
            "well-formed and the Secret exists - but the "
            "controller reports the listener "
            "ResolvedRefs=False with reason RefNotPermitted "
            "and never programs it: with no certificate it "
            "is allowed to read, there is nothing to "
            "terminate TLS with, so every shopper following "
            "the cart, email and ad links to "
            "https://shop.example.com/checkout fails the "
            "TLS handshake at the Gateway before any "
            "HTTPRoute is consulted, while the plain-http "
            "listener still answers and redirects them to "
            "the broken https one. Catalog keeps loading "
            "because its certificate Secret stayed in "
            "gateway-system beside its Gateway, where no "
            "grant is needed, which proves DNS, the "
            "controller and the GatewayClass are all "
            "working and is exactly why the canary looked "
            "safe. Everything downstream looks healthy in "
            "isolation: shop-shared reports Accepted=True, "
            "checkout's HTTPRoute still reports "
            "Accepted=True and ResolvedRefs=True against a "
            "listener that is not serving, shop-tls exists "
            "with a valid, unexpired certificate for "
            "shop.example.com, checkout-v1's pods are "
            "Ready, its Service has endpoints, /healthz "
            "answers in milliseconds, a direct in-cluster "
            "request to /checkout succeeds by bypassing "
            "the Gateway entirely, and checkout-v1 logs no "
            "error for the lost shoppers because no "
            "request ever reaches it. This is not "
            "kubernetes-gateway-api-referencegrant-"
            "namespace, where a grant authorizing a "
            "cross-namespace backendRef was moved into "
            "the route's namespace and a serving Gateway "
            "answered 500s; here no grant exists anywhere, "
            "the reference is the listener's own "
            "certificate, and nothing is serving to "
            "answer at all. It is not "
            "kubernetes-gateway-api-httproute-backendref, "
            "where the route's backend could not be "
            "resolved; here the route resolves fine and "
            "the failure is one layer earlier, at the "
            "handshake. And it is not "
            "kubernetes-gateway-api-tlsroute, where a "
            "programmed Passthrough listener closed "
            "connections whose SNI matched no route; here "
            "the Terminate listener is never programmed. "
            "The team must not copy shop-tls back into "
            "gateway-system and abandon the hardening, "
            "grant every namespace access to every Secret "
            "in secrets-system to make the error go away, "
            "switch the listener to Passthrough so the "
            "Gateway needs no certificate and checkout-v1 "
            "suddenly has to terminate TLS itself, or "
            "bypass the Gateway for checkout; instead "
            "create a ReferenceGrant in secrets-system "
            "scoped to Gateways from gateway-system "
            "referencing the shop-tls Secret, "
            "contract-check in CI that every "
            "cross-namespace certificateRef has a matching "
            "grant in the Secret's namespace, and alert "
            "on any listener reporting ResolvedRefs=False "
            "or Programmed=False, with synthetics that "
            "complete a real TLS handshake for "
            "shop.example.com through the Gateway exactly "
            "as the cart and email links do rather than "
            "curling the Service. The primary acks in 4m, "
            "on time against the standard policy's 5m "
            "window, then adds the grant while the impact "
            "grows from the Secret move applying cleanly "
            "behind a green GitOps dashboard, to the "
            "listener going unprogrammed and handshakes "
            "failing, to checkout being unenterable while "
            "catalog, the route's status, the certificate "
            "itself, pods, /healthz and direct-to-Service "
            "requests report healthy. The fix is only "
            "real once a probe in every region proves "
            "both halves - https shop.example.com/checkout "
            "completes its handshake with the shop-tls "
            "certificate presented by shared-gw, reaches "
            "checkout-v1 and catalog still loads, while a "
            "probe Gateway in another namespace naming "
            "shop-tls with no grant of its own still "
            "reports RefNotPermitted and a direct request "
            "to checkout-v1 still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=21,
        resolve_delay_min=7,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - the handshake
        # for shop.example.com completes with the shop-tls
        # certificate and checkout reaches checkout-v1
        # while a probe Gateway in another namespace is
        # still refused the Secret - 5m in us-east, 7m in
        # us-west and 12m in eu-west, where the most
        # Gateways and Secrets must be sampled. The total
        # is 24m, 15m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 7, "eu-west": 12,
        },
        hints=(
            (
                "If checkout fails the TLS handshake at "
                "the Gateway while catalog loads and "
                "direct-to-Service requests succeed, read "
                "the listener status before the routes: "
                "ResolvedRefs=False RefNotPermitted on "
                "the https listener means the controller "
                "may not read the certificate Secret it "
                "names."
            ),
            (
                "Do not copy the Secret back or grant "
                "everyone access; naming the namespace "
                "on a certificateRef is not permission - "
                "add a ReferenceGrant in the Secret's "
                "namespace scoped to Gateways from "
                "gateway-system referencing shop-tls."
            ),
            (
                "Prove both halves per region - the "
                "handshake for shop.example.com "
                "completes with the shop-tls certificate "
                "and checkout reaches checkout-v1 while "
                "a probe Gateway in another namespace "
                "is still RefNotPermitted; eu-west is "
                "slowest."
            ),
        ),
        impact_stages=(
            (
                "A secrets-hardening change moves "
                "shop-tls into secrets-system, updates "
                "the https listener's certificateRef to "
                "name that namespace, and applies "
                "cleanly behind a green GitOps "
                "dashboard, as if naming a namespace "
                "were permission to read across it"
            ),
            (
                "With no ReferenceGrant in "
                "secrets-system, the controller reports "
                "the https listener ResolvedRefs=False "
                "RefNotPermitted and never programs it, "
                "so handshakes for shop.example.com "
                "fail at the Gateway while catalog, "
                "whose certificate stayed beside its "
                "Gateway, keeps loading"
            ),
            (
                "Checkout is unenterable from every "
                "real link while catalog loads "
                "normally, checkout's HTTPRoute still "
                "reports Accepted=True, the certificate "
                "itself is valid, and checkout-v1's "
                "pods are Ready, /healthz and direct "
                "in-cluster requests succeed exactly "
                "as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-gateway-listeners-allowedroutes-kinds": Scenario(
        name="kubernetes-gateway-api-gateway-listeners-allowedroutes-kinds",
        service="checkout-gateway",
        title=(
            "Checkout's https listener gets an "
            "explicit allowedRoutes.kinds allowlist "
            "naming only GRPCRoute, copied from the "
            "gRPC listener template, so the checkout "
            "HTTPRoute is NotAllowedByListeners and "
            "every shopper answers 404 at a "
            "Programmed Gateway while catalog, pods "
            "and direct requests stay healthy"
            ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the "
            "shared Kubernetes Gateway API Gateway "
            "shared-gw in gateway-system. Its https "
            "listener on port 443 for "
            "shop.example.com terminates TLS and sets "
            "allowedRoutes namespaces to a selector "
            "for gateway-access=shared, which the "
            "checkout namespace carries, and it "
            "originally left allowedRoutes.kinds "
            "unset, so the listener took the default "
            "for an HTTPS listener and admitted "
            "HTTPRoutes. A platform template "
            "standardisation makes every listener's "
            "allowedRoutes explicit and copies the "
            "kinds block from the internal gRPC "
            "listener, setting kinds to a single "
            "entry, GRPCRoute, on the assumption that "
            "naming the kinds a platform supports is "
            "documentation and that HTTP traffic is "
            "obviously still welcome on an https "
            "listener. It is not documentation: "
            "allowedRoutes.kinds is an allowlist, and "
            "a route whose kind is not listed may not "
            "attach to that listener at all, whatever "
            "its namespace, hostname or parentRefs "
            "say. Apply and GitOps report success, "
            "the Gateway stays Programmed=True, TLS "
            "still terminates, and the internal "
            "pricing GRPCRoute attaches and serves, "
            "but checkout's HTTPRoute flips to "
            "Accepted=False with reason "
            "NotAllowedByListeners, the listener's "
            "AttachedRoutes drops to zero for HTTP, "
            "and every shopper following the cart, "
            "email and ad links to "
            "https://shop.example.com/checkout gets a "
            "404 the Gateway generates itself because "
            "no HTTPRoute is attached to answer. "
            "Catalog keeps loading because its "
            "listener's kinds block correctly lists "
            "HTTPRoute, which proves DNS, TLS, the "
            "GatewayClass and the controller are all "
            "working and is exactly why the template "
            "canary looked safe. Everything "
            "downstream looks healthy in isolation: "
            "checkout-v1's pods are Ready, its "
            "Service has endpoints, /healthz answers "
            "in milliseconds, the route's backendRef "
            "still reports ResolvedRefs=True, a "
            "direct in-cluster request to /checkout "
            "succeeds by bypassing the Gateway "
            "entirely, and checkout-v1 logs no error "
            "for the lost shoppers because no request "
            "ever reaches it. This is not "
            "kubernetes-gateway-api-listener-allowedroutes, "
            "where the namespaces selector refused "
            "the route because the label sat on the "
            "Deployment instead of the namespace; "
            "here the namespace is admitted and the "
            "route's kind is not. It is not "
            "kubernetes-gateway-api-httproute-parentrefs-sectionname, "
            "where the route named a listener section "
            "that did not exist; here it names the "
            "right listener and that listener refuses "
            "its kind. And it is not "
            "kubernetes-gateway-api-gateway-listeners-tls, "
            "where the listener was never programmed "
            "and handshakes failed; here the listener "
            "serves, TLS completes, and the Gateway "
            "answers 404. The team must not delete "
            "allowedRoutes entirely to make the error "
            "go away, widen namespaces to From All, "
            "move checkout onto the catalog listener, "
            "or convert checkout to a GRPCRoute; "
            "instead list HTTPRoute in the https "
            "listener's allowedRoutes.kinds alongside "
            "GRPCRoute if gRPC really shares it, "
            "contract-check in CI that every "
            "listener's kinds admit the route kinds "
            "its parentRefs expect, and alert on any "
            "route reporting Accepted=False "
            "NotAllowedByListeners or a listener's "
            "AttachedRoutes dropping to zero, with "
            "synthetics that request "
            "shop.example.com/checkout through the "
            "Gateway exactly as the cart and email "
            "links do rather than curling the "
            "Service. The primary acks in 3m, on time "
            "against the standard policy's 5m window, "
            "then restores HTTPRoute to the kinds "
            "allowlist while the impact grows from "
            "the template applying cleanly behind a "
            "green GitOps dashboard, to the HTTPRoute "
            "detaching and AttachedRoutes falling to "
            "zero, to checkout answering 404 to every "
            "real link while catalog, the pricing "
            "GRPCRoute, pods, /healthz and "
            "direct-to-Service requests report "
            "healthy. The fix is only real once a "
            "probe in every region proves both halves "
            "- https shop.example.com/checkout "
            "reaches checkout-v1 with the HTTPRoute "
            "Accepted=True and catalog still loads, "
            "while a probe route of a kind the "
            "listener still does not list, such as a "
            "TCPRoute, is still NotAllowedByListeners "
            "and a direct request to checkout-v1 "
            "still succeeds."
            ),
        ack_delay_min=(3,),
        mitigate_delay_min=20,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with the HTTPRoute Accepted while a
        # probe route of an unlisted kind is still refused
        # NotAllowedByListeners - 4m in us-east, 8m in
        # us-west and 11m in eu-west, where the most
        # listeners and route kinds must be sampled. The
        # total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 11,
        },
        hints=(
                (
                    "If checkout answers 404 at a "
                    "Programmed Gateway while TLS "
                    "completes, catalog loads and "
                    "direct-to-Service requests succeed, "
                    "read the route's parent status "
                    "before the backend: Accepted=False "
                    "NotAllowedByListeners with "
                    "AttachedRoutes at zero means the "
                    "listener refused the route itself."
                ),
                (
                    "Do not delete allowedRoutes or widen "
                    "namespaces to From All; check "
                    "allowedRoutes.kinds - it is an "
                    "allowlist, and an https listener "
                    "listing only GRPCRoute admits no "
                    "HTTPRoute however correct its "
                    "namespace selector is."
                ),
                (
                    "Prove both halves per region - "
                    "shop.example.com/checkout reaches "
                    "checkout-v1 with the HTTPRoute "
                    "Accepted=True while a probe route of "
                    "an unlisted kind is still "
                    "NotAllowedByListeners; eu-west is "
                    "slowest."
                ),
        ),
        impact_stages=(
                (
                    "A template standardisation copies "
                    "the gRPC listener's "
                    "allowedRoutes.kinds block onto "
                    "checkout's https listener, listing "
                    "only GRPCRoute, and applies cleanly "
                    "behind a green GitOps dashboard, as "
                    "if naming kinds were documentation"
                ),
                (
                    "With HTTPRoute absent from the kinds "
                    "allowlist, checkout's HTTPRoute "
                    "flips to Accepted=False "
                    "NotAllowedByListeners, the "
                    "listener's AttachedRoutes for HTTP "
                    "drops to zero, and the Programmed "
                    "Gateway starts answering 404 itself "
                    "while the pricing GRPCRoute keeps "
                    "serving"
                ),
                (
                    "Checkout answers 404 to every cart, "
                    "email and ad link while catalog "
                    "loads normally, TLS terminates, "
                    "checkout-v1's pods are Ready, "
                    "/healthz and direct in-cluster "
                    "requests succeed exactly as intended"
                ),
        ),
    ),
    "kubernetes-gateway-api-httproute-backendref-namespace": Scenario(
        name="kubernetes-gateway-api-httproute-backendref-namespace",
        service="checkout-gateway",
        title=(
            "A template standardisation makes checkout's backendRef "
            "explicit and sets its namespace to gateway-system, the "
            "Gateway's namespace, so the route looks for the "
            "checkout-v1 Service where none exists, reports "
            "ResolvedRefs=False BackendNotFound and answers 500 while "
            "the real Service in checkout, its pods and direct requests "
            "stay healthy"
            ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared Kubernetes "
            "Gateway API Gateway shared-gw in gateway-system. Its "
            "HTTPRoute lives in the checkout namespace, attaches to "
            "shared-gw through parentRefs, matches "
            "shop.example.com/checkout, and originally named its "
            "backend with a backendRef carrying only the name "
            "checkout-v1 and port 8080. With namespace unset, a "
            "backendRef defaults to the namespace of the route itself, "
            "so it resolved to the checkout-v1 Service beside the route "
            "in checkout and checkout worked. A platform template "
            "standardisation then makes every backendRef fully explicit "
            "and fills the namespace field from the parent Gateway, "
            "setting namespace gateway-system on the assumption that a "
            "reference is resolved relative to the Gateway that will "
            "use it. It is not: the default is the route's namespace, "
            "and an explicit namespace replaces that default outright, "
            "so the route now looks for a Service named checkout-v1 in "
            "gateway-system. No such Service exists there, and naming a "
            "namespace also makes this a cross-namespace reference that "
            "would need a ReferenceGrant in gateway-system even if one "
            "did. Apply and GitOps report success because "
            "gateway-system is a real namespace and the reference is "
            "well formed, the Gateway stays Programmed=True, TLS "
            "terminates and the route still reports Accepted=True, but "
            "ResolvedRefs flips to False with reason BackendNotFound, "
            "the data plane has no backend for the matched path, and "
            "every shopper following the cart, email and ad links to "
            "https://shop.example.com/checkout gets a 500 the Gateway "
            "generates itself. Catalog keeps loading because its "
            "template pass filled in its own route namespace correctly, "
            "which proves DNS, TLS, the GatewayClass and the controller "
            "are all working and is exactly why the template canary "
            "looked safe. Everything downstream looks healthy in "
            "isolation: checkout-v1's pods in checkout are Ready, its "
            "Service has endpoints, /healthz answers in milliseconds, a "
            "direct in-cluster request to checkout-v1.checkout.svc "
            "succeeds by bypassing the Gateway entirely, and "
            "checkout-v1 logs no error for the lost shoppers because no "
            "request ever reaches it. This is not "
            "kubernetes-gateway-api-httproute-backendref, where the "
            "backendRef named the right namespace and a missing "
            "ReferenceGrant made it RefNotPermitted; here the named "
            "namespace is simply the wrong place and the Service is not "
            "there to permit. It is not "
            "kubernetes-gateway-api-referencegrant-namespace, where the "
            "grant sat in the route's namespace instead of the "
            "backend's; here no grant can fix a reference pointing at a "
            "namespace with no such Service. And it is not "
            "kubernetes-gateway-api-httproute-backendref-port, where "
            "the right Service was named on a port it does not serve; "
            "here name and port are right and only the namespace is "
            "wrong. The team must not create a checkout-v1 Service in "
            "gateway-system to satisfy the reference, copy the route "
            "into gateway-system, add a ReferenceGrant there, or point "
            "the backendRef at a hand-maintained ClusterIP or "
            "ExternalName alias to bypass reference resolution; instead "
            "drop the namespace field so the backendRef defaults to the "
            "route's checkout namespace again, or set it explicitly to "
            "checkout, contract-check in CI that every backendRef "
            "resolves to a Service that exists in the namespace it "
            "names (or the route's namespace when unset) and that any "
            "genuinely cross-namespace reference has a matching "
            "ReferenceGrant in the target namespace, and alert on any "
            "route reporting ResolvedRefs=False, with synthetics that "
            "request shop.example.com/checkout through the Gateway "
            "exactly as the cart and email links do rather than curling "
            "the Service. The primary acks in 4m, on time against the "
            "standard policy's 5m window, then removes the wrong "
            "namespace while the impact grows from the template "
            "applying cleanly behind a green GitOps dashboard, to "
            "ResolvedRefs=False BackendNotFound and Gateway-generated "
            "500s, to checkout answering 500 to every real link while "
            "catalog, the route's Accepted condition, pods, /healthz "
            "and direct-to-Service requests report healthy. The fix is "
            "only real once a probe in every region proves both halves "
            "- https shop.example.com/checkout reaches checkout-v1 "
            "through the Gateway with ResolvedRefs=True and catalog "
            "still loads, while a probe route whose backendRef names a "
            "namespace with no such Service still reports "
            "BackendNotFound and a direct request to "
            "checkout-v1.checkout.svc still succeeds."
            ),
        ack_delay_min=(4,),
        mitigate_delay_min=20,
        resolve_delay_min=7,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with ResolvedRefs=True while a probe
        # backendRef naming a namespace with no such Service
        # still reports BackendNotFound - 4m in us-east, 9m
        # in us-west and 11m in eu-west, where the most
        # routes and namespaces must be sampled. The total
        # is 24m, 15m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 9, "eu-west": 11,
        },
        hints=(
                (
                    "If checkout answers 500 at a Programmed Gateway "
                    "while the route is Accepted=True, catalog loads "
                    "and direct-to-Service requests succeed, read "
                    "ResolvedRefs before the backend: BackendNotFound "
                    "means the backendRef resolved to a namespace where "
                    "that Service does not exist."
                ),
                (
                    "Do not create the Service in gateway-system or add "
                    "a ReferenceGrant there; check backendRef.namespace "
                    "- unset defaults to the route's namespace, not the "
                    "Gateway's, and an explicit gateway-system replaces "
                    "that default outright."
                ),
                (
                    "Prove both halves per region - "
                    "shop.example.com/checkout reaches checkout-v1 with "
                    "ResolvedRefs=True while a probe backendRef naming "
                    "a namespace with no such Service still reports "
                    "BackendNotFound; eu-west is slowest."
                ),
        ),
        impact_stages=(
                (
                    "A template standardisation makes checkout's "
                    "backendRef explicit and fills its namespace from "
                    "the parent Gateway, setting gateway-system, and "
                    "applies cleanly behind a green GitOps dashboard, "
                    "as if references resolved relative to the Gateway"
                ),
                (
                    "With the explicit namespace replacing the "
                    "route-namespace default, the route looks for "
                    "checkout-v1 in gateway-system, finds no such "
                    "Service, flips to ResolvedRefs=False "
                    "BackendNotFound, and the Programmed Gateway starts "
                    "answering 500 itself while catalog keeps serving"
                ),
                (
                    "Checkout answers 500 to every cart, email and ad "
                    "link while catalog loads normally, the route stays "
                    "Accepted=True, checkout-v1's pods are Ready, "
                    "/healthz and direct in-cluster requests succeed "
                    "exactly as intended"
                ),
        ),
    ),
    "kubernetes-gateway-api-gateway-listeners-allowedroutes-namespaces": Scenario(
        name="kubernetes-gateway-api-gateway-listeners-allowedroutes-namespaces",
        service="checkout-gateway",
        title=(
            "Checkout's https listener gets "
            "allowedRoutes.namespaces.from set to Same, copied from "
            "the internal admin listener, so only routes in "
            "gateway-system may attach and the checkout HTTPRoute "
            "in the checkout namespace is NotAllowedByListeners and "
            "every shopper answers 404 at a Programmed Gateway "
            "while catalog, pods and direct requests stay healthy"
            ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system. Its https listener on port 443 for "
            "shop.example.com terminates TLS, lists HTTPRoute in "
            "allowedRoutes.kinds, and originally set "
            "allowedRoutes.namespaces to from Selector with a "
            "selector matching gateway-access=shared, which the "
            "checkout namespace carries, so checkout's HTTPRoute in "
            "the checkout namespace attached through its parentRefs "
            "and checkout worked. A platform template "
            "standardisation then makes every listener's "
            "allowedRoutes explicit from one hardened baseline and "
            "copies the namespaces block from the internal admin "
            "listener, whose routes live beside the Gateway in "
            "gateway-system, setting namespaces.from to Same on the "
            "assumption that Same is the safe default and means "
            "routes from the same platform. It means neither: from "
            "Same admits only routes in the Gateway's own "
            "namespace, gateway-system, and it replaces the "
            "selector outright, so the gateway-access=shared label "
            "on checkout stops mattering because there is no "
            "selector left to match it. Apply and GitOps report "
            "success because Same is a valid value and the admin "
            "routes it was copied from keep attaching, the Gateway "
            "stays Programmed=True and TLS still terminates, but "
            "checkout's HTTPRoute flips to Accepted=False with "
            "reason NotAllowedByListeners, the listener's "
            "AttachedRoutes drops to zero, and every shopper "
            "following the cart, email and ad links to "
            "https://shop.example.com/checkout gets a 404 the "
            "Gateway generates itself because no route from "
            "checkout is attached to answer. Catalog keeps loading "
            "because its listener kept the Selector namespaces "
            "block, which proves DNS, TLS, the GatewayClass and the "
            "controller are all working and is exactly why the "
            "template canary looked safe. Everything downstream "
            "looks healthy in isolation: checkout-v1's pods are "
            "Ready, its Service has endpoints, /healthz answers in "
            "milliseconds, the route's backendRef still reports "
            "ResolvedRefs=True, a direct in-cluster request to "
            "/checkout succeeds by bypassing the Gateway entirely, "
            "and checkout-v1 logs no error for the lost shoppers "
            "because no request ever reaches it. This is not "
            "kubernetes-gateway-api-listener-allowedroutes, where "
            "the namespaces selector was right and the "
            "gateway-access=shared label sat on the Deployment "
            "instead of the Namespace; here the label is on the "
            "Namespace and the from value itself excludes every "
            "namespace but the Gateway's. It is not "
            "kubernetes-gateway-api-gateway-listeners-allowedroutes-kinds, "
            "where the namespace was admitted and the route's kind "
            "was not listed; here HTTPRoute is listed and the "
            "route's namespace is refused. And it is not "
            "kubernetes-gateway-api-httproute-parentrefs, where the "
            "route's parentRef named no Gateway at all; here "
            "parentRefs name shared-gw correctly and the listener "
            "refuses the attachment. The team must not set "
            "namespaces.from to All and let every namespace attach "
            "routes to the shared listener, move checkout's "
            "HTTPRoute into gateway-system, move the Gateway into "
            "checkout, or relabel namespaces in the hope a selector "
            "that no longer exists will match; instead restore "
            "namespaces.from Selector with the "
            "gateway-access=shared selector on the https listener, "
            "contract-check in CI that every listener's "
            "allowedRoutes.namespaces admits the namespaces whose "
            "routes name it in parentRefs, and alert on any route "
            "reporting Accepted=False NotAllowedByListeners or a "
            "listener's AttachedRoutes dropping to zero, with "
            "synthetics that request shop.example.com/checkout "
            "through the Gateway exactly as the cart and email "
            "links do rather than curling the Service. The primary "
            "acks in 3m, on time against the standard policy's 5m "
            "window, then restores the Selector namespaces block "
            "while the impact grows from the template applying "
            "cleanly behind a green GitOps dashboard, to the "
            "HTTPRoute detaching and AttachedRoutes falling to "
            "zero, to checkout answering 404 to every real link "
            "while catalog, the admin routes, pods, /healthz and "
            "direct-to-Service requests report healthy. The fix is "
            "only real once a probe in every region proves both "
            "halves - https shop.example.com/checkout reaches "
            "checkout-v1 with the HTTPRoute Accepted=True and "
            "catalog still loads, while a probe route from a "
            "namespace without the gateway-access=shared label is "
            "still NotAllowedByListeners and a direct request to "
            "checkout-v1 still succeeds."
            ),
        ack_delay_min=(3,),
        mitigate_delay_min=21,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with the HTTPRoute Accepted while a
        # probe route from an unlabelled namespace is still
        # refused NotAllowedByListeners - 5m in us-east, 8m
        # in us-west and 12m in eu-west, where the most
        # listeners and namespaces must be sampled. The
        # total is 25m, 16m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 12,
        },
        hints=(
                (
                    "If checkout answers 404 at a Programmed Gateway while "
                    "TLS completes, catalog loads and direct-to-Service "
                    "requests succeed, read the route's parent status "
                    "before the backend: Accepted=False "
                    "NotAllowedByListeners with AttachedRoutes at zero "
                    "means the listener refused the route itself."
                ),
                (
                    "Do not set namespaces.from to All or move the route "
                    "into gateway-system; check allowedRoutes.namespaces - "
                    "from Same admits only routes in the Gateway's own "
                    "namespace and replaces the selector, so checkout's "
                    "gateway-access=shared label cannot help."
                ),
                (
                    "Prove both halves per region - "
                    "shop.example.com/checkout reaches checkout-v1 with the "
                    "HTTPRoute Accepted=True while a probe route from an "
                    "unlabelled namespace is still NotAllowedByListeners; "
                    "eu-west is slowest."
                ),
        ),
        impact_stages=(
                (
                    "A template standardisation copies the internal admin "
                    "listener's allowedRoutes.namespaces block onto "
                    "checkout's https listener, setting from Same, and "
                    "applies cleanly behind a green GitOps dashboard, as if "
                    "Same were the safe default"
                ),
                (
                    "With Same admitting only routes in gateway-system and "
                    "the gateway-access=shared selector gone, checkout's "
                    "HTTPRoute flips to Accepted=False "
                    "NotAllowedByListeners, the listener's AttachedRoutes "
                    "drops to zero, and the Programmed Gateway starts "
                    "answering 404 itself while catalog and the admin "
                    "routes keep serving"
                ),
                (
                    "Checkout answers 404 to every cart, email and ad link "
                    "while catalog loads normally, TLS terminates, "
                    "checkout-v1's pods are Ready, /healthz and direct "
                    "in-cluster requests succeed exactly as intended"
                ),
        ),
    ),
    "kubernetes-gateway-api-httproute-parentrefs-port": Scenario(
        name="kubernetes-gateway-api-httproute-parentrefs-port",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute parentRef gets port 8080 filled "
            "in from the backend Service, but shared-gw has no "
            "listener on 8080, so the route detaches with "
            "NoMatchingParent and every shopper answers 404 at a "
            "Programmed Gateway while catalog, pods and direct "
            "requests stay healthy"
            ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, whose https listener serves "
            "shop.example.com on port 443 and whose http listener "
            "on port 80 only redirects to it. Checkout's HTTPRoute "
            "in the checkout namespace originally named shared-gw "
            "in gateway-system in its parentRefs with no port, so "
            "it attached to the https listener and checkout "
            "worked. A platform template standardisation then "
            "makes every parentRef fully explicit and fills the "
            "port field from the route's backend, setting port "
            "8080 - the port checkout-v1's pods and Service "
            "actually serve - on the assumption that a parentRef "
            "port names where traffic is ultimately delivered. It "
            "does not: a parentRef port selects a listener on the "
            "parent Gateway, and a route carrying one attaches "
            "only to listeners on that port. Shared-gw has no "
            "listener on 8080, so no listener matches however "
            "correct the Gateway name, namespace, sectionName, "
            "hostname and allowedRoutes all are. Apply and GitOps "
            "report success because 8080 is a valid port number "
            "and a real port elsewhere in the request path, the "
            "Gateway stays Programmed=True and TLS still "
            "terminates on 443, but checkout's HTTPRoute flips to "
            "Accepted=False with reason NoMatchingParent, the "
            "https listener's AttachedRoutes drops to zero, and "
            "every shopper following the cart, email and ad links "
            "to https://shop.example.com/checkout gets a 404 the "
            "Gateway generates itself because no checkout route "
            "is attached to answer. Catalog keeps loading because "
            "its parentRef port was filled in as 443, the port of "
            "the listener it attaches to, which proves DNS, TLS, "
            "the GatewayClass and the controller are all working "
            "and is exactly why the template canary looked safe. "
            "Everything downstream looks healthy in isolation: "
            "checkout-v1's pods are Ready and listening on 8080, "
            "its Service has endpoints, /healthz answers in "
            "milliseconds, the route's backendRef still reports "
            "ResolvedRefs=True, a direct in-cluster request to "
            "checkout-v1 on 8080 succeeds by bypassing the Gateway "
            "entirely, and checkout-v1 logs no error for the lost "
            "shoppers because no request ever reaches it. This is "
            "not kubernetes-gateway-api-httproute-parentrefs, "
            "where the parentRef namespace was stripped and "
            "shared-gw resolved in the route's own namespace; "
            "here the namespace is gateway-system and only the "
            "port matches no listener. It is not "
            "kubernetes-gateway-api-httproute-parentrefs-sectionname, "
            "where the listeners were renamed under a stale "
            "sectionName pin; here the https listener keeps its "
            "name and the numeric port pin is what misses. And it "
            "is not kubernetes-gateway-api-httproute-backendref-port, "
            "where the route attached and its backendRef named a "
            "port the Service does not serve, answering 500 with "
            "ResolvedRefs=False; here attachment itself fails and "
            "the Gateway answers 404. The team must not add a "
            "listener on 8080 to the shared Gateway, move "
            "checkout-v1 onto port 443, or drop the namespace or "
            "sectionName in the hope of widening the match; "
            "instead set the parentRef port to 443, the https "
            "listener's port (or drop the port field), "
            "contract-check in CI that every parentRef port "
            "matches a listener port on the Gateway it names, and "
            "alert on any route reporting Accepted=False "
            "NoMatchingParent or a listener's AttachedRoutes "
            "dropping to zero, with synthetics that request "
            "shop.example.com/checkout through the Gateway exactly "
            "as the cart and email links do rather than curling "
            "the Service on 8080. The primary acks in 4m, on time "
            "against the standard policy's 5m window, then "
            "corrects the parentRef port while the impact grows "
            "from the template applying cleanly behind a green "
            "GitOps dashboard, to the HTTPRoute detaching and "
            "AttachedRoutes falling to zero, to checkout answering "
            "404 to every real link while catalog, pods, /healthz "
            "and direct-to-Service requests on 8080 report "
            "healthy. The fix is only real once a probe in every "
            "region proves both halves - https "
            "shop.example.com/checkout reaches checkout-v1 with "
            "the HTTPRoute Accepted=True on the 443 listener and "
            "catalog still loads, while a probe route whose "
            "parentRef still carries port 8080 still reports "
            "NoMatchingParent, no 8080 listener has appeared on "
            "shared-gw and a direct request to checkout-v1 on "
            "8080 still succeeds."
            ),
        ack_delay_min=(4,),
        mitigate_delay_min=19,
        resolve_delay_min=7,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with the HTTPRoute Accepted on the 443
        # listener while a probe route still pinned to port
        # 8080 is still NoMatchingParent and no 8080 listener
        # exists - 4m in us-east, 7m in us-west and 12m in
        # eu-west, where the most Gateway listeners and route
        # parentRefs must be sampled. The total is 23m, 14m
        # more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 12,
        },
        hints=(
                (
                    "If checkout answers 404 at a Programmed Gateway "
                    "while TLS completes, catalog loads and direct "
                    "requests to checkout-v1 on 8080 succeed, read the "
                    "route's parent status before the backend: "
                    "Accepted=False NoMatchingParent with "
                    "AttachedRoutes at zero means no listener matched "
                    "the parentRef itself."
                ),
                (
                    "Do not add an 8080 listener or move checkout-v1; "
                    "check the parentRef port - it selects a listener "
                    "on the parent Gateway, not the backend Service "
                    "port, and shared-gw listens on 443 and 80, so a "
                    "port of 8080 matches nothing."
                ),
                (
                    "Prove both halves per region - "
                    "shop.example.com/checkout reaches checkout-v1 with "
                    "the HTTPRoute Accepted=True on the 443 listener "
                    "while a probe route pinned to port 8080 still "
                    "reports NoMatchingParent; eu-west is slowest."
                ),
        ),
        impact_stages=(
                (
                    "A template standardisation fills checkout's "
                    "HTTPRoute parentRef port in from the backend "
                    "Service, setting 8080, and applies cleanly behind "
                    "a green GitOps dashboard, as if the parentRef "
                    "port named where traffic is delivered"
                ),
                (
                    "Because a parentRef port selects a listener on "
                    "the parent Gateway and shared-gw has no listener "
                    "on 8080, checkout's HTTPRoute flips to "
                    "Accepted=False NoMatchingParent, the https "
                    "listener's AttachedRoutes drops to zero, and the "
                    "Programmed Gateway starts answering 404 itself "
                    "while catalog keeps serving"
                ),
                (
                    "Checkout answers 404 to every cart, email and ad "
                    "link while catalog loads normally, TLS "
                    "terminates, checkout-v1's pods are Ready on 8080, "
                    "/healthz and direct in-cluster requests succeed "
                    "exactly as intended"
                ),
        ),
    ),
    "kubernetes-gateway-api-httproute-parentrefs-group": Scenario(
        name="kubernetes-gateway-api-httproute-parentrefs-group",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute parentRef gets group "
            "networking.k8s.io copied from the old Ingress "
            "manifests, but no Gateway kind exists in that "
            "group, so the route detaches with "
            "NoMatchingParent and every shopper answers 404 "
            "at a Programmed Gateway while catalog, pods and "
            "direct requests stay healthy"
            ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, whose https listener serves "
            "shop.example.com on port 443. Checkout's "
            "HTTPRoute in the checkout namespace originally "
            "named shared-gw in gateway-system in its "
            "parentRefs with group and kind left unset, so "
            "they took their defaults - group "
            "gateway.networking.k8s.io and kind Gateway - "
            "and checkout attached and worked. A platform "
            "template standardisation then makes every "
            "parentRef fully explicit and fills the group "
            "field from the Ingress manifests checkout "
            "migrated from, setting networking.k8s.io, on "
            "the assumption that the Gateway lives in the "
            "same API group as the Ingress it replaced. It "
            "does not: a parentRef group and kind together "
            "name the type of the parent resource, and there "
            "is no Gateway kind in networking.k8s.io, so the "
            "reference resolves to a type that does not "
            "exist however correct the name shared-gw, the "
            "namespace gateway-system, the sectionName "
            "https and the port 443 all are. Apply and "
            "GitOps report success because networking.k8s.io "
            "is a real API group and a familiar one, the "
            "Gateway stays Programmed=True and TLS still "
            "terminates on 443, but checkout's HTTPRoute "
            "flips to Accepted=False with reason "
            "NoMatchingParent, the https listener's "
            "AttachedRoutes drops to zero, and every shopper "
            "following the cart, email and ad links to "
            "https://shop.example.com/checkout gets a 404 "
            "the Gateway generates itself because no "
            "checkout route is attached to answer. Catalog "
            "keeps loading because its parentRef group was "
            "left unset and still defaults to "
            "gateway.networking.k8s.io, which proves DNS, "
            "TLS, the GatewayClass and the controller are "
            "all working and is exactly why the template "
            "canary looked safe. Everything downstream "
            "looks healthy in isolation: checkout-v1's pods "
            "are Ready, its Service has endpoints, /healthz "
            "answers in milliseconds, the route's "
            "backendRef still reports ResolvedRefs=True, a "
            "direct in-cluster request to checkout-v1 "
            "succeeds by bypassing the Gateway entirely, "
            "and checkout-v1 logs no error for the lost "
            "shoppers because no request ever reaches it. "
            "This is not "
            "kubernetes-gateway-api-httproute-parentrefs, "
            "where the parentRef namespace was stripped and "
            "shared-gw resolved in the route's own "
            "namespace; here the namespace is gateway-system "
            "and only the group names a type that does not "
            "exist. It is not "
            "kubernetes-gateway-api-httproute-parentrefs-"
            "port, where the parentRef port was filled in "
            "as 8080 and matched no listener; here the port "
            "is 443 and the group is what misses. And it is "
            "not kubernetes-gateway-api-httproute-"
            "backendref-namespace, where the route attached "
            "and its backendRef named the wrong namespace, "
            "answering 500 with ResolvedRefs=False; here "
            "attachment itself fails and the Gateway answers "
            "404. The team must not try to create a Gateway "
            "in networking.k8s.io, rename shared-gw, or drop "
            "the namespace, sectionName or port in the hope "
            "of widening the match; instead set the "
            "parentRef group to gateway.networking.k8s.io "
            "(or drop group and kind and let them default), "
            "contract-check in CI that every parentRef "
            "group and kind pair names a real parent type, "
            "and alert on any route reporting "
            "Accepted=False NoMatchingParent or a listener's "
            "AttachedRoutes dropping to zero, with "
            "synthetics that request "
            "shop.example.com/checkout through the Gateway "
            "exactly as the cart and email links do rather "
            "than curling the Service. The primary acks in "
            "3m, on time against the standard policy's 5m "
            "window, then corrects the parentRef group "
            "while the impact grows from the template "
            "applying cleanly behind a green GitOps "
            "dashboard, to the HTTPRoute detaching and "
            "AttachedRoutes falling to zero, to checkout "
            "answering 404 to every real link while "
            "catalog, pods, /healthz and direct-to-Service "
            "requests report healthy. The fix is only real "
            "once a probe in every region proves both "
            "halves - https shop.example.com/checkout "
            "reaches checkout-v1 with the HTTPRoute "
            "Accepted=True on the https listener and "
            "catalog still loads, while a probe route whose "
            "parentRef still carries group "
            "networking.k8s.io still reports "
            "NoMatchingParent and a direct request to "
            "checkout-v1 still succeeds."
            ),
        ack_delay_min=(3,),
        mitigate_delay_min=18,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with the HTTPRoute Accepted on the https
        # listener while a probe route still carrying group
        # networking.k8s.io is still NoMatchingParent - 5m in
        # us-east, 8m in us-west and 11m in eu-west, where the
        # most Gateway listeners and route parentRefs must be
        # sampled. The total is 24m, 15m more than the 9m
        # default.
        verify_delay_min_by_region={
            "us-east": 5, "us-west": 8, "eu-west": 11,
        },
        hints=(
                (
                    "If checkout answers 404 at a Programmed "
                    "Gateway while TLS completes, catalog loads "
                    "and direct requests to checkout-v1 "
                    "succeed, read the route's parent status "
                    "before the backend: Accepted=False "
                    "NoMatchingParent with AttachedRoutes at "
                    "zero means the parentRef itself matched "
                    "no parent."
                ),
                (
                    "Check the parentRef group and kind as a "
                    "pair - they name the parent type, and "
                    "there is no Gateway kind in "
                    "networking.k8s.io, the old Ingress group; "
                    "the Gateway type lives in "
                    "gateway.networking.k8s.io, which is also "
                    "the default when group is left unset."
                ),
                (
                    "Prove both halves per region - "
                    "shop.example.com/checkout reaches "
                    "checkout-v1 with the HTTPRoute "
                    "Accepted=True on the https listener while "
                    "a probe route still carrying group "
                    "networking.k8s.io still reports "
                    "NoMatchingParent; eu-west is slowest."
                ),
        ),
        impact_stages=(
                (
                    "A template standardisation fills "
                    "checkout's HTTPRoute parentRef group in "
                    "from the old Ingress manifests, setting "
                    "networking.k8s.io, and applies cleanly "
                    "behind a green GitOps dashboard, as if "
                    "the Gateway lived in the same API group "
                    "as the Ingress it replaced"
                ),
                (
                    "Because a parentRef group and kind name "
                    "the parent type and no Gateway kind "
                    "exists in networking.k8s.io, checkout's "
                    "HTTPRoute flips to Accepted=False "
                    "NoMatchingParent, the https listener's "
                    "AttachedRoutes drops to zero, and the "
                    "Programmed Gateway starts answering 404 "
                    "itself while catalog keeps serving"
                ),
                (
                    "Checkout answers 404 to every cart, "
                    "email and ad link while catalog loads "
                    "normally, TLS terminates, checkout-v1's "
                    "pods are Ready, /healthz and direct "
                    "in-cluster requests succeed exactly as "
                    "intended"
                ),
        ),
    ),
    "kubernetes-gateway-api-httproute-parentrefs-kind": Scenario(
        name="kubernetes-gateway-api-httproute-parentrefs-kind",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute parentRef gets kind "
            "GatewayClass copied from shared-gw's "
            "gatewayClassName, but a GatewayClass is the "
            "cluster-scoped template a Gateway is built "
            "from, not a parent with listeners, so the "
            "route detaches with NoMatchingParent and "
            "every shopper answers 404 at a Programmed "
            "Gateway while catalog, pods and direct "
            "requests stay healthy"
            ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, whose https listener serves "
            "shop.example.com on port 443 and whose "
            "spec.gatewayClassName names the GatewayClass "
            "the platform team provisions it from. "
            "Checkout's HTTPRoute in the checkout "
            "namespace originally named shared-gw in "
            "gateway-system in its parentRefs with group "
            "and kind left unset, so they took their "
            "defaults - group gateway.networking.k8s.io "
            "and kind Gateway - and checkout attached and "
            "worked. A platform template standardisation "
            "then makes every parentRef fully explicit "
            "and fills the kind field from the Gateway "
            "manifest it renders beside the route, "
            "copying the only other kind-shaped value in "
            "that manifest and setting kind GatewayClass, "
            "on the assumption that the parent is "
            "identified by the class of Gateway it is. It "
            "is not: a parentRef group and kind together "
            "name the type of the parent resource itself, "
            "and a GatewayClass is the cluster-scoped "
            "template a Gateway is instantiated from - it "
            "has no listeners, no addresses and no "
            "namespace to resolve shared-gw in, and no "
            "GatewayClass named shared-gw exists anyway, "
            "however correct the name, the namespace "
            "gateway-system, the sectionName https, the "
            "port 443 and the group "
            "gateway.networking.k8s.io all are. Apply and "
            "GitOps report success because GatewayClass "
            "is a real kind in the right API group and "
            "the value came from a manifest that applies "
            "cleanly, the Gateway stays Programmed=True, "
            "its GatewayClass still reports Accepted=True "
            "and TLS still terminates on 443, but "
            "checkout's HTTPRoute flips to Accepted=False "
            "with reason NoMatchingParent, the https "
            "listener's AttachedRoutes drops to zero, and "
            "every shopper following the cart, email and "
            "ad links to "
            "https://shop.example.com/checkout gets a 404 "
            "the Gateway generates itself because no "
            "checkout route is attached to answer. "
            "Catalog keeps loading because its parentRef "
            "kind was left unset and still defaults to "
            "Gateway, which proves DNS, TLS, the "
            "GatewayClass and the controller are all "
            "working and is exactly why the template "
            "canary looked safe. Everything downstream "
            "looks healthy in isolation: checkout-v1's "
            "pods are Ready, its Service has endpoints, "
            "/healthz answers in milliseconds, the "
            "route's backendRef still reports "
            "ResolvedRefs=True, a direct in-cluster "
            "request to checkout-v1 succeeds by bypassing "
            "the Gateway entirely, and checkout-v1 logs "
            "no error for the lost shoppers because no "
            "request ever reaches it. This is not "
            "kubernetes-gateway-api-httproute-parentrefs-group, "
            "where the group was filled in as "
            "networking.k8s.io and no Gateway kind exists "
            "there; here the group is "
            "gateway.networking.k8s.io and only the kind "
            "names the template instead of the Gateway. "
            "It is not "
            "kubernetes-gateway-api-httproute-parentrefs-port, "
            "where the parentRef port was filled in as "
            "8080 and matched no listener; here the port "
            "is 443 and the kind is what misses. And it "
            "is not "
            "kubernetes-gateway-api-httproute-backendref-namespace, "
            "where the route attached and its backendRef "
            "named the wrong namespace, answering 500 "
            "with ResolvedRefs=False; here attachment "
            "itself fails and the Gateway answers 404. "
            "The team must not create a GatewayClass "
            "named shared-gw, rename the Gateway after "
            "its class, or drop the namespace, "
            "sectionName or port in the hope of widening "
            "the match; instead set the parentRef kind to "
            "Gateway (or drop group and kind and let them "
            "default), contract-check in CI that every "
            "parentRef group and kind pair names a real "
            "parent type with listeners, and alert on any "
            "route reporting Accepted=False "
            "NoMatchingParent or a listener's "
            "AttachedRoutes dropping to zero, with "
            "synthetics that request "
            "shop.example.com/checkout through the "
            "Gateway exactly as the cart and email links "
            "do rather than curling the Service. The "
            "primary acks in 4m, on time against the "
            "standard policy's 5m window, then corrects "
            "the parentRef kind while the impact grows "
            "from the template applying cleanly behind a "
            "green GitOps dashboard, to the HTTPRoute "
            "detaching and AttachedRoutes falling to "
            "zero, to checkout answering 404 to every "
            "real link while catalog, pods, /healthz and "
            "direct-to-Service requests report healthy. "
            "The fix is only real once a probe in every "
            "region proves both halves - https "
            "shop.example.com/checkout reaches "
            "checkout-v1 with the HTTPRoute Accepted=True "
            "on the https listener and catalog still "
            "loads, while a probe route whose parentRef "
            "still carries kind GatewayClass still "
            "reports NoMatchingParent and a direct "
            "request to checkout-v1 still succeeds."
            ),
        ack_delay_min=(4,),
        mitigate_delay_min=19,
        resolve_delay_min=6,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with the HTTPRoute Accepted on the https
        # listener while a probe route still carrying kind
        # GatewayClass is still NoMatchingParent - 4m in
        # us-east, 7m in us-west and 10m in eu-west, where the
        # most Gateway listeners and route parentRefs must be
        # sampled. The total is 21m, 12m more than the 9m
        # default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 10,
        },
        hints=(
                (
                    "If checkout answers 404 at a Programmed "
                    "Gateway while TLS completes, catalog loads "
                    "and direct requests to checkout-v1 succeed, "
                    "read the route's parent status before the "
                    "backend: Accepted=False NoMatchingParent "
                    "with AttachedRoutes at zero means the "
                    "parentRef itself matched no parent."
                ),
                (
                    "Check the parentRef group and kind as a pair "
                    "- they name the parent type itself, and kind "
                    "GatewayClass names the cluster-scoped "
                    "template shared-gw was built from, which has "
                    "no listeners; the parent kind is Gateway, "
                    "which is also the default when kind is left "
                    "unset."
                ),
                (
                    "Prove both halves per region - "
                    "shop.example.com/checkout reaches "
                    "checkout-v1 with the HTTPRoute Accepted=True "
                    "on the https listener while a probe route "
                    "still carrying kind GatewayClass still "
                    "reports NoMatchingParent; eu-west is "
                    "slowest."
                ),
        ),
        impact_stages=(
                (
                    "A template standardisation fills checkout's "
                    "HTTPRoute parentRef kind in from shared-gw's "
                    "gatewayClassName, setting GatewayClass, and "
                    "applies cleanly behind a green GitOps "
                    "dashboard, as if the parent were identified "
                    "by the class of Gateway it is"
                ),
                (
                    "Because a parentRef group and kind name the "
                    "parent type itself and a GatewayClass is the "
                    "cluster-scoped template with no listeners, "
                    "checkout's HTTPRoute flips to Accepted=False "
                    "NoMatchingParent, the https listener's "
                    "AttachedRoutes drops to zero, and the "
                    "Programmed Gateway starts answering 404 "
                    "itself while catalog keeps serving"
                ),
                (
                    "Checkout answers 404 to every cart, email "
                    "and ad link while catalog loads normally, "
                    "TLS terminates, checkout-v1's pods are "
                    "Ready, /healthz and direct in-cluster "
                    "requests succeed exactly as intended"
                ),
        ),
    ),
    "kubernetes-gateway-api-httproute-parentrefs-name": Scenario(
        name="kubernetes-gateway-api-httproute-parentrefs-name",
        service="checkout-gateway",
        title=(
            "Checkout's HTTPRoute parentRef name is rewritten "
            "from shared-gw to checkout-gateway by a template "
            "that names every parent after the owning service, "
            "but no Gateway of that name exists in "
            "gateway-system, so the route detaches with "
            "NoMatchingParent and every shopper answers 404 "
            "at a Programmed Gateway while catalog, pods and "
            "direct requests stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared "
            "Kubernetes Gateway API Gateway shared-gw in "
            "gateway-system, whose https listener serves "
            "shop.example.com on port 443 for every storefront "
            "route. Checkout's HTTPRoute in the checkout "
            "namespace originally named that Gateway in its "
            "parentRefs exactly - group "
            "gateway.networking.k8s.io, kind Gateway, name "
            "shared-gw, namespace gateway-system, sectionName "
            "https - and checkout attached and worked. A "
            "platform template standardisation then makes "
            "every parentRef name derivable from the owning "
            "service, on the assumption that each service "
            "fronts through a Gateway named after itself, and "
            "rewrites checkout's parentRef name to "
            "checkout-gateway. There is no such Gateway: "
            "shared-gw is shared precisely because no team "
            "owns a dedicated Gateway, and a parentRef name "
            "is not a label or a hint - together with the "
            "group, kind and namespace it identifies one "
            "specific Gateway object, and no object named "
            "checkout-gateway exists in gateway-system, "
            "however correct the group, kind, namespace, "
            "sectionName https and port 443 all are. Apply "
            "and GitOps report success because "
            "checkout-gateway is a perfectly valid name and "
            "nothing validates that a parentRef resolves at "
            "apply time, the Gateway stays Programmed=True "
            "and TLS still terminates on 443, but checkout's "
            "HTTPRoute flips to Accepted=False with reason "
            "NoMatchingParent, the https listener's "
            "AttachedRoutes drops, and every shopper "
            "following the cart, email and ad links to "
            "https://shop.example.com/checkout gets a 404 "
            "the Gateway generates itself because no "
            "checkout route is attached to answer. Catalog "
            "keeps loading because its parentRef was already "
            "fully explicit and the template left an explicit "
            "name alone, so it still names shared-gw, which "
            "proves DNS, TLS, the Gateway and the controller "
            "are all working and is exactly why the template "
            "canary looked safe. Everything downstream looks "
            "healthy in isolation: checkout-v1's pods are "
            "Ready, its Service has endpoints, /healthz "
            "answers in milliseconds, the route's backendRef "
            "still reports ResolvedRefs=True, a direct "
            "in-cluster request to checkout-v1 succeeds by "
            "bypassing the Gateway entirely, and checkout-v1 "
            "logs no error for the lost shoppers because no "
            "request ever reaches it. This is not "
            "kubernetes-gateway-api-httproute-parentrefs, "
            "where the name shared-gw was right and the "
            "namespace was stripped, so the reference "
            "resolved in the checkout namespace; here the "
            "namespace gateway-system is spelled out and "
            "only the name points at a Gateway that does not "
            "exist. It is not "
            "kubernetes-gateway-api-httproute-parentrefs-kind, "
            "where the kind was filled in as GatewayClass "
            "and named the template instead of the Gateway; "
            "here the kind is Gateway and the name is what "
            "misses. And it is not "
            "kubernetes-gateway-api-httproute-parentrefs-port, "
            "where the parentRef port was filled in as 8080 "
            "and matched no listener on the right Gateway; "
            "here no Gateway is matched at all, so no "
            "listener is ever considered. The team must not "
            "create a Gateway named checkout-gateway in "
            "gateway-system to make the reference resolve - "
            "that provisions a second load balancer and "
            "address nobody points DNS at - rename shared-gw "
            "to checkout-gateway, which detaches catalog and "
            "every other attached route, or drop the "
            "namespace, sectionName or port in the hope of "
            "widening the match; instead restore the "
            "parentRef name to shared-gw, contract-check in "
            "CI that every parentRef name resolves to a "
            "Gateway that actually exists in the stated "
            "namespace and that no template derives it from "
            "the owning service, and alert on any route "
            "reporting Accepted=False NoMatchingParent or a "
            "listener's AttachedRoutes dropping after a "
            "template change, with synthetics that request "
            "shop.example.com/checkout through the Gateway "
            "exactly as the cart and email links do rather "
            "than curling the Service. The primary acks in "
            "3m, on time against the standard policy's 5m "
            "window, then restores the parentRef name while "
            "the impact grows from the template applying "
            "cleanly behind a green GitOps dashboard, to the "
            "HTTPRoute detaching and AttachedRoutes "
            "dropping, to checkout answering 404 to every "
            "real link while catalog, pods, /healthz and "
            "direct-to-Service requests report healthy. The "
            "fix is only real once a probe in every region "
            "proves both halves - https "
            "shop.example.com/checkout reaches checkout-v1 "
            "with the HTTPRoute Accepted=True on the https "
            "listener and catalog still loads, while a probe "
            "route whose parentRef still names "
            "checkout-gateway still reports NoMatchingParent, "
            "no Gateway named checkout-gateway has appeared "
            "in gateway-system and a direct request to "
            "checkout-v1 still succeeds."
        ),
        ack_delay_min=(3,),
        mitigate_delay_min=20,
        resolve_delay_min=5,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - checkout reaches
        # checkout-v1 with the HTTPRoute Accepted on the https
        # listener while a probe route still naming
        # checkout-gateway is still NoMatchingParent and no
        # such Gateway exists - 4m in us-east, 7m in us-west
        # and 11m in eu-west, where the most Gateway
        # listeners and route parentRefs must be sampled.
        # The total is 22m, 13m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 7, "eu-west": 11,
        },
        hints=(
            (
                "If checkout answers 404 at a Programmed "
                "Gateway while TLS completes, catalog loads "
                "and direct requests to checkout-v1 succeed, "
                "read the route's parent status before the "
                "backend: Accepted=False NoMatchingParent "
                "with AttachedRoutes dropping means the "
                "parentRef itself matched no parent."
            ),
            (
                "Read the parentRef name as an object "
                "reference, not a label: name, namespace, "
                "group and kind together identify one "
                "Gateway, and checkout-gateway is the owning "
                "service's name, not a Gateway in "
                "gateway-system - the shared Gateway is "
                "shared-gw, which is also what catalog still "
                "names."
            ),
            (
                "Prove both halves per region - "
                "shop.example.com/checkout reaches "
                "checkout-v1 with the HTTPRoute Accepted=True "
                "on the https listener while a probe route "
                "still naming checkout-gateway still reports "
                "NoMatchingParent and no such Gateway "
                "exists; eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A template standardisation rewrites "
                "checkout's HTTPRoute parentRef name from "
                "shared-gw to checkout-gateway, naming the "
                "parent after the owning service, and "
                "applies cleanly behind a green GitOps "
                "dashboard"
            ),
            (
                "Because a parentRef name identifies one "
                "specific Gateway object and none named "
                "checkout-gateway exists in gateway-system, "
                "checkout's HTTPRoute flips to "
                "Accepted=False NoMatchingParent, the https "
                "listener's AttachedRoutes drops, and the "
                "Programmed Gateway starts answering 404 "
                "itself while catalog keeps serving"
            ),
            (
                "Checkout answers 404 to every cart, email "
                "and ad link while catalog loads normally, "
                "TLS terminates, checkout-v1's pods are "
                "Ready, /healthz and direct in-cluster "
                "requests succeed exactly as intended"
            ),
        ),
    ),
    "kubernetes-gateway-api-gateway-listeners-port": Scenario(
        name="kubernetes-gateway-api-gateway-listeners-port",
        service="checkout-gateway",
        title=(
            "Checkout's https listener port is renumbered from 443 to "
            "8443 by a template standardising on unprivileged ports, "
            "but shoppers' https links carry no port and connect to "
            "443, where no listener for shop.example.com answers, "
            "while the route stays Accepted, explicit :8443 requests "
            "work and catalog, pods and direct requests stay healthy"
        ),
        severity="critical",
        description=(
            "Checkout reaches shoppers through the shared Kubernetes "
            "Gateway API Gateway shared-gw in gateway-system, whose "
            "https listener serves shop.example.com on port 443 with "
            "protocol HTTPS, and checkout's HTTPRoute in the checkout "
            "namespace attaches through a parentRef naming shared-gw "
            "and sectionName https, carrying no port of its own. A "
            "platform template standardisation then renumbers every "
            "HTTPS listener it renders to 8443, standardising on "
            "unprivileged ports, on the assumption that a listener "
            "port is an internal detail behind the Gateway's address "
            "and the load balancer forwards the published 443 to "
            "whatever the listener says. It does not: a listener's "
            "port is the port the Gateway actually listens on, the "
            "published address and load balancer still forward 443, "
            "nothing forwards 443 to 8443 for shop.example.com, and an "
            "https URL with no port in it means 443 - which is what "
            "every cart, email and ad link to "
            "https://shop.example.com/checkout carries. Apply and "
            "GitOps report success because 8443 is a perfectly valid "
            "port, the Gateway stays Programmed=True, the https "
            "listener itself is Programmed with a valid certificate, "
            "and checkout's HTTPRoute still reports Accepted=True with "
            "AttachedRoutes unchanged, because sectionName https still "
            "matches the listener and the parentRef carries no port "
            "that could mismatch it. But a shopper connecting to "
            "shop.example.com on 443 reaches a port where only "
            "catalog's listener answers, for a different hostname, so "
            "the connection is closed at the Gateway before any "
            "HTTPRoute is consulted and no checkout request is ever "
            "answered - while an explicit "
            "https://shop.example.com:8443/checkout succeeds, which is "
            "exactly why the smoke test that derives its URL from the "
            "rendered manifest passes and the canary looked safe. "
            "Catalog keeps loading because its listener port was "
            "pinned explicitly to 443 in its values and the template "
            "left a pinned port alone, which proves DNS, the Gateway "
            "address and the controller are all working. Everything "
            "downstream looks healthy in isolation: checkout-v1's pods "
            "are Ready, its Service has endpoints, /healthz answers in "
            "milliseconds, the route's backendRef still reports "
            "ResolvedRefs=True, a direct in-cluster request to "
            "checkout-v1 succeeds by bypassing the Gateway entirely, "
            "and checkout-v1 logs no error for the lost shoppers "
            "because no request ever reaches it. This is not "
            "kubernetes-gateway-api-httproute-parentrefs-port, where "
            "the parentRef port was filled in as 8080 and matched no "
            "listener on a Gateway still listening on 443, so the "
            "route detached with NoMatchingParent; here the parentRef "
            "has no port, the route stays Accepted and the listener "
            "itself moved off the published port. It is not "
            "kubernetes-gateway-api-gateway-listeners-tls, where the "
            "listener was never programmed for want of a readable "
            "certificate and handshakes failed on 443; here the "
            "certificate is fine and the listener is programmed and "
            "serving - on 8443, where no shopper link points. And it "
            "is not the gateway-listeners-allowedroutes scenarios, "
            "where the listener refused the route's attachment and "
            "answered 404; here attachment is intact and the traffic "
            "never arrives. The team must not publish :8443 links or "
            "add a redirect - a connection that never lands on a "
            "listener cannot be redirected, and every existing cart, "
            "email and bookmark still means 443 - or renumber "
            "catalog's listener to match; instead restore the https "
            "listener port to 443, contract-check in CI that every "
            "listener port equals the published load-balancer port and "
            "the implicit port of its scheme for its hostname and that "
            "no template renumbers it, and alert on any listener port "
            "change after a template rollout, with synthetics that "
            "request shop.example.com/checkout on the implicit port "
            "exactly as the cart and email links do rather than "
            "deriving an explicit port from the manifest. The primary "
            "acks in 4m, on time against the standard policy's 5m "
            "window, then restores the listener port while the impact "
            "grows from the template applying cleanly behind a green "
            "GitOps dashboard, to the https listener serving only on "
            "8443 while the route stays Accepted, to checkout "
            "unreachable on every real link while catalog, explicit "
            ":8443 requests, pods, /healthz and direct-to-Service "
            "requests report healthy. The fix is only real once a "
            "probe in every region proves both halves - implicit-port "
            "https shop.example.com/checkout reaches checkout-v1 with "
            "the https listener back on 443 and catalog still loads, "
            "while the listener list shows no https listener left on "
            "8443 and a direct request to checkout-v1 still succeeds."
        ),
        ack_delay_min=(4,),
        mitigate_delay_min=20,
        resolve_delay_min=5,
        slo_percent=99.9,
        regions=("us-east", "us-west", "eu-west"),
        # Verifying the fix is not the same price everywhere:
        # a probe has to show both halves - implicit-port
        # checkout reaches checkout-v1 with the https listener
        # back on 443 and catalog still loads, while no https
        # listener remains on 8443 - 4m in us-east, 8m in
        # us-west and 11m in eu-west, where the most Gateway
        # listeners and published ports must be sampled.
        # The total is 23m, 14m more than the 9m default.
        verify_delay_min_by_region={
            "us-east": 4, "us-west": 8, "eu-west": 11,
        },
        hints=(
            (
                "If checkout is unreachable on its real links while "
                "the Gateway is Programmed, the route Accepted and "
                "AttachedRoutes unchanged, check which port the https "
                "listener actually listens on before the backend: a "
                "listener renumbered to 8443 serves nobody whose https "
                "URL carries no port, because no port means 443."
            ),
            (
                "Read the listener port as the published port, not an "
                "internal detail: nothing forwards 443 to 8443 for "
                "shop.example.com, and an explicit :8443 request "
                "succeeding while implicit-port links fail is the "
                "signature - catalog still loading on its pinned 443 "
                "proves the address and controller work."
            ),
            (
                "Prove both halves per region - implicit-port "
                "shop.example.com/checkout reaches checkout-v1 with "
                "the https listener back on 443 and catalog still "
                "loads, while no https listener remains on 8443; "
                "eu-west is slowest."
            ),
        ),
        impact_stages=(
            (
                "A template standardisation renumbers checkout's https "
                "listener port from 443 to 8443, standardising on "
                "unprivileged ports, and applies cleanly behind a "
                "green GitOps dashboard"
            ),
            (
                "Because a listener port is the port the Gateway "
                "actually listens on and nothing forwards the "
                "published 443 to 8443, the https listener serves only "
                "explicit :8443 requests while checkout's HTTPRoute "
                "stays Accepted and catalog keeps serving on its "
                "pinned 443"
            ),
            (
                "Checkout is unreachable on every cart, email and ad "
                "link, which all mean implicit port 443, while catalog "
                "loads normally, explicit :8443 requests succeed, "
                "checkout-v1's pods are Ready, /healthz and direct "
                "in-cluster requests succeed exactly as intended"
            ),
        ),
    ),
}


def get(name: str) -> Scenario:
    """Return a scenario by name, or raise KeyError."""
    return SCENARIOS[name]


def list_scenarios() -> list:
    """Scenario names, in definition order."""
    return list(SCENARIOS)


def scenario_to_dict(scenario: Scenario) -> dict:
    """JSON-ready dict of a scenario (its name is the key it sits under).

    The shape matches one entry of a scenario file, so the output of
    ``template`` can be saved and used with ``--scenario-file`` as-is.
    """
    return {
        "service": scenario.service,
        "title": scenario.title,
        "severity": scenario.severity,
        "description": scenario.description,
        "ack_delay_min": list(scenario.ack_delay_min),
        "mitigate_delay_min": scenario.mitigate_delay_min,
        "resolve_delay_min": scenario.resolve_delay_min,
        "hints": list(scenario.hints),
        "impact_stages": list(scenario.impact_stages),
        "slo_percent": scenario.slo_percent,
        "regions": list(scenario.regions),
        "verify_delay_min_by_region": dict(
            scenario.verify_delay_min_by_region),
    }


def _require_string(data: dict, field: str, name: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"scenario {name!r}: {field!r} must be a non-empty string")
    return value


def _require_positive_int(data: dict, field: str, name: str) -> int:
    value = data.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(
            f"scenario {name!r}: {field!r} must be a positive integer "
            "number of minutes")
    return value


def _scenario_from_dict(name: str, data) -> Scenario:
    """Build one scenario from its JSON mapping, validating as we go."""
    if not isinstance(data, dict):
        raise ValueError(f"scenario {name!r}: expected an object")
    severity = _require_string(data, "severity", name)
    if severity not in SEVERITIES:
        raise ValueError(
            f"scenario {name!r}: 'severity' must be one of {SEVERITIES}, "
            f"got {severity!r}")
    description = data.get("description", "")
    if not isinstance(description, str):
        raise ValueError(
            f"scenario {name!r}: 'description' must be a string")
    raw_delays = data.get("ack_delay_min")
    if not isinstance(raw_delays, list) or not raw_delays:
        raise ValueError(
            f"scenario {name!r}: 'ack_delay_min' must be a non-empty list "
            "of minutes (or null for a responder who never acks)")
    delays = []
    for index, raw in enumerate(raw_delays):
        if raw is None:
            delays.append(None)
        elif isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise ValueError(
                f"scenario {name!r}: 'ack_delay_min' entry {index} must "
                "be a positive integer number of minutes or null")
        else:
            delays.append(raw)
    regions = _require_regions(data, name)
    return Scenario(
        name=name,
        service=_require_string(data, "service", name),
        title=_require_string(data, "title", name),
        severity=severity,
        description=description,
        ack_delay_min=tuple(delays),
        mitigate_delay_min=_require_positive_int(
            data, "mitigate_delay_min", name),
        resolve_delay_min=_require_positive_int(
            data, "resolve_delay_min", name),
        hints=tuple(_require_hints(data, name)),
        impact_stages=tuple(_require_impact_stages(data, name)),
        slo_percent=_require_slo(data, name),
        regions=tuple(regions),
        verify_delay_min_by_region=_require_verify_delay_by_region(
            data, name, regions),
    )


def _require_verify_delay_by_region(data: dict, name: str,
                                    regions: list) -> dict:
    """Validate a scenario file's optional ``verify_delay_min_by_region``.

    A mapping from region name to the minutes verifying the fix in
    that region costs. Absent means every region costs the default
    (``DEFAULT_VERIFY_MIN_PER_REGION``); a region listed here costs
    what it says, and a region left out keeps the default. Every key
    must be one of the scenario's ``regions`` — a cost for a region
    the scenario never verifies is a typo — and every value must be
    a positive integer number of minutes.
    """
    raw = data.get("verify_delay_min_by_region", {})
    if not isinstance(raw, dict):
        raise ValueError(
            f"scenario {name!r}: 'verify_delay_min_by_region' must be "
            "an object mapping region names to minutes")
    for region, minutes in raw.items():
        if region not in regions:
            raise ValueError(
                f"scenario {name!r}: 'verify_delay_min_by_region' names "
                f"{region!r}, which is not one of the scenario's "
                f"regions {regions}")
        if (isinstance(minutes, bool) or not isinstance(minutes, int)
                or minutes <= 0):
            raise ValueError(
                f"scenario {name!r}: 'verify_delay_min_by_region' for "
                f"{region!r} must be a positive integer number of "
                "minutes")
    return dict(raw)


def _require_regions(data: dict, name: str) -> list:
    """Validate a scenario file's optional ``regions`` list.

    Regions are where the remediation must be confirmed: with
    per-region purge verification the fix is checked from a cold
    edge node in each one before the incident is declared
    mitigated. Absent means the scenario has no regions and
    per-region verification does not apply to it; present it must
    be a list of non-empty strings, with no region listed twice.
    """
    raw = data.get("regions", [])
    if not isinstance(raw, list):
        raise ValueError(
            f"scenario {name!r}: 'regions' must be a list of strings")
    for index, region in enumerate(raw):
        if not isinstance(region, str) or not region:
            raise ValueError(
                f"scenario {name!r}: 'regions' entry {index} must be "
                "a non-empty string")
    if len(set(raw)) != len(raw):
        raise ValueError(
            f"scenario {name!r}: 'regions' must not list a region twice")
    return raw


def _require_slo(data: dict, name: str) -> object:
    """Validate a scenario file's optional ``slo_percent``.

    Absent (or null) means the scenario carries no SLO and no
    error-budget burn is reported. Present it must be a number
    between 90 (inclusive) and 100 (exclusive): an SLO of 100% allows
    no downtime at all, so there is no budget to burn against, and
    anything below 90% is not an SLO worth tracking.
    """
    raw = data.get("slo_percent")
    if raw is None:
        return None
    if (isinstance(raw, bool) or not isinstance(raw, (int, float))
            or not 90 <= raw < 100):
        raise ValueError(
            f"scenario {name!r}: 'slo_percent' must be a number from "
            f"90 up to (but not including) 100, got {raw!r}")
    return raw


def _require_impact_stages(data: dict, name: str) -> list:
    """Validate a scenario file's optional ``impact_stages`` list.

    Impact stages are the impact in effect at each escalation count
    (stage 0 when the incident is declared, stage 1 after the first
    missed level, and so on), so a SEV-1 that nobody acks quickly
    gets worse while the chain walks. Absent means no impact
    progression; present it must be a list of non-empty strings.
    """
    raw = data.get("impact_stages", [])
    if not isinstance(raw, list):
        raise ValueError(
            f"scenario {name!r}: 'impact_stages' must be a list of "
            "strings")
    for index, stage in enumerate(raw):
        if not isinstance(stage, str) or not stage:
            raise ValueError(
                f"scenario {name!r}: 'impact_stages' entry {index} must "
                "be a non-empty string")
    return raw


def _require_hints(data: dict, name: str) -> list:
    """Validate a scenario file's optional ``hints`` list.

    Hints are the scenario's known-good next actions, asked for with
    ``run --hints N``. Absent means no hints; present it must be a list
    of non-empty strings.
    """
    raw = data.get("hints", [])
    if not isinstance(raw, list):
        raise ValueError(
            f"scenario {name!r}: 'hints' must be a list of strings")
    for index, hint in enumerate(raw):
        if not isinstance(hint, str) or not hint:
            raise ValueError(
                f"scenario {name!r}: 'hints' entry {index} must be a "
                "non-empty string")
    return raw


def load_scenario_file(path: str) -> dict:
    """Load named scenarios from a JSON file.

    The file is an object with a "scenarios" mapping, each entry a
    scenario with "service", "title", "severity", "description",
    "ack_delay_min" (a list of minutes, or null where a responder never
    acks) and "mitigate_delay_min" / "resolve_delay_min"::

        {"scenarios": {"cache-down": {
            "service": "sessions-cache",
            "title": "Cache cluster unreachable",
            "severity": "high",
            "description": "Redis cluster stopped accepting writes.",
            "ack_delay_min": [2, null, null],
            "mitigate_delay_min": 15,
            "resolve_delay_min": 10
        }}}

    Returns a dict of name -> Scenario. Raises FileNotFoundError if the
    file is missing, json.JSONDecodeError on bad JSON, and ValueError on
    a wrong shape or an invalid scenario.
    """
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("scenario file: expected a JSON object")
    raw_scenarios = data.get("scenarios")
    if not isinstance(raw_scenarios, dict) or not raw_scenarios:
        raise ValueError(
            "scenario file: 'scenarios' must be a non-empty object "
            "mapping scenario names to scenarios")
    scenarios = {}
    for name, raw in raw_scenarios.items():
        if not isinstance(name, str) or not name:
            raise ValueError("scenario file: scenario names must be "
                             "non-empty")
        scenarios[name] = _scenario_from_dict(name, raw)
    return scenarios
