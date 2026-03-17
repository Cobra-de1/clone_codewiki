# CodeWiki to Markdown Export

`clone_codewiki.py` is a Python script designed to fetch Google CodeWiki repositories and save every page as a plain `.md` file in a local folder (default: `markdowns/`). It also extracts SVG diagrams and generates a combined markdown file for the entire project.

## Features

- **Full Repository Export**: Fetches all pages from a CodeWiki repo.
- **Hierarchy Preservation**: Maintains page levels and order using numeric prefixes (e.g., `01-introduction.md`).
- **Diagram Extraction**: Automatically extracts SVG diagrams and saves them to a `diagrams/` subfolder.
- **Combined Markdown**: Generates a single markdown file containing all pages in order.
- **Front Matter**: Adds YAML front matter (title, description, repo, commit, level, anchor) to each file.
- **Raw Data**: Saves a cleaned version of the RPC response as `_raw.json`.

## Installation

The script requires `httpx` for making HTTP requests.

```bash
pip install httpx
```

## Usage

You can provide a full CodeWiki URL, a GitHub URL, or just the `owner/repo` string.

```bash
# Using a CodeWiki URL
python clone_codewiki.py https://codewiki.google/github.com/v8/v8

# Using owner/repo
python clone_codewiki.py v8/v8

# Specifying an output directory
python clone_codewiki.py v8/v8 --out ./my-markdowns

# Verbose mode for debugging
python clone_codewiki.py v8/v8 --verbose
```

## Technical Details: RPC Structure

The script interacts with the `BoqAngularSdlcAgentsUi` data endpoint. After stripping the XSSI prefix `)]}'\n` and unpacking the `wrb.fr` frame, the decoded JSON logic follows this structure:

```json
[
  ["v8/v8", "57497798e134a3333e4fc85c28a115a2327b0d0f"],   ← [repo, commit]
  [
    [
      "v8/v8 Overview",                 // [0] title        (str)
      1,                                // [1] level        (int, 1-based)
      "An overview of the repository",  // [2] description  (str)
      null,                             // [3] anchor       (str | null)
      "The V8 JavaScript engine...",    // [4] markdown     (str) ← the content
      "The V8 JavaScript engine...",    // [5] summary      (str, shorter duplicate)
      1,                                // [6] diagramCount (int)
      [                                 // [7] diagrams list
        [
          [None, caption, desc],        //   [0] metadata
          None,                         //   [1]
          [dot_source, svg_string]      //   [2] ← SVG lives here
        ]
      ],
      None,                             // [8]
      "#v8v8-overview"                  // [9] anchor
    ],
    ...
  ]
]
```

### Key Differences from MCP/Standard Docs

-   `frame[0]` is a list `[repo, commit]`, not just a commit string.
-   `page[3]` is often null (anchor).
-   `page[4]` contains the actual **markdown body**.
-   `page[5]` is often a summary.
-   `page[7]` contains the nested diagram SVGs.

---
_Built for researchers and developers working with Google CodeWiki._
