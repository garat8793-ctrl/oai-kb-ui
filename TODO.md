# KB Search UI Build Plan
Created: 2026-06-07
Goal: Single-page searchable browser UI for knowledge base briefing files (no npm, no build tools, stdlib Python only).
Project root: ~/hermes/builds/kb-search-ui
Stack: Python 3 (stdlib only), vanilla HTML/CSS/JS

## Chunks
- [ ] 1. Backend HTTP server — indexes briefings/, briefs/, signals journal; serves /search?q=, /files, /read?file= | kb_search_server.py
- [ ] 2. Frontend single-page UI — search input, result list with metadata (date/score/snippet), click-to-expand full viewer | kb_ui/index.html
- [ ] 3. Wire up & verify — start server, hit all endpoints, confirm search works across briefing content

## Delegation Prompts

### Chunk 1: Backend HTTP Server
Project: KB Search UI
Root: /Users/oia/.hermes
Stack: Python 3 stdlib only (http.server, json, pathlib, re, html)

Context:
Knowledge base lives at /Users/oia/.hermes/knowledge/ with these relevant directories and files:
- Briefings directory: /Users/oia/.hermes/knowledge/briefings/ — daily briefing markdown files (e.g., 2026-06-04.md)
- Briefs directory: /Users/oia/.hermes/knowledge/briefs/ — synthesized briefs (e.g., 2026-06-05-briefing.md)
- Signals journal: /Users,oia/.hermes/knowledge/signals_journal.jsonl — JSON lines entries with date, subject, content_score_raw, confidence, and content fields
- Policies directory: /Users/oia/.hermes/knowledge/policies/ — policy docs (.md files)
- Concepts directory: /Users/oia/.hermes/knowledge/concepts/ — concept documents (.md files)

