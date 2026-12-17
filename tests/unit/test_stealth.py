"""
Unit tests for the Stealth module.
"""

import pytest

from bridgic.browser.session import StealthConfig, StealthArgsBuilder, create_stealth_config
from bridgic.browser.session import _stealth as _stealth_module
from bridgic.browser.session._stealth import (
    CHROME_STEALTH_ARGS,
    CHROME_STEALTH_ARGS_HEADED,
    CHROME_DISABLED_COMPONENTS,
    CHROME_DISABLED_COMPONENTS_HEADED,
    CHROME_DOCKER_ARGS,
    CHROME_DISABLE_SECURITY_ARGS,
    CHROME_IGNORE_DEFAULT_ARGS,
)


class TestStealthConfig:
    """Tests for StealthConfig dataclass."""

    def test_default_config(self):
        """Test default stealth configuration."""
        config = StealthConfig()

        assert config.enabled is True
        assert config.disable_security is False
        assert "clipboard-read" in config.permissions
        assert "clipboard-write" in config.permissions

    def test_custom_config(self):
        """Test custom stealth configuration."""
        config = StealthConfig(
            enabled=True,
            disable_security=True,
        )

        assert config.enabled is True
        assert config.disable_security is True

    def test_disabled_config(self):
        """Test disabled stealth configuration."""
        config = StealthConfig(enabled=False)

        assert config.enabled is False

    def test_docker_detection_reflects_cgroup(self):
        """Test that in_docker=True activates Docker-specific Chrome args."""
        config_docker = StealthConfig(in_docker=True)
        config_normal = StealthConfig(in_docker=False)
        assert config_docker.in_docker is True
        assert config_normal.in_docker is False
        # Docker config should produce --no-sandbox in build_args
        from bridgic.browser.session import StealthArgsBuilder
        docker_args = StealthArgsBuilder(config_docker).build_args()
        normal_args = StealthArgsBuilder(config_normal).build_args()
        assert "--no-sandbox" in docker_args
        assert "--no-sandbox" not in normal_args


