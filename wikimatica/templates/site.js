/* Wikimatica reader template. No network, no dependencies.
   Everything typed or read from the address is handled as plain text. */
(function () {
  'use strict';
  var SITE = window.WM_SITE || { id: 'wm', chapters: [], rotate: 45 };
  var KEY = SITE.id + ':';
  function get(k) { try { return localStorage.getItem(KEY + k); } catch (e) { return null; } }
  function set(k, v) { try { localStorage.setItem(KEY + k, v); } catch (e) { } }
  function drop(k) { try { localStorage.removeItem(KEY + k); } catch (e) { } }
  var params = new URLSearchParams(location.search);

  /* ---- light and dark, where the theme has both ---- */
  var mode = get('mode');
  if (mode === 'light' || mode === 'dark') document.documentElement.dataset.theme = mode;

  /* ---- a search link that lands on the homepage goes to the index ---- */
  var body = document.body;
  if (body.dataset.page === 'home' && (params.get('q') || '').trim()) {
    location.replace('all.html?q=' + encodeURIComponent(params.get('q')));
    return;
  }

  /* ---- the reader's chapter ---- */
  var select = document.getElementById('wm-progress');
  function progress() {
    var raw = get('progress');
    var n = raw === null ? NaN : parseInt(raw, 10);
    return isNaN(n) || n < 0 || n >= SITE.chapters.length ? null : n;
  }
  if (select) {
    SITE.chapters.forEach(function (label, i) {
      var o = document.createElement('option');
      o.value = String(i);
      o.textContent = label;
      select.appendChild(o);
    });
    var now = progress();
    select.value = now === null ? '' : String(now);
    select.addEventListener('change', function () {
      if (select.value === '') drop('progress'); else set('progress', select.value);
      drop('nowarn');
      location.reload();
    });
  }

  /* ---- the first-appearance warning ---- */
  var article = document.querySelector('[data-first]');
  var shade = document.getElementById('wm-warning');
  if (article && shade) {
    var first = parseInt(article.dataset.first, 10);
    var at = progress();
    if (at !== null && !isNaN(first) && first > at && get('nowarn') !== '1') {
      shade.querySelector('[data-chapter]').textContent = SITE.chapters[at];
      shade.hidden = false;
      body.classList.add('veiled');
      var go = shade.querySelector('.go');
      go.focus();
      shade.querySelector('.back').addEventListener('click', function () {
        if (history.length > 1 && document.referrer) history.back();
        else location.href = shade.dataset.home;
      });
      go.addEventListener('click', function () {
        if (shade.querySelector('input').checked) set('nowarn', '1');
        shade.hidden = true;
        body.classList.remove('veiled');
      });
    }
  }

  /* ---- all articles: the filter, the category and ?q= ---- */
  var list = document.getElementById('wm-entries');
  var field = document.getElementById('wm-q');
  if (list && field) {
    var entries = Array.prototype.slice.call(list.querySelectorAll('.entry'));
    var buttons = Array.prototype.slice.call(document.querySelectorAll('.idxnav button'));
    var none = document.getElementById('wm-none');
    var shown = document.getElementById('wm-shown');
    var cat = params.get('c') || '';
    if (!buttons.some(function (b) { return b.dataset.cat === cat; })) cat = '';
    var apply = function () {
      var q = field.value.trim().toLowerCase();
      var n = 0;
      entries.forEach(function (el) {
        var ok = (!cat || el.dataset.cat === cat) &&
          (!q || (el.dataset.search || '').indexOf(q) !== -1);
        el.hidden = !ok;
        if (ok) n += 1;
      });
      buttons.forEach(function (b) {
        b.setAttribute('aria-pressed', String(b.dataset.cat === cat));
      });
      none.hidden = n !== 0;
      shown.textContent = String(n);
    };
    field.value = params.get('q') || '';
    field.addEventListener('input', apply);
    buttons.forEach(function (b) {
      b.addEventListener('click', function () { cat = b.dataset.cat; apply(); });
    });
    apply();
  }

  /* ---- the spotlight ---- */
  var spot = document.getElementById('wm-spot');
  if (spot) {
    var slides = Array.prototype.slice.call(spot.querySelectorAll('.slide'));
    var count = spot.querySelector('.count');
    var pause = spot.querySelector('.pause');
    var i = 0, paused = false, timer = null;
    var show = function (n) {
      i = (n + slides.length) % slides.length;
      slides.forEach(function (s, k) { s.hidden = k !== i; });
      if (count) count.textContent = (i + 1) + ' / ' + slides.length;
    };
    var arm = function () {
      clearInterval(timer);
      if (!paused && slides.length > 1) {
        timer = setInterval(function () { show(i + 1); }, (SITE.rotate || 45) * 1000);
      }
    };
    if (slides.length > 1) {
      spot.querySelector('.prev').addEventListener('click', function () { show(i - 1); arm(); });
      spot.querySelector('.next').addEventListener('click', function () { show(i + 1); arm(); });
      pause.addEventListener('click', function () {
        paused = !paused;
        pause.textContent = paused ? 'Play' : 'Pause';
        pause.setAttribute('aria-pressed', String(paused));
        arm();
      });
    }
    show(0);
    arm();
  }

  /* ---- infobox views: tabs, and portraits that step ---- */
  document.querySelectorAll('.box .views button').forEach(function (tab) {
    tab.addEventListener('click', function () {
      var box = tab.closest('.box');
      box.querySelectorAll('.views button').forEach(function (t) {
        t.setAttribute('aria-selected', String(t === tab));
      });
      box.querySelectorAll('[data-view-pane]').forEach(function (pane) {
        pane.hidden = pane.getAttribute('data-view-pane') !== tab.getAttribute('data-view');
      });
    });
  });
  document.querySelectorAll('.box .plate').forEach(function (plate) {
    var figs = Array.prototype.slice.call(plate.querySelectorAll('figure'));
    if (figs.length < 2) return;
    var at = Math.max(0, figs.findIndex(function (f) { return !f.hidden; }));
    var showFig = function (n) {
      at = (n + figs.length) % figs.length;
      figs.forEach(function (f, k) { f.hidden = k !== at; });
    };
    /* No default portrait: one at random, once per visit to the page. */
    if (plate.hasAttribute('data-random')) showFig(Math.floor(Math.random() * figs.length));
    plate.addEventListener('click', function (ev) {
      var b = ev.target.closest('[data-step]');
      if (b) showFig(at + parseInt(b.getAttribute('data-step'), 10));
    });
  });

  /* ---- a picture opens large; Escape, Back or a press closes it ---- */
  var opens = document.querySelectorAll('.box .plate a, .pic a');
  if (opens.length && window.HTMLDialogElement) {
    var look, big, says;
    var viewer = function () {
      look = document.createElement('dialog');
      big = document.createElement('img');
      says = document.createElement('p');
      var shut = document.createElement('button');
      look.className = 'look';
      shut.type = 'button';
      shut.textContent = '\u00d7';
      shut.setAttribute('aria-label', 'Close');
      look.append(shut, big, says);
      look.addEventListener('click', function () { look.close(); });
      look.addEventListener('close', function () {
        if (history.state && history.state.look) history.back();
      });
      body.appendChild(look);
    };
    opens.forEach(function (a) {
      a.addEventListener('click', function (ev) {
        if (ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
        ev.preventDefault();
        if (!look) viewer();
        var img = a.querySelector('img');
        big.src = img.currentSrc || img.src;
        big.alt = says.textContent = img.alt;
        big.className = img.className;
        look.setAttribute('aria-label', img.alt);
        look.showModal();
        history.pushState({ look: 1 }, '');
      });
    });
    window.addEventListener('popstate', function () { if (look && look.open) look.close(); });
  }

  /* ---- an embed that will not load still leaves its own link ---- */
  var frame = document.querySelector('iframe.frame');
  if (frame) {
    frame.addEventListener('error', function () { frame.hidden = true; });
  }

  /* ---- menus close when something else is pressed ---- */
  document.addEventListener('click', function (ev) {
    document.querySelectorAll('.bar details[open]').forEach(function (d) {
      if (!d.contains(ev.target)) d.open = false;
    });
  });
})();
