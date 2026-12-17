/* ==========================================================================
   AgentHub showcase · 原生脚本，无依赖
   0) 状态注入     1) 顶栏滚动态   2) 移动导航    3) 锚点高亮   4) 滚动出现
   5) 架构图全屏   6) 命令复制     7) 本地预览兜底  8) 中英文切换  9) 演示视频
   状态数字来自 docs/website/status.json（经 showcase_sync.py 生成 assets/data/status.js），
   页面里的静态数字只是无脚本时的回退值。
   ========================================================================== */
(function () {
  'use strict';

  var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var dict = (window.AGENTHUB_I18N && window.AGENTHUB_I18N.en) || {};
  var STATUS = window.AGENTHUB_STATUS || null;

  /* ---------------- 0. 状态注入 ---------------- */
  var lookup = function (path) {
    if (!STATUS) return undefined;
    return path.split('.').reduce(function (node, key) {
      return node && typeof node === 'object' ? node[key] : undefined;
    }, STATUS);
  };

  Array.prototype.forEach.call(document.querySelectorAll('[data-status]'), function (node) {
    var value = lookup(node.getAttribute('data-status'));
    if (value === undefined || value === null) return;
    node.textContent = String(value);
  });

  /* ---------------- 8. 中英文切换（先于交互初始化） ---------------- */
  var langSwitch = document.getElementById('langSwitch');
  var liveRegion = document.getElementById('liveRegion');
  var htmlEl = document.documentElement;

  var textNodes = Array.prototype.slice.call(document.querySelectorAll('[data-i18n], [data-i18n-html]'));
  var attrNodes = Array.prototype.slice.call(document.querySelectorAll('[data-i18n-attr]'));
  var zhSnapshot = { text: [], attr: [] };

  textNodes.forEach(function (node, index) {
    zhSnapshot.text[index] = node.innerHTML;
  });

  attrNodes.forEach(function (node, index) {
    var pairs = (node.getAttribute('data-i18n-attr') || '').split(',').map(function (item) {
      return item.trim();
    }).filter(Boolean);
    zhSnapshot.attr[index] = pairs.map(function (pair) {
      var parts = pair.split(':');
      return { attr: parts[0], value: node.getAttribute(parts[0]) };
    });
  });

  var currentLang = 'zh';

  var applyLang = function (lang) {
    currentLang = lang;

    textNodes.forEach(function (node, index) {
      var key = node.getAttribute('data-i18n') || node.getAttribute('data-i18n-html');
      if (lang === 'en' && dict[key] !== undefined) {
        node.innerHTML = dict[key];
      } else {
        node.innerHTML = zhSnapshot.text[index];
      }
    });

    attrNodes.forEach(function (node, index) {
      var snapshot = zhSnapshot.attr[index] || [];
      var pairs = (node.getAttribute('data-i18n-attr') || '').split(',').map(function (item) {
        return item.trim();
      }).filter(Boolean);
      pairs.forEach(function (pair, pairIndex) {
        var parts = pair.split(':');
        var attr = parts[0];
        var key = parts[1];
        if (lang === 'en' && dict[key] !== undefined) {
          node.setAttribute(attr, dict[key]);
        } else if (snapshot[pairIndex]) {
          var original = snapshot[pairIndex].value;
          if (original === null) node.removeAttribute(attr);
          else node.setAttribute(attr, original);
        }
      });
    });

    htmlEl.setAttribute('lang', lang === 'en' ? 'en' : 'zh-CN');

    if (langSwitch) {
      langSwitch.setAttribute('aria-pressed', lang === 'en' ? 'true' : 'false');
      var label = langSwitch.querySelector('[data-lang-label]');
      if (label) label.textContent = lang === 'en' ? '中文' : 'EN';
      if (lang === 'zh') langSwitch.setAttribute('aria-label', '切换到 English');
    }

    document.querySelectorAll('[data-copy]').forEach(function (button) {
      if (button.classList.contains('is-done')) return;
      button.textContent = lang === 'en' && dict['evi.copy'] ? dict['evi.copy'] : '复制';
    });

    if (typeof refreshNavLabels === 'function') refreshNavLabels();

    if (liveRegion) {
      liveRegion.textContent = lang === 'en' ? 'Switched to English' : '已切换到中文';
    }
  };

  var storedLang = null;
  try { storedLang = window.localStorage.getItem('agenthub-lang'); } catch (error) { storedLang = null; }
  var queryLang = null;
  try {
    queryLang = new URLSearchParams(window.location.search).get('lang');
  } catch (error) { queryLang = null; }
  var initialLang = queryLang === 'en' || queryLang === 'zh' ? queryLang : storedLang;

  if (initialLang === 'en') applyLang('en');

  if (langSwitch) {
    langSwitch.addEventListener('click', function () {
      var next = currentLang === 'zh' ? 'en' : 'zh';
      applyLang(next);
      try { window.localStorage.setItem('agenthub-lang', next); } catch (error) { /* 忽略 */ }
    });
  }

  /* ---------------- 1. 顶栏滚动态 ---------------- */
  var header = document.getElementById('site-header');
  var onScroll = function () {
    if (!header) return;
    header.classList.toggle('is-stuck', window.scrollY > 12);
  };
  onScroll();
  window.addEventListener('scroll', onScroll, { passive: true });

  /* ---------------- 2. 移动端导航 ---------------- */
  var toggle = document.getElementById('navToggle');
  var nav = document.getElementById('primaryNav');

  var refreshNavLabels = function () {
    if (!toggle || !nav) return;
    var open = nav.classList.contains('is-open');
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    var key = open ? 'a11y.menuClose' : 'a11y.menuOpen';
    toggle.setAttribute('aria-label', currentLang === 'en' && dict[key] ? dict[key] : (open ? '收起导航' : '打开导航'));
  };

  var setNav = function (open, returnFocus) {
    if (!toggle || !nav) return;
    nav.classList.toggle('is-open', open);
    refreshNavLabels();
    if (open) {
      var first = nav.querySelector('a');
      if (first) first.focus({ preventScroll: true });
    } else if (returnFocus) {
      toggle.focus({ preventScroll: true });
    }
  };

  if (toggle && nav) {
    toggle.addEventListener('click', function () {
      setNav(!nav.classList.contains('is-open'), true);
    });

    nav.addEventListener('click', function (event) {
      if (event.target.closest('a')) setNav(false);
    });

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && nav.classList.contains('is-open')) setNav(false, true);
    });

    document.addEventListener('click', function (event) {
      if (!nav.classList.contains('is-open')) return;
      if (event.target.closest('#primaryNav') || event.target.closest('#navToggle')) return;
      setNav(false);
    });
  }

  /* ---------------- 3. 锚点高亮 ---------------- */
  var navLinks = Array.prototype.slice.call(document.querySelectorAll('[data-nav]'));
  var sections = navLinks
    .map(function (link) {
      var id = link.getAttribute('href');
      return id && id.charAt(0) === '#' ? document.querySelector(id) : null;
    })
    .filter(Boolean);

  var setActive = function (id) {
    navLinks.forEach(function (link) {
      var on = link.getAttribute('href') === '#' + id;
      link.classList.toggle('is-active', on);
      if (on) link.setAttribute('aria-current', 'true');
      else link.removeAttribute('aria-current');
    });
  };

  if ('IntersectionObserver' in window && sections.length) {
    var visible = new Map();
    var spy = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          visible.set(entry.target.id, entry.isIntersecting ? entry.intersectionRatio : 0);
        });

        var bestId = '';
        var bestRatio = 0;
        visible.forEach(function (ratio, id) {
          if (ratio > bestRatio) {
            bestRatio = ratio;
            bestId = id;
          }
        });

        if (bestId) setActive(bestId);
        else setActive('');
      },
      { rootMargin: '-30% 0px -55% 0px', threshold: [0, 0.15, 0.4, 0.75] }
    );
    sections.forEach(function (section) { spy.observe(section); });
  }

  /* ---------------- 4. 滚动出现 ---------------- */
  var revealItems = Array.prototype.slice.call(document.querySelectorAll('[data-reveal]'));

  if (reduceMotion || !('IntersectionObserver' in window)) {
    revealItems.forEach(function (item) { item.classList.add('is-in'); });
  } else if (revealItems.length) {
    var revealer = new IntersectionObserver(
      function (entries, observer) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-in');
          observer.unobserve(entry.target);
        });
      },
      { rootMargin: '0px 0px -8% 0px', threshold: 0.08 }
    );
    revealItems.forEach(function (item) { revealer.observe(item); });
  }

  /* ---------------- 5. 架构图全屏 ---------------- */
  var lightbox = document.getElementById('lightbox');
  var lightboxImg = document.getElementById('lightboxImg');
  var lightboxClose = lightbox ? lightbox.querySelector('.lightbox-close') : null;
  var lastFocused = null;

  var closeLightbox = function () {
    if (!lightbox || lightbox.hidden) return;
    lightbox.hidden = true;
    document.body.style.overflow = '';
    if (lastFocused) lastFocused.focus({ preventScroll: true });
  };

  Array.prototype.forEach.call(document.querySelectorAll('[data-lightbox]'), function (trigger) {
    trigger.addEventListener('click', function () {
      var source = document.getElementById(trigger.getAttribute('data-lightbox'));
      if (!source || !lightbox || !lightboxImg) return;
      lastFocused = trigger;
      lightboxImg.src = source.currentSrc || source.src;
      lightboxImg.alt = source.alt || '';
      lightbox.hidden = false;
      document.body.style.overflow = 'hidden';
      if (lightboxClose) lightboxClose.focus({ preventScroll: true });
    });
  });

  if (lightbox) {
    lightbox.addEventListener('click', function (event) {
      if (event.target === lightbox || event.target.closest('.lightbox-close')) closeLightbox();
    });
    lightbox.addEventListener('keydown', function (event) {
      if (event.key !== 'Tab') return;
      event.preventDefault();
      if (lightboxClose) lightboxClose.focus({ preventScroll: true });
    });
  }

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') closeLightbox();
  });

  /* ---------------- 6. 命令复制 ---------------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-copy]'), function (button) {
    var idleLabel = function () {
      return currentLang === 'en' && dict['evi.copy'] ? dict['evi.copy'] : '复制';
    };

    button.addEventListener('click', function () {
      var text = button.getAttribute('data-copy') || '';
      var done = function () {
        button.classList.add('is-done');
        button.textContent = currentLang === 'en' && dict['evi.copied'] ? dict['evi.copied'] : '已复制';
        window.setTimeout(function () {
          button.classList.remove('is-done');
          button.textContent = idleLabel();
        }, 1800);
      };

      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done).catch(function () { done(); });
        return;
      }

      var area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      try { document.execCommand('copy'); } catch (error) { /* 静默降级 */ }
      document.body.removeChild(area);
      done();
    });
  });

  /* ---------------- 7. 本地预览兜底 ----------------
     站点资源在部署时由 workflow 从 docs/assets 复制到 assets/img（见 docs/website/README.md）。
     直接用 file:// 打开分支时没有这一步，这里回退到仓库内的原始路径（docs/assets = ../assets）。 */
  Array.prototype.forEach.call(document.querySelectorAll('img[data-fallback]'), function (img) {
    img.addEventListener('error', function handleError() {
      var fallback = img.getAttribute('data-fallback');
      img.removeEventListener('error', handleError);
      if (fallback && img.getAttribute('src') !== fallback) img.src = fallback;
    });
  });

  /* ---------------- 9. 演示视频 ----------------
     只有仓库里真的存在录像（status.json demo.available=true，workflow 会把文件复制到
     assets/media/）时才把区块放出来；否则整块移除，页面上不出现空占位。 */
  var demoSection = document.querySelector('[data-demo-section]');
  var demoVideo = document.querySelector('[data-demo-video]');
  var demoAvailable = STATUS && STATUS.demo && STATUS.demo.available === true;

  if (!demoAvailable) {
    if (demoSection) demoSection.remove();
  } else if (demoSection && demoVideo) {
    demoVideo.src = 'assets/media/agenthub-demo.mp4';
    var showDemo = function () { demoSection.hidden = false; };
    demoVideo.addEventListener('loadedmetadata', showDemo);
    demoVideo.addEventListener('loadeddata', showDemo);
    window.setTimeout(function () {
      if (!demoVideo.videoWidth) demoSection.hidden = true;
    }, 2500);
  }
})();
// A static walkthrough. No model or account connection.
document.querySelectorAll('#walkthrough button').forEach(function (button) {
  button.addEventListener('click', function () {
    document.querySelectorAll('#walkthrough button').forEach(function (item) {
      item.setAttribute('aria-pressed', String(item === button));
      document.getElementById(item.getAttribute('aria-controls')).hidden = item !== button;
    });
  });
});
