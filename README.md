# ArsenicRAG

Research code accompanying the manuscript on evidence retrieval for the treatment of arsenic-bearing copper smelter waste.

- `preprocess/` — LaSeP layout-aware preprocessing of user-supplied documents.
- `extract_graph/` — CLEAR-KG event extraction, validation, and optional Neo4j storage.
- `rag/` — Bilingual query expansion, rule selection, graph candidate ranking, evidence assembly, and generation prompt construction.
- `evaluation/` — Backend utilities for retrieval metrics, paired retrieval review, and answer scoring.

## Run locally

Use Python 3.10+ for preprocessing and graph extraction, and Node.js 20+ for the rule and evaluation modules. Commands below start from the indicated subdirectory.

### LaSeP

From `preprocess/`:

```sh
python -m pip install -r requirements.txt
python main.py --input /path/to/documents --output /path/to/markdown --no-compression
```

Use PDF, DOCX, TXT, or Markdown inputs. Convert legacy DOC files to DOCX first.

### CLEAR-KG

From `extract_graph/`:

```sh
python -m pip install -r requirements.txt
python event_main.py --no-write /path/to/document.md
```

Set `ZHIPU_API_KEY` in the environment or in a local `.env` file. The default extraction model is `glm-5.3`. To store extracted events, set `NEO4J_URI`, `NEO4J_USERNAME`, and `NEO4J_PASSWORD` for your own Neo4j database and omit `--no-write`.

### Rules, generation, and evaluation

From the repository root, run `node demo.js` to exercise the rules, prompt assembly, and retrieval metrics on synthetic inputs. It requires no credentials.

For live use, pass the document query variants and the graph query and preferred relationships to your own retrieval clients. Supply the returned passages and graph facts to `buildContext` and send the messages from `applyExpertPolicy` to your generation model. The repository contains the rule and scoring logic. Live retrieval and judging require independently configured services, a document index, graph data, and reference judgments.

The demo illustrates the interfaces with one synthetic evidence item. It does not reproduce the manuscript experiments. For ranked retrieval at the paper's cutoff, use `ragEvaluation.evaluate` with `k: 10`. The separate `graphRetrievalMetrics` utility uses a fixed cutoff of 9 and is retained as a backend utility.
