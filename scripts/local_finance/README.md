# Local finance fork: current scope

This fork adds an **offline CLI preparation and audit layer** for Trading 212 history CSV and
Revolut Robo transaction CSV. Upstream is `TheCodeFighter/TaxBrokerReport`, MIT, based on
`d76702e6cc7b38603e89fe88fb0dab4d90eb8722`. The upstream app is a beta.

This is not complete native support for those brokers, and is not a tax-ready integration.
The browser UI still supports the upstream Trade Republic and IBKR inputs. Use this layer via CLI.
Do not rename a Trading 212 file to pretend it is a Trade Republic export.

## Build and prepare

```sh
cmake -S . -B build/local -DCMAKE_BUILD_TYPE=Debug -DCMAKE_PREFIX_PATH=/opt/homebrew
cmake --build build/local -j 6
python3 -m unittest discover -s tests/local_finance -v
ctest --test-dir build/local --output-on-failure -j 6
python3 scripts/local_finance/prepare.py --config /private/inputs.json --out /private/new-preparation
python3 scripts/local_finance/run.py --binary build/local/src/taxbroker \
  --prepared /private/new-preparation --taxpayer /private/taxpayer.json \
  --year 2022 2023 2024 2025 --out /private/new-draft-run
```

Boost headers and a C++20 compiler are required. CMake downloads pinned build dependencies.
Preparation and reporting do not access the network. The CLI does not open a listening server.
There is no filing, payment, broker login, credential access, or eDavki submission code in this layer.

Synthetic configuration (paths relative to the config):

```json
{
  "years": [2024],
  "inputs": [{"broker": "trading212", "path": "synthetic-history.csv"}],
  "policy": {"asset_classes": {"XX0000000001": "STOCK"}}
}
```

A Revolut mapping is explicit, never based on a ticker lookup guessed from the Internet:
`policy.revolut_instruments.TEST = {"isin":"XX0000000001","name":"Synthetic Fund","asset_class":"UNKNOWN","evidence":{...}}`.
Taxpayer JSON follows the upstream contract. All real configurations, data and results must stay
outside the repository (or ignored `runtime/`). Only synthetic fixtures belong in Git.

## What the layer does

- Reads headers by name, accepts UTF-8 BOM, keeps exact decimal strings and fee columns in audit.
- Keeps original file SHA-256, filename/path, original record and logical CSV row.
- Keeps broker namespaces separate all the way through event sources and evidence.
- Normalizes buys/sells using quoted unit price and quantity; GBX pence becomes GBP at 100:1.
  The calculated transaction amount is a price-times-units cross-check, not the cash settlement.
- Deduplicates exact files and exact repetitions of a broker transaction ID; conflicting IDs fail.
  Records without IDs keep their multiplicity; overlapping exports need explicit review.
- Connects normalized broker files to the existing FIFO/XML pipeline without calling them TR.
- Verifies prepared CSV hashes before a run. Reuses all supplied history across selected years.
- Refuses to overwrite a run directory. Parse failure leaves no preparation output.

## Primary evidence conversion

Optional `t212_annual_statements` is a list of local annual PDF paths. Poppler (`pdftotext`) extracts
locally from the exact PDF bytes that are hashed. Equity labels populate Stock classes; an ETF
label alone never proves that an instrument is a tax-reportable ordinary fund (ETCs can share it).
Income matches require ISIN, quantity, the Cyprus printed clock including DST, net cash, and a
compatible currency symbol. Gross comes from the explicit statement total, not CSV net or
quantity multiplied by a rounded per-share price. Foreign withholding keeps its own currency.
Each match retains the PDF hash, page and line, alongside the source CSV row.

Optional `revolut_pnl_statements` reads the "Other income & fees" section of original Robo PnL
CSV files. Distributions match by date, symbol, currency and net. Known amounts can be imported
with an unknown tax kind; that is a request for classification, not a missing amount.

An explicit duplicate reversal is resolved only when identical positive CSV records, equivalent
annual positive rows, a negative CSV adjustment naming the duplicate, and an identical annual
reversal agree. One payment remains; all positives and the reversal remain in the audit.
Ambiguous matches without all those proofs remain blocked.

Configure `policy.tax_date_timezone` as `Europe/Ljubljana` for Slovenian calendar dates. The UTC
source instant remains independent and still controls event ordering. The Cyprus clock is used
only for matching the statement. A year-run selects all prior capital history through the next
30 January, current-year income, and later corrections potentially affecting that year. The
selection manifest maps every included and omitted record; future ordinary income cannot block
an unrelated older year. A withholding refund is never allocated just by its booking year.

The extended interchange uses `*-v2` markers; old fork parsers refuse it. New parsers continue to
read v1. The audit format is `local-finance-v2`, with checksums of every normalized input.

## What remains deliberately blocked

- Unmatched dividends remain blocked. Matched gross/withholding are converted; unresolved payer
  details, fund distributions and manufactured payments still require a tax-treatment decision.
- Manufactured dividends, lending, cash interest, adjustments and splits require explicit handling.
- Unknown asset classes are not silently called stocks or funds. Broker labels themselves are
  not a legal classification; especially do not turn an ETC into an ordinary ETF.
- Fees are preserved in audit, not automatically deducted from the statutory tax base.
- The default retains UTC dates for backward compatibility. Real Slovenian runs explicitly
  configure Europe/Ljubljana; inspect year boundaries against source evidence.
- The adapter does not prove complete corporate-action history. Missing spin-offs and transfers
  cannot be reconstructed from a cash ledger alone.
- **No D-IFI writer**, crypto/staking treatment, Carta option exercises or Zenput settlement work.
- No blind import of earlier working drafts/estimates as authoritative facts. No automatic
  original/self-report/legal choice: the wrapper uses self-report as a diagnostic scenario only;
  upstream income writers still use original workflow. Validate the appropriate procedure.

Unmapped economic rows become `ADAPTER_REVIEW_REQUIRED`, with explicit report scope. Known
amounts with an unresolved tax kind become unknown-interest events and classification questions. This deliberately prevents the program from outputting a plausible-looking incomplete
return. The `review` array also flags matters outside the parser (e.g. fee treatment). Even an
empty `review` array is not tax certification. Do not remove rows or answer “exclude” merely to
make XML generation succeed.

The `audit.json` manifest maps normalized rows to original records in broker order, excluding
only proved duplicate IDs/files. Explicit cancellation groups retain every original record as
linked evidence. Each year adds a second mapping from run rows to prepared rows. Existing annual PDFs, reference evidence and earlier reports
should be reconciled next; do not ask for documents again just because this adapter has not
consumed them yet. Report statuses and exit codes must remain visible.
