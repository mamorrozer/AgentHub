/* ==========================================================================
   AgentHub showcase · 原生脚本，无依赖
   1) 顶栏滚动态  2) 移动端导航  3) 锚点高亮  4) 滚动出现
   5) 架构图全屏  6) 命令复制    7) 本地预览兜底
   ========================================================================== */
(function () {
  'use strict';

  var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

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

  var setNav = function (open) {
    if (!toggle || !nav) return;
    nav.classList.toggle('is-open', open);
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    toggle.setAttribute('aria-label', open ? '收起导航' : '打开导航');
  };

  if (toggle && nav) {
    toggle.addEventListener('click', function () {
      setNav(!nav.classList.contains('is-open'));
    });

    nav.addEventListener('click', function (event) {
      if (event.target.closest('a')) setNav(false);
    });

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') setNav(false);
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
      link.classList.toggle('is-active', link.getAttribute('href') === '#' + id);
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

  var closeLightbox = function () {
    if (!lightbox) return;
    lightbox.hidden = true;
    document.body.style.overflow = '';
  };

  Array.prototype.forEach.call(document.querySelectorAll('[data-lightbox]'), function (trigger) {
    trigger.addEventListener('click', function () {
      var source = document.getElementById(trigger.getAttribute('data-lightbox'));
      if (!source || !lightbox || !lightboxImg) return;
      lightboxImg.src = source.currentSrc || source.src;
      lightboxImg.alt = source.alt || '';
      lightbox.hidden = false;
      document.body.style.overflow = 'hidden';
    });
  });

  if (lightbox) {
    lightbox.addEventListener('click', function (event) {
      if (event.target === lightbox || event.target.closest('.lightbox-close')) closeLightbox();
    });
  }

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') closeLightbox();
  });

  /* ---------------- 6. 命令复制 ---------------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-copy]'), function (button) {
    button.addEventListener('click', function () {
      var text = button.getAttribute('data-copy') || '';
      var done = function () {
        button.classList.add('is-done');
        button.textContent = '已复制';
        window.setTimeout(function () {
          button.classList.remove('is-done');
          button.textContent = '复制';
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
     站点资源在部署时由 workflow 从 docs/assets 复制到 assets/img（见 website/README.md）。
     直接用 file:// 打开分支时没有这一步，这里回退到仓库内的原始路径。 */
  Array.prototype.forEach.call(document.querySelectorAll('img[data-fallback]'), function (img) {
    img.addEventListener('error', function handleError() {
      var fallback = img.getAttribute('data-fallback');
      img.removeEventListener('error', handleError);
      if (fallback && img.getAttribute('src') !== fallback) img.src = fallback;
    });
  });
})();