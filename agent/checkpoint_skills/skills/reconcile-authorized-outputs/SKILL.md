---
name: reconcile-authorized-outputs
description: Check Silver, quarantine, lineage and audit outputs against issued notices after a repair or exclusion.
---

Read the effective notice, including its entity grain, activation, action, evidence fields and any restoration condition. Derive the expected affected keys from original Bronze observations before filtering or mutating Silver. For a parent-child rule, identify which rows prove the condition and which rows it actually changes.

Check membership in both directions by source identity. Investigate expected keys absent from output and output keys outside the authorized set. Check one unaffected sibling or similar valid record. For overlapping exclusions, verify the contract's grain and all applicable reasons. Compare original typed payload, operation, before/after values, authorization and evidence with the issued notice on representative rows.

Use named columns and the public schema when comparing relations. Check lineage for retained and excluded inputs. Run the same input twice in a disposable workspace when practical and compare memberships and audit multiplicity. Keep the pipeline tied to published contracts and evidence when a check remains ambiguous.
