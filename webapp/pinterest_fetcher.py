"""Fetch ALL high-resolution pin images from a public Pinterest board URL using Python stdlib.

Uses Pinterest's public BoardResource + BoardFeedResource (+ BoardSectionsResource) JSON pagination
with X-Pinterest-PWS-Handler so public boards return 100% of available pins (not capped at 25),
with graceful HTML fallback.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

IMG_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://www.pinterest.com/",
}


def detect_ext(data: bytes) -> Optional[str]:
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return None


def validate_pinterest_url(url: str) -> str:
    url = url.strip()
    if not url:
        raise ValueError("Pinterest pano bağlantısı boş olamaz.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if "pinterest." not in host and host != "pin.it":
        raise ValueError("Geçerli bir Pinterest bağlantısı girin (ör. https://tr.pinterest.com/kullanici/pano/).")
    return url


def _resolve_short_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if (parsed.hostname or "").lower() == "pin.it":
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.geturl()
    return url


def _pick_largest_from_map(imgs: object) -> str:
    if not isinstance(imgs, dict):
        return ""
    for k in ("orig", "originals"):
        v = imgs.get(k)
        if isinstance(v, dict) and v.get("url"):
            return str(v["url"])
    best_url = ""
    best_area = -1
    for v in imgs.values():
        if not isinstance(v, dict) or not v.get("url"):
            continue
        area = int(v.get("width") or 0) * int(v.get("height") or 0)
        if area > best_area:
            best_area = area
            best_url = str(v["url"])
    return best_url


def _pick_best_pin_image(pin: dict) -> str:
    url = _pick_largest_from_map(pin.get("images"))
    if url:
        return url
    pages = (pin.get("story_pin_data") or {}).get("pages")
    if isinstance(pages, list):
        for pg in pages:
            if not isinstance(pg, dict):
                continue
            url = _pick_largest_from_map((pg.get("image") or {}).get("images"))
            if url:
                return url
            for blk in pg.get("blocks") or []:
                if not isinstance(blk, dict):
                    continue
                url = _pick_largest_from_map((blk.get("image") or {}).get("images"))
                if url:
                    return url
                vlist = (blk.get("video") or {}).get("video_list") or {}
                if isinstance(vlist, dict):
                    for v in vlist.values():
                        if isinstance(v, dict) and v.get("thumbnail"):
                            return str(v["thumbnail"])
    slots = (pin.get("carousel_data") or {}).get("carousel_slots")
    if isinstance(slots, list):
        for sl in slots:
            if isinstance(sl, dict):
                url = _pick_largest_from_map(sl.get("images"))
                if url:
                    return url
    vlist = (pin.get("videos") or {}).get("video_list") or {}
    if isinstance(vlist, dict):
        for v in vlist.values():
            if isinstance(v, dict) and v.get("thumbnail"):
                return str(v["thumbnail"])
    return str(pin.get("image_large_url") or pin.get("image_cover_url") or "")


def _fetch_board_via_resource_api(url: str, max_pins: int = 1000) -> Optional[Dict]:
    parsed = urllib.parse.urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    segs = [urllib.parse.unquote(s) for s in parsed.path.split("/") if s]
    if len(segs) < 2:
        return None
    username, slug = segs[0], segs[1]
    clean_path = f"/{urllib.parse.quote(username)}/{urllib.parse.quote(slug)}/"

    api_headers = {
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": HEADERS["Accept-Language"],
        "X-Requested-With": "XMLHttpRequest",
        "X-Pinterest-AppState": "active",
        "X-Pinterest-Source-Url": clean_path,
        "X-Pinterest-PWS-Handler": "www/[username]/[slug].js",
    }

    def call_resource(name: str, options: dict) -> Optional[dict]:
        data_str = json.dumps({"options": options, "context": {}}, separators=(",", ":"))
        req_url = (
            f"{origin}/resource/{name}/get/"
            f"?source_url={urllib.parse.quote(clean_path)}&data={urllib.parse.quote(data_str)}"
        )
        req = urllib.request.Request(req_url, headers=api_headers)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    b_json = call_resource("BoardResource", {"username": username, "slug": slug, "field_set_key": "detailed"})
    if not b_json:
        return None
    b_info = (b_json.get("resource_response") or {}).get("data") or {}
    board_id = str(b_info.get("id") or "")
    if not board_id:
        return None
    reported_count = b_info.get("pin_count")
    board_name = b_info.get("name") or slug
    section_count = int(b_info.get("section_count") or 0)

    pin_urls: Dict[str, str] = {}

    def collect_feed(resource_name: str, base_opts: dict) -> None:
        bm: Optional[str] = None
        for _ in range(60):
            if len(pin_urls) >= max_pins:
                break
            opts = dict(base_opts)
            if bm:
                opts["bookmarks"] = [bm]
            f_json = call_resource(resource_name, opts)
            if not f_json:
                break
            rr = f_json.get("resource_response") or {}
            items = rr.get("data") or []
            for it in items:
                if not isinstance(it, dict):
                    continue
                t = str(it.get("type") or "").lower()
                if t and t not in ("pin", "story", "idea_pin"):
                    continue
                if it.get("is_promoted"):
                    continue
                pid = str(it.get("id") or "")
                if not pid or pid in pin_urls:
                    continue
                u = _pick_best_pin_image(it)
                if u:
                    pin_urls[pid] = u
                    if len(pin_urls) >= max_pins:
                        break
            next_bm = rr.get("bookmark")
            if not next_bm:
                bms = ((f_json.get("resource") or {}).get("options") or {}).get("bookmarks")
                if isinstance(bms, list) and bms:
                    next_bm = bms[0]
            if not next_bm or next_bm == "-end-" or next_bm == bm or not items:
                break
            bm = str(next_bm)
            time.sleep(0.1)

    collect_feed(
        "BoardFeedResource",
        {
            "board_id": board_id,
            "board_url": clean_path,
            "currentFilter": -1,
            "field_set_key": "react_grid_pin",
            "filter_section_pins": False,
            "sort": "default",
            "layout": "default",
            "page_size": 25,
            "redux_normalize_feed": True,
        },
    )

    # Also collect board sections if present
    if section_count > 0 and len(pin_urls) < max_pins:
        sec_bm: Optional[str] = None
        sections = []
        for _ in range(15):
            s_opts: dict = {"board_id": board_id, "page_size": 25}
            if sec_bm:
                s_opts["bookmarks"] = [sec_bm]
            s_json = call_resource("BoardSectionsResource", s_opts)
            if not s_json:
                break
            rr = s_json.get("resource_response") or {}
            s_items = rr.get("data") or []
            for sec in s_items:
                if isinstance(sec, dict) and sec.get("id"):
                    sections.append(str(sec["id"]))
            next_sbm = rr.get("bookmark")
            if not next_sbm or next_sbm == "-end-" or next_sbm == sec_bm or not s_items:
                break
            sec_bm = str(next_sbm)
        for sec_id in sections:
            if len(pin_urls) >= max_pins:
                break
            collect_feed(
                "BoardSectionPinsResource",
                {
                    "section_id": sec_id,
                    "currentFilter": -1,
                    "field_set_key": "react_grid_pin",
                    "page_size": 25,
                    "redux_normalize_feed": True,
                },
            )

    return {
        "board_name": board_name,
        "reported_count": reported_count,
        "pin_count_found": len(pin_urls),
        "urls": list(pin_urls.values()),
    }


def extract_pinimg_hashes(html: str) -> Tuple[List[Tuple[str, str]], Optional[int]]:
    """Return unique list of (rel_path, ext) from board HTML, plus reported pin_count if found."""
    pin_count = None
    m_cnt = re.search(r'"pin_count"\s*:\s*(\d+)', html)
    if m_cnt:
        pin_count = int(m_cnt.group(1))

    normalized = html.replace(r"\/", "/")
    pattern = re.compile(
        r"https://i\.pinimg\.com/(?:originals|\d+x(?:\d+)?)/([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]+)\.([a-zA-Z0-9]{3,4})"
    )
    seen: Dict[str, str] = {}
    for rel, ext in pattern.findall(normalized):
        ext_l = ext.lower()
        if ext_l not in ("jpg", "jpeg", "png", "webp", "gif"):
            continue
        if rel not in seen or (seen[rel] == "jpg" and ext_l in ("png", "webp")):
            seen[rel] = ext_l

    return list(seen.items()), pin_count


def _download_best(idx: int, rel: str, preferred_ext: str, out_dir: Path) -> Optional[Dict]:
    cands = [f"https://i.pinimg.com/originals/{rel}.{preferred_ext}"]
    for ext in ("png", "jpg", "jpeg", "webp"):
        if ext != preferred_ext:
            cands.append(f"https://i.pinimg.com/originals/{rel}.{ext}")
    for size in ("1200x", "736x", "564x", "474x"):
        cands.append(f"https://i.pinimg.com/{size}/{rel}.jpg")

    for url in cands:
        req = urllib.request.Request(url, headers=IMG_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            ext = detect_ext(data)
            if not ext or len(data) < 300:
                continue
            fname = f"pin_{idx:03d}_{rel.split('/')[-1][:12]}{ext}"
            out_path = out_dir / fname
            out_path.write_bytes(data)
            tier = "originals" if "/originals/" in url else url.split("i.pinimg.com/")[1].split("/")[0]
            return {"name": fname, "tier": tier, "url": url, "bytes": len(data)}
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
            continue
    return None


def extract_urls_from_text(text: str) -> List[str]:
    """Extract unique image URLs from plain lines, JSON/JSONL, or mixed pasted text."""
    normalized = (text or "").replace(r"\/", "/")
    pinimg_re = re.compile(
        r"https?://i\.pinimg\.com/(?:originals|\d+x(?:\d+)?)/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]+\.[a-zA-Z0-9]{3,4}"
    )
    matches = pinimg_re.findall(normalized)
    if not matches:
        generic_re = re.compile(r"https?://[^\s\"'<>)\]]+", re.IGNORECASE)
        matches = [u.rstrip(".,;") for u in generic_re.findall(normalized)]

    seen: Dict[str, str] = {}
    ordered: List[str] = []
    for u in matches:
        m = re.match(
            r"https?://i\.pinimg\.com/(?:originals|\d+x(?:\d+)?)/([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]+)\.([a-zA-Z0-9]{3,4})$",
            u,
        )
        if m:
            rel, ext = m.group(1), m.group(2).lower()
            is_orig = "/originals/" in u
            if rel not in seen:
                seen[rel] = u
                ordered.append(rel)
            elif is_orig and "/originals/" not in seen[rel]:
                seen[rel] = u
            elif is_orig and ext == "png":
                seen[rel] = u
        else:
            if u not in seen:
                seen[u] = u
                ordered.append(u)
    return [seen[k] for k in ordered]


def _download_generic_url(idx: int, url: str, out_dir: Path) -> Optional[Dict]:
    cands: List[str] = []
    m = re.match(
        r"https?://i\.pinimg\.com/(?:originals|\d+x(?:\d+)?)/([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]+)\.([a-zA-Z0-9]{3,4})$",
        url,
    )
    if m:
        rel, orig_ext = m.group(1), m.group(2).lower()
        cands.append(f"https://i.pinimg.com/originals/{rel}.{orig_ext}")
        for ext in ("png", "jpg", "jpeg", "webp"):
            if ext != orig_ext:
                cands.append(f"https://i.pinimg.com/originals/{rel}.{ext}")
        for size in ("1200x", "736x", "564x", "474x"):
            cands.append(f"https://i.pinimg.com/{size}/{rel}.jpg")
        stem = rel.split("/")[-1][:12]
    else:
        cands.append(url)
        stem = re.sub(r"[^a-zA-Z0-9]+", "_", urllib.parse.urlparse(url).path.split("/")[-1])[:16] or "img"

    if url not in cands:
        cands.append(url)

    for cand in cands:
        req = urllib.request.Request(cand, headers=IMG_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = resp.read()
            ext = detect_ext(data)
            if not ext or len(data) < 250:
                continue
            fname = f"url_{idx:03d}_{stem}{ext}"
            (out_dir / fname).write_bytes(data)
            tier = "originals" if "/originals/" in cand else "fallback"
            return {"name": fname, "tier": tier, "url": cand, "bytes": len(data)}
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
            continue
    return None


def download_url_list(text: str, out_dir: Path, max_urls: int = 1000) -> Dict:
    """Extract and concurrently download unique image URLs from pasted text."""
    urls = extract_urls_from_text(text)
    if not urls:
        raise ValueError("Metin içinde geçerli görsel URL'si bulunamadı.")
    targets = urls[:max_urls]
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(_download_generic_url, i + 1, u, out_dir) for i, u in enumerate(targets)]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res:
                results.append(res)
    results.sort(key=lambda r: r["name"])
    orig_cnt = sum(1 for r in results if r["tier"] == "originals")
    failed = len(targets) - len(results)
    msg = f"{len(results)} / {len(targets)} görsel indirildi ({orig_cnt} orijinal çözünürlük)."
    if failed:
        msg += f" {failed} bağlantı indirilemedi."
    return {
        "fetched": results,
        "found_count": len(urls),
        "downloaded_count": len(results),
        "originals_count": orig_cnt,
        "failed_count": failed,
        "message": msg,
    }


def fetch_board_images(board_url: str, out_dir: Path, max_pins: int = 1000) -> Dict:
    """Fetch ALL high-resolution pins from a public Pinterest board URL into out_dir."""
    url = _resolve_short_url(validate_pinterest_url(board_url))
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) Primary: full paginated BoardResource + BoardFeedResource JSON API (no 25-pin cap!)
    api_res = _fetch_board_via_resource_api(url, max_pins=max_pins)
    if api_res and api_res.get("urls"):
        dl = download_url_list("\n".join(api_res["urls"]), out_dir, max_urls=max_pins)
        total_pins = api_res["pin_count_found"]
        dups = total_pins - dl["found_count"]
        parts = [f"'{api_res['board_name']}' panosundan {dl['downloaded_count']} benzersiz orijinal pin indirildi"]
        detail = [f"panoda {total_pins} gerçek pin"]
        if dups > 0:
            detail.append(f"{dups} aynı görsel elendi")
        if dl["failed_count"] > 0:
            detail.append(f"{dl['failed_count']} indirilemedi")
        msg = f"{parts[0]} ({', '.join(detail)})."
        return {
            "fetched": dl["fetched"],
            "reported_count": api_res.get("reported_count"),
            "pin_count_found": total_pins,
            "downloaded_count": dl["downloaded_count"],
            "limited_by_login": False,
            "message": msg,
        }

    # 2) Fallback: HTML parse
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Pinterest sayfası açılamadı (HTTP {e.code}). Pano gizli veya erişim engelli olabilir.")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Pinterest bağlantısına ulaşılamadı: {e}")

    found, reported_count = extract_pinimg_hashes(html)
    if not found:
        return {
            "fetched": [],
            "reported_count": reported_count,
            "limited_by_login": True,
            "message": "Bu pano gizli olabilir veya pin bulunamadı. Gizli panolar için görselleri bilgisayarınızdan yükleyebilirsiniz.",
        }

    targets = found[:max_pins]
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_download_best, i + 1, rel, ext, out_dir) for i, (rel, ext) in enumerate(targets)]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res:
                results.append(res)
    results.sort(key=lambda r: r["name"])
    return {
        "fetched": results,
        "reported_count": reported_count,
        "limited_by_login": bool(reported_count and len(results) < reported_count),
        "message": f"{len(results)} pin yüksek çözünürlükle indirildi.",
    }
