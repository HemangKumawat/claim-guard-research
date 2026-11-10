# Claim Guard for Research

**Status: early.** Only the reference check (`claimguard refs`) exists so far. Interfaces may change.

Claim Guard for Research is a small open-source Python package that a researcher runs over a
manuscript and its analysis code on their own laptop before submitting, the way a test suite runs
over code. It resolves every reference against Crossref and OpenAlex and flags the ones that do not
exist or do not match their record. Later it will trace each number in the text back to the result
file or notebook cell that produced it and fail when the two drift apart, and it will review the
analysis code with a local model. The idea grew out of a thesis, where checks like these found real
errors. Nothing leaves the machine except the reference lookups themselves.

## Quickstart

Requires Python 3.12.

```bash
git clone https://github.com/HemangKumawat/claim-guard-research
cd claim-guard-research
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'

claimguard refs paper.bib           # a BibTeX file: every entry
claimguard refs paper.tex           # \cite-family keys (looked up in \bibliography / \addbibresource) and bare DOIs
claimguard refs paper.md            # pandoc citations, [@key] and in-text @key (front-matter `bibliography:`), and bare DOIs
claimguard refs paper.md --bib extra.bib --json -   # JSON to stdout, no table
claimguard refs paper.bib --offline # cache only, no network
pytest                              # runs offline on recorded lookups
```

Output is a table on stdout and a JSON report (default `./claimguard-refs.json`, `--json -` for
stdout only):

```
STATUS     KEY                      TITLE                                        NOTE
OK         lecun2015                Deep Learning
NOT FOUND  fabricated2023           Quantum coherence in zebrafish Mauthner cel… DOI not found in Crossref or OpenAlex; no record with a matching title
MISMATCH   silver2016               Mastering chess and shogi by self-play with… title differs (0.05); record: 'Mastering the game of Go with deep neural networks and tree search'
OK: 1  MISMATCH: 1  NOT FOUND: 1
```

The exit code is 0 when every entry is OK, 1 when any entry is MISMATCH or NOT FOUND, and 2 on a
usage or parse error, so the command can gate CI.

### How an entry is judged

1. With a DOI: look it up in Crossref, then OpenAlex. Without one, or when the DOI does not resolve:
   search by title in Crossref, then OpenAlex.
2. Score three fields against the record: title similarity (0 to 1, LaTeX stripped), first-author
   surname, and year (any of the record's print, online or issue years).
3. **OK**: every comparable field agrees (title ≥ 0.90). **MISMATCH**: the work exists but a field
   disagrees, or the DOI is dead while the title matches another DOI. **NOT FOUND**: no record, a
   cite key with no bibliography entry, or a lookup that could not run (offline cache miss, network
   failure, an unparseable reply); the note says which. A DOI that could not be looked up is never
   reported as dead.

### Cache and offline mode

Every lookup is stored as one JSON file under `~/.cache/claimguard` (or `$XDG_CACHE_HOME`,
or `--cache-dir`). "Not found" answers are cached too, so a fabricated DOI stays NOT FOUND offline;
failed lookups (network down) are never cached. `--offline` reads only the cache. Requests carry the
User-Agent `claimguard/0.1 (+https://github.com/HemangKumawat/claim-guard-research)` and no email
address.

## Built on refchecker

[markrussinovich/refchecker](https://github.com/markrussinovich/refchecker) (MIT, actively
maintained, not archived when checked on 2026-11-10) supplies the Crossref and OpenAlex clients
(requests, retries, rate limiting, Crossref record normalisation) and the title and author-name
matching. claimguard depends on it (`academic-refchecker` on PyPI) instead of rewriting that logic,
and adds:

- the input parsers: BibTeX through `pybtex`, because refchecker's own BibTeX parser cuts
  quote-delimited fields at escaped accents (`title = "Sch{\"o}n"` becomes `Sch{\`); natbib and
  biblatex cite commands (including `\cites{a}{b}`) with `%` comments removed in LaTeX; pandoc
  citations outside code in Markdown;
- a cache that remembers negative results and an `--offline` mode. refchecker's cache skips
  "not found", and its clients return the same `None` for a 404 and for a network that gave up;
  claimguard tells the two apart from refchecker's log, and treats exceptions and empty replies as
  failures, so a dead network is never cached as a fabricated reference
  (`tests/test_refs.py::test_network_failure_is_not_cached` guards the log dependency);
- the three-field OK / MISMATCH / NOT FOUND verdict and the JSON report format.

Cost: refchecker brings about 40 dependencies (pandas, numpy, pdfplumber and others); a fresh
virtual environment is about 200 MB. Negative caching and a distinct "lookup failed" result
would be good upstream contributions.

## Roadmap

- **Claims-to-artefact tracing, as `pytest --claims`.** A small YAML sidecar maps each number in
  the text to the artefact that produced it: a CSV cell, a JSON key, a notebook output. The check
  re-reads the artefact and fails when the text has drifted from it, in CI like any other test.
- **Local-model code review.** A multi-pass review of the analysis code with a local model through
  llama.cpp or Ollama (OpenAI-compatible endpoint; a cloud model is optional, never the default).
  Every finding must name a file, a line and a runnable check; checks that reproduce become
  regression tests.
- **References, continued:** DataCite as a third resolver, Jupyter notebooks as input, co-author
  scoring.
- **Packaging:** a pytest plugin and a GitHub Action; all three layers write one JSON report,
  rendered to one HTML page.

## Licence

MIT, see [LICENSE](LICENSE).
