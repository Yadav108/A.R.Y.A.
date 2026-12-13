"""Memory graph (arya/memory/graph.py): storage, linking, multi-hop recall, stable vectors, tools, prompt."""
import asyncio
import hashlib
import sqlite3

import numpy as np
import pytest

from arya.core import confirm, llm, policy, undo
from arya.memory import graph


def _hash_embed(text):
    """A deterministic stand-in for MiniLM: bag of hashed words, 384 values."""
    v = np.zeros(graph.DIM, dtype=np.float32)
    for w in text.lower().replace("(", " ").replace(")", " ").replace(":", " ").replace(";", " ").split():
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % graph.DIM] += 1.0
    return v


@pytest.fixture
def g(tmp_path, monkeypatch):
    monkeypatch.setattr(graph, "DB_OVERRIDE", tmp_path / "graph.db")
    monkeypatch.setattr(graph, "_embed_override", _hash_embed)
    undo.clear()
    confirm.cancel()
    yield graph
    undo.clear()
    confirm.cancel()


# ── Storage ───────────────────────────────────────────────────────────────────

def test_remember_merges_instead_of_replacing(g):
    g.remember("Anna", "person", properties={"facts": ["my lab partner"]})
    g.remember("anna ", properties={"facts": ["likes chess"], "email": "anna@example.org"})
    node = g.get("ANNA")
    assert node["type"] == "person" and node["label"] == "Anna"
    assert node["properties"] == {"facts": ["my lab partner", "likes chess"], "email": "anna@example.org"}
    assert g.count() == 1


def test_link_never_resets_existing_nodes(g):
    g.remember("Anna", "person", properties={"facts": ["my lab partner"]})
    g.link("Anna", "works on", "KiCad board")
    assert g.get("Anna")["type"] == "person" and g.get("Anna")["properties"]["facts"] == ["my lab partner"]
    assert g.get("KiCad board")["type"] == "thing"                  # created on the fly
    g.link("Anna", "works_on", "KiCad board", weight=3)             # same edge again: weight updated, no duplicate
    hit = g.recall("Anna lab partner", top_k=1)[0]
    assert hit["connections"] == [{"from": "Anna", "relation": "works on", "to": "KiCad board", "weight": 3.0,
                                   "hops": 1}]
    with pytest.raises(ValueError):
        g.link("Anna", "is", "anna")


def test_recall_follows_depth_hops_both_ways(g):
    g.remember("Anna", "person", properties={"facts": ["my lab partner"]})
    g.link("Anna", "works on", "KiCad board")
    g.link("KiCad board", "uses", "STM32")
    g.link("Tom", "reviews", "STM32")
    one = g.recall("Anna lab partner", top_k=1, depth=1)[0]["connections"]
    two = g.recall("Anna lab partner", top_k=1, depth=2)[0]["connections"]
    three = g.recall("Anna lab partner", top_k=1, depth=3)[0]["connections"]
    assert [c["to"] for c in one] == ["KiCad board"]
    assert {(c["from"], c["to"], c["hops"]) for c in two} == {("Anna", "KiCad board", 1), ("KiCad board", "STM32", 2)}
    assert ("Tom", "STM32", 3) in {(c["from"], c["to"], c["hops"]) for c in three}


def test_forget_removes_node_edges_and_vector(g):
    g.remember("Tom", "person")
    g.link("Tom", "reviews", "STM32")
    assert g.forget("tom") and not g.forget("tom")
    with sqlite3.connect(g.db_path()) as c:
        assert c.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 1          # only STM32's
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_vectors_are_float32_blobs(g):
    g.remember("Anna", "person")
    with sqlite3.connect(g.db_path()) as c:
        blob, model = c.execute("SELECT vector, model FROM embeddings").fetchone()
    assert isinstance(blob, bytes) and len(blob) == graph.DIM * 4 and model == "test"


