import os
import requests
from packaging import version

from _version import __version__


class VersionChecker:
    REPO = os.environ.get("TIKTOK_UPDATE_REPO", "Levi-aii/TikTokStreamKeyGenerator-ZH")
    USER_AGENT = "TikTokStreamKeyGenerator-ZH-Updater"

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
                return {"status": "error", "current": __version__, "error": "未找到版本号信息"}

            if version.parse(latest) > version.parse(__version__):
                return {
                    "status": "update",
                    "current": __version__,
                    "latest": latest,
                    "url": release.get("html_url") or f"https://github.com/{cls.REPO}/releases/latest",
                    "notes": release.get("body") or "",
                }
            return {
                "status": "up_to_date",
                "current": __version__,
                "latest": latest,
            }
        except Exception as exc:
            return {"status": "error", "current": __version__, "error": str(exc)}

    @classmethod
    def check_update(cls):
        result = cls.check_update_result()
        if result.get("status") == "update":
            return {
                "current": result["current"],
                "latest": result["latest"],
                "url": result["url"],
                "notes": result.get("notes", ""),
            }
        return None
