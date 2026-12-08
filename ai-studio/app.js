(() => {
  "use strict";
  const videos = [
    { id: "WMkhmypnuVg", title: "А у тебя есть мечта?" },
    { id: "hesmxo2It8Q", title: "Ревность к навигатору" },
    { id: "Eiz9NnIvDRI", title: "Берегите друг друга" }
  ];
  let toastTimer;
  const toast = document.querySelector("#toast");
  const showToast = message => {
    toast.textContent = message;
    toast.classList.add("is-visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 4200);
  };

  const copyDialog = document.querySelector("#copy-fallback");
  const copyArea = document.querySelector("#copy-fallback-text");
  let lastCopyTrigger = null;
  function selectCopyText() {
    copyArea.focus();
    copyArea.select();
    copyArea.setSelectionRange(0, copyArea.value.length);
  }
  function openManualCopy(text, trigger) {
    copyArea.value = text;
    lastCopyTrigger = trigger;
    copyDialog.showModal();
    selectCopyText();
  }
  function closeCopy() {
    if (copyDialog.open) copyDialog.close();
    if (lastCopyTrigger) lastCopyTrigger.focus();
  }
  document.querySelector("#select-copy-text").addEventListener("click", selectCopyText);
  document.querySelector("#close-copy").addEventListener("click", closeCopy);
  document.querySelector("#done-copy").addEventListener("click", closeCopy);
  copyDialog.addEventListener("cancel", event => { event.preventDefault(); closeCopy(); });

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); return true; } catch (_) {}
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;left:-9999px;top:0;font-size:18px";
    document.body.append(area);
    area.select();
    area.setSelectionRange(0, area.value.length);
    let success = false;
    try { success = document.execCommand("copy"); } catch (_) {}
    area.remove();
    return success;
  }
  document.querySelectorAll("[data-copy]").forEach(button => {
    const label = button.querySelector("[data-copy-label]");
    const original = label.textContent;
    let resetTimer;
    button.addEventListener("click", async () => {
      const target = document.getElementById(button.dataset.copy);
      const text = target ? target.textContent.trim() : "";
      if (!text) { showToast("Текст не загрузился. Обнови страницу и попробуй ещё раз."); return; }
      if (await copyText(text)) {
        label.textContent = "Скопировано";
        clearTimeout(resetTimer);
        resetTimer = setTimeout(() => { label.textContent = original; }, 3500);
        showToast("Задание скопировано. Теперь вставь его в помощника.");
      } else {
        openManualCopy(text, button);
      }
    });
  });

  const videoDialog = document.querySelector("#video-dialog");
  const player = document.querySelector("#video-player");
  let lastVideoTrigger = null;
  function closeVideo() {
    player.replaceChildren();
    if (videoDialog.open) videoDialog.close();
    if (lastVideoTrigger) lastVideoTrigger.focus();
  }
  document.querySelector("#close-video").addEventListener("click", closeVideo);
  videoDialog.addEventListener("cancel", event => { event.preventDefault(); closeVideo(); });
  document.querySelectorAll("[data-video]").forEach(button => button.addEventListener("click", () => {
    const video = videos[Number(button.dataset.video)];
    if (!video) return;
    const iframe = document.createElement("iframe");
    iframe.src = `https://www.youtube-nocookie.com/embed/${video.id}?autoplay=1&rel=0`;
    iframe.title = video.title;
    iframe.allow = "accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share";
    iframe.allowFullscreen = true;
    iframe.referrerPolicy = "strict-origin-when-cross-origin";
    player.replaceChildren(iframe);
    document.querySelector("#video-dialog-title").textContent = video.title;
    document.querySelector("#video-source-link").href = `https://www.youtube.com/shorts/${video.id}`;
    lastVideoTrigger = button;
    videoDialog.showModal();
    document.querySelector("#close-video").focus();
  }));

  [videoDialog, copyDialog].forEach(dialog => dialog.addEventListener("click", event => {
    const bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) {
      if (dialog === videoDialog) closeVideo(); else closeCopy();
    }
  }));
})();
