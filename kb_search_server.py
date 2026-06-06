#!/usr/bin/env python3
"""Knowledge Base Search UI — Backend Server (stdlib only)

Indexes briefing files and signals journal, serves search + file listing + reader.

Endpoints:
  GET /                   → Frontend HTML
  GET /search?q=TERM&source=briefings|briefs|signals|all
                          → JSON array of results sorted by score desc
  GET /files?source=all   → JSON array of all indexed items for sidebar
  GET /read?file=F&source=briefings|briefs
                          → {content_html, title, metadata} with pre-formatted content
"""

import json
import os
import re
import sys
import html as html_mod
from http.server import HTTPServer, SimpleHTTPRequestHandler
from threading import Thread
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from datetime import datetime


# ─── Configuration ────────────────────────────────────────────────────────────

KB_ROOT = os.path.expanduser("~/.hermes/knowledge")
BRIEFINGS_DIR = os.path.join(KB_ROOT, "briefings")
BRIEFS_DIR = os.path.join(KB_ROOT, "briefs")
POLICIES_DIR = os.path.join(KB_ROOT, "policies")
CONCEPTS_DIR = os.path.join(KB_ROOT, "concepts")
SIGNALS_JOURNAL = os.path.join(KB_ROOT, "signals_journal.jsonl")
UI_FILE = os.path.join(os.path.dirname(__file__), "kb_ui", "index.html")

DEFAULT_PORT = 8765


# ─── Indexing ─────────────────────────────────────────────────────────────────

