"""Offline tests on recorded Crossref/OpenAlex lookups in tests/fixtures/cache."""

import json
import shutil
from pathlib import Path

import pytest
import requests

from claimguard import cli, refs

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def cache(tmp_path):
    """A copy of the recorded cache, so no test can write into the repo or the user's cache."""
    return shutil.copytree(FIXTURES / "cache", tmp_path / "cache")


def statuses(report):
    return {e["key"]: e["status"] for e in report["entries"]}


def test_bib_offline_real_fabricated_and_mismatch(cache, tmp_path, capsys):
    out = tmp_path / "report.json"
    code = cli.main(["refs", str(FIXTURES / "refs.bib"), "--offline", "--cache-dir", str(cache), "--json", str(out)])
    report = json.loads(out.read_text())

    assert code == 1
    assert statuses(report) == {"lecun2015": "OK", "fabricated2023": "NOT FOUND", "silver2016": "MISMATCH"}
    real, fake, wrong = report["entries"]
    assert real["scores"] == {"title": 1.0, "first_author": True, "year": True}
    assert "DOI not found in Crossref or OpenAlex" in fake["notes"]
    assert wrong["scores"]["title"] < refs.TITLE_OK and wrong["scores"]["first_author"] is True
    assert wrong["matched"]["title"] == "Mastering the game of Go with deep neural networks and tree search"
    assert report["summary"] == {"OK": 1, "MISMATCH": 1, "NOT FOUND": 1}
    assert "MISMATCH   silver2016" in capsys.readouterr().out


def test_exit_zero_when_all_ok(cache, tmp_path):
    bib = tmp_path / "ok.bib"
    bib.write_text("@article{a, title={Deep learning}, author={LeCun, Y.}, year=2015, doi={10.1038/nature14539}}")
    assert cli.main(["refs", str(bib), "--offline", "--cache-dir", str(cache), "--json", str(tmp_path / "r.json")]) == 0


def test_markdown_keys_front_matter_and_bare_doi(cache):
    report = refs.run(FIXTURES / "paper.md", cache, offline=True)
    assert statuses(report) == {"lecun2015": "OK", "ghost2020": "NOT FOUND", "10.1038/nature16961": "OK"}


def test_tex_cites_comments_and_bibliography(cache):
    report = refs.run(FIXTURES / "paper.tex", cache, offline=True)
    # commented2020 sits after an unescaped % and must not count; \% must not start a comment
    assert statuses(report) == {"lecun2015": "OK", "silver2016": "MISMATCH", "ghost2020": "NOT FOUND"}


def test_offline_cache_miss_is_not_found_and_writes_nothing(tmp_path):
    bib = tmp_path / "x.bib"
    bib.write_text("@article{x, title={Some title}, doi={10.1000/never-looked-up}}")
    entry = refs.run(bib, tmp_path / "empty", offline=True)["entries"][0]
    assert entry["status"] == "NOT FOUND"
    assert "crossref: not in cache" in entry["notes"]
    assert not (tmp_path / "empty").exists()


def test_network_failure_is_not_cached(tmp_path, monkeypatch):
    """refchecker reports a dead network as None, like a 404. It must not be cached as NOT FOUND."""
    def down(*a, **k):
        raise requests.ConnectionError("network down")

    monkeypatch.setattr(requests, "get", down)
    monkeypatch.setattr("time.sleep", lambda s: None)
    bib = tmp_path / "x.bib"
    bib.write_text("@article{x, doi={10.1038/nature14539}}")
    entry = refs.run(bib, tmp_path / "cache")["entries"][0]
    assert entry["status"] == "NOT FOUND"
    assert entry["notes"] == ["crossref: lookup failed (network?)", "openalex: lookup failed (network?)"]
    assert not list((tmp_path).glob("cache/**/*.json"))


def test_user_agent_has_no_email():
    for _, client, _ in refs.Resolver(refs.Cache(Path("unused"))).services:
        assert client.headers["User-Agent"] == refs.USER_AGENT
    assert "@" not in refs.USER_AGENT and "mailto" not in refs.USER_AGENT


@pytest.mark.parametrize(
    "text, doi",
    [
        ("see https://doi.org/10.1038/nature14539).", "10.1038/nature14539"),
        ("doi:10.1016/S0140-6736(20)30183-5.", "10.1016/s0140-6736(20)30183-5"),
        ("(10.1000/abc;", "10.1000/abc"),
        ("no doi here, 10.12/short", ""),
        (r"10.1007/978-3-319-24574-4\_28", "10.1007/978-3-319-24574-4_28"),  # escaped _ in BibTeX
        ("10.1002/(SICI)1097-4636(199706)35:4<513::AID-JBM12>3.0.CO;2-N", "10.1002/(sici)1097-4636(199706)35:4<513::aid-jbm12>3.0.co;2-n"),
        ("<https://doi.org/10.1234/abc>", "10.1234/abc"),
        ("`10.1234/abc`", "10.1234/abc"),
        ("**doi:10.1234/abcdef**", "10.1234/abcdef"),
        ("see 10.1234/abcdef~\\cite{x}", "10.1234/abcdef"),
    ],
)
def test_clean_doi(text, doi):
    assert refs.clean_doi(text) == doi


