# Reproduce the decision

Run from the repository root with Python 3.9+. The tests use a fresh workspace and no network. They read the declared inputs, defaults, Bash command and output mappings from [action.yml](action.yml) and execute that step with runner environment files. This checks the composite contract locally. It does not dispatch a workflow.

```sh
python3 -I -S -B tests/test.py
```

## A $1.000 per-run increase limit

Both proposed builds start with two Linux jobs. Each runs for at most 15 modeled minutes. The baseline scenario is 2 × 15 × $0.006 = $0.180.

| Private input | New macOS legs | Timeout gross | Increase | At 301 seconds per leg, increase | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| [Full matrix](examples/proposed.yml) | 2 | $2.040 | $1.860 | $0.744 | over |
| [One macOS version](examples/smoke.yml) | 1 | $1.110 | $0.930 | $0.372 | ok |

A longer timeout can change the first scenario without changing the second. For one macOS leg going from 5 to 10 minutes, timeout exposure increases by $0.310. At 61 seconds, both scenarios still use two rounded minutes for that leg. The duration delta is $0.000.

```sh
python3 -I -S -B guard.py --visibility private --limit 1 --seconds 301 \
  --base examples/base.yml examples/proposed.yml  # exit 1
python3 -I -S -B guard.py --visibility private --limit 1 --seconds 301 \
  --base examples/base.yml examples/smoke.yml     # exit 0
python3 -I -S -B guard.py --visibility private --limit 0 examples/self-hosted.yml
python3 -I -S -B guard.py --visibility public --limit 0 examples/proposed.yml
python3 -I -S -B guard.py --visibility private --json examples/unknown.yml  # exit 2
```

Both zero-limit controls pass at $0.000. The last input has an expression and a custom runner name. It returns a null total and no dollar delta. With public pricing, two minutes on `macos-latest-large` plus one on `macos-26-xlarge` still give $0.256 gross.

## Check against a public run

The [pinned setup-python workflow](https://github.com/actions/setup-python/blob/bb5e5575e12eb054fcabfc659449102a2e4d0c9d/.github/workflows/test-python.yml) has 14 job definitions. In the job at line 43, seven OS labels times five versions, less eight exclusions, leaves 27 legs. Static expansion across the file matched all seven label counts in [run 52894977316, attempt 1](https://github.com/actions/setup-python/actions/runs/52894977316).

| Label | Modeled | Observed |
| --- | ---: | ---: |
| ubuntu-22.04 | 46 | 46 |
| ubuntu-24.04-arm | 46 | 46 |
| ubuntu-latest | 39 | 39 |
| windows-11-arm | 42 | 42 |
| windows-latest | 44 | 44 |
| macos-15-intel | 44 | 44 |
| macos-latest | 45 | 45 |
| **Total** | **306** | **306** |

All 89 macOS legs used public standard labels. The modeled hosted compute price is **$0.000**. The check verifies matrix counts for this revision. It makes no claim about a billing statement.
