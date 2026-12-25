"""Firefox prefs for registration browsers.

Disables background GMP/Widevine downloads, update checks, Safe Browsing
updates and telemetry.  These run at browser level (not via page requests)
and otherwise occasionally download ~8 MB from Google/Mozilla CDNs.
"""

LEAN_CAMOUFOX_PREFS: dict[str, object] = {
    # Media / DRM (Widevine CDM, OpenH264) background downloads.
    "media.eme.enabled": False,
    "media.gmp-widevinecdm.enabled": False,
    "media.gmp-widevinecdm.autoupdate": False,
    "media.gmp-manager.updateEnabled": False,
    "media.gmp-gmpopenh264.enabled": False,
    "media.gmp-gmpopenh264.autoupdate": False,
    # Safe Browsing list updates.
    "browser.safebrowsing.malware.enabled": False,
    "browser.safebrowsing.phishing.enabled": False,
    "browser.safebrowsing.downloads.enabled": False,
    "browser.safebrowsing.blockedURIs.enabled": False,
    "browser.safebrowsing.update.enabled": False,
    # Application / extension / search update checks.
    "app.update.auto": False,
    "app.update.enabled": False,
    "extensions.update.enabled": False,
    "extensions.update.autoUpdateDefault": False,
    "browser.search.update": False,
    # Telemetry / health report uploads.
    "datareporting.healthreport.uploadEnabled": False,
    "datareporting.policy.dataSubmissionEnabled": False,
    "toolkit.telemetry.enabled": False,
}
