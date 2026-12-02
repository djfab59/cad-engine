# CAD Engine — CAO Paramétrique, Viewer 3D & Slicer OrcaSlicer

Suite Docker headless pour concevoir des pièces paramétriques avec **build123d**, les visualiser dans un **viewer 3D Web (Three.js)**, les trancher avec **OrcaSlicer CLI** et les envoyer optionnellement vers **Moonraker/Klipper** (avec gestion d'alimentation optionnelle via Jeedom).

## Architecture (3 conteneurs)
- **`cad-engine`** : Python + `build123d` + générateur d'aperçus 4 vues (`export_part`, `export_assembly`).
- **`orca-slicer`** : OrcaSlicer headless + API HTTP interne (`/slice`, `/import-stl`, `/delete`) + miniatures PNG embarquées.
- **`cad-web`** : Portail FastAPI + viewer 3D + mode Mesurer + prévisualisation G-code + interface OrcaSlicer.

## Installation rapide (sur un autre serveur)

1. **Copier les fichiers d'exemple :**
   ```bash
   cp .env.example .env
   cp printers.example.json printers.json
   ```
2. **Adapter `.env` et `printers.json` :**
   - `PROJECTS_DIR` : dossier contenant vos projets (`<projet>/design.py` et `<projet>/output/`).
   - `printers.json` : déclarez vos imprimantes (`id`, `name`, `short_name`, `profile` dans `slicer/profiles/`, `accelerations`, et optionnellement `moonraker_url` et `power`).
   - Si `moonraker_url` est vide/absent, le portail fonctionne en mode téléchargement `.gcode`.
   - Si `power` ou Jeedom n'est pas configuré, les boutons d'alimentation sont masqués.
3. **Démarrer :**
   - **En local (sans Traefik, port `8000`) :**
     ```bash
     docker compose -f compose.yaml -f compose.local.example.yaml up -d --build
     ```
   - **Derrière Traefik (réseau externe `proxy`) :**
     ```bash
     docker compose up -d --build
     ```

## Tests automatisés

```bash
python3 tests/run_all.py
```
(Ou avec tests E2E contre la stack Docker en cours : `python3 tests/run_all.py --live`)
