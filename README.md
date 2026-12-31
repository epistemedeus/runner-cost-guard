# Runner Cost Guard

**Adding macOS to a private build?** Two Python versions at a 15-minute timeout add **$1.860 per run** if both new jobs reach the timeout. Keep one macOS leg and the increase drops to **$0.930**. These are gross compute scenarios before allowances.

```diff
-        os: [ubuntu-latest]
+        os: [ubuntu-latest, macos-latest]
         python: ['3.12', '3.13']
```

Run from the unpacked repository with Python 3.9+. No install or signup.

```sh
python3 -I -S -B guard.py --visibility private --base examples/base.yml examples/proposed.yml
```

The report shows the cost and the changed axis.

```text
At timeouts  $0.180 -> $2.040  (+$1.860/run)
+$1.860  test / macos-latest (head L4)  0 -> 2 x 15m  standard $0.062/min
  test matrix.os (head L7)  1 -> 2 entries
```

If one macOS version covers the risk, [exclude just 3.12 on macOS](examples/smoke.yml). Keep both Linux versions. To see whether that passes a $1.000 increase limit, run the same comparison with the smaller matrix.

```sh
python3 -I -S -B guard.py --visibility private --limit 1 --runs 100 --seconds 301 \
  --base examples/base.yml examples/smoke.yml
```

At 100 runs per month the timeout increase is **$93.000/month**. If each job takes 301 seconds, GitHub rounds each to six minutes and the increase is **$37.200/month**. Both scenarios assume every modeled leg runs. Neither predicts your bill.

## Check a pull request

This job compares the base commit with GitHub's proposed merge on a `pull_request` event. Replace `ci.yml` in both paths. Put it in a separate check or an existing review workflow. To prevent an expensive job from starting first, have it depend on this check with `needs: cost` in the same workflow.

```yaml
jobs:
  cost:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          ref: ${{ github.event.pull_request.base.sha }}
          path: before
          sparse-checkout: .github/workflows
          persist-credentials: false
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          path: after
          sparse-checkout: .github/workflows
          persist-credentials: false
      - uses: epistemedeus/runner-cost-guard@v1.0.0
        id: guard
        with:
          base: before/.github/workflows/ci.yml
          head: after/.github/workflows/ci.yml
          visibility: private
          limit: '1.000'
```

The checkout steps obtain the files. The guard needs Bash and Python 3.9+ on Linux, accepts no token, makes no network requests and writes to the job summary. Use a trusted release for the guard. Workflow files are parsed as data. No commands, expressions or referenced actions are executed.

## Inputs and decisions

| Action input | CLI | Meaning |
| --- | --- | --- |
| `head` | positional file | Proposed workflow, required |
| `base` | `--base` | Previous workflow. Omit for a new workflow with a zero baseline |
| `visibility` | `--visibility` | Required, `private` or `public` for both files |
| `limit` | `--limit` | Optional nonnegative USD increase per run at timeouts, up to three decimals |
| `runs` | `--runs` | Optional positive integer runs per month |
| `seconds` | `--seconds` | Optional uniform job runtime for a separate scenario, rounded up per job and capped at its effective timeout |

Action paths must be regular files relative to the workspace without symlinks or parent traversal. Add `--json` locally for job details and fixed precision decimal strings.

| Exit | Status | Decision |
| --- | --- | --- |
| 0 | `ok` | Resolved and within limit, or no limit set |
| 1 | `over` | Gross timeout delta strictly exceeds the limit |
| 2 | `unresolved` | Cannot compare reliably. Check the job and line shown |

The Action fails on either nonzero exit. Its step writes `status`, `base_usd`, `head_usd`, `delta_usd` and `monthly_delta_usd` for the timeout scenario. Money fields are empty when unresolved. Monthly delta is empty without `runs`. A missing file fails the comparison. Only omitting `base` selects zero.

## What counts

* **Private standard** uses list prices. **Public standard** and explicit **self-hosted** selectors contribute $0.000 in hosted compute. Your infrastructure has its own costs. Recognized larger macOS runners use their listed rates even in public repositories.
* Each job starts at its job timeout, default 360 minutes, capped at 360 for hosted runners and 15 for `ubuntu-slim`. Step timeouts do not set job timeouts. Rows match by job ID and runner. Runner labels are matched without regard to ASCII case. A rename appears as removal and addition.
* Literal matrices expand before pricing. Partial exclusions apply first. Includes can extend surviving original rows, overwrite previously added fields or create standalone rows. Direct `${{ matrix.key }}` references work for runner labels and job timeouts.
* Literal false job conditions skip, along with jobs that depend on them through the default success check. Explicit status checks such as `always()` can override that default. The guard counts remaining `if` and `needs` jobs as contingent. Trigger frequency, dependency outcomes, cancellation, retries and step behavior are outside the model. A changed condition can change usage even if the timeout delta is zero. The limit only checks the difference between timeout totals. Check the duration scenario too, especially when the runner changes.
* Unknown labels, groups, ambiguous selectors, dynamic cost inputs, complex matrix values and reusable workflow calls can leave a comparison unresolved. Known rows remain visible. This is a cost check for otherwise valid workflows. It does not validate workflow syntax or runner availability.

Actual charges depend on usage, included compute, discounts and plan rules. Storage, tax and other products are excluded. Check [rates, limits and parser provenance](SOURCES.md) and [replay the examples](COMPARISON.md).

For a real monthly bill, [request a tailored CI cost review](https://tradeoff.epistemedeus.workers.dev/review/ci?src=github) to compare it with a proposed change.

[MIT](LICENSE) · Neomorphic LLC · [PyYAML license](vendor/pyyaml/LICENSE)
