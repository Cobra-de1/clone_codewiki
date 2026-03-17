#!/usr/bin/env python3
"""
clone_codewiki.py
=================
Fetch a Google CodeWiki repo and save every page as a plain .md file.
See README.md for detailed documentation and RPC structure.
"""

import argparse
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path
from textwrap import dedent

import httpx

# ── Constants ──────────────────────────────────────────────────────────────────

CODEWIKI_BASE = "https://codewiki.google"
RPC_ENDPOINT  = "/_/BoqAngularSdlcAgentsUi/data/batchexecute"
RPC_XSSI      = ")]}'\n"
RPC_FETCH_ID  = "VSX6ub"

DEFAULT_TIMEOUT = 60
DEFAULT_RETRIES = 3
RETRY_DELAYS    = [0, 0.25, 0.5, 1.0]

HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
    "User-Agent":   "Mozilla/5.0 (compatible; clone_codewiki/1.0)",
    "Origin":       CODEWIKI_BASE,
    "Referer":      CODEWIKI_BASE + "/",
}


# ── CLI ────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Save a CodeWiki repo as Markdown files.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=dedent("""\
            Examples:
              python clone_codewiki.py https://codewiki.google/github.com/v8/v8
              python clone_codewiki.py v8/v8
              python clone_codewiki.py v8/v8 --out ./my-markdowns --verbose
        """),
    )
    p.add_argument("url",            help="CodeWiki URL, GitHub URL, or owner/repo")
    p.add_argument("--out",          default="markdowns",
                                     help="Output folder (default: ./markdowns)")
    p.add_argument("--timeout",      type=int, default=DEFAULT_TIMEOUT)
    p.add_argument("--retries",      type=int, default=DEFAULT_RETRIES)
    p.add_argument("--verbose", "-v", action="store_true")
    return p.parse_args()


# ── URL helpers ────────────────────────────────────────────────────────────────

def parse_repo(raw: str) -> str:
    raw = raw.strip().rstrip("/")
    raw = re.sub(r"^https?://", "", raw)
    raw = re.sub(r"^codewiki\.google/", "", raw)
    raw = re.sub(r"^github\.com/", "", raw)
    parts = raw.split("/")
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    raise ValueError(f"Cannot parse repo from: {raw!r}")


def slugify(title: str, index: int) -> str:
    slug = re.sub(r"[^\w\s-]", "", title.lower())
    slug = re.sub(r"[\s_-]+", "-", slug).strip("-") or "page"
    slug = slug[:60]  # cap to avoid OS filename length limit
    return f"{index:02d}-{slug}"


# ── RPC ────────────────────────────────────────────────────────────────────────

def _build_freq(rpc_id: str, payload: list) -> str:
    inner    = json.dumps(payload)
    envelope = json.dumps([[[rpc_id, inner, None, "generic"]]])
    return envelope


def _parse_batchexecute(raw: str, verbose: bool = False) -> list:
    """Strip XSSI and pull every wrb.fr frame out of the response body."""
    if raw.startswith(RPC_XSSI):
        raw = raw[len(RPC_XSSI):]

    if verbose:
        print(f"\n── raw RPC (first 800 chars) ──\n{raw[:800]}\n{'─'*40}")

    results = []
    for m in re.finditer(
        r'\["wrb\.fr"\s*,\s*"[^"]+"\s*,\s*"((?:[^"\\]|\\.)*)"',
        raw,
    ):
        payload_str = m.group(1)
        try:
            payload_str = payload_str.encode("utf-8").decode("unicode_escape")
        except Exception:
            pass
        try:
            results.append(json.loads(payload_str))
        except json.JSONDecodeError:
            results.append(payload_str)

    return results


def rpc_call(
    rpc_id:      str,
    payload:     list,
    timeout:     int  = DEFAULT_TIMEOUT,
    max_retries: int  = DEFAULT_RETRIES,
    verbose:     bool = False,
) -> object:
    url  = CODEWIKI_BASE + RPC_ENDPOINT
    body = urllib.parse.urlencode({
        "f.req": _build_freq(rpc_id, payload),
        "at": "", "": "",
    })

    last_err = None
    for attempt in range(max_retries + 1):
        if attempt:
            d = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
            print(f"  ↻ retry {attempt}/{max_retries} after {d}s …")
            time.sleep(d)
        try:
            with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=timeout) as c:
                r = c.post(url, content=body)
            if verbose:
                print(f"  HTTP {r.status_code}  body={len(r.text):,} bytes")
            if r.status_code == 200:
                frames = _parse_batchexecute(r.text, verbose=verbose)
                if frames:
                    return frames[0][0]
                return {"_raw": r.text}
            if r.status_code >= 500:
                last_err = f"HTTP {r.status_code}"
                continue
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        except httpx.TimeoutException as e:
            last_err = str(e)

    raise RuntimeError(f"RPC gave up after {max_retries} retries. Last: {last_err}")


# ── Parse pages ────────────────────────────────────────────────────────────────

def extract_pages(frame: object, verbose: bool = False) -> tuple[str, list[dict]]:
    """
    Parse the decoded wrb.fr frame into (commit_hash, pages).

    Confirmed live structure
    ------------------------
    frame[0]  → [repo_str, commit_str]        e.g. ["v8/v8", "57497798..."]
    frame[1]  → list of page entries, each:
        entry[0]  title        str
        entry[1]  level        int
        entry[2]  description  str
        entry[3]  anchor       str | null
        entry[4]  markdown     str   ← full page content
        entry[5]  summary      str   (shorter duplicate)
        entry[6]  diagramCount int
        entry[7]  diagrams     list  [[[meta], None, [dot_src, svg_str]], ...]
        entry[8]  None
        entry[9]  anchor       str   e.g. "#v8v8-overview"
    """
    if isinstance(frame, dict) and "_raw" in frame:
        return "unknown", []

    commit = "unknown"
    pages  = []

    try:
        if not isinstance(frame, list) or len(frame) < 2:
            raise ValueError(f"Unexpected frame type: {type(frame)}")

        # ── commit hash ───────────────────────────────────────────────────────
        header = frame[0]
        if isinstance(header, list) and len(header) >= 2:
            commit = str(header[1])
        elif isinstance(header, str):
            commit = header

        # ── page list ─────────────────────────────────────────────────────────
        page_list = frame[1]
        if not isinstance(page_list, list):
            raise ValueError(f"frame[1] is not a list: {type(page_list)}")

        for i, entry in enumerate(page_list):
            if not isinstance(entry, list):
                if verbose:
                    print(f"  ⚠ skipping non-list entry at index {i}: {type(entry)}")
                continue

            def _str(idx):  return str(entry[idx]) if len(entry) > idx and entry[idx] is not None else ""
            def _int(idx):
                if len(entry) <= idx or entry[idx] is None:
                    return 0
                try:
                    return int(entry[idx])
                except (TypeError, ValueError):
                    return 0

            pg = {
                "title":        _str(0) or f"Page {i+1}",
                "level":        _int(1),
                "description":  _str(2),
                "anchor":       _str(3),   # often null → ""
                "markdown":     _str(4),   # ← actual content lives here
                "diagramCount": _int(5),
            }

            # ── SVG extraction ────────────────────────────────────────────────
            # entry[7] = [[[meta], None, [dot_source, svg_string]], ...]
            svgs: list[str] = []
            diag_list = entry[7] if len(entry) > 7 and isinstance(entry[7], list) else []
            for diag_item in diag_list:
                if not isinstance(diag_item, list) or len(diag_item) < 3:
                    continue
                payload = diag_item[2]
                if not isinstance(payload, list):
                    continue
                for val in payload:
                    if isinstance(val, str) and (
                        val.lstrip().startswith("<?xml") or
                        val.lstrip().startswith("<svg")
                    ):
                        svgs.append(val)
                        break  # one SVG per diagram item
            pg["diagrams"] = svgs

            if verbose:
                md_preview = pg["markdown"][:80].replace("\n", " ")
                print(f"  [{i+1:02d}] level={pg['level']}  title={pg['title']!r}  "
                      f"md={len(pg['markdown'])}b  diagrams={len(svgs)}")
                if md_preview:
                    print(f"       preview: {md_preview}…")

            pages.append(pg)

    except Exception as e:
        print(f"⚠  Page extraction error: {e}")
        import traceback; traceback.print_exc()

    return commit, pages


# ── Write files ────────────────────────────────────────────────────────────────

def front_matter(pg: dict, repo: str, commit: str) -> str:
    def _esc(s): return s.replace('"', '\\"')
    return dedent(f"""\
        ---
        title: "{_esc(pg['title'])}"
        description: "{_esc(pg['description'])}"
        repo: "{repo}"
        commit: "{commit}"
        level: {pg['level']}
        anchor: "{_esc(pg['anchor'])}"
        diagrams: {pg['diagramCount']}
        source: "https://codewiki.google/github.com/{repo}"
        ---

    """)


def write_markdowns(
    repo:    str,
    commit:  str,
    pages:   list[dict],
    out_dir: Path,
    verbose: bool = False,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    diag_dir = out_dir / "diagrams"

    written: list[tuple[str, str]] = []

    for i, pg in enumerate(pages, start=1):
        body  = pg["markdown"].strip()
        slug  = slugify(pg["title"], i)
        fname = slug + ".md"
        fpath = out_dir / fname

        content = front_matter(pg, repo, commit)

        # ── heading and SVGs ──────────────────────────────────────────────────
        svg_links = ""
        svgs = pg.get("diagrams", [])
        if svgs:
            diag_dir.mkdir(exist_ok=True)
            for j, svg_text in enumerate(svgs, start=1):
                svg_name = f"{slug}-{j}.svg"
                (diag_dir / svg_name).write_text(svg_text, encoding="utf-8")
                svg_links += f"![{svg_name}](diagrams/{svg_name})\n\n"
                if verbose:
                    print(f"    💾 diagrams/{svg_name}  ({len(svg_text):,} bytes)")

        # If body doesn't start with a heading, add one
        if not body.lstrip().startswith("#"):
            content += f"# {pg['title']}\n\n"
            if svg_links:
                content += svg_links
            content += body + "\n"
        else:
            # Body has a heading, insert SVGs after the first line (the heading)
            lines = body.splitlines()
            content += lines[0] + "\n\n"
            if svg_links:
                content += svg_links
            if len(lines) > 1:
                content += "\n".join(lines[1:]).lstrip() + "\n"

        fpath.write_text(content, encoding="utf-8")
        written.append((fname, pg["title"]))

        if verbose:
            print(f"  ✓ {fname}  [{len(content):,} bytes]  diagrams={len(svgs)}")

    # README index
    readme = [
        f"# {repo} — CodeWiki Markdown Export\n",
        f"> **Commit:** `{commit[:12]}`  ",
        f"> **Source:** https://codewiki.google/github.com/{repo}  ",
        f"> **Pages:** {len(pages)}\n",
        "## Table of Contents\n",
    ]
    for fname, title in written:
        readme.append(f"- [{title}]({fname})")
    readme.append("\n---\n_Generated by clone_codewiki.py_\n")
    (out_dir / "README.md").write_text("\n".join(readme), encoding="utf-8")

    # Final combined markdown
    combined_name = repo.replace("/", "_") + ".md"
    combined_lines = [
        f"# {repo} — Combined Documentation\n",
        f"> **Commit:** `{commit[:12]}`  ",
        f"> **Source:** https://codewiki.google/github.com/{repo}  \n",
    ]
    for i, pg in enumerate(pages, start=1):
        slug = slugify(pg["title"], i)
        lvl = max(1, pg.get("level", 1))
        prefix = "#" * lvl
        combined_lines.append(f"{prefix} {pg['title']}\n")
        
        # Add SVGs for this section
        svgs = pg.get("diagrams", [])
        for j in range(1, len(svgs) + 1):
            svg_name = f"{slug}-{j}.svg"
            combined_lines.append(f"![{svg_name}](diagrams/{svg_name})")
        if svgs:
            combined_lines.append("")

        # Add body (strip potential heading if we already added one)
        body = pg["markdown"].strip()
        if body.lstrip().startswith("#"):
            # Skip the first line if it's a heading
            lines = body.splitlines()
            if len(lines) > 1:
                combined_lines.append("\n".join(lines[1:]).lstrip() + "\n")
        else:
            combined_lines.append(body + "\n")

    (out_dir / combined_name).write_text("\n".join(combined_lines), encoding="utf-8")
    if verbose:
        print(f"  ✓ {combined_name} (combined)")

    # Header structure tree
    tree_name = "tree_" + repo.replace("/", "_") + ".txt"
    tree_lines = [f"Header Structure Tree: {repo}\n"]
    for pg in pages:
        lvl = max(1, pg.get("level", 1))
        indent = "  " * (lvl - 1)
        prefix = "├── " if lvl > 1 else ""
        tree_lines.append(f"{indent}{prefix}{'#' * lvl} {pg['title']}")
    tree_lines.append("")
    (out_dir / tree_name).write_text("\n".join(tree_lines), encoding="utf-8")
    if verbose:
        print(f"  ✓ {tree_name} (header tree)")

    # Raw JSON (omit svg blobs to keep readable)
    clean_pages = [
        {k: v for k, v in pg.items() if k != "diagrams"}
        | {"diagramCount": len(pg.get("diagrams", []))}
        for pg in pages
    ]
    (out_dir / "_raw.json").write_text(
        json.dumps({"repo": repo, "commit": commit, "pages": clean_pages},
                   indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    if verbose:
        print(f"  ✓ README.md")
        print(f"  ✓ _raw.json")


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    args = parse_args()

    try:
        repo = parse_repo(args.url)
    except ValueError as e:
        print(f"✖ {e}", file=sys.stderr); sys.exit(1)

    out_dir = Path(args.out)
    print(f"📦  CodeWiki → Markdown  |  repo: {repo}")
    print(f"📂  Output: {out_dir.resolve()}")
    print()

    print("🌐  Calling RPC VSX6ub …")
    t0 = time.time()
    try:
        frame = rpc_call(
            rpc_id      = RPC_FETCH_ID,
            payload     = [f"https://github.com/{repo}", False],
            timeout     = args.timeout,
            max_retries = args.retries,
            verbose     = args.verbose,
        )
    except RuntimeError as e:
        print(f"\n✖ RPC failed: {e}", file=sys.stderr); sys.exit(1)

    print(f"   ✓ response in {time.time()-t0:.1f}s")

    commit, pages = extract_pages(frame, verbose=args.verbose)
    print(f"   ✓ {len(pages)} pages  |  commit: {commit[:12]}")

    if not pages:
        print("\n⚠  No pages found. Saving raw frame to _raw.json for inspection.")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "_raw.json").write_text(
            json.dumps({"frame": frame}, indent=2, default=str), encoding="utf-8"
        )
        sys.exit(0)

    print(f"\n📝  Writing Markdown files …")
    write_markdowns(repo, commit, pages, out_dir, verbose=args.verbose)

    svg_files = list((out_dir / "diagrams").glob("*.svg")) if (out_dir / "diagrams").exists() else []
    total_bytes = sum(f.stat().st_size for f in out_dir.iterdir() if f.suffix == ".md")
    print(f"\n✅  Done!")
    print(f"   Files   : {len(pages)+1} .md  (+README)")
    print(f"   SVGs    : {len(svg_files)}")
    print(f"   Size    : {total_bytes/1024:.1f} KB")
    print(f"   Location: {out_dir.resolve()}")
    print()
    print("   Files written:")
    for f in sorted(out_dir.iterdir()):
        if f.name.startswith("_"): continue
        print(f"     {f.name:<50} {f.stat().st_size:>8,} bytes")
    if svg_files:
        print(f"     diagrams/  ({len(svg_files)} SVG files)")


if __name__ == "__main__":
    main()