# Prompt Architect Node — ComfyUI

Port du logiciel `prompt\_architect.py` en nodes ComfyUI natifs.  
Même BDD SQLite, mêmes prompts Ollama, même logique de mix hybride.

\---

## Installation

```
ComfyUI/
└── custom\_nodes/
    └── prompt\_architect\_node/      ← copier ce dossier ici
        ├── \_\_init\_\_.py
        ├── prompt\_architect\_node.py
        └── README.md
```

Redémarrer ComfyUI. Les nodes apparaissent dans la catégorie **Prompt Architect**.

\---

## Nodes disponibles

### 🎲 Prompt Architect — Random

**Le node principal.** À chaque Run, tire aléatoirement un prompt de la BDD et sort un JSON + la chaîne assemblée.

|Widget|Description|
|-|-|
|`db\_path`|Chemin vers `prompt\_factory.db` (absolu ou relatif à ComfyUI)|
|`mode`|`random\_mix` : chaque champ (subject/style/lighting/technical) vient d'un prompt différent — mix hybride comme dans l'app originale. `full\_prompt` : un seul prompt complet aléatoire.|
|`seed`|`0` = aléatoire à chaque run. Toute autre valeur = résultat reproductible.|

**Sorties :**

* `json\_output` — JSON complet avec les 4 champs + `prompt\_complet` + `db\_count`
* `prompt\_complet` — chaîne prête à brancher sur un node KSampler / CLIP Text Encode

\---

### 🔬 Prompt Architect — Analyze \& Save

Analyse un texte brut via Ollama, le structure en 4 champs et l'enregistre dans la BDD.  
Équivalent du bouton "Charger Prompts" de l'app originale, pour un prompt unique.

|Widget|Description|
|-|-|
|`raw\_prompt`|Texte brut à analyser|
|`db\_path`|Chemin vers la BDD|
|`ollama\_model`|Modèle Ollama (ex: `gemma4:31b`, `llama3:8b`)|
|`ollama\_url`|URL de l'API Ollama (défaut: `http://localhost:11434/api/generate`)|

**Sortie :** JSON avec `status` (saved / duplicate / rejected), `db\_count`, et le prompt structuré.

\---

### 📊 Prompt Architect — Stats

Affiche le nombre de prompts et la taille de la BDD.

\---

## Exemple de workflow minimal

```
\[PromptArchitectRandom]
  db\_path    = /home/user/prompt\_factory.db
  mode       = random\_mix
  seed       = 0
       │
       │ prompt\_complet
       ▼
\[CLIPTextEncode]  →  \[KSampler]  →  \[VAEDecode]  →  \[SaveImage]
```

## Structure de la BDD

Table `structured\_prompts` :

|Colonne|Description|
|-|-|
|`subject`|Sujet, personnage, action|
|`style`|Style artistique, artistes|
|`lighting`|Ambiance, couleurs, lumière|
|`technical`|Paramètres caméra, moteur, résolution|
|`raw\_text`|Texte original|
|`timestamp`|Date d'insertion|

La BDD existante de `prompt\_architect.py` est **directement compatible** — même schéma.

## Compatibilité

* ComfyUI stable \& dev branch
* Python 3.8+
* Ollama local (testé avec `gemma4:31b`, compatible tout modèle)
* Aucune dépendance externe supplémentaire (`sqlite3`, `requests`, `json` = stdlib / déjà dans ComfyUI)

