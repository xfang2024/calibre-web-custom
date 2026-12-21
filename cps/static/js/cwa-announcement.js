/*
 * Dismissible announcement bar for the custom Calibre-Web Automated build.
 * The banner is rendered server-side; this script only restores and stores the
 * per-browser "closed" state in localStorage, keyed by banner location + version.
 */
(function () {
  'use strict';

  function safeGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (err) {
      return null;
    }
  }

  function safeSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (err) {
      /* localStorage unavailable (private mode / disabled) - ignore */
    }
  }

  function hideAnnouncement(el) {
    el.hidden = true;
    el.classList.add('cwa-announcement-dismissed');
  }

  function initAnnouncement(el) {
    if (!el || el.getAttribute('data-cwa-announcement-init') === '1') {
      return;
    }
    el.setAttribute('data-cwa-announcement-init', '1');

    var dismissible = el.getAttribute('data-dismissible') !== 'false';
    var storageKey = el.getAttribute('data-storage-key') || '';

    if (dismissible && storageKey && safeGet(storageKey) === '1') {
      hideAnnouncement(el);
      return;
    }

    var closeButton = el.querySelector('[data-cwa-announcement-close]');
    if (!closeButton) {
      return;
    }
    closeButton.addEventListener('click', function () {
      if (dismissible && storageKey) {
        safeSet(storageKey, '1');
      }
      hideAnnouncement(el);
    });
  }

  function initAll() {
    var nodes = document.querySelectorAll('[data-cwa-announcement]');
    for (var i = 0; i < nodes.length; i++) {
      initAnnouncement(nodes[i]);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAll);
  } else {
    initAll();
  }
})();
