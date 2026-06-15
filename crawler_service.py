"""
app/services/crawler_service.py
"""
import asyncio, logging, re
from urllib.parse import urljoin, urlparse
import httpx
from app.core.config import settings

logger = logging.getLogger(__name__)


class TextChunker:
    def __init__(self, size: int = None, overlap: int = None):
        self.size = size or settings.CHUNK_SIZE
        self.overlap = overlap or settings.CHUNK_OVERLAP

    def chunk(self, text: str, source_url: str = "", source_type: str = "text") -> list[dict]:
        text = re.sub(r'\n{3,}', '\n\n', text.strip())
        text = re.sub(r' {2,}', ' ', text)
        if len(text) <= self.size:
            return [{"text": text, "source_url": source_url, "source_type": source_type, "chunk_index": 0}]

        sentences = re.split(r'(?<=[.!?।])\s+', text)
        chunks, current, idx = [], "", 0
        for s in sentences:
            if len(current) + len(s) <= self.size:
                current += (" " if current else "") + s
            else:
                if current:
                    chunks.append({"text": current.strip(), "source_url": source_url, "source_type": source_type, "chunk_index": idx})
                    idx += 1
                    current = current[-self.overlap:] + " " + s if len(current) > self.overlap else s
                else:
                    for i in range(0, len(s), self.size - self.overlap):
                        t = s[i:i+self.size].strip()
                        if t:
                            chunks.append({"text": t, "source_url": source_url, "source_type": source_type, "chunk_index": idx})
                            idx += 1
                    current = ""
        if current:
            chunks.append({"text": current.strip(), "source_url": source_url, "source_type": source_type, "chunk_index": idx})
        return chunks


SKIP = [r'/cdn-cgi/',r'/wp-admin/',r'\.pdf$',r'\.(jpg|jpeg|png|gif|svg|css|js|woff|ico)$',r'/tag/',r'/page/\d+$',r'mailto:',r'tel:',r'javascript:',r'#']

class CrawlerService:
    def __init__(self): self.chunker = TextChunker()

    def _skip(self, url: str) -> bool:
        return any(re.search(p, url, re.I) for p in SKIP)

    def _normalize(self, href: str, base: str) -> Optional[str]:
        try:
            if any(href.startswith(x) for x in ('mailto:','tel:','javascript:','#')): return None
            url = urljoin(base, href).split('#')[0].rstrip('/')
            if urlparse(url).netloc != urlparse(base).netloc: return None
            return url
        except: return None

    def _extract_text(self, html: str) -> str:
        try:
            import trafilatura
            return trafilatura.extract(html, include_comments=False, include_tables=True, favor_recall=True) or ""
        except ImportError:
            text = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL)
            text = re.sub(r'<style[^>]*>.*?</style>',  '', text, flags=re.DOTALL)
            text = re.sub(r'<[^>]+>', ' ', text)
            return re.sub(r'\s+', ' ', text).strip()

    def _links(self, html: str, base: str) -> list[str]:
        found = []
        for m in re.finditer(r'href=["\']([^"\']+)["\']', html):
            n = self._normalize(m.group(1), base)
            if n and not self._skip(n): found.append(n)
        return list(set(found))

    async def _sitemap(self, base: str, client: httpx.AsyncClient) -> list[str]:
        urls = []
        for path in ["/sitemap.xml", "/sitemap_index.xml"]:
            try:
                r = await client.get(urljoin(base, path), timeout=8)
                if r.status_code == 200:
                    for m in re.finditer(r'<loc>([^<]+)</loc>', r.text):
                        u = m.group(1).strip()
                        if not self._skip(u): urls.append(u)
                    if urls: break
            except: pass
        return urls[:settings.CRAWLER_MAX_PAGES]

    async def crawl(self, start_url: str) -> list[dict]:
        logger.info(f"Crawling {start_url}")
        pages, visited = [], set()
        queue = [(start_url, 0)]

        async with httpx.AsyncClient(
            headers={"User-Agent": "VoicePlatformBot/1.0 (AI knowledge indexer)"},
            follow_redirects=True, timeout=15,
        ) as client:
            sitemap = await self._sitemap(start_url, client)
            if sitemap:
                logger.info(f"Sitemap: {len(sitemap)} URLs")
                queue.extend((u, 1) for u in sitemap)

            while queue and len(pages) < settings.CRAWLER_MAX_PAGES:
                url, depth = queue.pop(0)
                url = url.rstrip('/')
                if url in visited or depth > settings.CRAWLER_MAX_DEPTH: continue
                visited.add(url)
                try:
                    r = await client.get(url)
                    if r.status_code != 200 or "html" not in r.headers.get("content-type",""):
                        continue
                    text = self._extract_text(r.text)
                    if not text or len(text) < 80: continue
                    title_m = re.search(r'<title[^>]*>([^<]+)</title>', r.text, re.I)
                    pages.append({"url": url, "title": title_m.group(1).strip() if title_m else url, "text": text.strip()})
                    if depth < settings.CRAWLER_MAX_DEPTH:
                        for link in self._links(r.text, url):
                            if link not in visited: queue.append((link, depth+1))
                    await asyncio.sleep(0.3)
                except Exception as e:
                    logger.debug(f"Skip {url}: {e}")

        logger.info(f"Crawled {len(pages)} pages")
        return pages

    def pages_to_chunks(self, pages: list[dict]) -> list[dict]:
        out = []
        for p in pages:
            out.extend(self.chunker.chunk(p["text"], source_url=p["url"], source_type="url"))
        return out

    async def process_pdf(self, path: str) -> list[dict]:
        try:
            import pymupdf
            doc = pymupdf.open(path)
            text = " ".join(p.get_text() for p in doc)
            doc.close()
        except ImportError:
            raise RuntimeError("pip install pymupdf")
        return self.chunker.chunk(text, source_url=path, source_type="pdf")

    def process_text(self, text: str, name: str = "manual") -> list[dict]:
        return self.chunker.chunk(text, source_url=name, source_type="text")


from typing import Optional
