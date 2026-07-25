# Prompt Architect Node — ComfyUI

Port of the `prompt_architect.py` software into native ComfyUI nodes.
Same SQLite database, same Ollama prompts, same hybrid mix logic.

---

## Installation

```
ComfyUI/
└── custom_nodes/
    └── prompt_architect_node/      ← copy this folder here
        ├── __init__.py
        ├── prompt_architect_node.py
        └── README.md
```

Restart ComfyUI. The nodes will appear in the **Prompt Architect** category.

---

## Available Nodes

### 🎲 Prompt Architect — Random

**The main node.** On each Run, it randomly draws a prompt from the DB and outputs a JSON + the assembled string.

| Widget | Description |
| :--- | :--- |
| `db_path` | Path to `prompt_factory.db` (absolute or relative to ComfyUI) |
| `mode` | `random_mix`: each field (subject/style/lighting/technical) comes from a different prompt — hybrid mix just like in the original app. `full_prompt`: a single full random prompt. |
| `seed` | `0` = random on each run. Any other value = reproducible result. |

**Outputs:**

*   `json_output` — Full JSON with the 4 fields + `prompt_complet` + `db_count`
*   `prompt_complet` — String ready to be plugged into a KSampler / CLIP Text Encode node

---

### 🔬 Prompt Architect — Analyze & Save

Analyzes raw text via Ollama, structures it into 4 fields, and saves it to the DB.
Equivalent to the "Load Prompts" button from the original app, for a single prompt.

| Widget | Description |
| :--- | :--- |
| `raw_prompt` | Raw text to analyze |
| `db_path` | Path to the DB |
| `ollama_model` | Ollama model (e.g., `gemma4:31b`, `llama3:8b`) |
| `ollama_url` | Ollama API URL (default: `http://localhost:11434/api/generate`) |

**Output:** JSON with `status` (saved / duplicate / rejected), `db_count`, and the structured prompt.

---

### 📊 Prompt Architect — Stats

Displays the number of prompts and the size of the database.

---

## Minimal Workflow Example

```
[PromptArchitectRandom]
  db_path    = /home/user/prompt_factory.db
  mode       = random_mix
  seed       = 0
       │
       │ prompt_complet
       ▼
[CLIPTextEncode]  →  [KSampler]  →  [VAEDecode]  →  [SaveImage]
```

## Database Structure

Table `structured_prompts`:

| Column | Description |
| :--- | :--- |
| `subject` | Subject, character, action |
| `style` | Artistic style, artists |
| `lighting` | Mood, colors, lighting |
| `technical` | Camera parameters, engine, resolution |
| `raw_text` | Original text |
| `timestamp` | Insertion date |

The existing `prompt_architect.py` DB is **directly compatible** — same schema.

## Compatibility

*   ComfyUI stable & dev branches
*   Python 3.8+
*   Local Ollama (tested with `gemma4:31b`, compatible with any model)
*   No additional external dependencies (`sqlite3`, `requests`, `json` = stdlib / already in ComfyUI)
