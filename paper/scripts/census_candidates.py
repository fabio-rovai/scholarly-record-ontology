#!/usr/bin/env python3
"""Candidate search for the census, as fixed in paper/census/preregistration.yaml (candidate_search).

Collects titles, DOIs, dates and abstracts only. Writes one JSONL per source to paper/census/candidates/
and a merged, de-duplicated paper/census/candidates_merged.jsonl.

    python3 paper/scripts/census_candidates.py europepmc|arxiv|datacite|crossref|openalex|merge
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, "..", "census", "candidates")
UA = "sro-census/0.1"
START, CUTOFF = "2023-01-01", "2026-12-20"
import html
# Pre-filter (preregistration.yaml candidate_search.prefilter): drop notice-style titles, keep records about retraction as a subject.
ITEM=re.compile(r"""^\W*(retracted|retraction|withdrawn|withdrawal|expression of concern|erratum|corrigendum|correction|notice of retraction|retracted article|retraction (note|notice|statement))\s*[:\-–—.]|^\W*retraction (note|notice|statement) (to|for|on|of)\b|^\W*retraction of\s*["“'‘]|^\W*\[(retracted|retraction|withdrawn)[^\]]*\]|\[(retracted|retraction|withdrawn)[^\]]*\]\s*\.?\s*$|^\W*(retracted article|notice of retraction|statement of retraction|retraction statement)\b|^\W*(retraction|retraction notice|retracted)\W*$|^\W*retraction of [\w\-]+ et al""", re.I)
META=re.compile(r"(retracted (papers?|publications?|articles?|studies|literature|research|works?|trials?|preprints?|items|records|science)|retractions\b|retraction (rates?|notices|data|database|watch|status|reasons?)|post-?retraction|citations? (to|of) retracted)", re.I)
REG=re.compile(r"(retraction watch|crossref|openalex|pubmed|europe pmc|medline|web of science|scopus|dimensions|lens\.org|semantic scholar)", re.I)
def clean(s): return html.unescape(re.sub(r'<[^>]+>',' ',s or ''))
def keep(r):
  t=clean(r.get('title')).strip(); a=clean(r.get('abstract'))
  if ITEM.search(t): return False
  if r['source']=='datacite': return bool(META.search(t)) or (bool(META.search(a)) and bool(REG.search(t+' '+a)))
  return bool(META.search(t+' '+a))


def get(url, tries=5, accept="application/json"):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))
            print("retry", i + 1, e, file=sys.stderr)


def write(name, rows):
    os.makedirs(OUTDIR, exist_ok=True)
    p = os.path.join(OUTDIR, name + ".jsonl")
    with open(p, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(name, len(rows), "->", p)


def norm_doi(v):
    if not v:
        return None
    v = v.strip().lower()
    v = re.sub(r"^https?://(dx\.)?doi\.org/", "", v)
    return v if v.startswith("10.") else None


def europepmc():
    q = ('(TITLE:(retracted OR retraction OR retractions) OR ABSTRACT:(retracted OR retraction OR retractions)) '
         'AND (OpenAlex OR Crossref OR "Retraction Watch" OR "Retracted Publication") '
         'AND FIRST_PDATE:[2023-01-01 TO 2026-12-20] '
         'NOT PUB_TYPE:"Retraction of Publication" NOT PUB_TYPE:"Retracted Publication"')
    rows, cursor = [], "*"
    while True:
        u = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urllib.parse.urlencode(
            {"query": q, "format": "json", "resultType": "core", "pageSize": 1000, "cursorMark": cursor}))
        d = json.loads(get(u))
        for r in d.get("resultList", {}).get("result", []):
            rows.append({"source": "europepmc", "id": r.get("id"), "src": r.get("source"),
                         "doi": norm_doi(r.get("doi")), "title": r.get("title"),
                         "date": r.get("firstPublicationDate"), "venue": (r.get("journalInfo") or {}).get("journal", {}).get("title") or r.get("bookOrReportDetails", {}).get("publisher"),
                         "pubtypes": (r.get("pubTypeList") or {}).get("pubType"), "abstract": r.get("abstractText"),
                         "pmcid": r.get("pmcid"), "hitCount": d.get("hitCount")})
        nxt = d.get("nextCursorMark")
        if not nxt or nxt == cursor or not d.get("resultList", {}).get("result"):
            break
        cursor = nxt
        time.sleep(0.5)
    write("europepmc", rows)


