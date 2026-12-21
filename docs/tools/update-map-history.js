#!/usr/bin/env node
/**
 * update-map-history.js — met à jour l'historique git de la carte système.
 *
 * Pour chaque fichier suivi par la carte, lit dans un dépôt git :
 *   - le commit d'ajout ("added")
 *   - le dernier commit qui l'a modifié ("last changed")
 *   - les 3 commits les plus récents
 * puis réécrit le bloc entre les marqueurs MAP-HISTORY:BEGIN/END dans :
 *   - docs/SYSTEM_MAP.md   (§13, tableau)
 *   - docs/system-map.html (constante MAP_HISTORY)
 *
 * Usage :
 *   node docs/tools/update-map-history.js [--repo <chemin-du-depot>] [--dry-run]
 *
 * IMPORTANT : le dossier du projet n'est pas un dépôt git. Sans --repo,
 * le script échoue poliment en expliquant quoi faire. Pour utiliser :
 *   node docs/tools/update-map-history.js --repo "C:\ou\est\le\clone"
 * ou, recommandé : git init + commit local dans D:\prompt architect, puis
 * relancer sans --repo.
 */

const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

/* Fichiers suivis par la carte (chemins relatifs au dépôt). */
const MAP_FILES = [
  "prompt_architect_en.py",
  "character_attributes.py",
  "run.bat",
  "readme.txt",
  "README.md",
  "prompt_architect_manual_en.pdf",
  "node for comfyui/comfyui_prompt_architecte_DB/prompt_architect_node.py",
  "node for comfyui/comfyui_prompt_architecte_DB/__init__.py",
  "node for comfyui/comfyui_prompt_architecte_DB/README.md",
  "node for comfyui/readme.txt",
  "LICENSE",
  "screen_shot_1.png",
  "screen_shot_2.png",
  "screen_shot_3.png"
];

const DOCS_DIR = path.resolve(__dirname, "..");
const MD_PATH = path.join(DOCS_DIR, "SYSTEM_MAP.md");
const HTML_PATH = path.join(DOCS_DIR, "system-map.html");
const BEGIN = "<!-- MAP-HISTORY:BEGIN -->";
const END = "<!-- MAP-HISTORY:END -->";

function parseArgs() {
  const args = process.argv.slice(2);
  const out = { repo: null, dryRun: false };
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--repo" && args[i + 1]) { out.repo = args[++i]; }
    else if (args[i] === "--dry-run") { out.dryRun = true; }
    else {
      console.error("Option inconnue : " + args[i]);
      process.exit(2);
    }
  }
  return out;
}

function git(repo, ...args) {
  try {
    return execFileSync("git", ["-C", repo, ...args], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"]
    }).trim();
  } catch (e) {
    return "";
  }
}

function main() {
  const opts = parseArgs();
  const repo = opts.repo ? path.resolve(opts.repo) : process.cwd();

  /* Le dépôt existe-t-il ? */
  const inside = git(repo, "rev-parse", "--is-inside-work-tree");
  if (inside !== "true") {
    console.error(
      "Erreur : " + repo + " n'est pas un dépôt git.\n" +
      "Le dossier du projet n'est pas versionné en local (voir REL-01 dans SYSTEM_MAP.md).\n" +
      "Deux options :\n" +
      "  1) Cloner le dépôt GitHub puis relancer avec --repo :\n" +
      "       git clone https://github.com/lololerigolo60/Prompt-architect clone-temp\n" +
      "       node docs/tools/update-map-history.js --repo clone-temp\n" +
      "  2) Recommandé : mettre le projet sous git localement\n" +
      "       (git init + add + commit), puis relancer ce script sans --repo."
    );
    process.exit(1);
  }

  const head = git(repo, "rev-parse", "--short", "HEAD");
  const headDate = git(repo, "log", "-1", "--format=%ad", "--date=short");
  const rows = [];

  for (const f of MAP_FILES) {
    const exists = git(repo, "ls-files", "--", f);
    if (!exists) {
      rows.push({ file: f, added: "(absent du dépôt)", last: "(absent du dépôt)", recent: [] });
      continue;
    }
    const addedLog = git(repo, "log", "--format=%h (%ad) %s", "--date=short",
      "--diff-filter=A", "--follow", "--", f);
    const addedLines = addedLog ? addedLog.split("\n") : [];
    const added = addedLines.length ? addedLines[addedLines.length - 1] : "(introuvable)";
    const last = git(repo, "log", "-1", "--format=%h (%ad) %s", "--date=short", "--", f) || "(aucun)";
    const recent = git(repo, "log", "-3", "--format=%h", "--", f)
      ? git(repo, "log", "-3", "--format=%h", "--", f).split("\n")
      : [];
    rows.push({ file: f, added, last, recent });
  }

  const commits = git(repo, "log", "--format=%h %s", "-30").split("\n").filter(Boolean);

  /* Construit le bloc entre marqueurs (format markdown, compatible HTML). */
  let block = BEGIN + "\n";
  block += "_Généré par `docs/tools/update-map-history.js` le " +
    new Date().toISOString().slice(0, 10) +
    " — dépôt : HEAD `" + head + "` (" + headDate + ")._\n\n";
  block += "| Fichier | Ajouté | Dernier changement (repo) | Commits récents |\n";
  block += "|---|---|---|---|\n";
  for (const r of rows) {
    block += "| `" + r.file + "` | " + r.added + " | " + r.last + " | " +
      (r.recent.length ? r.recent.join(", ") : "—") + " |\n";
  }
  block += "\nCommits du dépôt (récent → ancien) : " +
    commits.map(c => "`" + c + "`").join(" · ") + "\n";
  block += END;

  function replaceBlock(filePath, transform) {
    if (!fs.existsSync(filePath)) {
      console.error("Fichier introuvable : " + filePath);
      process.exit(1);
    }
    const src = fs.readFileSync(filePath, "utf8");
    const i = src.indexOf(BEGIN);
    const j = src.indexOf(END);
    if (i === -1 || j === -1 || j < i) {
      console.error("Marqueurs MAP-HISTORY introuvables dans " + filePath);
      process.exit(1);
    }
    const out = src.slice(0, i) + transform(block) + src.slice(j + END.length);
    if (!opts.dryRun) fs.writeFileSync(filePath, out, "utf8");
    console.log((opts.dryRun ? "[dry-run] " + filePath : "Mis à jour : " + filePath));
  }

  replaceBlock(MD_PATH, b => b);
  /* Dans le HTML, le bloc vit dans la constante JS MAP_HISTORY (template
     literal) : on l'indente et on échappe les backticks éventuels. */
  replaceBlock(HTML_PATH, b => b.split("\n").map(l => "  " + l).join("\n")
    .replace(/\\/g, "\\\\").replace(/`/g, "\\`"));

  console.log("Terminé. " + rows.length + " fichiers suivis, HEAD " + head + ".");
}

main();