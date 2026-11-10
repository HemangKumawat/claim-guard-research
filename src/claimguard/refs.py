"""Reference check: parse a manuscript's references, resolve each one, score the match.

HTTP, retries and rate limiting come from refchecker's Crossref and OpenAlex clients.
This module adds the input parsers, an on-disk cache that also remembers "not found",
an offline mode, and a three-field score (title, first author, year).
"""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import latexcodec  # noqa: F401  registers the "ulatex" codec
from pybtex.database import parse_file
from refchecker.checkers.crossref import CrossRefReferenceChecker
from refchecker.checkers.openalex import OpenAlexReferenceChecker
from refchecker.utils.text_utils import compare_titles_with_latex_cleaning, is_name_match

from . import __version__

USER_AGENT = "claimguard/0.1 (+https://github.com/HemangKumawat/claim-guard-research)"
TITLE_OK = 0.9  # at or above: the record has the cited title
TITLE_FOUND = 0.75  # below: a title-search hit is a different work
STATUSES = ("OK", "MISMATCH", "NOT FOUND")

DOI_RE = re.compile(r'10\.\d{4,9}/(?:[^\s"{}\\]|\\[_%&#])+')  # \_ etc.: escaped in LaTeX/BibTeX
# \cite, \citep, \Citet, \parencite, \cites{a}{b} ...; not \citestyle, \setcitestyle, \citetext (no keys)
CITE_RE = re.compile(r"\\(?!(?:set)?citestyle\b|citetext\b)(\w*cite\w*)\*?((?:\s*(?:\[[^\]]*\]|\{[^}]*\}))*)", re.I)
TEX_BIB_RE = re.compile(r"\\(?:bibliography|addbibresource)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}")
TEX_COMMENT_RE = re.compile(r"(?<!\\)((?:\\\\)*)%.*")  # % after an even number of backslashes
MD_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.S)
MD_KEY_RE = re.compile(r"(?<![\w.@])-?@(\w[\w:.#$%&+?<>~/-]*)")


@dataclass
class Entry:
    key: str
    title: str = ""
    first_author: str = ""
    year: int | None = None
    doi: str = ""
    missing: bool = False  # a cite key with no bibliography entry


# ---------------------------------------------------------------- parsing


def clean_doi(text: str) -> str:
    """First DOI in text, lower-cased, unescaped, without trailing punctuation or unbalanced brackets."""
    m = DOI_RE.search(text or "")
    if not m:
        return ""
    doi = re.sub(r"\\([_%&#])", r"\1", m.group())
    while True:
        before = doi
        doi = doi.rstrip(".,;:`*'\"~")
        for open_, close in ("()", "[]", "<>"):
            if doi.endswith(close) and doi.count(close) > doi.count(open_):
                doi = doi[:-1]
        if doi == before:
            return doi.lower()


def _latex_text(s: str) -> str:
    return re.sub(r"[{}]", "", codecs.decode(s, "ulatex", "ignore")).strip()  # malformed LaTeX must not abort the run


def parse_bib(path: Path) -> dict[str, Entry]:
    db = parse_file(str(path), "bibtex")
    out = {}
    for key, e in db.entries.items():
        people = e.persons.get("author") or e.persons.get("editor") or []
        year = re.search(r"\d{4}", e.fields.get("year") or e.fields.get("date") or "")
        out[key] = Entry(
            key=key,
            title=_latex_text(e.fields.get("title", "")),
            first_author=_latex_text(" ".join(people[0].last_names)) if people else "",
            year=int(year.group()) if year else None,
            doi=clean_doi(e.fields.get("doi", "")),
        )
    return out


def _tex_refs(text: str, base: Path) -> tuple[list[str], list[Path], str]:
    """Cite keys, bibliography files, and the comment-free text to scan for bare DOIs."""
    text = TEX_COMMENT_RE.sub(r"\1", text)
    keys = []
    for name, args in CITE_RE.findall(text):
        groups = re.findall(r"\{([^}]*)\}", args)
        for group in groups if name.lower().endswith("cites") else groups[:1]:
            keys += [k.strip() for k in group.split(",")]
    bibs = []
    for group in TEX_BIB_RE.findall(text):
        for name in filter(None, (n.strip() for n in group.split(","))):
            bibs.append(base / (name if name.endswith(".bib") else name + ".bib"))
    return keys, bibs, text


def _md_refs(text: str, base: Path) -> tuple[list[str], list[Path], str]:
    """Pandoc citations ([@a; -@b] and in-text @a) outside code, front-matter bibliography, scan text."""
    bibs = []
    front = re.match(r"---\n(.*?)\n(?:---|\.\.\.)\n", text, re.S)
    if front:
        # ponytail: reads only `bibliography:` (scalar, [a, b] or a block list), not general YAML
        m = re.search(r"^bibliography:[ \t]*(.*)\n((?:[ \t]*-[ \t]*.+\n?)*)", front.group(1) + "\n", re.M)
        if m:
            names = m.group(1).strip("[] \t").split(",") + re.findall(r"-[ \t]*(.+)", m.group(2))
            names = [re.sub(r"\s+#.*", "", n).strip().strip("'\"") for n in names]
            bibs = [base / n for n in names if n]
        text = text[front.end():]
    text = MD_CODE_RE.sub(" ", text)
    return [k.rstrip(".:") for k in MD_KEY_RE.findall(text)], bibs, text