def arxiv():
    rows, start, step = [], 0, 500
    q = "abs:retracted OR abs:retraction OR abs:retractions"
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    while True:
        u = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(
            {"search_query": q, "start": start, "max_results": step, "sortBy": "submittedDate", "sortOrder": "descending"})
        root = ET.fromstring(get(u, accept="application/atom+xml"))
        ents = root.findall("a:entry", ns)
        if not ents:
            break
        stop = False
        for e in ents:
            pub = (e.findtext("a:published", default="", namespaces=ns) or "")[:10]
            if pub < START:
                stop = True
                continue
            if pub > CUTOFF:
                continue
            rows.append({"source": "arxiv", "id": e.findtext("a:id", namespaces=ns),
                         "doi": norm_doi(e.findtext("x:doi", namespaces=ns)),
                         "title": " ".join((e.findtext("a:title", namespaces=ns) or "").split()),
                         "date": pub, "abstract": " ".join((e.findtext("a:summary", namespaces=ns) or "").split()),
                         "categories": [c.get("term") for c in e.findall("a:category", ns)]})
        if stop or len(ents) < step:
            break
        start += step
        time.sleep(3.5)
    write("arxiv", rows)


def datacite():
    rows = []
    q = "(titles.title:retract* OR descriptions.description:retract*) AND publicationYear:[2023 TO 2026]"
    for rt in ["Dataset", "Text", "Software"]:
        url = "https://api.datacite.org/dois?" + urllib.parse.urlencode(
            {"query": q, "resource-type-id": rt.lower(), "page[size]": 1000, "page[cursor]": 1,
             "fields[dois]": "doi,titles,descriptions,publicationYear,created,publisher,types,relatedIdentifiers"})
        while url:
            d = json.loads(get(url))
            for r in d.get("data", []):
                a = r.get("attributes", {})
                rows.append({"source": "datacite", "doi": norm_doi(a.get("doi")), "title": ((a.get("titles") or [{}])[0]).get("title"),
                             "date": a.get("created", "")[:10], "year": a.get("publicationYear"), "venue": a.get("publisher"),
                             "type": (a.get("types") or {}).get("resourceTypeGeneral"),
                             "abstract": " ".join(x.get("description", "") for x in (a.get("descriptions") or []) if isinstance(x, dict))[:4000],
                             "related": [x.get("relatedIdentifier") for x in (a.get("relatedIdentifiers") or [])][:20]})
            url = (d.get("links") or {}).get("next")
            time.sleep(0.5)
    write("datacite", rows)


def crossref():
    rows = []
    for qq in ["retracted publications", "retraction"]:
        cursor, got = "*", 0
        while got < 2000:
            u = "https://api.crossref.org/works?" + urllib.parse.urlencode(
                {"query.bibliographic": qq, "filter": "from-pub-date:2023-01-01,until-pub-date:2026-12-20",
                 "rows": 1000, "cursor": cursor, "select": "DOI,title,type,issued,container-title,abstract,created"})
            d = json.loads(get(u))["message"]
            items = d.get("items", [])
            if not items:
                break
            for it in items:
                t = " ".join(it.get("title") or [])
                rows.append({"source": "crossref", "query": qq, "doi": norm_doi(it.get("DOI")), "title": t,
                             "type": it.get("type"), "date": (it.get("created") or {}).get("date-time", "")[:10],
                             "venue": " ".join(it.get("container-title") or []), "abstract": it.get("abstract")})
            got += len(items)
            cursor = d.get("next-cursor")
            time.sleep(1)
    rows = [r for r in rows if r["title"] and re.search(r"retract", r["title"], re.I)]
    write("crossref", rows)


OPENALEX_QUERIES = [
    'title_and_abstract.search:"retracted papers"|"retracted publications"|"retracted articles"|"retracted literature"|"retracted studies"|"retracted research"|"retracted works"|"retracted trials"',
    'title_and_abstract.search:"post-retraction"|"post retraction"',
    'title_and_abstract.search:"retraction watch"',
    'title_and_abstract.search:"retraction notices"|"retraction rates"|"retraction rate"|"retraction data"|"retraction database"|"retraction status"|"retraction reasons"|"citations to retracted"',
    'title_and_abstract.search:retractions,title_and_abstract.search:Crossref|OpenAlex|PubMed|Scopus|"Web of Science"|"Retraction Watch"|Dimensions',
]


