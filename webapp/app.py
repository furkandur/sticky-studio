"""Sticky Studio — Local Web Application Server (stdlib ThreadingHTTPServer).

Run:
    py webapp/app.py
Then open:
    http://127.0.0.1:8080
"""

from __future__ import annotations

import base64
import concurrent.futures
import gc
import io
import json
import mimetypes
import os
import re
import shutil
import sys
import time
import uuid
import zipfile
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import urlparse

from PIL import Image

WEB_DIR = Path(__file__).resolve().parent
ROOT_DIR = WEB_DIR.parent
STATIC_DIR = WEB_DIR / "static"
SESSIONS_DIR = WEB_DIR / "sessions"
LOCAL_PINS_DIR = ROOT_DIR / "pins"

sys.path.insert(0, str(WEB_DIR))
from pinterest_fetcher import download_url_list, fetch_board_images  # noqa: E402
from sticker_engine import (  # noqa: E402
    ExtractOptions,
    LayoutOptions,
    ai_split_sheet,
    clean_piece_background,
    classify_shape,
    detect_multi_sheet_info,
    extract_from_image,
    extract_manual_box,
    is_ai_available,
    load_rgba_capped,
    render_pages,
    split_and_classify_image,
    tune_piece_background,
)

_LAST_CLEANUP_TS = 0.0


def _get_worker_count(max_local: int = 4) -> int:
    """Return a container-safe worker count (os.cpu_count() reports physical host cores in Docker/Railway!)."""
    raw = os.environ.get("STICKY_MAX_WORKERS", "")
    if raw.isdigit():
        return max(1, int(raw))
    if "PORT" in os.environ:
        return 2
    return min(max_local, max(2, os.cpu_count() or 2))


def _save_piece_to_disk(sid: str, dirs: Dict[str, Path], idx: int, fname: str, item: dict) -> Tuple[dict, dict]:
    """Write a single extracted sticker piece directly to disk and return lightweight JSON metadata only."""
    split_p = dirs["split"] / fname
    ext_p = dirs["extracted"] / fname
    thumb_p = dirs["thumbs"] / fname
    Image.fromarray(item["rgba"], "RGBA").save(split_p, "PNG", compress_level=1)
    im_clean = Image.fromarray(item["cleaned"], "RGBA")
    im_clean.save(ext_p, "PNG", compress_level=1)
    h, w = item["cleaned"].shape[:2]
    im_clean.thumbnail((220, 220), Image.Resampling.BILINEAR)
    im_clean.save(thumb_p, "PNG", compress_level=1)
    im_clean.close()
    split_rec = {
        "id": fname,
        "idx": idx,
        "source": item["source"],
        "rule": item["rule"],
        "keep_alpha": bool(item.get("keep_alpha", False)),
        "already_cleaned": bool(item.get("already_cleaned", False)),
        "src_box": item.get("src_box"),
        "include": True,
        "w": int(w),
        "h": int(h),
    }
    clean_rec = {
        "id": fname,
        "idx": idx,
        "source": item["source"],
        "rule": item["rule"],
        "keep_alpha": bool(item.get("keep_alpha", False)),
        "has_src_box": bool(item.get("src_box")),
        "tuned": False,
        "tune": None,
        "include": True,
        "w": int(w),
        "h": int(h),
        "url": f"/api/session/{sid}/file/thumbs/{fname}",
    }
    return split_rec, clean_rec


def _extract_source_pieces(
    src: Path,
    mode: str,
    min_area: int,
    bg_tolerance: float,
    preserve_alpha: bool,
    remove_bg: bool,
) -> Tuple[List[dict], bool, str | None]:
    """Extract & clean all sticker pieces from a single source file using memory-capped image loading."""
    try:
        if mode == "sheet":
            arr = load_rgba_capped(src)
            return ([{
                "rgba": arr,
                "cleaned": arr,
                "keep_alpha": False,
                "rule": "sheet",
                "source": src.name,
                "already_cleaned": False,
                "src_box": None,
            }], False, None)

        if mode in ("ai", "split") and is_ai_available():
            arr = load_rgba_capped(src)
            # Already-transparent multi-component PNGs preserve their native alpha
            if float((arr[:, :, 3] < 128).mean()) > 0.02:
                del arr
                pieces, suspect = split_and_classify_image(src, split_multi=True, min_area=min_area)
                out_items = []
                for item in pieces:
                    item["cleaned"] = clean_piece_background(
                        item["rgba"], rule=item["rule"],
                        keep_alpha=bool(item.get("keep_alpha", False)),
                        already_cleaned=bool(item.get("already_cleaned", False)),
                        remove_bg=remove_bg, bg_tolerance=bg_tolerance,
                        preserve_alpha=preserve_alpha, source_name=src.name,
                        use_ai=True,
                    )
                    out_items.append(item)
                return (out_items, suspect, None)

            raw_ai = ai_split_sheet(arr[:, :, :3], min_area=min_area)
            del arr
            out_items = []
            for rgba, ka, fr, sbox in raw_ai:
                rule = classify_shape(rgba, force_rule=fr)
                out_items.append({
                    "rgba": rgba,
                    "cleaned": rgba,
                    "keep_alpha": ka,
                    "rule": rule,
                    "source": src.name,
                    "already_cleaned": True,
                    "src_box": list(sbox) if sbox else None,
                })
            if not out_items:
                pieces, suspect = split_and_classify_image(src, split_multi=False, min_area=min_area)
                for item in pieces:
                    item["cleaned"] = clean_piece_background(
                        item["rgba"], rule=item["rule"],
                        keep_alpha=item["keep_alpha"], already_cleaned=item["already_cleaned"],
                        remove_bg=remove_bg, bg_tolerance=bg_tolerance,
                        preserve_alpha=preserve_alpha, source_name=src.name,
                        use_ai=True,
                    )
                    out_items.append(item)
                return (out_items, suspect, None)
            return (out_items, False, None)

        do_split = (mode != "single")
        pieces, suspect = split_and_classify_image(src, split_multi=do_split, min_area=min_area)
        out_items = []
        for item in pieces:
            cleaned = clean_piece_background(
                item["rgba"],
                rule=item["rule"],
                keep_alpha=bool(item.get("keep_alpha", False)),
                already_cleaned=bool(item.get("already_cleaned", False)),
                remove_bg=remove_bg,
                bg_tolerance=bg_tolerance,
                preserve_alpha=preserve_alpha,
                source_name=src.name,
                use_ai=True,
            )
            item["cleaned"] = cleaned
            out_items.append(item)
        return (out_items, suspect, None)
    except Exception as e:
        return ([], False, str(e))


def cleanup_old_sessions(max_age_hours: float = 24.0, empty_age_hours: float = 1.0) -> int:
    """Remove expired session directories to keep local and Railway disk tidy."""
    global _LAST_CLEANUP_TS
    now = time.time()
    _LAST_CLEANUP_TS = now
    if not SESSIONS_DIR.is_dir():
        return 0
    removed = 0
    for d in list(SESSIONS_DIR.iterdir()):
        if not d.is_dir():
            continue
        try:
            mtime = d.stat().st_mtime
            src_dir = d / "sources"
            has_sources = src_dir.is_dir() and any(src_dir.iterdir())
            if has_sources:
                for p in src_dir.iterdir():
                    mtime = max(mtime, p.stat().st_mtime)
            age_h = (now - mtime) / 3600.0
            limit = max_age_hours if has_sources else empty_age_hours
            if age_h > limit:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        except Exception:
            continue
    return removed

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VALID_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