def keys_of(tmp_path, name, text):
    f = tmp_path / name
    f.write_text(text, encoding="utf-8")
    return [e.key for e in refs.collect(f)[0]]


@pytest.mark.parametrize(
    "text, keys",
    [
        ("Mail [team@lab] or see [@real2020; -@other2021].", ["real2020", "other2021"]),
        ("@smith2004 says [-@doe2005]. Also @lee2001 [p. 3].", ["smith2004", "doe2005", "lee2001"]),
        ('```json\n{"dev": ["@types/node"]}\n```\nInline `[@decorator]` and [@real].', ["real"]),
    ],
)
def test_markdown_keys(tmp_path, text, keys):
    assert keys_of(tmp_path, "a.md", text) == keys


def test_markdown_bom_and_commented_bibliography(tmp_path):
    shutil.copy(FIXTURES / "refs.bib", tmp_path / "refs.bib")
    entries, warnings = refs.collect(_write(tmp_path / "a.md", "\ufeff---\nbibliography: refs.bib # main\n---\n[@lecun2015]\n"))
    assert warnings == [] and entries[0].title == "Deep Learning"


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "text, keys",
    [
        (r"\Cite{a} \Citet{b} \Citep{c} \Citeauthor{d}", ["a", "b", "c", "d"]),
        (r"\cites[p.~1]{a}[p.~2]{b} \parencites{c}{d}", ["a", "b", "c", "d"]),
        (r"\setcitestyle{authoryear,round} \citestyle{nature} \citetext{see \citealp{a}}", ["a"]),
        (r"\citep[see][p.~2]{a, b} {\bf not a key}", ["a", "b"]),
        ("line\\\\% \\cite{dropped}\n50\\% \\cite{kept}", ["kept"]),
        ("text % old 10.1234/abcdef\n\\cite{a}", ["a"]),
    ],
)
def test_tex_keys(tmp_path, text, keys):
    assert keys_of(tmp_path, "a.tex", text) == keys


def test_unsupported_file_type_exits_2(tmp_path):
    assert cli.main(["refs", str(tmp_path / "paper.docx"), "--offline"]) == 2


def test_latex_decoding_tolerates_malformed_input():
    assert refs._latex_text('Sch{\\"o}n') == "Schön"
    assert refs._latex_text("dangling {\\") == "dangling"  # strict decoding raises here


def lecun_bib(tmp_path):
    return _write(tmp_path / "one.bib", "@article{lecun2015, title={Deep learning}, author={LeCun, Yann}, year=2015, doi={10.1038/nature14539}}")


def test_unverified_doi_is_not_found_not_mismatch(cache, tmp_path):
    """DOI lookup could not run, title search would match: unverified, never 'DOI does not resolve'."""
    for f in (cache / "crossref").glob("*.json"):
        if json.loads(f.read_text())["query"] == "10.1038/nature14539":
            f.unlink()
    entry = refs.run(lecun_bib(tmp_path), cache, offline=True)["entries"][0]
    assert entry["status"] == "NOT FOUND"
    assert entry["notes"][0] == "crossref: not in cache"
    assert not any("does not resolve" in n for n in entry["notes"])


def test_corrupt_cache_file_is_a_miss(cache, tmp_path):
    for f in (cache / "crossref").glob("*.json"):
        f.write_text(f.read_text()[:40])
    entry = refs.run(lecun_bib(tmp_path), cache, offline=True)["entries"][0]
    assert entry["status"] == "NOT FOUND"  # offline: no usable record; online would refetch and overwrite
    assert entry["notes"][0].startswith("crossref: unreadable cache file")


class FakeResponse:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.mark.parametrize(
    "crossref",
    [
        FakeResponse(200, {"status": "error"}),  # no "message": refchecker returns {}
        FakeResponse(200, [1, 2]),  # refchecker raises AttributeError
        FakeResponse(429, {}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),  # refchecker int() fails
    ],
)
def test_odd_responses_are_failures_not_cached(tmp_path, monkeypatch, crossref):
    def get(url, **kw):
        return crossref if "crossref" in url else FakeResponse(404, {})

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr("time.sleep", lambda s: None)
    entry = refs.run(lecun_bib(tmp_path), tmp_path / "cache")["entries"][0]
    assert entry["status"] == "NOT FOUND"
    assert entry["notes"][0].startswith("crossref: lookup failed")
    assert not list((tmp_path / "cache").glob("crossref/*.json"))


def test_unwritable_report_path_exits_2(cache, tmp_path):
    args = ["refs", str(FIXTURES / "refs.bib"), "--offline", "--cache-dir", str(cache)]
    assert cli.main([*args, "--json", str(tmp_path / "missing-dir" / "r.json")]) == 2
