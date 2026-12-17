"""Chromium sandbox auto-disable on Linux hosts where it cannot start.

Ubuntu 23.10+ (incl. 24.04 / 26.04) restricts unprivileged user namespaces
via AppArmor, so headed mode's default chromium_sandbox=True made the bundled
Chromium die with "Chromium sandboxing failed!".
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bridgic.browser.session import Browser
from bridgic.browser.session import _launch


@pytest.fixture(autouse=True)
def _no_config():
    with patch("bridgic.browser._config._load_config_sources", return_value={}):
        yield


def _host(monkeypatch, *, platform="linux", euid=1000, restrict="1"):
    monkeypatch.setattr(_launch.sys, "platform", platform)
    monkeypatch.setattr(_launch.os, "geteuid", lambda: euid, raising=False)
    sysctl = MagicMock()
    if restrict is None:
        sysctl.read_text.side_effect = OSError("no such file")
    else:
        sysctl.read_text.return_value = restrict + "\n"
    monkeypatch.setattr(_launch, "_USERNS_RESTRICT_SYSCTL", sysctl)


class TestLinuxSandboxUnusable:
    def test_ubuntu_userns_restriction_with_bundled_chromium(self, monkeypatch):
        _host(monkeypatch, restrict="1")
        assert "apparmor_restrict_unprivileged_userns" in _launch._linux_sandbox_unusable(False)

    def test_system_chrome_is_left_alone_under_restriction(self, monkeypatch):
        _host(monkeypatch, restrict="1")
        assert _launch._linux_sandbox_unusable(True) is None

    def test_root_always_unusable(self, monkeypatch):
        _host(monkeypatch, euid=0, restrict="0")
        assert "root" in _launch._linux_sandbox_unusable(True)

    def test_unrestricted_linux(self, monkeypatch):
        _host(monkeypatch, restrict="0")
        assert _launch._linux_sandbox_unusable(False) is None

    def test_older_kernel_without_sysctl(self, monkeypatch):
        _host(monkeypatch, restrict=None)
        assert _launch._linux_sandbox_unusable(False) is None

    def test_not_linux(self, monkeypatch):
        _host(monkeypatch, platform="win32")
        assert _launch._linux_sandbox_unusable(False) is None


class TestLaunchOptions:
    def test_headed_default_sandbox_disabled_when_unusable(self, monkeypatch):
        _host(monkeypatch, restrict="1")
        with patch("bridgic.browser.session._browser._detect_system_chrome", return_value=False):
            opts = Browser(headless=False)._get_launch_options()
        assert opts["chromium_sandbox"] is False

    def test_headed_default_sandbox_kept_when_usable(self, monkeypatch):
        _host(monkeypatch, restrict="0")
        with patch("bridgic.browser.session._browser._detect_system_chrome", return_value=False):
            opts = Browser(headless=False)._get_launch_options()
        assert opts["chromium_sandbox"] is True

    def test_explicit_sandbox_true_is_respected(self, monkeypatch):
        _host(monkeypatch, restrict="1")
        with patch("bridgic.browser.session._browser._detect_system_chrome", return_value=False):
            opts = Browser(headless=False, chromium_sandbox=True)._get_launch_options()
        assert opts["chromium_sandbox"] is True

    def test_headed_system_chrome_keeps_sandbox_under_restriction(self, monkeypatch):
        _host(monkeypatch, restrict="1")
        with patch("bridgic.browser.session._browser._detect_system_chrome", return_value=True):
            opts = Browser(headless=False)._get_launch_options()
        assert opts.get("channel") == "chrome"
        assert opts["chromium_sandbox"] is True


class TestLaunchFallback:
    async def test_retries_without_sandbox_on_sandbox_failure(self):
        browser = Browser(headless=False)
        launcher = AsyncMock(side_effect=[RuntimeError("Chromium sandboxing failed!"), "ctx"])
        with patch("bridgic.browser.session._launch._LAUNCH_RETRY_DELAYS", (0,)):
            result = await browser._launch_with_sandbox_fallback(
                launcher, {"chromium_sandbox": True}, mode="launch")
        assert result == "ctx"
        assert launcher.await_args_list[0].kwargs["chromium_sandbox"] is True
        assert launcher.await_args_list[1].kwargs["chromium_sandbox"] is False

    async def test_no_retry_when_explicitly_requested(self):
        browser = Browser(headless=False, chromium_sandbox=True)
        launcher = AsyncMock(side_effect=RuntimeError("Chromium sandboxing failed!"))
        with patch("bridgic.browser.session._launch._LAUNCH_RETRY_DELAYS", (0,)):
            with pytest.raises(RuntimeError):
                await browser._launch_with_sandbox_fallback(
                    launcher, {"chromium_sandbox": True}, mode="launch")
        assert launcher.await_count == 1

    async def test_other_failures_are_not_retried(self):
        browser = Browser(headless=False)
        launcher = AsyncMock(side_effect=RuntimeError("Executable doesn't exist"))
        with patch("bridgic.browser.session._launch._LAUNCH_RETRY_DELAYS", (0,)):
            with pytest.raises(RuntimeError):
                await browser._launch_with_sandbox_fallback(
                    launcher, {"chromium_sandbox": True}, mode="launch")
        assert launcher.await_count == 1
