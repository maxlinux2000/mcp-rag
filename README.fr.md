🇪🇸 [Español](README.md) · 🇬🇧 [English](README.en.md) · 🇫🇷 [Français](README.fr.md) · 🇮🇹 [Italiano](README.it.md) · 🇩🇪 [Deutsch](README.de.md)

# 📚 mcp-rag — une bibliothèque de documents locale pour votre IA

## Ce que ça fait

**DOC** (en jargon technique, un « RAG ») est la bibliothèque de votre IA : vous lui donnez vos PDF et textes et, avant de répondre, elle les consulte, comme si elle avait les livres ouverts sur la table. Elle répond avec vos documents, cite la page et n'invente rien.

Un serveur **MCP** local et multilingue qui transforme vos documents en une bibliothèque interrogeable par vos modèles d'IA.

- Indexe les fichiers **PDF, TXT et MD**. Les PDF numérisés et les photos (converties en PDF, avec recadrage automatique) passent par l'OCR.
- **Recherche hybride** : mots-clés + sémantique (bge-m3) avec *reranking* optionnel. Chaque résultat indique sa confiance pour que le modèle n'invente rien.
- **Interface web** propre (uniquement sur votre machine) pour importer des documents, chercher et vérifier. Elle existe en espagnol, anglais, français, italien et allemand et s'intègre au panneau 📚 de KASAII.
- Tout est local : vos documents ne quittent jamais votre ordinateur.

Documentation technique complète : [docs/referencia.md](docs/referencia.md) (en espagnol).

## Captures d'écran

![Recherche en espagnol, français et italien (l'interface suit la langue de KASAII).](assets/screens/1-es.png)
![Recherche en espagnol, français et italien (l'interface suit la langue de KASAII).](assets/screens/2-fr.png)
![Recherche en espagnol, français et italien (l'interface suit la langue de KASAII).](assets/screens/3-it.png)

## Installation depuis la boutique KASAII

Dans KASAII : **Boutique → 📚 DOC · Mes documents pour l'IA → Installer**. L'installation est légère (code et dépendances, quelques minutes) et ne demande jamais de mot de passe ni d'ouvrir un terminal.

KASAII télécharge aussi le modèle de recherche sémantique (bge-m3, ~0,6 Go) dans la même file, avec barre de progression : il n'y a rien d'autre à configurer. KASAII démarre et arrête le serveur ; il ne crée aucun service.

Ce que KASAII exécute pour vous :

```
bash install.sh --home <IA_DIR>/MCP/rag --no-service -y                                       # Linux et macOS
powershell -ExecutionPolicy Bypass -File install.ps1 -Target <IA_DIR>\MCP\rag -NoService      # Windows
```

On peut réinstaller par-dessus pour mettre à jour : documents, index, `config.env` et `mcp.json` sont conservés.

## Installation manuelle (Linux, macOS et Windows)

Il faut Python 3.10 ou supérieur. Récupérez le dépôt et lancez l'installateur de votre système :

| | |
| --- | --- |
| **Linux** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install.sh` |
| **macOS** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install-macos.command` |
| **Windows** | `git clone https://github.com/maxlinux2000/mcp-rag` · `install-windows.bat` |

- Linux: Il installe Tesseract et ocrmypdf pour vous (avec `apt`, en demandant le mot de passe uniquement ici) ; `--no-apt` ne touche pas au système.
- macOS: Avec Homebrew, il installe Python, Tesseract, ocrmypdf et llama.cpp s'ils manquent (`--no-brew` l'évite).
- Windows: Double-clic sur `install-windows.bat` (il utilise `winget` pour Python, Tesseract et llama.cpp s'ils manquent ; `--no-winget` l'évite).

Ensuite, ouvrez KASAII ou lancez `~/IA/MCP/rag/start-mcp-rag.sh` (Windows : `start-mcp-rag.bat`). L'interface web est sur `http://127.0.0.1:10010/` (si ce port est occupé, elle prend le suivant libre ; l'adresse réelle figure dans `mcp.json`). Désinstaller : `./install.sh --uninstall` (avec `--purge`, vos données sont aussi supprimées).

## Configuration initiale

Normalement il n'y a rien à faire : le modèle est déjà téléchargé. Si le moteur ou le modèle manque, le serveur l'indique avec **⚙ Configuration initiale** (`/setup`) :

1. **Moteur `llama-server`** (llama.cpp) : KASAII le fournit. Il est recherché à chaque démarrage (`LLAMA_SERVER` → `KASAII_LLAMA_SERVER` → moteur de KASAII → `~/IA/llama.cpp` → PATH) et détecté automatiquement dès qu'il apparaît.
2. **Modèle bge-m3** (~0,6 Go, licence MIT) : s'il n'est pas en place, le serveur le télécharge tout seul au démarrage, sans rien demander (avec la progression sur cet écran ; en cas d'échec, il réessaie toutes les 5 minutes ; `RAG_AUTO_DOWNLOAD=0` le désactive). Le reranker bge-reranker-v2-m3 (~0,6 Go, Apache-2.0) est facultatif et réservé aux GPU : bouton « Télécharger ».
3. Ensuite, le serveur démarre son `llama-server` (sur un port libre) et l'écran de configuration disparaît tout seul.

La recherche par mots-clés fonctionne déjà entre-temps. Si vous ne voulez pas de recherche sémantique, mettez `RAG_EMBED_MODEL=none` dans `config.env`.

**Empreinte du modèle :** l'index est lié au modèle qui l'a créé (taille et sha256 du fichier). Si le fichier du modèle change (une nouvelle version, par exemple), le serveur le signale, désactive la recherche sémantique (celle par mots-clés reste active) et propose « Recalculer les vecteurs avec ce modèle », sans refaire l'OCR.

## Outils

Outils MCP que le modèle peut utiliser :

- `search_knowledge`: cherche dans la bibliothèque et renvoie des passages avec document, page et confiance.
- `get_document_sections`: lit des sections ou des pages précises d'un document (ou un passage et ses voisins).
- `get_knowledge_index`: liste les documents indexés.
- `get_status`: état du serveur, de la recherche et de l'OCR.

## Prérequis

- Systèmes : Linux, macOS et Windows (x64 et ARM64).
- Python 3.10 ou supérieur (KASAII le fournit via `KASAII_PYTHON`).
- RAM : 4 Go. Disque : ~0,5 Go à l'installation et ~2 Go après la configuration initiale (modèles inclus).
- Facultatif, pour un OCR de qualité avec les accents : Tesseract et ocrmypdf. Sans eux, RapidOCR est utilisé (il perd les accents).
- Nécessite les droits d'administrateur, donc à installer vous-même (jamais fait pendant l'installation) : `sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-fra tesseract-ocr-ita tesseract-ocr-deu` (Debian/Ubuntu) ; `brew install ocrmypdf tesseract tesseract-lang` (macOS) ; l'installateur Tesseract de UB Mannheim (Windows).

## Licence

AGPL-3.0-or-later : texte complet dans [LICENSE](LICENSE). C'est la licence de PyMuPDF, que ce projet utilise dans le même processus. Si vous le distribuez ou le proposez comme service réseau, vous devez fournir le code source, avec vos modifications, à ses utilisateurs. KASAII ne fait que le lancer et lui parle en HTTP : il n'est donc pas concerné.

Composants tiers et leurs licences : [THIRD_PARTY.md](THIRD_PARTY.md).
