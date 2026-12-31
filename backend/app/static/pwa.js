(function () {
  const INSTALL_KEY = "radar-pwa-install-dismissed";
  const IOS_KEY = "radar-pwa-ios-hint-dismissed";
  const installButtons = Array.from(document.querySelectorAll("[data-pwa-install]"));
  const iosHint = document.getElementById("pwa-ios-hint");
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
    document.querySelectorAll('[data-pwa-dismiss="install"]').forEach((button) => {
      button.hidden = !visible;
    });
  }

  function isIosSafari() {
    const ua = window.navigator.userAgent || "";
    const iOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const webkit = /WebKit/.test(ua);
    const other = /CriOS|FxiOS|EdgiOS/.test(ua);
    return iOS && webkit && !other;
  }

  setInstallVisible(false);
  if (iosHint) iosHint.hidden = true;

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    deferredPrompt = event;
    if (!standalone() && !dismissed(INSTALL_KEY)) setInstallVisible(true);
  });

  window.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    setInstallVisible(false);
    remember(INSTALL_KEY);
  });

  installButtons.forEach((button) => {
    button.addEventListener("click", async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      try {
        await deferredPrompt.userChoice;
      } catch (error) {
        /* wybór instalacji mógł zostać przerwany */
      }
      deferredPrompt = null;
      setInstallVisible(false);
    });
  });

  document.querySelectorAll("[data-pwa-dismiss]").forEach((button) => {
    button.addEventListener("click", () => {
      const target = button.getAttribute("data-pwa-dismiss");
      if (target === "install") {
        remember(INSTALL_KEY);
        setInstallVisible(false);
      }
      if (target === "ios" && iosHint) {
        remember(IOS_KEY);
        iosHint.hidden = true;
      }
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