class TestStealthArgsBuilder:
    """Tests for StealthArgsBuilder class."""

    def test_build_args_basic(self):
        """Test building basic stealth args."""
        config = StealthConfig()
        builder = StealthArgsBuilder(config)

        args = builder.build_args()

        assert len(args) > 0
        # Should include stealth args
        assert any("--disable-blink-features=AutomationControlled" in arg for arg in args)

    def test_build_args_with_viewport(self):
        """Test building args with custom viewport."""
        config = StealthConfig()
        builder = StealthArgsBuilder(config)

        args = builder.build_args(viewport_width=1280, viewport_height=720)

        # Should include window-size arg
        assert "--window-size=1280,720" in args

    def test_build_args_disabled(self):
        """Test building args when stealth is disabled."""
        config = StealthConfig(enabled=False)
        builder = StealthArgsBuilder(config)

        args = builder.build_args()

        assert args == []

    def test_build_args_includes_disabled_features(self):
        """Test that args include disabled features."""
        config = StealthConfig()
        builder = StealthArgsBuilder(config)

        args = builder.build_args()

        # Should have --disable-features arg with components
        disable_features_arg = [a for a in args if a.startswith("--disable-features=")]
        assert len(disable_features_arg) == 1
        assert "AutomationControlled" in disable_features_arg[0]

    def test_build_args_docker(self):
        """Test building args for Docker environment."""
        config = StealthConfig(in_docker=True)
        builder = StealthArgsBuilder(config)

        args = builder.build_args()

        # Should include Docker-specific args
        assert "--no-sandbox" in args
        assert "--disable-gpu-sandbox" in args

    def test_build_args_disable_security(self):
        """Test building args with security disabled."""
        config = StealthConfig(disable_security=True)
        builder = StealthArgsBuilder(config)

        args = builder.build_args()

        # Should include security-disabling args
        assert "--disable-web-security" in args
        assert "--ignore-certificate-errors" in args

    def test_get_ignore_default_args(self):
        """Test getting ignore default args."""
        config = StealthConfig()
        builder = StealthArgsBuilder(config)

        ignore_args = builder.get_ignore_default_args()

        assert "--enable-automation" in ignore_args

    def test_get_ignore_default_args_disabled(self):
        """Test ignore args are empty when stealth disabled."""
        config = StealthConfig(enabled=False)
        builder = StealthArgsBuilder(config)

        ignore_args = builder.get_ignore_default_args()

        assert ignore_args == []

    def test_get_context_options(self):
        """Test getting context options."""
        config = StealthConfig()
        builder = StealthArgsBuilder(config)

        options = builder.get_context_options()

        assert "permissions" in options
        assert "accept_downloads" in options
        assert options["accept_downloads"] is True

    def test_get_context_options_disabled(self):
        """Test context options are empty when stealth disabled."""
        config = StealthConfig(enabled=False)
        builder = StealthArgsBuilder(config)

        options = builder.get_context_options()

        assert options == {}

    def test_get_init_script_returns_none_when_disabled(self):
        """get_init_script() returns None when stealth is disabled."""
        config = StealthConfig(enabled=False)
        builder = StealthArgsBuilder(config)

        assert builder.get_init_script() is None

    def test_get_init_script_default_locale(self):
        """get_init_script() defaults navigator.languages to ['en-US', 'en']."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script()

        assert script is not None
        assert '["en-US", "en"]' in script
        assert "__BRIDGIC_LANGS__" not in script

    def test_get_init_script_en_us_locale(self):
        """Explicit en-US locale produces ['en-US', 'en']."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script(locale="en-US")

        assert '["en-US", "en"]' in script

    def test_get_init_script_non_english_locale(self):
        """Non-English locale produces [locale, base, 'en'] for consistency with navigator.language."""
        builder = StealthArgsBuilder(StealthConfig())

        for locale, expected in [
            ("zh-CN", '["zh-CN", "zh", "en"]'),
            ("fr-FR", '["fr-FR", "fr", "en"]'),
            ("de-DE", '["de-DE", "de", "en"]'),
        ]:
            script = builder.get_init_script(locale=locale)
            assert expected in script, f"locale={locale!r}: expected {expected!r} in script"

    def test_get_init_script_no_placeholder_remains(self):
        """The __BRIDGIC_LANGS__ placeholder must always be substituted."""
        builder = StealthArgsBuilder(StealthConfig())

        for locale in [None, "en-US", "zh-CN", "fr-FR"]:
            script = builder.get_init_script(locale=locale)
            assert "__BRIDGIC_LANGS__" not in script, (
                f"Placeholder not substituted for locale={locale!r}"
            )

    def test_get_init_script_empty_locale(self):
        """Empty string locale falls through to default ['en-US', 'en']."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script(locale="")

        assert '["en-US", "en"]' in script
        assert "__BRIDGIC_LANGS__" not in script

    def test_get_init_script_bare_language_locale(self):
        """Bare language locale (no region) produces [locale, 'en'] without duplication."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script(locale="zh")

        # base == normalized so no base appended; English fallback added
        assert '["zh", "en"]' in script
        assert "__BRIDGIC_LANGS__" not in script

    def test_get_init_script_three_part_locale(self):
        """Three-part locale (e.g. zh-Hans-CN) produces [locale, base, 'en']."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script(locale="zh-Hans-CN")

        assert '["zh-Hans-CN", "zh", "en"]' in script
        assert "__BRIDGIC_LANGS__" not in script

    def test_get_init_script_has_languages_try_catch(self):
        """navigator.languages defineProperty is wrapped in try/catch."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script()

        # The try/catch guard must be present around the languages defineProperty
        assert "try {" in script
        assert "Object.defineProperty(navigator, 'languages'" in script

    def test_get_init_script_chrome_guard_checks_csi_and_loadtimes(self):
        """window.chrome guard checks csi and loadTimes, not just runtime."""
        builder = StealthArgsBuilder(StealthConfig())

        script = builder.get_init_script()

        # Must check for csi and loadTimes so partial chrome objects are also patched
        assert "!window.chrome.csi" in script
        assert "!window.chrome.loadTimes" in script


class TestStealthConstants:
    """Tests for stealth constant values."""

    def test_stealth_args_not_empty(self):
        """Test that stealth args list is not empty."""
        assert len(CHROME_STEALTH_ARGS) > 40

    def test_disabled_components_not_empty(self):
        """Test that disabled components list is not empty."""
        assert len(CHROME_DISABLED_COMPONENTS) > 20

    def test_docker_args_not_empty(self):
        """Test that Docker args list is not empty."""
        assert len(CHROME_DOCKER_ARGS) > 5

    def test_security_args_not_empty(self):
        """Test that security args list is not empty."""
        assert len(CHROME_DISABLE_SECURITY_ARGS) > 5

    def test_ignore_default_args_not_empty(self):
        """Test that ignore default args list is not empty."""
        assert len(CHROME_IGNORE_DEFAULT_ARGS) > 0
        assert "--enable-automation" in CHROME_IGNORE_DEFAULT_ARGS




