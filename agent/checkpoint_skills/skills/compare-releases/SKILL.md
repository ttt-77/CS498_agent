---
name: compare-releases
description: Investigate plausible numeric values whose meaning depends on units, populations, time periods or upstream revisions.
---

Identify the observation key, unit, denominator, population and reference period from public metadata. Before comparing two values, verify that their definitions and grain agree. When a new release revises an old observation, align it with its previously visible version using the observation key and preserve both release identities.

Look for a change concentrated in one series, subgroup or release. Test a candidate explanation with a unit conversion, a relation between measures, or the revision history. Use a nearby unaffected series or a comparable small or zero value as a control. A threshold or suspicious ratio is a lead; report the values and remaining ambiguity to the owner before applying a correction.

If the owner approves a release-specific correction, check its effect on the targeted release and an adjacent release. Re-evaluate when upstream data changes so a later upstream fix is applied exactly once.