def test_rows_from_another_model_are_re_embedded_not_compared(g):
    g.remember("Anna", "person", properties={"facts": ["my lab partner"]})
    with sqlite3.connect(g.db_path()) as c:
        c.execute("UPDATE embeddings SET model = 'old-model', vector = ?", (np.ones(10, np.float32).tobytes(),))
    hits = g.recall("Anna lab partner", top_k=1)
    assert hits and hits[0]["entity"] == "anna" and hits[0]["score"] > 0.5
    with sqlite3.connect(g.db_path()) as c:
        assert c.execute("SELECT model FROM embeddings").fetchone()[0] == "test"


def test_prompt_block_takes_three_clear_matches_only(g, monkeypatch):
    for name in ("Anna", "Tom", "Lena", "Omar"):
        g.remember(name, "person", properties={"facts": [f"{name} plays chess at the club"]})
    g.remember("Kitchen", "place", properties={"facts": ["has a gas oven"]})
    monkeypatch.setattr(graph, "PROMPT_MIN_SCORE", 0.3)
    block = g.prompt_block("who plays chess at the club")
    assert block.count("\n  - ") == 3 and "Kitchen" not in block
    assert g.prompt_block("quantum chromodynamics lecture") == ""


# ── Tools and the gate ───────────────────────────────────────────────────────

def test_remember_and_recall_tools(g):
    said = asyncio.run(llm._dispatch_tool("remember_fact", {"name": "Anna", "kind": "person", "fact": "my lab partner",
                                                            "related_to": "KiCad board", "relation": "works on"}))
    assert said == "Remembered: Anna — my lab partner; Anna works on KiCad board."
    found = asyncio.run(llm._dispatch_tool("recall_memory", {"query": "Anna lab partner"}))
    assert found.startswith("From memory: Anna (person): my lab partner. Anna works on KiCad board")
    assert asyncio.run(llm._dispatch_tool("recall_memory", {"query": "zzz qqq"})) == "Nothing in memory about zzz qqq."


def test_remember_can_be_undone(g):
    g.remember("Anna", "person", properties={"facts": ["my lab partner"]})
    asyncio.run(llm._dispatch_tool("remember_fact", {"name": "Anna", "fact": "moved to Munich",
                                                     "related_to": "Munich", "relation": "lives in"}))
    assert "moved to Munich" in g.get("Anna")["properties"]["facts"] and g.get("Munich")
    asyncio.run(undo.undo_last())
    assert g.get("Anna")["properties"]["facts"] == ["my lab partner"] and g.get("Munich") is None


def test_forget_goes_through_the_gate(g):
    g.remember("Tom", "person")

    async def model_calls():
        policy.begin_turn("forget about Tom")
        await llm._execute_tool("forget_memory", {"name": "Tom", "confirmed": True})
    with pytest.raises(policy.ConfirmationRequired) as asked:
        asyncio.run(model_calls())
    assert "Forget everything I remembered about Tom?" in asked.value.question
    assert g.get("Tom") is not None                              # not before the yes
    assert asyncio.run(confirm.resolve(True)).startswith("Forgotten") and g.get("Tom") is None


def test_recall_asks_first_in_cloud_mode():
    assert policy.needs_confirmation("recall_memory", {}, cloud_mode=True)
    assert not policy.needs_confirmation("recall_memory", {}, cloud_mode=False)


@pytest.mark.parametrize("message, tools", [
    ("what do you know about Anna?", True), ("forget about Tom", True),
    ("what do you remember about me", False), ("do you remember that film we watched?", False),
    ("I always forget the parallel axis theorem", False),
])
def test_keywords_offer_the_tools_only_for_memory_questions(message, tools):
    assert llm._keyword_needs_tool(message) is tools


# ── Stable vectors with the real model (the Ultron bug this port fixes) ──────

FIELDS = ["marine biology", "medieval history", "quantum optics", "jazz piano", "organic chemistry", "rock climbing",
          "tax law", "volcanology", "beekeeping", "ancient Greek", "machine learning", "pottery", "astrophysics",
          "sign language", "glass blowing", "urban planning", "cryptography", "ballet", "soil science",
          "Japanese calligraphy", "epidemiology", "sailing", "metallurgy", "film editing", "ornithology",
          "game theory", "violin making", "paleontology", "cardiology", "wine tasting", "robotics", "linguistics",
          "chess openings", "oceanography", "bookbinding", "neuroscience", "beer brewing", "architecture",
          "forensic accounting", "glaciology", "puppetry", "statistics", "dentistry", "falconry", "typography",
          "seismology", "perfume making", "archery", "virology", "origami"]
