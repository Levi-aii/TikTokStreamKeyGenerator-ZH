"""Unified entrypoint: opens Multi-Account Workbench by default or dispatches worker modes."""
import os
import sys
from pathlib import Path


def _is_frozen():
    return bool(getattr(sys, 'frozen', False) or globals().get('__compiled__'))


def main():
    from Libs.desktop_integration import ensure_ascii_ca_bundle
    ensure_ascii_ca_bundle()
    worker_flags = ('--account-worker', '--sei-proxy', '--protocol-callback', '--smoke-test')
    is_worker = any(x in sys.argv for x in worker_flags)
    if not is_worker and '--check-saved-node' not in sys.argv and '--manager-smoke' not in sys.argv:
        import faulthandler
        from Libs.app_paths import current_executable_path
        root = Path(current_executable_path()).parent if _is_frozen() else Path(__file__).parent
        folder = root / 'logs'
        folder.mkdir(exist_ok=True)
        diagnostic = (folder / 'manager-errors.log').open('a', encoding='utf-8')
        if sys.stderr is None:
            sys.stderr = diagnostic
        faulthandler.enable(diagnostic)
    if '--check-saved-node' in sys.argv:
        from account_manager import check_saved_node
        raise SystemExit(check_saved_node())
    if '--manager-smoke' in sys.argv:
        from account_manager import smoke
        raise SystemExit(smoke())
    if is_worker:
        if '--account-worker' in sys.argv:
            if not os.environ.get('TK_PROFILE_DIR') or not os.environ.get('TK_ACCOUNT_PROXY'):
                raise RuntimeError('请从多账号工作台打开账号窗口')
        import TiktokStreamKeyGenerator
        TiktokStreamKeyGenerator.main()
    else:
        from account_manager import run
        raise SystemExit(run())


if __name__ == '__main__':
    main()
