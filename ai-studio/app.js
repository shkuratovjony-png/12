/* Edit these entries to attach real videos and the author's Telegram channel.
   A video can use a YouTube URL (watch, shorts or youtu.be) or a direct MP4.
   Never label a reference film as the author's own work without confirmation. */
const PAGE_CONFIG = {
  channelUrl: "https://t.me/online_ekc",
  videos: [
    { title: "А у тебя есть мечта?", description: "Взгляд, дождь и маленький разговор. Мне хотелось передать тепло одной короткой встречи.", author: "Моя работа · YouTube @sovpalilove", url: "https://www.youtube.com/shorts/WMkhmypnuVg", poster: "./assets/film-01.jpg", duration: "РОМАНТИКА" },
    { title: "Ревность к навигатору", description: "Обычная поездка превращается в маленькую комедию. Здесь историю делают реплики и реакция героев.", author: "Моя работа · YouTube @sovpalilove", url: "https://www.youtube.com/shorts/hesmxo2It8Q", poster: "./assets/film-02.jpg", duration: "ЮМОР" },
    { title: "Берегите друг друга", description: "Небольшая история о том, как много значат внимание, близость и простые моменты вместе.", author: "Моя работа · YouTube @sovpalilove", url: "https://www.youtube.com/shorts/Eiz9NnIvDRI", poster: "./assets/film-03.jpg", duration: "О ЧУВСТВАХ" }
  ]
};

