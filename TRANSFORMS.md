# Talend-style transformations (batch 1)

Drag them from the **TRANSFORM** group of the palette. They run in canvas order (follow the arrows
source -> components -> target) after the classic tMap/column mapping. A component can be switched off
with the *Active* tick (Talend "Deactivate"). Settings are validated before the job touches any database.

| Component | What it does |
|---|---|
| tFilterRow | AND/OR conditions (equals, not equals, >, >=, <, <=, contains, starts/ends with, in, between, regex, is null, is empty ...) + optional advanced expression. Optional reject file. |
| tSortRow | Several keys, ascending/descending, alpha / numeric / date. |
| tAggregateRow | Group by + count, distinct count, sum, avg, min, max, first, last, list, distinct list, std dev, median. |
| tReplace | Exact / substring / whole word / regex (`$1` groups) / fill NULLs. |
| tConvertType | string, int/long, double, decimal, boolean, date, datetime (Java patterns); on error: fail, set NULL or reject row. |
| tFilterColumns | Keep (and order) or drop columns. |
| tMapExpr | Var table, computed output columns, output filter. Expression language below. |

Rejected rows go to `<log folder>/<job>_<YYYYMMDD>_rejected_<kind>.csv` (appended, one file per day).
`tSortRow` / `tAggregateRow` need all the rows, so they turn batch (streaming) mode off for that job (a warning is logged).

## Expression language (tMapExpr, tFilterRow advanced)
`row1.col`, `row1["Col Name"]`, `Var.name`, `context.X`, `globalMap.get("k")`, operators `+ - * / % == != < <= > >= && || !`,
`cond ? a : b`, Java string methods (`.trim() .toUpperCase() .substring(a,b) .contains(x) .equals(x) ...`) and Talend routines:
`StringHandling.*`, `TalendDate.*` (formatDate, parseDate, addDate, diffDate, getPartOfDate ...), `Numeric.sequence`, `Relational.ISNULL`,
`Mathematical.*`, `Math.*`, `Integer/Long/Double/Boolean.parse*`, `String.valueOf`, `NVL`, `COALESCE`.
Like Java, `null + "text"` gives `"null"` and calling a method on null is an error - test with `Relational.ISNULL(x)` first.
`/` is always decimal division. Column names are case-insensitive (Oracle upper-case columns work with `row1.name`).

Code: `etl_expr.py` (parser/evaluator, no eval()), `etl_transforms.py` (components), tests in `test_transforms.py`.
Job config key: `config.transform_pipeline = [{id, component, name, enabled, settings}]`.

## Job log files
One file per job per day: `<job>_<YYYYMMDD>.log`. Every run (failed or successful) is appended to the end of it.

## Batch 2 - shape of the data

| Component | What it does |
|---|---|
| tNormalize | Split a delimited column into one row per value (plain or regex separator, trim, discard empty, distinct). |
| tDenormalize | Merge the rows of each group; chosen columns become delimited lists, others take the first value. |
| tPivot | Rows to columns (any aggregate when several rows match, prefix, fill value). |
| tUnpivot | Columns to rows (key / value columns, optional skip of NULLs). |
| tSplitRow | One input row -> several output rows, each defined by expressions and an optional condition. |
| tSampleRow | Row ranges (`1, 5..10, 20..`), first/last N, random N, random percent (optional seed). |
| tUnite | Union of the main flow and extra tDBInput nodes wired into it. Columns matched by name; `strict` or `union` mode; optional input-number column. |
| tFlowMerge | Same as tUnite but defaults to `union` (missing columns = NULL). |

tUnite / tFlowMerge: drag a second tDBInput, set its connection and table, and connect it to the component
(the first tDBInput of the job is the main flow). They, tDenormalize, tPivot and tSampleRow need all the rows, so batch mode is turned off.

Out of scope: **tReplicate** (one flow to several targets) - it is a target/output feature, not a transformation, so it is not part of this work.

## Batch 3 - text and quality

| Component | What it does |
|---|---|
| tExtractRegexFields | Regex groups (or named groups) of a text column become new columns; optional type per column; no match -> NULL / reject / fail. |
| tExtractDelimitedFields | Split "a, b, c" into several columns; if the number of pieces differs: continue / reject / fail. |
| tSchemaComplianceCheck | Per column: nullable, convertible to a type, min/max length, regex (whole value), allowed values, min/max number. Bad rows -> reject file `<job>_<day>_rejected_schemacheck.csv` with an `ERROR_MESSAGE` column, or flagged in an error column, or the job fails. |
| tFuzzyMatch | Closest reference value: Levenshtein (max distance), Jaro-Winkler (min similarity), Soundex. References typed in the component and/or read from a tDBInput connected to it. Adds `<col>_MATCH` and `<col>_SCORE`; keep all / matched / unmatched. |
| tAddCRCRow | CRC32 / MD5 / SHA-1 / SHA-256 of the chosen columns (change detection). |
| tRowGenerator | Generate rows from expressions (`Numeric.sequence`, `Random.int/float/bool/choice/string/uuid/date`, TalendDate ...). Replace or append; optional seed. The job still needs a source (use a one-row query). |
| tReplaceList | `search = replacement` list (whole value / whole word / substring), in place or into a new column. |

tFuzzyMatch, tRowGenerator turn batch mode off; the others work with batch mode.