def collect(path: Path, extra_bibs: list[Path] = ()) -> tuple[list[Entry], list[str]]:
    """Entries to check, plus warnings for the user."""
    path = Path(path)
    if path.suffix == ".bib":
        return list(parse_bib(path).values()), []
    if path.suffix not in (".tex", ".md"):
        raise ValueError(f"unsupported file type {path.suffix!r}: expected .bib, .tex or .md")
    text = path.read_text(encoding="utf-8-sig")
    keys, bibs, text = (_tex_refs if path.suffix == ".tex" else _md_refs)(text, path.parent)
    warnings, known = [], {}
    for bib in [*bibs, *map(Path, extra_bibs)]:
        if bib.is_file():
            known.update(parse_bib(bib))
        else:
            warnings.append(f"bibliography {bib} not found")
    entries = []
    for key in dict.fromkeys(keys):  # unique, in order of first citation
        if key == "*":  # \nocite{*}
            entries += [e for k, e in known.items() if k not in keys]
        elif key:
            entries.append(known.get(key) or Entry(key=key, missing=True))
    seen = {e.doi for e in entries}
    for m in DOI_RE.finditer(text):
        doi = clean_doi(m.group())
        if doi not in seen:
            seen.add(doi)
            entries.append(Entry(key=doi, doi=doi))
    return entries, warnings


# ---------------------------------------------------------------- resolving


class NotCached(Exception):
    pass


class LookupFailed(Exception):
    pass


class _FailureSpy(logging.Handler):
    """refchecker returns None both for "not found" and for "network gave up"; only its log tells
    them apart. ponytail: matches its "Failed to ..." messages; if upstream rewords them,
    test_network_failure_is_not_cached fails."""

    failed = False

    def emit(self, record):
        if record.getMessage().startswith("Failed to"):
            self.failed = True


_spy = _FailureSpy()
_rc_log = logging.getLogger("refchecker.checkers")
_rc_log.addHandler(_spy)
_rc_log.setLevel(logging.DEBUG)
_rc_log.propagate = False  # retry chatter becomes one note per entry instead of stderr noise


class Cache:
    """One JSON file per lookup. Negative results are stored too, so a fabricated DOI
    stays NOT FOUND offline. Failed lookups are never stored."""

    def __init__(self, root: Path, offline: bool = False):
        self.root, self.offline = Path(root), offline

    def get(self, service: str, method: str, query: str, fetch):
        name = hashlib.sha256(f"{method}|{query}".encode()).hexdigest()[:32]
        path = self.root / service / f"{name}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))["response"]
        except FileNotFoundError:
            pass
        except (ValueError, KeyError):  # truncated or hand-edited file: treat as a miss and overwrite
            if self.offline:
                raise NotCached(f"{service}: unreadable cache file {path}")
        if self.offline:
            raise NotCached(f"{service}: not in cache")
        _spy.failed = False
        try:
            response = fetch()
        except Exception as e:  # anything escaping refchecker (odd JSON, bad Retry-After) is a failed lookup
            raise LookupFailed(f"{service}: lookup failed ({type(e).__name__}: {e})") from e
        if _spy.failed:
            raise LookupFailed(f"{service}: lookup failed (network?)")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        record = {"service": service, "method": method, "query": query, "response": response}
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)  # atomic: an interrupted run never leaves a half-written file
        return response


def _from_crossref(w: dict) -> dict:
    title = w.get("title") or ""
    author = (w.get("author") or [{}])[0]
    years = set()
    for k in ("published-print", "published-online", "published", "issued"):
        parts = (w.get(k) or {}).get("date-parts") or [[None]]
        if parts[0] and parts[0][0]:
            years.add(parts[0][0])
    return {
        "source": "crossref",
        "doi": (w.get("DOI") or "").lower(),
        "title": title[0] if isinstance(title, list) and title else title or "",
        "first_author": author.get("family") or author.get("name") or "",
        "years": sorted(years),
    }


def _from_openalex(w: dict) -> dict:
    authors = w.get("authorships") or []
    return {
        "source": "openalex",
        "doi": (w.get("doi") or "").lower().removeprefix("https://doi.org/"),
        "title": w.get("title") or w.get("display_name") or "",
        "first_author": (authors[0].get("author") or {}).get("display_name", "") if authors else "",
        "years": [w["publication_year"]] if w.get("publication_year") else [],
    }


