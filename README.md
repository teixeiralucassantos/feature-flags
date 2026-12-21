# feature-flags

Feature flags with targeting rules, deterministic percentage rollout, weighted
variants, and a decision that explains itself.

## Problem

A boolean in a config file stops being enough on the first day someone asks
for any of this:

- Turn it on for staff, and for 10% of Brazil, and for nobody on an app build
  older than 3.2 — in that order.
- Raise that 10% to 20% without taking the feature away from anyone who
  already had it.
- Run two 10% rollouts that do not land on the same 10% of users, so one
  cohort is not the test group for everything at once.
- Pin a flag for one account while a support ticket is open.
- Answer, six weeks later, *why* this particular user saw it.
- Reload the config without the next request seeing half the old file.

## Install

```bash
pip install -e ".[dev]"
```

Requires Python 3.10+. No runtime dependencies.

## Usage

```python
from feature_flags import FlagClient, load_flag_file

client = FlagClient(load_flag_file("flags.json"), context={"environment": "production"})

if client.is_enabled("new-checkout", user_id="u-2049", country="br", plan="pro"):
    ...
```

`flags.json`:

```json
{
  "flags": {
    "new-checkout": {
      "default": false,
      "rules": [
        {"name": "staff",
         "conditions": [{"attribute": "role", "operator": "equals", "value": "staff"}],
         "value": true},
        {"name": "blocked-legacy",
         "conditions": [{"attribute": "app_version", "operator": "version_lt", "value": "3.2.0"}],
         "value": false},
        {"name": "ramp",
         "conditions": [{"attribute": "country", "operator": "in", "value": ["br", "pt"]}],
         "percentage": 25}
      ]
    },
    "theme": {
      "default": "light",
      "rules": [{"name": "split", "variants": [
        {"name": "light", "weight": 2},
        {"name": "dark", "weight": 1},
        {"name": "contrast", "weight": 1, "value": "high-contrast"}
      ]}]
    }
  }
}
```

### Every decision explains itself

```python
print(client.explain_all({"user_id": "u-2049", "country": "br", "app_version": "4.1.2"}))
```

```
new-checkout   False       no rule matched; outside the rollout of ramp (25%) at bucket 3168 of 10000
theme          'dark'      rule 'split' matched, variant assigned
max-upload-mb  250         rule 'pro' matched
legacy-export  False       flag is off
```

The bucket is in the explanation even when the subject fell *outside* the
rollout, because "is user 2049 inside the 25%?" is the question operators
actually have, and `no rule matched` alone answers nothing.

### Overrides

```python
client.override("new-checkout", False, subject="u-0", note="ticket 8841")
client.evaluate("new-checkout", user_id="u-0").explain()
# new-checkout = False  (overridden for subject 'u-0': ticket 8841)
```

Overrides live outside the flag set, so reloading configuration does not
silently drop a flag someone pinned during an incident.

### Operators

`equals` `not_equals` `in` `not_in` `contains` `not_contains` `matches`
`not_matches` `starts_with` `ends_with` `gt` `gte` `lt` `lte` `version_gte`
`version_lt`

## Decisions worth knowing

**A missing attribute never matches — not even a negated operator.** The
tempting reading is that `country != "br"` holds for a context with no
country, but then a rollout limited to one country escapes through every
caller that built its context incompletely. Absence is not a value.

**Comparisons are typed; a mismatch is a non-match, not a coercion.**
`version >= 5` against `"5"` does not match, because the day it coerces is the
day `"10" < "9"` turns a flag off for everyone on the newest build. Dotted
versions get `version_gte` instead.

**`True` does not equal `1`.** Python says it does; a flag must not, or a rule
written for a count fires for a boolean.

**Buckets come from SHA-256, not `hash()`.** `hash()` differs between
processes, so a rollout would reshuffle on every deploy. The digest is
specified identically everywhere, so another language can reproduce it.

**Raising a percentage never removes anyone.** The bucket does not depend on
the percentage, so growing a threshold only ever adds subjects — the property
that makes it safe to ramp during an incident.

**Each flag salts its own buckets.** Two flags at 10% select different users.
A shared `salt` is the deliberate opposite, for a backend change and the UI
that depends on it.

**Falling outside a percentage is not a match.** The next rule gets its turn,
or a narrow rule would shadow every broader rule below it.

**A percentage with no subject to bucket on serves the default and says so.**
Guessing with randomness would make the same request flap between answers.

**Variant weights are relative.** A 1/1/2 split is written as it is meant, and
nobody has to recompute every weight to add a fourth arm.

**A rule is an AND; an OR is two rules.** Nested boolean trees in a config file
are how a flag system becomes unreviewable in a diff.

**A disabled flag with a `True` default needs an `off_value`**, or turning it
off does nothing — made explicit rather than left as a trap.

**The client never raises.** An unknown flag, an odd context and a malformed
value all produce a decision. A flag system that throws makes every call site
`except: return False`, which is the same as having no flags.

**A bad reload leaves the old configuration serving traffic.** Validation
happens before the swap, not after.

**A config file reports every problem at once**, not the first one.

## Architecture

| Module          | Responsibility                                        |
| --------------- | ----------------------------------------------------- |
| `conditions.py` | One typed comparison against one context attribute.    |
| `rollout.py`    | Stable bucketing, percentages, weighted variants.      |
| `flag.py`       | Rules, flags, evaluation, and the explained decision.  |
| `store.py`      | Loading and validating a whole flag set.               |
| `client.py`     | What application code holds: overrides, reloads, dumps.|

```
src/feature_flags/
    __init__.py  conditions.py  rollout.py  flag.py  store.py  client.py
tests/
    test_conditions.py  test_rollout.py  test_flag.py
    test_store.py       test_client.py
```

## Tests

```bash
pytest
```

182 tests. Bugs they and the demo caught:

- **`snapshot()` could mix two versions of the configuration.** It re-read the
  flag set for every key, so a reload partway through produced a payload with
  one flag's old value beside another's new one — the exact inconsistency a
  bootstrap payload exists to prevent.
- **A subject outside a rollout lost its bucket**, so the decision said only
  "no rule matched" and gave an operator nothing to check the threshold
  against.
- **A rule with variants printed `-> True`** in its description, claiming a
  value the flag never serves.
- **Explanations named the rule twice** when the reason already mentioned it.

Invariants the suite asserts directly: monotonicity across a ramp of eight
percentages, independence between two flags at the same percentage, stability
of variant assignment when an arm is appended, and that no operator matches a
missing attribute.

## Known limitations

- **In-process only.** There is no server, no polling, no streaming updates;
  reloading is the caller's job (`replace_flags`).
- **No persistence.** Overrides live in memory and are lost on restart.
- **No analytics.** Decisions are explained but not recorded, so there is no
  exposure logging and no experiment analysis.
- **No scheduling.** A rule cannot start or end at a given time on its own.
- **No prerequisites.** One flag cannot depend on another's decision.
- **Patterns are globs, not regular expressions**, deliberately: a regex read
  from a config file is an easy denial of service.
- **No audit trail.** Nothing records who changed a flag or when.

## License

MIT — see [LICENSE](LICENSE).