Task:
Create a Python HTTP server script at /Users,oia/.hermes/builds/kb-search-ui/kb_search_server.py (create parent dirs) that:
1. On startup, builds an in-memory index of ALL .md files in BOTH briefings/ and briefs/ directories, plus entries from signals_journal.jsonl
   - For each markdown file: read title (first # heading or filename), date (from filename YYYY-MM-DD), full content, preview (first 200 chars with surrounding context for search hits)
   - For each journal entry: parse JSON, store date/subject/content_score_raw/confidence/content_preview
2. Serves these endpoints:
   - GET / — returns the HTML frontend served as a static file from kb_ui/index.html
   - GET /search?q=TERM&source=briefings|briefs|signals|all — text search returning JSON array of results with {title, date, source, snippet (surrounding matched term), score (0 if no match, proportional to relevance), type}
     - Scoring: title matches get +3, header matches +2, body matches +1; hits in "HIGH IMPACT" or "ESCALATING" sections get +2 bonus (these are Dan's priority markers)
     - Sort by score descending
   - GET /files?source=briefings|briefs|signals — returns JSON array of all indexed items with {title, date, source_dir, size, type} for the file list sidebar
   - GET /read?file=FILENAME&source=briefings|briefs — returns the raw markdown content with HTML formatting (headings → <h1>/<h2>, bold/italic intact, code blocks preserved) as {content_html, title, metadata}
3. Default port: 8765. Accept port as CLI argument.
4. Use re to do simple markdown→HTML conversion for display: ## → <h2>, **bold** → <strong>, - items → <li>, etc. No markdown library — manual regex replace chain.
5. The server must handle concurrent requests via ThreadingHTTPServer from http.server.

Output:
- /Users,oia/.hermes/builds/kb-search-ui/kb_search_server.py (self-contained, no external dependencies)

Verification:
- Run: python3 kb_search_server.py && curl http://localhost:8765/search?q=Anthropic - should return JSON with matching results
- Run: python3 kb_search_server.py && curl http://localhost:8765/files?source=all — should return all indexed items

Constraints:
- Zero external dependencies — only Python 3 stdlib
- Must handle missing files/directories gracefully (e.g., if briefs/ doesn't exist, just skip)
- UTF-8 encoding for all file reads
- Index refreshes on each request (simple approach; no need for watch-based hot reload for MVP)

### Chunk 2: Frontend Single-Page UI
Project: KB Search UI
Root: /Users,oia/.hermes/builds/kb-search-ui
Stack: vanilla HTML/CSS/JS (zero dependencies)

Context:
Backend server at /Users,oia/.hermes/builds/kb-search-ui/kb_search_server.py provides these API endpoints:
- GET /search?q=TERM&source=briefings|briefs|signals|all — returns JSON array of {title, date, source, snippet, score, type}
- GET /files?source=ALL — returns JSON array of {title, date, source_dir, size, type}
- GET /read?file=FILENAME&source=briefings|briefs — returns {content_html, title, metadata} with pre-formatted HTML

Task:
Create a single-page HTML application at /Users,oia/.hermes/builds/kb-search-ui/kb_ui/index.html that provides:

Layout (three-panel design, dark theme):
1. Top bar (fixed height ~56px): logo/title "KB Search" left, search input centered (~400%), source filter dropdown right (All / Briefings / Briefs / Signals)
2. Left panel (~30% width): searchable file list from `/files` endpoint — each item shows {date badge} {title} {source label} with a small indicator icon. Clicking an item scrolls to its content in the viewer. Support clicking "All Files" link at top of this panel.
3. Right/center panel (~70% width): search results list or full-text reader:
   - Default view: search results from `/search?q=` sorted by score descending, each showing {date}, {title}, {score badge with color}, {source type label}, and a snippet preview with matched terms highlighted in yellow
   - Reader view: when user clicks a result item — full article content rendered with proper markdown formatting (headings, bold, lists), with source attribution at top and "← Back to results" button
   
Visual design:
- Dark theme (#1a1b2e background, #16213e panels, #0f3460 accents, #e94560 highlights)
- Clean typography using system fonts (SF Pro / Inter / Segoe UI)
- Score badges: < 3 = gray, 3-5 = yellow/orange, 6-7 = orange/red, > 7 = red
- Search results show a 3-line snippet with matched terms highlighted (<mark> tags injected by JS via the snippet data)
- Smooth transitions between viewer panels (fade in ~150ms)
- Responsive: collapse to single column on mobile widths
- Empty state: "Start typing to search briefing files..." with animated cursor effect

Interactions:
- Debounced search (300ms) — type → wait → fetch
- Arrow key navigation through results — Enter to open in reader view
- Search box auto-focus on load
- Keyboard shortcut: Ctrl/Cmd+K to focus search box
- Loading spinners on all AJAX calls
- Error states with friendly messages

Output:
- /Users,oia/.hermes/builds/kb-search-ui/kb_ui/index.html (self-contained, no external dependencies)

Verification:
- Open the HTML file in a browser — should display cleanly with dark theme
- With server running, type in search box and verify results appear correctly

### Chunk 3: Wire up & Verify
Project: KB Search UI
Root: /Users,oia/.hermes/builds/kb-search-ui

Context:
Files to verify:
- /Users,oia/.hermes/builds/kb-search-ui/kb_search_server.py (Python HTTP server)
- /Users,oia/.hermes/builds/kb-search-ui/kb_ui/index.html (frontend — served by the server at /)

Task:
1. Start the server in background
2. Test each endpoint with curl:
   - curl http://localhost:8765/ — should return HTML
   - curl http://localhost:8765/files?source=all — should return JSON with all items
   - curl http://localhost:8765/search?q=Anthropic — should return search results
   - curl "http://localhost:8765/search?q=governance&source=briefings" — file-source specific search
   - curl "http://localhost:8765/read?file=2026-06-04.md&source=briefings" — should return formatted content
3. Verify indexing is correct: total counts match actual files on disk
4. If any issues found, patch the code and re-test

Output:
- Confirmation that all endpoints work correctly
- Server running on port 8765 (or configured port) accessible at http://localhost:8765/

Note: Do NOT modify any code — only test and report results. Report any bugs found back to user for fixing.
