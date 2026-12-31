(function () {
  const INSTALL_KEY = "radar-pwa-install-dismissed";
  const IOS_KEY = "radar-pwa-ios-hint-dismissed";
  const SEEN_KEY = "radar-pwa-install-seen";
  const installButtons = Array.from(document.querySelectorAll("[data-pwa-install]"));
  const iosHint = document.getElementById("pwa-ios-hint");
  const installHelp = document.getElementById("pwa-install-help");
  const updateToast = document.getElementById("pwa-update-toast");
  let deferredPrompt = null;

  function standalone() {
    return window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
  }

  function dismissed(key) {
    try {
      return localStorage.getItem(key) === "1";
    } catch (error) {
      return false;
    }
  }

  function remember(key) {
    try {
      localStorage.setItem(key, "1");
    } catch (error) {
      /* localStorage może być niedostępny */
    }
  }

  function setInstallVisible(visible) {
    installButtons.forEach((button) => {
      button.hidden = !visible;
    });
  }

  function setNewBadge(visible) {
    document.querySelectorAll("[data-pwa-new]").forEach((badge) => {
      badge.hidden = !visible;
    });
    installButtons.forEach((button) => {
      button.classList.toggle("is-new", visible);
    });
  }

  function isIosSafari() {
    const ua = window.navigator.userAgent || "";
    const iOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const webkit = /WebKit/.test(ua);
    const other = /CriOS|FxiOS|EdgiOS/.test(ua);
    return iOS && webkit && !other;
  }

  function refreshInstallUi() {
    const visible = !standalone() && !dismissed(INSTALL_KEY);
    setInstallVisible(visible);
    setNewBadge(visible && !dismissed(SEEN_KEY));
  }

  refreshInstallUi();
  if (iosHint) iosHint.hidden = true;
  if (installHelp) installHelp.hidden = true;

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    deferredPrompt = event;
    refreshInstallUi();
  });

  window.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    remember(INSTALL_KEY);
    remember(SEEN_KEY);
    setInstallVisible(false);
    setNewBadge(false);
  });

  installButtons.forEach((button) => {
    button.addEventListener("click", async () => {
      remember(SEEN_KEY);
      setNewBadge(false);
      if (deferredPrompt) {
        deferredPrompt.prompt();
        try {
          await deferredPrompt.userChoice;
        } catch (error) {
          /* wybór instalacji mógł zostać przerwany */
        }
        deferredPrompt = null;
        return;
      }
      if (isIosSafari() && iosHint) {
        iosHint.hidden = false;
        return;
      }
      if (installHelp) installHelp.hidden = false;
    });
  });

  document.querySelectorAll("[data-pwa-dismiss]").forEach((button) => {
    button.addEventListener("click", () => {
      const target = button.getAttribute("data-pwa-dismiss");
      if (target === "install") {
        remember(INSTALL_KEY);
        remember(SEEN_KEY);
        setInstallVisible(false);
        setNewBadge(false);
      }
      if (target === "ios" && iosHint) {
        remember(IOS_KEY);
        iosHint.hidden = true;
      }
      if (target === "help" && installHelp) installHelp.hidden = true;
    });
  });

  if (isIosSafari() && !standalone() && !dismissed(IOS_KEY) && iosHint) {
    iosHint.hidden = false;
  }

  if (new URLSearchParams(window.location.search).get("panel") === "konto") {
    const account = document.getElementById("account-panel-open") || document.getElementById("side-tab-konto");
    if (account) account.click();
  }

  if (!("serviceWorker" in navigator)) return;

  const hadController = Boolean(navigator.serviceWorker.controller);
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).then((registration) => {
    registration.addEventListener("updatefound", () => {
      const worker = registration.installing;
      if (!worker) return;
      worker.addEventListener("statechange", () => {
        if (worker.state === "installed" && navigator.serviceWorker.controller && updateToast) {
          updateToast.hidden = false;
        }
      });
    });
  }).catch(() => {
    /* rejestracja service workera nie blokuje strony */
  });

  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (hadController && updateToast) updateToast.hidden = false;
  });

  const refresh = document.getElementById("pwa-update-refresh");
  if (refresh) {
    refresh.addEventListener("click", () => {
      window.location.reload();
    });
  }
})();
