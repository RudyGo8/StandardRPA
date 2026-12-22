"""浏览器会话测试：默认开启 HTTPS 证书校验并在退出时释放资源。"""

from __future__ import annotations

from types import SimpleNamespace

from app.adapters import browser
from app.adapters.browser import session as session_module
from app.adapters.browser.session import BrowserSession


class FakeContext:
    def __init__(self) -> None:
        self.state_path = None
        self.closed = False

    def new_page(self):
        return object()

    def storage_state(self, path=None):
        self.state_path = path

    def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, launch_kwargs) -> None:
        self.launch_kwargs = launch_kwargs
        self.context_kwargs = None
        self.context = FakeContext()
        self.closed = False

    def new_context(self, **kwargs):
        self.context_kwargs = kwargs
        return self.context

    def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self) -> None:
        self.browsers: list[FakeBrowser] = []

    def launch(self, **kwargs):
        browser = FakeBrowser(kwargs)
        self.browsers.append(browser)
        return browser


class FakePlaywright:
    def __init__(self) -> None:
        self.chromium = FakeChromium()
        self.stopped = False

    def stop(self):
        self.stopped = True


def test_browser_session_默认开启证书校验并释放资源(monkeypatch, tmp_path):
    pw = FakePlaywright()
    monkeypatch.setattr(
        session_module, "sync_playwright", lambda: SimpleNamespace(start=lambda: pw)
    )
    cfg = SimpleNamespace(
        headless=True,
        slow_mo_ms=0,
        ignore_https_errors=False,
        state_file=tmp_path / "state.json",
    )
    monkeypatch.setattr(browser.session, "get_settings", lambda: cfg)

    with BrowserSession(headless=True) as session:
        assert session.page is not None
        browser_instance = pw.chromium.browsers[0]
        assert browser_instance.context_kwargs["ignore_https_errors"] is False

    assert browser_instance.context.closed is True
    assert browser_instance.closed is True
    assert pw.stopped is True
    assert browser_instance.context.state_path == str(cfg.state_file)


def test_打包冻结运行时使用用户浏览器缓存目录(monkeypatch, tmp_path):
    from app.core import config as config_module

    monkeypatch.setattr(config_module.sys, "frozen", True, raising=False)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    config_module.configure_frozen_playwright_browsers_path()
    assert config_module.os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(
        tmp_path / "ms-playwright"
    )
    # 已显式配置时尊重用户路径
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "custom"))
    config_module.configure_frozen_playwright_browsers_path()
    assert config_module.os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(
        tmp_path / "custom"
    )
