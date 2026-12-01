# Google DeepMind RSS Mirror

Public GitHub Actions + GitHub Pages mirror of [Google DeepMind Blog RSS](https://deepmind.google/blog/rss.xml), with full-text article enrichment optimized for **Read You** and other RSS readers.

## Feed URLs

- **Full-Text RSS (Recommended for Read You):** `https://1molchuan.github.io/deepmind-rss/rss.xml` (alias: `feed.xml`)
- **Summary-Only Mirror RSS:** `https://1molchuan.github.io/deepmind-rss/raw.xml`
- **OPML Import:** `https://1molchuan.github.io/deepmind-rss/deepmind.opml`
- **Web Preview:** `https://1molchuan.github.io/deepmind-rss/`

## How It Works

1. GitHub Actions runs every 2 hours (and supports manual `workflow_dispatch`).
2. `scripts/mirror.py` fetches `https://deepmind.google/blog/rss.xml`, extracts clean full-text HTML (paragraphs, headings, quotes, deduplicated images & captions, authors) for the latest 30 articles while reusing previously cached articles across runs.
3. Outputs validated RSS 2.0 XML (`rss.xml`, `feed.xml`, `raw.xml`), OPML, and a static preview page, then deploys directly to GitHub Pages.