(() => {
  "use strict";
  const storageKey = "digital-skill-studio-v1";
  const state = { route: "mac", completed: [] };
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "null");
    if (saved && ["mac", "windows", "cloud"].includes(saved.route)) state.route = saved.route;
    if (saved && Array.isArray(saved.completed)) state.completed = saved.completed.filter(id => ["prepare", "image", "motion", "story"].includes(id));
  } catch (_) { /* Reading remains available if browser storage is disabled. */ }

  const save = () => { try { localStorage.setItem(storageKey, JSON.stringify(state)); } catch (_) {} };
  let toastTimer;
  const showToast = message => {
    const toast = document.querySelector("#toast");
    toast.textContent = message;
    toast.classList.add("is-visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 3300);
  };

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.cssText = "position:fixed;left:-9999px;top:0";
        document.body.append(area);
        area.select();
        const success = document.execCommand("copy");
        area.remove();
        if (!success) throw new Error("Clipboard unavailable");
      }
      return true;
    } catch (_) { return false; }
  }

  const tabs = [...document.querySelectorAll("[data-route]")];
  const selectRoute = (route, focus = false) => {
    state.route = route;
    tabs.forEach(tab => {
      const active = tab.dataset.route === route;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      const panel = document.getElementById(tab.getAttribute("aria-controls"));
      if (panel) panel.hidden = !active;
      if (active && focus) tab.focus();
    });
    document.querySelectorAll("[data-route-content]").forEach(section => {
      section.hidden = !section.dataset.routeContent.split(" ").includes(route);
    });
    document.documentElement.dataset.route = route;
    save();
  };
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectRoute(tab.dataset.route));
    tab.addEventListener("keydown", event => {
      let next;
      if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
      if (event.key === "ArrowLeft") next = (index + tabs.length - 1) % tabs.length;
      if (event.key === "Home") next = 0;
      if (event.key === "End") next = tabs.length - 1;
      if (next !== undefined) { event.preventDefault(); selectRoute(tabs[next].dataset.route, true); }
    });
  });
  selectRoute(state.route);

  const checkboxes = [...document.querySelectorAll("[data-step]")];
  function updateProgress() {
    checkboxes.forEach(input => { input.checked = state.completed.includes(input.dataset.step); });
    document.querySelector("#step-count").textContent = `${state.completed.length} / ${checkboxes.length}`;
    document.querySelector("#step-progress").style.width = `${100 * state.completed.length / checkboxes.length}%`;
    save();
  }
  checkboxes.forEach(input => input.addEventListener("change", () => {
    state.completed = checkboxes.filter(box => box.checked).map(box => box.dataset.step);
    updateProgress();
    if (state.completed.length === checkboxes.length) showToast("Все четыре шага отмечены. Первая история — твоя!");
  }));
  document.querySelector("#reset-progress").addEventListener("click", () => { state.completed = []; updateProgress(); showToast("Отметки сброшены"); });
  updateProgress();

  document.querySelectorAll("[data-copy]").forEach(button => button.addEventListener("click", async () => {
    const target = document.getElementById(button.dataset.copy);
    if (!target) return;
    const success = await copyText(target.textContent.trim());
    showToast(success ? "Скопировано. Теперь можно вставить в программу." : "Не удалось скопировать. Выдели текст и скопируй вручную.");
  }));

  document.querySelector("#share-guide").addEventListener("click", async () => {
    const url = new URL(window.location.href);
    url.hash = "";
    const success = await copyText(url.href);
    showToast(success ? "Ссылка на инструкцию скопирована" : "Скопируй адрес из строки браузера");
  });

  document.querySelector("#download-materials").addEventListener("click", () => {
    const imagePrompt = document.querySelector("#image-prompt").textContent.trim();
    const motionPrompt = document.querySelector("#motion-prompt").textContent.trim();
    const text = `DIGITAL SKILL — МОЯ ПЕРВАЯ ИСТОРИЯ\n\n1. ОПИСАНИЕ КАРТИНКИ\n${imagePrompt}\n\n2. ОПИСАНИЕ ДВИЖЕНИЯ\n${motionPrompt}\n\n3. МОЯ ПАМЯТКА\n— Проверить требования программы и свободное место.\n— Начать с одной картинки и короткого движения.\n— Сохранить исходные картинки, описания и настройки.\n— Проверить героя и одежду между сценами.\n— Собрать фрагменты и добавить разрешённый к использованию звук.\n— В облаке: скачать результат, остановить машину, проверить платные диски.\n\nИнструкция: ${location.href.split("#")[0]}\n`;
    const url = URL.createObjectURL(new Blob(["\ufeff", text], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "digital-skill-first-story.txt";
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    showToast("Промпты и памятка подготовлены для скачивания");
  });

  function youtubeId(input) {
    try {
      const url = new URL(input);
      let id = "";
      if (url.hostname === "youtu.be") id = url.pathname.slice(1);
      else if (["youtube.com", "www.youtube.com", "m.youtube.com"].includes(url.hostname)) {
        if (url.pathname === "/watch") id = url.searchParams.get("v") || "";
        else if (/^\/(shorts|embed|live)\//.test(url.pathname)) id = url.pathname.split("/")[2];
      }
      return /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null;
    } catch (_) { return null; }
  }

  const dialog = document.querySelector("#video-dialog");
  const player = document.querySelector("#video-player");
  let lastVideoButton;
  function closeVideo() {
    player.replaceChildren();
    if (dialog.open) dialog.close();
    if (lastVideoButton) lastVideoButton.focus();
  }
  document.querySelector("#close-video").addEventListener("click", closeVideo);
  dialog.addEventListener("cancel", event => { event.preventDefault(); closeVideo(); });
  dialog.addEventListener("click", event => {
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeVideo();
  });
  function openVideo(video, trigger) {
    if (!video.url) { showToast("Ссылка на этот пример ещё не добавлена"); return; }
    const id = youtubeId(video.url);
    let node;
    if (id) {
      node = document.createElement("iframe");
      node.src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1&rel=0`;
      node.title = video.title;
      node.allow = "accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share";
      node.allowFullscreen = true;
      node.referrerPolicy = "strict-origin-when-cross-origin";
    } else if (/^https:\/\/.+\.mp4(?:[?#].*)?$/i.test(video.url)) {
      node = document.createElement("video");
      node.src = video.url;
      node.controls = true;
      node.autoplay = true;
      node.playsInline = true;
      node.preload = "metadata";
    } else {
      try { const url = new URL(video.url); if (url.protocol === "https:") window.open(url.href, "_blank", "noopener,noreferrer"); } catch (_) {}
      return;
    }
    player.replaceChildren(node);
    document.querySelector("#video-dialog-title").textContent = video.title;
    document.querySelector("#video-source-link").href = video.url;
    document.querySelector("#video-source-link").textContent = id ? "Открыть на YouTube ↗" : "Открыть источник ↗";
    lastVideoButton = trigger;
    dialog.showModal();
    document.querySelector("#close-video").focus();
  }

  const videoGrid = document.querySelector("#video-grid");
  PAGE_CONFIG.videos.forEach((video, index) => {
    const card = document.createElement("article"); card.className = "video-card";
    const button = document.createElement("button"); button.type = "button"; button.className = "video-button";
    button.setAttribute("aria-label", video.url ? `Смотреть: ${video.title}` : `Пример ${index + 1}: видео пока не добавлено`);
    if (video.poster) {
      const image = document.createElement("img"); image.className = "video-poster"; image.src = video.poster; image.alt = ""; image.loading = "lazy"; image.decoding = "async"; image.width = 640; image.height = 480; button.append(image);
    } else {
      const poster = document.createElement("div"); poster.className = `poster-placeholder poster-${index + 1}`;
      const label = document.createElement("span"); label.textContent = video.url ? "НАЖМИ, ЧТОБЫ ПОСМОТРЕТЬ" : "ЗДЕСЬ БУДЕТ НАСТОЯЩИЙ ПРИМЕР"; poster.append(label); button.append(poster);
    }
    const play = document.createElement("span"); play.className = "video-play"; play.setAttribute("aria-hidden", "true"); play.textContent = video.url ? "▶" : "+"; button.append(play);
    const counter = document.createElement("span"); counter.className = "video-index"; counter.textContent = `0${index + 1} / ИСТОРИЯ`; button.append(counter);
    if (video.duration) { const duration = document.createElement("span"); duration.className = "video-duration"; duration.textContent = video.duration; button.append(duration); }
    button.addEventListener("click", () => openVideo(video, button));
    const body = document.createElement("div"); body.className = "video-card-body";
    const title = document.createElement("h3"); title.textContent = video.title;
    const description = document.createElement("p"); description.textContent = video.description;
    const credit = document.createElement("p"); credit.className = "video-credit"; credit.textContent = video.author;
    body.append(title, description, credit);
    if (video.url) {
      const source = document.createElement("a"); source.className = "video-external"; source.href = video.url; source.target = "_blank"; source.rel = "noopener noreferrer"; source.textContent = "Открыть на YouTube ↗"; body.append(source);
    }
    card.append(button, body); videoGrid.append(card);
  });

  if (/^https:\/\/t\.me\/[A-Za-z0-9_+/-]+$/.test(PAGE_CONFIG.channelUrl)) {
    document.querySelector("#channel-link").href = PAGE_CONFIG.channelUrl;
    document.querySelector("#channel-cta").hidden = false;
  }

  let scrollQueued = false;
  const updateReading = () => {
    const height = document.documentElement.scrollHeight - window.innerHeight;
    document.querySelector("#reading-progress").style.width = `${height > 0 ? Math.min(100, Math.max(0, window.scrollY / height * 100)) : 0}%`;
    scrollQueued = false;
  };
  window.addEventListener("scroll", () => { if (!scrollQueued) { scrollQueued = true; requestAnimationFrame(updateReading); } }, { passive: true });
  window.addEventListener("resize", updateReading, { passive: true });
  updateReading();

  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(entries => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        document.querySelectorAll("[data-nav]").forEach(link => link.classList.toggle("is-current", link.dataset.nav === entry.target.id));
      });
    }, { rootMargin: "-110px 0px -65% 0px", threshold: 0 });
    document.querySelectorAll(".lesson").forEach(section => observer.observe(section));
  }
})();
