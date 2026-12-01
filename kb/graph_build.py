"""Part 5 — Build a knowledge graph in three layers.

  (a) deterministic  free, exact, from crawl metadata (no LLM):
        Page -IN_SECTION-> Section        Page -NEXT-> Page        Page -LINKS_TO-> Page
        Page -MENTIONS-> Symbol           Symbol -MEMBER_OF-> Object (Chart.load -> Chart)
  (b) llm            ontology-constrained triple extraction, one call per page (strong model):
        only ENTITY_TYPES and RELATIONS below are accepted; every triple must carry an evidence
        quote that really occurs in the page (cheap anti-hallucination check)
  (c) derived        computed from (a)+(b): Entity -MENTIONED_IN-> Page, Page -RELATED-> Page
  (stretch) similar  Entity -SIMILAR_TO-> Entity of the same type that co-occur on the same pages

    python -m kb.graph_build --no-llm      # layer (a) only, instant
    python -m kb.graph_build               # all layers (~110 strong calls, cached)

Outputs: out/graph.json (node-link), out/graph.graphml (Gephi/yEd), out/triples.jsonl.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from itertools import combinations

import networkx as nx

from . import config, llm
from .crawl import load_pages

ENTITY_TYPES = ["Feature", "Method", "Option", "Event", "Library", "Mode", "Component", "Value"]
RELATIONS = {
    "REQUIRES": "X needs Y to work (dependency, prerequisite, call order)",
    "CONFIGURED_BY": "X is controlled or enabled by option/method Y",
    "DEFAULT_IS": "the default value or behaviour of X is Y",
    "ALTERNATIVE_TO": "Y can be used instead of X",
    "REPLACED_BY": "X was removed or deprecated and Y replaces it",
    "INCOMPATIBLE_WITH": "X does not work together with Y, or is ignored while Y is active",
    "IGNORES": "X does not take Y into account",
    "PART_OF": "X is a sub-feature or component of Y",
}
TRIPLE_FILE = config.OUT / "triples.jsonl"

EXTRACT_SYSTEM = f"""You extract a knowledge graph from one page of the Graph Nexus JavaScript SDK docs.
Allowed entity types: {", ".join(ENTITY_TYPES)}.
Allowed relations (use ONLY these):
{chr(10).join(f"- {r}: {d}" for r, d in RELATIONS.items())}
Reply with a JSON array and nothing else. Each item:
{{"head": "...", "head_type": "...", "relation": "...", "tail": "...", "tail_type": "...",
  "evidence": "<verbatim quote from the page, at most 25 words>"}}