class TestNewHeadlessMode:
    """Tests for new headless mode (--headless=new with full Chromium binary)."""

    def test_use_new_headless_default_is_true(self):
        config = StealthConfig()
        assert config.use_new_headless is True

    def test_use_new_headless_can_be_disabled(self):
        config = StealthConfig(use_new_headless=False)
        assert config.use_new_headless is False

    def test_build_args_headless_new_in_headless_mode(self):
        """--headless=new and companion args appear when headless_intent=True and use_new_headless=True."""
        builder = StealthArgsBuilder(StealthConfig(use_new_headless=True))
        args = builder.build_args(headless_intent=True)
        assert "--headless=new" in args
        assert "--hide-scrollbars" in args
        assert "--mute-audio" in args
        assert any("blink-settings" in a for a in args)

    def test_build_args_no_headless_new_when_headed(self):
        """--headless=new must NOT appear when headless_intent=False."""
        builder = StealthArgsBuilder(StealthConfig(use_new_headless=True))
        args = builder.build_args(headless_intent=False)
        assert "--headless=new" not in args

    def test_build_args_no_headless_new_when_disabled(self):
        """--headless=new must NOT appear when use_new_headless=False."""
        builder = StealthArgsBuilder(StealthConfig(use_new_headless=False))
        args = builder.build_args(headless_intent=True)
        assert "--headless=new" not in args

    def test_build_args_default_headless_intent_is_true(self):
        """Default headless_intent=True so existing callers get --headless=new."""
        builder = StealthArgsBuilder(StealthConfig(use_new_headless=True))
        args_default = builder.build_args()
        args_explicit = builder.build_args(headless_intent=True)
        assert args_default == args_explicit


class TestRemovedFingerprintArgs:
    """Confirm high-risk fingerprint args are absent from CHROME_STEALTH_ARGS."""

    def test_simulate_outdated_not_in_stealth_args(self):
        assert not any("simulate-outdated-no-au" in a for a in CHROME_STEALTH_ARGS)

    def test_enable_network_information_downlink_max_removed(self):
        assert "--enable-network-information-downlink-max" not in CHROME_STEALTH_ARGS

    def test_enable_features_network_service_removed(self):
        assert not any("NetworkService,NetworkServiceInProcess" in a for a in CHROME_STEALTH_ARGS)