def openalex():
    rows = []
    for qi, q in enumerate(OPENALEX_QUERIES):
        flt = q + ",from_publication_date:2023-01-01,to_publication_date:2026-12-20,type:!retraction"
        page = 1
        while page <= 50:
            u = "https://api.openalex.org/works?" + urllib.parse.urlencode(
                {"filter": flt, "per-page": 200, "page": page,
                 "select": "id,doi,display_name,publication_date,type,primary_location,abstract_inverted_index"})
            for attempt in range(8):
                try:
                    d = json.loads(get(u, tries=1))
                    break
                except Exception as e:  # noqa: BLE001
                    print("openalex wait", attempt + 1, e, file=sys.stderr)
                    time.sleep(15 * (attempt + 1))
            else:
                raise SystemExit("openalex: gave up on " + u)
            res = d.get("results", [])
            if not res:
                break
            for r in res:
                inv = r.get("abstract_inverted_index") or {}
                words = sorted(((i, w) for w, ix in inv.items() for i in ix))
                src = ((r.get("primary_location") or {}).get("source") or {}).get("display_name")
                rows.append({"source": "openalex", "query": qi, "id": r.get("id"), "doi": norm_doi(r.get("doi")),
                             "title": r.get("display_name"), "date": r.get("publication_date"), "type": r.get("type"),
                             "venue": src, "abstract": " ".join(w for _, w in words)[:4000], "count": d["meta"]["count"]})
            if len(res) < 200:
                break
            page += 1
            time.sleep(4)
        time.sleep(6)
    write("openalex", rows)


def merge():
    seen, out = {}, []
    for f in sorted(os.listdir(OUTDIR)):
        if not f.endswith(".jsonl"):
            continue
        for line in open(os.path.join(OUTDIR, f)):
            r = json.loads(line)
            t = r.get("title") or ""
            if not keep(r):
                continue
            key = r.get("doi") or re.sub(r"\W+", "", t.lower())[:120]
            tkey = re.sub(r"\W+", "", t.lower())[:120]
            k = seen.get(key) or seen.get(tkey)
            if k is not None:
                out[k]["sources"] = sorted(set(out[k]["sources"]) | {r["source"]})
                if not out[k].get("abstract") and r.get("abstract"):
                    out[k]["abstract"] = r["abstract"]
                if not out[k].get("doi") and r.get("doi"):
                    out[k]["doi"] = r["doi"]
                continue
            r["sources"] = [r["source"]]
            seen[key] = seen[tkey] = len(out)
            out.append(r)
    p = os.path.join(OUTDIR, "..", "candidates_merged.jsonl")
    with open(p, "w") as fh:
        for i, r in enumerate(out):
            r["cid"] = "C%04d" % (i + 1)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("merged", len(out), "->", os.path.abspath(p))




SNOWBALL_SEEDS = ["10.31222/osf.io/gvfk5_v5", "10.55835/6441e5cae04dbe5586d06a5f", "10.1177/01655515251322478",
                  "10.5281/zenodo.14004525"]


def snowball_citing():
    """Works citing the seed papers (preregistration candidate_search.snowball, citing half), via OpenAlex."""
    rows = []
    for doi in SNOWBALL_SEEDS:
        time.sleep(4)
        try:
            w = json.loads(get("https://api.openalex.org/works/doi:" + doi + "?select=id,display_name,cited_by_count"))
        except Exception as e:  # noqa: BLE001
            print("seed not found", doi, e, file=sys.stderr)
            continue
        wid = w["id"].rsplit("/", 1)[-1]
        print(doi, wid, w.get("cited_by_count"), file=sys.stderr)
        page = 1
        while True:
            time.sleep(4)
            u = "https://api.openalex.org/works?" + urllib.parse.urlencode(
                {"filter": "cites:" + wid, "per-page": 200, "page": page,
                 "select": "id,doi,display_name,publication_date,type,primary_location,abstract_inverted_index"})
            d = json.loads(get(u))
            res = d.get("results", [])
            for r in res:
                inv = r.get("abstract_inverted_index") or {}
                words = sorted(((i, x) for x, ix in inv.items() for i in ix))
                rows.append({"source": "snowball_citing", "seed": doi, "id": r.get("id"), "doi": norm_doi(r.get("doi")),
                             "title": r.get("display_name"), "date": r.get("publication_date"), "type": r.get("type"),
                             "venue": ((r.get("primary_location") or {}).get("source") or {}).get("display_name"),
                             "abstract": " ".join(x for _, x in words)[:4000]})
            if len(res) < 200:
                break
            page += 1
    write("snowball_citing", rows)


if __name__ == "__main__":
    {"europepmc": europepmc, "arxiv": arxiv, "datacite": datacite, "crossref": crossref,
     "openalex": openalex, "snowball_citing": snowball_citing, "merge": merge}[sys.argv[1]]()