Rules: at most 12 triples, most important first. Use canonical names: API calls as written in the
docs without parentheses (chart.layout, GraphNexus.mode), options by name (selfLinks), features by
their page name (map mode, 3D view, PDF export). Skip anything not stated on the page."""


# -------------------------------------------------------------------- helpers
def canon(name: str) -> str:
    """Normalise an entity name to a node id: 'Chart.layout()' -> 'chart.layout'."""
    name = re.sub(r"[`'\"]", "", name).strip()
    name = re.sub(r"\(.*?\)$", "", name).strip()
    return re.sub(r"\s+", " ", name).lower()


def evidence_ok(evidence: str, page_text: str, min_overlap: float = 0.7) -> bool:
    """True if the quote really comes from the page: exact substring (whitespace/case-insensitive)
    or at least `min_overlap` of its words appear in the page."""
    norm = lambda s: re.sub(r"\s+", " ", s.lower()).strip()
    ev, page = norm(evidence), norm(page_text)
    if len(ev) < 8:
        return False
    if ev in page:
        return True
    words = re.findall(r"[a-z0-9.]+", ev)
    page_words = set(re.findall(r"[a-z0-9.]+", page))
    return bool(words) and sum(w in page_words for w in words) / len(words) >= min_overlap


# ------------------------------------------------------------------ (a) layer
def deterministic_layer(g: nx.MultiDiGraph, pages: list[dict]) -> None:
    """Add Page, Section, Symbol and Object nodes and the five deterministic edge types.

    Node ids: "page:<slug>", "section:<name>", "sym:<Chart.load>", "obj:<Chart>".
    Node attributes: type (Page/Section/Symbol/Object), label; pages also get title and section.
    Edge attributes: relation, layer="deterministic", source=<page slug or "api">.
    Only add NEXT / LINKS_TO edges to pages that exist in `pages`.
    """
    slugs = {page["slug"] for page in pages}
    for page in pages:
        slug, section = page["slug"], page.get("section", "")
        node = f"page:{slug}"
        section_node = f"section:{section}"
        g.add_node(node, type="Page", label=page["title"], title=page["title"], section=section)
        g.add_node(section_node, type="Section", label=section)
        g.add_edge(node, section_node, relation="IN_SECTION", layer="deterministic", source=slug)
        successor = page.get("next")
        if successor in slugs:
            g.add_edge(node, f"page:{successor}", relation="NEXT", layer="deterministic", source=slug)
        for link in dict.fromkeys(page.get("links", [])):
            if link in slugs:
                g.add_edge(node, f"page:{link}", relation="LINKS_TO", layer="deterministic", source=slug)
        for symbol in dict.fromkeys(page.get("symbols", [])):
            symbol_node = f"sym:{symbol}"
            g.add_node(symbol_node, type="Symbol", label=symbol)
            g.add_edge(node, symbol_node, relation="MENTIONS", layer="deterministic", source=slug)
            owner, dot, _ = symbol.partition(".")
            if dot and owner:
                owner_node = f"obj:{owner}"
                g.add_node(owner_node, type="Object", label=owner)
                if not g.has_edge(symbol_node, owner_node):
                    g.add_edge(symbol_node, owner_node, relation="MEMBER_OF",
                               layer="deterministic", source="api")


# ------------------------------------------------------------------ (b) layer
def extract_triples(page: dict) -> list[dict]:
    """Call the strong model with EXTRACT_SYSTEM on one page and return only VALID triples:
    relation in RELATIONS, both entity types in ENTITY_TYPES, non-empty head/tail,
    evidence_ok(...) True. Add "source": page slug to every triple."""
    return _extract_triples_with_stats(page)[0]


def _extract_triples_with_stats(page: dict) -> tuple[list[dict], dict]:
    prompt = (f"Title: {page['title']}\nSlug: {page['slug']}\nSection: {page.get('section', '')}"
              f"\n\n{page['markdown']}")
    rows = llm.parse_json(llm.chat(prompt, system=EXTRACT_SYSTEM, tier="strong", response_shape="array"))
    if not isinstance(rows, list):
        response = llm.chat(prompt, system=EXTRACT_SYSTEM, tier="strong", max_tokens=1800,
                            response_shape="array")
        rows = llm.parse_json(response)
    invalid_response = not isinstance(rows, list)
    if not isinstance(rows, list):
        rows = []
    valid = []
    stats = {"candidates": len(rows), "invalid_ontology": 0, "invalid_evidence": 0,
             "invalid_response": int(invalid_response)}
    for row in rows:
        if not isinstance(row, dict):
            stats["invalid_ontology"] += 1
            continue
        keys = ("head", "head_type", "relation", "tail", "tail_type")
        fields = {key: row[key].strip() for key in keys if isinstance(row.get(key), str)}
        if (len(fields) != len(keys) or not canon(fields["head"]) or not canon(fields["tail"])
                or fields["relation"] not in RELATIONS or fields["head_type"] not in ENTITY_TYPES
                or fields["tail_type"] not in ENTITY_TYPES):
            stats["invalid_ontology"] += 1
            continue
        evidence = row.get("evidence")
        if not isinstance(evidence, str) or not evidence_ok(evidence, page["markdown"]):
            stats["invalid_evidence"] += 1
            continue
        valid.append({**fields, "evidence": evidence.strip(), "source": page["slug"]})
    return valid, stats


def llm_layer(g: nx.MultiDiGraph, pages: list[dict]) -> list[dict]:
    # Each completed model response is already in the LLM cache. Replay those requests
    # to reproduce complete validation and usage totals on every build or restart.
    print(f"  extracting triples from {len(pages)} pages with {config.WORKERS} workers ...")
    triples = []
    totals = Counter(candidates=0, invalid_ontology=0, invalid_evidence=0)
    for accepted, validation in llm.imap(_extract_triples_with_stats, pages):
        triples.extend(accepted)
        totals.update(validation)
    g.graph["triple_validation"] = {**totals, "pages_counted": len(pages)}

    temp = TRIPLE_FILE.with_suffix(".tmp")
    temp.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in triples), encoding="utf-8")
    temp.replace(TRIPLE_FILE)
    symbols = {canon(d["label"]): n for n, d in g.nodes(data=True) if d.get("type") == "Symbol"}
    for t in triples:
        ids = []
        for name, typ in ((t["head"], t["head_type"]), (t["tail"], t["tail_type"])):
            key = canon(name)
            node = symbols.get(key) or f"ent:{key}"     # reuse the API symbol node when names match
            if node not in g:
                g.add_node(node, type=typ, label=name)
            ids.append(node)
        g.add_edge(ids[0], ids[1], relation=t["relation"], layer="llm", source=t["source"], evidence=t["evidence"])
    return triples


# ------------------------------------------------------------------ (c) layer
def derived_layer(g: nx.MultiDiGraph, min_shared: int = 2) -> None:
    """Add computed edges:
      * Entity -MENTIONED_IN-> Page for every llm-layer edge (both endpoints -> page:<source>),
        once per (entity, page) pair.
      * Page -RELATED-> Page (both directions) when two pages share >= min_shared Symbol/Entity
        neighbours; attribute weight = number shared.
    Use layer="derived".
    """
    pages_by_entity = defaultdict(set)
    mentions = set()
    for head, tail, edge in g.edges(data=True):
        if edge["relation"] == "MENTIONS":
            pages_by_entity[tail].add(head)
        if edge.get("layer") == "llm":
            page = f"page:{edge['source']}"
            if page in g:
                mentions.update(((head, page), (tail, page)))
    for entity, page in sorted(mentions):
        pages_by_entity[entity].add(page)
        g.add_edge(entity, page, relation="MENTIONED_IN", layer="derived", source=page[5:])
    shared = Counter(pair for pages in pages_by_entity.values() for pair in combinations(sorted(pages), 2))
    for (left, right), weight in sorted(shared.items()):
        if weight >= min_shared:
            g.add_edge(left, right, relation="RELATED", layer="derived", source=left[5:], weight=weight)
            g.add_edge(right, left, relation="RELATED", layer="derived", source=right[5:], weight=weight)


# --------------------------------------------------------- stretch: similar layer
def similar_layer(g: nx.MultiDiGraph, min_jaccard: float = 0.5, min_pages: int = 3) -> int:
    """Stretch goal (not graded by tests): Entity -SIMILAR_TO-> Entity, both directions.

    Two Symbol/Entity nodes of the SAME type are similar when they appear on overlapping sets of
    pages: Jaccard(pages(a), pages(b)) >= min_jaccard, and each appears on >= min_pages pages.
    pages(x) = sources of MENTIONS edges into x  ∪  targets of MENTIONED_IN edges out of x.
    Edge attributes: relation="SIMILAR_TO", layer="similar", weight=round(jaccard, 2), source="similar".
    Returns the number of similar pairs (each pair adds two edges).
    Only runs with `python -m kb.graph_build --similar`, so the default graph stays unchanged.
    """
    # Part 5 — TODO: (stretch) Jaccard of the page sets of same-type concepts
    raise NotImplementedError("TODO(Part 5): (stretch) Jaccard of the page sets of same-type concepts")


# ------------------------------------------------------------------- build
def build(use_llm: bool = True, limit: int | None = None,
          similar: bool = False) -> tuple[nx.MultiDiGraph, dict]:
    pages = load_pages()[:limit] if limit else load_pages()
    g = nx.MultiDiGraph()
    llm.reset_usage()
    deterministic_layer(g, pages)
    if use_llm:
        llm_layer(g, pages)
    derived_layer(g)
    if similar:
        similar_layer(g)
    u = llm.reset_usage()
    save(g)
    stats = {"nodes": g.number_of_nodes(), "edges": g.number_of_edges(),
             "node_types": dict(Counter(d.get("type") for _, d in g.nodes(data=True)).most_common()),
             "relations": dict(Counter(d["relation"] for *_, d in g.edges(data=True)).most_common()),
             "layers": dict(Counter(d["layer"] for *_, d in g.edges(data=True))),
             "calls": u.calls, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
             "llm_seconds": round(u.seconds, 1), "cost_usd": round(u.cost_usd(), 4)}
    if use_llm:
        stats["triple_validation"] = g.graph["triple_validation"]
    if use_llm and not limit:
        from .compile_wiki import _save_index_cost
        _save_index_cost("graph", stats)
    if limit:
        print(f"  WARNING: out/graph.json now holds only {len(pages)} pages (smoke test, cost not recorded). "
              "Run `python -m kb.graph_build` without --limit before graph_rag or the benchmark.")
    return g, stats


# node-link JSON names the edge endpoints "source"/"target" by default, which would overwrite the
# edge attribute source=<page slug> on save and drop it on load. Store the endpoints under other keys.
_ENDPOINTS = {"source": "from", "target": "to"}


def save(g: nx.MultiDiGraph) -> None:
    data = nx.node_link_data(g, edges="edges", **_ENDPOINTS)
    (config.OUT / "graph.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    flat = nx.MultiDiGraph()
    for n, d in g.nodes(data=True):
        flat.add_node(n, **{k: str(v) for k, v in d.items()})
    for u, v, d in g.edges(data=True):
        flat.add_edge(u, v, **{k: str(v_) for k, v_ in d.items()})
    nx.write_graphml(flat, config.OUT / "graph.graphml")


def load() -> nx.MultiDiGraph:
    path = config.OUT / "graph.json"
    if not path.exists():
        raise SystemExit("out/graph.json missing: run `python -m kb.graph_build` first")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["edges"] and "from" not in data["edges"][0]:
        raise SystemExit("out/graph.json uses the old format, which lost each edge's source page: rerun "
                         "`python -m kb.graph_build` (extracted triples are cached, so no new LLM calls)")
    return nx.node_link_graph(data, directed=True, multigraph=True, edges="edges", **_ENDPOINTS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-llm", action="store_true", help="deterministic + derived layers only")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--similar", action="store_true", help="stretch: add SIMILAR_TO edges")
    args = ap.parse_args()
    _, stats = build(use_llm=not args.no_llm, limit=args.limit, similar=args.similar)
    print(json.dumps(stats, indent=2))
