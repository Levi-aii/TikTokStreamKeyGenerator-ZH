import os
import requests
from packaging import version

from _version import __version__


class VersionChecker:
    REPO = os.environ.get("TIKTOK_UPDATE_REPO", "Levi-aii/TikTokStreamKeyGenerator-ZH")
    USER_AGENT = "TikTokStreamKeyGenerator-ZH-Updater"

    @classmethod
    def _pick_windows_zip_asset(cls, release):
        assets = release.get("assets") or []
        for asset in assets:
            name = str(asset.get("name") or "")
            lower = name.lower()
            if lower.endswith(".zip") and "win" in lower and "release" in lower:
                return asset
        for asset in assets:
            name = str(asset.get("name") or "")
            if name.lower().endswith(".zip") and "win" in name.lower():
                return asset
        return None

    @classmethod
    def check_update_result(cls):
        """Query GitHub latest release and return a structured status dict."""
        try:
            response = requests.get(
                f"https://api.github.com/repos/{cls.REPO}/releases/latest",
                headers={"User-Agent": cls.USER_AGENT},
                timeout=8,
            )
            response.raise_for_status()
            release = response.json()
            latest = str(release.get("tag_name") or "").lstrip("v").strip()
            if not latest:
                return {
                    "ok": False,
                    "update_available": False,
                    "status": "error",
                    "current": __version__,
                    "error": "未找到版本号信息",
                }

            if version.parse(latest) > version.parse(__version__):
                asset = cls._pick_windows_zip_asset(release) or {}
                return {
                    "ok": True,
                    "update_available": True,
                    "status": "update",
                    "current": __version__,
                    "latest": latest,
                    "latest_version": latest,
                    "url": release.get("html_url") or f"https://github.com/{cls.REPO}/releases/latest",
                    "notes": release.get("body") or "",
                    "download_url": str(asset.get("browser_download_url") or ""),
                    "asset_name": str(asset.get("name") or ""),
                    "asset_size": int(asset.get("size") or 0),
                    "sha256": str(asset.get("digest") or ""),
                }
            return {
                "ok": True,
                "update_available": False,
                "status": "up_to_date",
                "current": __version__,
                "latest": latest,
                "latest_version": latest,
            }
        except Exception as exc:
            return {
                "ok": False,
                "update_available": False,
                "status": "error",
                "current": __version__,
                "error": str(exc),
            }

    @classmethod
    def check_update(cls):
        result = cls.check_update_result()
        if result.get("status") == "update":
            return {
                "current": result["current"],
                "latest": result["latest"],
                "url": result["url"],
                "notes": result.get("notes", ""),
                "download_url": result.get("download_url", ""),
                "asset_name": result.get("asset_name", ""),
                "asset_size": result.get("asset_size", 0),
                "sha256": result.get("sha256", ""),
            }
        return None
