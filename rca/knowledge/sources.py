"""Build the documentation part of the knowledge base from the original documents.

  python -m rca.knowledge.sources build    download, extract, write spec.md and impl.md
  python -m rca.knowledge.sources check    exit 1 if those files differ from the originals

kb/sources/manifest.json lists every document (URL, version, licence, SHA-256) and,
for every entry, the section and the exact phrases where its excerpt starts and ends.
The text of an entry is copied from the document; only page breaks, markup and
indentation are removed. A document whose hash changed, or a phrase that is missing
or ambiguous, stops the build. Titles and retrieval tags are ours, and so are the
entries with "own_text", which describe this project.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import textwrap
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ..paths import KB_SOURCES, REPO

DOCS = os.path.join(REPO, "build", "kb-documents")  # not in git
FILES = {"spec": "spec.md", "impl": "impl.md"}
TAGS = ("layer", "protocol", "states", "signals", "causes")


# ---------------------------------------------------------------- documents
def fetch(doc_id, doc, folder):
    """The document's bytes, from the local copy if there is one."""
    path = os.path.join(folder, doc_id)
    if os.path.exists(path):
        with open(path, "rb") as f:
            data = f.read()
    else:
        if "local" in doc:
            with gzip.open(doc["local"]) as f:
                data = f.read()
        else:
            req = urllib.request.Request(doc["url"], headers={"User-Agent": "kb-builder"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != doc["sha256"]:
        raise ValueError(f"{doc_id}: SHA-256 is {got}, the manifest says {doc['sha256']}")
    if not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(data)
    return data.decode("utf-8", "replace")


def clean_rfc(t):
    """Drop page footers and headers; rejoin paragraphs they cut in two."""
    out, cut = [], False
    for line in t.replace("\r", "").replace("\f", "").split("\n"):
        line = line.rstrip()
        if re.search(r"\[Page \d+\]$", line):
            cut = True
            while out and not out[-1]:
                out.pop()
            continue
        if cut:
            if not line or re.match(r"^RFC \d+ .*\d{4}$", line):
                continue
            if out and re.search(r"[.:!?]$", out[-1]):
                out.append("")
            cut = False
        out.append(line)
    return "\n".join(out)


def clean_man(t):
    out = []
    for line in t.split("\n"):
        if line.startswith((".\\\"", "'\\\"")) or line in (".", "'"):
            continue
        m = re.match(r"^\.([A-Za-z]+)\s*(.*)$", line)
        if m:
            macro, arg = m.groups()
            if macro in ("BR", "BI", "RB", "IR", "B", "I", "IP", "SS", "SH"):
                parts = re.findall(r'"([^"]*)"|(\S+)', arg)
                sep = "" if macro in ("BR", "BI", "RB", "IR") else " "
                line = sep.join(a or b for a, b in parts)
                if macro in ("IP", "SS", "SH"):
                    out.append("")
            else:
                line = "" if macro in ("TP", "PP", "P", "sp", "RS", "RE") else arg
        line = re.sub(r"\\f(\(..|\[.*?\]|.)", "", line)
        out.append(line.replace("\\-", "-").replace("\\&", ""))
    return "\n".join(out)


def clean_rst(t):
    t = re.sub(r":[a-z:]+:`([^`<]+?)(?:\s*<[^>]*>)?`", r"\1", t)
    return re.sub(r"``?([^`\n]+)``?", r"\1", t)


def clean_xml(t):
    t = re.sub(r'<(?:ref|column|group)\b[^>]*?\b(?:column|name|title)="([^"]+)"[^>]*?/?>', r"\1", t)
    t = re.sub(r"<[^>]+>", "", t)
    return t.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def clean_comment(t):
    return re.sub(r"(?m)^ \* ?", "", t)


CLEAN = {"rfc": clean_rfc, "man": clean_man, "rst": clean_rst, "xml": clean_xml,
         "comment": clean_comment, "code": lambda t: t}


# ---------------------------------------------------------------- excerpts
def _find(text, phrase, start=0):
    """Spans of a phrase, whatever the line wrapping."""
    pat = r"\s+".join(re.escape(w) for w in phrase.split())
    return [m.span() for m in re.compile(pat).finditer(text, start)]


def excerpt(text, piece, where):
    if "strings" in piece:  # message formats in source code
        for s in piece["strings"]:
            if f'"{s}"' not in text:
                raise ValueError(f"{where}: not in the source code: {s}")
        return "\n".join(f"- {s}" for s in piece["strings"])
    starts = _find(text, piece["from"])
    if len(starts) != 1:
        raise ValueError(f"{where}: start phrase found {len(starts)} times: {piece['from']}")
    ends = _find(text, piece["to"], starts[0][0])
    if not ends:
        raise ValueError(f"{where}: end phrase not found: {piece['to']}")
    a, b = text.rfind("\n", 0, starts[0][0]) + 1, ends[0][1]
    lead = text[a:starts[0][0]]  # a phrase that starts mid-line keeps the paragraph's indentation
    body = textwrap.dedent((" " * len(lead) if not lead.strip() else re.match(r"\s*", lead).group())
                           + text[starts[0][0]:b])
    return re.sub(r"\n\s*\n+", "\n\n", "\n".join(x.rstrip() for x in body.split("\n"))).strip()


def render(manifest, folder):
    """{file name: contents} for the documentation partitions."""
    os.makedirs(folder, exist_ok=True)
    docs = manifest["documents"]
    with ThreadPoolExecutor(6) as ex:
        raw = dict(zip(docs, ex.map(lambda d: fetch(d, docs[d], folder), docs)))
    text = {d: CLEAN[docs[d]["format"]](raw[d]) for d in docs}
    out = {}
    for part, name in FILES.items():
        lines = ["# Generated by `python -m rca.knowledge.sources build` from manifest.json. Do not edit.",
                 "# Entry text is copied from the document named in its source line; '[...]' marks an omission.", ""]
        for e in manifest["entries"]:
            if e["partition"] != part:
                continue
            lines += [f"@@ id: {e['id']}", f"title: {e['title']}"]
            for k in TAGS:
                if e.get(k):
                    lines.append(f"{k}: {', '.join(e[k]) if isinstance(e[k], list) else e[k]}")
            if "own_text" in e:  # describes this project, so there is no document to quote
                lines += [f"source: {e['source']}", "", e["own_text"], ""]
                continue
            cites = [f"{docs[p['doc']]['title']}, {p['section']}" for p in e["text"]]
            lines.append("source: " + "; ".join(dict.fromkeys(cites)))
            lines.append("url: " + " ".join(dict.fromkeys(docs[p["doc"]]["url"] for p in e["text"])))
            lines += ["", "\n\n[...]\n\n".join(excerpt(text[p["doc"]], p, e["id"]) for p in e["text"]), ""]
        out[name] = "\n".join(lines)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca.knowledge.sources", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["build", "check"])
    ap.add_argument("--sources", default=KB_SOURCES, help="folder of manifest.json, spec.md and impl.md")
    ap.add_argument("--documents", default=DOCS, help="where downloaded originals are kept")
    a = ap.parse_args(argv)
    with open(os.path.join(a.sources, "manifest.json")) as f:
        manifest = json.load(f)
    try:
        files = render(manifest, a.documents)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    bad = 0
    for name, new in files.items():
        path = os.path.join(a.sources, name)
        if a.command == "build":
            with open(path, "w") as f:
                f.write(new)
        else:
            with open(path) as f:
                if f.read() != new:
                    bad += 1
                    print(f"{path} differs from the originals", file=sys.stderr)
    print(f"{len(manifest['entries'])} entries from {len(manifest['documents'])} documents: "
          + ("written" if a.command == "build" else f"{bad} file(s) differ" if bad else "all match"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
