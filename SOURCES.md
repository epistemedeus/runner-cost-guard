# Rates and provenance

Snapshot checked 2026-12-31 against [GitHub Docs at 4810584](https://github.com/github/docs/tree/4810584fb4e8cbac9a162cda0bdcad0b35de0dea). The guard runs offline. Check for changes before adopting a budget.

| Hosted runner | Gross USD per minute |
| --- | ---: |
| Standard Ubuntu slim | 0.002 |
| Standard Linux arm64 | 0.005 |
| Standard Linux x64 | 0.006 |
| Standard Windows x64 or arm64 | 0.010 |
| Standard macOS | 0.062 |
| Larger macOS Large | 0.077 |
| Larger macOS XLarge | 0.102 |

The exact label allowlist is in [costs.py](costs.py). Pricing assumes those labels route to the documented machines. Custom names can represent many SKUs. Confirm those with your runner administrator.

* [Actions runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing) and the pinned [standard rates](https://github.com/github/docs/blob/4810584fb4e8cbac9a162cda0bdcad0b35de0dea/data/reusables/billing/actions-standard-runner-prices.md) give prices and per-job rounding. All calculations use integer thousandths of a dollar.
* [Billing and usage](https://docs.github.com/en/actions/concepts/billing-and-usage) and [compute allowances](https://docs.github.com/en/billing/concepts/product-billing/github-actions) describe public standard runners, self-hosting, eligible included usage and charges. Larger runners can incur charges in public repositories.
* [Hosted labels and slim timeout](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), [larger macOS labels](https://docs.github.com/en/actions/reference/runners/larger-runners) and [execution limits](https://docs.github.com/en/actions/reference/limits) define the modeled machines and effective job limits.
* [Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) and [job variations](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/run-job-variations) describe job conditions, default timeout, matrix exclusions and the order of includes.
* [Action metadata](https://docs.github.com/en/actions/reference/workflows-and-actions/metadata-syntax) and [workflow commands](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands) define composite input mapping, outputs and summaries.

## Parser

[PyYAML 6.0.5](https://github.com/yaml/pyyaml/tree/49e3d3a50246d84656b8670c10a5256119be9de8/lib/yaml), commit `49e3d3a50246d84656b8670c10a5256119be9de8`, [MIT](vendor/pyyaml/LICENSE). The six modules under `vendor/pyyaml` are unchanged from `lib/yaml` at that commit. The license comes from its root. Each file was matched to its upstream Git blob. Verify the bundled bytes with `sha256sum -c vendor/SHA256SUMS` on Linux.

[workflow.py](workflow.py) reads syntax events and retains plain scalar style. No object constructors or expression evaluator are included. Ordinary anchors and aliases work. Recursive aliases, explicit tags, merge keys, duplicate keys and multiple documents are rejected. Use UTF-8 and quote version strings to preserve their spelling.

The reader accepts up to 256 KiB, depth 48 and 20,000 nodes per file. Keep job IDs and matrix keys to 100 ASCII identifier characters, matrix values to 256 characters, and use at most 32 axes, 64 combined keys, 256 entries per include or exclude list, 256 combinations before exclusions and after includes, 256 job definitions and 2,048 expanded legs per file. These are local analysis limits. Unsupported inputs cannot pass the guard.

All other code in this repository is [MIT licensed](LICENSE) by Neomorphic LLC.