NAMES = ["Ada", "Ben", "Cara", "Dev", "Ela", "Finn", "Gita", "Hugo", "Ines", "Jon", "Kai", "Lena", "Milo", "Nora",
         "Omar", "Pia", "Quinn", "Rosa", "Sven", "Tara", "Uma", "Vik", "Wren", "Xia", "Yusuf", "Zoe", "Arno", "Bea",
         "Cyril", "Dora", "Emil", "Fay", "Gus", "Hana", "Ivo", "Jana", "Kurt", "Lior", "Maja", "Nils", "Olga", "Piet",
         "Rhea", "Saul", "Tess", "Ugo", "Vera", "Wim", "Yara", "Zeno"]
KITCHEN = ["sourdough starter", "cast iron skillet", "garam masala", "pressure cooker", "kimchi jar", "pasta machine",
           "saffron risotto", "chili oil", "bamboo steamer", "miso soup", "paella pan", "tortilla press",
           "lemon curd", "dumpling dough", "pickled ginger", "falafel mix", "coconut curry", "rye crackers",
           "maple syrup", "masa harina", "tahini sauce", "matcha whisk", "pesto jar", "ramen broth", "goulash pot",
           "biscotti tin", "ghee", "harissa paste", "ricotta cheese", "tempura batter", "wok spatula", "fish sauce",
           "baguette tray", "panna cotta", "kombucha scoby", "pierogi", "chutney", "waffle iron", "gnocchi board",
           "curry leaves", "rice cooker", "chimichurri", "bao buns", "polenta", "fondue set", "tamarind paste",
           "mochi", "borscht", "salsa verde", "naan dough"]


@pytest.fixture
def real(tmp_path, monkeypatch):
    try:
        from arya.core.embedder import load_embedder
        load_embedder()
    except Exception as exc:                    # pragma: no cover - only without the model files
        pytest.skip(f"MiniLM not available: {exc}")
    monkeypatch.setattr(graph, "DB_OVERRIDE", tmp_path / "graph.db")
    monkeypatch.setattr(graph, "_embed_override", None)
    yield graph


def test_old_results_survive_new_vocabulary(real):
    for name, field in zip(NAMES, FIELDS):
        real.remember(name, "person", properties={"facts": [f"studies {field}"]})
    owner = {field: name.lower() for name, field in zip(NAMES, FIELDS)}
    # Paraphrases MiniLM does match. (It misses "birds" -> "ornithology": a limit of the small model, not of
    # the graph; this test is about results staying put when new nodes arrive.)
    queries = {"who studies volcanoes and lava?": owner["volcanology"],
               "who knows about dinosaur fossils?": owner["paleontology"],
               "who plays jazz on the piano?": owner["jazz piano"], "who keeps bees?": owner["beekeeping"],
               "who studies earthquakes?": owner["seismology"]}
    first = {q: real.recall(q, top_k=3) for q in queries}
    for q, who in queries.items():
        assert who in [h["entity"] for h in first[q]], (q, [(h["entity"], h["score"]) for h in first[q]])
    with sqlite3.connect(real.db_path()) as c:
        before = dict(c.execute("SELECT node_id, vector FROM embeddings").fetchall())

    for item in KITCHEN:                                         # 50 more, words never seen before
        real.remember(item, "thing", properties={"facts": [f"in the kitchen cupboard, used for {item}"]})
    assert real.count() == 100

    with sqlite3.connect(real.db_path()) as c:
        after = dict(c.execute("SELECT node_id, vector FROM embeddings").fetchall())
    assert all(after[k] == v for k, v in before.items())         # stored vectors didn't move
    for q, who in queries.items():
        again = real.recall(q, top_k=3)
        assert again[0]["entity"] == first[q][0]["entity"] and again[0]["score"] == first[q][0]["score"]
        assert who in [h["entity"] for h in again]