class Resolver:
    def __init__(self, cache: Cache):
        self.cache = cache
        self.services = [
            ("crossref", CrossRefReferenceChecker(), _from_crossref),
            ("openalex", OpenAlexReferenceChecker(), _from_openalex),
        ]
        for _, client, _ in self.services:
            client.headers["User-Agent"] = USER_AGENT  # no mailto: no address in the request

    def by_doi(self, doi: str, notes: list[str]) -> dict | None:
        """Crossref first, OpenAlex as fallback. Notes collect skipped or failed services."""
        for service, client, norm in self.services:

            def fetch():
                raw = client.get_work_by_doi(doi)
                if raw == {}:  # a 200 without a work record: not an answer, so not a cacheable "not found"
                    raise ValueError("response had no work record")
                return norm(raw) if raw else None

            try:
                rec = self.cache.get(service, "doi", doi, fetch)
            except (NotCached, LookupFailed) as e:
                notes.append(str(e))
                continue
            if rec:
                return rec
        return None

    def by_title(self, title: str, notes: list[str]) -> list[dict]:
        # ponytail: refchecker returns [] both for "no hits" and for a reply without an items list,
        # so an odd search reply is cached as "no hits"; fix upstream if it shows up in practice
        found = []
        for service, client, norm in self.services:
            try:
                found += self.cache.get(
                    service, "search", title, lambda: [norm(w) for w in client.search_works(title, None, 5)]
                )
            except (NotCached, LookupFailed) as e:
                notes.append(str(e))
                continue
            if any(_title_sim(title, r["title"]) >= TITLE_OK for r in found):
                break
        return found


def _title_sim(a: str, b: str) -> float:
    return round(compare_titles_with_latex_cleaning(a, b), 3) if a and b else 0.0


# ---------------------------------------------------------------- scoring


def score(entry: Entry, rec: dict) -> tuple[dict, list[str]]:
    """Per-field scores (None = not comparable) and a note for each field that disagrees."""
    s = {
        "title": _title_sim(entry.title, rec["title"]) if entry.title and rec["title"] else None,
        "first_author": is_name_match(entry.first_author, rec["first_author"])
        if entry.first_author and rec["first_author"]
        else None,
        "year": entry.year in rec["years"] if entry.year and rec["years"] else None,
    }
    bad = []
    if s["title"] is not None and s["title"] < TITLE_OK:
        bad.append(f"title differs ({s['title']:.2f}); record: {rec['title']!r}")
    if s["first_author"] is False:
        bad.append(f"first author differs; record: {rec['first_author']!r}")
    if s["year"] is False:
        bad.append(f"year differs; record: {', '.join(map(str, rec['years']))}")
    return s, bad


def check(entry: Entry, resolver: Resolver) -> dict:
    out = {"key": entry.key, "status": "NOT FOUND", "doi": entry.doi or None, "title": entry.title or None,
           "matched": None, "scores": None, "notes": []}
    notes = out["notes"]
    if entry.missing:
        notes.append("cite key has no bibliography entry")
        return out
    if entry.doi:
        rec = resolver.by_doi(entry.doi, notes)
        if rec:
            out["scores"], bad = score(entry, rec)
            out.update(status="MISMATCH" if bad else "OK", matched=rec)
            notes += bad
            return out
        if notes:  # some service could not answer: the DOI is unverified, not shown to be dead
            return out
        notes.append("DOI not found in Crossref or OpenAlex")
    if not entry.title:
        if not entry.doi:
            notes.append("no DOI or title to look up")
        return out
    cands = resolver.by_title(entry.title, notes)
    best = max(cands, key=lambda r: _title_sim(entry.title, r["title"]), default=None)
    if best is None or _title_sim(entry.title, best["title"]) < TITLE_FOUND:
        notes.append("no record with a matching title")
        return out
    out["scores"], bad = score(entry, best)
    out["matched"] = best
    if entry.doi:
        bad.insert(0, f"cited DOI does not resolve; title matches DOI {best['doi'] or '(none)'}")
    out["status"] = "MISMATCH" if bad else "OK"
    notes += bad
    return out


def run(path: Path, cache_dir: Path, offline: bool = False, extra_bibs: list[Path] = ()) -> dict:
    entries, warnings = collect(path, extra_bibs)
    resolver = Resolver(Cache(cache_dir, offline))
    results = [check(e, resolver) for e in entries]
    counts = Counter(r["status"] for r in results)
    return {
        "tool": "claimguard refs",
        "version": __version__,
        "input": str(path),
        "offline": offline,
        "summary": {s: counts.get(s, 0) for s in STATUSES},
        "warnings": warnings,
        "entries": results,
    }


def table(report: dict) -> str:
    def cut(s, n):
        s = s or ""
        return s if len(s) <= n else s[: n - 1] + "…"

    rows = [f"{'STATUS':<10} {'KEY':<24} {'TITLE':<44} NOTE"]
    for r in report["entries"]:
        title = r["title"] or (r["matched"] or {}).get("title")
        rows.append(f"{r['status']:<10} {cut(r['key'], 24):<24} {cut(title, 44):<44} {'; '.join(r['notes'])}")
    rows.append("  ".join(f"{s}: {n}" for s, n in report["summary"].items()))
    return "\n".join([*(f"warning: {w}" for w in report["warnings"]), *rows])