class TestInitScriptPatches:
    """Verify new navigator patches in the JS init script."""

    def test_init_script_device_memory_patch(self):
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "navigator.deviceMemory" in script

    def test_init_script_hardware_concurrency_patch(self):
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "navigator.hardwareConcurrency" in script

    def test_init_script_connection_patch(self):
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "navigator.connection" in script
        assert "effectiveType" in script

    def test_init_script_outer_height_no_plus_85(self):
        """The old +85 browser-chrome offset must not appear in new headless mode."""
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "innerHeight + 85" not in script

    def test_init_script_webgl_vendor_patch(self):
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "WebGLRenderingContext" in script
        assert "WebGL2RenderingContext" in script
        assert "37445" in script  # UNMASKED_VENDOR_WEBGL
        assert "37446" in script  # UNMASKED_RENDERER_WEBGL
        assert "Intel Inc." in script
        assert "Intel Iris OpenGL Engine" in script

    def test_init_script_webgl_conditional_spoof(self):
        """WebGL spoof fires only for a SwiftShader renderer, decided on the renderer.

        Keying the vendor swap on "Google" rewrote every real ANGLE GPU
        ("Google Inc. (Intel)") into a mismatched vendor/renderer pair, which
        Fingerprint Pro flags as tampering.
        """
        builder = StealthArgsBuilder(StealthConfig())
        for script in (builder.get_init_script(), builder.get_worker_init_script()):
            assert "SwiftShader" in script
            assert "includes('Google')" not in script
            assert "indexOf('Google')" not in script
        # Unconditional return must NOT be present (would break headed Apple Silicon)
        assert "if (parameter === 37445) return 'Intel Inc.';" not in script
        assert "if (parameter === 37446) return 'Intel Iris OpenGL Engine';" not in script

    def test_init_script_fn_tostring_spoofing(self):
        """_mkNative / Function.prototype.toString spoofing must be present and first."""
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        # Framework must be present
        assert "_mkNative" in script
        assert "_nativeFns" in script
        assert "Function.prototype.toString" in script
        assert "[native code]" in script
        # getParameter must be registered as native
        assert "_mkNative(function getParameter" in script
        # permissions.query must be registered as native
        assert "_mkNative(function query" in script
        # _mkNative setup must appear before any usage (i.e. before navigator.webdriver)
        mk_pos = script.index("const _mkNative")
        wd_pos = script.index("navigator.webdriver")
        assert mk_pos < wd_pos, "_mkNative must be defined before first usage"

    def test_init_script_document_hasfocus(self):
        """document.hasFocus must be patched to return true in headless."""
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "document.hasFocus" in script
        assert "_mkNative(function hasFocus" in script

    def test_init_script_document_visibility(self):
        """document.hidden and visibilityState must be patched."""
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "defineProperty(document, 'hidden'" in script
        assert "defineProperty(document, 'visibilityState'" in script
        assert "'visible'" in script

    def test_init_script_notification_permission(self):
        """Notification.permission guard must be present."""
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "Notification.permission" in script
        assert "'default'" in script

    def test_init_script_webdriver_conditional(self):
        """navigator.webdriver is only rewritten when true, on the prototype, never deleted.

        Real Chrome reports `false` with the attribute present; deleting it is
        classified by Fingerprint Pro as a `webdriver` bot.
        """
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "if (navigator.webdriver === true)" in script
        assert "Navigator.prototype, 'webdriver'" in script
        assert "delete Navigator.prototype.webdriver" not in script
        assert "Object.defineProperty(navigator, 'webdriver'" not in script

    def test_init_script_only_patches_wrong_values(self):
        """Overrides that real Chrome would expose as own properties are conditional.

        Blanket overrides of window.chrome / languages / document focus state
        tripped Fingerprint Pro's tampering signal even when the genuine values
        were already right.
        """
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        # chrome.runtime is absent on real pages; it must not trigger the replacement.
        assert "!window.chrome.runtime" not in script
        assert "if (!document.hasFocus())" in script
        assert "if (document.visibilityState !== 'visible')" in script
        assert "JSON.stringify(Array.from(navigator.languages || []))" in script
        # Permissions API never reports 'default'; the patched state must be 'prompt'.
        assert "state: Notification.permission === 'denied' ? 'default'" not in script
        assert "return 'prompt';" in script