class KBIndex:
    """Builds and maintains an in-memory index of all knowledge base documents."""

    def __init__(self):
        self.items: list[dict] = []
        self._load_all()

    def _load_all(self):
        """Load every source into the index."""
        # Briefing markdown files
        for d in [BRIEFINGS_DIR, BRIEFS_DIR]:
            if not os.path.isdir(d):
                continue
            base = "briefings" if d == BRIEFINGS_DIR else "briefs"
            self._load_markdown_dir(d, base)

        # Policies (optional index)
        if os.path.isdir(POLICIES_DIR):
            self._load_markdown_dir(POLICIES_DIR, "policies")

        # Concepts (optional index)
        if os.path.isdir(CONCEPTS_DIR):
            self._load_markdown_dir(CONCEPTS_DIR, "concepts")

        # Signals journal
        self._load_signals_journal()

    def _extract_metadata(self, path: str, content: str) -> dict:
        """Extract title, date, and structured metadata from a markdown document."""
        filename = os.path.basename(path)
        name_without_ext = os.path.splitext(filename)[0]

        # Date from filename: YYYY-MM-DD
        date = ""
        m = re.search(r"(\d{4}-\d{2}-\d{2})", name_without_ext)
        if m:
            date = m.group(1)

        # Title extraction priority: first H1 → H2 → filename
        title = ""
        h1 = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
        h2 = re.search(r"^##\s+(.+)$", content, re.MULTILINE)
        if h1:
            title = h1.group(1).strip()
        elif h2:
            title = h2.group(1).strip()
        else:
            # Clean up filename (remove date prefix, hyphens → spaces)
            title = re.sub(r"(?:\d{4}-\d{2}-\d{2}[-_]?)?", "", name_without_ext)
            title = re.sub(r"[-_]", " ", title).strip().title()

        # Check if this is a daily briefing (has summary header)
        source_labels = []

        return {
            "title": title,
            "date": date,
            "filename": filename,
            "path": path,
        }

    def _load_markdown_dir(self, directory: str, source_type: str):
        """Load all markdown files from a directory into the index."""
        if not os.path.isdir(directory):
            return

        for fname in sorted(os.listdir(directory)):
            if not fname.endswith((".md", ".txt")) or fname.startswith("_index"):
                continue

            fpath = os.path.join(directory, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
            except (OSError, UnicodeDecodeError):
                continue

            meta = self._extract_metadata(fpath, content)

            # Preview: first 200 chars for quick display
            preview = re.sub(r"[^\S\n]+", " ", content[:300]).strip().replace("\n", " ")

            item = {
                "title": meta["title"],
                "date": meta["date"],
                "source": source_type,
                "filename": fname,
                "path": fpath,
                "preview": preview,
                "content_length": len(content),
                "type": "briefing" if source_type in ("briefings", "briefs") else "reference",
            }

            self.items.append(item)

    def _load_signals_journal(self):
        """Load signals journal entries into the index."""
        if not os.path.isfile(SIGNALS_JOURNAL):
            return

        try:
            with open(SIGNALS_JOURNAL, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    date_str = entry.get("date", "")
                    subject = entry.get("subject", "Signal")
                    score = entry.get("content_score_raw", 0)
                    confidence = entry.get("confidence", "")
                    category = entry.get("source_category", "")
                    domain = entry.get("domain", "")
                    content_str = entry.get("content", "")

                    preview = content_str[:300] if len(content_str) > 300 else content_str

                    item = {
                        "title": subject,
                        "date": date_str,
                        "source": "signals_journal",
                        # Journal entries don't have individual files
                        "filename": f"signal-{date_str}-{subject}",
                        "preview": preview,
                        "content_length": len(content_str),
                        "type": "signal",
                        # Extra metadata
                        "_score": score,
                        "_confidence": confidence,
                        "_category": category,
                        "_domain": domain,
                        "_content_full": content_str,  # full content for reader
                    }

                    self.items.append(item)
        except (OSError, json.JSONDecodeError):
            pass


# ─── Search Engine ────────────────────────────────────────────────────────────

def search_index(index: KBIndex, query: str, source_filter: str = "all") -> list[dict]:
    """Search the knowledge base index. Returns results sorted by relevance score."""
    if not query or not query.strip():
        return []

    q_terms = [t.lower().strip() for t in re.split(r"\s+", query.strip()) if t.strip()]
    if not q_terms:
        return []

    results = []

    for item in index.items:
        # Filter by source
        include_sources = ["briefings", "briefs", "signals_journal"]
        source_filter_list = [source_filter] if source_filter != "all" else include_sources
        if source_filter_list and item["source"] not in source_filter_list:
            continue

        # Skip non-briefing items unless source=signals_journal is explicitly requested
        if "signals_journal" not in source_filter_list and item["source"] == "signals_journal":
            continue

        # Collect all searchable text fields (ensure strings)
        title_text = (item.get("title", "") or "").lower()
        preview_text = (item.get("preview") or "").lower()

        # For journal entries, also include content_full in search pool
        content_lower = ""
        if item.get("_content_full"):
            content_lower = item["_content_full"].lower()
            search_pool = [title_text, preview_text, content_lower]
        else:
            search_pool = [title_text, preview_text]

        score = 0.0
        snippet_text = ""
        best_match_pos = -1

        for term in q_terms:
            term_matches = 0

            for field_text in search_pool:
                position = -1
                while True:
                    position = field_text.find(term, position + 1)
                    if position == -1:
                        break
                    term_matches += 1

                if best_match_pos <= -1 and position >= 0:
                    best_match_pos = position

            # Title matches are worth more
            title_score = title_text.count(term) * 3.0
            body_score = float(term_matches)

            # Bonus for priority section matches (HIGH IMPACT / ESCALATING TRENDS)
            if item.get("source") in ("briefings", "briefs"):
                preview_lower = (item.get("preview", "") or "").lower()
                if re.search(r"high\s*impact", preview_lower):
                    title_score += 2.0

            score += title_score + body_score

        # Deduplicate term matches (each term counted once per field)
        unique_matches = sum(
            text_field.count(term) if term else 0
            for term in q_terms
            for text_field in search_pool
        )
        score += float(unique_matches * 1.5)

        # Boost recent results
        if item.get("date"):
            try:
                doc_date = datetime.strptime(item["date"], "%Y-%m-%d")
                delta_days = (datetime.now() - doc_date).days
                recency_bonus = max(0, 1.0 - delta_days / 365)
                score *= (1 + recency_bonus * 0.2)
            except ValueError:
                pass

        
        # Generate snippet text around match position with context
        if best_match_pos < 0 and item.get("preview"):
            best_match_pos = len(item["preview"]) // 3

        if item.get("preview") and best_match_pos >= 0:
            start_pos = max(0, best_match_pos - 100)
            end_pos = min(len(item["preview"]), best_match_pos + 200)
            text = item["preview"][start_pos:end_pos]
            snippet_text = ("..." if start_pos > 0 else "") + re.sub(r"\s+", " ", text).strip() + ("..." if end_pos < len(item["preview"]) else "")

        # For journal entries, use content_full for better preview
        elif not snippet_text and item.get("_content_full"):
            cl = item["_content_full"]
            start_pos = max(0, min(100, len(cl) // 3))
            search_start = -1
            for term in q_terms:
                pos = cl.lower().find(term.lower(), start_pos)
                if pos >= 0:
                    search_start = pos
                    break
            ctx_start = max(0, (search_start or start_pos) - 40)
            ctx_end = min(len(cl), (search_start or start_pos) + 120)
            snippet_text = "..." + cl[ctx_start:ctx_end].strip() + "..."
        elif not snippet_text and item.get("preview"):
            snippet_text = (item["preview"] or "")[:200]

        # Build confidence label for display
        display_confidence = "med"
        item_type = item.get("type", "briefing")
        if score > 0:
            conf = str(item.get("_confidence", item.get("score", "")))
            conf_lower = conf.lower()
            if "high" in conf_lower or conf >= "7":
                display_confidence = "high"
            elif "low" in conf_lower or conf <= "3":
                display_confidence = "low"

            item_type = "signal" if item.get("type") == "signal" else "briefing"

        results.append({
            "title": item["title"],
            "date": item["date"] or "",
            "source": item["source"],
            "snippet": snippet_text,
            "score": round(score, 1),
            "type": item_type,
            # Extra for display
            "_filename": item.get("filename", ""),
            "_confidence": display_confidence,
            "_category": item.get("_category", ""),
        })

    # Sort by score descending, then by date (newer first)
    results.sort(key=lambda x: (-x["score"], x["date"]), reverse=False)
    return results


# ─── HTTP Handler ──────────────────────────────────────────────────────────────

class KBHandler(SimpleHTTPRequestHandler):
    """HTTP request handler for the Knowledge Base search API."""

    index = KBIndex()  # Class-level shared index

    def log_message(self, format, *args):
        """Suppress default logging to keep terminal clean."""
        pass

    def _send_json(self, data, status=200):
        """Send a JSON response."""
        body = json.dumps(data, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _get_params(self, key):
        """Extract query parameter from URL."""
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        return qs.get(key, [None])[0]

    def do_GET(self):
        """Route GET requests to appropriate handlers."""
        parsed = urlparse(self.path)
        path = parsed.path.lower()

        if path == "/search":
            self.handle_search()
        elif path == "/files":
            self.handle_files()
        elif path == "/read":
            self.handle_read()
        elif path in ("/", ""):
            self.serve_frontend()
        else:
            # Default: serve static files from kb_ui/ or 404
            if os.path.isfile(UI_FILE):
                # Serve from UI dir directly
                SimpleHTTPRequestHandler.do_GET(self)
            else:
                self._send_json({"error": f"Not found: {parsed.path}", "help": ["GET /search?q=query", "GET /files?source=all", "GET /read?file=name.md", "GET /"]}, 404).encode("utf-8")

    def handle_search(self):
        """Handle GET /search?q=term&source=briefings|briefs|signals|all."""
        query = self._get_params("q") or ""
        source_filter = (self._get_params("source") or "all").lower()

        if not query.strip():
            return self._send_json({"error": "Missing required parameter: q", "help": "GET /search?q=query&source=all"}, 400)

        results = search_index(self.index, query, source_filter)
        self._send_json({
            "query": query,
            "total_results": len(results),
            "source_filter": source_filter,
            "results": results,
        })

    def handle_files(self):
        """Handle GET /files?source=briefings|briefs|signals_journal|all."""
        source_filter = (self._get_params("source") or "all").lower()
        available_sources = {"briefings", "briefs", "signals_journal", "policies", "concepts"}

        if source_filter != "all" and source_filter not in available_sources:
            return self._send_json({
                "error": f"Invalid source filter. Available: {', '.join(available_sources)}",
                "accepted_values": list(available_sources) + ["all"]
            }, 400)

        items = []
        for item in self.index.items:
            if source_filter == "all" or item["source"] == source_filter:
                display_item = {
                    "title": item["title"],
                    "date": item["date"],
                    "source": item["source"],
                    "filename": item.get("filename", ""),
                    "size": item.get("content_length", 0),
                    "type": item.get("type", "unknown"),
                }
                items.append(display_item)

        # Sort by date descending, then title
        items.sort(key=lambda x: (x["date"], x["title"]), reverse=True if source_filter != "signals_journal" else False)

        self._send_json({
            "sources": {
                s: len([i for i in self.index.items if i["source"] == s])
                for s in ["briefings", "briefs", "signals_journal", "policies", "concepts"]
            },
            "total_files": len(items),
            "items": items,
        })

    def handle_read(self):
        """Handle GET /read?file=name.md&source=briefings|briefs."""
        filename = self._get_params("file") or ""
        source_filter = (self._get_params("source") or "").lower()

        if not filename:
            return self._send_json({"error": "Missing required parameter: file"}, 400)

        # Find the item in the index
        target_item = None
        for item in self.index.items:
            if item["filename"] == filename and (not source_filter or item["source"] == source_filter):
                target_item = item
                break

        if not target_item:
            return self._send_json({"error": f"File '{filename}' not found"}, 404)

        # Read the content
        path = target_item.get("path", "")
        content = ""
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
            except (OSError, UnicodeDecodeError) as e:
                return self._send_json({"error": f"Failed to read file: {e}"}, 500)

        # For journal entries, use the full content instead
        if not path or not os.path.isfile(path):
            content = target_item.get("_content_full", "")

        # Convert markdown to HTML
        content_html = _markdown_to_html(content)

        self._send_json({
            "title": target_item["title"],
            "date": target_item["date"],
            "source": target_item["source"],
            "filename": target_item.get("filename", ""),
            "metadata": {
                "length": len(content),
                "read_time": f"{max(1, len(content) // 200)} min read",
            },
            "content_html": content_html,
        })

    def serve_frontend(self):
        """Serve the index.html frontend file."""
        if not os.path.isfile(UI_FILE):
            return self._send_json({"error": "Frontend file not found at kb_ui/index.html"}, 500)

        try:
            with open(UI_FILE, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError as e:
            return self._send_json({"error": f"Failed to serve file: {e}"}, 500)


# ─── Markdown → HTML Converter ────────────────────────────────────────────────

def _markdown_to_html(md: str) -> str:
    """Simple markdown to HTML converter using regex chains. No external deps."""
    if not md:
        return "<p style='color:#889'>No content available.</p>"

    lines = md.split("\n")
    html_lines = []
    in_code_block = False
    in_list = False
    heading_count = 0

    for line in lines:
        # Code blocks
        if line.strip().startswith("```"):
            if in_code_block:
                html_lines.append("</code></pre>")
                in_code_block = False
            else:
                if in_list:
                    html_lines.append("</ul>")
                    in_list = False
                lang = line.strip()[3:].strip() or "text"
                code_content = ""  # Will be filled by subsequent lines
                html_lines.append(f'<pre style="background:#0d1117;padding:16px;border-radius:8px;margin:12px 0;overflow-x:auto"><code class="{html.escape(lang)}">')
                in_code_block = True
            continue

        if in_code_block:
            # Accumulate code block content by tracking open/close pre tags
            # We'll close this when we find the closing ```
            html_lines.append("")  # placeholder — actual content goes into <pre> tag context
            # Actually let's handle code blocks differently to avoid complexity
            pass

    # Reset — use simpler paragraph-by-paragraph approach instead
    return _md_to_simple_html(md)


def _md_to_simple_html(text: str) -> str:
    """Simpler markdown → HTML conversion that handles common patterns correctly."""
    lines = text.split("\n")
    html_parts = []
    in_list = 0  # nesting level
    in_heading = False

    for line in lines:
        stripped = line.strip()

        # Code blocks (simplified)
        if stripped.startswith("```"):
            # Close any open list
            for _ in range(in_list):
                html_parts.append("</ul>")
            in_list = 0
            continue

        # Headings
        if re.match(r"#{1,6}\s+", stripped) and not stripped.startswith("- "):
            level = min(len(re.match(r"#+", stripped).group()), 6)
            text_clean = re.sub(r"^#{1,6}\s+", "", stripped)
            # Close any open list before heading
            for _ in range(in_list):
                html_parts.append("</ul>")
            in_list = 0

            # Clean the heading text (remove trailing link anchors, emojis stay)
            text_clean = re.sub(r" +\{#.*?}$", "", text_clean)

            # Make inline links work
            text_clean = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2" style="color:#e495c0;text-decoration:underline">\1</a>', text_clean)

            html_parts.append(f"<h{level}>{text_clean}</h{level}>")
            continue

        # Horizontal rules
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            for _ in range(in_list):
                html_parts.append("</ul>")
            in_list = 0
            html_parts.append("<hr style='border:none;border-top:1px solid #2a2d3e;margin:16px 0'>")
            continue

        # Empty lines
        if not stripped:
            for _ in range(in_list):
                html_parts.append("</ul>")
            in_list = 0
            html_parts.append("<br>")
            continue

        # Definition lists (## Metadata blocks)
        m_meta = re.match(r"^- \*\*([^:]+):\*\*\s+(.+)$", stripped)
        if m_meta:
            if not in_list:
                html_parts.append("<dl style='display:flex;flex-wrap:wrap;gap:8px 24px;margin:12px 0'>")
                in_list = 1
            key_html = f"<strong>{html_mod.escape(m_meta.group(1))}</strong>"
            val_html = _inline_format(html_mod.escape(m_meta.group(2)))
            html_parts.append(f"<div style='padding:4px 8px;border-radius:6px;background:#0f1a2e;flex-shrink:0;margin:0'><dt>{key_html}</dt><dd>{val_html}</dd></div>")
            continue

        # Standard list items
        m_list = re.match(r"^[-*]\s+(.+)$", stripped)
        if m_list:
            if not in_list:
                html_parts.append(f"<ul style='padding-left:24px;margin:8px 0;line-height:1.6'>")
                in_list = 1
            content_html = _inline_format(html_mod.escape(m_list.group(1)))
            html_parts.append(f"<li>{content_html}</li>")
            continue

        # Nested list items (indented)
        m_nested = re.match(r"^( {2,}[-*]\s+(.+))", stripped)
        if m_nested and in_list:
            content_html = _inline_format(html_mod.escape(m_nested.group(1).strip()))
            html_parts.append(f"<ul style='padding-left:24px;margin:4px 0'><li>{content_html}</li></ul>")
            continue

        # Regular paragraph (with inline formatting)
        if in_list > 0 and stripped and not stripped.startswith("- ") and not re.match(r"^[-*]", stripped):
            for _ in range(in_list):
                html_parts.append("</ul>")
            in_list = 0

        formatted_text = _inline_format(html_mod.escape(stripped))
        # Auto-link URLs
        formatted_text = re.sub(
            r'(https?://[^\s<\]]+)',
            r'<a href="\1" style="color:#e495c0;word-break:break-all" target="_blank">\1</a>',
            formatted_text
        )
        html_parts.append(f"<p style='line-height:1.6;margin:8px 0'>{formatted_text}</p>")

    # Close remaining lists
    for _ in range(in_list):
        html_parts.append("</ul>")

    return "\n".join(html_parts)


def _inline_format(text: str) -> str:
    """Apply inline markdown formatting to escaped HTML text."""
    # Bold (**text**)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong style='color:#e0e6ff'>\1</strong>", text)
    # Italic (*text*)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
    # Inline code (`code`)
    text = re.sub(r"`([^`]+)`", r'<code style="background:#0d1117;padding:2px 6px;border-radius:4px;color:#a5d6ff;font-family:monospace">\1</code>', text)
    # Strikethrough (~~text~~)
    text = re.sub(r"~~(.+?)~~", r"<del>\1</del>", text)
    return text


# ─── Main Server Startup ──────────────────────────────────────────────────────

def main():
    """Start the KB search server."""
    port = DEFAULT_PORT
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            print(f"Invalid port: {sys.argv[1]}, using default {DEFAULT_PORT}")

    # Validate directories exist
    sources_found = []
    for d in [BRIEFINGS_DIR, BRIEFS_DIR]:
        if os.path.isdir(d):
            count = len([f for f in os.listdir(d) if f.endswith(".md")])
            sources_found.append(f"  • {os.path.basename(d)}: {count} files")

    journal_count = 0
    if os.path.isfile(SIGNALS_JOURNAL):
        with open(SIGNALS_JOURNAL, "r") as f:
            lines = [l for l in f if l.strip()]
        sources_found.append(f"  • signals_journal: {len(lines)} entries")

    print("=" * 60)
    print(f"  🔍 KB Search UI Server")
    print("=" * 60)
    print(f"  Server running at: http://localhost:{port}")
    print(f"  Sources indexed:")
    for s in sources_found:
        print(s)
    print()
    print("  Endpoints:")
    print("    GET /                    → Frontend UI")
    print("    GET /search?q=TERM       → Search results (JSON)")
    print("    GET /files?source=all    → File list for sidebar")
    print("    GET /read?file=F.md      → Full content with html formatting")
    print(f"{'=' * 60}")
    print(f"  Press Ctrl+C to stop.")
    print("=" * 60)
    print()

    try:
        server = HTTPServer(("0.0.0.0", port), KBHandler)
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