def get_session_dirs(sid: str) -> Dict[str, Path]:
    if not VALID_ID_RE.match(sid):
        raise ValueError("Geçersiz oturum kimliği.")
    base = SESSIONS_DIR / sid
    dirs = {
        "base": base,
        "sources": base / "sources",
        "split": base / "split",
        "split_thumbs": base / "split_thumbs",
        "extracted": base / "extracted",
        "thumbs": base / "thumbs",
        "pages": base / "pages",
        "split_manifest": base / "split_manifest.json",
        "manifest": base / "manifest.json",
    }
    for key in ("base", "sources", "split", "split_thumbs", "extracted", "thumbs", "pages"):
        dirs[key].mkdir(parents=True, exist_ok=True)
    return dirs


def save_thumb(src_path: Path, dst_path: Path, max_side: int = 240) -> None:
    im = Image.open(src_path).convert("RGBA")
    im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    im.save(dst_path, "PNG")


def parse_multipart_files(content_type: str, body: bytes) -> List[Tuple[str, bytes]]:
    """Parse multipart/form-data file uploads using Python stdlib email parser."""
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = BytesParser(policy=email_default_policy).parsebytes(header + body)
    files: List[Tuple[str, bytes]] = []
    if not msg.is_multipart():
        return files
    for part in msg.iter_parts():
        filename = part.get_filename()
        if not filename:
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        files.append((Path(filename).name, payload))
    return files


def sanitize_filename(name: str, fallback_idx: int) -> str:
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", Path(name).stem)[:40].strip("_") or f"img_{fallback_idx:03d}"
    ext = Path(name).suffix.lower()
    if ext not in IMAGE_EXTS:
        ext = ".png"
    return f"{stem}{ext}"


def list_sources(sid: str) -> List[dict]:
    dirs = get_session_dirs(sid)
    out = []
    for p in sorted(dirs["sources"].iterdir()):
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        try:
            with Image.open(p) as im:
                w, h = im.size
        except Exception:
            continue
        out.append({
            "name": p.name,
            "w": w,
            "h": h,
            "url": f"/api/session/{sid}/file/sources/{p.name}",
        })
    return out


class StickyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        # Keep console logs concise
        sys.stderr.write(f"[Sticky] {fmt % args}\n")

    def _send_bytes(self, status: int, data: bytes, content_type: str, extra_headers: Dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _read_body(self, max_bytes: int = 120 * 1024 * 1024) -> bytes:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return b""
        if length > max_bytes:
            raise ValueError("İstek boyutu çok büyük.")
        return self.rfile.read(length)

    def _read_json(self) -> dict:
        body = self._read_body()
        if not body:
            return {}
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        # Static index
        if path == "/" or path == "/index.html":
            idx = STATIC_DIR / "index.html"
            if not idx.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "index.html bulunamadı."})
                return
            self._send_bytes(HTTPStatus.OK, idx.read_bytes(), "text/html; charset=utf-8")
            return

        # Favicon shortcut
        if path == "/favicon.ico" or path == "/favicon.svg":
            fav = STATIC_DIR / "favicon.svg"
            if fav.is_file():
                self._send_bytes(HTTPStatus.OK, fav.read_bytes(), "image/svg+xml; charset=utf-8")
                return

        # Static assets
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            if ".." in rel or "/" in rel or "\\" in rel:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Erişim engellendi."})
                return
            target = STATIC_DIR / rel
            if not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Dosya bulunamadı."})
                return
            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif target.suffix == ".svg":
                ctype = "image/svg+xml; charset=utf-8"
            self._send_bytes(HTTPStatus.OK, target.read_bytes(), ctype or "application/octet-stream")
            return

        # App info (checks if ../pins exists & AI availability)
        if path == "/api/info":
            local_count = 0
            if LOCAL_PINS_DIR.is_dir():
                local_count = sum(
                    1 for p in LOCAL_PINS_DIR.iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )
            self._send_json(HTTPStatus.OK, {
                "local_pins_count": local_count,
                "local_pins_available": local_count > 0,
                "ai_available": is_ai_available(),
            })
            return

        # Serve session files: /api/session/<sid>/file/<kind>/<filename>
        m_file = re.match(r"^/api/session/([a-zA-Z0-9_-]+)/file/(sources|split|split_thumbs|extracted|thumbs|pages)/([^/]+)$", path)
        if m_file:
            sid, kind, fname = m_file.groups()
            if not SAFE_NAME_RE.match(fname) or ".." in fname:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Geçersiz dosya adı."})
                return
            try:
                dirs = get_session_dirs(sid)
            except ValueError as e:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
                return
            target = dirs[kind] / fname
            if not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Dosya bulunamadı."})
                return
            ctype, _ = mimetypes.guess_type(str(target))
            extra = {}
            if kind == "pages" and "download=1" in parsed.query:
                extra["Content-Disposition"] = f'attachment; filename="{fname}"'
            self._send_bytes(HTTPStatus.OK, target.read_bytes(), ctype or "application/octet-stream", extra)
            return

        # Download ZIP: /api/session/<sid>/download/zip
        m_zip = re.match(r"^/api/session/([a-zA-Z0-9_-]+)/download/zip$", path)
        if m_zip:
            sid = m_zip.group(1)
            dirs = get_session_dirs(sid)
            zpath = dirs["pages"] / "sticky_pages.zip"
            if not zpath.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Henüz sayfa oluşturulmadı."})
                return
            self._send_bytes(
                HTTPStatus.OK,
                zpath.read_bytes(),
                "application/zip",
                {"Content-Disposition": 'attachment; filename="sticky_pages.zip"'},
            )
            return

        # Download PDF: /api/session/<sid>/download/pdf
        m_pdf = re.match(r"^/api/session/([a-zA-Z0-9_-]+)/download/pdf$", path)
        if m_pdf:
            sid = m_pdf.group(1)
            dirs = get_session_dirs(sid)
            ppath = dirs["pages"] / "sticky_pages.pdf"
            if not ppath.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Henüz PDF oluşturulmadı."})
                return
            self._send_bytes(
                HTTPStatus.OK,
                ppath.read_bytes(),
                "application/pdf",
                {"Content-Disposition": 'attachment; filename="sticky_pages.pdf"'},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen adres."})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            # Create a new session
            if path == "/api/session":
                if time.time() - _LAST_CLEANUP_TS > 600:
                    cleanup_old_sessions()
                sid = uuid.uuid4().hex[:16]
                get_session_dirs(sid)
                self._send_json(HTTPStatus.OK, {"session_id": sid, "ai_available": is_ai_available()})
                return

            # Clear session sources
            if path == "/api/clear-sources":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                for key in ("sources", "split", "split_thumbs", "extracted", "thumbs", "pages"):
                    for old in dirs[key].iterdir():
                        if old.is_file():
                            old.unlink()
                for mf in ("split_manifest", "manifest"):
                    if dirs[mf].is_file():
                        dirs[mf].unlink()
                self._send_json(HTTPStatus.OK, {"sources": []})
                return

            # Delete a single source image
            if path == "/api/delete-source":
                data = self._read_json()
                sid = data.get("session_id", "")
                fname = data.get("name", "")
                if not SAFE_NAME_RE.match(fname):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz dosya adı."})
                    return
                dirs = get_session_dirs(sid)
                target = dirs["sources"] / fname
                if target.is_file():
                    target.unlink()
                self._send_json(HTTPStatus.OK, {"sources": list_sources(sid)})
                return

            # Load existing local pins/ folder
            if path == "/api/load-local-pins":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                if not LOCAL_PINS_DIR.is_dir():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Yerel pins/ klasörü bulunamadı."})
                    return
                if data.get("replace", True):
                    for old in dirs["sources"].iterdir():
                        if old.is_file():
                            old.unlink()
                copied = 0
                for p in sorted(LOCAL_PINS_DIR.iterdir()):
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                        shutil.copy2(p, dirs["sources"] / p.name)
                        copied += 1
                self._send_json(HTTPStatus.OK, {
                    "message": f"Yerel pins/ klasöründen {copied} görsel yüklendi.",
                    "sources": list_sources(sid),
                })
                return

            # Fetch Pinterest board URL
            if path == "/api/fetch-pinterest":
                data = self._read_json()
                sid = data.get("session_id", "")
                url = data.get("url", "")
                max_pins = max(1, min(1500, int(data.get("max_pins", 1000))))
                dirs = get_session_dirs(sid)
                if data.get("replace", True):
                    for old in dirs["sources"].iterdir():
                        if old.is_file():
                            old.unlink()
                res = fetch_board_images(url, dirs["sources"], max_pins=max_pins)
                res["sources"] = list_sources(sid)
                self._send_json(HTTPStatus.OK, res)
                return

            # Import pasted URL list (from bookmarklet / console collector)
            if path == "/api/import-urls":
                data = self._read_json()
                sid = data.get("session_id", "")
                text = str(data.get("text", ""))
                max_urls = max(1, min(1500, int(data.get("max_urls", 1000))))
                dirs = get_session_dirs(sid)
                if data.get("replace", True):
                    for old in dirs["sources"].iterdir():
                        if old.is_file():
                            old.unlink()
                res = download_url_list(text, dirs["sources"], max_urls=max_urls)
                dbg = data.get("debug") or {}
                sys.stderr.write(
                    f"[Sticky][IMPORT] sid={sid} found={res.get('found_count')} dl={res.get('downloaded_count')} "
                    f"fail={res.get('failed_count')} dbg={json.dumps(dbg, ensure_ascii=False)}\n"
                )
                res["sources"] = list_sources(sid)
                self._send_json(HTTPStatus.OK, res)
                return

            # Upload local images (multipart/form-data)
            m_up = re.match(r"^/api/upload/([a-zA-Z0-9_-]+)$", path)
            if m_up:
                sid = m_up.group(1)
                dirs = get_session_dirs(sid)
                ctype = self.headers.get("Content-Type", "")
                if "multipart/form-data" not in ctype:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "multipart/form-data bekleniyor."})
                    return
                body = self._read_body(max_bytes=200 * 1024 * 1024)
                files = parse_multipart_files(ctype, body)
                saved = 0
                existing_count = len(list(dirs["sources"].iterdir()))
                for i, (orig_name, payload) in enumerate(files, start=1):
                    fname = sanitize_filename(orig_name, existing_count + i)
                    # Avoid collisions
                    target = dirs["sources"] / fname
                    n = 1
                    while target.exists():
                        target = dirs["sources"] / f"{Path(fname).stem}_{n}{Path(fname).suffix}"
                        n += 1
                    target.write_bytes(payload)
                    try:
                        with Image.open(target) as im:
                            im.verify()
                        saved += 1
                    except Exception:
                        target.unlink(missing_ok=True)
                self._send_json(HTTPStatus.OK, {
                    "saved": saved,
                    "message": f"{saved} görsel yüklendi.",
                    "sources": list_sources(sid),
                })
                return

            # Step 1 Helper: Analyze all uploaded/fetched sources in parallel (multi-sheet vs single)
            if path == "/api/analyze-sources":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                min_area = int(data.get("min_area", 1200))
                src_files = sorted(
                    p for p in dirs["sources"].iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )

                def analyze_one(src: Path):
                    try:
                        info = detect_multi_sheet_info(src, min_area=min_area)
                        with Image.open(src) as im:
                            w, h = im.size
                        is_multi = bool(info.get("is_multi"))
                        return {
                            "name": src.name,
                            "w": int(w),
                            "h": int(h),
                            "url": f"/api/session/{sid}/file/sources/{src.name}",
                            "is_multi": is_multi,
                            "estimated_count": int(info.get("estimated_count", 1)),
                            "default_mode": ("ai" if is_ai_available() else "split") if is_multi else "single",
                        }
                    except Exception:
                        return None

                max_workers = _get_worker_count(max_local=4)
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    analyzed = [x for x in pool.map(analyze_one, src_files) if x]
                gc.collect()
                self._send_json(HTTPStatus.OK, {"sources": analyzed})
                return

            # Chunked Step 1 -> Step 2 (Init): reset manifests/dirs for streaming batch processing
            if path == "/api/process-init":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                for key in ("split", "split_thumbs", "extracted", "thumbs", "pages"):
                    for old in dirs[key].iterdir():
                        if old.is_file():
                            old.unlink()
                dirs["split_manifest"].write_text("[]", encoding="utf-8")
                dirs["manifest"].write_text("[]", encoding="utf-8")
                src_files = sorted(
                    p.name for p in dirs["sources"].iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )
                if not src_files:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce en az bir görsel ekleyin."})
                    return
                gc.collect()
                self._send_json(HTTPStatus.OK, {
                    "ok": True,
                    "total_sources": len(src_files),
                    "sources": src_files,
                })
                return

            # Chunked Step 1 -> Step 2 (Batch): process 1-3 sources, write directly to disk, free RAM immediately
            if path == "/api/process-batch":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                req_names = [str(n) for n in (data.get("sources") or []) if SAFE_NAME_RE.match(str(n))]
                source_modes = data.get("source_modes") or {}
                min_area = int(data.get("min_area", 1200))
                bg_tolerance = float(data.get("bg_tolerance", 20.0))
                preserve_alpha = bool(data.get("preserve_alpha", True))
                remove_bg = bool(data.get("remove_bg", True))

                split_meta = json.loads(dirs["split_manifest"].read_text(encoding="utf-8")) if dirs["split_manifest"].is_file() else []
                clean_meta = json.loads(dirs["manifest"].read_text(encoding="utf-8")) if dirs["manifest"].is_file() else []
                counter = max([int(m.get("idx", 0)) for m in split_meta] or [0])

                added_clean = []
                suspect_sources = []
                default_m = "ai" if is_ai_available() else "split"

                for name in req_names:
                    src = dirs["sources"] / name
                    if not src.is_file():
                        continue
                    mode = str(source_modes.get(name, default_m))
                    pieces, suspect, err = _extract_source_pieces(
                        src, mode=mode, min_area=min_area, bg_tolerance=bg_tolerance,
                        preserve_alpha=preserve_alpha, remove_bg=remove_bg,
                    )
                    if err:
                        suspect_sources.append({"source": name, "reason": err})
                    else:
                        if suspect:
                            suspect_sources.append({"source": name, "reason": "kontrol önerilir"})
                        for item in pieces:
                            counter += 1
                            fname = f"p{counter:04d}.png"
                            s_rec, c_rec = _save_piece_to_disk(sid, dirs, counter, fname, item)
                            split_meta.append(s_rec)
                            clean_meta.append(c_rec)
                            added_clean.append(c_rec)
                    del pieces
                    gc.collect()

                dirs["split_manifest"].write_text(json.dumps(split_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                dirs["manifest"].write_text(json.dumps(clean_meta, ensure_ascii=False, indent=2), encoding="utf-8")

                self._send_json(HTTPStatus.OK, {
                    "added": added_clean,
                    "processed_count": len(req_names),
                    "total_stickers": len(clean_meta),
                    "suspect_sources": suspect_sources,
                })
                return

            # Unified Step 1 -> Step 2 (Single-request endpoint, streamed to disk per source so RAM stays flat!)
            if path == "/api/process":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                source_modes = data.get("source_modes") or {}
                min_area = int(data.get("min_area", 1200))
                bg_tolerance = float(data.get("bg_tolerance", 20.0))
                preserve_alpha = bool(data.get("preserve_alpha", True))
                remove_bg = bool(data.get("remove_bg", True))

                for key in ("split", "split_thumbs", "extracted", "thumbs", "pages"):
                    for old in dirs[key].iterdir():
                        if old.is_file():
                            old.unlink()
                for mf in ("split_manifest", "manifest"):
                    if dirs[mf].is_file():
                        dirs[mf].unlink()

                src_files = sorted(
                    p for p in dirs["sources"].iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )
                if not src_files:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce en az bir görsel ekleyin."})
                    return

                split_meta = []
                clean_meta = []
                suspect_sources = []
                counter = 0
                default_m = "ai" if is_ai_available() else "split"

                for src in src_files:
                    mode = str(source_modes.get(src.name, default_m))
                    pieces, suspect, err = _extract_source_pieces(
                        src, mode=mode, min_area=min_area, bg_tolerance=bg_tolerance,
                        preserve_alpha=preserve_alpha, remove_bg=remove_bg,
                    )
                    if err:
                        suspect_sources.append({"source": src.name, "reason": err})
                    else:
                        if suspect:
                            suspect_sources.append({"source": src.name, "reason": "kontrol önerilir"})
                        for item in pieces:
                            counter += 1
                            fname = f"p{counter:04d}.png"
                            s_rec, c_rec = _save_piece_to_disk(sid, dirs, counter, fname, item)
                            split_meta.append(s_rec)
                            clean_meta.append(c_rec)
                    del pieces
                    gc.collect()

                dirs["split_manifest"].write_text(json.dumps(split_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                dirs["manifest"].write_text(json.dumps(clean_meta, ensure_ascii=False, indent=2), encoding="utf-8")

                self._send_json(HTTPStatus.OK, {
                    "stickers": clean_meta,
                    "source_count": len(src_files),
                    "unique_count": sum(1 for s in clean_meta if s["rule"] == "unique"),
                    "rect_count": sum(1 for s in clean_meta if s["rule"] == "rect"),
                    "sheet_count": sum(1 for s in clean_meta if s["rule"] == "sheet"),
                    "suspect_sources": suspect_sources,
                })
                return

            # Reprocess a single source page in Step 2 (e.g., convert to Tam Sayfa, re-split with AI, or auto split)
            if path == "/api/reprocess-source":
                data = self._read_json()
                sid = data.get("session_id", "")
                src_name = str(data.get("source", ""))
                mode = str(data.get("mode", "ai"))
                min_area = int(data.get("min_area", 1200))
                bg_tolerance = float(data.get("bg_tolerance", 20.0))
                if not SAFE_NAME_RE.match(src_name):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz kaynak adı."})
                    return
                dirs = get_session_dirs(sid)
                src_p = dirs["sources"] / src_name
                if not src_p.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Kaynak görsel bulunamadı."})
                    return

                import numpy as np
                split_meta = json.loads(dirs["split_manifest"].read_text(encoding="utf-8")) if dirs["split_manifest"].is_file() else []
                clean_meta = json.loads(dirs["manifest"].read_text(encoding="utf-8")) if dirs["manifest"].is_file() else []

                # Remove old items belonging to this source
                old_ids = {m["id"] for m in clean_meta if m.get("source") == src_name}
                for oid in old_ids:
                    for folder in ("split", "extracted", "thumbs"):
                        p = dirs[folder] / oid
                        if p.is_file():
                            p.unlink()
                split_meta = [m for m in split_meta if m.get("source") != src_name]
                clean_meta = [m for m in clean_meta if m.get("source") != src_name]
                next_idx = max([int(m.get("idx", 0)) for m in split_meta] or [0])

                new_items = []
                if mode == "sheet":
                    arr = load_rgba_capped(src_p)
                    new_items.append({
                        "rgba": arr, "cleaned": arr, "keep_alpha": False,
                        "rule": "sheet", "source": src_name, "already_cleaned": False, "src_box": None,
                    })
                elif mode == "ai":
                    arr = load_rgba_capped(src_p)
                    raw_ai = ai_split_sheet(arr[:, :, :3], min_area=min_area)
                    for rgba, ka, fr, sbox in raw_ai:
                        new_items.append({
                            "rgba": rgba, "cleaned": rgba, "keep_alpha": ka,
                            "rule": classify_shape(rgba, force_rule=fr),
                            "source": src_name, "already_cleaned": True,
                            "src_box": list(sbox) if sbox else None,
                        })
                    if not new_items:
                        cleaned, raw_v = tune_piece_background(arr, rule="unique", bg_tolerance=bg_tolerance, use_ai=True)
                        new_items.append({
                            "rgba": arr, "cleaned": cleaned, "keep_alpha": False,
                            "rule": classify_shape(cleaned), "source": src_name,
                            "already_cleaned": False, "src_box": None,
                        })
                    del arr
                else:
                    pieces, _ = split_and_classify_image(src_p, split_multi=(mode != "single"), min_area=min_area)
                    for item in pieces:
                        item["cleaned"] = clean_piece_background(
                            item["rgba"], rule=item["rule"],
                            keep_alpha=bool(item.get("keep_alpha", False)),
                            already_cleaned=bool(item.get("already_cleaned", False)),
                            remove_bg=True, bg_tolerance=bg_tolerance,
                            preserve_alpha=True, source_name=src_name,
                        )
                        new_items.append(item)

                added = []
                for item in new_items:
                    next_idx += 1
                    fname = f"p{next_idx:04d}_{uuid.uuid4().hex[:4]}.png"
                    Image.fromarray(item["rgba"], "RGBA").save(dirs["split"] / fname, "PNG", compress_level=1)
                    im_c = Image.fromarray(item["cleaned"], "RGBA")
                    im_c.save(dirs["extracted"] / fname, "PNG", compress_level=1)
                    im_c.thumbnail((220, 220), Image.Resampling.BILINEAR)
                    im_c.save(dirs["thumbs"] / fname, "PNG", compress_level=1)
                    h, w = item["cleaned"].shape[:2]
                    split_meta.append({
                        "id": fname, "idx": next_idx, "source": src_name,
                        "rule": item["rule"], "keep_alpha": bool(item.get("keep_alpha", False)),
                        "already_cleaned": bool(item.get("already_cleaned", False)),
                        "src_box": item.get("src_box"), "include": True, "w": int(w), "h": int(h),
                    })
                    rec = {
                        "id": fname, "idx": next_idx, "source": src_name,
                        "rule": item["rule"], "keep_alpha": bool(item.get("keep_alpha", False)),
                        "has_src_box": bool(item.get("src_box")), "tuned": False, "tune": None,
                        "include": True, "w": int(w), "h": int(h),
                        "url": f"/api/session/{sid}/file/thumbs/{fname}",
                    }
                    clean_meta.append(rec)
                    added.append(rec)

                dirs["split_manifest"].write_text(json.dumps(split_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                dirs["manifest"].write_text(json.dumps(clean_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                del new_items
                gc.collect()
                self._send_json(HTTPStatus.OK, {
                    "source": src_name,
                    "added_count": len(added),
                    "stickers": clean_meta,
                })
                return

            # Manual Box Crop from a source page -> adds a brand-new sticker cleanly
            if path == "/api/manual-crop":
                data = self._read_json()
                sid = data.get("session_id", "")
                src_name = str(data.get("source", ""))
                box = data.get("box")
                bg_mode = str(data.get("bg_mode", "ai"))
                bg_tolerance = float(data.get("bg_tolerance", 20.0))
                if not SAFE_NAME_RE.match(src_name) or not isinstance(box, list) or len(box) != 4:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz kırpma kutusu veya kaynak adı."})
                    return
                dirs = get_session_dirs(sid)
                src_p = dirs["sources"] / src_name
                if not src_p.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Kaynak görsel bulunamadı."})
                    return

                src_full = load_rgba_capped(src_p)
                cleaned, rule, src_box = extract_manual_box(src_full, box, bg_mode=bg_mode, bg_tolerance=bg_tolerance)
                x0, y0, x1, y1 = src_box
                raw_crop = src_full[y0:y1, x0:x1]

                split_meta = json.loads(dirs["split_manifest"].read_text(encoding="utf-8")) if dirs["split_manifest"].is_file() else []
                clean_meta = json.loads(dirs["manifest"].read_text(encoding="utf-8")) if dirs["manifest"].is_file() else []
                next_idx = max([int(m.get("idx", 0)) for m in split_meta] or [0]) + 1
                fname = f"m{next_idx:04d}_{uuid.uuid4().hex[:4]}.png"

                Image.fromarray(raw_crop, "RGBA").save(dirs["split"] / fname, "PNG", compress_level=1)
                im_c = Image.fromarray(cleaned, "RGBA")
                im_c.save(dirs["extracted"] / fname, "PNG", compress_level=1)
                im_c.thumbnail((220, 220), Image.Resampling.BILINEAR)
                im_c.save(dirs["thumbs"] / fname, "PNG", compress_level=1)
                h, w = cleaned.shape[:2]

                split_meta.append({
                    "id": fname, "idx": next_idx, "source": src_name,
                    "rule": rule, "keep_alpha": False, "already_cleaned": False,
                    "src_box": src_box, "include": True, "w": int(w), "h": int(h),
                })
                rec = {
                    "id": fname, "idx": next_idx, "source": src_name,
                    "rule": rule, "keep_alpha": False, "has_src_box": True,
                    "tuned": True, "tune": {"use_ai": bg_mode == "ai", "raw_mode": bg_mode == "raw", "bg_tolerance": bg_tolerance},
                    "include": True, "w": int(w), "h": int(h),
                    "url": f"/api/session/{sid}/file/thumbs/{fname}",
                }
                clean_meta.append(rec)
                dirs["split_manifest"].write_text(json.dumps(split_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                dirs["manifest"].write_text(json.dumps(clean_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                self._send_json(HTTPStatus.OK, {"sticker": rec, "stickers": clean_meta})
                return

            # Update a single sticker's category/include/delete on the manifest
            if path == "/api/update-sticker":
                data = self._read_json()
                sid = data.get("session_id", "")
                piece_id = str(data.get("id", ""))
                if not SAFE_NAME_RE.match(piece_id):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz sticker kimliği."})
                    return
                dirs = get_session_dirs(sid)
                if not dirs["manifest"].is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Oturum listesi bulunamadı."})
                    return
                manifest = json.loads(dirs["manifest"].read_text(encoding="utf-8"))
                split_manifest = json.loads(dirs["split_manifest"].read_text(encoding="utf-8")) if dirs["split_manifest"].is_file() else []
                if data.get("delete"):
                    manifest = [m for m in manifest if m["id"] != piece_id]
                    split_manifest = [m for m in split_manifest if m["id"] != piece_id]
                    for folder in ("split", "extracted", "thumbs"):
                        p = dirs[folder] / piece_id
                        if p.is_file():
                            p.unlink()
                else:
                    for m in manifest:
                        if m["id"] == piece_id:
                            if data.get("rule") in ("unique", "rect", "sheet"):
                                m["rule"] = data["rule"]
                            if "include" in data:
                                m["include"] = bool(data["include"])
                            if "custom_cm" in data:
                                val = data["custom_cm"]
                                m["custom_cm"] = float(val) if (val is not None and str(val).strip() != "" and float(val) > 0) else None
                            if "custom_axis" in data:
                                ax = data["custom_axis"]
                                m["custom_axis"] = ax if ax in ("width", "height") else None
                    for s in split_manifest:
                        if s["id"] == piece_id:
                            if data.get("rule") in ("unique", "rect", "sheet"):
                                s["rule"] = data["rule"]
                            if "include" in data:
                                s["include"] = bool(data["include"])
                dirs["manifest"].write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                if split_manifest:
                    dirs["split_manifest"].write_text(json.dumps(split_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            # Step 2A (legacy compat): Detect multi-sticker sheets in parallel (fast!)
            if path == "/api/detect-sheets":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                min_area = int(data.get("min_area", 1200))
                src_files = sorted(
                    p for p in dirs["sources"].iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )
                if not src_files:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce en az bir görsel ekleyin."})
                    return

                def inspect_one(src: Path):
                    try:
                        info = detect_multi_sheet_info(src, min_area=min_area)
                        with Image.open(src) as im:
                            w, h = im.size
                        return (src.name, w, h, info)
                    except Exception:
                        return (src.name, 0, 0, {"is_multi": False, "estimated_count": 1})

                max_workers = min(8, max(2, os.cpu_count() or 4))
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    rows = list(pool.map(inspect_one, src_files))

                sheets = []
                single_count = 0
                for name, w, h, info in rows:
                    if info.get("is_multi"):
                        sheets.append({
                            "name": name,
                            "w": w,
                            "h": h,
                            "estimated_count": info["estimated_count"],
                            "url": f"/api/session/{sid}/file/sources/{name}",
                        })
                    else:
                        single_count += 1
                self._send_json(HTTPStatus.OK, {
                    "sheets": sheets,
                    "single_count": single_count,
                    "total_sources": len(src_files),
                })
                return

            # Step 2B: Split selected sheets in parallel & classify Unique / Dörtgen / Tam Sayfa
            if path == "/api/split":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                split_multi = bool(data.get("split_multi", True))
                min_area = int(data.get("min_area", 1200))
                sheet_sources = set(data.get("sheet_sources") or [])

                for key in ("split", "split_thumbs", "extracted", "thumbs", "pages"):
                    for old in dirs[key].iterdir():
                        if old.is_file():
                            old.unlink()
                for mf in ("split_manifest", "manifest"):
                    if dirs[mf].is_file():
                        dirs[mf].unlink()

                src_files = sorted(
                    p for p in dirs["sources"].iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )
                if not src_files:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce en az bir görsel ekleyin."})
                    return

                import numpy as np

                def split_one(src: Path):
                    if src.name in sheet_sources:
                        arr = np.array(Image.open(src).convert("RGBA"))
                        return (src.name, [{
                            "rgba": arr,
                            "keep_alpha": False,
                            "rule": "sheet",
                            "source": src.name,
                            "already_cleaned": False,
                        }], False, None)
                    try:
                        pieces, suspect = split_and_classify_image(src, split_multi=split_multi, min_area=min_area)
                        return (src.name, pieces, suspect, None)
                    except Exception as e:
                        return (src.name, [], False, str(e))

                max_workers = min(8, max(2, os.cpu_count() or 4))
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    split_results = list(pool.map(split_one, src_files))

                # Assign deterministic sequential IDs and save PNGs + thumbnails in parallel
                save_jobs = []
                suspect_sources = []
                counter = 0
                for src_name, pieces, suspect, err in split_results:
                    if err:
                        suspect_sources.append({"source": src_name, "reason": err})
                        continue
                    if suspect:
                        suspect_sources.append({"source": src_name, "reason": "kontrol önerilir"})
                    for item in pieces:
                        counter += 1
                        fname = f"p{counter:04d}.png"
                        save_jobs.append((counter, fname, item))

                def write_piece(job):
                    idx, fname, item = job
                    out_p = dirs["split"] / fname
                    thumb_p = dirs["split_thumbs"] / fname
                    im = Image.fromarray(item["rgba"], "RGBA")
                    im.save(out_p, "PNG", compress_level=1)
                    im.thumbnail((220, 220), Image.Resampling.BILINEAR)
                    im.save(thumb_p, "PNG", compress_level=1)
                    h, w = item["rgba"].shape[:2]
                    return {
                        "id": fname,
                        "idx": idx,
                        "source": item["source"],
                        "rule": item["rule"],
                        "keep_alpha": item["keep_alpha"],
                        "already_cleaned": item["already_cleaned"],
                        "src_box": item.get("src_box"),
                        "include": True,
                        "w": int(w),
                        "h": int(h),
                        "url": f"/api/session/{sid}/file/split_thumbs/{fname}",
                    }

                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    items_meta = list(pool.map(write_piece, save_jobs))

                dirs["split_manifest"].write_text(json.dumps(items_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                self._send_json(HTTPStatus.OK, {
                    "items": items_meta,
                    "source_count": len(src_files),
                    "rect_count": sum(1 for s in items_meta if s["rule"] == "rect"),
                    "unique_count": sum(1 for s in items_meta if s["rule"] == "unique"),
                    "sheet_count": sum(1 for s in items_meta if s["rule"] == "sheet"),
                    "suspect_sources": suspect_sources,
                })
                return

            # Step 3: Clean backgrounds in parallel using user-confirmed Unique / Dörtgen / Tam Sayfa classification
            if path == "/api/clean":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                if not dirs["split_manifest"].is_file():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce Adım 2'de şekilleri ayırın."})
                    return

                import numpy as np
                split_manifest = json.loads(dirs["split_manifest"].read_text(encoding="utf-8"))
                overrides = data.get("overrides", {})
                tune_overrides = data.get("tune_overrides", {}) or {}
                remove_bg = bool(data.get("remove_bg", True))
                preserve_alpha = bool(data.get("preserve_alpha", True))
                bg_tolerance = float(data.get("bg_tolerance", 20.0))

                for key in ("extracted", "thumbs", "pages"):
                    for old in dirs[key].iterdir():
                        if old.is_file():
                            old.unlink()

                clean_jobs = []
                for m in split_manifest:
                    ov = overrides.get(m["id"], {})
                    inc = bool(ov.get("include", m.get("include", True)))
                    if not inc:
                        continue
                    rule = ov.get("rule", m["rule"])
                    if rule not in ("rect", "unique", "sheet"):
                        rule = m["rule"]
                    src_p = dirs["split"] / m["id"]
                    if not src_p.is_file():
                        continue
                    clean_jobs.append((m, rule, src_p, tune_overrides.get(m["id"])))

                def clean_one(job):
                    m, rule, src_p, custom_tune = job
                    arr = np.array(Image.open(src_p).convert("RGBA"))
                    if custom_tune:
                        src_full = None
                        src_box = m.get("src_box")
                        if src_box and m.get("source"):
                            full_p = dirs["sources"] / m["source"]
                            if full_p.is_file():
                                src_full = np.array(Image.open(full_p).convert("RGBA"))
                        cleaned, _ = tune_piece_background(
                            arr,
                            rule=rule,
                            bg_tolerance=float(custom_tune.get("bg_tolerance", bg_tolerance)),
                            edge_adjust=int(custom_tune.get("edge_adjust", 0)),
                            min_speck_pct=float(custom_tune.get("min_speck_pct", 20)),
                            fill_holes=bool(custom_tune.get("fill_holes", True)),
                            raw_mode=bool(custom_tune.get("raw_mode", False)),
                            keep_alpha=bool(m.get("keep_alpha", False)),
                            src_rgba_full=src_full,
                            src_box=src_box,
                            crop_expand=float(custom_tune.get("crop_expand", 0)),
                        )
                    else:
                        cleaned = clean_piece_background(
                            arr,
                            rule=rule,
                            keep_alpha=bool(m.get("keep_alpha", False)),
                            already_cleaned=bool(m.get("already_cleaned", False)),
                            remove_bg=remove_bg,
                            bg_tolerance=bg_tolerance,
                            preserve_alpha=preserve_alpha,
                            source_name=m.get("source", ""),
                        )
                    out_p = dirs["extracted"] / m["id"]
                    thumb_p = dirs["thumbs"] / m["id"]
                    im = Image.fromarray(cleaned, "RGBA")
                    im.save(out_p, "PNG", compress_level=1)
                    im.thumbnail((220, 220), Image.Resampling.BILINEAR)
                    im.save(thumb_p, "PNG", compress_level=1)
                    h, w = cleaned.shape[:2]
                    return {
                        "id": m["id"],
                        "idx": m["idx"],
                        "source": m["source"],
                        "rule": rule,
                        "keep_alpha": bool(m.get("keep_alpha", False)),
                        "has_src_box": bool(m.get("src_box")),
                        "tuned": bool(custom_tune),
                        "tune": custom_tune,
                        "include": True,
                        "w": int(w),
                        "h": int(h),
                        "url": f"/api/session/{sid}/file/thumbs/{m['id']}",
                    }

                max_workers = min(8, max(2, os.cpu_count() or 4))
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    cleaned_meta = list(pool.map(clean_one, clean_jobs))

                if not cleaned_meta:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Temizlenecek sticker seçilmedi."})
                    return

                dirs["manifest"].write_text(json.dumps(cleaned_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                self._send_json(HTTPStatus.OK, {
                    "stickers": cleaned_meta,
                    "rect_count": sum(1 for s in cleaned_meta if s["rule"] == "rect"),
                    "unique_count": sum(1 for s in cleaned_meta if s["rule"] == "unique"),
                    "sheet_count": sum(1 for s in cleaned_meta if s["rule"] == "sheet"),
                })
                return

            # Step 3B: Per-sticker interactive fine-tune preview & save
            if path == "/api/tune-sticker":
                data = self._read_json()
                sid = data.get("session_id", "")
                piece_id = str(data.get("id", ""))
                if not SAFE_NAME_RE.match(piece_id):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz sticker kimliği."})
                    return
                dirs = get_session_dirs(sid)
                if not dirs["split_manifest"].is_file() or not dirs["manifest"].is_file():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Sticker verisi bulunamadı."})
                    return

                import numpy as np
                split_manifest = json.loads(dirs["split_manifest"].read_text(encoding="utf-8"))
                manifest = json.loads(dirs["manifest"].read_text(encoding="utf-8"))
                s_item = next((x for x in split_manifest if x["id"] == piece_id), None)
                m_item = next((x for x in manifest if x["id"] == piece_id), None)
                if not s_item or not m_item:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Sticker bulunamadı."})
                    return

                split_p = dirs["split"] / piece_id
                if not split_p.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Kaynak parça dosyası bulunamadı."})
                    return

                bg_tolerance = float(data.get("bg_tolerance", 20.0))
                edge_adjust = int(data.get("edge_adjust", 0))
                min_speck_pct = float(data.get("min_speck_pct", 20.0))
                fill_holes = bool(data.get("fill_holes", True))
                raw_mode = bool(data.get("raw_mode", False))
                crop_expand = float(data.get("crop_expand", 0.0))
                use_ai = bool(data.get("use_ai", False))
                wand_ops = data.get("wand_ops") or []
                brush_overlay_b64 = data.get("brush_overlay_b64") or None
                save_flag = bool(data.get("save", False))
                include_raw = bool(data.get("include_raw", False))
                reset_flag = bool(data.get("reset", False))

                with Image.open(split_p) as im_sp:
                    arr = np.array(im_sp.convert("RGBA"))
                src_box = s_item.get("src_box")
                src_full = None
                if src_box and s_item.get("source"):
                    full_p = dirs["sources"] / s_item["source"]
                    if full_p.is_file():
                        src_full = load_rgba_capped(full_p)

                if reset_flag:
                    tuned = clean_piece_background(
                        arr,
                        rule=m_item["rule"],
                        keep_alpha=bool(s_item.get("keep_alpha", False)),
                        already_cleaned=bool(s_item.get("already_cleaned", False)),
                        remove_bg=True,
                        bg_tolerance=bg_tolerance,
                        preserve_alpha=True,
                        source_name=s_item.get("source", ""),
                    )
                    raw_view = arr
                else:
                    tuned, raw_view = tune_piece_background(
                        arr,
                        rule=m_item["rule"],
                        bg_tolerance=bg_tolerance,
                        edge_adjust=edge_adjust,
                        min_speck_pct=min_speck_pct,
                        fill_holes=fill_holes,
                        raw_mode=raw_mode,
                        keep_alpha=bool(s_item.get("keep_alpha", False)),
                        src_rgba_full=src_full,
                        src_box=src_box,
                        crop_expand=crop_expand,
                        max_preview_side=None if save_flag else 520,
                        use_ai=use_ai,
                        wand_ops=wand_ops,
                        brush_overlay_b64=brush_overlay_b64,
                    )

                def _to_data_url(rgba_arr: np.ndarray) -> str:
                    buf = io.BytesIO()
                    Image.fromarray(rgba_arr, "RGBA").save(buf, "PNG", compress_level=1)
                    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

                if save_flag:
                    out_p = dirs["extracted"] / piece_id
                    thumb_p = dirs["thumbs"] / piece_id
                    im = Image.fromarray(tuned, "RGBA")
                    im.save(out_p, "PNG", compress_level=1)
                    im.thumbnail((220, 220), Image.Resampling.BILINEAR)
                    im.save(thumb_p, "PNG", compress_level=1)
                    h, w = tuned.shape[:2]
                    tune_params = None if reset_flag else {
                        "bg_tolerance": bg_tolerance,
                        "edge_adjust": edge_adjust,
                        "min_speck_pct": min_speck_pct,
                        "fill_holes": fill_holes,
                        "raw_mode": raw_mode,
                        "crop_expand": crop_expand,
                        "use_ai": use_ai,
                        "wand_ops": wand_ops,
                    }
                    m_item["w"] = int(w)
                    m_item["h"] = int(h)
                    m_item["tuned"] = not reset_flag
                    m_item["tune"] = tune_params
                    dirs["manifest"].write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                    self._send_json(HTTPStatus.OK, {
                        "id": piece_id,
                        "w": int(w),
                        "h": int(h),
                        "tuned": not reset_flag,
                        "tune": tune_params,
                        "url": f"/api/session/{sid}/file/thumbs/{piece_id}",
                    })
                    return

                resp = {
                    "id": piece_id,
                    "w": int(tuned.shape[1]),
                    "h": int(tuned.shape[0]),
                    "has_src_box": bool(src_box),
                    "preview_url": _to_data_url(tuned),
                }
                if include_raw:
                    resp["raw_url"] = _to_data_url(raw_view)
                self._send_json(HTTPStatus.OK, resp)
                return

            # Legacy single-pass extract (kept for compatibility)
            if path == "/api/extract":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                opts = ExtractOptions(
                    split_multi=bool(data.get("split_multi", True)),
                    remove_bg=bool(data.get("remove_bg", True)),
                    bg_tolerance=float(data.get("bg_tolerance", 20.0)),
                    min_area=int(data.get("min_area", 1200)),
                    preserve_alpha=bool(data.get("preserve_alpha", True)),
                    close_radius=int(data.get("close_radius", 1)),
                )
                for key in ("extracted", "thumbs", "pages"):
                    for old in dirs[key].iterdir():
                        if old.is_file():
                            old.unlink()

                src_files = sorted(
                    p for p in dirs["sources"].iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTS
                )
                if not src_files:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce en az bir görsel ekleyin."})
                    return

                stickers_meta = []
                suspect_sources = []
                counter = 0
                for src in src_files:
                    try:
                        pieces, suspect = extract_from_image(src, opts)
                    except Exception as e:
                        suspect_sources.append({"source": src.name, "reason": str(e)})
                        continue
                    if suspect:
                        suspect_sources.append({"source": src.name, "reason": "kontrol önerilir"})
                    for item in pieces:
                        counter += 1
                        fname = f"s{counter:04d}.png"
                        out_p = dirs["extracted"] / fname
                        thumb_p = dirs["thumbs"] / fname
                        Image.fromarray(item["rgba"], "RGBA").save(out_p, "PNG")
                        save_thumb(out_p, thumb_p, max_side=220)
                        h, w = item["rgba"].shape[:2]
                        stickers_meta.append({
                            "id": fname,
                            "idx": counter,
                            "source": item["source"],
                            "rule": item["rule"],
                            "keep_alpha": item["keep_alpha"],
                            "include": True,
                            "w": int(w),
                            "h": int(h),
                            "url": f"/api/session/{sid}/file/thumbs/{fname}",
                        })

                dirs["manifest"].write_text(json.dumps(stickers_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                self._send_json(HTTPStatus.OK, {
                    "stickers": stickers_meta,
                    "source_count": len(src_files),
                    "rect_count": sum(1 for s in stickers_meta if s["rule"] == "rect"),
                    "unique_count": sum(1 for s in stickers_meta if s["rule"] == "unique"),
                    "suspect_sources": suspect_sources,
                })
                return

            # Render final print-ready sheets
            if path == "/api/layout":
                data = self._read_json()
                sid = data.get("session_id", "")
                dirs = get_session_dirs(sid)
                if not dirs["manifest"].is_file():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Önce stickerları ayırın."})
                    return
                manifest = json.loads(dirs["manifest"].read_text(encoding="utf-8"))
                by_id = {m["id"]: m for m in manifest}

                # Apply user overrides (include flag, rule toggle, per-sticker custom cm size exception)
                overrides = data.get("overrides", {})
                selected = []
                for m in manifest:
                    ov = overrides.get(m["id"], {})
                    inc = bool(ov.get("include", m.get("include", True)))
                    if not inc:
                        continue
                    rule = ov.get("rule", m["rule"])
                    if rule not in ("rect", "unique", "sheet"):
                        rule = m["rule"]
                    st_path = dirs["extracted"] / m["id"]
                    if not st_path.is_file():
                        continue
                    raw_cm = ov.get("custom_cm") if "custom_cm" in ov else m.get("custom_cm")
                    try:
                        custom_cm = float(raw_cm) if (raw_cm is not None and str(raw_cm).strip() != "" and float(raw_cm) > 0) else None
                    except (TypeError, ValueError):
                        custom_cm = None
                    raw_axis = ov.get("custom_axis") if "custom_axis" in ov else m.get("custom_axis")
                    custom_axis = raw_axis if raw_axis in ("width", "height") else None
                    selected.append({
                        "id": m["id"],
                        "path": st_path,
                        "rule": rule,
                        "keep_alpha": bool(m.get("keep_alpha", False)),
                        "custom_cm": custom_cm,
                        "custom_axis": custom_axis,
                    })

                if not selected:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Yerleştirilecek sticker seçilmedi."})
                    return

                opts = LayoutOptions(
                    paper_w_cm=max(5.0, min(100.0, float(data.get("paper_w_cm", 21.0)))),
                    paper_h_cm=max(5.0, min(150.0, float(data.get("paper_h_cm", 29.7)))),
                    dpi=max(72, min(600, int(data.get("dpi", 300)))),
                    rect_axis="height" if data.get("rect_axis") == "height" else "width",
                    rect_cm=max(0.4, min(40.0, float(data.get("rect_cm", 2.0)))),
                    unique_axis="width" if data.get("unique_axis") == "width" else "height",
                    unique_cm=max(0.4, min(40.0, float(data.get("unique_cm", 1.5)))),
                    sheet_axis="height" if data.get("sheet_axis") == "height" else "width",
                    sheet_cm=max(0.5, min(40.0, float(data.get("sheet_cm", 7.0)))),
                    margin_mm=max(0.0, min(50.0, float(data.get("margin_mm", 8.0)))),
                    gap_mm=max(0.0, min(30.0, float(data.get("gap_mm", 4.0)))),
                    contour_mm=max(0.0, min(10.0, float(data.get("contour_mm", 2.0)))),
                    cutline=bool(data.get("cutline", True)),
                    bg_mode="white" if data.get("bg_mode") == "white" else "transparent",
                    add_contour_to_rect=bool(data.get("add_contour_to_rect", False)),
                )

                for old in dirs["pages"].iterdir():
                    if old.is_file():
                        old.unlink()

                pages, stats = render_pages(selected, opts)
                page_list = []
                pdf_images = []
                zip_path = dirs["pages"] / "sticky_pages.zip"
                with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for i, page in enumerate(pages, start=1):
                        fname = f"page_{i:02d}.png"
                        out_p = dirs["pages"] / fname
                        page.save(out_p, "PNG", dpi=(opts.dpi, opts.dpi))
                        zf.write(out_p, arcname=fname)
                        page_list.append({
                            "name": fname,
                            "count": stats["per_page_counts"][i - 1],
                            "url": f"/api/session/{sid}/file/pages/{fname}",
                            "download_url": f"/api/session/{sid}/file/pages/{fname}?download=1",
                        })
                        if page.mode == "RGBA":
                            white_bg = Image.new("RGB", page.size, (255, 255, 255))
                            white_bg.paste(page, (0, 0), page)
                            pdf_images.append(white_bg)
                        else:
                            pdf_images.append(page.convert("RGB"))

                if pdf_images:
                    pdf_path = dirs["pages"] / "sticky_pages.pdf"
                    pdf_images[0].save(
                        pdf_path,
                        "PDF",
                        resolution=float(opts.dpi),
                        save_all=True,
                        append_images=pdf_images[1:],
                    )
                for im_p in pdf_images:
                    im_p.close()
                for im_p in pages:
                    im_p.close()
                del pdf_images, pages
                gc.collect()

                self._send_json(HTTPStatus.OK, {
                    "stats": stats,
                    "pages": page_list,
                    "zip_url": f"/api/session/{sid}/download/zip",
                    "pdf_url": f"/api/session/{sid}/download/pdf",
                })
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen API ucu."})
        except ValueError as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})


def main() -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    removed = cleanup_old_sessions()
    if removed:
        print(f"Eski {removed} gecici oturum temizlendi.")
    port = int(os.environ.get("PORT", "8080"))
    default_host = "0.0.0.0" if "PORT" in os.environ else "127.0.0.1"
    host = os.environ.get("HOST", default_host)
    server = ThreadingHTTPServer((host, port), StickyHandler)
    print(f"Sticky Studio calisiyor: http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nKapatildi.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
