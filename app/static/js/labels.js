(() => {
  'use strict';
  const form = document.getElementById('label-selection');
  if (!form) return;
  const all = document.getElementById('label-select-all');
  const boxes = [...form.querySelectorAll('.label-article')];
  const button = document.getElementById('label-download');
  const count = document.getElementById('label-selection-count');
  const status = document.getElementById('label-download-status');
  const clear = document.getElementById('label-clear-selection');
  const maximum = Number(form.dataset.maxArticles);
  const storageKey = 'prosema-label-selection:' + JSON.stringify([
    form.elements.snapshot_id.value, form.elements.field.value, form.elements.q.value,
  ]);
  let selected = new Set(boxes.filter(box => box.checked).map(box => box.value));
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (Array.isArray(saved)) selected = new Set(saved.filter(id => typeof id === 'string'));
  } catch (_) { /* The form also works when browser storage is unavailable. */ }
  boxes.forEach(box => { box.checked = selected.has(box.value); });
  let downloading = false;

  function updateSelection() {
    const visible = boxes.filter(box => box.checked).length;
    count.textContent = `${selected.size} Artikel · ${selected.size * 2} Etikettenseiten`;
    if (selected.size > maximum) count.textContent += ` · Maximum: ${maximum} Artikel`;
    button.disabled = selected.size === 0 || selected.size > maximum || downloading;
    all.checked = visible === boxes.length;
    all.indeterminate = visible > 0 && visible < boxes.length;
    try { sessionStorage.setItem(storageKey, JSON.stringify([...selected])); } catch (_) { /* optional */ }
  }
  all.addEventListener('change', () => {
    const checked = all.checked;
    boxes.forEach(box => {
      box.checked = checked;
      if (checked) selected.add(box.value); else selected.delete(box.value);
    });
    updateSelection();
  });
  boxes.forEach(box => box.addEventListener('change', () => {
    if (box.checked) selected.add(box.value); else selected.delete(box.value);
    updateSelection();
  }));
  clear.addEventListener('click', () => {
    selected.clear();
    boxes.forEach(box => { box.checked = false; });
    updateSelection();
  });
  updateSelection();

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (downloading || selected.size === 0) return;
    if (selected.size > maximum) {
      status.className = 'mt-3 text-danger';
      status.textContent = `Bitte höchstens ${maximum} Artikel pro PDF auswählen.`;
      return;
    }
    downloading = true;
    updateSelection();
    button.textContent = 'PDF wird erstellt …';
    status.className = 'mt-3 text-body-secondary';
    status.textContent = 'Etiketten und verfügbare Produktbilder werden zusammengestellt.';
    try {
      const data = new FormData(form);
      data.delete('article_ids');
      selected.forEach(id => data.append('article_ids', id));
      const response = await fetch(form.action, {
        method: 'POST', body: data, credentials: 'same-origin',
      });
      if (!response.ok || !response.headers.get('Content-Type')?.includes('application/pdf')) {
        if (response.redirected) throw new Error('Bitte erneut anmelden und die Suche wiederholen.');
        const html = new DOMParser().parseFromString(await response.text(), 'text/html');
        const detail = html.querySelector('[role="alert"]')?.textContent?.trim();
        throw new Error(detail || 'Das PDF konnte nicht erstellt werden. Bitte erneut suchen.');
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'Prosema_Lageretiketten_57x19mm.pdf';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      const pages = Number(response.headers.get('X-Label-Pages'));
      const images = Number(response.headers.get('X-Label-Images'));
      const shortened = Number(response.headers.get('X-Label-Shortened'));
      const imageWarnings = Number(response.headers.get('X-Label-Image-Warnings'));
      status.className = 'mt-3 text-success';
      status.textContent = `${pages} Etikettenseiten erstellt. ${images} von ${pages / 2} Artikeln mit Bild. Download gestartet.`;
      if (shortened) status.textContent += ` ${shortened} lange Kurztexte wurden mit «…» gekürzt.`;
      if (imageWarnings) {
        status.className = 'mt-3 text-warning';
        status.textContent += ' Die Bildquelle ist nicht vollständig verfügbar. Betroffene Bildfelder bleiben frei.';
      }
    } catch (error) {
      status.className = 'mt-3 text-danger';
      status.textContent = error.message || 'Der Download ist fehlgeschlagen. Bitte erneut versuchen.';
    } finally {
      downloading = false;
      button.textContent = 'PDF herunterladen';
      updateSelection();
    }
  });
})();