class TestHeadedModeArgs:
    """Tests for headed mode (headless_intent=False) Chrome args."""

    def test_headed_excludes_background_networking(self):
        """--disable-background-networking must NOT appear in headed mode."""
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-background-networking" not in args

    def test_headed_excludes_renderer_backgrounding(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-renderer-backgrounding" not in args

    def test_headed_excludes_component_update(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-component-update" not in args

    def test_headed_excludes_sync(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-sync" not in args

    def test_headed_excludes_domain_reliability(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-domain-reliability" not in args

    def test_headed_excludes_field_trial_config(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-field-trial-config" not in args

    def test_headed_excludes_metrics_recording(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--metrics-recording-only" not in args

    def test_headed_includes_automation_controlled(self):
        """AutomationControlled must remain in headed mode."""
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        assert "--disable-blink-features=AutomationControlled" in args

    def test_headed_no_headless_new(self):
        """headed mode must never add --headless=new even with use_new_headless=True."""
        builder = StealthArgsBuilder(StealthConfig(use_new_headless=True))
        args = builder.build_args(headless_intent=False)
        assert "--headless=new" not in args

    @pytest.mark.parametrize("headless_intent", [True, False])
    def test_media_router_never_disabled(self, headless_intent):
        """MediaRouter must stay enabled in both modes, even though Playwright's
        default list disables it: without it the Presentation API answers
        differently and Fingerprint Pro flags `chromium_automation`."""
        args = StealthArgsBuilder(StealthConfig()).build_args(headless_intent=headless_intent)
        df_args = [a for a in args if a.startswith("--disable-features=")]
        assert len(df_args) == 1
        features = df_args[0].split("=", 1)[1].split(",")
        assert not set(features) & _stealth_module.FINGERPRINT_VISIBLE_FEATURES
        assert "MediaRouter" not in features
        # The rest of Playwright's list survives the filter.
        pw = [f for f in _stealth_module._get_playwright_disabled_features() if f != "MediaRouter"]
        assert set(pw) <= set(features)

    def test_merge_disabled_features_dedups_and_filters(self):
        merged = _stealth_module._merge_disabled_features(
            ["A", "MediaRouter", "B"], ["B", "C", "MediaRouter"]
        )
        assert merged == ["A", "B", "C"]

    def test_headed_disable_features_includes_stealth(self):
        """Headed mode --disable-features= must include bridgic's stealth features."""
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False)
        df_args = [a for a in args if a.startswith("--disable-features=")]
        assert len(df_args) == 1
        assert "AutomationControlled" in df_args[0]
        assert "InfiniteSessionRestore" in df_args[0]

    def test_headed_lang_from_locale(self):
        """--lang arg must reflect the passed locale in headed mode."""
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False, locale="zh-CN")
        assert "--lang=zh-CN" in args

    def test_headed_lang_normalises_underscore(self):
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False, locale="zh_CN")
        assert "--lang=zh-CN" in args

    def test_headed_lang_default_en_us(self):
        """--lang defaults to en-US when no locale passed in headed mode."""
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=False, locale=None)
        assert "--lang=en-US" in args

    def test_headless_still_has_full_flags(self):
        """headless_intent=True (default) should still contain all original flags."""
        builder = StealthArgsBuilder(StealthConfig())
        args = builder.build_args(headless_intent=True)
        assert "--disable-background-networking" in args
        assert "--disable-component-update" in args
        assert "--disable-sync" in args

    def test_default_headless_intent_backward_compat(self):
        """build_args() with no headless_intent arg defaults to headless=True behaviour."""
        builder = StealthArgsBuilder(StealthConfig())
        args_default = builder.build_args()
        args_explicit = builder.build_args(headless_intent=True)
        assert args_default == args_explicit

    def test_headed_fewer_args_than_headless(self):
        """Headed mode should produce significantly fewer args than headless mode."""
        builder = StealthArgsBuilder(StealthConfig())
        headed_args = builder.build_args(headless_intent=False)
        headless_args = builder.build_args(headless_intent=True)
        assert len(headed_args) < len(headless_args)

    def test_headed_constants_exported(self):
        """New headed constants are importable and contain expected values."""
        assert len(CHROME_STEALTH_ARGS_HEADED) >= 5
        assert "--disable-blink-features=AutomationControlled" in CHROME_STEALTH_ARGS_HEADED
        assert len(CHROME_DISABLED_COMPONENTS_HEADED) >= 1
        assert "AutomationControlled" in CHROME_DISABLED_COMPONENTS_HEADED


class TestCreateStealthConfig:
    """Tests for create_stealth_config helper function."""

    def test_create_default(self):
        """Test creating default config."""
        config = create_stealth_config()

        assert config.enabled is True

    def test_create_custom(self):
        """Test creating custom config."""
        config = create_stealth_config(
            enabled=True,
            disable_security=True,
        )

        assert config.enabled is True
        assert config.disable_security is True

    def test_create_with_kwargs(self):
        """Test creating config with additional kwargs."""
        config = create_stealth_config(
            permissions=["clipboard-read"],
        )

        assert "clipboard-read" in config.permissions




# ---------------------------------------------------------------------------
# _get_playwright_disabled_features — reading Playwright's default list
# ---------------------------------------------------------------------------
# bridgic appends its own --disable-features flag and Chrome honours only the
# last one, so an empty result silently re-enables every feature Playwright
# disables. These tests make a layout change in a future Playwright fail loudly.

import logging
import types

import pytest

from bridgic.browser.session import _stealth as _stealth_module


def _fake_playwright(tmp_path, files: dict) -> types.SimpleNamespace:
    pkg = tmp_path / "playwright"
    for rel, content in files.items():
        target = pkg / "driver" / "package" / "lib" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return types.SimpleNamespace(__file__=str(pkg / "__init__.py"))


class TestPlaywrightDisabledFeatures:
    def test_installed_playwright_list_is_found(self):
        features = _stealth_module._get_playwright_disabled_features()
        assert features, "Playwright's disabled-features list was not found"
        # Disabled by every Playwright version bridgic has supported, and
        # load-bearing for cross-origin OAuth iframes (see build_args).
        assert "ThirdPartyStoragePartitioning" in features

    def test_reads_standalone_module_layout(self, tmp_path, monkeypatch):
        fake = _fake_playwright(tmp_path, {
            "server/chromium/chromiumSwitches.js": (
                'const disabledFeatures = (assistantMode) => [\n'
                '  "AlphaFeature",\n'
                '  assistantMode ? "BetaFeature" : "",\n'
                '].filter(Boolean);\n'
            ),
        })
        monkeypatch.setitem(__import__("sys").modules, "playwright", fake)
        assert _stealth_module._get_playwright_disabled_features() == ["AlphaFeature", "BetaFeature"]

    def test_reads_bundled_layout_and_ignores_comments(self, tmp_path, monkeypatch):
        fake = _fake_playwright(tmp_path, {
            "coreBundle.js": (
                'var x = 1;\n'
                '    disabledFeatures = [\n'
                '      // See "NotAFeature" in this comment\n'
                '      "AlphaFeature",\n'
                '      "BetaFeature"\n'
                '    ].filter(Boolean);\n'
            ),
        })
        monkeypatch.setitem(__import__("sys").modules, "playwright", fake)
        assert _stealth_module._get_playwright_disabled_features() == ["AlphaFeature", "BetaFeature"]

    def test_missing_list_warns_and_returns_empty(self, tmp_path, monkeypatch, caplog):
        fake = _fake_playwright(tmp_path, {"coreBundle.js": "var nothing = 1;\n"})
        monkeypatch.setitem(__import__("sys").modules, "playwright", fake)
        with caplog.at_level(logging.WARNING, logger=_stealth_module.__name__):
            assert _stealth_module._get_playwright_disabled_features() == []
        assert "disable-features" in caplog.text


class TestWorkerWrapperScript:
    """R3 worker wrapper: shape of the generated init script.

    Real-browser behaviour (every worker kind still runs, stealth runs first)
    is covered by tests/integration/test_stealth_workers.py.
    """

    def _script(self) -> str:
        return StealthArgsBuilder(StealthConfig()).get_init_script()

    def test_module_workers_use_ordered_static_imports_not_import_scripts(self):
        script = self._script()
        assert "options.type === 'module'" in script
        assert "'import ' + JSON.stringify(_bridgicStealthModuleURL)" in script

    def test_worker_urls_are_resolved_to_absolute_before_wrapping(self):
        assert "new URL(String(scriptURL), location.href).href" in self._script()

    def test_service_worker_register_is_not_wrapped(self):
        """blob: service worker scripts are always rejected by browsers."""
        assert "navigator.serviceWorker.register =" not in self._script()

    def test_object_url_patches_are_disguised_as_native(self):
        script = self._script()
        assert "}, 'createObjectURL');" in script
        assert "}, 'revokeObjectURL');" in script

    def test_worker_stealth_body_is_substituted(self):
        script = self._script()
        assert '"__BRIDGIC_WORKER_STEALTH__"' not in script  # the literal, not the comment
        assert "__BRIDGIC_WORKER_LANGS__" not in script


class TestWorkerWrapPolicyAndUA:
    """Wrap only blob:/data: workers; UA consistency for shared/service workers."""

    def test_only_blob_and_data_workers_are_wrapped(self):
        script = StealthArgsBuilder(StealthConfig()).get_init_script()
        assert "return u.startsWith('blob:') || u.startsWith('data:');" in script
        # Same-origin URL workers used to be wrapped too, which broke their
        # relative fetch/XHR/importScripts (base URL became blob:).
        assert "parsed.origin === location.origin" not in script

    def test_worker_body_cleans_headless_ua_and_pins_user_agent_data(self):
        body = StealthArgsBuilder(StealthConfig()).get_worker_init_script()
        assert "indexOf('HeadlessChrome') !== -1" in body
        assert "Object.defineProperty(navigator, 'userAgentData'" in body
        assert "getHighEntropyValues" in body

    def test_ua_metadata_full_version_list_matches_brands(self):
        from bridgic.browser.session._stealth import build_ua_metadata
        meta = build_ua_metadata("156.0.8078.4")
        assert [b["brand"] for b in meta["fullVersionList"]] == [b["brand"] for b in meta["brands"]]
        assert meta["fullVersionList"][0] == {"brand": "Google Chrome", "version": "156.0.8078.4"}
